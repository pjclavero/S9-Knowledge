# -*- coding: utf-8 -*-
"""Carril E · Corregir conocimiento YA APLICADO: planes sellados, sin grafo.

Lo que se fija aqui, con un lector de mentira (`leer(Query) -> [dict]`):

1. cada correccion sale como un PLAN SELLADO VALIDO del contrato
   (`GraphMutationPlan.from_dict`), con decision humana, motivo del catalogo
   cerrado y `expected_version`/`expected_hash` OBSERVADOS;
2. retractar NO borra: cierra con `status`, `valid_to` y motivo, y arrastra la
   arista proyectada (`apply_to_projection`);
3. la entidad retractada arrastra sus hechos vivos DE SU AMBITO y cuenta los
   de otro ambito sin tocarlos;
4. fusionar re-ancla los hechos sobre la superviviente con la identidad del
   motor, cierra los viejos con `superseded_by`, cierra la absorbida y se
   niega a cruzar partidas;
5. el override de visibilidad es `EXPLICIT_VISIBILITY_OVERRIDE` y nada mas;
6. la RESTAURACION de G-1 es una consulta guardada por version/`updated_at`
   y se niega a restaurar a medias.
"""
from __future__ import annotations

import pytest

pytest.importorskip("jsonschema")

from knowledge_v3 import correction_plan as cp  # noqa: E402
from knowledge_v3.contracts.mutation_plan import GraphMutationPlan  # noqa: E402
from knowledge_v3.writer import correction_reasons as motivos  # noqa: E402
from knowledge_v3.writer import cypher  # noqa: E402
from knowledge_v3.writer import rollback  # noqa: E402

WS = "ws-correccion"
NOW = "2026-12-17T10:00:00Z"


def _entidad(eid, nombre, *, partida=None, version=3, **extra):
    return {"entity_id": eid, "workspace": WS, "partida_id": partida, "name": nombre,
            "canonical_name": nombre, "entity_type": "Personaje", "aliases": [],
            "status": "ACTIVE", "version": version, "state_hash": "e" * 64,
            "visibility": "player", "evidence_fragment_ids": ["fragment:e1"], **extra}


def _hecho(aid, sujeto, objeto, *, partida=None, version=0, status="ASSERTED", **extra):
    return {"assertion_id": aid, "workspace": WS, "partida_id": partida,
            "subject_entity_id": sujeto, "object_entity_id": objeto,
            "predicate": "MEMBER_OF", "direction": "SUBJECT_TO_OBJECT", "negated": False,
            "status": status, "version": version, "decision_id": "decision:orig",
            "visibility": "player", "collection_id": "collection:c",
            "evidence_fragment_ids": ["fragment:h1"], **extra}


class Grafo:
    """Responde a las CUATRO lecturas de `correction_plan` y a nada mas."""

    def __init__(self, entidades=(), hechos=(), aristas=None):
        self.entidades = {e["entity_id"]: e for e in entidades}
        self.hechos = {h["assertion_id"]: h for h in hechos}
        self.aristas = dict(aristas or {})  # assertion_id -> proyecciones vivas
        self.consultas: list = []

    def __call__(self, q):
        self.consultas.append(q.cypher)
        c, p = q.cypher, q.params
        assert p.get("ws") == WS, "una lectura de correccion salio de su juego"
        assert "SET " not in c and "CREATE " not in c and "DELETE " not in c, c
        if "labels(n) AS labels" in c:
            e = self.entidades.get(p["id"])
            return [{"props": e, "labels": [cypher.LABEL_ENTITY]}] if e else []
        if "n.assertion_id IN $ids" in c:
            return [{"props": self.hechos[i]} for i in p["ids"] if i in self.hechos]
        if "n.subject_entity_id = $id OR n.object_entity_id = $id" in c:
            return [{"props": h, "proyecciones": self.aristas.get(a, 0)}
                    for a, h in sorted(self.hechos.items())
                    if p["id"] in (h["subject_entity_id"], h["object_entity_id"])]
        if "count(r) AS proyecciones" in c:
            h = self.hechos.get(p["id"])
            return [{"props": h, "proyecciones": self.aristas.get(p["id"], 0)}] if h else []
        raise AssertionError(f"lectura inesperada: {c}")


def _ops(build):
    return build.plan_doc["mutation_operations"]


def _tipos(build):
    return [o["operation_type"] for o in _ops(build)]


def _valido(build):
    GraphMutationPlan.from_dict(build.plan_doc)
    assert build.job_id.startswith(cp.JOB_PREFIX)
    assert cp.es_job_de_correccion(build.job_id)
    assert build.plan_doc["plan_id"] == build.plan_id
    decision = build.plan_doc["decisions"][0]
    assert decision["decision_id"] == build.decision_id
    assert {"LOCAL_APPROVED", "HUMAN_APPROVED", build.reason_code} <= set(decision["reason_codes"])
    for o in _ops(build):
        assert o["idempotency_key"], "seal_plan no derivo la clave"
        if o["expected_state"] != "WOULD_CREATE":
            assert isinstance(o["expected_version"], int), o
            assert o["expected_hash"]["algorithm"] == "sha256", o
    return build


# --- 1-2. retractar un hecho ------------------------------------------------

def test_retractar_un_hecho_lo_cierra_con_motivo_y_arrastra_su_arista():
    g = Grafo([_entidad("entity:a", "A"), _entidad("entity:b", "B")],
              [_hecho("assertion:1", "entity:a", "entity:b")], {"assertion:1": 1})
    b = _valido(cp.build_retract_assertion(leer=g, workspace=WS,
                                           assertion_id="assertion:1", now=NOW))
    assert _tipos(b) == ["SUPERSEDE_ASSERTION"]
    payload = _ops(b)[0]["payload"]
    assert payload["status"] == "RETRACTED" and payload["valid_to"] == NOW
    assert payload["reason_code"] == motivos.OPERATOR_RETRACTION
    assert payload["apply_to_projection"] is True
    assert _ops(b)[0]["expected_version"] == 0
    # El hash esperado es el EFECTIVO: el que el executor recalcula de las
    # propiedades si la asercion no lo guarda.
    from knowledge_v3.writer.state import effective_state_hash
    assert _ops(b)[0]["expected_hash"]["value"] == effective_state_hash(g.hechos["assertion:1"])


def test_un_hecho_sin_arista_no_pide_cerrar_arista():
    g = Grafo(hechos=[_hecho("assertion:1", "entity:a", "entity:b")])
    b = cp.build_retract_assertion(leer=g, workspace=WS, assertion_id="assertion:1", now=NOW)
    assert "apply_to_projection" not in _ops(b)[0]["payload"]


def test_un_motivo_fuera_del_catalogo_no_se_sella():
    g = Grafo(hechos=[_hecho("assertion:1", "entity:a", "entity:b")])
    with pytest.raises(cp.CorrectionError) as e:
        cp.build_retract_assertion(leer=g, workspace=WS, assertion_id="assertion:1",
                                   now=NOW, reason="PORQUE_SI")
    assert e.value.code == "CORRECTION_REASON_NOT_ALLOWED"


@pytest.mark.parametrize("status", ["RETRACTED", "SUPERSEDED"])
def test_lo_ya_cerrado_no_se_vuelve_a_cerrar(status):
    g = Grafo(hechos=[_hecho("assertion:1", "entity:a", "entity:b", status=status)])
    with pytest.raises(cp.CorrectionError) as e:
        cp.build_retract_assertion(leer=g, workspace=WS, assertion_id="assertion:1", now=NOW)
    assert e.value.code == "CORRECTION_TARGET_CLOSED"


def test_lo_que_no_existe_en_este_juego_no_se_corrige():
    with pytest.raises(cp.CorrectionError) as e:
        cp.build_retract_assertion(leer=Grafo(), workspace=WS, assertion_id="assertion:x", now=NOW)
    assert e.value.code == "CORRECTION_TARGET_MISSING"


def test_sin_version_no_hay_control_optimista_y_no_se_corrige():
    e = _entidad("entity:a", "A")
    del e["version"]
    with pytest.raises(cp.CorrectionError) as err:
        cp.build_edit_entity(leer=Grafo([e]), workspace=WS, entity_id="entity:a",
                             now=NOW, name="Otra")
    assert err.value.code == "CORRECTION_TARGET_UNVERSIONED"


# --- 3. retractar una entidad --------------------------------------------------

def test_retractar_una_entidad_arrastra_sus_hechos_de_su_ambito_y_cuenta_los_ajenos():
    g = Grafo(
        [_entidad("entity:a", "A"), _entidad("entity:b", "B")],
        [_hecho("assertion:1", "entity:a", "entity:b"),
         _hecho("assertion:2", "entity:b", "entity:a"),
         _hecho("assertion:3", "entity:a", "entity:b", partida="partida:otra",
                known_from_session=1),
         _hecho("assertion:4", "entity:a", "entity:b", status="RETRACTED")],
        {"assertion:1": 1},
    )
    b = _valido(cp.build_retract_entity(leer=g, workspace=WS, entity_id="entity:a", now=NOW))
    assert _tipos(b) == ["SUPERSEDE_ASSERTION", "SUPERSEDE_ASSERTION", "UPDATE_ENTITY"]
    assert [o["assertion_id"] for o in _ops(b)[:2]] == ["assertion:1", "assertion:2"]
    assert _ops(b)[-1]["target_entity_id"] == "entity:a"
    assert _ops(b)[-1]["payload"]["status"] == "RETRACTED"
    assert _ops(b)[-1]["expected_version"] == 3
    assert b.summary == {"entidad": "entity:a", "hechos_retractados": 2,
                         "hechos_en_otro_ambito": 1}


# --- editar --------------------------------------------------------------------

def test_editar_solo_lleva_lo_que_cambia_y_el_motivo_de_extraccion_corregida():
    g = Grafo([_entidad("entity:a", "Vieja", display_name="Vieja")])
    b = _valido(cp.build_edit_entity(leer=g, workspace=WS, entity_id="entity:a", now=NOW,
                                     name="  Nueva   Nombre ", entity_type="Personaje",
                                     aliases=["x", "x", " y "]))
    assert _tipos(b) == ["UPDATE_ENTITY"]
    payload = _ops(b)[0]["payload"]
    assert payload == {"name": "Nueva Nombre", "canonical_name": "Nueva Nombre",
                       "display_name": "Nueva Nombre", "aliases": ["x", "y"],
                       "reason_code": motivos.CORRECTED_EXTRACTION}
    assert "status" not in payload, "editar no cierra nada"


@pytest.mark.parametrize("kw,codigo", [
    ({"name": "   "}, "CORRECTION_NAME_EMPTY"),
    ({"entity_type": "minuscula"}, "CORRECTION_TYPE_INVALID"),
    ({"entity_type": "Con Espacio"}, "CORRECTION_TYPE_INVALID"),
    ({"name": "A"}, "CORRECTION_NOTHING_TO_DO"),
    ({}, "CORRECTION_NOTHING_TO_DO"),
])
def test_editar_rechaza_lo_invalido_y_lo_vacio(kw, codigo):
    g = Grafo([_entidad("entity:a", "A")])
    with pytest.raises(cp.CorrectionError) as e:
        cp.build_edit_entity(leer=g, workspace=WS, entity_id="entity:a", now=NOW, **kw)
    assert e.value.code == codigo


# --- 5. visibilidad --------------------------------------------------------------

def test_override_de_visibilidad_de_entidad_es_explicito():
    g = Grafo([_entidad("entity:a", "A")])
    b = _valido(cp.build_visibility_override(leer=g, workspace=WS, now=NOW, level="secret",
                                             entity_id="entity:a"))
    assert b.reason_code == motivos.EXPLICIT_VISIBILITY_OVERRIDE
    assert _ops(b)[0]["payload"] == {"visibility_override": "secret",
                                     "reason_code": motivos.EXPLICIT_VISIBILITY_OVERRIDE}


def test_override_de_visibilidad_de_hecho_alcanza_su_arista_y_no_lo_cierra():
    g = Grafo(hechos=[_hecho("assertion:1", "entity:a", "entity:b")], aristas={"assertion:1": 1})
    b = _valido(cp.build_visibility_override(leer=g, workspace=WS, now=NOW, level="narrator",
                                             assertion_id="assertion:1"))
    payload = _ops(b)[0]["payload"]
    assert payload["visibility_override"] == "narrator"
    assert payload["apply_to_projection"] is True
    assert "status" not in payload and "valid_to" not in payload


@pytest.mark.parametrize("nivel,codigo", [("publico", "CORRECTION_VISIBILITY_INVALID"),
                                          ("player", "CORRECTION_NOTHING_TO_DO")])
def test_override_rechaza_niveles_inventados_y_el_mismo_nivel(nivel, codigo):
    g = Grafo([_entidad("entity:a", "A")])
    with pytest.raises(cp.CorrectionError) as e:
        cp.build_visibility_override(leer=g, workspace=WS, now=NOW, level=nivel,
                                     entity_id="entity:a")
    assert e.value.code == codigo


# --- 4. fusionar ------------------------------------------------------------------

def test_fusionar_reancla_cierra_los_viejos_y_la_absorbida():
    g = Grafo(
        [_entidad("entity:a", "Alfa", aliases=["Al"]), _entidad("entity:b", "Beta"),
         _entidad("entity:c", "Gamma")],
        [_hecho("assertion:1", "entity:a", "entity:c"),
         _hecho("assertion:2", "entity:a", "entity:b")],  # bucle tras fusionar
        {"assertion:1": 1, "assertion:2": 1},
    )
    b = _valido(cp.build_merge(leer=g, workspace=WS, absorbed_id="entity:a",
                               survivor_id="entity:b", now=NOW))
    assert cp.tiene_afirmaciones_nuevas(b.plan_doc)
    assert _tipos(b) == ["CREATE_ASSERTION", "PROJECT_RELATION", "SUPERSEDE_ASSERTION",
                         "SUPERSEDE_ASSERTION", "UPDATE_ENTITY", "UPDATE_ENTITY"]
    crea, proyecta, cierra1, cierra2, absorbe, alias = _ops(b)
    assert crea["payload"]["subject_entity_id"] == "entity:b"
    assert crea["payload"]["object_entity_id"] == "entity:c"
    assert "valid_to" not in crea["payload"]
    assert proyecta["assertion_id"] == crea["assertion_id"]
    assert proyecta["target_entity_id"] == "entity:b"
    assert proyecta["expected_version"] == 3
    assert cierra1["assertion_id"] == "assertion:1"
    assert cierra1["payload"]["superseded_by"] == crea["assertion_id"]
    assert cierra2["assertion_id"] == "assertion:2"
    assert "superseded_by" not in cierra2["payload"], "un bucle se cierra sin sucesor"
    assert absorbe["target_entity_id"] == "entity:a"
    assert absorbe["payload"]["status"] == "SUPERSEDED"
    assert absorbe["payload"]["superseded_by"] == "entity:b"
    assert alias["target_entity_id"] == "entity:b"
    assert alias["payload"]["aliases"] == ["Alfa", "Al"]


def test_fusionar_es_determinista_para_el_mismo_estado():
    def _g():
        return Grafo([_entidad("entity:a", "A"), _entidad("entity:b", "B")])
    uno = cp.build_merge(leer=_g(), workspace=WS, absorbed_id="entity:a",
                         survivor_id="entity:b", now=NOW)
    dos = cp.build_merge(leer=_g(), workspace=WS, absorbed_id="entity:a",
                         survivor_id="entity:b", now=NOW)
    assert uno.plan_hash == dos.plan_hash and uno.job_id == dos.job_id


@pytest.mark.parametrize("caso", ["entidades", "hecho"])
def test_fusionar_no_cruza_partidas(caso):
    if caso == "entidades":
        g = Grafo([_entidad("entity:a", "A", partida="partida:1"), _entidad("entity:b", "B")])
    else:
        g = Grafo([_entidad("entity:a", "A"), _entidad("entity:b", "B")],
                  [_hecho("assertion:1", "entity:a", "entity:b", partida="partida:1",
                          known_from_session=2)])
    with pytest.raises(cp.CorrectionError) as e:
        cp.build_merge(leer=g, workspace=WS, absorbed_id="entity:a",
                       survivor_id="entity:b", now=NOW)
    assert e.value.code == "MERGE_SCOPE_MIXED"


def test_fusionar_en_partida_exige_la_sesion_de_revelacion():
    g = Grafo([_entidad("entity:a", "A", partida="partida:1"),
               _entidad("entity:b", "B", partida="partida:1"),
               _entidad("entity:c", "C", partida="partida:1")],
              [_hecho("assertion:1", "entity:a", "entity:c", partida="partida:1")])
    with pytest.raises(cp.CorrectionError) as e:
        cp.build_merge(leer=g, workspace=WS, absorbed_id="entity:a",
                       survivor_id="entity:b", now=NOW)
    assert e.value.code == "MERGE_SESSION_UNKNOWN"


def test_fusionar_consigo_misma_no():
    with pytest.raises(cp.CorrectionError) as e:
        cp.build_merge(leer=Grafo(), workspace=WS, absorbed_id="entity:a",
                       survivor_id="entity:a", now=NOW)
    assert e.value.code == "MERGE_SAME_ENTITY"


def test_las_lecturas_son_solo_lectura_y_de_su_juego():
    g = Grafo([_entidad("entity:a", "A"), _entidad("entity:b", "B")],
              [_hecho("assertion:1", "entity:a", "entity:b")])
    cp.build_merge(leer=g, workspace=WS, absorbed_id="entity:a",
                   survivor_id="entity:b", now=NOW)
    assert g.consultas, "no se leyo el grafo: el plan no esta anclado en lo observado"


# --- catalogo de motivos ---------------------------------------------------------

def test_el_catalogo_de_motivos_es_cerrado():
    assert motivos.reason_for(motivos.ACTION_RETRACT) == motivos.OPERATOR_RETRACTION
    assert motivos.reason_for(motivos.ACTION_VISIBILITY) == motivos.EXPLICIT_VISIBILITY_OVERRIDE
    with pytest.raises(ValueError):
        motivos.reason_for(motivos.ACTION_EDIT, motivos.OPERATOR_RETRACTION)
    with pytest.raises(ValueError):
        motivos.reason_for("BORRAR")


# --- 6. la restauracion de G-1 -----------------------------------------------------

def _restaurar(detail, target="entity:a"):
    return rollback.RollbackInstruction(
        operation_id="op:1", action=rollback.ACTION_RESTORE_PROPERTIES,
        target_id=target, detail=detail)


def _detalle(**over):
    base = {
        "label": cypher.LABEL_ENTITY, "workspace": WS, "partida_id": None,
        "changed": {"status": "RETRACTED", "version": 4, "updated_at": NOW,
                    "state_hash": "f" * 64},
        "restore": {"status": "ACTIVE", "version": 3, "updated_at": "2026-12-01T00:00:00Z",
                    "state_hash": "e" * 64},
    }
    base.update(over)
    return base


def test_la_restauracion_de_un_nodo_esta_guardada_por_version_y_sello():
    q = rollback.restore_properties_query(_restaurar(_detalle()))
    assert "n.version = $guard_version" in q.cypher
    assert "n.updated_at = $guard_updated_at" in q.cypher
    assert "DELETE" not in q.cypher
    assert q.params["guard_version"] == 4
    assert q.params["r_status"] == "ACTIVE" and q.params["r_version"] == 3
    assert "restauradas" in q.cypher


def test_la_restauracion_de_una_arista_va_por_su_clave_y_su_sello():
    q = rollback.restore_properties_query(_restaurar(_detalle(
        kind="RELATIONSHIP", subject="entity:a", predicate="MEMBER_OF", object="entity:b",
        edge_idempotency_key="idem:arista",
        changed={"status": "RETRACTED", "updated_at": NOW},
        restore={"status": None, "updated_at": "2026-12-01T00:00:00Z"},
    ), target=None))
    assert "idempotency_key: $key" in q.cypher and "r.updated_at = $guard_updated_at" in q.cypher
    assert q.params["key"] == "idem:arista" and q.params["r_status"] is None


@pytest.mark.parametrize("over", [
    {"changed": {}},
    {"restore": {"status": "ACTIVE"}},                      # falta el previo de version
    {"changed": {"status": "RETRACTED", "updated_at": NOW}},  # nodo sin version
    {"changed": {"status": "X", "version": 4, "updated_at": NOW, "idempotency_key": "k"},
     "restore": {"status": "Y", "version": 3, "updated_at": NOW, "idempotency_key": None}},
])
def test_la_restauracion_no_se_hace_a_medias(over):
    with pytest.raises(rollback.RollbackNotReconstructible):
        rollback.restore_properties_query(_restaurar(_detalle(**over)))


def test_la_restauracion_sin_ambito_declarado_se_deniega():
    detalle = _detalle()
    del detalle["partida_id"]
    with pytest.raises(rollback.RollbackNotReconstructible):
        rollback.restore_properties_query(_restaurar(detalle))
