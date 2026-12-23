"""Servicio de configuración de proveedores. Solo servidor falso local; ninguna clave ni llamada real."""
from __future__ import annotations

import json

import pytest

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import FinishReason, GenerationRequest

from s9k_integracion.administracion_proveedores import PERFILES, AdministracionProveedores
from s9k_integracion.credenciales import ENV_CLAVE_MAESTRA
from s9k_integracion.errores import (ConfiguracionInvalida, CosteAgotado, CredencialNoDisponible, EnvioNoPermitido,
                                     ErrorIntegracion)
from s9k_integracion.politica import VARIABLE_EVALUACION

U, P, R = PrivacyClass.publico, PrivacyClass.privado, PrivacyClass.reservado
CLAVE = "clave-falsa-de-prueba-wxyz"
PRECIOS = {"coste_max_eur": 1.0, "precio_entrada_eur_mtok": 1.0, "precio_salida_eur_mtok": 2.0}
GENERATIVAS = ("entidades", "relaciones", "atributos", "eventos_cronologia")
YO = "admin@prueba"


@pytest.fixture
def adm(tmp_path):
    return AdministracionProveedores(tmp_path / "prov", env={ENV_CLAVE_MAESTRA: "m" * 40})


def _externo(adm, url, pid="ext", **params):
    return adm.alta(YO, {"provider_id": pid, "kind": "openai_compatible", "local": False, "priority": 0,
                         "capabilities": ["generacion", "verificacion"], "model": "modelo-x",
                         "params": {**PRECIOS, "timeout_s": 5, **params}}, base_url=url)


def _local(adm, url, pid="loc"):
    adm.alta(YO, {"provider_id": pid, "kind": "ollama", "local": True, "capabilities": ["generacion", "verificacion"],
                  "model": "modelo-l", "params": {"num_ctx": 8192, "timeout_s": 5}}, base_url=url)
    adm.activar(YO, pid, True)


def _listo(adm, url):
    """Un externo con todos los pasos expresos dados, menos la selección."""
    _externo(adm, url)
    adm.guardar_credencial(YO, "ext", CLAVE)
    adm.permitir_externos(YO, True)
    adm.activar(YO, "ext", True)


def _chat():
    return {"model": "modelo-x", "choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 5}}


def _req(privacy=U):
    return GenerationRequest(prompt="x", max_tokens=8, privacy=privacy)


def test_todo_desactivado_y_cada_paso_es_expreso(adm, ollama):
    v = _externo(adm, ollama.url)
    assert not v["enabled"] and not v["allows_private_data"] and v["credencial"] == {"existe": False, "pista": None}
    with pytest.raises(ConfiguracionInvalida, match="no están permitidos"):
        adm.activar(YO, "ext", True)
    adm.permitir_externos(YO, True)
    with pytest.raises(ConfiguracionInvalida, match="credencial"):
        adm.activar(YO, "ext", True)
    adm.guardar_credencial(YO, "ext", CLAVE)
    adm.activar(YO, "ext", True)
    _local(adm, ollama.url)
    # Activo, con más prioridad y sin seleccionar: no se usa.
    assert [o.cfg.provider_id for o in adm.construir().generation.opciones] == ["loc"]
    with pytest.raises(ConfiguracionInvalida, match="relevo"):
        adm.seleccionar(YO, {f: ["loc", "ext"] for f in GENERATIVAS})
    with pytest.raises(ConfiguracionInvalida, match="mismos proveedores"):
        adm.seleccionar(YO, {"entidades": ["ext"]})
    adm.seleccionar(YO, {f: ["ext", "loc"] for f in GENERATIVAS})
    ps = adm.construir()
    assert [o.cfg.provider_id for o in ps.generation.opciones] == ["ext", "loc"]
    assert ps.verification.proveedor.provider_id == "loc"
    ollama.programar(_chat())
    assert ps.generation.generate(_req()).finish_reason == FinishReason.stop
    assert adm.ver("ext")["coste"]["gastado_eur"] == pytest.approx(30e-6)      # consumo acumulado
    adm.baja(YO, "ext")
    assert adm.ajustes()["seleccion"] == {f: ["loc"] for f in GENERATIVAS}
    assert _externo(adm, ollama.url)["coste"]["gastado_eur"] == pytest.approx(30e-6)   # la baja no borra el gasto


def test_la_credencial_entra_y_no_sale(adm, tmp_path, ollama):
    _externo(adm, ollama.url)
    assert adm.guardar_credencial(YO, "ext", CLAVE)["pista"].endswith("wxyz")
    todo = json.dumps([adm.listar(), adm.auditoria(), adm.ajustes()]) + "".join(
        f.read_text() for f in (tmp_path / "prov").iterdir())
    assert CLAVE not in todo
    assert all((f.stat().st_mode & 0o077) == 0 for f in (tmp_path / "prov").glob("*.json*"))
    with pytest.raises(CredencialNoDisponible) as e:     # rompería la cabecera HTTP y el error la repetiría
        adm.guardar_credencial(YO, "ext", CLAVE + "\nX: y")
    assert CLAVE not in str(e.value)
    for malos in ({"api_key": CLAVE}, {"coste_max_eur": float("nan")}, {"coste_max_eur": True}, {"protocolo": "otro"}):
        with pytest.raises(ConfiguracionInvalida) as e:
            _externo(adm, ollama.url, "otro", **malos)
        assert CLAVE not in str(e.value)
    with pytest.raises(ConfiguracionInvalida):
        adm.alta(YO, {"provider_id": "otro", "secret_ref": "proveedor-ext"}, base_url=ollama.url)


def test_cambiar_el_destino_anula_lo_concedido(adm, ollama):
    _listo(adm, ollama.url)
    adm.aceptar_privado(YO, "ext", confirmacion="ext")
    adm.autorizar_en_evaluacion(YO, "ext", "H1", referencia="DP-99")
    assert adm.editar(YO, "ext", {"model": "modelo-y"})["enabled"]              # otro modelo: mismo destino
    v = adm.editar(YO, "ext", {}, base_url="https://otro.example/v1")
    assert not v["enabled"] and not v["credencial"]["existe"] and v["privado"] is None and v["evaluaciones"] == {}
    assert not adm.credenciales.existe("proveedor-ext")
    assert not adm.politica().permite(P, adm.configuracion("ext"))


def test_privado_con_aceptacion_y_reservado_nunca(adm, ollama):
    _listo(adm, ollama.url)
    adm.seleccionar(YO, {f: ["ext"] for f in GENERATIVAS})
    with pytest.raises(EnvioNoPermitido):
        adm.construir().generation.generate(_req(P))
    with pytest.raises(ConfiguracionInvalida):
        adm.aceptar_privado(YO, "ext", confirmacion="sí")
    adm.aceptar_privado(YO, "ext", confirmacion="ext")
    ollama.programar(_chat())
    adm.construir().generation.generate(_req(P))
    with pytest.raises(EnvioNoPermitido):
        adm.construir().generation.generate(_req(R))
    adm.retirar_privado(YO, "ext")
    with pytest.raises(EnvioNoPermitido):
        adm.construir().generation.generate(_req(P))
    assert len(ollama.peticiones) == 1


def test_en_evaluacion_solo_con_autorizacion_para_esa(adm, ollama, monkeypatch):
    _listo(adm, ollama.url)
    cfg = adm.configuracion("ext")
    assert adm.politica().permite(U, cfg) and not adm.politica("H1").permite(U, cfg)
    monkeypatch.setenv(VARIABLE_EVALUACION, "H2")        # olvidar el argumento no abre la puerta
    assert not adm.politica().permite(U, cfg)
    with pytest.raises(EnvioNoPermitido):
        adm.probar(YO, "ext", coste_aceptado_eur=1.0)
    with pytest.raises(ConfiguracionInvalida):
        adm.autorizar_en_evaluacion(YO, "ext", "H1", referencia=" ")
    adm.autorizar_en_evaluacion(YO, "ext", "H1", referencia="DP-99")
    assert not adm.politica("H1").permite(U, cfg)        # el proceso está en H2
    assert not adm.politica("H2").permite(U, cfg)        # y la autorización era para H1
    monkeypatch.setenv(VARIABLE_EVALUACION, "H1")
    assert adm.politica("H1").permite(U, cfg) and not adm.politica("H1").permite(R, cfg)
    adm.retirar_de_evaluacion(YO, "ext", "H1")
    assert not adm.politica("H1").permite(U, cfg) and ollama.peticiones == []


def test_prueba_de_conexion_a_peticion_y_con_coste_declarado(adm, ollama):
    _externo(adm, ollama.url)
    adm.guardar_credencial(YO, "ext", CLAVE)
    maximo = adm.coste_maximo_prueba("ext")["coste_max_eur"]
    with pytest.raises(ConfiguracionInvalida, match="importe"):
        adm.probar(YO, "ext", coste_aceptado_eur=maximo / 2)
    with pytest.raises(EnvioNoPermitido):                # externos sin permitir
        adm.probar(YO, "ext", coste_aceptado_eur=maximo)
    adm.permitir_externos(YO, True)
    assert ollama.peticiones == []
    ollama.programar(_chat())
    r = adm.probar(YO, "ext", coste_aceptado_eur=maximo)
    assert r["ok"] and r["coste_eur"] == pytest.approx(30e-6) and r["coste_eur"] <= maximo
    assert not adm.ver("ext")["enabled"]                 # probar no activa
    ollama.programar({"error": CLAVE}, estado=401)
    r = adm.probar(YO, "ext", coste_aceptado_eur=maximo)
    assert not r["ok"] and "autenticacion_rechazada" in r["error"] and CLAVE not in json.dumps([r, adm.auditoria()])
    adm.editar(YO, "ext", {"params": {**PRECIOS, "coste_max_eur": 40e-6}})
    with pytest.raises(CosteAgotado):
        adm.probar(YO, "ext", coste_aceptado_eur=maximo)
    assert len(ollama.peticiones) == 2
    # Ollama: solo se pregunta si el modelo está; no se genera nada.
    _local(adm, ollama.url)
    assert "no tiene ese modelo" in adm.probar(YO, "loc", coste_aceptado_eur=0)["error"]
    ollama.ps = {"models": [{"name": "modelo-l:latest"}]}
    assert adm.probar(YO, "loc", coste_aceptado_eur=0)["ok"] and len(ollama.peticiones) == 2


def test_registro_de_quien_cambio_que(adm, ollama, monkeypatch):
    _externo(adm, ollama.url)
    adm.editar(YO, "ext", {"params": {**PRECIOS, "coste_max_eur": 2.0}})
    ult = adm.auditoria()[0]
    assert (ult["actor"], ult["accion"], ult["proveedor"]) == (YO, "edicion", "ext")
    antes, despues = ult["detalle"]["cambios"]["params"]
    assert antes["coste_max_eur"] == 1.0 and despues["coste_max_eur"] == 2.0
    with pytest.raises(ConfiguracionInvalida):
        adm.permitir_externos(" ", True)

    def lleno(_):
        raise OSError("disco lleno")
    monkeypatch.setattr(adm, "_anotar", lleno)
    with pytest.raises(OSError):                         # sin registro no hay cambio
        adm.permitir_externos(YO, True)
    with pytest.raises(OSError):
        adm.guardar_credencial(YO, "ext", CLAVE)
    assert not adm.ajustes()["externos_permitidos"] and not adm.credenciales.existe("proveedor-ext")


def test_direcciones_en_el_alta(adm, red_estricta):
    for url in ("http://servicio.example/v1", "https://127.0.0.1/v1", "https://u:c@servicio.example", "file:///etc/x"):
        with pytest.raises(ErrorIntegracion):
            _externo(adm, url)
    adm.alta(YO, {"provider_id": "propio", "kind": "openai_compatible", "local": True, "capabilities": ["generacion"],
                  "model": "m"}, base_url="http://127.0.0.1:8000/v1")          # servidor compatible propio: sí
    for i, (nombre, perfil) in enumerate(PERFILES.items()):
        if perfil["base_url"]:
            assert not _externo(adm, perfil["base_url"], f"p{i}", **perfil["params"])["enabled"], nombre
