"""Neo4j REAL de pruebas (servicio efímero del CI). Se activa con S9K_NEO4J_PRUEBAS_URL; con
S9K_NEO4J_PRUEBAS_OBLIGATORIAS=1 su ausencia es un fallo, no una omisión.

Nunca toca una base que no sea de pruebas: antes de vaciarla comprueba que todo lo que contiene es
de la bóveda de pruebas. Se conecta sin credenciales (el servicio del CI no tiene autenticación)."""
from __future__ import annotations

import atexit
import functools
import os

import pytest

from escritor_almacen_memoria import FalloInyectado
from escritor_fabrica import V
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.neo4j_almacen import AlmacenNeo4j, PuertoNeo4j, migrar


class AlmacenNeo4jPruebas(AlmacenNeo4j):
    def __init__(self, puerto) -> None:
        super().__init__(puerto)
        self.puerto, self.fallar, self.escrituras = puerto, False, 0

    def en_transaccion(self, vault_id, trabajo):
        def envuelto(tx):
            ejecutar = tx.ejecutar

            def con_fallo(plan):
                self.escrituras += 1
                ejecutar(plan)
                if self.fallar:
                    raise FalloInyectado("fallo después de escribir")
            tx.ejecutar = con_fallo
            return trabajo(tx)
        return super().en_transaccion(vault_id, envuelto)

    def volcado(self, vault_id) -> dict:
        """Todo lo de la bóveda en una sola consulta: se pide después de cada paso."""
        filas = self.puerto.leer(lambda ejecutar: ejecutar(
            "MATCH (n) WHERE n.vault_id = $v RETURN labels(n) AS e, properties(n) AS p", {"v": vault_id}))
        assert all(len(f["e"]) == 1 and f["e"][0] in M.ETIQUETAS for f in filas)
        return {(f["e"][0], f["p"]["id"]): dict(sorted(f["p"].items())) for f in sorted(filas, key=lambda f: (f["e"], f["p"]["id"]))}

    def enlaces(self) -> set:
        q = "MATCH (a)-[r]->(b) RETURN labels(a)[0] AS ea, a.id AS a, type(r) AS t, labels(b)[0] AS eb, b.id AS b"
        return {(r["ea"], r["a"], r["t"], r["eb"], r["b"]) for r in self.puerto.leer(lambda ejecutar: ejecutar(q, {}))}


def abrir_puerto():
    url = os.environ.get("S9K_NEO4J_PRUEBAS_URL")
    if not url:
        if os.environ.get("S9K_NEO4J_PRUEBAS_OBLIGATORIAS") == "1":
            pytest.fail("las pruebas con Neo4j real son obligatorias aquí y falta S9K_NEO4J_PRUEBAS_URL")
        pytest.skip("sin servidor de pruebas (S9K_NEO4J_PRUEBAS_URL)")
    return _puerto(url)


@functools.lru_cache(maxsize=1)
def _puerto(url: str) -> PuertoNeo4j:
    """Un controlador y una migración del esquema para toda la sesión. Que el esquema esté lo comprueba además el
    producto antes de escribir, en cada prueba (`AlmacenNeo4j`)."""
    from neo4j import GraphDatabase

    driver = GraphDatabase.driver(url, auth=None)
    atexit.register(driver.close)
    puerto = PuertoNeo4j(driver)
    vaciar(puerto)                                           # lo que dejara una sesión anterior interrumpida
    migrar(puerto)
    return puerto


def vaciar(puerto) -> None:
    ajenos = puerto.leer(lambda ej: ej("MATCH (n) WHERE n.vault_id IS NULL OR n.vault_id <> $v RETURN count(n) AS n", {"v": V}))
    if ajenos[0]["n"]:
        pytest.fail("la base indicada contiene datos que no son de pruebas: no se toca")
    puerto.escribir(lambda ej: ej("MATCH (n) WHERE n.vault_id = $v DETACH DELETE n", {"v": V}))


def almacen_neo4j():
    puerto = abrir_puerto()
    try:
        yield AlmacenNeo4jPruebas(puerto)
    finally:
        vaciar(puerto)                                       # la siguiente empieza siempre sin datos
