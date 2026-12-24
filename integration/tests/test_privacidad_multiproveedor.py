"""T02-g (parte B, ronda 2): política de salida, proveedores compatibles con OpenAI y credenciales.

Sin claves reales ni red externa: servidores HTTP simulados en `localhost`.
"""
from __future__ import annotations

import json
import os

import pytest

from s9k_contrato.comun import Etiqueta, PrivacyClass
from s9k_contrato.conocimiento import Alias, Evidence
from s9k_contrato.ids import derive_id
from s9k_contrato.motor import EntityCandidate, EntityProfile, RetrievalRoute
from s9k_contrato.proveedores import FinishReason, GenerationRequest, ProviderConfig

from s9k_integracion.generacion import MAX_INTENTOS_CAIDO
from s9k_integracion.busqueda import BusquedaCandidatos
from s9k_integracion.credenciales import AlmacenCredenciales, ENV_CLAVE_MAESTRA, cifrar, descifrar
from s9k_integracion.errores import (ConfiguracionInvalida, CredencialNoDisponible, EnvioNoPermitido,
                                     SecretoEnCarga)
from s9k_integracion.externos import OpenAICompatibleGenerativo
from s9k_integracion.politica import PoliticaSalida
from s9k_integracion.proveedores import construir_proveedores

from boveda_prueba import autorizadas, en_boveda  # noqa: F401

#: Los envíos a externos de este módulo llevan material de una bóveda declarada y autorizada.
pytestmark = pytest.mark.usefixtures("en_boveda")

R, P, U = PrivacyClass.reservado, PrivacyClass.privado, PrivacyClass.publico
ENV = {ENV_CLAVE_MAESTRA: "m" * 40}
CLAVE = "nvapi-" + "k" * 30
AUT = autorizadas("ext", "ext2", "nim")


def _cfg(pid, kind="openai_compatible", local=False, caps=("generacion", "verificacion"), **kw):
    return ProviderConfig.model_validate(dict(provider_id=pid, kind=kind, local=local, capabilities=list(caps),
                                              model="m", params={"num_ctx": 8192, "timeout_s": 5}, **kw))


def _req(privacy=U, prompt="texto", schema=None):
    return GenerationRequest(prompt=prompt, max_tokens=64, privacy=privacy, json_schema=schema)


def _chat(contenido='{"ok": 1}', motivo="stop"):
    return {"model": "m", "choices": [{"message": {"content": contenido}, "finish_reason": motivo}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 3}}


@pytest.fixture
def almacen(tmp_path, ollama):
    a = AlmacenCredenciales(tmp_path / "cred.json", env=ENV)
    a.guardar("nvidia-clave", CLAVE, ollama.url)
    return a


def test_matriz_de_la_politica():
    ext = _cfg("ext", allows_private_data=True)
    ext_sin = _cfg("ext2")
    loc = _cfg("loc", kind="ollama", local=True)
    cerrada = PoliticaSalida()
    abierta = PoliticaSalida(externos_permitidos=True, bovedas_autorizadas=AUT, privado_autorizado=frozenset({"ext"}))
    assert all(cerrada.permite(p, loc) and abierta.permite(p, loc) for p in (R, P, U))
    assert not any(cerrada.permite(p, ext) for p in (R, P, U))            # sin habilitar externos: nada sale
    # Aunque todo lo demás lo permita (bóveda en curso autorizada, privado autorizado), sin habilitar los externos en el
    # despliegue no sale nada, y por ese motivo (no porque otra comprobación lo tape).
    sin_habilitar = PoliticaSalida(bovedas_autorizadas=AUT, privado_autorizado=frozenset({"ext"}))
    assert [sin_habilitar.motivo_rechazo(p, ext) for p in (P, U)] == ["externos_no_habilitados_en_el_despliegue"] * 2
    assert not abierta.permite(R, ext)                                    # reservado nunca
    assert abierta.permite(P, ext) and not abierta.permite(P, ext_sin)    # privado: proveedor Y autorización expresa
    assert not PoliticaSalida(externos_permitidos=True, bovedas_autorizadas=AUT).permite(P, ext)   # sin autorización expresa
    assert abierta.permite(U, ext_sin)
    assert not abierta.permite(U, _cfg("off", enabled=False))


def test_externo_compatible_credencial_y_finish_reason(ollama, almacen):
    pol = PoliticaSalida(externos_permitidos=True, bovedas_autorizadas=AUT)
    g = OpenAICompatibleGenerativo(_cfg("nim", secret_ref="nvidia-clave"), base_url=ollama.url,
                                   credenciales=almacen, politica=pol, timeout_s=5)
    ollama.programar(_chat())
    r = g.generate(_req(schema={"type": "object"}))
    assert r.finish_reason == FinishReason.stop and r.parsed == {"ok": 1} and r.usage.prompt_tokens == 11
    assert ollama.peticiones[0]["ruta"] == "/chat/completions"
    assert ollama.cabeceras[0]["Authorization"] == f"Bearer {CLAVE}"
    assert ollama.peticiones[0]["cuerpo"]["response_format"] == {"type": "json_object"}
    ollama.programar(_chat('{"ok": [1', motivo="length"))
    assert g.generate(_req()).finish_reason == FinishReason.length
    ollama.programar({"error": "no"}, estado=401)
    r = g.generate(_req())
    assert r.finish_reason == FinishReason.error and "autenticacion" in g.ultimo_error
    assert CLAVE not in (g.ultimo_error or "") + repr(g) + repr(almacen)
    with pytest.raises(EnvioNoPermitido):                                  # reservado: sin conexión
        g.generate(_req(privacy=R))
    with pytest.raises(SecretoEnCarga):                                    # credencial en la carga: no sale
        g.generate(_req(prompt="usa token: 'abcdefghij1234'"))
    assert len(ollama.peticiones) == 3


def test_sin_caida_automatica_a_externos_y_relevo_local_trazado(ollama):
    otro = type(ollama)()
    try:
        pol = PoliticaSalida(externos_permitidos=True, bovedas_autorizadas=AUT)
        cfgs = [_cfg("loc-a", kind="ollama", local=True, priority=0), _cfg("ext", priority=1),
                _cfg("loc-b", kind="ollama", local=True, priority=2)]
        ps = construir_proveedores(cfgs, endpoints={"loc-a": ollama.url, "ext": otro.url, "loc-b": ollama.url},
                                   politica=pol)
        assert [o.cfg.provider_id for o in ps.generation.opciones] == ["loc-a", "loc-b"]
        for o in ps.generation.opciones:
            o.modelo.pausa_sin_conexion_s = 0
        for _ in range(MAX_INTENTOS_CAIDO):              # loc-a caído: sus intentos y, después, el relevo local
            ollama.programar({"error": "caído"}, estado=500)
        ollama.programar({"model": "m", "message": {"content": "hola"}, "done": True, "done_reason": "stop",
                          "prompt_eval_count": 5, "eval_count": 1})
        r = ps.generation.generate(_req())
        assert r.finish_reason == FinishReason.stop and otro.peticiones == []
        ult = ps.traza.llamadas[-1]
        assert ult.proveedor_id == "loc-b" and ult.cambio_de_proveedor == "loc-a->loc-b"
        assert "base_url" not in json.dumps(ult.configuracion) and ollama.url not in json.dumps(ult.__dict__)
    finally:
        otro.cerrar()


def test_relevo_nunca_hacia_externos():
    from s9k_integracion.trazas import Opcion, ProveedorTrazado, Traza

    p = ProveedorTrazado("entidades", [Opcion(_cfg("loc", kind="ollama", local=True), None), Opcion(_cfg("ext"), None),
                                       Opcion(_cfg("loc2", kind="ollama", local=True), None)],
                         politica=PoliticaSalida(externos_permitidos=True, bovedas_autorizadas=AUT), traza=Traza())
    assert [o.cfg.provider_id for o in p.opciones] == ["loc", "loc2"]


def test_seleccion_por_funcion_respeta_el_contrato(ollama):
    cfgs = [_cfg("loc-a", kind="ollama", local=True), _cfg("loc-b", kind="ollama", local=True)]
    eps = {"loc-a": ollama.url, "loc-b": ollama.url}
    ps = construir_proveedores(cfgs, endpoints=eps, seleccion={f: ["loc-a"] for f in
                                                               ("entidades", "relaciones", "atributos", "eventos_cronologia")}
                               | {"verificacion": ["loc-b"]})
    assert ps.generation.proveedor.provider_id == "loc-a" and ps.verification.proveedor.provider_id == "loc-b"
    with pytest.raises(ConfiguracionInvalida):   # un solo puerto de generación en el contrato 1.1.0
        construir_proveedores(cfgs, endpoints=eps, seleccion={"entidades": ["loc-a"], "relaciones": ["loc-b"]})


def test_credenciales_cifradas_con_dato_asociado(tmp_path, almacen, ollama):
    ruta = tmp_path / "cred.json"
    assert CLAVE not in ruta.read_text() and almacen.pista("nvidia-clave", ollama.url).endswith(CLAVE[-4:])
    for destino in (None, "https://otro.example/v1"):        # ligada a su destino: no se descifra para otro
        with pytest.raises(CredencialNoDisponible):
            almacen.obtener("nvidia-clave", destino)
    almacen.guardar("nvidia-clave", CLAVE)
    token = json.loads(ruta.read_text())["nvidia-clave"]
    with pytest.raises(CredencialNoDisponible):              # el cifrado no vale para otra referencia
        descifrar(token, "otra-ref", env=ENV)
    with pytest.raises(CredencialNoDisponible):              # otra clave maestra
        descifrar(token, "nvidia-clave", env={ENV_CLAVE_MAESTRA: "x" * 40})
    assert descifrar(cifrar("v", "r", env=ENV), "r", env=ENV) == "v"
    os.chmod(ruta, 0o644)
    with pytest.raises(CredencialNoDisponible):              # permisos abiertos: no se lee
        almacen.obtener("nvidia-clave")


def test_lookup_no_devuelve_contexto_mas_restrictivo_que_la_peticion():
    v = "boveda-a"
    ev = Evidence(evidence_id=derive_id("evd", v, "1"), document_id=derive_id("doc", v, "d"), source_hash="sha256:" + "0" * 64,
                  chunk_id=derive_id("chk", v, "c"), quote="Ana, llamada la Roja", char_start=0, char_end=20,
                  anchor_verified=True)
    c = EntityCandidate(entity_id=derive_id("ent", v, "ana"), preferred_label="Ana",
                        entity_type=Etiqueta(code="persona", label_es="persona"), description_es="secreta",
                        aliases=[Alias(text="la Roja", kind="alias", evidence_ids=[ev.evidence_id])], evidences=[ev],
                        nivel_visibilidad="general")
    perfil = EntityProfile(name="Ana", privacy=U)
    filtrado = BusquedaCandidatos(filtrar_privacidad=True)
    filtrado.registrar(v, [c], {c.entity_id: R, ev.evidence_id: R})
    (r,) = filtrado.find_contextual(v, perfil)
    assert r.preferred_label == "Ana" and r.evidences == [] and r.aliases == [] and r.description_es is None
    assert r.retrieved_by == [RetrievalRoute.nombre_exacto]
    (r,) = filtrado.find_contextual(v, EntityProfile(name="Ana", privacy=R))
    assert r.evidences and r.aliases                                         # misma clase: todo
    local = BusquedaCandidatos(filtrar_privacidad=False)                     # sin externos activos no se recorta
    local.registrar(v, [c], {c.entity_id: R, ev.evidence_id: R})
    assert local.find_contextual(v, perfil)[0].evidences
