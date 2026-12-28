"""Da de alta el Ollama de la instalación si nunca ha habido ningún proveedor. A partir de ahí, se administran en la web. Lo lanza `instalar.sh`."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from s9k_integracion.administracion_proveedores import AdministracionProveedores
from s9k_integracion.orden_worker import leer_config

QUIEN, ID = "instalador", "ollama-local"
#: `keep_alive`: Stanza no empieza mientras el modelo siga cargado, así que es también lo que espera cada documento.
PARAMS = {"num_ctx": 8192, "keep_alive": "5m", "timeout_s": 1800, "concurrency": 1, "seed": 0}


def main() -> int:
    p = AdministracionProveedores(leer_config(Path(os.environ["S9K_CONFIG_WORKER"]))["proveedores"])
    hechos = {(x["actor"], x["accion"]) for x in p.auditoria(100_000)}
    if (p.listar() or hechos) and hechos != {(QUIEN, "alta")}:                  # solo el alta: una instalación que se quedó a medias
        print("Los proveedores ya se administran en la web: no se cambian.")
        return 0
    if not p.listar():
        p.alta(QUIEN, {"provider_id": ID, "kind": "ollama", "local": True, "capabilities": ["generacion", "verificacion"],
                       "model": os.environ["S9K_MODELOS_PRODUCTO"],
                       "params": dict(PARAMS)}, base_url=os.environ["S9K_OLLAMA_URL"])
    p.activar(QUIEN, ID, True)
    print("Dado de alta y activado el Ollama de la instalación.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
