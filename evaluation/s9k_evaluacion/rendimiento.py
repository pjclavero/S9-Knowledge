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
CA-09 (orden del propietario 20-12-2026 §6): lo decide `comparar_ca09` con la unidad principal,
caracteres de texto fuente de documentos procesados correctamente por hora, sobre el mismo conjunto
de documentos. `comparar_con_base` (fragmentos/hora, tokens/s, s/1000 tokens) queda como diagnóstico.
Sin tolerancia: una tolerancia sería un umbral nuevo y necesita aprobación del propietario.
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
    """Diagnóstico secundario con los `total` de dos `resumen` (no decide CA-09: ver `comparar_ca09`)."""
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


# ============================================================================ CA-09 por documento
# Decisión del propietario (20-12-2026, §6): la unidad principal es **caracteres de texto fuente de los
# documentos procesados correctamente por hora**, sobre el MISMO conjunto de documentos para V3 y el motor
# nuevo. Un documento incompleto o fallido cuenta 0 caracteres. Fragmentos/hora no es la única métrica:
# se informa junto a las demás.

@dataclass(frozen=True)
class DocumentoEvaluado:
    """Un documento del conjunto de evaluación: su texto fuente es el mismo para los dos motores."""
    clave: str            # SHA-256 del documento (sin prefijo)
    caracteres: int
    palabras: int


def conjunto_desde_textos(textos: dict[str, str]) -> dict[str, DocumentoEvaluado]:
    """Conjunto de evaluación a partir del texto fuente de cada documento ({sha256: texto})."""
    import re
    return {k: DocumentoEvaluado(k, len(t), len(re.findall(r"\w+", t))) for k, t in textos.items()}


def completos_desde_lotes(lotes: Iterable, chunks: Iterable) -> dict[str, bool]:
    """¿Se procesó entero cada documento? Sí solo si TODOS sus fragmentos figuran como procesados en
    lotes no fallidos. Un documento con algún fragmento fallido, pendiente o sin lote cuenta como incompleto."""
    por_doc: dict[str, set[str]] = {}
    for c in chunks:
        por_doc.setdefault(str(c.source_hash).removeprefix("sha256:"), set()).add(c.chunk_id)
    hechos: set[str] = set()
    for b in lotes:
        if str(getattr(b.outcome, "value", b.outcome)) == "fallido":
            continue
        hechos |= set(b.chunk_ids_processed)
    return {k: bool(ids) and ids <= hechos for k, ids in por_doc.items()}


def conocimiento_desde_informe(informe: dict, etapa: str = "E4") -> dict:
    """Conocimiento correctamente extraído (predicciones correctas) y aceptado (todo lo que el motor da
    en esa etapa), sumado sobre bóvedas y categorías del informe del comparador."""
    correcto = aceptado = 0
    for bov in informe.get("por_boveda", {}).values():
        for c in bov.get("etapas", {}).get(etapa, {}).values():
            correcto += c.get("tp_prediccion", 0)
            aceptado += c.get("tp_prediccion", 0) + c.get("fp", 0)
    return {"etapa": etapa, "correcto": correcto, "aceptado": aceptado}


def ca09_documentos(medida: Medida, conjunto: dict[str, DocumentoEvaluado], completos: dict[str, bool],
                    conocimiento: dict | None = None) -> dict:
    """Métricas de CA-09 de un motor sobre el conjunto. La hora útil excluye la carga en frío, que se
    informa aparte (igual que fragmentos/hora); también se da con ella incluida."""
    ok = [k for k in sorted(conjunto) if completos.get(k) is True]
    car = sum(conjunto[k].caracteres for k in ok)
    pal = sum(conjunto[k].palabras for k in ok)
    util = medida.segundos_totales - medida.carga_en_frio_s
    por_hora = (lambda x: None if util <= 0 else x / util * 3600)
    return {
        "conjunto": sorted(conjunto),
        "documentos": len(conjunto),
        "documentos_correctos": len(ok),
        "documentos_incompletos_o_fallidos": sorted(set(conjunto) - set(ok)),
        "caracteres_conjunto": sum(d.caracteres for d in conjunto.values()),
        "caracteres_correctos": car,
        "caracteres_correctos_por_hora": por_hora(car),
        "caracteres_correctos_por_hora_con_carga": None if medida.segundos_totales <= 0
        else car / medida.segundos_totales * 3600,
        "palabras_correctas_por_hora": por_hora(pal),
        "segundos_por_documento": None if not conjunto else medida.segundos_totales / len(conjunto),
        "tokens_entrada": medida.tokens_entrada,
        "tokens_salida": medida.tokens_salida,
        "carga_en_frio_s": medida.carga_en_frio_s,
        "inferencia_s": medida.inferencia_s,
        "segundos_totales": medida.segundos_totales,
        **{k: v for k, v in medida.metricas().items() if k != "segundos_sin_carga_en_frio"},
        "conocimiento": conocimiento,
    }


def comparar_ca09(nuevo: dict | None, base: dict | None) -> dict:
    """CA-09 con la unidad principal (dos salidas de `ca09_documentos`). Exige el mismo conjunto de
    documentos; si no, no es comparable."""
    if not nuevo or not base:
        return {"estado": "no evaluable", "motivo": "falta una de las dos mediciones (BASELINE.md §4.1)"}
    if not nuevo.get("conjunto") or nuevo.get("conjunto") != base.get("conjunto"):
        return {"estado": "no evaluable", "motivo": "los dos motores no se midieron sobre el mismo conjunto de documentos"}
    x, y = nuevo.get("caracteres_correctos_por_hora"), base.get("caracteres_correctos_por_hora")
    if x is None or y is None:
        return {"estado": "no evaluable", "motivo": "sin tiempo útil medido"}
    info = {}
    for clave, mayor in (("palabras_correctas_por_hora", True), ("tokens_por_segundo", True),
                         ("segundos_por_1000_tokens_entrada", False), ("fragmentos_por_hora", True)):
        a, b = nuevo.get(clave), base.get(clave)
        info[clave] = {"nuevo": a, "base": b, "no_peor": None if a is None or b is None else (a >= b if mayor else a <= b)}
    return {"estado": "conforme" if x >= y else "no conforme",
            "principal": {"metrica": "caracteres_correctos_por_hora", "nuevo": x, "base": y, "razon": x / y if y else None},
            "informativas": info,
            "conocimiento": {"nuevo": nuevo.get("conocimiento"), "base": base.get("conocimiento")}}
