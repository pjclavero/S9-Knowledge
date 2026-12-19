# -*- coding: utf-8 -*-
"""Motor generico (carril A): ontologia comun, extractor semantico sin glosario
e identidad dentro de un juego.

Se fija COMPORTAMIENTO, no calidad (la calidad la mide `semantic_bench` contra
los gold sets existentes). Cinco familias:

1. **ontologia generica**: el perfil efectivo une el nucleo al perfil, valida
   contra el contrato congelado y no ensancha un perfil propio de un juego;
2. **lo desconocido no se descarta**: tipos y etiquetas de relacion se
   proyectan sobre lo generico conservando la etiqueta original;
3. **relajacion solo con evidencia literal**: `RELATED_TO` y el anclaje de un
   argumento desde la cita exigen cita anclada en el texto real;
4. **identidad**: tratamientos y plurales anaden variantes sin tocar umbrales;
5. **aislamiento entre juegos**: nada de eso cruza un workspace.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

pytest.importorskip("jsonschema")

from knowledge_v3.contracts import GameProfile  # noqa: E402
from knowledge_v3.extraction import SemanticEpisodeExtractor  # noqa: E402
from knowledge_v3.extraction.lexicon import map_term_type  # noqa: E402
from knowledge_v3.extraction.provider_port import MockProviderPort  # noqa: E402
from knowledge_v3.generic_ontology import (  # noqa: E402
    CANONICAL_ENTITY_TYPES,
    CORE_PREDICATES,
    GENERIC_RELATION,
    effective_profile,
    effective_profile_doc,
    generic_profile_doc,
    map_entity_type,
    map_predicate_label,
)
from knowledge_v3.resolution import (  # noqa: E402
    CatalogEntity,
    EntityResolver,
    InMemoryEntityCatalog,
    NullGlossarySource,
    ResolutionConfig,
    ResolutionRequest,
    TrigramJaccardSimilarity,
    normalize_surface,
)
from knowledge_v3.resolution.normalization import (  # noqa: E402
    singular_variant,
    strip_leading_title,
    surface_variants,
)

from test_knowledge_v3_extraction import make_profile, single_context  # noqa: E402

_HERE = Path(__file__).resolve().parent


def _fixtures():
    name = "s9k_v3_resolution_fixtures"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, _HERE / "test_knowledge_v3_resolution_fixtures.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


F = _fixtures()

TEXT = "Elara pertenece a la Orden del Alba desde el año 300."


def _mention(ref, surface, tipo="Character", quote=TEXT):
    return {
        "local_ref": ref,
        "surface": surface,
        "type_candidates": [{"type": tipo, "confidence": 0.9}],
        "evidence_quote": quote,
    }


def _claim(**over):
    base = {
        "subject_ref": "m1",
        "object_ref": "m2",
        "relation_phrase": "pertenece a",
        "predicate_candidates": [{"predicate": "MEMBER_OF", "confidence": 0.8}],
        "direction_candidates": [{"direction": "SUBJECT_TO_OBJECT", "confidence": 0.8}],
        "evidence_quote": TEXT,
        "negated": False,
        "epistemic_status": "ASSERTED",
        "temporal_expressions": [],
        "temporal_resolution_required": False,
    }
    base.update(over)
    return base


def _run(payload, *, profile=None, text=TEXT):
    profile = profile if profile is not None else effective_profile(make_profile())
    ctx, episode = single_context("ep:gen", text, profile=profile)
    extractor = SemanticEpisodeExtractor(MockProviderPort(handler=lambda request: payload))
    return extractor.extract_episode(ctx, episode)


def _asserted(out):
    return [c for c in out.claims if not c.abstained]


def _codes(out):
    return {d.code for d in out.diagnostics}


# ==========================================================================
# 1. Ontologia generica y perfil efectivo
# ==========================================================================
class TestPerfilEfectivo:
    def test_el_perfil_generico_efectivo_valida_y_contiene_el_nucleo(self):
        efectivo = effective_profile(make_profile())
        nombres = {p["predicate"] for p in efectivo.predicates}
        assert {p["predicate"] for p in CORE_PREDICATES} <= nombres
        assert GENERIC_RELATION in nombres
        assert set(CANONICAL_ENTITY_TYPES) <= set(efectivo.entity_types)

    def test_no_muta_el_documento_ni_la_version_de_nucleo(self):
        doc = make_profile().to_dict()
        antes = [dict(p) for p in doc["predicates"]]
        out = effective_profile_doc(doc)
        assert doc["predicates"] == antes
        assert out["core_ontology_version"] == doc["core_ontology_version"]
        assert out["metadata"]["core_ontology"]["regime"] == "generic"

    def test_en_el_generico_se_ensanchan_los_declarados(self):
        out = effective_profile_doc(make_profile().to_dict())
        member_of = next(p for p in out["predicates"] if p["predicate"] == "MEMBER_OF")
        # El perfil declaraba solo Character; una faccion tambien pertenece a otra.
        assert "Faction" in member_of["domain"]
        assert "MEMBER_OF" in out["metadata"]["core_ontology"]["widened_predicates"]

    def test_toda_inversa_apunta_a_un_predicado_presente(self):
        out = effective_profile_doc(make_profile().to_dict())
        nombres = {p["predicate"] for p in out["predicates"]}
        for p in out["predicates"]:
            assert p.get("inverse_of") in (None, *nombres)

    def test_sin_predicados_duplicados(self):
        out = effective_profile_doc(make_profile().to_dict())
        nombres = [p["predicate"] for p in out["predicates"]]
        assert len(nombres) == len(set(nombres))

    def test_un_perfil_propio_conserva_su_restriccion_de_tipos(self):
        doc = make_profile().to_dict()
        doc["profile_id"] = "leyenda"
        doc["entity_types"] = ["Character", "Location"]
        doc["predicates"] = [
            {"predicate": "LIVES_IN", "domain": ["Character"], "range": ["Location"]}
        ]
        out = effective_profile_doc(doc)
        assert out["entity_types"] == ["Character", "Location"]
        assert out["predicates"][0] == doc["predicates"][0]
        for p in out["predicates"]:
            assert set(p["domain"]) <= {"Character", "Location"}
            assert set(p["range"]) <= {"Character", "Location"}
        assert "MEMBER_OF" not in {p["predicate"] for p in out["predicates"]}
        assert out["metadata"]["core_ontology"]["regime"] == "game_profile"
        GameProfile.from_dict(out)  # sigue siendo un perfil valido

    def test_el_perfil_de_un_juego_sin_perfil_valida(self):
        perfil = GameProfile.from_dict(generic_profile_doc("juego-nuevo"))
        assert perfil.titles == [] and perfil.aliases == []
        assert GENERIC_RELATION in {p["predicate"] for p in perfil.predicates}


# ==========================================================================
# 2. Lo desconocido se proyecta, no se descarta
# ==========================================================================
class TestProyeccion:
    @pytest.mark.parametrize(
        "etiqueta,subtipo,canonico",
        [
            ("Deidad", "Deity", "Character"),
            ("criatura", "Creature", "Character"),
            ("Raza", "Race", "Faction"),
            ("hechizo", "Rule", "Concept"),
            ("Faction", "Faction", "Faction"),
        ],
    )
    def test_subtipos_genericos(self, etiqueta, subtipo, canonico):
        m = map_entity_type(etiqueta)
        assert (m.subtype, m.canonical, m.original) == (subtipo, canonico, etiqueta)

    def test_lo_desconocido_es_otro_con_su_etiqueta(self):
        m = map_entity_type("Cosa rara")
        assert (m.subtype, m.canonical, m.original) == ("Other", None, "Cosa rara")

    def test_sinonimos_de_relacion(self):
        permitidos = {p["predicate"] for p in CORE_PREDICATES}
        assert map_predicate_label("pertenece a", permitidos) == "MEMBER_OF"
        assert map_predicate_label("hijo de", permitidos) == "CHILD_OF"
        assert map_predicate_label("MEMBER_OF", permitidos) == "MEMBER_OF"

    def test_un_sinonimo_no_cae_a_la_relacion_generica_por_su_cuenta(self):
        permitidos = {p["predicate"] for p in CORE_PREDICATES}
        assert map_predicate_label("le debe un favor a", permitidos) is None
        # Ni traduce hacia un predicado que el perfil no tiene.
        assert map_predicate_label("pertenece a", {"LIVES_IN"}) is None

    def test_el_glosario_usa_la_misma_tabla(self):
        assert map_term_type("deidad") == "Character"
        assert map_term_type("cosa rara") is None

    def test_tipo_semantico_proyectado_conserva_la_etiqueta(self):
        out = _run({"mentions": [_mention("m1", "Elara", "Deidad")], "claims": [], "abstentions": []})
        m = out.mentions[0]
        assert m.best_type() == "Character"
        assert m.metadata["entity_subtype"] == "Deity"
        assert "ENTITY_TYPE_PROJECTED" in _codes(out)

    def test_tipo_sin_proyeccion_conserva_la_mencion(self):
        out = _run(
            {"mentions": [_mention("m1", "Elara", "Cosa rara")], "claims": [], "abstentions": []}
        )
        assert len(out.mentions) == 1
        assert out.mentions[0].type_candidates == []
        assert out.mentions[0].metadata["entity_type_labels"][0]["label"] == "Cosa rara"
        assert "UNKNOWN_ENTITY_TYPE" in _codes(out)


# ==========================================================================
# 3. Relajacion SOLO con evidencia literal
# ==========================================================================
BASE = [_mention("m1", "Elara"), _mention("m2", "Orden del Alba", "Faction")]


class TestRelacionesConEvidencia:
    def test_etiqueta_sinonima_se_traduce(self):
        out = _run(
            {
                "mentions": BASE,
                "claims": [_claim(predicate_candidates=[{"predicate": "pertenece a", "confidence": 0.8}])],
                "abstentions": [],
            },
            profile=make_profile(),
        )
        assert [c.best_predicate() for c in _asserted(out)] == ["MEMBER_OF"]
        assert "PREDICATE_LABEL_MAPPED" in _codes(out)

    def test_relacion_sin_nombre_con_cita_anclada_es_generica(self):
        out = _run(
            {
                "mentions": BASE,
                "claims": [_claim(
                    predicate_candidates=[{"predicate": "LE_DEBE_UN_FAVOR", "confidence": 0.9}],
                    relation_label="le debe un favor",
                )],
                "abstentions": [],
            }
        )
        (claim,) = _asserted(out)
        assert claim.best_predicate() == GENERIC_RELATION
        assert claim.predicate_candidates[0]["confidence"] <= 0.5
        assert claim.metadata["relation_label"] == "le debe un favor"
        assert claim.review_required is True
        assert "PREDICATE_GENERIC_FALLBACK" in _codes(out)
        assert "PREDICATE_NOT_IN_PROFILE" in _codes(out)

    def test_sin_relacion_generica_en_el_perfil_se_abstiene(self):
        out = _run(
            {
                "mentions": BASE,
                "claims": [_claim(predicate_candidates=[{"predicate": "LE_DEBE_UN_FAVOR", "confidence": 0.9}])],
                "abstentions": [],
            },
            profile=make_profile(),
        )
        assert _asserted(out) == []

    def test_sin_cita_real_no_hay_relacion_generica(self):
        out = _run(
            {
                "mentions": BASE,
                "claims": [_claim(
                    predicate_candidates=[{"predicate": "LE_DEBE_UN_FAVOR", "confidence": 0.9}],
                    evidence_quote="Elara le debe un favor a la Orden del Alba",
                )],
                "abstentions": [],
            }
        )
        assert _asserted(out) == []
        assert "PREDICATE_GENERIC_FALLBACK" not in _codes(out)

    def test_argumento_literal_dentro_de_la_cita_se_ancla(self):
        out = _run(
            {
                "mentions": [_mention("m2", "Orden del Alba", "Faction")],
                "claims": [_claim(subject_ref="Elara")],
                "abstentions": [],
            }
        )
        (claim,) = _asserted(out)
        sujeto = next(m for m in out.mentions if m.mention_id == claim.subject_mentions[0])
        assert sujeto.surface == "Elara"
        assert sujeto.metadata["grounded_from_claim_evidence"] is True
        assert sujeto.confidence <= 0.4
        assert "ARGUMENT_GROUNDED_FROM_EVIDENCE" in _codes(out)

    def test_argumento_fuera_del_tramo_citado_no_se_ancla(self):
        out = _run(
            {
                "mentions": [_mention("m2", "Orden del Alba", "Faction")],
                "claims": [_claim(subject_ref="Elara", evidence_quote="pertenece a la Orden del Alba")],
                "abstentions": [],
            }
        )
        assert _asserted(out) == []
        assert "SUBJECT_NOT_GROUNDED" in _codes(out)

    def test_un_pronombre_no_se_ancla(self):
        texto = "Ella pertenece a la Orden del Alba."
        out = _run(
            {
                "mentions": [_mention("m2", "Orden del Alba", "Faction", quote=texto)],
                "claims": [_claim(subject_ref="Ella", evidence_quote=texto)],
                "abstentions": [],
            },
            text=texto,
        )
        assert _asserted(out) == []
        assert "ARGUMENT_GROUNDED_FROM_EVIDENCE" not in _codes(out)


# ==========================================================================
# 4. Identidad: tratamientos y plurales
# ==========================================================================
class TestVariantes:
    def test_tratamiento_generico(self):
        assert surface_variants("Lord Kael") == ("lord kael", "kael")
        assert surface_variants("el capitán Rhys") == ("el capitan rhys", "capitan rhys", "rhys")

    def test_tratamiento_del_perfil(self):
        assert surface_variants("Magistrado Daiki") == ("magistrado daiki",)
        assert surface_variants("Magistrado Daiki", honorifics={"magistrado"}) == (
            "magistrado daiki", "daiki",
        )

    def test_tratamiento_seguido_de_preposicion_no_se_recorta(self):
        assert surface_variants("Señor de los Cuervos") == ("senor de los cuervos",)
        assert strip_leading_title("lord") == "lord"

    def test_lugares_con_san_no_se_recortan(self):
        assert surface_variants("Santa Clara") == ("santa clara",)

    def test_plural_solo_tras_determinante_plural(self):
        assert surface_variants("los Escorpiones") == ("los escorpiones", "escorpiones", "escorpion")
        assert surface_variants("las Grullas") == ("las grullas", "grullas", "grulla")
        assert surface_variants("Marcus") == ("marcus",)
        assert singular_variant("casa de piedra") == "casa de piedra"

    def test_lo_existente_no_cambia(self):
        assert surface_variants("la Marea Negra") == ("la marea negra", "marea negra")
        assert surface_variants("Casa de la Moneda") == ("casa de la moneda",)
        assert surface_variants("La") == ("la",)

    def test_la_config_lleva_los_titulos_vacios_por_defecto(self):
        assert ResolutionConfig().honorifics == frozenset()


def _resolver(*entidades, honorifics=frozenset()):
    return EntityResolver(
        catalog=InMemoryEntityCatalog(entidades),
        glossary=NullGlossarySource(),
        similarity=TrigramJaccardSimilarity(),
        config=ResolutionConfig(honorifics=frozenset(honorifics)),
    )


def _resolve(res, surface, *, workspace=F.WORKSPACE):
    mid = "mention:" + normalize_surface(surface).replace(" ", "-")
    req = ResolutionRequest.of(F.mention(mid, surface, workspace=workspace))
    return res.resolve(req, record_history=False)


def _personaje(entity_id, nombre, workspace=F.WORKSPACE):
    return CatalogEntity(
        entity_id=entity_id, workspace=workspace, entity_type="Character",
        canonical_name=nombre, aliases=(),
    )


class TestIdentidad:
    def test_mencion_con_tratamiento_enlaza_con_el_nombre(self):
        res = _resolver(_personaje("entity:kael", "Kael"))
        out = _resolve(res, "Lord Kael")
        assert out.action == "LINK_EXISTING"
        assert out.entity_id == "entity:kael"

    def test_entidad_con_tratamiento_es_candidata_desde_el_nombre(self):
        res = _resolver(_personaje("entity:kael", "Lord Kael"))
        out = _resolve(res, "Kael")
        assert "entity:kael" in out.resolution.candidate_entity_ids

    def test_titulo_del_perfil_alcanza_al_nombre(self):
        res = _resolver(_personaje("entity:daiki", "Daiki"), honorifics={"magistrado"})
        out = _resolve(res, "Magistrado Daiki")
        assert out.entity_id == "entity:daiki"

    def test_nunca_entre_juegos(self):
        res = _resolver(_personaje("entity:kael-otro", "Kael", workspace=F.OTHER_WORKSPACE))
        out = _resolve(res, "Lord Kael")
        assert "entity:kael-otro" not in out.resolution.candidate_entity_ids
        assert out.action != "LINK_EXISTING"
