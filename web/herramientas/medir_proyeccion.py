"""Mide la capa de lectura con una bóveda sintética (no forma parte de la suite).

Publica con el escritor real un bloque de 50 entidades y 200 afirmaciones (con algo secreto y algo de una
partida) y lo clona cambiando identificadores y nombres hasta el tamaño pedido.
Uso, desde la raíz: python web/herramientas/medir_proyeccion.py [BLOQUES=100] [LECTOR …]
"""
from __future__ import annotations

import hashlib
import json
import re
import resource
import sys
import time
from contextlib import contextmanager
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(RAIZ / x) for x in ("web", "web/tests", "contracts", "integration", "integration/tests")]

from mundo import AlmacenListable, ANA, LECTORES, P1, V, Lote, Mundo, PARTES, servicio  # noqa: E402
from s9k_integracion.escritor import modelo as M  # noqa: E402

CATALOGO = (M.BOVEDA, M.AMBITO, M.SESION, M.GRUPO, M.MEMBRESIA)


@contextmanager
def crono(que: str):
    t = time.perf_counter()
    yield
    print(f"{que}: {time.perf_counter() - t:.2f} s", flush=True)


class SinCopias(AlmacenListable):
    """El almacén de pruebas copia todo en cada lectura; el real, no. Aquí se mide la capa de lectura."""

    def __init__(self, nodos) -> None:
        super().__init__()
        self.por = {}
        for (e, _, i), r in nodos.items():
            self.por.setdefault(e, {})[i] = r

    @contextmanager
    def lectura(self, vault_id):
        almacen = self

        class Tx:
            def leer(self, etiqueta, ids):
                return [r for i in ids if (r := almacen.por.get(etiqueta, {}).get(i))]

            def listar(self, etiqueta):
                return list(almacen.por.get(etiqueta, {}).values())
        tx = Tx()
        tx.vault_id = vault_id
        yield tx


def bloque(m: Mundo) -> None:
    for doc, ambito, nivel, desde, n in (("a", None, "general", 0, 30), ("b", None, "secreto", 30, 10), ("c", P1, "partida", 40, 10)):
        l = Lote(f"zz{doc}", doc=f"zz{doc}", nivel=nivel, **({"ambito": ambito} if ambito else {}))
        for i in range(4 * n):
            a, b = f"Nzz{desde + i % n}", f"Nzz{desde + (i % n + i // n + 1) % n}"
            x = l.frase(f"{a} conoce a {b} por {i}")
            l.afirma(l.entidad(a, x), f"conoce_{i // n}", l.entidad(b, x), x, clave=f"zz{doc}{i}")
        m.lote(l)


def clonar(m: Mundo, antes: set, veces: int) -> None:
    plantilla = {k: r for k, r in m.almacen.nodos.items() if k not in antes and k[0] not in CATALOGO}
    texto = json.dumps([[list(k), r] for k, r in plantilla.items()], ensure_ascii=False)
    propios = {h for (_, _, i) in plantilla for h in re.findall(r"[0-9a-f]{32,64}", i)}
    trozos = re.split(r"([0-9a-f]{32,64}|zz)", texto)
    for k in range(veces):
        def cambia(t: str) -> str:
            return f"{k}x" if t == "zz" else hashlib.sha256(f"{k}{t}".encode()).hexdigest()[:len(t)] if t in propios else t
        for clave, r in json.loads("".join(cambia(t) for t in trozos)):
            m.almacen.nodos[tuple(clave)] = r
    for clave in plantilla:
        del m.almacen.nodos[clave]


def main() -> int:
    veces = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    m = Mundo(sin=set(PARTES) - {"p1"})
    antes = set(m.almacen.nodos)
    with crono("publicar un bloque"):
        bloque(m)
    with crono(f"clonar {veces} bloques"):
        clonar(m, antes, veces)
    print({e: sum(1 for k in m.almacen.nodos if k[0] == e) for e in (M.ENTIDAD, M.AFIRMACION, M.EVIDENCIA)})
    s = servicio(SinCopias(m.almacen.nodos))
    m.almacen.nodos.clear()
    for nombre in sys.argv[2:] or ("anónimo", "ana", "dirección general"):
        usuario, sel, _ = LECTORES[nombre]
        for vez in ("primera", "segunda"):
            with crono(f"{nombre}, {vez} apertura y resumen"):
                q = s.abrir(V, usuario, sel)
                r = q.resumen()
        with crono(f"{nombre}, buscar + ficha + vecindad, ya abierta"):
            q.buscar("N1x3"), q.ficha(ANA), q.vecindad(ANA, saltos=2)
        print(f"memoria hasta aquí: {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024} MiB")
        print(nombre, r.model_dump(mode="json") if hasattr(r, "model_dump") else r)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
