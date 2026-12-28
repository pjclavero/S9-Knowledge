"""Ejecución en Neo4j 5: esquema, lecturas y escritura del plan. Ninguna regla de negocio aquí.

- Cypher SIEMPRE con parámetros. Solo se interpolan etiquetas, tipos de relación y propiedades de
  los conjuntos cerrados de `modelo`, comprobados antes.
- `PuertoSesion` es inyectable: el controlador real es `PuertoNeo4j`; este módulo no abre
  conexiones ni conoce direcciones ni credenciales.
- Toda sentencia filtra por `vault_id`. Cada escritura comprueba el número de filas afectadas: si no
  es el esperado, la transacción entera se revierte.

Migración mínima y repetible (`migrar`), con la idea de esquema de
`legacy/v3/data-engine/app/knowledge_v3/writer/schema.py@v3-archivada`: declarar una restricción no
es tenerla, así que se pregunta al servidor antes de escribir.
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Callable, Protocol, Sequence, TypeVar

from ..errores import EsquemaIncompleto
from . import modelo as M
from .estado import Enlace, Plan, Registro

T = TypeVar("T")
#: Ejecuta una sentencia con sus parámetros y devuelve las filas como diccionarios.
Ejecutar = Callable[[str, dict[str, Any]], list[dict[str, Any]]]

VERSION_ESQUEMA = 1
TIPOS_RELACION = frozenset(t for refs in M.REFERENCIAS.values() for t, _ in refs.values())
_IDENT = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


class EscrituraIncoherente(RuntimeError):
    """El servidor no afectó a las filas previstas por el plan: se revierte la transacción."""


class PuertoSesion(Protocol):
    def escribir(self, trabajo: Callable[[Ejecutar], T]) -> T:
        """Una transacción de escritura: confirma si `trabajo` termina, revierte si lanza."""
        ...

    def leer(self, trabajo: Callable[[Ejecutar], T]) -> T: ...


class PuertoNeo4j:
    """Puerto sobre el controlador oficial. Recibe el controlador ya construido por quien lo configura."""

    def __init__(self, driver: Any, database: str | None = None) -> None:
        self._driver, self._database = driver, database

    @staticmethod
    def _ejecutor(tx: Any) -> Ejecutar:
        return lambda cypher, parametros: [r.data() for r in tx.run(cypher, parametros)]

    def escribir(self, trabajo: Callable[[Ejecutar], T]) -> T:
        with self._driver.session(database=self._database) as s:
            return s.execute_write(lambda tx: trabajo(self._ejecutor(tx)))

    def cerrar(self) -> None:
        self._driver.close()

    def leer(self, trabajo: Callable[[Ejecutar], T]) -> T:
        with self._driver.session(database=self._database) as s:
            return s.execute_read(lambda tx: trabajo(self._ejecutor(tx)))


# ----------------------------------------------------------------- identificadores cerrados
def _etiqueta(e: str) -> str:
    if e not in M.ETIQUETAS:
        raise ValueError(f"etiqueta fuera del modelo: {e!r}")
    return e


def _relacion(t: str) -> str:
    if t not in TIPOS_RELACION:
        raise ValueError(f"relación fuera del modelo: {t!r}")
    return t


def _nombre(etiqueta: str, campos: Sequence[str], sufijo: str) -> str:
    n = "_".join([etiqueta.lower(), *campos, sufijo])
    if not _IDENT.match(n):
        raise ValueError(f"nombre de esquema no válido: {n!r}")
    return n


# ----------------------------------------------------------------- esquema
#: Tipo que informa el servidor -> clase de definición.
_CLASES = {"UNIQUENESS": "unica", "NODE_PROPERTY_UNIQUENESS": "unica", "RANGE": "indice"}


def definiciones_esquema() -> dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]]:
    """nombre -> (clase, etiquetas, propiedades)."""
    res: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {}
    for e in M.ETIQUETAS:
        for campos in (("vault_id", "id"), *M.UNICAS.get(e, ())):
            res[_nombre(e, campos, "unico")] = ("unica", (e,), campos)
        unicas = {c[0] for c in M.UNICAS.get(e, ()) if len(c) == 1}
        for campo, es_lista in M.BUSQUEDAS.get(e, {}).items():
            if not es_lista and campo not in unicas:         # una lista no se indexa; una unicidad ya trae índice
                res[_nombre(e, (campo,), "indice")] = ("indice", (e,), ("vault_id", campo))
    return res


def sentencias_esquema() -> dict[str, str]:
    """nombre -> DDL. Todas con IF NOT EXISTS: repetir la migración no cambia nada."""
    ddl: dict[str, str] = {}
    for n, (clase, (e,), campos) in definiciones_esquema().items():
        props = ", ".join(f"n.{c}" for c in campos)
        ddl[n] = f"CREATE CONSTRAINT {n} IF NOT EXISTS FOR (n:{e}) REQUIRE ({props}) IS UNIQUE" if clase == "unica" else \
            f"CREATE INDEX {n} IF NOT EXISTS FOR (n:{e}) ON ({props})"
    return ddl


def _presentes(puerto: PuertoSesion) -> set[str]:
    """Nombres del esquema cuya DEFINICIÓN en el servidor es la esperada: una restricción con el mismo nombre
    sobre otras propiedades no protege nada."""
    def leer(ejecutar: Ejecutar) -> list[dict[str, Any]]:
        return [*ejecutar("SHOW CONSTRAINTS YIELD name, type, labelsOrTypes, properties "
                          "RETURN name, type, labelsOrTypes, properties", {}),
                *ejecutar("SHOW INDEXES YIELD name, type, state, labelsOrTypes, properties, owningConstraint "
                          "WHERE state = 'ONLINE' AND owningConstraint IS NULL RETURN name, type, labelsOrTypes, properties", {})]
    esperado = definiciones_esquema()
    return {r["name"] for r in puerto.leer(leer) if esperado.get(r["name"]) in
            [(clase, tuple(r["labelsOrTypes"] or ()), tuple(r["properties"] or ())) for clase in (_CLASES.get(r["type"]),)]}


def comprobar_esquema(puerto: PuertoSesion) -> None:
    faltan = sorted(set(sentencias_esquema()) - _presentes(puerto))
    if faltan:
        raise EsquemaIncompleto(f"faltan en el servidor, o tienen otra definición: {', '.join(faltan)}. "
                                "Antes de publicar: python -m s9k_integracion.escritor.preparar_esquema")


def migrar(puerto: PuertoSesion) -> list[str]:
    """Aplica lo que falte y devuelve sus nombres (vacío en una segunda ejecución)."""
    faltan = {n: s for n, s in sentencias_esquema().items() if n not in _presentes(puerto)}
    for sentencia in faltan.values():                        # el esquema no se mezcla con datos en una transacción
        puerto.escribir(lambda ejecutar, s=sentencia: ejecutar(s, {}))
    if faltan:
        puerto.leer(lambda ejecutar: ejecutar("CALL db.awaitIndexes(60)", {}))
    comprobar_esquema(puerto)
    return sorted(faltan)


# ----------------------------------------------------------------- lectura y escritura
class _Lectura:
    def __init__(self, ejecutar: Ejecutar, vault_id: str) -> None:
        self._ejecutar, self.vault_id = ejecutar, vault_id

    def leer(self, etiqueta: str, ids: Sequence[str]) -> list[Registro]:
        q = f"MATCH (n:{_etiqueta(etiqueta)}) WHERE n.vault_id = $boveda AND n.id IN $ids RETURN properties(n) AS p"
        return [r["p"] for r in self._ejecutar(q, {"boveda": self.vault_id, "ids": list(ids)})]

    def buscar(self, etiqueta: str, campo: str, valores: Sequence[str]) -> list[Registro]:
        es_lista = M.BUSQUEDAS[_etiqueta(etiqueta)][campo]   # KeyError si el campo no es del modelo
        if es_lista and campo in M.REFERENCIAS.get(etiqueta, {}):
            # Una lista no se indexa, pero esta también está en el grafo como relaciones, y siempre es lo mismo (`Borrador.plan`).
            tipo, destino = M.REFERENCIAS[etiqueta][campo]
            q = (f"MATCH (a:{_etiqueta(destino)}) WHERE a.vault_id = $boveda AND a.id IN $valores "
                 f"MATCH (a)<-[:{_relacion(tipo)}]-(n:{etiqueta}) WHERE n.vault_id = $boveda "
                 "WITH DISTINCT n RETURN properties(n) AS p")
            return [r["p"] for r in self._ejecutar(q, {"boveda": self.vault_id, "valores": list(valores)})]
        cond = f"any(x IN n.{campo} WHERE x IN $valores)" if es_lista else f"n.{campo} IN $valores"
        q = f"MATCH (n:{etiqueta}) WHERE n.vault_id = $boveda AND {cond} RETURN properties(n) AS p"
        return [r["p"] for r in self._ejecutar(q, {"boveda": self.vault_id, "valores": list(valores)})]

    def listar(self, etiqueta: str) -> list[Registro]:
        q = f"MATCH (n:{_etiqueta(etiqueta)}) WHERE n.vault_id = $boveda RETURN properties(n) AS p ORDER BY p.id"
        return [r["p"] for r in self._ejecutar(q, {"boveda": self.vault_id})]


class _Transaccion(_Lectura):
    def bloquear(self) -> bool:
        """Escribir en el nodo de la bóveda toma su bloqueo hasta el final de la transacción: las
        publicaciones de una misma bóveda se suceden y cada una lee lo que dejó la anterior.
        Devuelve si la bóveda aún no tiene ninguna escritura (revisión 0)."""
        r = self._ejecutar(f"MERGE (b:{M.BOVEDA} {{vault_id: $boveda, id: $boveda}}) "
                       "SET b.revision = coalesce(b.revision, 0) RETURN b.revision AS r", {"boveda": self.vault_id})
        return bool(r) and r[0]["r"] == 0

    def soltar_vacia(self) -> None:
        """Una orden que no escribe nada tampoco deja el nodo que solo sirvió para bloquear."""
        self._ejecutar(f"MATCH (b:{M.BOVEDA}) WHERE b.vault_id = $boveda AND b.revision = 0 DELETE b", {"boveda": self.vault_id})

    def _filas(self, q: str, filas: list[Any]) -> None:
        r = self._ejecutar(q, {"boveda": self.vault_id, "filas": filas})
        n = r[0]["n"] if r else 0
        if n != len(filas):
            raise EscrituraIncoherente(f"se esperaban {len(filas)} filas y se afectaron {n}")

    def ejecutar(self, plan: Plan) -> None:
        if plan.vault_id != self.vault_id:
            raise EscrituraIncoherente("el plan es de otra bóveda")
        casar = "MATCH (n:{e}) WHERE n.vault_id = $boveda AND n.id = f.id "
        for etiqueta, filas in plan.cambiar.items():         # 1. se liberan las claves únicas que cambian de dueño
            for campos in M.UNICAS.get(_etiqueta(etiqueta), ()):
                for campo in campos:
                    ids = [{"id": i} for i, p in filas if campo in p]
                    if ids:
                        self._filas(f"UNWIND $filas AS f {casar.format(e=etiqueta)}REMOVE n.{campo} RETURN count(n) AS n", ids)
        for etiqueta, filas in plan.cambiar.items():         # 2. cambios (un valor nulo quita la propiedad)
            self._filas(f"UNWIND $filas AS f {casar.format(e=etiqueta)}SET n += f.props RETURN count(n) AS n",
                        [{"id": i, "props": p} for i, p in filas])
        for etiqueta, filas in plan.crear.items():           # 3. altas: CREATE, para que un duplicado falle
            self._filas(f"UNWIND $filas AS f CREATE (n:{_etiqueta(etiqueta)}) SET n = f RETURN count(n) AS n", filas)
        for clave, filas in _agrupar(plan.desenlazar).items():
            self._filas(_cypher_enlace(*clave, "MATCH (a)-[r:{t}]->(b) DELETE r RETURN count(*) AS n"), filas)
        for clave, filas in _agrupar(plan.enlazar).items():
            self._filas(_cypher_enlace(*clave, "MERGE (a)-[r:{t}]->(b) RETURN count(r) AS n"), filas)


def _agrupar(enlaces: Sequence[Enlace]) -> dict[tuple[str, str, str], list[dict[str, str]]]:
    grupos: dict[tuple[str, str, str], list[dict[str, str]]] = defaultdict(list)
    for e in enlaces:
        grupos[(e.tipo, e.de_etiqueta, e.a_etiqueta)].append({"de": e.de, "a": e.a})
    return grupos


def _cypher_enlace(tipo: str, de: str, a: str, accion: str) -> str:
    return (f"UNWIND $filas AS f MATCH (a:{_etiqueta(de)}) WHERE a.vault_id = $boveda AND a.id = f.de "
            f"MATCH (b:{_etiqueta(a)}) WHERE b.vault_id = $boveda AND b.id = f.a " + accion.format(t=_relacion(tipo)))


class AlmacenNeo4j:
    """`Almacen` del escritor sobre un `PuertoSesion`."""

    def __init__(self, puerto: PuertoSesion) -> None:
        self._puerto, self._comprobado = puerto, False

    def cerrar(self) -> None:
        self._puerto.cerrar()                                # type: ignore[attr-defined]

    def comprobar_esquema(self) -> None:
        comprobar_esquema(self._puerto)

    def preparar_esquema(self) -> list[str]:
        return migrar(self._puerto)

    def en_transaccion(self, vault_id: str, trabajo: Callable[[_Transaccion], T]) -> T:
        if not self._comprobado:
            comprobar_esquema(self._puerto)
            self._comprobado = True

        def dentro(ejecutar: Ejecutar) -> T:
            tx = _Transaccion(ejecutar, vault_id)
            vacia = tx.bloquear()
            r = trabajo(tx)
            if vacia:
                tx.soltar_vacia()
            return r
        return self._puerto.escribir(dentro)

    def leer_con(self, vault_id: str, trabajo: Callable[[_Lectura], T]) -> T:
        """Todas las lecturas de `trabajo` en una sola transacción de lectura."""
        return self._puerto.leer(lambda ejecutar: trabajo(_Lectura(ejecutar, vault_id)))
