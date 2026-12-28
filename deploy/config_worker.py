"""Escribe en la salida la configuración del worker, a partir de la que ya haya. Lo lanza `instalar.sh`; solo biblioteca estándar.

    RAIZ=… ESTADO=… NEO4J_BASE=… python3 config_worker.py /etc/s9-knowledge/worker.json > worker.json.nuevo

Lo que sale de `instalacion.env` manda. Lo demás se conserva si alguien lo cambió, y se avisa: aquí no se sabe por qué lo hizo."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping

#: Los de las mediciones. Van escritos para que se vean y para que un cambio del valor por defecto no cambie una instalación.
MEDIDOS = {"max_caracteres": 1200, "max_caracteres_ventana": 1200, "max_salida_tokens": 3072, "lote_fragmentos": 1, "plazo_s": 7200}
POR_DEFECTO = {"evaluacion": "no-es-evaluacion", "motor": "s9k_engine:crear_motor", "worker_id": "worker-1", **MEDIDOS}


def fundir(anterior: Mapping[str, Any], raiz: str, estado: str, base: str) -> tuple[dict[str, Any], list[str]]:
    """La configuración nueva y los avisos."""
    opciones = {k: v for k, v in (anterior.get("escritor_opciones") or {}).items() if k != "base"}
    de_la_instalacion = {"raiz": raiz, "estado": f"{estado}/ingesta", "proveedores": f"{estado}/proveedores",
                         "escritor_opciones": {**opciones, **({"base": base} if base else {})}}
    avisos = [f"{k}: se cambia por lo que dice instalacion.env (había {json.dumps(anterior[k], ensure_ascii=False)})"
              for k, v in de_la_instalacion.items() if k in anterior and anterior[k] != v]
    for k, v in anterior.items():
        if k in de_la_instalacion or (k in POR_DEFECTO and v == POR_DEFECTO[k]):
            continue
        normal = f"; el valor {'medido' if k in MEDIDOS else 'normal'} es {json.dumps(POR_DEFECTO[k])}" if k in POR_DEFECTO else ""
        avisos.append(f"{k}: se conserva {json.dumps(v, ensure_ascii=False)}, que no puso el instalador{normal}")
    return {**POR_DEFECTO, **anterior, **de_la_instalacion}, avisos


def main() -> int:
    ruta = Path(sys.argv[1])
    try:
        anterior = json.loads(ruta.read_text(encoding="utf-8")) if ruta.exists() else {}
    except ValueError:
        anterior = None
    if not isinstance(anterior, dict):
        print(f"ERROR: {ruta} no es un objeto JSON válido: corrígelo, o quítalo de ahí para empezar con los valores medidos", file=sys.stderr)
        return 1
    cfg, avisos = fundir(anterior, os.environ["RAIZ"], os.environ["ESTADO"], os.environ.get("NEO4J_BASE", ""))
    for a in avisos:
        print(f"AVISO: worker.json, {a}", file=sys.stderr)
    json.dump(cfg, sys.stdout, ensure_ascii=False, indent=1)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
