"""Almacén en memoria para probar la planificación: aplica el plan entero o nada y comprueba las
mismas unicidades que el esquema de Neo4j y que ningún enlace quede sin extremo."""
from __future__ import annotations

import copy

from s9k_integracion.escritor import modelo as M


class FalloInyectado(RuntimeError):
    pass


def _admisible(etiqueta: str, r: dict) -> None:
    """Lo que Neo4j no guardaría: valores anidados, listas mixtas o textos indexados de más de 8 kB."""
    for k, v in r.items():
        tipos = {type(x) for x in v} if isinstance(v, list) else {type(v)}
        assert tipos <= {str, int, float, bool} and len(tipos) <= 1, f"{etiqueta}.{k}: {v!r}"
    for k in ["id", *M.BUSQUEDAS.get(etiqueta, {})]:
        assert not isinstance(r.get(k), str) or len(r[k].encode()) < 8000, f"{etiqueta}.{k}: demasiado largo para el índice"


class _Tx:
    def __init__(self, nodos: dict, vault_id: str, fallar: bool) -> None:
        self.nodos, self.vault_id, self.fallar = nodos, vault_id, fallar

    def _de(self, etiqueta):
        return (r for (e, v, _), r in self.nodos.items() if e == etiqueta and v == self.vault_id)

    def leer(self, etiqueta, ids):
        return [copy.deepcopy(r) for r in self._de(etiqueta) if r["id"] in set(ids)]

    def buscar(self, etiqueta, campo, valores):
        es_lista, vs = M.BUSQUEDAS[etiqueta][campo], set(valores)
        return [copy.deepcopy(r) for r in self._de(etiqueta)
                if ((set(r.get(campo) or []) & vs) if es_lista else r.get(campo) in vs)]

    def listar(self, etiqueta):
        assert etiqueta in M.ETIQUETAS
        return sorted((copy.deepcopy(r) for r in self._de(etiqueta)), key=lambda r: r["id"])

    def ejecutar(self, plan):
        for etiqueta, filas in plan.cambiar.items():
            for ident, props in filas:
                r = self.nodos[(etiqueta, self.vault_id, ident)]
                r.update(props)
                for k in [k for k, v in r.items() if v is None]:
                    del r[k]
        for etiqueta, filas in plan.crear.items():
            for r in filas:
                clave = (etiqueta, self.vault_id, r["id"])
                assert clave not in self.nodos, f"duplicado {clave}"
                self.nodos[clave] = copy.deepcopy(r)
        for (etiqueta, _, _), r in self.nodos.items():
            _admisible(etiqueta, r)
        for etiqueta, grupos in M.UNICAS.items():
            for campos in grupos:
                vistos = [tuple(r[c] for c in campos) for (e, _, _), r in self.nodos.items()
                          if e == etiqueta and all(c in r for c in campos)]
                assert len(vistos) == len(set(vistos)), f"unicidad violada en {etiqueta}{campos}"
        for e in plan.enlazar:
            for et, i in ((e.de_etiqueta, e.de), (e.a_etiqueta, e.a)):
                assert (et, self.vault_id, i) in self.nodos, f"enlace sin extremo: {e}"
        if self.fallar:
            raise FalloInyectado("fallo después de escribir")


class AlmacenMemoria:
    def __init__(self) -> None:
        self.nodos: dict = {}
        self.fallar = False
        self.escrituras = 0

    def en_transaccion(self, vault_id, trabajo):
        copia = copy.deepcopy(self.nodos)
        tx = _Tx(copia, vault_id, self.fallar)
        ejecutar = tx.ejecutar

        def contar(plan):
            self.escrituras += 1
            ejecutar(plan)
        tx.ejecutar = contar
        r = trabajo(tx)
        self.nodos = copia
        return r

    def leer_con(self, vault_id, trabajo):
        return trabajo(_Tx(copy.deepcopy(self.nodos), vault_id, False))

    def volcado(self, vault_id) -> dict:
        return {(e, i): dict(sorted(r.items())) for (e, v, i), r in sorted(self.nodos.items()) if v == vault_id}
