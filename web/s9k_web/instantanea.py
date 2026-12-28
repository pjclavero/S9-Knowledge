"""Lo publicado de una bóveda en UNA revisión, en memoria y con índices.

Ofrece las mismas lecturas que `escritor.estado.Borrador` (`nodo`, `buscar`, `precargar`), así que las
funciones de `escritor.lectura` se usan tal cual y no hay una segunda copia de sus reglas.

El escritor cambia `revision` en cada orden que escribe: la revisión identifica la instantánea, que es
la misma para todos los lectores (lo que ve cada uno se decide después, en `proyeccion`).
"""
from __future__ import annotations

import copy
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Hashable, Iterable, Protocol, TypeVar

from s9k_contrato.conocimiento import Claim
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.estado import LecturaEstado

from .errores import NoDisponible

Registro = dict[str, Any]


T = TypeVar("T")


class AlmacenLectura(Protocol):
    def leer_con(self, vault_id: str, trabajo: Callable[[LecturaEstado], T]) -> T: ...


#: Etiquetas que la lectura no necesita. `LOTE` guarda además el lote entero, con lo que no se publicó, y `TEXTO`,
#: huellas de lo oculto.
_SIN_USO = frozenset({M.RECIBO, M.CLASIFICACION, M.BLOQUEO_FUSION, M.CLAVE_HISTORICA, M.LOTE, M.TEXTO})
ETIQUETAS = tuple(e for e in M.ETIQUETAS if e not in _SIN_USO)


class Instantanea:
    RECUERDOS = 32

    def __init__(self, vault_id: str, revision: int, registros: dict[str, list[Registro]]) -> None:
        self.vault_id, self.revision = vault_id, revision
        self._por_id: dict[str, dict[str, Registro]] = {}
        for etiqueta, rs in registros.items():
            if any(r.get("vault_id") != vault_id for r in rs):
                raise ValueError("AISLAMIENTO_BOVEDA: el almacén devolvió un registro de otra bóveda")
            self._por_id[etiqueta] = {r["id"]: r for r in sorted(rs, key=lambda r: r["id"])}
        self._rutas: dict[str, list[Registro]] | None = None
        self._indices: dict[tuple[str, str], dict[str, list[str]]] = {}
        self._claims: dict[str, Claim] = {}
        self._recuerdos: OrderedDict[Hashable, Any] = OrderedDict()
        self._turno = threading.Lock()

    def recordar(self, clave: Hashable, hacer: Callable[[], T]) -> T:
        """Lo que cuesta recorrer la bóveda, una vez por `clave`. Vive lo que esta instantánea: con otra revisión se hace de nuevo. La clave
        tiene que llevar todo lo demás de lo que dependa."""
        with self._turno:
            if clave in self._recuerdos:
                self._recuerdos.move_to_end(clave)
                return self._recuerdos[clave]
        hecho = hacer()                                       # dos a la vez lo hacen dos veces, con el mismo resultado
        with self._turno:
            self._recuerdos[clave] = hecho
            while len(self._recuerdos) > self.RECUERDOS:
                self._recuerdos.popitem(last=False)
        return hecho

    def con(self, cambios: dict[str, list[Registro]]) -> Instantanea:
        """Otra igual, con esos registros en lugar de los suyos."""
        otra = copy.copy(self)
        otra._por_id = {**self._por_id, **{e: {r["id"]: r for r in sorted(rs, key=lambda r: r["id"])} for e, rs in cambios.items()}}
        otra._indices = {k: v for k, v in dict(self._indices).items() if k[0] not in cambios}
        otra._recuerdos, otra._turno = OrderedDict(), threading.Lock()
        return otra

    def claim(self, contenido: str) -> Claim:
        """Interpretada una vez para todos los lectores. No depende de quién lee; no se modifica."""
        c = self._claims.get(contenido)
        if c is None:
            c = self._claims[contenido] = Claim.model_validate_json(contenido)
        return c

    def todos(self, etiqueta: str) -> list[Registro]:
        return list(self._por_id[etiqueta].values())

    def por_ruta(self, ruta: str) -> list[Registro]:
        """Documentos publicados con esa ruta."""
        if self._rutas is None:
            rutas: dict[str, list[Registro]] = {}
            for d in self.todos(M.DOCUMENTO):
                rutas.setdefault(d.get("ruta") or "", []).append(d)
            self._rutas = rutas
        return self._rutas.get(ruta, [])

    # ------------------------------------------------ lecturas de `Borrador`
    def listar(self, etiqueta: str) -> list[Registro]:
        return self.todos(etiqueta)

    def precargar(self, etiqueta: str, ids: Iterable[str]) -> None:
        """Todo está ya cargado."""

    def nodo(self, etiqueta: str, ident: str | None) -> Registro | None:
        return self._por_id[etiqueta].get(ident) if ident is not None else None

    def buscar(self, etiqueta: str, campo: str, valores: Iterable[str]) -> list[Registro]:
        es_lista = M.BUSQUEDAS[etiqueta][campo]
        indice = self._indices.get((etiqueta, campo))
        if indice is None:
            indice = {}
            for i, r in self._por_id[etiqueta].items():
                v = r.get(campo)
                for x in ((v or []) if es_lista else [v] if v is not None else []):
                    indice.setdefault(x, []).append(i)
            self._indices[(etiqueta, campo)] = indice
        ids = {i for v in set(valores) for i in indice.get(v, ())}
        return [self._por_id[etiqueta][i] for i in sorted(ids)]


class Instantaneas:
    """La última instantánea de cada bóveda. Una revisión nueva la sustituye: una concesión revocada deja de abrir nada en la
    consulta siguiente.

    Mientras se ingiere, cada lote cambia la revisión. Para no recargar con cada uno, una lectura puede servirse de la última
    completa durante un rato, pero nunca de una anterior a `revision_exigible`: la última escritura que pudo quitar algo de la
    vista de alguien o que ordenó una persona. La anota el ESCRITOR en `S9KBoveda`, en la misma transacción; si no consta, toda
    revisión es exigible y siempre se sirve lo último."""

    INTENTOS = 3
    MARGEN_S = 30.0                                           # una lectura no recarga antes
    LIMITE_S = 300.0                                          # si no se consigue cargar, hasta cuándo vale la anterior
    PAUSA_S = 5.0                                             # tras no conseguirlo, cuánto se sirve la anterior sin volver a intentarlo

    def __init__(self, almacen: AlmacenLectura, cronometro: Callable[[], float] = time.monotonic) -> None:
        self._almacen, self._cerrojo, self._ultima = almacen, threading.Lock(), {}
        self._turnos: dict[str, threading.Lock] = {}
        self._cronometro, self._al_dia = cronometro, {}       # cuándo se supo por última vez que era la última
        self._fallos: dict[str, float] = {}                   # cuándo falló la última carga, si después no ha ido bien ninguna

    @staticmethod
    def _revision(tx: LecturaEstado) -> int | None:
        r = tx.leer(M.BOVEDA, [tx.vault_id])
        return int(r[0]["revision"]) if r else None

    @staticmethod
    def _marcas(tx: LecturaEstado) -> tuple[int, int] | None:
        """(la última revisión, la más antigua que aún se puede servir)."""
        r = tx.leer(M.BOVEDA, [tx.vault_id])
        if not r:
            return None
        ultima, exigible = int(r[0]["revision"]), r[0].get("revision_exigible")
        return ultima, exigible if type(exigible) is int and 0 <= exigible <= ultima else ultima

    def de(self, vault_id: str, margen_s: float = 0.0, *, respaldo: bool = False) -> Instantanea | None:
        """None si la bóveda no tiene nada publicado. Tras publicar, carga uno y los demás esperan a esa carga. `margen_s`: vale la
        última completa si no tiene más antigüedad. `respaldo`: vale, hasta `LIMITE_S`, si no se consigue cargar la nueva."""
        marcas = self._almacen.leer_con(vault_id, self._marcas)
        if marcas is None:
            return None
        if (ya := self._sin_cargar(vault_id, marcas, margen_s, respaldo)) is not None:
            return ya
        with self._cerrojo:
            turno = self._turnos.setdefault(vault_id, threading.Lock())
        with turno:
            if (margen_s or respaldo) and (ya := self._sin_cargar(vault_id, self._almacen.leer_con(vault_id, self._marcas), margen_s,
                                                                  respaldo)) is not None:
                return ya                                     # la acaba de cargar otro, o acaba de no conseguirlo
            try:
                return self._almacen.leer_con(vault_id, lambda tx: self._cargar(tx, vault_id))
            except NoDisponible:
                with self._cerrojo:
                    self._fallos[vault_id] = self._cronometro()
                # Se vuelve a preguntar: mientras se cargaba pudo cerrarse algo.
                ya = self._servible(vault_id, self._almacen.leer_con(vault_id, self._marcas), self.LIMITE_S) if respaldo else None
                if ya is None:
                    raise
                return ya

    def _sin_cargar(self, vault_id: str, marcas: tuple[int, int] | None, margen_s: float, respaldo: bool) -> Instantanea | None:
        """La que vale sin leer la bóveda entera. Si se acaba de fallar y quien pide acepta el respaldo, se le da ya: volver a intentarlo
        con cada lectura solo carga más el almacén. Nunca una anterior a `revision_exigible`."""
        if (ya := self._servible(vault_id, marcas, margen_s)) is not None or not respaldo:
            return ya
        with self._cerrojo:
            fallo = self._fallos.get(vault_id)
        if fallo is None or self._cronometro() - fallo >= self.PAUSA_S:
            return None
        return self._servible(vault_id, marcas, self.LIMITE_S)

    def _servible(self, vault_id: str, marcas: tuple[int, int] | None, antiguedad_s: float) -> Instantanea | None:
        if marcas is None:
            return None
        ultima, exigible = marcas
        if (ya := self._de_revision(vault_id, ultima)) is not None:
            return ya
        with self._cerrojo:
            ya, al_dia = self._ultima.get(vault_id), self._al_dia.get(vault_id, 0.0)
        if ya is None or not exigible <= ya.revision < ultima:
            return None
        return ya if 0 < antiguedad_s and self._cronometro() - al_dia <= antiguedad_s else None

    def _de_revision(self, vault_id: str, revision: int) -> Instantanea | None:
        with self._cerrojo:
            ya = self._ultima.get(vault_id)
            if ya is not None and ya.revision == revision:
                self._al_dia[vault_id] = self._cronometro()
                return ya
        return None

    def _cargar(self, tx: LecturaEstado, vault_id: str) -> Instantanea | None:
        for _ in range(self.INTENTOS):
            revision = self._revision(tx)
            if revision is None:
                return None
            if (ya := self._de_revision(vault_id, revision)) is not None:
                return ya
            registros = {e: tx.listar(e) for e in ETIQUETAS}
            # Neo4j aísla por lectura confirmada: una transacción puede ver lo que otra confirma a mitad.
            if self._revision(tx) != revision:
                continue
            nueva = Instantanea(vault_id, revision, registros)
            with self._cerrojo:
                self._ultima[vault_id], self._al_dia[vault_id] = nueva, self._cronometro()
                self._fallos.pop(vault_id, None)
            return nueva
        raise NoDisponible
