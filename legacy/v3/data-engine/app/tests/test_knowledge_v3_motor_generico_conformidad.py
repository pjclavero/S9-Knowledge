# -*- coding: utf-8 -*-
"""Revision 1 del motor (17-dic): conformidad con el motor GENERICO.

Fija COMPORTAMIENTO de cada correccion de la revision, una familia por
requisito del operador:

1. prompt NEUTRAL de dominio (novela, historia, mundos reales o ficticios,
   rol) y version 1.5.0;
2. ontologia extensible: subtipos genericos nuevos, predicados de jerarquia,
   tiempo y territorio, y tipo DESCUBIERTO conservado con su etiqueta;
3. atributos de entidad, solo si el texto los respalda literalmente;
4. relacion generica con etiqueta propia (nunca muda) que distingue dos
   relaciones descubiertas entre los mismos extremos;
5. contexto de entidades ya mencionadas entre episodios y fragmentos del
   MISMO documento, sin cruzar documentos;
6. lo descubierto llega al plan del grafo (subtipo, atributos, etiqueta y
   vigencia), sin cambiar nada cuando no existe.

Ninguna prueba relaja un gate: lo que no ancla en el texto se sigue
descartando.
"""
from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Optional

import pytest

pytest.importorskip("jsonschema")

from knowledge_v3 import aceptacion  # noqa: E402
from knowledge_v3.engine.planner import assertion_identity  # noqa: E402
from knowledge_v3.extraction import SemanticEpisodeExtractor  # noqa: E402
from knowledge_v3.extraction.ontology_prompt import (  # noqa: E402
    ONTOLOGY_PROMPT_VERSION,
    SYSTEM_PROMPT,
    compile_ontology,
    render_document_context,
    render_prompt,
)
from knowledge_v3.extraction.provider_port import MockProviderPort  # noqa: E402
from knowledge_v3.generic_ontology import (  # noqa: E402
    CORE_PREDICATES,
    GENERIC_RELATION,
    OTHER_SUBTYPE,
    effective_profile,
    effective_subtype,
    map_entity_type,
)
from knowledge_v3.pipeline import por_lotes  # noqa: E402
from knowledge_v3 import review_export, review_plan  # noqa: E402
from knowledge_v3.engine import planner as planner_module  # noqa: E402
from knowledge_v3.engine.contradiction import (  # noqa: E402
    BatchClaimKey,
    batch_conflicts,
    check_contradictions,
)
from knowledge_v3.engine.ontology import ProfileIndex, canonical_key  # noqa: E402
from knowledge_v3.engine.planner import plan_is_self_consistent  # noqa: E402
from knowledge_v3.engine.snapshot import InMemoryGraphSnapshot, SnapshotAssertion  # noqa: E402
from knowledge_v3.ledger import (  # noqa: E402
    IDENTITY_FIELDS,
    InMemoryLedgerStore,
    TemporalLedger,
    logical_identity,
)
from knowledge_v3.ledger.projection import ProjectedEdge  # noqa: E402
from knowledge_v3.pipeline import bridge, entity_decisions, graph_catalog, ingest_cli  # noqa: E402

from test_knowledge_v3_extraction import make_profile, single_context  # noqa: E402
from test_knowledge_v3_ledger import WORKSPACE as WS_LEDGER, make_assertion  # noqa: E402

TEXT = "Mirena Holt, de cuarenta años, gobierna el puerto de Sauce desde la Gran Sequía."


def _mention(ref, surface, tipo="Character", **extra):
    base = {
        "local_ref": ref,
        "surface": surface,
        "type_candidates": [{"type": tipo, "confidence": 0.9}],
        "evidence_quote": TEXT,
    }
    base.update(extra)
    return base


def _run(payload, *, profile=None, text=TEXT, port=None, extractor=None):
    profile = profile if profile is not None else effective_profile(make_profile())
    ctx, episode = single_context("ep:gen1", text, profile=profile, lexicon=None)
    extractor = extractor or SemanticEpisodeExtractor(
        port or MockProviderPort(handler=lambda request: payload)
    )
    return extractor.extract_episode(ctx, episode), ctx, episode, extractor


def _codes(out):
    return {d.code for d in out.diagnostics}


# ==========================================================================
# 1. Prompt neutral de dominio
# ==========================================================================
class TestPromptNeutral:
    def test_version_del_prompt_subida(self):
        assert ONTOLOGY_PROMPT_VERSION == "1.5.0"

    def test_el_prompt_no_presupone_un_dominio(self):
        assert "partidas de rol." not in SYSTEM_PROMPT
        for dominio in ("novelas", "historica", "reales o ficticios", "juegos de rol"):
            assert dominio in SYSTEM_PROMPT

    def test_pide_atributos_y_relaciones_jerarquicas_y_temporales(self):
        assert "ATRIBUTOS" in SYSTEM_PROMPT and "LITERALMENTE" in SYSTEM_PROMPT
        for clase in ("jerarquicas", "temporales", "territoriales", "familiares"):
            assert clase in SYSTEM_PROMPT

    def test_con_relacion_generica_la_tarea_no_manda_a_abstenciones(self):
        ctx, episode = single_context("ep:p", TEXT, lexicon=None)
        onto = compile_ontology(effective_profile(make_profile()))
        prompt = render_prompt(onto, episode, ctx.index_of(episode))
        assert "NO la mandes a 'abstentions'" in prompt
        assert "relation_label" in prompt

    def test_sin_relacion_generica_la_tarea_conserva_la_abstencion(self):
        ctx, episode = single_context("ep:p", TEXT, lexicon=None)
        onto = compile_ontology(make_profile())
        prompt = render_prompt(onto, episode, ctx.index_of(episode))
        assert "ponla en 'abstentions' con su cita" in prompt

    def test_un_tipo_nuevo_no_se_deja_sin_tipo_por_sistema(self):
        render = compile_ontology(effective_profile(make_profile())).render()
        assert "NO lista cerrada" in render
        assert "tipo permitido mas cercano" in render


# ==========================================================================
# 2. Ontologia extensible
# ==========================================================================
class TestOntologiaExtensible:
    @pytest.mark.parametrize(
        "etiqueta,subtipo,canonico",
        [
            ("familia", "Family", "Faction"),
            ("Imperio", "Government", "Faction"),
            ("religión", "Religion", "Concept"),
            ("mitología", "Belief", "Concept"),
            ("costumbre", "Custom", "Concept"),
            ("título", "Title", "Concept"),
            ("característica", "Attribute", "Concept"),
            ("época", "Period", "Event"),
            ("especie", "Race", "Faction"),
            ("río", "Location", "Location"),
        ],
    )
    def test_subtipos_genericos_nuevos(self, etiqueta, subtipo, canonico):
        m = map_entity_type(etiqueta)
        assert (m.subtype, m.canonical) == (subtipo, canonico)

    def test_el_tipo_desconocido_se_conserva_como_subtipo_propio(self):
        assert effective_subtype(map_entity_type("Nave estelar")) == "Nave estelar"
        assert effective_subtype(map_entity_type("")) == OTHER_SUBTYPE
        assert effective_subtype(map_entity_type("deidad")) == "Deity"

    def test_predicados_de_jerarquia_tiempo_y_territorio(self):
        nombres = {p["predicate"] for p in CORE_PREDICATES}
        for p in ("SUBORDINATE_OF", "SUPERIOR_OF", "HOLDS_TITLE", "SUCCESSOR_OF",
                  "PRECEDES", "FOLLOWS", "BORDERS", "ORIGINATES_FROM",
                  "DESCENDS_FROM", "FRIEND_OF", "PRACTICES"):
            assert p in nombres, p

    def test_el_perfil_generico_efectivo_sigue_validando(self):
        efectivo = effective_profile(make_profile())
        nombres = {p["predicate"] for p in efectivo.predicates}
        assert {"PRECEDES", "BORDERS", GENERIC_RELATION} <= nombres
        for p in efectivo.predicates:
            assert p.get("inverse_of") in (None, *nombres)

    def test_tipo_descubierto_en_la_mencion(self):
        out, *_ = _run({
            "mentions": [_mention("m1", "Mirena Holt", "Concept", type_label="Cartógrafa real")],
            "claims": [], "abstentions": [],
        })
        (m,) = out.mentions
        assert m.best_type() == "Concept"
        assert m.metadata["entity_subtype"] == "Cartógrafa real"
        assert m.metadata["entity_subtype_discovered"] is True


# ==========================================================================
# 3. Atributos literales
# ==========================================================================
class TestAtributos:
    def test_atributo_literal_se_conserva(self):
        out, *_ = _run({
            "mentions": [_mention("m1", "Mirena Holt", attributes=[
                {"name": "edad", "value": "cuarenta años"},
            ])],
            "claims": [], "abstentions": [],
        })
        assert out.mentions[0].metadata["entity_attributes"] == [
            {"name": "edad", "value": "cuarenta años"}]

    def test_atributo_inventado_se_descarta_y_se_dice(self):
        out, *_ = _run({
            "mentions": [_mention("m1", "Mirena Holt", attributes=[
                {"name": "edad", "value": "noventa años"},
                {"name": "ojos", "value": "verdes"},
            ])],
            "claims": [], "abstentions": [],
        })
        assert "entity_attributes" not in out.mentions[0].metadata
        assert "ATTRIBUTE_NOT_GROUNDED" in _codes(out)

    def test_atributos_malformados_no_rompen_la_mencion(self):
        out, *_ = _run({
            "mentions": [_mention("m1", "Mirena Holt", attributes="edad: 40")],
            "claims": [], "abstentions": [],
        })
        assert len(out.mentions) == 1


# ==========================================================================
# 4. Relacion generica con etiqueta propia
# ==========================================================================
def _claim(**over):
    base = {
        "subject_ref": "m1",
        "object_ref": "m2",
        "relation_phrase": "gobierna el puerto de Sauce",
        "predicate_candidates": [{"predicate": GENERIC_RELATION, "confidence": 0.4}],
        "direction_candidates": [{"direction": "SUBJECT_TO_OBJECT", "confidence": 0.8}],
        "evidence_quote": TEXT,
        "negated": False,
        "epistemic_status": "ASSERTED",
        "temporal_expressions": [],
        "temporal_resolution_required": False,
    }
    base.update(over)
    return base


MENCIONES = [_mention("m1", "Mirena Holt"), _mention("m2", "Sauce", "Location")]


class TestRelacionGenericaConNombre:
    def test_sin_etiqueta_se_nombra_con_la_frase_literal(self):
        out, *_ = _run({"mentions": MENCIONES, "claims": [_claim()], "abstentions": []})
        (claim,) = [c for c in out.claims if not c.abstained]
        assert claim.metadata["relation_label"] == "gobierna el puerto de Sauce"
        assert claim.metadata["relation_label_from_phrase"] is True

    def test_frase_inventada_no_da_nombre(self):
        out, *_ = _run({"mentions": MENCIONES,
                        "claims": [_claim(relation_phrase="custodia el faro")],
                        "abstentions": []})
        for claim in out.claims:
            assert "relation_label" not in (claim.metadata or {})

    def test_la_etiqueta_distingue_la_afirmacion_solo_en_la_generica(self):
        base = dict(workspace="ws", collection_id="c", subject_entity_id="a",
                    object_entity_id="b", direction="SUBJECT_TO_OBJECT", negated=False)
        sin = assertion_identity(predicate=GENERIC_RELATION, **base)
        assert assertion_identity(predicate=GENERIC_RELATION, relation_label=None, **base) == sin
        uno = assertion_identity(predicate=GENERIC_RELATION, relation_label="mentor_de", **base)
        otro = assertion_identity(predicate=GENERIC_RELATION, relation_label="rescato_a", **base)
        assert len({sin, uno, otro}) == 3
        especifico = assertion_identity(predicate="MEMBER_OF", **base)
        assert assertion_identity(
            predicate="MEMBER_OF", relation_label="x", **base) == especifico

    def test_la_aceptacion_no_toma_por_duplicadas_dos_relaciones_distintas(self):
        def propuesta(etiqueta):
            return {"resolution": {"subject": "a", "object": "b"},
                    "proposal": {"predicate": GENERIC_RELATION, "direction": "SUBJECT_TO_OBJECT",
                                 "negated": False, "relation_label": etiqueta}}
        clave = aceptacion._clave_de_afirmacion
        assert clave(propuesta("mentor_de"), {}) != clave(propuesta("rescato_a"), {})
        assert clave(propuesta("mentor_de"), {}) == clave(propuesta("mentor_de"), {})


# ==========================================================================
# 5. Contexto entre episodios y fragmentos del mismo documento
# ==========================================================================
class TestContextoDeDocumento:
    def test_bloque_vacio_no_cambia_el_prompt(self):
        assert render_document_context(()) == ""

    def test_deduplica_y_conserva_lo_reciente(self):
        bloque = render_document_context(
            [("Ana", "Character"), ("Sauce", "Location"), ("ana", "Character")],
            max_entities=1,
        )
        assert "ana (Character)" in bloque and "Sauce" not in bloque

    def test_el_episodio_siguiente_ve_lo_ya_mencionado(self):
        puerto = MockProviderPort(handler=lambda request: {
            "mentions": [_mention("m1", "Mirena Holt")], "claims": [], "abstentions": []})
        _out, ctx, episode, extractor = _run(None, port=puerto)
        assert "ENTIDADES YA MENCIONADAS" not in puerto.requests[0].prompt
        extractor.extract_episode(ctx, episode)
        segundo = puerto.requests[-1].prompt
        assert "ENTIDADES YA MENCIONADAS" in segundo
        assert "Mirena Holt (Character)" in segundo

    def test_el_contexto_no_cruza_documentos(self):
        ctx, episode = single_context("ep:aislado", TEXT, lexicon=None,
                                      profile=effective_profile(make_profile()))
        puerto = MockProviderPort(handler=lambda request: {
            "mentions": [], "claims": [], "abstentions": []})
        extractor = SemanticEpisodeExtractor(
            puerto, document_context={"otro-documento": [("Kael Varn", "Character")]})
        extractor.extract_episode(ctx, episode)
        assert "Kael Varn" not in puerto.requests[0].prompt
        sembrado = SemanticEpisodeExtractor(
            puerto, document_context={episode.source_asset_id: [("Kael Varn", "Character")]})
        sembrado.extract_episode(ctx, episode)
        assert "Kael Varn (Character)" in puerto.requests[-1].prompt

    def test_por_lotes_acota_y_siembra_el_contexto(self):
        @dataclass(frozen=True)
        class Cfg:
            document_context: Optional[dict] = None

        largo = [(f"E{i}", None) for i in range(1000)]
        acotado = por_lotes._acotar_contexto({"doc": largo, "vacio": []})
        assert list(acotado) == ["doc"] and acotado["doc"][-1] == ("E999", None)
        assert len(acotado["doc"]) < len(largo)
        sembrado = por_lotes._con_contexto_de_documento(Cfg(), acotado)
        assert sembrado.document_context == acotado

        @dataclass(frozen=True)
        class SinCampo:
            x: int = 1

        assert por_lotes._con_contexto_de_documento(SinCampo(), acotado) == SinCampo()


# ==========================================================================
# 6. Lo descubierto llega al plan del grafo
# ==========================================================================
class TestHastaElGrafo:
    def test_subtipo_y_atributos_de_las_menciones_del_alta(self):
        subtipo, atributos = review_export._subtype_and_attributes([
            {"entity_subtype": "Family", "entity_attributes": [{"name": "lema", "value": "Firmes"}]},
            {"entity_subtype": "Family"},
            {"entity_subtype": "Faction"},
            None,
        ])
        assert subtipo == "Family"
        assert atributos == ["lema: Firmes"]
        assert review_export._subtype_and_attributes([{"entity_subtype": "Other"}]) == (None, [])

    def test_la_etiqueta_solo_viaja_con_la_generica(self):
        claim = {"metadata": {"relation_label": "mentor_de"}}
        assert review_export._relation_label_of(claim, GENERIC_RELATION) == "mentor_de"
        assert review_export._relation_label_of(claim, "MEMBER_OF") is None
        assert review_plan.relation_label_of({"relation_label": "mentor_de"}, GENERIC_RELATION) \
            == "mentor_de"
        assert review_plan.relation_label_of({"relation_label": "x"}, "LEADS") is None
        assert review_plan._con_etiqueta({"a": 1}, None) == {"a": 1}
        assert review_plan._con_etiqueta({"a": 1}, "y") == {"a": 1, "relation_label": "y"}

    def test_la_vigencia_resuelta_viaja_y_no_se_inventa(self):
        @dataclass
        class Temporal:
            valid_from: Optional[str] = "1041"
            valid_to: Optional[str] = None
            event_time: Optional[str] = None
            state: str = "UNKNOWN"
            calendar_id: Optional[str] = None

        @dataclass
        class Decision:
            temporal: object = None

        assert review_export._temporal_of(Decision(Temporal())) == {"valid_from": "1041"}
        assert review_export._temporal_of(Decision(None)) is None
        propuesta = {"proposal": {"temporal": {"valid_from": "1041", "basura": "x"}}}
        assert review_plan._vigencia(propuesta) == {"valid_from": "1041"}
        assert review_plan._vigencia({"proposal": {}}) == {}


# ==========================================================================
# 7. La etiqueta de la relacion generica llega al SNAPSHOT y a la comparacion
# ==========================================================================
#: Dos `RELATED_TO` con distinta etiqueta entre los mismos extremos son dos
#: relaciones. Antes, la etiqueta entraba en el `assertion_id` pero no en el
#: snapshot del motor: la segunda, en una corrida posterior, caia como
#: `ALREADY_ASSERTED` y no se escribia nunca.
A, B = "entity:a", "entity:b"
S2O = "SUBJECT_TO_OBJECT"


def _indice():
    return ProfileIndex(effective_profile(make_profile()))


def _generica_vigente(etiqueta, *, negated=False):
    return SnapshotAssertion(
        assertion_id=f"assertion:{etiqueta or 'sin-etiqueta'}",
        subject_entity_id=A, object_entity_id=B, predicate=GENERIC_RELATION,
        direction=S2O, negated=negated, status="ASSERTED", state="ACTIVE",
        relation_label=etiqueta,
    )


def _comparar(snapshot_assertions, etiqueta, *, negated=False):
    snap = InMemoryGraphSnapshot.build("snap:t", "ws", assertions=snapshot_assertions)
    return check_contradictions(
        _indice(), snap, A, B, GENERIC_RELATION, S2O, negated, relation_label=etiqueta)


class TestEtiquetaEnElSnapshot:
    def test_otra_etiqueta_no_es_ya_afirmada(self):
        out = _comparar([_generica_vigente("mentor_de")], "rescato_a")
        assert out.duplicate_of is None
        assert out.conflicts == ()
        assert out.findings == ()

    def test_la_misma_etiqueta_sigue_siendo_ya_afirmada(self):
        vigente = _generica_vigente("mentor_de")
        out = _comparar([vigente], "mentor_de")
        assert out.duplicate_of == vigente
        assert [f.code for f in out.findings] == ["ALREADY_ASSERTED"]

    def test_negar_otra_relacion_no_contradice_esta(self):
        out = _comparar([_generica_vigente("mentor_de")], "rescato_a", negated=True)
        assert not out.has_conflict
        mismo = _comparar([_generica_vigente("mentor_de")], "mentor_de", negated=True)
        assert mismo.has_conflict
        assert [f.code for f in mismo.findings] == ["CONTRADICTS_VIGENTE_ASSERTION"]

    def test_sin_etiqueta_el_eje_es_el_de_siempre(self):
        vigente = _generica_vigente("")
        assert _comparar([vigente], "").duplicate_of == vigente
        assert _comparar([vigente], "mentor_de").duplicate_of is None

    def test_el_ledger_conserva_la_etiqueta_hasta_el_snapshot_del_motor(self):
        ledger = TemporalLedger(WS_LEDGER, InMemoryLedgerStore())
        for n, etiqueta in enumerate(("mentor_de", "rescato_a"), start=1):
            doc = make_assertion(f"assertion:gen{n:04d}", predicate=GENERIC_RELATION)
            doc["metadata"] = {"relation_label": etiqueta}
            # Antes la segunda chocaba como DUPLICATE_LOGICAL_IDENTITY.
            ledger.assert_fact(doc)
        snap = bridge.engine_snapshot(ledger)
        etiquetas = sorted(a.relation_label for a in snap.assertions)
        assert etiquetas == ["mentor_de", "rescato_a"]

    def test_la_identidad_logica_solo_cambia_con_etiqueta(self):
        sin = make_assertion(predicate=GENERIC_RELATION)
        assert len(logical_identity(sin)) == len(IDENTITY_FIELDS)
        uno = dict(sin, metadata={"relation_label": "mentor_de"})
        otro = dict(sin, metadata={"relation_label": "rescato_a"})
        assert len({logical_identity(sin), logical_identity(uno), logical_identity(otro)}) == 3
        assert logical_identity(dict(sin, metadata={"otra": 1})) == logical_identity(sin)

    def test_la_proyeccion_omite_la_etiqueta_si_no_la_hay(self):
        campos = dict(
            subject_entity_id=A, predicate=GENERIC_RELATION, object_entity_id=B,
            direction=S2O, assertion_id="assertion:x", revision=1, status="ASSERTED",
            epistemic_status="ASSERTED", confidence=0.9, negated=False, valid_from=None,
            valid_to=None, event_time=None, state="ACTIVE")
        assert "relation_label" not in ProjectedEdge(**campos).to_dict()
        con = ProjectedEdge(**campos, relation_label="mentor_de").to_dict()
        assert con["relation_label"] == "mentor_de"

    def test_la_afirmacion_lleva_la_etiqueta_solo_si_es_generica(self):
        meta = planner_module._metadata_de_relacion
        assert meta(SimpleNamespace(predicate=GENERIC_RELATION, relation_label="mentor_de")) \
            == {"relation_label": "mentor_de"}
        assert meta(SimpleNamespace(predicate=GENERIC_RELATION, relation_label="")) is None
        assert meta(SimpleNamespace(predicate="MEMBER_OF", relation_label="x")) is None

    def test_el_lote_no_toma_por_duplicadas_dos_genericas_distintas(self):
        indice = _indice()
        clave = canonical_key(indice, A, B, GENERIC_RELATION, S2O)

        def item(ref, etiqueta):
            return BatchClaimKey(ref=ref, key=clave, negated=False, functional=False,
                                 relation_label=etiqueta)

        assert batch_conflicts(indice, [item("d1", "mentor_de"), item("d2", "rescato_a")]) == {}
        repetida = batch_conflicts(indice, [item("d1", "mentor_de"), item("d2", "mentor_de")])
        assert sorted(repetida) == ["d2"]
        assert [f.code for f in repetida["d2"]] == ["DUPLICATE_IN_BATCH"]

    def test_el_plan_con_dos_genericas_distintas_es_coherente(self):
        def op(n, etiqueta):
            payload = {"subject_entity_id": A, "object_entity_id": B,
                       "predicate": GENERIC_RELATION, "direction": S2O, "negated": False}
            if etiqueta:
                payload["relation_label"] = etiqueta
            return {"operation_type": "CREATE_ASSERTION", "payload": payload,
                    "operation_id": f"op:{n}"}

        indice = _indice()
        assert plan_is_self_consistent([op(1, "mentor_de"), op(2, "rescato_a")], indice)
        assert not plan_is_self_consistent([op(1, "mentor_de"), op(2, "mentor_de")], indice)
        assert not plan_is_self_consistent([op(1, None), op(2, None)], indice)


# ==========================================================================
# 8. `ingest_cli --apply` lleva subtipo y atributos al CREATE_ENTITY
# ==========================================================================
#: La ruta de sellado y aceptacion automatica ya los llevaba (`review_plan`);
#: la del `--apply` de la CLI, no: el nodo nacia sin subtipo ni atributos
#: aunque la mencion los trajera.
ALTA = "entity:new:casa-vey"

METADATOS = {
    "m1": {"entity_subtype": "Family",
           "entity_attributes": [{"name": "lema", "value": "Firmes"}]},
    "m2": {"entity_subtype": "Family",
           "entity_attributes": [{"name": "sede", "value": "Sauce"},
                                 {"name": "lema", "value": "Firmes"}]},
}


def _reconciliar(metadatos):
    fila = {"action": "CREATE_NEW", "resolution_id": "res:1", "mention_ids": ["m1", "m2"],
            "assigned_entity_id": ALTA, "entity_type": "Faction", "confidence": 0.95,
            "reason_codes": []}
    return entity_decisions.reconcile(
        resolutions=[fila], graph_entity_ids=[], workspace="ws",
        source_path="fuente.md", names_by_mention={"m1": "Casa Vey"},
        catalog_by_entity={}, metadata_by_mention=metadatos)


def _altas_aprobadas(ledger):
    aprobado = entity_decisions.approve(ledger, [ALTA], reviewer="op", at="2026-12-17T00:00:00Z")
    return entity_decisions.approved_snapshot_entities(aprobado)


class TestApplyDeLaCliLlevaSubtipoYAtributos:
    def test_la_reconciliacion_toma_subtipo_y_atributos_de_las_menciones(self):
        (alta,) = _reconciliar(METADATOS).altas
        assert alta.entity_subtype == "Family"
        assert alta.attributes == ("lema: Firmes", "sede: Sauce")

    def test_el_documento_de_decisiones_los_conserva(self):
        ledger = _reconciliar(METADATOS)
        doc = ledger.to_dict()
        assert entity_decisions.DecisionLedger.from_dict(doc) == ledger
        (fila,) = doc["decisions"]
        assert fila["entity_subtype"] == "Family"
        assert fila["attributes"] == ["lema: Firmes", "sede: Sauce"]

    def test_llegan_al_payload_del_create_entity(self):
        (alta,) = _altas_aprobadas(_reconciliar(METADATOS))
        assert alta["entity_subtype"] == "Family"
        assert alta["attributes"] == ["lema: Firmes", "sede: Sauce"]
        (nodo,) = graph_catalog.snapshot_entities([], altas=[alta])
        assert planner_module._payload_alta(nodo, ALTA) == {
            "entity_type": "Faction", "name": "Casa Vey",
            "entity_subtype": "Family", "attributes": ["lema: Firmes", "sede: Sauce"]}

    def test_mismo_criterio_que_la_exportacion_a_revision(self):
        metas = [METADATOS["m1"], METADATOS["m2"]]
        assert review_export._subtype_and_attributes(metas) == \
            entity_decisions.subtype_and_attributes(metas)

    def test_sin_metadatos_la_forma_es_la_de_siempre(self):
        ledger = _reconciliar(None)
        (fila,) = ledger.to_dict()["decisions"]
        assert "entity_subtype" not in fila and "attributes" not in fila
        (alta,) = _altas_aprobadas(ledger)
        assert "entity_subtype" not in alta and "attributes" not in alta
        (nodo,) = graph_catalog.snapshot_entities([], altas=[alta])
        assert planner_module._payload_alta(nodo, ALTA) == {
            "entity_type": "Faction", "name": "Casa Vey"}

    def test_la_cli_extrae_los_metadatos_del_informe(self):
        informe = {"mentions": [
            {"mention_id": "m1", "metadata": {"entity_subtype": "Family"}},
            {"mention_id": "m2"},
            {"mention_id": "m3", "metadata": None},
        ]}
        assert ingest_cli._metadatos_por_mencion(informe) == {
            "m1": {"entity_subtype": "Family"}}


# ==========================================================================
# Prefijo estable y prompt acotado (1.5.0)
# ==========================================================================
from dataclasses import replace as _cambiar  # noqa: E402

from knowledge_v3.extraction import ollama_client, ontology_prompt  # noqa: E402
from knowledge_v3.extraction.payload import _acotar_candidatos  # noqa: E402
from knowledge_v3.extraction.semantic import DEFAULT_MAX_TOKENS  # noqa: E402


def _ontologia(conocidas=()):
    onto = compile_ontology(effective_profile(make_profile()))
    return _cambiar(onto, known_entities=tuple(conocidas))


class TestPrefijoEstable:
    def test_lo_fijo_es_identico_entre_episodios_y_al_crecer_el_grafo(self):
        ctx, uno = single_context("ep:p1", TEXT, lexicon=None)
        ctx2, dos = single_context("ep:p2", "Otro texto, sin nada que ver.", lexicon=None)
        a = ontology_prompt.componer_prompt(_ontologia(), uno, ctx.index_of(uno))
        b = ontology_prompt.componer_prompt(
            _ontologia([("Ana Vela", "Character")]), dos, ctx2.index_of(dos),
            document_entities=[("Sauce", "Location")])
        assert a.prefijo_fijo == b.prefijo_fijo > 10_000
        assert a.texto[:a.prefijo_fijo] == b.texto[:b.prefijo_fijo]
        assert "Ana Vela" in b.texto[b.prefijo_fijo:]
        assert "Sauce (Location)" in b.texto[b.prefijo_fijo:]
        temporal = ontology_prompt.render_temporal_sobre_prefijo(
            _ontologia(), "la Gran Sequía", ["la Gran Sequía"], TEXT)
        assert temporal.startswith(a.texto[:a.prefijo_fijo])

    def test_el_peor_caso_cabe_en_el_contexto_estable(self):
        largo = "Palabra " * 2_000
        ctx, episode = single_context("ep:largo", largo, lexicon=None)
        muchas = [(f"Entidad numero {i} de nombre bastante largo", "Character")
                  for i in range(500)]
        p = ontology_prompt.componer_prompt(
            _ontologia(muchas), episode, ctx.index_of(episode), document_entities=muchas)
        necesario = ollama_client.contexto_necesario(p.texto, SYSTEM_PROMPT, DEFAULT_MAX_TOKENS)
        assert necesario <= ollama_client.NUM_CTX_ESTABLE, (
            f"PROMPT SIN COTA: {len(p.texto)} caracteres, {necesario} tokens")
        # Lo que no cupo se cuenta, todo.
        assert all(v > 0 for v in p.recortes().values()), p.recortes()

    def test_compactar_no_pierde_ningun_tipo_ni_predicado(self):
        perfil = effective_profile(make_profile())
        fijo = _ontologia().render_fijo()
        for p in perfil.predicates:
            assert p["predicate"] in fijo, p["predicate"]
        for tipo in _ontologia().entity_types:
            assert tipo in fijo, tipo

    def test_las_conocidas_que_salen_en_el_texto_entran_primero(self):
        relleno = [(f"Entidad {i} {'x' * 60}", None) for i in range(200)]
        bloque, fuera = _ontologia(relleno + [("Mirena Holt", "Character")]).render_conocidas(
            texto=TEXT)
        assert "Mirena Holt (Character)" in bloque and fuera > 0

    def test_el_esquema_no_ofrece_un_cero_que_copiar(self):
        assert '"confidence": 0.0' not in ontology_prompt.RESPONSE_SCHEMA


class TestConfianzasDelModelo:
    def test_el_tope_conserva_la_diferencia(self):
        acotadas = _acotar_candidatos({"LEADS": 0.95, "MEMBER_OF": 0.75}, 0.7)
        assert acotadas["LEADS"] == 0.7
        assert acotadas["MEMBER_OF"] < 0.6
        assert _acotar_candidatos({"A": 0.6, "B": 0.5}, 0.7) == {"A": 0.6, "B": 0.5}

    def test_tipos_todos_a_cero_son_confianza_no_declarada(self):
        out, *_ = _run({
            "mentions": [_mention("m1", "Mirena Holt", type_candidates=[
                {"type": "Character", "confidence": 0.0}])],
            "claims": [], "abstentions": [],
        })
        assert out.mentions[0].best_type() == "Character"
        assert "TYPE_CONFIDENCE_UNSPECIFIED" in _codes(out)
