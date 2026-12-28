"""Almacén en memoria para probar la planificación: aplica el plan entero o nada y comprueba las
mismas unicidades que el esquema de Neo4j y que ningún enlace quede sin extremo."""
from __future__ import annotations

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


def _copia(r: dict) -> dict:
    """Un registro solo lleva valores simples o listas de ellos (`_admisible`): `deepcopy` era casi todo el tiempo."""
    return {k: list(v) if isinstance(v, list) else v for k, v in r.items()}


class _Nodos(dict):
    """Cuenta los cambios: el índice de `_Tx` no puede quedarse viejo si una prueba escribe a mitad de una lectura."""
    cambios = 0

    def __setitem__(self, clave, r) -> None:
        self.cambios += 1
        super().__setitem__(clave, r)

    def __delitem__(self, clave) -> None:
        self.cambios += 1
        super().__delitem__(clave)

    def update(self, *otros, **mas) -> None:
        self.cambios += 1
        super().update(*otros, **mas)


class _Tx:
    """No modifica ningún registro: escribir lo sustituye por otro. Así basta con copiar el diccionario, y al leer nada."""

    def __init__(self, nodos: dict, vault_id: str, fallar: bool) -> None:
        self.nodos, self.vault_id, self.fallar = _Nodos(nodos), vault_id, fallar
        self._por_etiqueta: dict = {}
        self._indexados = -1

    def _de(self, etiqueta):
        if self._indexados != self.nodos.cambios:            # recorrerlos todos en cada lectura era casi todo el tiempo
            self._por_etiqueta, self._indexados = {}, self.nodos.cambios
            for (e, v, _), r in self.nodos.items():
                if v == self.vault_id:
                    self._por_etiqueta.setdefault(e, []).append(r)
        return self._por_etiqueta.get(etiqueta, ())

    def leer(self, etiqueta, ids):
        return [_copia(r) for i in dict.fromkeys(ids) if (r := self.nodos.get((etiqueta, self.vault_id, i))) is not None]

    def buscar(self, etiqueta, campo, valores):
        es_lista, vs = M.BUSQUEDAS[etiqueta][campo], set(valores)
        return [_copia(r) for r in self._de(etiqueta)
                if ((set(r.get(campo) or []) & vs) if es_lista else r.get(campo) in vs)]

    def listar(self, etiqueta):
        assert etiqueta in M.ETIQUETAS
        return sorted((_copia(r) for r in self._de(etiqueta)), key=lambda r: r["id"])

    def ejecutar(self, plan):
        for etiqueta, filas in plan.cambiar.items():
            for ident, props in filas:
                clave = (etiqueta, self.vault_id, ident)
                self.nodos[clave] = _copia({k: v for k, v in {**self.nodos[clave], **props}.items() if v is not None})
        for etiqueta, filas in plan.crear.items():
            for r in filas:
                clave = (etiqueta, self.vault_id, r["id"])
                assert clave not in self.nodos, f"duplicado {clave}"
                self.nodos[clave] = _copia(r)
        for etiqueta, ident in [*((e, i) for e, fs in plan.cambiar.items() for i, _ in fs), *((e, r["id"]) for e, fs in plan.crear.items() for r in fs)]:
            _admisible(etiqueta, self.nodos[(etiqueta, self.vault_id, ident)])
        for etiqueta, grupos in M.UNICAS.items():
            for campos in grupos:
                vistos = [tuple(r[c] for c in campos) for r in self._de(etiqueta) if all(c in r for c in campos)]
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
        tx = _Tx(self.nodos, vault_id, self.fallar)
        ejecutar = tx.ejecutar

        def contar(plan):
            self.escrituras += 1
            ejecutar(plan)
        tx.ejecutar = contar
        r = trabajo(tx)
        self.nodos = dict(tx.nodos)
        return r

    def leer_con(self, vault_id, trabajo):
        return trabajo(_Tx(self.nodos, vault_id, False))

    def volcado(self, vault_id) -> dict:
        return {(e, i): dict(sorted(r.items())) for (e, v, i), r in sorted(self.nodos.items()) if v == vault_id}
