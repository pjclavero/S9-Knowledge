"""Proyecciones ya calculadas, para no repetir la misma en cada petición.

La clave es el lector COMPLETO (todo su `ContextoLector`: usuario, ámbito, personaje, pertenencias, permisos,
topes y sesión pedida), la bóveda y su revisión: cambiar un permiso, un tope o lo publicado da otra clave.
Además se comprueba que la proyección es de esta misma instantánea, por si una base restaurada repite número
de revisión. Una revisión nueva descarta las proyecciones anteriores de la bóveda."""
from __future__ import annotations

import threading
from collections import OrderedDict

from s9k_contrato.web import ContextoLector

from .instantanea import Instantanea
from .proyeccion import Proyeccion

Clave = tuple[str, int, str]


def clave_de(b: Instantanea, ctx: ContextoLector) -> Clave:
    return b.vault_id, b.revision, ctx.model_dump_json()


class Proyecciones:
    def __init__(self, maximo: int = 4) -> None:
        self._maximo, self._cerrojo = maximo, threading.Lock()
        self._hechas: OrderedDict[Clave, tuple[Instantanea, Proyeccion]] = OrderedDict()
        self._en_curso: dict[Clave, threading.Lock] = {}
        self._con_algo: dict[tuple[Clave, str], tuple[Instantanea, bool]] = {}

    def _guardada(self, clave: Clave, b: Instantanea) -> Proyeccion | None:
        with self._cerrojo:
            par = self._hechas.get(clave)
            if par is None or par[0] is not b:
                return None
            self._hechas.move_to_end(clave)
            return par[1]

    def de(self, b: Instantanea, ctx: ContextoLector) -> Proyeccion:
        """Se comparte entre hilos solo cuando ya está calculada; quien pide la misma a la vez, espera."""
        clave = clave_de(b, ctx)
        if (p := self._guardada(clave, b)) is not None:
            return p
        with self._cerrojo:
            turno = self._en_curso.setdefault(clave, threading.Lock())
        try:
            with turno:
                if (p := self._guardada(clave, b)) is not None:
                    return p
                p = Proyeccion(b, ctx)
                p.calcular()
                with self._cerrojo:
                    for k in [k for k, (otra, _) in self._hechas.items() if k[0] == b.vault_id and otra is not b]:
                        del self._hechas[k]
                    self._hechas[clave] = (b, p)
                    while len(self._hechas) > self._maximo:
                        self._hechas.popitem(last=False)
                return p
        finally:
            with self._cerrojo:
                self._en_curso.pop(clave, None)

    def con_algo_en(self, b: Instantanea, ctx: ContextoLector, ambito_id: str) -> bool:
        """`Proyeccion.con_algo_en`, sin guardar la proyección."""
        clave = (clave_de(b, ctx), ambito_id)
        with self._cerrojo:
            par = self._con_algo.get(clave)
        if par is None or par[0] is not b:
            par = (b, Proyeccion(b, ctx).con_algo_en(ambito_id))
            with self._cerrojo:
                self._con_algo = {k: v for k, v in self._con_algo.items() if k[0][0] != b.vault_id or v[0] is b}
                if len(self._con_algo) >= 1000:
                    self._con_algo.clear()
                self._con_algo[clave] = par
        return par[1]
