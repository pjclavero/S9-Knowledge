"""T02-e y T02-g (parte B): finish_reason honesto, privacidad y ProviderSet sin externos."""
from __future__ import annotations

import pytest

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import FinishReason, GenerationRequest, ProviderConfig

from s9k_integracion import generacion
from s9k_integracion.errores import EnvioNoPermitido, ProveedorNoDisponible
from s9k_integracion.generacion import ConfigOllama, OllamaGenerativo
from s9k_integracion.proveedores import construir_proveedores

NUM_CTX = 8192


def _local(**kw) -> ProviderConfig:
    d = dict(provider_id="ollama-local", kind="ollama", local=True, capabilities=["generacion", "verificacion"],
             model="qwen2.5:7b", params={"num_ctx": NUM_CTX, "timeout_s": 5})
    d.update(kw)
    return ProviderConfig.model_validate(d)


def _gen(url, cfg=None, timeout=5.0):
    return OllamaGenerativo(cfg or _local(), ConfigOllama(base_url=url, model="qwen2.5:7b", num_ctx=NUM_CTX, timeout_s=timeout))


def _resp(contenido='{"a": 1}', motivo="stop", done=True, prompt=100):
    return {"model": "qwen2.5:7b", "message": {"role": "assistant", "content": contenido}, "done": done,
            "done_reason": motivo, "prompt_eval_count": prompt, "eval_count": 7,
            "total_duration": 2_000_000_000, "load_duration": 500_000_000}


def _req(**kw):
    d = dict(prompt="extrae", max_tokens=256, privacy=PrivacyClass.privado, json_schema={"type": "object"})
    d.update(kw)
    return GenerationRequest(**d)


def test_respuesta_completa_envia_num_ctx_y_parsea(ollama):
    ollama.programar(_resp())
    r = _gen(ollama.url).generate(_req())
    assert r.finish_reason == FinishReason.stop and r.parsed == {"a": 1}
    opciones = ollama.peticiones[0]["cuerpo"]["options"]
    assert opciones["num_ctx"] == NUM_CTX and opciones["num_predict"] == 256
    assert ollama.peticiones[0]["cuerpo"]["format"] == {"type": "object"}
    assert r.usage.cold_load_seconds == pytest.approx(0.5) and r.usage.prompt_tokens == 100


@pytest.mark.parametrize("cuerpo,estado,esperado", [
    (_resp('{"a": [1, 2', motivo="length"), 200, FinishReason.length),   # salida cortada
    (_resp('{"a": [1, 2'), 200, FinishReason.error),                     # JSON roto con stop
    (_resp("   "), 200, FinishReason.error),                             # salida vacía anómala
    (_resp(done=False), 200, FinishReason.error),                        # no terminada
    (_resp(prompt=NUM_CTX - 10), 200, FinishReason.error),               # posible truncado de entrada
    ({"error": "model not found"}, 200, FinishReason.error),
])
def test_nunca_falso_completo(ollama, cuerpo, estado, esperado):
    ollama.programar(cuerpo, estado=estado)
    g = _gen(ollama.url)
    r = g.generate(_req())
    assert r.finish_reason == esperado
    assert r.parsed is None
    assert g.ultimo_error


def test_redireccion_no_se_sigue(ollama):
    ollama.programar(b"", estado=302, cabeceras={"Location": "http://otro.invalid/api/chat"})
    r = _gen(ollama.url).generate(_req())
    assert r.finish_reason == FinishReason.error and len(ollama.peticiones) == 1


def test_plazo_de_pared(ollama):
    """Una petición que agota el plazo se repite unas pocas veces; con el servidor en pie, falla solo ella."""
    for _ in range(generacion.MAX_INTENTOS_CAIDO):
        ollama.programar(_resp(), espera=1.5)
    g = _gen(ollama.url, timeout=0.3)
    g.pausa_sin_conexion_s = 0
    r = g.generate(_req())             # el servidor responde a lo barato: es esta petición, falla el fragmento
    assert r.finish_reason == FinishReason.error and g.ultimo_error.startswith(generacion.FRAGMENTO_NO_PROCESABLE)
    assert len(ollama.peticiones) == generacion.MAX_INTENTOS_CAIDO


def test_reservado_no_sale_a_externo(ollama):
    externo = _local(provider_id="externo", local=False)
    with pytest.raises(EnvioNoPermitido):
        _gen(ollama.url, cfg=externo).generate(_req(privacy=PrivacyClass.reservado))
    assert ollama.peticiones == []


def test_provider_set_sin_externos_ni_fallback(ollama):
    externo = ProviderConfig(provider_id="externo", kind="openai_compatible", local=False, priority=0,
                             capabilities=["generacion", "verificacion"], model="x", allows_private_data=True)
    emb = ProviderConfig(provider_id="st-local", kind="local_en_proceso", local=True, capabilities=["embeddings"],
                         model="intfloat/multilingual-e5-small")
    ps = construir_proveedores([externo, _local(), emb], endpoints={"ollama-local": ollama.url, "externo": "http://x.invalid"})
    assert ps.generation.proveedor.provider_id == "ollama-local"
    assert ps.verification.proveedor.provider_id == "ollama-local"
    assert ps.embeddings is None and ps.vision is None and ps.reranker is None   # sin config de embeddings
    assert any("externo" in n for n in ps.notas)
    with pytest.raises(ProveedorNoDisponible):
        construir_proveedores([externo], endpoints={"externo": "http://x.invalid"})


def test_sin_num_ctx_explicito_no_se_construye(ollama):
    sin_ctx = _local(params={})
    with pytest.raises(ProveedorNoDisponible):
        construir_proveedores([sin_ctx], endpoints={"ollama-local": ollama.url})
