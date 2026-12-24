"""Registro separado de tiempos y memoria de un trabajo en dos fases (`fases ejecutar` → orquestacion.json).

    python integration/herramientas/registro_tiempos.py <resultados>/orquestacion.json

Por intento: procesamiento documental, OCR, Stanza (carga y análisis), embeddings, carga del modelo generativo,
inferencia (generación y verificación), identidad, total y memoria. Lo que no se midió sale como null, no como 0.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def _ia(r: dict, funcion: str, campo: str):
    f = ((r.get("tiempos") or {}).get("por_funcion_ia") or {}).get(funcion)
    return None if f is None else round(f.get(campo, 0.0), 3)


def fila(x: dict) -> dict:
    r = x.get("resumen") or {}
    t = r.get("tiempos") or {}
    doc = t.get("documental") or r.get("tiempos_documentales") or {}
    diag = r.get("diagnostico_motor") or {}
    grupos = r.get("grupos") or []
    stanza_analisis = (sum(g.get("segundos", 0) for g in grupos if g.get("estado") == "analizado")
                       if x["fase"] == "fase1" else t.get("stanza_analisis_s"))
    return {
        "fase": x["fase"], "intento": x["intento"], "rc": x["rc"], "estado": r.get("estado_trabajo"),
        "procesamiento_documental_s": doc.get("procesamiento_documental_s"), "ocr_s": doc.get("ocr_s"),
        "stanza_carga_s": round(sum((diag.get("carga_segundos") or {}).values()), 3) if diag.get("carga_segundos") else
        (0.0 if x["fase"] == "fase2" else None),
        "stanza_analisis_s": stanza_analisis,
        "grupos_reutilizados": sum(1 for g in grupos if g.get("estado") == "reutilizado") if grupos else None,
        "embeddings_s": (t.get("embeddings") or {}).get("segundos"),
        "carga_modelo_generativo_s": (r.get("presupuesto") or {}).get("carga_s"),
        "inferencia_generacion_s": _ia(r, "entidades", "inferencia_s"),
        "inferencia_verificacion_s": _ia(r, "verificacion", "inferencia_s"),
        "identidad_s": t.get("identidad_s"),
        "respuestas_reutilizadas": (r.get("punto_de_control") or {}).get("reutilizadas"),
        "total_proceso_s": t.get("total_s", r.get("total_s")), "pared_s": x.get("segundos"),
        "memoria_pico_proceso_mib": (r.get("memoria") or {}).get("rss_pico_proceso_mib"),
        "memoria_disponible_antes_mib": x.get("memoria_disponible_antes_mib"),
        "memoria_disponible_despues_mib": x.get("memoria_disponible_despues_mib"),
    }


def main() -> int:
    inf = json.loads(Path(sys.argv[1]).read_text())
    filas = [fila(x) for x in inf.get("intentos", [])]
    print(json.dumps({"estado": inf.get("estado"), "intentos": filas}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
