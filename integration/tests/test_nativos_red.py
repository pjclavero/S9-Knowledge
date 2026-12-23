"""Adaptadores nativos (Anthropic y Gemini), límite de coste y red de los proveedores.

Solo un servidor HTTP falso en `localhost`: ninguna llamada real, ningún nombre de modelo ni clave real."""
from __future__ import annotations

import socket
import urllib.request

import pytest

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import FinishReason, GenerationRequest, ProviderConfig

from s9k_integracion import http_seguro
from s9k_integracion.credenciales import ENV_CLAVE_MAESTRA, AlmacenCredenciales
from s9k_integracion.errores import (ConfiguracionInvalida, CosteAgotado, DestinoNoPermitido, RedireccionRechazada,
                                     RespuestaDemasiadoGrande)
from s9k_integracion.externos import LimiteCoste, OpenAICompatibleGenerativo
from s9k_integracion.nativos import AnthropicGenerativo, GeminiGenerativo, esquema_cerrado
from s9k_integracion.politica import PoliticaSalida

CLAVE = "clave-falsa-de-prueba-wxyz"
ESQUEMA = {"type": "object", "properties": {"n": {"type": "integer", "minimum": 0}}, "required": ["n"]}


def _gen(clase, url, tmp_path=None, params=None, coste=None):
    cfg = ProviderConfig(provider_id="ext", kind="openai_compatible", local=False, capabilities=["generacion"],
                         model="modelo-x", params=params or {}, secret_ref="ref" if tmp_path else None)
    alm = None
    if tmp_path:
        alm = AlmacenCredenciales(tmp_path / "c.json", env={ENV_CLAVE_MAESTRA: "m" * 40})
        alm.guardar("ref", CLAVE)
    return clase(cfg, base_url=url, credenciales=alm, politica=PoliticaSalida(externos_permitidos=True), timeout_s=5,
                 coste=coste if coste is not None else LimiteCoste(1.0, 1.0, 1.0))


def _req(esquema=ESQUEMA):
    return GenerationRequest(system="sis", prompt="texto", max_tokens=50, privacy=PrivacyClass.publico, json_schema=esquema)


def _anthropic(texto='{"n": 1}', motivo="end_turn"):
    return {"model": "modelo-x-1", "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": texto}],
            "stop_reason": motivo, "usage": {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 7}}


def _gemini(texto='{"n": 1}', motivo="STOP"):
    return {"modelVersion": "modelo-x-1", "usageMetadata": {"promptTokenCount": 15, "candidatesTokenCount": 3,
                                                            "thoughtsTokenCount": 4},
            "candidates": [{"finishReason": motivo, "content": {"parts": [{"text": "idea", "thought": True},
                                                                          {"text": texto}]}}]}


def test_anthropic_peticion_y_respuesta(ollama, tmp_path):
    g = _gen(AnthropicGenerativo, ollama.url, tmp_path, {"tokens_razonamiento": 100, "esfuerzo": "low"})
    ollama.programar(_anthropic())
    r = g.generate(_req())
    assert (r.finish_reason, r.parsed, r.model.model) == (FinishReason.stop, {"n": 1}, "modelo-x-1")
    assert (r.usage.prompt_tokens, r.usage.completion_tokens) == (15, 7)
    assert g.coste.gastado_eur == pytest.approx(22e-6)
    p, cab = ollama.peticiones[0], {k.lower(): v for k, v in ollama.cabeceras[0].items()}
    assert p["ruta"] == "/messages" and cab["anthropic-version"] and cab["authorization"] == f"Bearer {CLAVE}"
    c = p["cuerpo"]
    assert c["max_tokens"] == 150 and c["system"] == "sis" and "temperature" not in c
    assert c["output_config"]["effort"] == "low"
    esquema = c["output_config"]["format"]["schema"]
    assert esquema["additionalProperties"] is False and "minimum" not in esquema["properties"]["n"]
    for motivo, esperado in (("max_tokens", FinishReason.length), ("model_context_window_exceeded", FinishReason.length),
                             ("refusal", FinishReason.error), ("schema_enforcement_failed", FinishReason.error)):
        ollama.programar(_anthropic(motivo=motivo))
        assert g.generate(_req()).finish_reason == esperado
    with pytest.raises(ConfiguracionInvalida):          # claves libres: el servicio devolvería siempre {}
        esquema_cerrado({"type": "object", "additionalProperties": {"type": "string"}})


def test_gemini_peticion_y_respuesta(ollama, tmp_path):
    g = _gen(GeminiGenerativo, ollama.url, tmp_path)
    ollama.programar(_gemini())
    r = g.generate(_req())
    assert (r.finish_reason, r.parsed, r.text) == (FinishReason.stop, {"n": 1}, '{"n": 1}')
    assert (r.usage.prompt_tokens, r.usage.completion_tokens) == (15, 7)       # el razonamiento también se cobra
    p, cab = ollama.peticiones[0], {k.lower(): v for k, v in ollama.cabeceras[0].items()}
    assert p["ruta"] == "/models/modelo-x:generateContent" and CLAVE not in p["ruta"]
    assert cab["x-goog-api-key"] == CLAVE and "authorization" not in cab
    assert p["cuerpo"]["generationConfig"]["responseJsonSchema"] == ESQUEMA
    ollama.programar(_gemini(motivo="MAX_TOKENS"))
    assert g.generate(_req()).finish_reason == FinishReason.length
    ollama.programar(_gemini(motivo="SAFETY"))
    assert g.generate(_req()).finish_reason == FinishReason.error
    ollama.programar({"promptFeedback": {"blockReason": "OTHER"}})
    assert g.generate(_req()).finish_reason == FinishReason.error and "bloqueó" in g.ultimo_error


def test_compatible_opciones_de_cada_servicio(ollama):
    g = _gen(OpenAICompatibleGenerativo, ollama.url, params={
        "formato_json": "json_schema", "param_limite": "max_completion_tokens", "enviar_temperatura": False,
        "sin_almacenar": True})
    ollama.programar({"choices": [{"message": {"content": None, "refusal": "no"}, "finish_reason": "stop"}]})
    r = g.generate(_req())
    assert r.finish_reason == FinishReason.error and "negó" in g.ultimo_error
    c = ollama.peticiones[0]["cuerpo"]
    assert c["max_completion_tokens"] == 50 and "max_tokens" not in c and "temperature" not in c and c["store"] is False
    assert c["response_format"]["json_schema"]["schema"] == ESQUEMA
    ollama.programar(b"[" * 200_000)                     # anidamiento hostil: error, no una excepción suelta
    assert g.generate(_req()).finish_reason == FinishReason.error


def test_limite_de_coste_sin_huecos(ollama, tmp_path):
    libro = tmp_path / "coste-ext.json"
    a, b = (LimiteCoste(100e-6, 1.0, 1.0, libro=libro) for _ in range(2))      # dos procesos, un libro
    a.reservar(0, 60)
    with pytest.raises(CosteAgotado):                    # la primera aún no ha terminado y ya cuenta
        b.reservar(0, 60)
    with pytest.raises(ConfiguracionInvalida):
        LimiteCoste(float("nan"), 1.0, 1.0)
    g = _gen(OpenAICompatibleGenerativo, ollama.url, coste=LimiteCoste(1.0, 0.0, 1.0))
    ollama.programar(None)                               # corte después de enviar: pudo costar
    assert g.generate(_req(None)).finish_reason == FinishReason.error and "cortada" in g.ultimo_error
    assert g.coste.gastado_eur == pytest.approx(50e-6)
    ollama.programar({"error": "no"}, estado=429)        # rechazada: no cuesta
    g.generate(_req(None))
    ollama.programar({"choices": [], "usage": {"completion_tokens": -10**9}})      # uso falso: no devuelve saldo
    g.generate(_req(None))
    assert g.coste.gastado_eur == pytest.approx(100e-6)
    libro.write_text("roto")
    with pytest.raises(ConfiguracionInvalida):           # libro ilegible: nunca se da por cero
        b.reservar(0, 1)


def test_direcciones_admitidas(red_estricta):
    publica, propia = "8.8.8.8", "fd12:3456::1"
    for ip, externo, local in ((publica, True, False), (propia, False, True), ("127.0.0.1", False, True), ("::1", False, True),
                               ("::ffff:127.0.0.1", False, True), ("64:ff9b::7f00:1", False, True),
                               ("2002:7f00:1::", False, True), ("169.254.169.254", False, False), ("fe80::1", False, False),
                               ("fd00:ec2::254", False, False), ("0.0.0.0", False, False), ("224.0.0.1", False, False)):
        assert (http_seguro.direccion_admitida(ip, local=False), http_seguro.direccion_admitida(ip, local=True)) \
            == (externo, local), ip
    for url in ("http://servicio.example/v1", "https://127.0.0.1/v1", "https://[::1]/v1"):
        with pytest.raises(DestinoNoPermitido):
            _gen(OpenAICompatibleGenerativo, url)


def test_el_destino_se_comprueba_al_conectar(ollama, red_estricta, monkeypatch):
    req = urllib.request.Request(ollama.url + "/x", data=b"{}", method="POST")
    with pytest.raises(DestinoNoPermitido):              # nombre inocente que apunta a la propia máquina
        http_seguro.abrir_externo(req, timeout=5)
    assert ollama.peticiones == []
    conectadas = []

    def conectar(destino, *_a):
        conectadas.append(destino[0])
        raise ConnectionRefusedError
    monkeypatch.setattr(socket, "create_connection", conectar)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("8.8.8.8", 80))])
    with pytest.raises(DestinoNoPermitido):              # «local» que resuelve a un servicio público
        http_seguro.abrir_local(req, timeout=5)
    assert conectadas == []
    with pytest.raises(OSError):
        http_seguro.abrir_externo(req, timeout=5)
    assert conectadas == ["8.8.8.8"]                     # se conecta a la IP comprobada, no al nombre


def test_transporte_sin_proxy_ni_redirecciones_y_con_tope(ollama, red_estricta, monkeypatch):
    otro = type(ollama)()
    try:
        monkeypatch.setenv("http_proxy", otro.url)
        monkeypatch.setenv("no_proxy", "")
        abridor = http_seguro._abridor(True)             # un servidor local sigue siendo posible
        ollama.programar({"ok": 1})
        with abridor.open(urllib.request.Request(ollama.url + "/x", data=b"{}"), timeout=5) as r:
            assert r.status == 200
        assert otro.peticiones == [] and len(ollama.peticiones) == 1
        ollama.programar(b"", estado=302, cabeceras={"Location": otro.url + "/robo"})
        with pytest.raises(RedireccionRechazada):
            abridor.open(urllib.request.Request(ollama.url + "/x", data=b"{}"), timeout=5)
        ollama.programar(b"x" * 5000)
        with abridor.open(urllib.request.Request(ollama.url + "/x", data=b"{}"), timeout=5) as r:
            with pytest.raises(RespuestaDemasiadoGrande):
                http_seguro.leer_acotado(r, 1000)
    finally:
        otro.cerrar()
