"""Mide la capa de lectura con una bóveda sintética (no forma parte de la suite).

Publica con el escritor real un bloque de 50 entidades y 200 afirmaciones (con algo secreto y algo de una
partida) y lo clona cambiando identificadores y nombres hasta el tamaño pedido. Al final mide «ver como», que recorre la bóveda para
quitar lo que a quien mira no se le muestra: con el recorte guardado y sin guardar.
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

from mundo import (ANA, CAMPANA, LECTORES, P1, P1_, T, V, Destinatario, Lote, Mundo, PARTES, Seleccion, derive_id, elemento,  # noqa: E402
                   revelacion, servicio, usr)
from s9k_integracion.escritor import modelo as M  # noqa: E402
from s9k_web.acceso import resolver  # noqa: E402

CATALOGO = (M.BOVEDA, M.AMBITO, M.SESION, M.GRUPO, M.MEMBRESIA)


@contextmanager
def crono(que: str):
    t = time.perf_counter()
    yield
    print(f"{que}: {time.perf_counter() - t:.2f} s", flush=True)


class SinCopias:
    """El almacén de pruebas copia todo en cada lectura; el real, no. Aquí se mide la capa de lectura."""

    def __init__(self, nodos) -> None:
        self.por: dict = {}
        for (e, _, i), r in nodos.items():
            self.por.setdefault(e, {})[i] = r

    def leer(self, etiqueta, ids):
        return [r for i in ids if (r := self.por.get(etiqueta, {}).get(i))]

    def listar(self, etiqueta):
        return list(self.por.get(etiqueta, {}).values())

    def leer_con(self, vault_id, trabajo):
        self.vault_id = vault_id
        return trabajo(self)


def bloque(m: Mundo) -> None:
    for doc, ambito, nivel, desde, n in (("a", None, "general", 0, 30), ("b", None, "secreto", 30, 10), ("c", P1, "partida", 40, 10)):
        l = Lote(f"zz{doc}", doc=f"zz{doc}", nivel=nivel, **({"ambito": ambito} if ambito else {}))
        for i in range(4 * n):
            a, b = f"Nzz{desde + i % n}", f"Nzz{desde + (i % n + i // n + 1) % n}"
            x = l.frase(f"{a} conoce a {b} por {i}")
            l.afirma(l.entidad(a, x), f"conoce_{i // n}", l.entidad(b, x), x, clave=f"zz{doc}{i}")
        m.lote(l)


def secretos_de_arriba(m: Mundo, n: int = 20) -> None:
    """Secretos de la campaña revelados en la partida: quien la dirige no los ve y «ver como» los tiene que quitar."""
    l = Lote("arriba", ambito=CAMPANA, nivel="secreto", doc="arriba")
    for i in range(n):
        l.afirma(l.referir(ANA), f"custodia_{i}", f"el sello {i}", l.frase(f"Ana custodia el sello {i}"), clave=f"arriba{i}")
    m.lote(l)
    for d in (Destinatario(tipo="personaje", id=ANA), Destinatario(tipo="usuario", id=usr("jugador"))):
        m.ok(m.esc.apply_revelation(revelacion(P1, [elemento("afirmacion", derive_id("clm", V, f"arriba{i}")) for i in range(n)], d, 3)))


def medir_ver_como(s, veces: int = 5) -> None:
    for quien, como, nombre in (("director", ANA, "un personaje"), ("director", usr("jugador"), "una persona"),
                                ("general", usr("jugador"), "una persona, sin nada que quitar")):
        usuario, sel = usr(quien), Seleccion(ver_como=como, ambito_id=P1_)
        for vez in ("primera", "segunda"):
            with crono(f"{quien} ve como {nombre}, {vez} apertura y resumen"):
                s.abrir(V, usuario, sel).resumen()
        b = s.publicado(V)
        with crono(f"{quien} ve como {nombre}, {veces} recortes sin guardar"):
            for _ in range(veces):
                b._recuerdos.clear()
                resolver(b, s._directorio, usuario, sel, T)
        with crono(f"{quien} ve como {nombre}, {veces} recortes guardados"):
            for _ in range(veces):
                resolver(b, s._directorio, usuario, sel, T)
        print(f"memoria hasta aquí: {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024} MiB")
    with crono("a quién se puede ver"):
        s.perspectivas(V, usr("director"), P1_)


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
    secretos_de_arriba(m)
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
    medir_ver_como(s)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
