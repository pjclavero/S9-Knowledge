# -*- coding: utf-8 -*-
"""Revision 1 del motor (17-dic): conformidad con el motor GENERICO.

Fija COMPORTAMIENTO de cada correccion de la revision, una familia por
requisito del operador:

1. prompt NEUTRAL de dominio (novela, historia, mundos reales o ficticios,
   rol) y version 1.4.0;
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

from test_knowledge_v3_extraction import make_profile, single_context  # noqa: E402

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
        assert ONTOLOGY_PROMPT_VERSION == "1.4.0"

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
