# -*- coding: utf-8 -*-
"""Ontologia GENERICA del nucleo: una sola fuente para CUALQUIER mundo.

Un solo motor para juegos de rol, novelas de cualquier genero, documentacion
historica y mundos reales o ficticios. Ningun corpus de prueba condiciona esta
tabla: los seis tipos y los predicados del nucleo son el PUNTO DE PARTIDA, no
el limite. Lo que un modelo descubre y el nucleo no nombra se conserva con su
etiqueta propia (subtipo descubierto en la mencion, `relation_label` en la
relacion), y esa etiqueta llega al grafo como propiedad consultable
(`entity_subtype`, `relation_label`).

Por que existe
--------------
El perfil `generic` que llegaba al motor declaraba 6 tipos y 10 predicados,
mientras el propio motor ya implementaba mas: el extractor determinista tiene
reglas para `RULES`, `SERVES`, `KILLED`, `FOUNDED`, `PARENT_OF`, `CHILD_OF`,
`SIBLING_OF`, `RIVAL_OF`... y el compilador de ontologia del extractor
semantico tenia definiciones para casi veinte. Todo lo que el perfil no
listaba moria como `PREDICATE_NOT_IN_PROFILE` (defecto D-6 de
`docs/v3/11-e2e.md`: 8 de las 14 reglas deterministas usaban predicados fuera
del perfil). Es decir: el motor sabia leer relaciones que el perfil le
prohibia escribir.

Aqui vive el NUCLEO comun (`docs/v3/05-local-engine.md` §2: "ontologia del
`GameProfile`"; `contracts/game_profile.py`: "core ontology + perfil +
glosario del workspace"). Un juego NO necesita preparar nada para usarlo:
`effective_profile` une este nucleo con el perfil del juego, sea el neutro de
la plantilla o uno escrito a mano. Las particularidades de cada juego (alias,
titulos, facciones, calendarios) siguen siendo DATOS del perfil, nunca codigo.

Que NO cambia
-------------
* El catalogo de tipos del contrato congelado (`_common-v3.schema.json`)
  sigue teniendo seis tipos. Los tipos finos que pide cualquier mundo
  (criatura, deidad, familia, religion, costumbre, periodo, regla...) son
  SUBTIPOS: se proyectan sobre el tipo canonico mas cercano y su etiqueta
  original viaja en `metadata` (el unico bloque abierto de la familia
  `v3-internal-v1`) y, al dar de alta la entidad, como propiedad
  `entity_subtype` del nodo. Una etiqueta que la tabla no conoce se conserva
  COMO subtipo descubierto (`effective_subtype`); el prompt pide al modelo el
  tipo canonico mas cercano para ella, y solo si ni eso cabe queda SIN tipo
  (`type_candidates: []`, que el contrato admite y prefiere a tipar mal).
* El motor (`engine/`) no lee esta tabla: sigue eligiendo entre los
  candidatos del extractor con la ontologia del perfil efectivo. Aqui no hay
  ni una regla sobre el TEXTO; las tablas de etiquetas traducen lo que un
  MODELO o un glosario ya escribieron como etiqueta, no frases de la fuente.
* Una relacion que el modelo etiqueta con algo que no esta en la ontologia ya
  no se tira: si la etiqueta es un sinonimo conocido se proyecta sobre su
  predicado; si no, sobre `RELATED_TO` con la etiqueta original en
  `metadata`. Nunca sin cita literal: la frontera anti-alucinacion de
  `extraction/payload.py` no se toca, y todo lo que sale de un modelo nace con
  `review_required=True`.

Solo biblioteca estandar y los contratos del propio paquete.
"""
from __future__ import annotations

import copy
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional

#: Version del NUCLEO. Va en `metadata.core_ontology` del perfil efectivo.
#: No sustituye a `GameProfile.core_ontology_version` (el motor la contrasta con
#: `EngineConfig.ontology_version` y cambiarla en silencio romperia esa
#: comprobacion para quien la fije); se declara al lado.
#: core-2.1.0: subtipos genericos de familia, gobierno, religion, creencia,
#: costumbre, titulo, atributo y periodo; predicados de jerarquia
#: (SUBORDINATE_OF/SUPERIOR_OF, HOLDS_TITLE), tiempo (PRECEDES/FOLLOWS,
#: SUCCESSOR_OF), territorio (BORDERS, ORIGINATES_FROM), linaje
#: (DESCENDS_FROM), vinculo personal (FRIEND_OF) y practica (PRACTICES).
CORE_ONTOLOGY_VERSION = "core-2.1.0"

#: Catalogo canonico del contrato congelado. NO se amplia aqui.
CANONICAL_ENTITY_TYPES: tuple[str, ...] = (
    "Character", "Location", "Faction", "Object", "Event", "Concept",
)

#: Predicado comodin para relaciones que el texto AFIRMA y que ningun
#: predicado especifico describe. Existe para no tirar conocimiento con
#: evidencia literal; no es una eleccion por defecto (el prompt lo prohibe si
#: un predicado especifico encaja, y todo lo que lo usa va a revision humana).
GENERIC_RELATION = "RELATED_TO"

#: Subtipo de lo que no se deja proyectar sobre ningun tipo canonico.
OTHER_SUBTYPE = "Other"

# --------------------------------------------------------------------------
# Tipos de entidad: subtipos genericos -> tipo canonico
# --------------------------------------------------------------------------
#: Subtipo -> tipo canonico del contrato (o `None` = sin tipo). Genericos de
#: cualquier dominio (rol, novela, historia, mundo real o ficticio).
ENTITY_SUBTYPES: dict[str, Optional[str]] = {
    "Character": "Character",
    "Creature": "Character",
    "Deity": "Character",
    "Location": "Location",
    "Faction": "Faction",
    "Family": "Faction",
    "Government": "Faction",
    "Race": "Faction",
    "Culture": "Faction",
    "Object": "Object",
    "Event": "Event",
    "Period": "Event",
    "Concept": "Concept",
    "Religion": "Concept",
    "Belief": "Concept",
    "Custom": "Concept",
    "Title": "Concept",
    "Attribute": "Concept",
    "Rule": "Concept",
    OTHER_SUBTYPE: None,
}

#: Descripcion de cada subtipo, para el prompt. Generica: ningun mundo.
ENTITY_SUBTYPE_DESCRIPTIONS: dict[str, str] = {
    "Character": "persona o personaje con nombre (real o ficticio)",
    "Creature": "criatura, animal o ser individual con nombre",
    "Deity": "deidad, dios, espiritu o ser venerado",
    "Location": "lugar: ciudad, region, territorio, pais, edificio, accidente geografico, plano",
    "Faction": "organizacion o grupo: clan, casa, gremio, orden, ejercito, partido, empresa",
    "Family": "familia, linaje familiar o dinastia",
    "Government": "gobierno, estado, reino o institucion politica (como organizacion)",
    "Race": "raza, especie o linaje (como colectivo)",
    "Culture": "cultura, pueblo, etnia o nacion (como colectivo)",
    "Object": "objeto: arma, artefacto, vehiculo, documento, obra",
    "Event": "acontecimiento: batalla, guerra, tratado, ceremonia, catastrofe, suceso historico",
    "Period": "epoca, era, periodo o etapa de una cronologia",
    "Concept": "concepto abstracto o idea",
    "Religion": "religion, culto o iglesia (como sistema de creencias)",
    "Belief": "mito, mitologia, leyenda, creencia o supersticion",
    "Custom": "costumbre, tradicion, rito, ley o norma social",
    "Title": "titulo, cargo o rango",
    "Attribute": "atributo, capacidad o caracteristica con nombre propio",
    "Rule": "regla, sistema, hechizo, habilidad, tecnica o mecanica (de un juego o de un mundo)",
    OTHER_SUBTYPE: "otra cosa con nombre que no encaja en ninguna categoria",
}

#: Etiquetas (es/en, ya normalizadas por `label_key`) -> subtipo. Las traen un
#: modelo o un glosario; NO son palabras buscadas en el texto de la fuente.
_TYPE_LABELS: dict[str, str] = {}


def _register_type(subtype: str, *labels: str) -> None:
    for label in (subtype, *labels):
        _TYPE_LABELS[_plain(label)] = subtype


def _plain(raw: Any) -> str:
    """Forma comparable de una etiqueta: sin acentos, minusculas, `_` por separador."""
    text = unicodedata.normalize("NFKD", str(raw or ""))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return "_".join(re.findall(r"[a-z0-9]+", text))


_register_type("Character", "personaje", "character", "person", "persona", "npc", "pnj",
               "pj", "pc", "player_character", "heroe", "hero", "villano", "villain",
               "humano", "human", "individuo", "individual")
_register_type("Creature", "criatura", "creature", "monstruo", "monster", "bestia", "beast",
               "animal", "demonio", "demon", "dragon", "no_muerto", "undead", "espiritu_maligno")
_register_type("Deity", "deidad", "deity", "dios", "diosa", "god", "goddess", "divinidad",
               "divinity", "espiritu", "spirit", "santo", "saint", "patron_divino")
_register_type("Location", "lugar", "location", "place", "ubicacion", "region", "ciudad",
               "city", "pueblo_lugar", "aldea", "village", "reino", "kingdom", "pais",
               "country", "provincia", "province", "castillo", "castle", "templo", "temple",
               "edificio", "building", "plano", "plane", "mundo", "world", "planeta",
               "planet", "territorio", "territory", "zona", "area", "geografia",
               "continente", "continent", "isla", "island", "rio", "river", "montana",
               "mountain", "cordillera", "bosque", "forest", "mar", "sea", "lago", "lake",
               "desierto", "desert", "valle", "valley", "estructura", "structure",
               "fortaleza", "fortress", "puerto", "port", "calle", "street", "barrio",
               "district", "estado_lugar", "condado", "county", "comarca")
_register_type("Faction", "faccion", "faction", "organizacion", "organization",
               "organisation", "grupo", "group", "clan", "casa", "house",
               "gremio", "guild", "orden", "order", "secta", "sect", "culto", "cult",
               "ejercito", "army", "compania", "company", "hermandad", "brotherhood",
               "consejo", "council", "escuela", "school",
               "partido", "party", "tribu", "tribe", "empresa", "corporation",
               "institucion", "institution", "sociedad", "society", "banda", "gang")
_register_type("Family", "familia", "family", "familia_noble", "dinastia", "dynasty",
               "estirpe_familiar", "saga_familiar", "casa_noble", "noble_house")
_register_type("Government", "gobierno", "government", "estado", "state", "imperio",
               "empire", "republica", "republic", "monarquia", "monarchy", "senado",
               "senate", "parlamento", "parliament", "corte", "court", "administracion")
_register_type("Race", "raza", "race", "especie", "species", "linaje", "lineage", "estirpe")
_register_type("Culture", "cultura", "culture", "pueblo", "people", "nacion", "nation",
               "etnia", "ethnicity", "civilizacion", "civilization")
_register_type("Object", "objeto", "object", "item", "artefacto", "artifact", "artefact",
               "arma", "weapon", "armadura", "armor", "armour", "reliquia", "relic",
               "documento", "document", "libro", "book", "tesoro", "treasure",
               "vehiculo", "vehicle", "nave", "ship", "herramienta", "tool",
               "obra", "work", "carta", "letter", "mapa", "map", "moneda", "coin")
_register_type("Event", "evento", "event", "suceso", "batalla", "battle", "guerra", "war",
               "ceremonia", "ceremony", "catastrofe", "catastrophe", "festival",
               "torneo", "tournament", "asedio", "siege", "boda", "wedding",
               "funeral", "conflicto", "conflict", "acontecimiento", "tratado", "treaty",
               "revolucion", "revolution", "rebelion", "rebellion", "coronacion",
               "coronation", "viaje", "journey", "expedicion", "expedition",
               "suceso_historico", "historical_event", "hecho_historico")
_register_type("Period", "periodo", "period", "epoca", "era", "edad", "age",
               "cronologia", "chronology", "reinado", "reign", "dinastia_periodo",
               "siglo", "century", "etapa")
_register_type("Concept", "concepto", "concept", "idea", "virtud", "virtue",
               "filosofia", "philosophy", "idioma", "language", "lengua", "ciencia",
               "science", "arte", "art", "doctrina", "doctrine", "ideologia", "ideology")
_register_type("Religion", "religion", "fe", "faith", "iglesia", "church", "credo",
               "creed", "panteon", "pantheon")
_register_type("Belief", "creencia", "belief", "mito", "myth", "mitologia", "mythology",
               "leyenda", "legend", "supersticion", "superstition", "profecia", "prophecy")
_register_type("Custom", "costumbre", "custom", "tradicion", "tradition", "rito", "rite",
               "ley", "law", "norma", "norm", "codigo", "code", "etiqueta_social",
               "festividad", "holiday")
_register_type("Title", "titulo", "title", "cargo", "rank", "rango", "puesto", "position",
               "oficio", "office", "grado", "dignidad")
_register_type("Attribute", "atributo", "attribute", "caracteristica", "characteristic",
               "rasgo", "trait", "capacidad", "capability", "cualidad", "quality",
               "propiedad", "property")
_register_type("Rule", "regla", "rule", "mecanica", "mechanic", "hechizo", "spell",
               "conjuro", "magia", "magic", "habilidad", "ability", "skill", "tecnica",
               "technique", "kata", "ritual", "poder", "power", "dote", "feat", "talento",
               "talent", "ventaja", "advantage", "desventaja", "disadvantage")
_register_type(OTHER_SUBTYPE, "otro", "otra", "other", "desconocido", "unknown", "misc")


@dataclass(frozen=True)
class TypeMapping:
    """Proyeccion de una etiqueta de tipo sobre el catalogo del contrato."""

    original: str
    subtype: str
    canonical: Optional[str]
    #: `True` si la etiqueta ERA ya un tipo canonico (no hubo proyeccion).
    exact: bool


def map_entity_type(label: Any) -> TypeMapping:
    """Etiqueta de tipo (de un modelo o de un glosario) -> `TypeMapping`.

    Nunca devuelve `None`: lo desconocido es `Other` sin tipo canonico, y la
    etiqueta original se conserva para que la vea el revisor.
    """
    original = str(label or "").strip()[:64]
    if original in CANONICAL_ENTITY_TYPES:
        return TypeMapping(original, original, original, True)
    subtype = _TYPE_LABELS.get(_plain(original), OTHER_SUBTYPE)
    return TypeMapping(original, subtype, ENTITY_SUBTYPES[subtype], False)


def effective_subtype(mapping: TypeMapping) -> str:
    """Subtipo que se CONSERVA para una etiqueta: el conocido o el descubierto.

    Una etiqueta que el nucleo no conoce ("nave estelar", "gremio mercante
    menor", "constelacion") no se aplana a `Other`: esa palabra no dice nada y
    perderia justo lo que el modelo descubrio. Se conserva la etiqueta original
    como subtipo propio; `Other` queda solo para una etiqueta vacia.
    """
    if mapping.subtype != OTHER_SUBTYPE:
        return mapping.subtype
    return mapping.original.strip()[:64] or OTHER_SUBTYPE


# --------------------------------------------------------------------------
# Predicados del nucleo
# --------------------------------------------------------------------------
_ALL = list(CANONICAL_ENTITY_TYPES)
_AGENTS = ["Character", "Faction"]


def _p(predicate: str, domain: Iterable[str], rango: Iterable[str], *,
       symmetric: bool = False, transitive: bool = False, functional: bool = False,
       inverse_of: Optional[str] = None) -> dict:
    return {
        "predicate": predicate,
        "domain": list(domain),
        "range": list(rango),
        "inverse_of": inverse_of,
        "symmetric": symmetric,
        "transitive": transitive,
        "functional": functional,
    }


#: Predicados del nucleo, con la FORMA del contrato `game-profile` (nada de
#: claves extra: el esquema del perfil es `additionalProperties: false`). Los
#: diez primeros son los del perfil neutro de la plantilla, con los mismos
#: nombres; sus dominios se ensanchan solo donde la relacion existe en
#: cualquier juego (una faccion tambien pertenece a otra).
CORE_PREDICATES: tuple[dict, ...] = (
    _p("MEMBER_OF", _AGENTS, ["Faction"], inverse_of="HAS_MEMBER"),
    _p("HAS_MEMBER", ["Faction"], _AGENTS, inverse_of="MEMBER_OF"),
    _p("LEADS", _AGENTS, ["Faction", "Location", "Event"], inverse_of="LED_BY"),
    _p("LED_BY", ["Faction", "Location", "Event"], _AGENTS, inverse_of="LEADS"),
    _p("LIVES_IN", ["Character", "Faction"], ["Location"]),
    _p("LOCATED_IN", ["Character", "Object", "Location", "Event", "Faction"], ["Location"],
       transitive=True),
    _p("ALLY_OF", _AGENTS, _AGENTS, symmetric=True),
    _p("ENEMY_OF", _AGENTS, _AGENTS, symmetric=True),
    _p("OWNS", _AGENTS, ["Object", "Location"], inverse_of="OWNED_BY"),
    _p("OWNED_BY", ["Object", "Location"], _AGENTS, inverse_of="OWNS"),
    # -- implementados en el motor y ausentes del perfil neutro ---------------
    _p("RULES", _AGENTS, ["Location", "Faction"], inverse_of="RULED_BY"),
    _p("RULED_BY", ["Location", "Faction"], _AGENTS, inverse_of="RULES"),
    _p("RIVAL_OF", _AGENTS, _AGENTS, symmetric=True),
    _p("SIBLING_OF", ["Character"], ["Character"], symmetric=True),
    _p("PARENT_OF", ["Character"], ["Character"], inverse_of="CHILD_OF"),
    _p("CHILD_OF", ["Character"], ["Character"], inverse_of="PARENT_OF"),
    _p("SERVES", _AGENTS, _AGENTS),
    _p("WORKS_FOR", ["Character"], _AGENTS),
    _p("KILLED", _AGENTS, ["Character"]),
    _p("FOUNDED", _AGENTS, ["Faction", "Location", "Event"]),
    # -- genericos de rol --------------------------------------------------
    _p("SPOUSE_OF", ["Character"], ["Character"], symmetric=True),
    _p("PART_OF", ["Location", "Faction", "Object", "Event", "Concept"],
       ["Location", "Faction", "Object", "Event", "Concept"],
       transitive=True, inverse_of="HAS_PART"),
    _p("HAS_PART", ["Location", "Faction", "Object", "Event", "Concept"],
       ["Location", "Faction", "Object", "Event", "Concept"], inverse_of="PART_OF"),
    _p("CREATED", _AGENTS, ["Object", "Concept", "Location", "Faction", "Character"],
       inverse_of="CREATED_BY"),
    _p("CREATED_BY", ["Object", "Concept", "Location", "Faction", "Character"], _AGENTS,
       inverse_of="CREATED"),
    _p("WORSHIPS", _AGENTS, ["Character", "Concept"]),
    _p("PARTICIPATED_IN", _AGENTS, ["Event"]),
    # -- core-2.1.0: jerarquia, tiempo, territorio, linaje y practica ----------
    _p("SUBORDINATE_OF", _AGENTS, _AGENTS, transitive=True, inverse_of="SUPERIOR_OF"),
    _p("SUPERIOR_OF", _AGENTS, _AGENTS, transitive=True, inverse_of="SUBORDINATE_OF"),
    _p("HOLDS_TITLE", _AGENTS, ["Concept"]),
    _p("SUCCESSOR_OF", _AGENTS, _AGENTS),
    _p("PRECEDES", ["Event"], ["Event"], transitive=True, inverse_of="FOLLOWS"),
    _p("FOLLOWS", ["Event"], ["Event"], transitive=True, inverse_of="PRECEDES"),
    _p("BORDERS", ["Location", "Faction"], ["Location", "Faction"], symmetric=True),
    _p("ORIGINATES_FROM", ["Character", "Faction", "Object", "Concept"],
       ["Location", "Faction"]),
    _p("DESCENDS_FROM", ["Character", "Faction"], ["Character", "Faction"], transitive=True),
    _p("FRIEND_OF", ["Character"], ["Character"], symmetric=True),
    _p("PRACTICES", _AGENTS, ["Concept"]),
    _p("ALIAS_OF", _ALL, _ALL, symmetric=True),
    _p(GENERIC_RELATION, _ALL, _ALL, symmetric=True),
)

#: Definiciones ONTOLOGICAS (que significa el predicado), para el prompt. Es la
#: misma tabla que antes vivia en `extraction/ontology_prompt.py`, ampliada.
CORE_PREDICATE_DEFINITIONS: dict[str, str] = {
    "MEMBER_OF": "el sujeto pertenece al grupo, casa u organizacion del objeto",
    "HAS_MEMBER": "el grupo sujeto cuenta al objeto entre sus miembros",
    "LEADS": "el sujeto dirige, manda o encabeza al objeto",
    "LED_BY": "el grupo sujeto esta dirigido por el objeto",
    "RULES": "el sujeto gobierna el territorio o dominio del objeto",
    "RULED_BY": "el territorio o dominio sujeto esta gobernado por el objeto",
    "LOCATED_IN": "el sujeto se encuentra fisicamente dentro del lugar objeto",
    "LIVES_IN": "el sujeto reside habitualmente en el lugar objeto",
    "ALLY_OF": "sujeto y objeto estan aliados; la relacion vale en los dos sentidos",
    "RIVAL_OF": "sujeto y objeto se oponen o compiten; vale en los dos sentidos",
    "ENEMY_OF": "sujeto y objeto son enemigos declarados; vale en los dos sentidos",
    "SIBLING_OF": "sujeto y objeto son hermanos; vale en los dos sentidos",
    "PARENT_OF": "el sujeto es progenitor del objeto",
    "CHILD_OF": "el sujeto es descendiente directo del objeto",
    "SPOUSE_OF": "sujeto y objeto estan casados o unidos; vale en los dos sentidos",
    "OWNS": "el sujeto posee el objeto",
    "OWNED_BY": "el sujeto pertenece como propiedad al objeto",
    "SERVES": "el sujeto sirve o jura lealtad al objeto sin ser necesariamente miembro",
    "KILLED": "el sujeto dio muerte al objeto",
    "FOUNDED": "el sujeto fundo o creo el objeto",
    "WORKS_FOR": "el sujeto trabaja para el objeto sin afirmar pertenencia formal",
    "PART_OF": "el sujeto es una parte o subdivision del objeto (region de un reino, "
               "rama de una orden, capitulo de una guerra)",
    "HAS_PART": "el objeto es una parte o subdivision del sujeto",
    "CREATED": "el sujeto creo, forjo, escribio o fabrico el objeto",
    "CREATED_BY": "el sujeto fue creado, forjado, escrito o fabricado por el objeto",
    "WORSHIPS": "el sujeto venera o rinde culto al objeto (una deidad o una creencia)",
    "PARTICIPATED_IN": "el sujeto tomo parte en el evento objeto",
    "SUBORDINATE_OF": "el sujeto esta por debajo del objeto en una jerarquia (vasallo, "
                      "subordinado, rango inferior, filial)",
    "SUPERIOR_OF": "el sujeto esta por encima del objeto en una jerarquia",
    "HOLDS_TITLE": "el sujeto ostenta el titulo, cargo o rango del objeto",
    "SUCCESSOR_OF": "el sujeto sucede al objeto en un cargo, titulo, trono o dominio",
    "PRECEDES": "el acontecimiento sujeto ocurrio antes que el objeto",
    "FOLLOWS": "el acontecimiento sujeto ocurrio despues que el objeto",
    "BORDERS": "sujeto y objeto son territorios que limitan entre si; vale en los dos "
               "sentidos",
    "ORIGINATES_FROM": "el sujeto procede o es originario del lugar o grupo objeto",
    "DESCENDS_FROM": "el sujeto desciende del objeto por linaje, no necesariamente "
                     "de forma directa",
    "FRIEND_OF": "sujeto y objeto son amigos; vale en los dos sentidos",
    "PRACTICES": "el sujeto sigue o practica la religion, costumbre, disciplina o "
                 "doctrina del objeto",
    "ALIAS_OF": "sujeto y objeto son DOS NOMBRES de la misma entidad (apodo, titulo "
                "por el que se la conoce, nombre antiguo); vale en los dos sentidos",
    GENERIC_RELATION: "el texto AFIRMA una relacion entre sujeto y objeto que ningun "
                      "otro predicado describe; usalo SOLO entonces y escribe en "
                      "'relation_label' tu etiqueta breve de la relacion",
}

#: Predicados que NO se proponen como confundibles de los demas: abarcan todos
#: los tipos, y listarlos como alternativa obligatoria de cada predicado
#: empujaria al modelo a usarlos de segundo candidato por sistema.
NON_CONFUSABLE: frozenset[str] = frozenset({GENERIC_RELATION, "ALIAS_OF"})

#: Etiquetas de relacion (es/en) que un MODELO puede escribir en lugar del
#: nombre del predicado. Se comparan ya normalizadas por `_plain`, en
#: mayusculas. No son frases buscadas en la fuente.
_PREDICATE_LABELS: dict[str, str] = {}


def _register_predicate(predicate: str, *labels: str) -> None:
    for label in labels:
        _PREDICATE_LABELS[_plain(label).upper()] = predicate


_register_predicate("MEMBER_OF", "pertenece_a", "miembro_de", "es_miembro_de", "belongs_to",
                    "member", "afiliado_a", "affiliated_with")
_register_predicate("HAS_MEMBER", "tiene_miembro", "tiene_como_miembro", "has_members")
_register_predicate("LEADS", "lidera", "dirige", "lider_de", "encabeza", "comanda",
                    "manda", "leader_of", "commands", "jefe_de", "capitanea")
_register_predicate("LED_BY", "liderado_por", "dirigido_por", "dirigida_por",
                    "comandado_por", "commanded_by")
_register_predicate("RULES", "gobierna", "reina_en", "reina_sobre", "gobernante_de",
                    "governs", "ruler_of", "señor_de", "senor_de", "lord_of")
_register_predicate("RULED_BY", "gobernado_por", "gobernada_por", "governed_by")
_register_predicate("LIVES_IN", "vive_en", "reside_en", "habita_en", "resides_in",
                    "dwells_in")
_register_predicate("LOCATED_IN", "ubicado_en", "ubicada_en", "situado_en", "situada_en",
                    "esta_en", "se_encuentra_en", "localizado_en", "located_at", "in")
_register_predicate("PART_OF", "parte_de", "forma_parte_de", "subdivision_de",
                    "region_de", "rama_de", "is_part_of")
_register_predicate("HAS_PART", "contiene", "tiene_parte", "comprende", "contains",
                    "has_part")
_register_predicate("ALLY_OF", "aliado_de", "aliada_de", "aliados", "aliado_con",
                    "allied_with", "ally", "alianza_con")
_register_predicate("ENEMY_OF", "enemigo_de", "enemiga_de", "enemigos", "enemy",
                    "en_guerra_con", "at_war_with", "hostil_a")
_register_predicate("RIVAL_OF", "rival_de", "rivales", "compite_con", "rival",
                    "competes_with")
_register_predicate("SIBLING_OF", "hermano_de", "hermana_de", "hermanos", "brother_of",
                    "sister_of", "sibling")
_register_predicate("PARENT_OF", "padre_de", "madre_de", "progenitor_de", "father_of",
                    "mother_of", "parent")
_register_predicate("CHILD_OF", "hijo_de", "hija_de", "descendiente_de", "son_of",
                    "daughter_of", "child", "heredero_de", "heir_of")
_register_predicate("SPOUSE_OF", "esposo_de", "esposa_de", "casado_con", "casada_con",
                    "conyuge_de", "married_to", "spouse", "consorte_de")
_register_predicate("OWNS", "posee", "propietario_de", "dueno_de", "dueño_de", "porta",
                    "empuna", "empuña", "possesses", "wields", "owner_of")
_register_predicate("OWNED_BY", "poseido_por", "poseida_por", "propiedad_de",
                    "owned_by", "wielded_by")
_register_predicate("SERVES", "sirve_a", "sirve", "vasallo_de", "leal_a",
                    "jura_lealtad_a", "servant_of", "serves_under", "obedece_a",
                    "al_servicio_de")
_register_predicate("WORKS_FOR", "trabaja_para", "empleado_de", "empleada_de",
                    "employed_by")
_register_predicate("KILLED", "mato_a", "mato", "asesino_a", "asesino", "dio_muerte_a",
                    "killed", "slew", "murdered")
_register_predicate("FOUNDED", "fundo", "fundador_de", "fundadora_de", "founder_of",
                    "established")
_register_predicate("CREATED", "creo", "forjo", "creador_de", "creadora_de", "escribio",
                    "fabrico", "made", "forged", "wrote", "creator_of")
_register_predicate("CREATED_BY", "creado_por", "creada_por", "forjado_por", "forjada_por",
                    "escrito_por", "escrita_por", "fabricado_por", "made_by",
                    "forged_by", "written_by")
_register_predicate("WORSHIPS", "adora", "venera", "rinde_culto_a", "devoto_de",
                    "devota_de", "worships", "devotee_of")
_register_predicate("PARTICIPATED_IN", "participo_en", "lucho_en", "combatio_en",
                    "tomo_parte_en", "fought_in", "took_part_in", "participant_in")
_register_predicate("SUBORDINATE_OF", "subordinado_a", "subordinada_a", "subordinado_de",
                    "vasallo_feudal_de", "a_las_ordenes_de", "bajo_el_mando_de",
                    "subordinate_of", "reports_to", "inferior_a", "filial_de")
_register_predicate("SUPERIOR_OF", "superior_de", "jefe_superior_de", "senor_feudal_de",
                    "superior_of", "manda_sobre", "por_encima_de")
_register_predicate("HOLDS_TITLE", "ostenta", "ostenta_el_titulo", "tiene_el_cargo",
                    "ocupa_el_cargo", "con_titulo", "holds_title", "titled", "es_titulado")
_register_predicate("SUCCESSOR_OF", "sucesor_de", "sucesora_de", "sucede_a", "sucedio_a",
                    "successor_of", "succeeds", "succeeded")
_register_predicate("PRECEDES", "precede", "precede_a", "anterior_a", "antes_de",
                    "precedes", "before")
_register_predicate("FOLLOWS", "sigue_a", "posterior_a", "despues_de", "tras",
                    "follows", "after")
_register_predicate("BORDERS", "limita_con", "linda_con", "frontera_con", "fronteriza_con",
                    "vecino_de", "borders", "adjacent_to", "colinda_con")
_register_predicate("ORIGINATES_FROM", "procede_de", "originario_de", "originaria_de",
                    "natural_de", "nacido_en", "nacida_en", "viene_de", "origin",
                    "originates_from", "comes_from", "born_in")
_register_predicate("DESCENDS_FROM", "desciende_de", "descends_from", "descendant_of")
_register_predicate("FRIEND_OF", "amigo_de", "amiga_de", "amigos", "friend_of", "friend",
                    "amistad_con")
_register_predicate("PRACTICES", "practica", "profesa", "sigue_la_costumbre",
                    "practices", "follows_tradition")
_register_predicate("ALIAS_OF", "alias_de", "conocido_como", "conocida_como",
                    "tambien_llamado", "tambien_llamada", "apodo_de", "apodado",
                    "also_known_as", "aka", "same_as", "mismo_que")
_register_predicate(GENERIC_RELATION, "relacionado_con", "relacionada_con",
                    "related", "related_to", "otro", "other", "relacion")


def label_key(raw: Any) -> str:
    """Etiqueta de relacion -> clave `MAYUSCULAS_CON_GUION`, sin acentos."""
    return _plain(raw).upper()


def map_predicate_label(raw: Any, allowed: Iterable[str]) -> Optional[str]:
    """Predicado de `allowed` al que corresponde la etiqueta `raw`, o `None`.

    Orden: el nombre tal cual (ya es un predicado), y despues la tabla de
    sinonimos. NO cae a `RELATED_TO` por su cuenta: eso lo decide quien llama,
    y solo cuando ningun candidato sobrevivio (ver `extraction/payload.py`).
    """
    permitidos = set(allowed)
    key = label_key(raw)
    if not key:
        return None
    if key in permitidos:
        return key
    destino = _PREDICATE_LABELS.get(key)
    if destino is not None and destino in permitidos:
        return destino
    return None


# --------------------------------------------------------------------------
# Honorificos genericos (resolucion de identidad)
# --------------------------------------------------------------------------
#: Tratamientos que pueden encabezar un nombre propio en CUALQUIER juego. Los de
#: un juego concreto (titulos propios de su mundo) NO van aqui: vienen de
#: `GameProfile.titles`, que es dato del perfil. Se comparan normalizados.
#:
#: Lista CORTA a proposito. Fuera quedan los tratamientos que tambien forman
#: nombres de LUGAR ("San", "Santa": "Santa Clara" no es "Clara") o que son
#: nombre propio por si solos ("Dama Blanca", "General"): recortarlos haria que
#: un lugar alcanzase a un personaje con senal exacta.
GENERIC_HONORIFICS: frozenset[str] = frozenset({
    "senor", "senora", "senorita", "don", "dona", "sir", "lord", "lady",
    "maese", "fray", "sor", "mr", "mrs", "ms", "miss",
    "rey", "reina", "principe", "princesa", "king", "queen", "prince", "princess",
    "duque", "duquesa", "duke", "duchess", "conde", "condesa", "count", "countess",
    "baron", "baronesa", "baroness", "marques", "marquesa", "emperador", "emperatriz",
    "emperor", "empress", "capitan", "capitana", "captain", "sargento",
    "sergeant", "teniente", "lieutenant", "comandante", "commander",
})


# --------------------------------------------------------------------------
# Perfil efectivo = nucleo + perfil del juego
# --------------------------------------------------------------------------
def core_predicates() -> list[dict]:
    """Copia profunda de los predicados del nucleo (nadie muta la tabla)."""
    return copy.deepcopy(list(CORE_PREDICATES))


def _ordered_union(*seqs: Iterable[str]) -> list[str]:
    out: list[str] = []
    for seq in seqs:
        for item in seq:
            if item not in out:
                out.append(item)
    return out


def effective_profile_doc(doc: Mapping[str, Any]) -> dict:
    """Documento `game-profile` con el NUCLEO unido. Puro: no muta `doc`.

    Dos regimenes, y los dos respetan el contrato (`un perfil restringe o
    reordena; no inventa tipos nuevos`):

    * perfil `generic` (el neutro de la plantilla o cualquier juego que no
      declara el suyo): ES el nucleo. Recibe los seis tipos canonicos, todos
      los predicados del nucleo que no declara, y los que si declara se
      ensanchan con el dominio/rango del nucleo. Lo que el perfil declare de
      simetria, inversa o funcionalidad se conserva;
    * perfil PROPIO de un juego (`profile_id` distinto de `generic`): su
      restriccion de tipos manda. Solo se anaden los predicados del nucleo que
      el perfil no declara, recortados a los tipos que el perfil admite (y
      solo si les queda dominio y rango). Lo declarado no se toca.

    Una inversa del nucleo que apuntaria a un predicado que no queda en el
    perfil se anula, para que el documento siga siendo valido.
    """
    out = copy.deepcopy(dict(doc))
    es_generico = str(out.get("profile_id") or "") == "generic"
    declarados = [dict(p) for p in out.get("predicates") or ()]
    nombres = {p["predicate"] for p in declarados}
    tipos_perfil = [t for t in (out.get("entity_types") or ()) if t in CANONICAL_ENTITY_TYPES]

    if es_generico:
        tipos = _ordered_union(tipos_perfil, CANONICAL_ENTITY_TYPES)
    else:
        tipos = list(out.get("entity_types") or ()) or list(CANONICAL_ENTITY_TYPES)
    admitidos = set(tipos)

    nucleo = {p["predicate"]: p for p in core_predicates()}
    ensanchados: list[str] = []
    if es_generico:
        for p in declarados:
            base = nucleo.get(p["predicate"])
            if base is None:
                continue
            dom = _ordered_union(p.get("domain") or (), base["domain"])
            rng = _ordered_union(p.get("range") or (), base["range"])
            if dom != list(p.get("domain") or ()) or rng != list(p.get("range") or ()):
                ensanchados.append(p["predicate"])
            p["domain"], p["range"] = dom, rng

    anadidos: list[dict] = []
    for nombre, base in nucleo.items():
        if nombre in nombres:
            continue
        dom = [t for t in base["domain"] if t in admitidos]
        rng = [t for t in base["range"] if t in admitidos]
        if not dom or not rng:
            continue
        anadidos.append(dict(base, domain=dom, range=rng))

    predicados = declarados + anadidos
    finales = {p["predicate"] for p in predicados}
    for p in predicados:
        if p.get("inverse_of") and p["inverse_of"] not in finales:
            p["inverse_of"] = None

    out["entity_types"] = tipos
    out["predicates"] = predicados
    meta = dict(out.get("metadata") or {})
    meta["core_ontology"] = {
        "version": CORE_ONTOLOGY_VERSION,
        "added_predicates": [p["predicate"] for p in anadidos],
        "widened_predicates": ensanchados,
        "regime": "generic" if es_generico else "game_profile",
    }
    out["metadata"] = meta
    return out


def effective_profile(profile: Any) -> Any:
    """`GameProfile` efectivo (nucleo + perfil). Valida contra el contrato."""
    from .contracts.game_profile import GameProfile  # noqa: PLC0415 - import ligero

    return GameProfile.from_dict(effective_profile_doc(profile.to_dict()))


def generic_profile_doc(workspace: str) -> dict:
    """Perfil `generic` COMPLETO de un juego sin perfil: el nucleo y nada mas.

    Sin alias, titulos, facciones, calendarios ni ejemplos: ningun dato de
    juego inventado. Mismo sobre que el perfil neutro de la plantilla.
    """
    base = {
        "contract_id": "game-profile/v3-internal-v1",
        "contract_version": "1.0.0",
        "workspace": workspace,
        "source_asset_id": f"profile:{workspace}",
        "source_hash": {"algorithm": "sha256", "value": "0" * 64},
        "provider_trace": [{
            "step": "profile.load",
            "provider": "local",
            "name": "s9k.knowledge_v3",
            "version": "3.0.0",
            "model": None,
            "produced": ["predicates", "entity_types"],
        }],
        "produced_by_step": "profile.load",
        "profile_id": "generic",
        "profile_version": "1.0.0",
        "core_ontology_version": "core-1.4.0",
        "entity_types": list(CANONICAL_ENTITY_TYPES),
        "predicates": [],
        "aliases": [],
        "titles": [],
        "factions": [],
        "calendars": [],
        "identity_rules": [],
        "ambiguous_terms": [],
        "source_priorities": [
            {"source_kind": "MARKDOWN", "priority": 80},
            {"source_kind": "TEXT", "priority": 75},
            {"source_kind": "TABLE", "priority": 70},
            {"source_kind": "AUDIO", "priority": 50},
            {"source_kind": "IMAGE", "priority": 30},
        ],
        "evaluation_examples": [],
    }
    return effective_profile_doc(base)


def render_subtypes() -> str:
    """Linea del prompt con la proyeccion subtipo -> tipo canonico."""
    partes = []
    for subtipo, canonico in ENTITY_SUBTYPES.items():
        destino = canonico or "sin tipo"
        partes.append(f"{subtipo} ({ENTITY_SUBTYPE_DESCRIPTIONS[subtipo]}) -> {destino}")
    return "; ".join(partes)


__all__ = [
    "CANONICAL_ENTITY_TYPES",
    "CORE_ONTOLOGY_VERSION",
    "CORE_PREDICATES",
    "CORE_PREDICATE_DEFINITIONS",
    "ENTITY_SUBTYPES",
    "ENTITY_SUBTYPE_DESCRIPTIONS",
    "GENERIC_HONORIFICS",
    "GENERIC_RELATION",
    "NON_CONFUSABLE",
    "OTHER_SUBTYPE",
    "TypeMapping",
    "core_predicates",
    "effective_subtype",
    "effective_profile",
    "effective_profile_doc",
    "generic_profile_doc",
    "label_key",
    "map_entity_type",
    "map_predicate_label",
    "render_subtypes",
]
