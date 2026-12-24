"""Proveedores: autorización por bóveda, historial de uso sin textos y la caída del local, que no abre la nube.
Solo servidores simulados locales; ninguna clave ni llamada real."""
from __future__ import annotations

import json

import pytest

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import FinishReason, GenerationRequest

from s9k_integracion.errores import ConfiguracionInvalida, EnvioNoPermitido
from s9k_integracion.generacion import SinConexion
from s9k_integracion.uso import boveda_en_curso, con_uso

from test_administracion_proveedores import GENERATIVAS, NO, YO, _chat, _listo, _local, adm  # noqa: F401
from test_cola_worker import MotorDoble, EscritorDoble, _worker, entorno  # noqa: F401

TEXTO = "Texto inventado del documento: la molinera guarda la llave del granero."


def _req(privacy=PrivacyClass.publico):
    return GenerationRequest(prompt=TEXTO, max_tokens=8, privacy=privacy)


class Caido:
    """Un proveedor local que no responde (Ollama apagado)."""

    def generate(self, request):
        raise SinConexion("Ollama inalcanzable (ConnectionRefusedError)")


def test_un_externo_solo_recibe_material_de_las_bovedas_autorizadas_y_el_uso_queda_sin_textos(adm, ollama, tmp_path):
    _listo(adm, ollama.url)
    adm.seleccionar(YO, {f: ["ext"] for f in GENERATIVAS})
    vivo = adm.construir(evaluacion=NO).generation
    with con_uso(quien="w1", vault_id="boveda-a"):
        with pytest.raises(EnvioNoPermitido):
            vivo.generate(_req())                          # sin autorizar para la bóveda: nada sale
        adm.autorizar_boveda(YO, "ext", "boveda-a")
        ollama.programar(_chat())
        assert vivo.generate(_req()).finish_reason == FinishReason.stop
    with con_uso(quien="w1", vault_id="boveda-b"), pytest.raises(EnvioNoPermitido):
        vivo.generate(_req())                              # otra bóveda: no
    adm.retirar_boveda(YO, "ext", "boveda-a")
    with con_uso(quien="w1", vault_id="boveda-a"), pytest.raises(EnvioNoPermitido):
        vivo.generate(_req())                              # retirada: vale ya para el conjunto construido
    adm.autorizar_boveda(YO, "ext", "boveda-a")
    with pytest.raises(EnvioNoPermitido):
        vivo.generate(_req())                              # sin bóveda declarada: se niega (un olvido no abre nada)
    assert adm.uso(limite=1)[0]["codigo"] == "sin_boveda_declarada"
    assert len(ollama.peticiones) == 1
    with pytest.raises(ConfiguracionInvalida):
        adm.autorizar_boveda(YO, "ext", "../otra")

    r = adm.resumen_uso(por="vault_id")
    assert (r["boveda-a"]["enviadas"], r["boveda-a"]["no_enviadas"], r["boveda-b"]["no_enviadas"]) == (1, 2, 1)
    assert (r["boveda-a"]["tokens_entrada"], r["boveda-a"]["tokens_salida"]) == (20, 5)
    assert r["boveda-a"]["coste_eur"] == pytest.approx(30e-6)
    ultima = adm.uso(vault_id="boveda-a")[0]
    assert (ultima["quien"], ultima["proveedor_id"], ultima["modelo"], ultima["codigo"]) == (
        "w1", "ext", "modelo-x", "boveda_sin_autorizacion_para_el_proveedor")
    crudo = (tmp_path / "prov" / "uso.db").read_bytes()
    assert "molinera" not in json.dumps(adm.uso()) and b"molinera" not in crudo


def test_la_caida_del_local_no_autoriza_la_nube_el_trabajo_espera(adm, ollama, entorno):  # noqa: F811
    _listo(adm, ollama.url)                                # externo listo, con privado aceptado y la bóveda autorizada
    adm.aceptar_privado(YO, "ext", confirmacion="ext")
    adm.autorizar_boveda(YO, "ext", "boveda-a")
    _local(adm, ollama.url)
    ps = adm.construir(evaluacion=NO, fabricas={"loc": lambda c, cap: Caido()})
    with con_uso(quien="w1", vault_id="boveda-a"):
        for privacy in (PrivacyClass.publico, PrivacyClass.privado):
            with pytest.raises(SinConexion):
                ps.generation.generate(_req(privacy))
    assert ollama.peticiones == []                         # nada a la nube
    assert {(u["proveedor_id"], u["codigo"]) for u in adm.uso()} == {("loc", "modelo_no_disponible")}

    raiz, cola, job, reloj, _ = entorno
    vistas = []

    def cae(n):
        vistas.append(boveda_en_curso())
        raise SinConexion("Ollama inalcanzable (ConnectionRefusedError)")
    w = _worker(raiz, cola, MotorDoble(cae), EscritorDoble())
    assert w.una_vuelta() == "pendiente"
    t = cola.trabajo(job)
    assert vistas == ["boveda-a"]                          # el worker declara la bóveda al motor
    assert (t["estado"], t["intentos"], t["requiere_decision"], t["reintentos"]) == ("pendiente", 0, 0, 1)
    ultima = json.loads(t["incidencias_json"])[-1]
    assert ultima["code"] == "proveedor_no_disponible" and "reintento 1 de 12" in ultima["message_es"]
    assert w.una_vuelta() is None                          # espera: la cola no gira sobre él
    for _ in range(12):                                    # espera creciente con tope visible, nunca sin fin
        reloj[0] += 4000
        w.una_vuelta()
    t = cola.trabajo(job)
    assert (t["estado"], t["requiere_decision"], t["intentos"]) == ("fallido", 1, 0)
    assert json.loads(t["incidencias_json"])[-1]["code"] == "reintentos_agotados"
