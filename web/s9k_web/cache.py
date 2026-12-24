"""Proyecciones ya calculadas, para no repetir la misma en cada petición.

La clave es el lector COMPLETO (todo su `ContextoLector`: usuario, ámbito, personaje, pertenencias, permisos,
topes y sesión pedida), la bóveda y su revisión: cambiar un permiso, un tope o lo publicado da otra clave.
Además se comprueba que la proyección es de esta misma instantánea, por si una base restaurada repite número
de revisión. Una revisión nueva descarta las proyecciones anteriores de la bóveda.

El límite es la memoria que ocupan, estimada con una muestra de cada una, y no cuántas son."""
from __future__ import annotations

import sys
import threading
from collections import OrderedDict
from enum import Enum
from typing import Any

from s9k_contrato.web import ContextoLector

from .instantanea import Instantanea
from .proyeccion import Proyeccion

Clave = tuple[str, int, str]


def clave_de(b: Instantanea, ctx: ContextoLector, variante: str = "") -> Clave:
    """`variante`: qué cambia en lo que se lee al ver como otro (`acceso.Lector.leida`)."""
    return b.vault_id, b.revision, f"{ctx.model_dump_json()}{variante}"


CACHE_BYTES = 256 << 20
_MUESTRA = 40


def _peso(o: Any, vistos: set[int]) -> int:
    if id(o) in vistos or isinstance(o, (Enum, type)):
        return 0
    vistos.add(id(o))
    n = sys.getsizeof(o)
    if isinstance(o, dict):
        return n + sum(_peso(k, vistos) + _peso(v, vistos) for k, v in o.items())
    if isinstance(o, (list, tuple, set, frozenset)):
        return n + sum(_peso(x, vistos) for x in o)
    return n + (_peso(vars(o), vistos) if hasattr(o, "__dict__") else 0)


def peso_de(p: Proyeccion) -> int:
    """Memoria aproximada, por lo alto: cuenta también lo que comparte con otras proyecciones."""
    total = 0
    for parte in (p.entidades, p.afirmaciones, p.eventos, p._crudas, p._decisiones, p._de_entidad):
        valores = list(parte.values())
        muestra = valores[:: max(1, len(valores) // _MUESTRA)]
        vistos: set[int] = set()
        total += sys.getsizeof(parte) + (sum(_peso(x, vistos) for x in muestra) * len(valores) // len(muestra) if muestra else 0)
    return total


class Proyecciones:
    def __init__(self, maximo: int = CACHE_BYTES) -> None:
        self._maximo, self._cerrojo = maximo, threading.Lock()
        self._hechas: OrderedDict[Clave, tuple[Instantanea, Proyeccion, int]] = OrderedDict()
        self._en_curso: dict[Clave, threading.Lock] = {}
        self._con_algo: dict[tuple[Clave, str], tuple[Instantanea, bool]] = {}

    def _guardada(self, clave: Clave, b: Instantanea) -> Proyeccion | None:
        with self._cerrojo:
            par = self._hechas.get(clave)
            if par is None or par[0] is not b:
                return None
            self._hechas.move_to_end(clave)
            return par[1]

    def de(self, b: Instantanea, ctx: ContextoLector, leida: Instantanea | None = None, variante: str = "") -> Proyeccion:
        """Se comparte entre hilos solo cuando ya está calculada; quien pide la misma a la vez, espera."""
        clave = clave_de(b, ctx, variante)
        if (p := self._guardada(clave, b)) is not None:
            return p
        with self._cerrojo:
            turno = self._en_curso.setdefault(clave, threading.Lock())
        try:
            with turno:
                if (p := self._guardada(clave, b)) is not None:
                    return p
                p = Proyeccion(leida or b, ctx)
                p.calcular()
                peso = peso_de(p)
                with self._cerrojo:
                    for k in [k for k, (otra, _, _) in self._hechas.items() if k[0] == b.vault_id and otra is not b]:
                        del self._hechas[k]
                    self._hechas[clave] = (b, p, peso)
                    while len(self._hechas) > 1 and sum(x[2] for x in self._hechas.values()) > self._maximo:      # la última, siempre
                        self._hechas.popitem(last=False)
                return p
        finally:
            with self._cerrojo:
                self._en_curso.pop(clave, None)

    def con_algo_en(self, b: Instantanea, ctx: ContextoLector, ambito_id: str, leida: Instantanea | None = None, variante: str = "") -> bool:
        """`Proyeccion.con_algo_en`, sin guardar la proyección."""
        clave = (clave_de(b, ctx, variante), ambito_id)
        with self._cerrojo:
            par = self._con_algo.get(clave)
        if par is None or par[0] is not b:
            par = (b, Proyeccion(leida or b, ctx).con_algo_en(ambito_id))
            with self._cerrojo:
                self._con_algo = {k: v for k, v in self._con_algo.items() if k[0][0] != b.vault_id or v[0] is b}
                if len(self._con_algo) >= 1000:
                    self._con_algo.clear()
                self._con_algo[clave] = par
        return par[1]
