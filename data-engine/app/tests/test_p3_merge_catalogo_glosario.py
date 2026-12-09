# -*- coding: utf-8 -*-
"""P3 (A12/A47) — lo que el administrador declara en el glosario llega a la
ingesta TAMBIÉN para las entidades que ya están en el grafo.

`ingest_cli.merge_catalogo` descartaba entera toda entrada del catálogo cuyo
`entity_id` ya estaba en el grafo, y el handler del producto siempre abre
driver de lectura: un alias añadido desde la web a una entidad existente no
llegaba nunca al glosario. Estas pruebas fijan el reparto nuevo sin Neo4j; la
prueba por el camino del producto, con Neo4j real, es
`viewer/tests/test_p3_glosario_neo4j_real.py`.
"""
from __future__ import annotations

import pytest

pytest.importorskip("jsonschema")

from knowledge_v3.pipeline import ingest_cli  # noqa: E402

FILA_GRAFO = {
    "entity_id": "entity:clan-grulla",
    "type": "Faction",
    "name": "Clan Grulla",
    "aliases": ["la Grulla"],
    "version": 3,
    "state_hash": "abc",
    "origen": "grafo",
}


def test_los_alias_del_catalogo_se_suman_a_la_entidad_del_grafo():
    declarada = {"entity_id": "entity:clan-grulla", "type": "Faction",
                 "name": "Clan Grulla", "aliases": ["Grulla", "la grulla"]}
    mundo = ingest_cli.merge_catalogo([FILA_GRAFO], [declarada])
    assert mundo == [{**FILA_GRAFO, "aliases": ["la Grulla", "Grulla"]}]
    # Y el resolutor y el glosario los ven.
    catalogo = ingest_cli.build_catalog(mundo, "leyenda")
    entidad = next(iter(catalogo.entities("leyenda")))
    assert "Grulla" in entidad.aliases


def test_la_identidad_la_conserva_el_grafo_y_la_discrepancia_se_declara():
    declarada = {"entity_id": "entity:clan-grulla", "type": "Character",
                 "name": "Grulla Dorada", "aliases": []}
    fila = ingest_cli.merge_catalogo([FILA_GRAFO], [declarada])[0]
    assert (fila["entity_id"], fila["type"], fila["name"], fila["version"],
            fila["state_hash"]) == ("entity:clan-grulla", "Faction", "Clan Grulla", 3, "abc")
    assert fila["aliases"] == ["la Grulla", "Grulla Dorada"]
    assert {d["campo"] for d in fila["discrepancias_con_catalogo"]} == {"type", "name"}


def test_sin_entrada_en_el_catalogo_la_fila_del_grafo_no_cambia_y_lo_ausente_sigue_entrando():
    otra = {"entity_id": "entity:doji-hotaru", "type": "Character", "name": "Doji Hotaru"}
    mundo = ingest_cli.merge_catalogo([FILA_GRAFO], [otra])
    assert mundo == [FILA_GRAFO, otra]
