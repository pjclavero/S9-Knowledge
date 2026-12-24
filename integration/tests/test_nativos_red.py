"""Adaptadores nativos (Anthropic y Gemini), límite de coste y red de los proveedores.

Solo un servidor HTTP falso en `localhost`: ninguna llamada real, ningún nombre de modelo ni clave real."""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request

import pytest

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import FinishReason, GenerationRequest, ProviderConfig

from s9k_integracion import generacion, http_seguro, recursos
from s9k_integracion.credenciales import ENV_CLAVE_MAESTRA, AlmacenCredenciales
from s9k_integracion.errores import (ConfiguracionInvalida, CosteAgotado, DestinoNoPermitido, ParadaFinal, RedireccionRechazada,
                                     RespuestaDemasiadoGrande)
from s9k_integracion.externos import LimiteCoste, OpenAICompatibleGenerativo, limite_desde_proveedor
from s9k_integracion.generacion import OllamaGenerativo, config_desde_proveedor
from s9k_integracion.nativos import AnthropicGenerativo, GeminiGenerativo, esquema_cerrado
from s9k_integracion.politica import PoliticaSalida

from boveda_prueba import autorizadas, en_boveda  # noqa: F401

#: Los envíos a externos de este módulo llevan material de una bóveda declarada y autorizada.
pytestmark = pytest.mark.usefixtures("en_boveda")

CLAVE = "clave-falsa-de-prueba-wxyz"
ESQUEMA = {"type": "object", "properties": {"n": {"type": "integer", "minimum": 0}}, "required": ["n"]}


def _gen(clase, url, tmp_path=None, params=None, coste=None):
    cfg = ProviderConfig(provider_id="ext", kind="openai_compatible", local=False, capabilities=["generacion"],
                         model="modelo-x", params=params or {}, secret_ref="ref" if tmp_path else None)
    alm = None
    if tmp_path:
        alm = AlmacenCredenciales(tmp_path / "c.json", env={ENV_CLAVE_MAESTRA: "m" * 40})
        alm.guardar("ref", CLAVE, url)
    return clase(cfg, base_url=url, credenciales=alm, politica=PoliticaSalida(externos_permitidos=True, bovedas_autorizadas=autorizadas("ext")), timeout_s=5,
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
    libro.write_text("roto")
    with pytest.raises(ConfiguracionInvalida):           # libro ilegible: nunca se da por cero
        b.reservar(0, 1)


def test_lo_que_no_consta_se_cobra_por_su_maximo(ollama):
    def caso(cuerpo, estado=200, prompt="x" * 30, abrir=None):
        g = _gen(OpenAICompatibleGenerativo, ollama.url, coste=LimiteCoste(1.0, 1.0, 1.0))
        if abrir:
            g.abrir = abrir
        else:
            ollama.programar(cuerpo, estado=estado)
        g.generate(GenerationRequest(prompt=prompt, max_tokens=50, privacy=PrivacyClass.publico))
        return round(g.coste.gastado_eur * 1e6, 6), g.coste.llamadas

    def respuesta(**uso):
        return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": uso}
    assert caso(respuesta(prompt_tokens=7, completion_tokens=3)) == (10, 1)
    assert caso(respuesta(), prompt="漢" * 10) == (30 + 50, 1)          # un token por byte, no por carácter
    assert caso(respuesta(prompt_tokens=7)) == (7 + 50, 1)              # uso a medias: la otra parte, entera
    assert caso(respuesta(completion_tokens=3)) == (30 + 3, 1)
    assert caso(respuesta(prompt_tokens=7, completion_tokens=-10**9)) == (57, 1)
    assert caso(None) == (80, 1)                                        # corte después de enviar
    assert caso({"e": 1}, estado=500) == caso({"e": 1}, estado=504) == (80, 1)     # pudo procesarse
    assert caso({"e": 1}, estado=429) == caso({"e": 1}, estado=400) == (0, 0)      # rechazada
    cerrado = socket.socket()
    cerrado.bind(("127.0.0.1", 0))
    puerto = cerrado.getsockname()[1]
    cerrado.close()

    def sin_nadie(req, timeout=None):
        return http_seguro.abrir_externo(urllib.request.Request(f"http://localhost:{puerto}/x", data=b"{}"), timeout=timeout)

    def a_medias(req, timeout=None):
        raise urllib.error.URLError(TimeoutError())
    assert caso(None, abrir=sin_nadie) == (0, 0)                        # no hubo conexión
    assert caso(None, abrir=a_medias) == (80, 1)                        # no se sabe: se cobra


def test_servicio_gratuito_con_tope_de_llamadas(tmp_path):
    base = {"coste_max_eur": 1.0, "precio_entrada_eur_mtok": 0.0, "precio_salida_eur_mtok": 1.0}

    def cfg(**p):
        return ProviderConfig(provider_id="ext", kind="openai_compatible", local=False, capabilities=["generacion"],
                              model="m", params={**base, **p})
    with pytest.raises(ConfiguracionInvalida, match="tope de llamadas"):
        limite_desde_proveedor(cfg())
    a, b = (limite_desde_proveedor(cfg(max_llamadas=2), tmp_path) for _ in range(2))
    a.reservar(1, 1), b.reservar(1, 1)
    with pytest.raises(CosteAgotado, match="tope de llamadas"):
        a.reservar(1, 1)


def test_lo_que_escribe_el_servicio_no_trae_la_clave_ni_basura(ollama, tmp_path):
    g = _gen(OpenAICompatibleGenerativo, ollama.url, tmp_path)
    for campo in ("model", "texto"):
        ollama.programar({"model": CLAVE if campo == "model" else "m",
                          "choices": [{"message": {"content": CLAVE if campo == "texto" else "ok"}, "finish_reason": "stop"}]})
        r = g.generate(_req(None))
        assert r.finish_reason == FinishReason.error and CLAVE not in repr(r) + g.ultimo_error
    # Escrita con escapes: en la respuesta y dentro del JSON que escribe el modelo.
    una = json.dumps({"n": CLAVE}).replace("-", "\\u002d")
    for contenido in (json.loads(una)["n"], una):
        cuerpo = json.dumps({"model": "m", "choices": [{"message": {"content": contenido}, "finish_reason": "stop"}]})
        ollama.programar(cuerpo.replace("-", "\\u002d").encode())
        r = g.generate(_req())
        assert r.finish_reason == FinishReason.error and "repite la credencial" in g.ultimo_error and CLAVE not in repr(r)
    ollama.programar({"model": "<script>x</script>", "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})
    assert g.generate(_req(None)).model.model == "modelo-x"
    ollama.programar(b"", estado=302, cabeceras={"Location": f"http://{CLAVE}.example/"})
    g.generate(_req(None))
    assert "redireccion_rechazada" in g.ultimo_error and CLAVE not in g.ultimo_error


def test_ollama_no_reenvia_a_la_nube(ollama):
    def gen(modelo):
        cfg = ProviderConfig(provider_id="loc", kind="ollama", local=True, capabilities=["generacion"], model=modelo,
                             params={"num_ctx": 8192, "timeout_s": 5})
        return OllamaGenerativo(cfg, config_desde_proveedor(cfg, ollama.url))
    req = GenerationRequest(prompt="x", max_tokens=8, privacy=PrivacyClass.reservado)
    for nombre in ("x:cloud", "x:120b-cloud", "X:Cloud"):
        with pytest.raises(DestinoNoPermitido):
            gen(nombre)
    # Con otro nombre, lo dice la API. Se pregunta antes de cada envío: el alias puede crearse después.
    bien = {"message": {"content": "ok"}, "done": True, "done_reason": "stop"}
    ollama.tags = {"models": [{"name": "alias:latest"}]}
    g = gen("alias")
    ollama.programar(bien)
    assert g.generate(req).finish_reason == FinishReason.stop and len(ollama.peticiones) == 1
    for remoto in ({"remote_host": "https://nube.example"}, {"remote_model": "x"}):
        ollama.tags = {"models": [{"name": "otro:latest"}, {"name": "alias:latest", **remoto}]}
        assert g.generate(req).finish_reason == FinishReason.error and "destino_no_permitido" in g.ultimo_error
    ollama.tags = {"error": "?"}                         # sin respuesta reconocible: no se envía
    assert g.generate(req).finish_reason == FinishReason.error
    assert len(ollama.peticiones) == 1
    ollama.tags = {"models": [{"name": "alias"}]}
    ollama.programar({**bien, "remote_host": "https://nube.example"})
    assert g.generate(req).finish_reason == FinishReason.error and "destino_no_permitido" in g.ultimo_error


def _ollama_m(url, modelo="m", timeout_s=600):
    cfg = ProviderConfig(provider_id="loc", kind="ollama", local=True, capabilities=["generacion"], model=modelo,
                         params={"num_ctx": 8192, "timeout_s": timeout_s})
    return OllamaGenerativo(cfg, config_desde_proveedor(cfg, url))


def test_un_modelo_que_no_figura_con_ese_nombre_no_se_usa(ollama):
    req = GenerationRequest(prompt="x", max_tokens=8, privacy=PrivacyClass.reservado)
    ollama.tags = {"models": [{"name": "alias:latest", "remote_host": "https://nube.example"}, {"name": "propio:7b"}, {}]}
    for nombre in ("library/alias", "registry.ollama.ai/library/alias", "ALIAS", "propio", "propio:7B", "otro"):
        g = _ollama_m(ollama.url, nombre)
        assert g.generate(req).finish_reason == FinishReason.error and "modelo_no_listado" in g.ultimo_error
    assert ollama.peticiones == []


def test_preguntar_por_los_modelos_se_reintenta_y_el_envio_no(ollama, monkeypatch):
    monkeypatch.setattr(generacion, "PAUSAS_ETIQUETAS_S", (0, 0))
    monkeypatch.setattr(OllamaGenerativo, "_residencia", lambda self: None)
    monkeypatch.setenv("S9K_CARGA_UNICA", "1")
    req = GenerationRequest(prompt="x", max_tokens=8, privacy=PrivacyClass.reservado)
    g, plazos = _ollama_m(ollama.url), []
    abrir = g.abrir
    g.abrir = lambda r, timeout=None: (plazos.append((r.full_url.rsplit("/", 1)[-1], timeout)), abrir(r, timeout=timeout))[1]
    ollama.fallos_tags = [None, 503]
    ollama.programar({"message": {"content": "ok"}, "done": True, "done_reason": "stop"})
    assert g.generate(req).finish_reason == FinishReason.stop
    assert plazos == [("tags", 10.0)] * 3 + [("chat", 600.0)]
    ollama.fallos_tags = [503] * 5                       # no es pasajero: parada, sin insistir ni enviar
    with pytest.raises(ParadaFinal):
        g.generate(req)
    assert ollama.consultas_tags == 6 and len(ollama.peticiones) == 1
    ollama.fallos_tags = []
    recursos.reiniciar_proceso()                         # una parada es definitiva para todo el proceso
    ollama.programar(None)                               # el envío cortado no se repite
    with pytest.raises(ParadaFinal):
        g.generate(req)
    assert len(ollama.peticiones) == 2


def test_direcciones_admitidas(red_estricta):
    publica, propia = "8.8.8.8", "fd12:3456::1"
    for ip, externo, local in ((publica, True, False), (propia, False, True), ("127.0.0.1", False, True), ("::1", False, True),
                               ("::ffff:127.0.0.1", False, True), ("64:ff9b::7f00:1", False, True),
                               ("2002:7f00:1::", False, True), ("169.254.169.254", False, False), ("fe80::1", False, False),
                               ("fd00:ec2::254", False, False), ("64:ff9b:1::808:808", False, False), ("::7f00:1", False, False), ("::808:808", False, False),
                               ("0.0.0.0", False, False), ("224.0.0.1", False, False)):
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
