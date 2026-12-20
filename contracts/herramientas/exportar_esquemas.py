#!/usr/bin/env python3
"""Genera los JSON Schema del contrato desde los modelos (fuente única).

Uso (desde contracts/): python -m herramientas.exportar_esquemas [--comprobar]
Con --comprobar no escribe: sale 1 si los esquemas versionados no coinciden.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]

from s9k_contrato import conocimiento, ejecucion, fuente, publicacion, web

MODELOS = {
    "source_chunk": fuente.SourceChunk,
    "knowledge_batch": conocimiento.KnowledgeBatch,
    "job_progress": ejecucion.JobProgress,
    "publication_receipt": publicacion.PublicationReceipt,
    "correction": publicacion.Correction,
    "entity_card": web.EntityCard,
    "graph_view": web.GraphView,
    # 1.2.0 (B): catálogo, revelaciones, concesiones y decisión de visibilidad.
    "sesion": publicacion.Sesion,
    "grupo": publicacion.Grupo,
    "membresia": publicacion.Membresia,
    "revelacion": publicacion.Revelacion,
    "concesion": publicacion.Concesion,
    "revocacion_concesion": publicacion.RevocacionConcesion,
    "estado_elemento": web.EstadoElemento,
    "contexto_lector": web.ContextoLector,
}
DESTINO = RAIZ / "esquemas" / "v1"


def generar() -> dict[str, str]:
    return {
        nombre: json.dumps(modelo.model_json_schema(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        for nombre, modelo in MODELOS.items()
    }


def main() -> int:
    comprobar = "--comprobar" in sys.argv
    distintos = []
    for nombre, texto in generar().items():
        f = DESTINO / f"{nombre}.schema.json"
        if comprobar:
            if not f.exists() or f.read_text(encoding="utf-8") != texto:
                distintos.append(f.name)
        else:
            DESTINO.mkdir(parents=True, exist_ok=True)
            f.write_text(texto, encoding="utf-8")
    if distintos:
        print("Esquemas desincronizados de los modelos:", ", ".join(distintos))
        return 1
    print("esquemas:", "sincronizados" if comprobar else f"escritos en {DESTINO}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
