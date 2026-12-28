"""Uso: python -m s9k_evaluacion --gold G.json [...] --lote L.json [...]
          [--chunks C.json ...] [--texto RUTA_DOCUMENTO ...] [--asignar VAULT_LOTE=VAULT_GOLD ...]
          [--minimo 15] [--salida informe.json]

El gold y los documentos están fuera del repositorio (DT-08); el informe también.
Sin juez configurado: los casos que la regla no resuelve quedan pendientes."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from s9k_contrato.fuente import SourceChunk
from s9k_contrato.validacion import cargar_lote

from .comparador import comparar
from .gold import cargar


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="s9k_evaluacion")
    ap.add_argument("--gold", nargs="+", required=True)
    ap.add_argument("--lote", nargs="*", default=[])
    ap.add_argument("--chunks", nargs="*", default=[], help="JSON con un SourceChunk o una lista")
    ap.add_argument("--texto", nargs="*", default=[], help="documentos de texto para recomprobar citas")
    ap.add_argument("--asignar", nargs="*", default=[])
    ap.add_argument("--minimo", type=int, default=15)
    ap.add_argument("--salida")
    a = ap.parse_args(argv)
    golds = cargar(a.gold)
    lotes = [cargar_lote(json.loads(Path(r).read_text(encoding="utf-8"))) for r in a.lote]
    chunks = []
    for r in a.chunks:
        d = json.loads(Path(r).read_text(encoding="utf-8"))
        chunks += [SourceChunk.model_validate(x) for x in (d if isinstance(d, list) else [d])]
    textos = {}
    for r in a.texto:
        datos = Path(r).read_bytes()
        textos[hashlib.sha256(datos).hexdigest()] = datos.decode("utf-8")
    asign = dict(x.split("=", 1) for x in a.asignar)
    inf = comparar(golds, lotes, chunks=chunks, textos=textos, asignacion=asign, minimo=a.minimo)
    salida = json.dumps(inf, ensure_ascii=False, indent=1, default=str)
    if a.salida:
        Path(a.salida).write_text(salida, encoding="utf-8")
    else:
        sys.stdout.write(salida + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
