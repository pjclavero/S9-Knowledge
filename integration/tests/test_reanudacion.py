"""Continuación de un trabajo interrumpido: punto de control de respuestas, libro del presupuesto y
diario de llamadas (la caché de respuestas de A vive en su proceso; la persistencia es de B)."""
from __future__ import annotations

import json

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import (FinishReason, GenerationRequest, GenerationResult, ModelRef, ProviderConfig,
                                      Usage)

from s9k_integracion.politica import PoliticaSalida
from s9k_integracion.trazas import (REUTILIZADA_DEL_PUNTO_DE_CONTROL, Opcion, Presupuesto, ProveedorTrazado,
                                    RespuestasPersistentes, Traza)

CFG = ProviderConfig(provider_id="ollama-ia", kind="ollama", local=True, capabilities=["generacion"],
                     model="qwen2.5:7b", params={"num_ctx": 8192})


class Modelo:
    def __init__(self, fin: FinishReason = FinishReason.stop) -> None:
        self.llamadas = 0
        self.fin = fin
        self.ultima_metrica = {"inferencia_s": 10.0, "load_s": 0.0}

    def generate(self, req: GenerationRequest) -> GenerationResult:
        self.llamadas += 1
        return GenerationResult(text='{"ok": 1}', parsed={"ok": 1}, finish_reason=self.fin,
                                model=ModelRef(provider_id="ollama-ia", model="qwen2.5:7b", capability="generacion"),
                                usage=Usage(calls=1, prompt_tokens=7, completion_tokens=3, inference_seconds=10.0))


def _req(prompt: str = "texto") -> GenerationRequest:
    return GenerationRequest(prompt=prompt, max_tokens=64, privacy=PrivacyClass.publico)


def _proveedor(tmp_path, modelo, traza, presupuesto=None):
    return ProveedorTrazado("entidades", [Opcion(CFG, modelo)], politica=PoliticaSalida(), traza=traza,
                            presupuesto=presupuesto, respuestas=RespuestasPersistentes(tmp_path / "respuestas"))


def test_la_continuacion_no_repite_llamadas_ni_consume_presupuesto(tmp_path):
    libro = tmp_path / "presupuesto.json"
    m1 = Modelo()
    p1 = Presupuesto(tope_s=100.0, libro=libro)
    _proveedor(tmp_path, m1, Traza(), p1).generate(_req())
    assert m1.llamadas == 1 and p1.consumido_s == 10.0
    # «Proceso nuevo»: mismo punto de control y mismo libro.
    m2, traza = Modelo(), Traza(diario=tmp_path / "diario.jsonl")
    p2 = Presupuesto(tope_s=100.0, libro=libro)
    prov = _proveedor(tmp_path, m2, traza, p2)
    r = prov.generate(_req())
    assert m2.llamadas == 0 and r.parsed == {"ok": 1}
    assert traza.llamadas[-1].estado == REUTILIZADA_DEL_PUNTO_DE_CONTROL and p2.consumido_s == 10.0
    prov.generate(_req("otro texto"))                 # una petición distinta sí llama
    assert m2.llamadas == 1 and p2.consumido_s == 20.0
    filas = [json.loads(x) for x in (tmp_path / "diario.jsonl").read_text().splitlines()]
    assert [f["estado"] for f in filas] == [REUTILIZADA_DEL_PUNTO_DE_CONTROL, "enviada"]


def test_una_respuesta_cortada_no_se_reutiliza(tmp_path):
    m1 = Modelo(FinishReason.length)
    _proveedor(tmp_path, m1, Traza()).generate(_req())
    m2 = Modelo()
    _proveedor(tmp_path, m2, Traza()).generate(_req())
    assert m2.llamadas == 1


def test_el_libro_del_presupuesto_no_se_reinicia(tmp_path):
    libro = tmp_path / "presupuesto.json"
    p = Presupuesto(tope_s=100.0, libro=libro)
    p.cargar(95.0, 1.0)
    otro = Presupuesto(tope_s=5000.0, libro=libro)        # pedir otro tope no lo amplía
    assert otro.tope_s == 100.0 and otro.consumido_s == 95.0 and otro.restante_s == 5.0
    otro.cargar(6.0, 0.0)
    assert otro.agotado and Presupuesto(tope_s=100.0, libro=libro).agotado
