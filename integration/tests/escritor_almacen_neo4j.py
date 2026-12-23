"""Neo4j REAL de pruebas (servicio efímero del CI). Se activa con S9K_NEO4J_PRUEBAS_URL; con
S9K_NEO4J_PRUEBAS_OBLIGATORIAS=1 su ausencia es un fallo, no una omisión.

Nunca toca una base que no sea de pruebas: antes de vaciarla comprueba que todo lo que contiene es
de la bóveda de pruebas. Se conecta sin credenciales (el servicio del CI no tiene autenticación)."""
from __future__ import annotations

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
        def leer(ejecutar):
            return {(e, r["p"]["id"]): dict(sorted(r["p"].items())) for e in M.ETIQUETAS
                    for r in ejecutar(f"MATCH (n:{e}) WHERE n.vault_id = $v RETURN properties(n) AS p ORDER BY n.id", {"v": vault_id})}
        return self.puerto.leer(leer)

    def enlaces(self) -> set:
        q = "MATCH (a)-[r]->(b) RETURN labels(a)[0] AS ea, a.id AS a, type(r) AS t, labels(b)[0] AS eb, b.id AS b"
        return {(r["ea"], r["a"], r["t"], r["eb"], r["b"]) for r in self.puerto.leer(lambda ejecutar: ejecutar(q, {}))}


def abrir_puerto():
    url = os.environ.get("S9K_NEO4J_PRUEBAS_URL")
    if not url:
        if os.environ.get("S9K_NEO4J_PRUEBAS_OBLIGATORIAS") == "1":
            pytest.fail("las pruebas con Neo4j real son obligatorias aquí y falta S9K_NEO4J_PRUEBAS_URL")
        pytest.skip("sin servidor de pruebas (S9K_NEO4J_PRUEBAS_URL)")
    from neo4j import GraphDatabase

    driver = GraphDatabase.driver(url, auth=None)
    return driver, PuertoNeo4j(driver)


def vaciar(puerto) -> None:
    ajenos = puerto.leer(lambda ej: ej("MATCH (n) WHERE n.vault_id IS NULL OR n.vault_id <> $v RETURN count(n) AS n", {"v": V}))
    if ajenos[0]["n"]:
        pytest.fail("la base indicada contiene datos que no son de pruebas: no se toca")
    puerto.escribir(lambda ej: ej("MATCH (n) WHERE n.vault_id = $v DETACH DELETE n", {"v": V}))


def almacen_neo4j():
    driver, puerto = abrir_puerto()
    try:
        vaciar(puerto)
        migrar(puerto)
        yield AlmacenNeo4jPruebas(puerto)
        vaciar(puerto)
    finally:
        driver.close()
