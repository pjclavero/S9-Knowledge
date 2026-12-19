# -*- coding: utf-8 -*-
"""Carril D · árbol de conocimiento real (`/graph`, `/api/graph`) y su ficha.

  1. `Neo4jGraphProvider.graph` devuelve los NODOS SUELTOS y las relaciones de
     un TIPO NUEVO (sin lista cerrada de tipos en ningún punto del camino);
  2. el serializador y el cliente dan estilo/etiqueta por defecto a lo
     desconocido;
  3. la procedencia de una entidad (`app.services.entity_provenance`) sigue
     la política de docs/v3/64: entidad visible, hecho sólo con TODOS sus
     extremos visibles, sólo vigentes, sólo el fragmento soportante, y 503
     (no «vacío») sin lector;
  4. la ruta `/api/entities/{id}/procedencia` exige rol reviewer;
  5. la ficha enlaza SOLO superficies de corrección que existen y que quien
     mira puede abrir (`app.graph_acceso`).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.providers.neo4j_provider import Neo4jGraphProvider
from app.serializers import serialize_graph

STATIC = Path(__file__).resolve().parents[1] / "app" / "static" / "js"


# --- 1. el proveedor real no cierra tipos ni pierde nodos sueltos ------------

class _Nodo(dict):
    def __init__(self, element_id, **props):
        super().__init__(**props)
        self.element_id = element_id


class _Rel(dict):
    def __init__(self, element_id, tipo, **props):
        super().__init__(**props)
        self.element_id = element_id
        self.type = tipo


class _Sesion:
    def __init__(self, rel_rows, node_rows):
        self._rel, self._node = rel_rows, node_rows

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def run(self, query, params=None):
        return list(self._rel if "-[r]->" in query else self._node)


class _Driver:
    def __init__(self, rel_rows, node_rows):
        self._rows = (rel_rows, node_rows)

    def session(self):
        return _Sesion(*self._rows)


def _proveedor(rel_rows, node_rows):
    p = object.__new__(Neo4jGraphProvider)
    p._driver = _Driver(rel_rows, node_rows)
    return p


def _ent(eid, tipo):
    return _Nodo("4:x:" + eid, entity_id=eid, display_name=eid.title(),
                 entity_type=tipo, workspace="leyenda", visibility="player")


def test_graph_devuelve_nodos_sueltos_y_relaciones_de_tipo_nuevo():
    a, b = _ent("a", "Character"), _ent("b", "TipoInventadoDelPerfil")
    suelto = _ent("suelto", "OtroTipoNuevo")
    rel = _Rel("5:x:r1", "CUSTODIA_EL_SELLO_DE", workspace="leyenda", visibility="player")
    p = _proveedor([{"n": a, "r": rel, "m": b}], [{"n": a}, {"n": b}, {"n": suelto}])
    nodos, aristas = p.graph("leyenda", limit=1000)
    ids = {n["id"] for n in nodos}
    assert ids == {"a", "b", "suelto"}, "se pierde el nodo suelto"
    assert [e["type"] for e in aristas] == ["CUSTODIA_EL_SELLO_DE"]

    cuerpo = serialize_graph("leyenda", nodos, aristas)
    tipos = {n["id"]: n["type_label"] for n in cuerpo["nodes"]}
    assert tipos["suelto"] == "OtroTipoNuevo"  # etiqueta por defecto: el propio tipo
    assert cuerpo["edges"][0]["label"] == "custodia el sello de"


def test_el_cliente_da_color_por_defecto_a_lo_desconocido():
    core = (STATIC / "graph-core.js").read_text(encoding="utf-8")
    assert "DEFAULT_COLOR" in core and "hasOwnProperty.call(TYPE_COLORS, type)" in core
    # Los filtros y la leyenda se construyen con lo recibido, no con una lista.
    assert "function collectEntityTypes(nodes)" in core
    assert "function collectRelationTypes(edges)" in core


# --- 3. procedencia de una entidad ------------------------------------------

class _Prov:
    def __init__(self, visibles, workspaces=("leyenda",)):
        self._v = visibles
        self._ws = list(workspaces)

    def entity(self, eid, **kw):
        return self._v.get(eid)

    def workspaces(self):
        return self._ws


class _Lector:
    def __init__(self, aserciones, fragmentos, fuentes=None, episodios=None):
        self.aserciones, self.fragmentos = aserciones, fragmentos
        self.fuentes, self.episodios = fuentes or {}, episodios or {}
        self.pedidos = []

    def assertions_of_entity(self, ws, eid, limite):
        return self.aserciones

    def fragments_supporting(self, ws, aid):
        self.pedidos.append(aid)
        return self.fragmentos.get(aid, [])

    def source(self, ws, sid):
        return self.fuentes.get(sid)

    def episode(self, ws, epid):
        return self.episodios.get(epid)


def _nodo(eid, nombre):
    return {"id": eid, "entity_id": eid, "label": nombre, "workspace": "leyenda"}


VISIBLES = {"a": _nodo("a", "Tamori"), "b": _nodo("b", "Clan Dragón")}


def _asercion(aid, obj="b", status="ASSERTED"):
    return {"assertion_id": aid, "subject_entity_id": "a", "object_entity_id": obj,
            "predicate": "MEMBER_OF", "negated": False, "status": status}


def test_procedencia_con_documento_pagina_y_cita():
    from app.services.entity_provenance import procedencia_de_entidad

    lector = _Lector(
        [_asercion("as1")],
        {"as1": [{"fragment_id": "f1", "episode_id": "ep1", "source_asset_id": "s1",
                  "literal_text": "Tamori, del Clan Dragón", "page": None}]},
        fuentes={"s1": {"original_name": "Guia del DJ.pdf"}},
        episodios={"ep1": {"page": 9}},
    )
    datos = procedencia_de_entidad(_Prov(VISIBLES), lector, "a")
    assert datos["estado"] == "DISPONIBLE"
    hecho = datos["hechos"][0]
    assert hecho["sujeto"] == "Tamori" and hecho["objeto"] == "Clan Dragón"
    assert hecho["citas"] == [{"documento": "Guia del DJ.pdf", "pagina": 9,
                               "cita": "Tamori, del Clan Dragón"}]


def test_entidad_no_visible_es_none():
    from app.services.entity_provenance import procedencia_de_entidad

    assert procedencia_de_entidad(_Prov(VISIBLES), _Lector([], {}), "oculta") is None


def test_un_extremo_no_visible_retira_el_hecho_sin_pedir_su_evidencia():
    from app.services.entity_provenance import procedencia_de_entidad

    lector = _Lector([_asercion("as1", obj="secreto")], {"as1": [{"literal_text": "x"}]})
    datos = procedencia_de_entidad(_Prov(VISIBLES), lector, "a")
    assert datos["estado"] == "VACIO" and datos["hechos"] == []
    assert lector.pedidos == [], "se pidió la evidencia de un hecho no visible"


def test_solo_hechos_vigentes():
    from app.services.entity_provenance import procedencia_de_entidad

    lector = _Lector([_asercion("as1", status="RETRACTED")], {})
    assert procedencia_de_entidad(_Prov(VISIBLES), lector, "a")["hechos"] == []


def test_sin_lector_es_503_no_vacio():
    from app.services.entity_provenance import procedencia_de_entidad
    from app.services.result_provenance import ProcedenciaNoDisponible

    with pytest.raises(ProcedenciaNoDisponible):
        procedencia_de_entidad(_Prov(VISIBLES), None, "a")


def test_lectura_fallida_es_error_no_cero():
    from app.services.entity_provenance import procedencia_de_entidad

    class _Roto(_Lector):
        def assertions_of_entity(self, *a):
            raise RuntimeError("/srv/ruta/interna")

    datos = procedencia_de_entidad(_Prov(VISIBLES), _Roto([], {}), "a")
    assert datos["estado"] == "ERROR"
    assert "/srv/" not in json.dumps(datos)


def test_workspace_no_autorizado_es_none():
    from app.services.entity_provenance import procedencia_de_entidad

    assert procedencia_de_entidad(_Prov(VISIBLES, workspaces=()), _Lector([], {}), "a") is None


def test_el_lector_no_pide_campos_prohibidos():
    import inspect

    from app.providers import provenance_reader as pr

    fuente = inspect.getsource(pr.ProvenanceReader.assertions_of_entity)
    for campo in pr.CAMPOS_PROHIBIDOS:
        assert f".{campo} " not in fuente and f".{campo}," not in fuente, campo


# --- 4. la ruta exige reviewer ------------------------------------------------

def test_la_ruta_de_procedencia_exige_reviewer():
    import inspect

    from app.routers import readonly

    fuente = inspect.getsource(readonly.api_entity_provenance)
    assert 'require_api_role("reviewer")' in fuente


def test_un_lector_viewer_recibe_403(cliente_lector):
    from app.main import app

    r = cliente_lector(app, role="viewer").get("/api/entities/n_agasha_tamori/procedencia")
    assert r.status_code == 403


# --- 5. corrección: sólo lo que existe y se puede abrir ----------------------

class _Usuario:
    def __init__(self, admin: bool, revisor: bool):
        self._a, self._r = admin, revisor

    def can_access_admin(self):
        return self._a

    def can_see_reviews(self):
        return self._r


def test_correcciones_por_rol_y_hueco(monkeypatch):
    from app import graph_acceso
    from app.main import app

    monkeypatch.setenv("S9K_PANEL_B_ENABLED", "false")
    assert graph_acceso.correcciones_para(app, None) == []
    assert graph_acceso.correcciones_para(app, _Usuario(False, False)) == []
    revisor = [c["clave"] for c in graph_acceso.correcciones_para(app, _Usuario(False, True))]
    assert revisor == ["revision"]
    # Hueco B apagado: ni deshacer ni altas, aunque sea admin.
    admin_off = [c["clave"] for c in graph_acceso.correcciones_para(app, _Usuario(True, True))]
    assert admin_off == ["revision"]
    monkeypatch.setenv("S9K_PANEL_B_ENABLED", "true")
    admin_on = graph_acceso.correcciones_para(app, _Usuario(True, True))
    assert [c["clave"] for c in admin_on] == ["revision", "deshacer", "altas"]
    assert all(c["url"].startswith("/") for c in admin_on)


# --- 6. navegación temporal (`app.graph_temporal`) ----------------------------

def _n(eid, **kw):
    return {"id": eid, **kw}


def test_vista_vigente_oculta_lo_retractado_y_sus_aristas():
    from app import graph_temporal as gt

    nodos = [_n("a"), _n("b", status="RETRACTED", updated_at="2026-11-01T10:00:00Z"),
             _n("c", valid_to="2020-01-01")]
    aristas = [{"id": "r1", "from": "a", "to": "b"}, {"id": "r2", "from": "a", "to": "a"}]
    vivos, vivas = gt.filtrar(nodos, aristas)
    assert [n["id"] for n in vivos] == ["a"]
    assert [e["id"] for e in vivas] == ["r2"]


def test_a_fecha_de_muestra_lo_que_habia_entonces():
    from app import graph_temporal as gt

    nodos = [_n("viejo", created_at="2026-01-01T00:00:00Z"),
             _n("nuevo", created_at="2026-12-01T00:00:00Z"),
             _n("retirado_despues", created_at="2026-01-01T00:00:00Z",
                status="RETRACTED", updated_at="2026-11-15T00:00:00Z"),
             _n("sin_fecha")]
    t = gt.instante_de("2026-06-30")
    ids = [n["id"] for n in gt.filtrar(nodos, [], instante=t)[0]]
    assert ids == ["viejo", "retirado_despues", "sin_fecha"]


def test_cerrado_sin_fecha_se_oculta_siempre():
    from app import graph_temporal as gt

    n = _n("x", status="SUPERSEDED")
    assert gt.vigente(n, None) is False
    assert gt.vigente(n, gt.instante_de("2000-01-01")) is False


def test_hasta_sesion_conserva_la_capa_de_juego():
    from app import graph_temporal as gt

    nodos = [_n("s1", session_index=1), _n("s5", session_index=5), _n("juego")]
    ids = [n["id"] for n in gt.filtrar(nodos, [], hasta_sesion=3)[0]]
    assert ids == ["s1", "juego"]


def test_fecha_ilegible_es_error_declarado():
    from app import graph_temporal as gt

    with pytest.raises(gt.InstanteInvalido):
        gt.instante_de("ayer")
    assert gt.instante_de("") is None


def test_api_graph_rechaza_fecha_invalida_con_400(cliente_lector):
    from app.main import app

    r = cliente_lector(app).get("/api/graph", params={"a_fecha": "no-es-fecha"})
    assert r.status_code == 400
    assert "FECHA_NO_VALIDA" in r.text


def test_api_graph_publica_el_corte_temporal(cliente_lector):
    from app.main import app

    r = cliente_lector(app).get("/api/graph", params={"workspace": "leyenda",
                                                      "a_fecha": "2026-06-30",
                                                      "hasta_sesion": 3})
    assert r.status_code == 200
    assert r.json()["temporal"]["hasta_sesion"] == 3
    assert r.json()["temporal"]["a_fecha"].startswith("2026-06-30")


def test_la_proyeccion_lleva_el_eje_temporal():
    from app.providers.neo4j_provider import _node_to_dict, _rel_to_dict

    nodo = _Nodo("4:x:t", entity_id="t", status="RETRACTED", valid_to="2026-01-01")
    d = _node_to_dict(nodo)
    assert d["status"] == "RETRACTED" and d["valid_to"] == "2026-01-01"
    rel = _rel_to_dict(_Rel("5:x:r", "X", status="SUPERSEDED", created_at="2026-01-01"), "a", "b")
    assert rel["status"] == "SUPERSEDED" and rel["created_at"] == "2026-01-01"


# --- 7. reevaluar: la capacidad de ingesta que ya existe --------------------

def test_reevaluar_solo_admin_con_hueco_b(monkeypatch):
    from app import graph_acceso
    from app.main import app

    monkeypatch.setenv("S9K_PANEL_B_ENABLED", "true")
    assert graph_acceso.reevaluacion_para(app, _Usuario(False, True)) is None
    r = graph_acceso.reevaluacion_para(app, _Usuario(True, True))
    assert r is not None and r["url"].endswith("/ingestas")
    monkeypatch.setenv("S9K_PANEL_B_ENABLED", "false")
    assert graph_acceso.reevaluacion_para(app, _Usuario(True, True)) is None


def test_handles_de_documentos_no_elige_entre_ambiguos(monkeypatch):
    from types import SimpleNamespace

    from app import graph_acceso, sources_catalog

    def _f(handle, nombre, ws):
        return SimpleNamespace(handle=handle, ruta=Path("/x") / nombre,
                               ambito=SimpleNamespace(workspace=ws))

    monkeypatch.setattr(sources_catalog, "listar_fuentes", lambda: [
        _f("h-unico", "manual.pdf", "leyenda"),
        _f("h-a", "repetido.pdf", "leyenda"), _f("h-b", "repetido.pdf", "leyenda"),
        _f("h-otro", "ajeno.pdf", "otro-juego"),
    ])
    out = graph_acceso.handles_de_documentos(
        "leyenda", ["manual.pdf", "repetido.pdf", "ajeno.pdf"])
    assert out == {"manual.pdf": "h-unico"}


def test_la_ficha_del_grafo_pinta_procedencia_y_correccion():
    js = (STATIC / "graph.js").read_text(encoding="utf-8")
    assert "/procedencia" in js
    assert "S9K_GRAPH_ACCESO" in js
    assert "correccionesHtml()" in js
