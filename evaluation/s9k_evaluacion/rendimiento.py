"""Medición de rendimiento para CA-07 y CA-09 (PLAN_DE_PRUEBAS §5 y §6). No ejecuta inferencia.

Fuente de los datos:
- Motor nuevo: `BatchMetrics` de cada `KnowledgeBatch` (contrato): `wall_seconds`,
  fragmentos, y `usage_generation`/`usage_embeddings`/`usage_verification` con
  tokens, segundos de inferencia, **carga en frío aparte** (`cold_load_seconds`,
  que el proveedor local toma de `load_duration` de Ollama), espera, llamadas,
  reintentos y fallos. Un trabajo con continuaciones tiene varios lotes con el
  mismo `job_id`: se suman (el total cuenta continuaciones y fallos).
- Línea base V3: el mismo registro por trabajo (`Medida`), construido desde sus
  registros con los mismos campos, sobre el corpus de calibración y en la misma
  campaña (BASELINE.md §4). Sin línea base medida, CA-09 es «no evaluable».

Métricas (iguales para los dos):
- tiempo por trabajo (total, con carga en frío) y tiempo sin carga en frío;
- carga en frío, por separado y nunca restada en silencio;
- tokens/s de salida = tokens de salida / segundos de inferencia;
- fragmentos por hora = fragmentos procesados / (tiempo total − carga en frío) × 3600;
- segundos por 1000 tokens de entrada = segundos de inferencia / (tokens de entrada / 1000).

CA-07: tiempo total por trabajo ≤ 7200 s (DO-09), incluida la carga en frío.
CA-09: «no peor que la línea base» = fragmentos/hora y tokens/s del motor nuevo
≥ los de la línea base, y s/1000 tokens ≤. Sin tolerancia: una tolerancia sería
un umbral nuevo y necesita aprobación del propietario.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Iterable

PLAZO_TRABAJO_S = 7200


@dataclass
class Medida:
    trabajo: str
    lotes: int = 0
    segundos_totales: float = 0.0
    carga_en_frio_s: float = 0.0
    espera_s: float = 0.0
    inferencia_s: float = 0.0
    fragmentos: int = 0
    fragmentos_fallidos: int = 0
    fragmentos_pendientes: int = 0
    tokens_entrada: int = 0
    tokens_salida: int = 0
    llamadas: int = 0
    reintentos: int = 0
    fallos: int = 0

    def metricas(self) -> dict:
        util = self.segundos_totales - self.carga_en_frio_s
        return {
            "segundos_sin_carga_en_frio": util,
            "tokens_por_segundo": None if self.inferencia_s <= 0 else self.tokens_salida / self.inferencia_s,
            "fragmentos_por_hora": None if util <= 0 else self.fragmentos / util * 3600,
            "segundos_por_1000_tokens_entrada": None if self.tokens_entrada <= 0
            else self.inferencia_s / (self.tokens_entrada / 1000),
        }


def desde_lotes(lotes: Iterable) -> dict[str, Medida]:
    """Agrega `KnowledgeBatch` por `job_id` (continuaciones incluidas)."""
    out: dict[str, Medida] = {}
    for b in lotes:
        m = out.setdefault(b.job_id, Medida(b.job_id))
        x = b.metrics
        m.lotes += 1
        m.segundos_totales += x.wall_seconds
        m.fragmentos += x.chunks_processed
        m.fragmentos_fallidos += x.chunks_failed
        m.fragmentos_pendientes += x.chunks_pending
        for u in (x.usage_generation, x.usage_embeddings, x.usage_verification):
            m.carga_en_frio_s += u.cold_load_seconds
            m.espera_s += u.queue_seconds
            m.inferencia_s += u.inference_seconds
            m.tokens_entrada += u.prompt_tokens
            m.tokens_salida += u.completion_tokens
            m.llamadas += u.calls
            m.reintentos += u.retries
            m.fallos += u.failures
    return out


def resumen(medidas: dict[str, Medida], plazo: float = PLAZO_TRABAJO_S) -> dict:
    trabajos = {}
    total = Medida("total")
    for k, m in sorted(medidas.items()):
        trabajos[k] = {**asdict(m), **m.metricas(), "ca07": "conforme" if m.segundos_totales <= plazo else "no conforme"}
        for campo in asdict(m):
            if campo != "trabajo":
                setattr(total, campo, getattr(total, campo) + getattr(m, campo))
    estado = "no evaluable" if not medidas else (
        "conforme" if all(t["ca07"] == "conforme" for t in trabajos.values()) else "no conforme")
    return {"trabajos": trabajos, "total": {**asdict(total), **total.metricas()},
            "CA-07": {"estado": estado, "plazo_s": plazo,
                      "nota": "tiempo total por trabajo con continuaciones y carga en frío; la carga en frío se informa aparte"}}


def comparar_con_base(nuevo: dict, base: dict | None) -> dict:
    """CA-09 con los `total` de dos `resumen`. Sin línea base medida: no evaluable."""
    if not base:
        return {"estado": "no evaluable", "motivo": "línea base no medida con el mismo método (BASELINE.md §4)"}
    n, b = nuevo["total"], base["total"]
    comps = {}
    for clave, mayor_es_mejor in (("fragmentos_por_hora", True), ("tokens_por_segundo", True),
                                  ("segundos_por_1000_tokens_entrada", False)):
        x, y = n.get(clave), b.get(clave)
        if x is None or y is None:
            comps[clave] = {"nuevo": x, "base": y, "no_peor": None}
        else:
            comps[clave] = {"nuevo": x, "base": y, "razon": x / y if y else None,
                            "no_peor": x >= y if mayor_es_mejor else x <= y}
    vals = [c["no_peor"] for c in comps.values()]
    estado = "no evaluable" if None in vals else ("conforme" if all(vals) else "no conforme")
    return {"estado": estado, "comparacion": comps}
