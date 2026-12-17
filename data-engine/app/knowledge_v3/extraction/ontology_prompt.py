# -*- coding: utf-8 -*-
"""Ontologia COMPILADA desde el `GameProfile` y prompt que la lleva al modelo.

La diferencia con el camino anterior no es de redaccion, es de arquitectura. El
prompt generico de `ollama.py` no dice que predicados existen: deja que el
modelo invente uno y despues se tira la propuesta con `PREDICATE_NOT_IN_PROFILE`
—se paga la llamada entera para descartarla—. Aqui el modelo recibe la
ontologia REAL del workspace y ELIGE dentro de ella, o se abstiene.

Que se compila, y de donde sale cada cosa:

    predicados         GameProfile.predicates (dominio, rango, simetria, inverso)
    definicion         catalogo del nucleo (`CORE_PREDICATE_DEFINITIONS`) y, si
                       el predicado no esta, una definicion DERIVADA de su
                       dominio/rango. Nunca se deja un predicado sin explicar
    confundible_con    CALCULADO: inverso, simetricos hermanos y predicados que
                       comparten dominio y rango. Es lo que hace que el modelo
                       distinga MEMBER_OF de LEADS en vez de jugarselo a suerte
    tipos de entidad   GameProfile.entity_types; si el perfil no los declara, el
                       catalogo canonico de `base.ALLOWED_ENTITY_TYPES`
    glosario           `Lexicon` del workspace (glosario V1 + alias del perfil)
    entidades conocidas del glosario, para RECONOCERLAS. Se dice explicitamente
                       que la lista no es cerrada: descubrir entidades nuevas es
                       el objetivo, no un efecto colateral

Limite del contrato congelado (documentado, no rodeado): `game-profile/
v3-internal-v1` no tiene campo `definition` ni `confusable_with`. Por eso la
definicion viene del catalogo del nucleo y la confundibilidad se calcula. Si un
dia el perfil los declara, este modulo los prefiere sin cambiar el prompt.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from ..contracts import SourceEpisode
from ..generic_ontology import (
    CORE_PREDICATE_DEFINITIONS,
    GENERIC_RELATION,
    NON_CONFUSABLE,
    render_subtypes,
)
from .base import ALLOWED_ENTITY_TYPES
from .text import EvidenceIndex

#: Version del compilador de ontologia. Va en la traza: dos ejecuciones con
#: prompts distintos no son comparables, y hay que poder verlo en el informe.
#: 1.3.0: subtipos de entidad con etiqueta original, `relation_label` para lo
#: que ningun predicado describe y definiciones del nucleo generico.
#: 1.4.0 (revision 1 del motor, 17-dic): prompt NEUTRAL de dominio (novela,
#: historia, mundos reales o ficticios, rol); un tipo que no encaja en ningun
#: subtipo se tipa con el canonico mas cercano y conserva su etiqueta como
#: subtipo descubierto (antes se pedia dejarlo sin tipo y la entidad no podia
#: darse de alta); la TAREA ya no manda a `abstentions` lo que el predicado
#: generico puede conservar (contradecia la regla 3); `attributes` literales
#: por mencion; relaciones jerarquicas y temporales pedidas expresamente; y
#: bloque de ENTIDADES YA MENCIONADAS en episodios anteriores del MISMO
#: documento (contexto entre fragmentos). Nucleo `core-2.1.0`.
#: 1.5.0 (puesta a punto para CPU, 17-dic): MISMO contenido, otro ORDEN y sin
#: repeticiones. Ollama reutiliza el prefijo que dos peticiones seguidas
#: comparten; todo lo que no depende del episodio (ontologia, tarea, ejemplos y
#: esquema) va primero (`prefijo_fijo`) y lo que cambia (entidades del grafo y
#: del documento, episodio y texto) al final. La lista de confundibles ya no se
#: repite entera en cada predicado: la regla se dice una vez y cada predicado
#: lista los suyos solo si son pocos. Las entidades de contexto van acotadas por
#: caracteres y lo que no cabe SE CUENTA (`PromptDelEpisodio`). El esquema ya no
#: lleva `0.0` de relleno: el modelo lo copiaba como confianza.
ONTOLOGY_PROMPT_VERSION = "1.5.0"

#: Con mas confundibles que estos, el predicado no los enumera: remite a la
#: regla general del bloque CONFUNDIBLES (son, por construccion, los que
#: comparten tipos). Solo se aplica a las listas CALCULADAS; una declarada por
#: el perfil se escribe siempre entera.
MAX_CONFUNDIBLES_LISTADOS = 8

#: Presupuesto de caracteres de los dos bloques de entidades de contexto. Junto
#: con el prefijo fijo y `DEFAULT_MAX_CHARS` es lo que garantiza que la peticion
#: cabe en `ollama_client.NUM_CTX_ESTABLE`.
MAX_CARACTERES_CONOCIDAS = 1500
MAX_CARACTERES_DOCUMENTO = 2000

# `CORE_PREDICATE_DEFINITIONS` vive en `knowledge_v3.generic_ontology` (una
# sola fuente para el perfil efectivo y para el prompt) y se reexporta aqui con
# el mismo nombre de siempre.


@dataclass(frozen=True)
class PredicateSpec:
    """Un predicado permitido, tal y como lo ve el modelo."""

    predicate: str
    definition: str
    domain: tuple[str, ...]
    range: tuple[str, ...]
    symmetric: bool = False
    transitive: bool = False
    functional: bool = False
    inverse_of: Optional[str] = None
    confusable_with: tuple[str, ...] = ()
    #: `True` si la lista la DECLARA el perfil: entonces se escribe entera.
    confusables_declared: bool = False

    def render(self, *, entity_types: Sequence[str] = ()) -> str:
        """`entity_types`: todos los del mundo, para decir "cualquiera" y no
        repetir la lista completa en cada predicado que los admite todos."""
        todos = set(entity_types)

        def tipos(valores: tuple[str, ...]) -> str:
            if len(todos) > 3 and set(valores) >= todos:
                return "cualquiera"
            return ", ".join(valores)

        partes = [
            f"- {self.predicate}: {self.definition}",
            f"    sujeto: {tipos(self.domain)} | objeto: {tipos(self.range)}",
        ]
        rasgos = []
        if self.symmetric:
            rasgos.append("simetrico (da igual el orden)")
        if self.transitive:
            rasgos.append("transitivo")
        if self.functional:
            rasgos.append("funcional (un solo objeto valido a la vez)")
        if self.inverse_of:
            rasgos.append(f"inverso de {self.inverse_of}")
        if rasgos:
            partes.append(f"    rasgos: {'; '.join(rasgos)}")
        if self.confusable_with and (
            self.confusables_declared
            or len(self.confusable_with) <= MAX_CONFUNDIBLES_LISTADOS
        ):
            partes.append(f"    no confundir con: {', '.join(self.confusable_with)}")
        return "\n".join(partes)


@dataclass(frozen=True)
class OntologySpec:
    """Ontologia efectiva de un workspace, lista para renderizar."""

    profile_id: str
    entity_types: tuple[str, ...]
    predicates: tuple[PredicateSpec, ...]
    known_entities: tuple[tuple[str, Optional[str]], ...] = ()
    titles: tuple[str, ...] = ()
    ambiguous_terms: tuple[str, ...] = ()
    calendars: tuple[dict, ...] = ()
    version: str = ONTOLOGY_PROMPT_VERSION

    @property
    def predicate_names(self) -> tuple[str, ...]:
        return tuple(p.predicate for p in self.predicates)

    def render(self, *, max_entities: int = 60) -> str:
        """Ontologia entera: la parte fija y las entidades conocidas."""
        conocidas, _ = self.render_conocidas(max_entities=max_entities)
        return "\n\n".join(b for b in (self.render_fijo(), conocidas) if b)

    def render_fijo(self) -> str:
        """Lo que no cambia entre episodios ni al crecer el grafo. Determinista:
        mismo perfil, mismo texto. Encabeza el prompt (ver `prefijo_fijo`)."""
        lineas = [
            f"ONTOLOGIA DEL WORKSPACE (perfil {self.profile_id}, v{self.version})",
            "",
            f"TIPOS DE ENTIDAD PERMITIDOS: {', '.join(self.entity_types)}",
            "SUBTIPOS (punto de partida, NO lista cerrada). Si la entidad es de uno de "
            "estos, pon en 'type' el tipo de la derecha y en 'type_label' el subtipo. Si "
            "es de una clase que no esta en la lista, NO la omitas ni la fuerces a un "
            "subtipo que no es: pon en 'type' el tipo permitido mas cercano (Concept para "
            "lo abstracto) y en 'type_label' TU nombre breve de esa clase; se conserva "
            "como tipo nuevo. Deja 'type_candidates' vacio solo si ningun tipo permitido "
            "le cuadra en absoluto: " + render_subtypes(),
        ]
        sueltos = [n for n in self.predicate_names if n in NON_CONFUSABLE]
        if any(p.confusable_with for p in self.predicates):
            # No basta con avisar de que se confunden: hay que decirle QUE HACER
            # con ello. Medido en dev: con "no confundir con" a secas el modelo
            # devolvia siempre UN solo candidato, asi que la capacidad de
            # desempate del motor no se ejercitaba nunca.
            lineas += [
                "",
                "CONFUNDIBLES: son confundibles entre si el predicado y su inverso, y todos "
                "los que admiten los mismos tipos de sujeto y objeto (tambien cruzados). Los "
                "que un predicado trae en 'no confundir con' —y, si no trae lista, los de "
                "sus mismos tipos— son, por eso mismo, CANDIDATOS ALTERNATIVOS obligatorios "
                "si dudas." + (
                    f" Excepcion: {', '.join(sueltos)} nunca van como alternativa."
                    if sueltos else ""
                ),
            ]
        lineas += ["", "PREDICADOS PERMITIDOS (elige de esta lista, o abstente):"]
        lineas.extend(p.render(entity_types=self.entity_types) for p in self.predicates)
        if GENERIC_RELATION in self.predicate_names:
            lineas += [
                "",
                f"Si el texto AFIRMA una relacion entre dos entidades mencionadas y ningun "
                f"predicado especifico la describe, NO la omitas: usa {GENERIC_RELATION} "
                "y escribe SIEMPRE en 'relation_label' tu etiqueta breve y especifica (p. ej. "
                "'mentor_de', 'rescato_a', 'firmo_tratado_con'); esa etiqueta se conserva "
                f"como el nombre de la relacion. Nunca uses {GENERIC_RELATION} si un "
                "predicado especifico encaja, ni una etiqueta vaga como 'relacionado'.",
            ]
        if self.titles:
            lineas += [
                "",
                "CARGOS Y TITULOS (no son entidades por si solos): " + ", ".join(self.titles),
            ]
        if self.ambiguous_terms:
            lineas += [
                "",
                "TERMINOS AMBIGUOS (no decidas a quien se refieren; marcalos igual "
                "como mencion): " + ", ".join(self.ambiguous_terms),
            ]
        if self.calendars:
            marcas = [
                f"{c.get('epoch_label')} ({', '.join(c.get('units') or [])})"
                for c in self.calendars
                if c.get("epoch_label")
            ]
            if marcas:
                lineas += ["", "CALENDARIOS DEL MUNDO: " + "; ".join(marcas)]
        return "\n".join(lineas)

    def render_conocidas(
        self,
        *,
        texto: str = "",
        max_entities: int = 60,
        max_chars: int = MAX_CARACTERES_CONOCIDAS,
    ) -> tuple[str, int]:
        """Bloque de ENTIDADES YA CONOCIDAS y cuantas se quedaron fuera.

        Es la parte que crece con el grafo, asi que NO va en el prefijo fijo. Si
        no caben todas, entran primero las que comparten una palabra con el
        `texto` del episodio: son las unicas que aqui se pueden reconocer.
        """
        if not self.known_entities:
            return "", 0
        palabras = _palabras(texto)
        orden = sorted(
            range(len(self.known_entities)),
            key=lambda i: (not (_palabras(self.known_entities[i][0]) & palabras), i),
        )
        partes, fuera = _acotar(
            [_con_tipo(*self.known_entities[i]) for i in orden], max_entities, max_chars
        )
        return (
            "ENTIDADES YA CONOCIDAS (para RECONOCERLAS, no para limitarte a ellas;\n"
            "encontrar entidades nuevas que no esten en esta lista es parte del trabajo):\n"
            "  " + "; ".join(partes),
            fuera,
        )


_PALABRA = re.compile(r"\w{4,}")


def _palabras(texto: str) -> set[str]:
    """Palabras de 4 letras o mas, en minusculas (las cortas son articulos)."""
    return set(_PALABRA.findall((texto or "").lower()))


def _con_tipo(nombre: str, tipo: Optional[str]) -> str:
    return f"{nombre[:80]} ({tipo})" if tipo else nombre[:80]


def _acotar(partes: Sequence[str], max_entities: int, max_chars: int) -> tuple[list[str], int]:
    """Las primeras que caben en los dos topes, y cuantas NO han cabido."""
    dentro: list[str] = []
    usados = 0
    for parte in partes[: max(1, int(max_entities))]:
        usados += len(parte) + 2
        if dentro and usados > max_chars:
            break
        dentro.append(parte)
    return dentro, len(partes) - len(dentro)


def _generic_definition(predicate: str, domain: Sequence[str], rango: Sequence[str]) -> str:
    """Definicion DERIVADA para un predicado que el nucleo no describe.

    Fea a proposito: se lee como lo que es (una definicion generada), para que
    nadie la confunda con una definicion curada. Antes que dejar un predicado
    sin explicar, se explica con lo unico que el perfil garantiza.
    """
    legible = predicate.replace("_", " ").lower()
    return (
        f"relacion '{legible}' entre un sujeto de tipo "
        f"{'/'.join(domain)} y un objeto de tipo {'/'.join(rango)} "
        "(definicion derivada del perfil: el perfil no declara una descripcion)"
    )


def _confusables(entry: dict, todos: Sequence[dict]) -> tuple[str, ...]:
    """Predicados con los que este se confunde, CALCULADO desde el perfil.

    Tres familias, todas verificables: el inverso declarado, los que comparten
    dominio y rango (mismo hueco de tipos = misma trampa) y los que invierten
    dominio y rango (misma frase leida al reves). Sin esto, un modelo que ve
    MEMBER_OF y LEADS con el mismo dominio y el mismo rango no tiene ninguna
    razon para preferir uno.
    """
    nombre = entry["predicate"]
    # Los predicados que abarcan TODOS los tipos (`RELATED_TO`, `ALIAS_OF`)
    # comparten hueco con cualquiera; listarlos como alternativa obligatoria de
    # cada predicado empujaria al modelo a ponerlos de segundo candidato por
    # sistema. Ni se proponen como confundibles ni reciben confundibles.
    if nombre in NON_CONFUSABLE:
        return ()
    dom, rng = set(entry["domain"]), set(entry["range"])
    fuera: set[str] = set()
    if entry.get("inverse_of"):
        fuera.add(str(entry["inverse_of"]))
    for otro in todos:
        if otro["predicate"] == nombre or otro["predicate"] in NON_CONFUSABLE:
            continue
        odom, orng = set(otro["domain"]), set(otro["range"])
        if (dom & odom and rng & orng) or (dom & orng and rng & odom):
            fuera.add(otro["predicate"])
    return tuple(sorted(fuera))


def compile_ontology(
    profile: Any,
    *,
    lexicon: Any = None,
    entity_types: Sequence[str] = ALLOWED_ENTITY_TYPES,
    max_entities: Optional[int] = None,
) -> OntologySpec:
    """Compila el `GameProfile` (y el lexico del workspace) en una `OntologySpec`.

    Sin perfil no hay ontologia y no hay extraccion semantica: devolver una
    lista vacia de predicados seria pedirle al modelo que invente, que es
    exactamente el fallo que este bloque corrige. Quien llama debe tratarlo.
    """
    if profile is None:
        raise ValueError(
            "no hay GameProfile: sin ontologia el extractor semantico no puede "
            "pedir un predicado cerrado y volveria a inventarlo"
        )
    crudos = [dict(p) for p in getattr(profile, "predicates", ()) or ()]
    if not crudos:
        raise ValueError("el GameProfile no declara predicados")

    specs: list[PredicateSpec] = []
    for entry in sorted(crudos, key=lambda p: str(p["predicate"])):
        nombre = str(entry["predicate"])
        dom = tuple(entry.get("domain") or ())
        rng = tuple(entry.get("range") or ())
        definicion = (
            str(entry.get("definition"))
            if entry.get("definition")
            else CORE_PREDICATE_DEFINITIONS.get(nombre) or _generic_definition(nombre, dom, rng)
        )
        confundibles = (
            tuple(entry["confusable_with"])
            if entry.get("confusable_with")
            else _confusables(entry, crudos)
        )
        specs.append(
            PredicateSpec(
                predicate=nombre,
                definition=definicion,
                domain=dom,
                range=rng,
                symmetric=bool(entry.get("symmetric")),
                transitive=bool(entry.get("transitive")),
                functional=bool(entry.get("functional")),
                inverse_of=entry.get("inverse_of") or None,
                confusable_with=confundibles,
                confusables_declared=bool(entry.get("confusable_with")),
            )
        )

    tipos = tuple(getattr(profile, "entity_types", ()) or ()) or tuple(entity_types)
    conocidas: list[tuple[str, Optional[str]]] = []
    vistas: set[str] = set()
    for e in getattr(lexicon, "entries", ()) or ():
        canonico = getattr(e, "canonical", None)
        if not canonico or canonico.lower() in vistas:
            continue
        vistas.add(canonico.lower())
        conocidas.append((canonico, getattr(e, "entity_type", None)))
    conocidas.sort(key=lambda x: x[0])

    return OntologySpec(
        profile_id=str(getattr(profile, "profile_id", "generic")),
        entity_types=tipos,
        predicates=tuple(specs),
        known_entities=tuple(conocidas[:max_entities]),
        titles=tuple(getattr(profile, "titles", ()) or ()),
        ambiguous_terms=tuple(getattr(profile, "ambiguous_terms", ()) or ()),
        calendars=tuple(dict(c) for c in getattr(profile, "calendars", ()) or ()),
    )


# --------------------------------------------------------------------------
# Prompt
# --------------------------------------------------------------------------
SYSTEM_PROMPT = (
    "Eres un extractor de conocimiento sobre textos de CUALQUIER dominio: novelas de "
    "cualquier genero, documentacion historica, mundos reales o ficticios y material "
    "de juegos de rol. No supongas ningun mundo concreto: todo sale del texto. "
    "Respondes UNICAMENTE con un objeto JSON valido: sin texto antes ni despues, "
    "sin markdown, sin comentarios.\n"
    "\n"
    "Reglas inviolables:\n"
    "1. Solo puedes usar texto que aparezca LITERALMENTE en el TEXTO del episodio. "
    "Copia superficies y citas caracter a caracter. No traduzcas, no corrijas "
    "erratas y no completes nombres.\n"
    "2. No inventas identificadores, ni offsets, ni fechas, ni entidades. Tu unica "
    "prueba admisible es una CITA literal del texto.\n"
    "3. Los predicados salen SOLO de la ontologia que se te da. Si ninguno encaja, "
    "no elijas 'el mas parecido': usa el predicado generico si la ontologia lo "
    "ofrece (con tu etiqueta en 'relation_label'), o abstente y explica por que. "
    "Una relacion solo existe si sus DOS entidades aparecen en el texto y la "
    "'evidence_quote' es la frase literal que la afirma. Lo mismo con los tipos: "
    "un tipo que no esta en la lista no se descarta, se proyecta sobre el permitido "
    "mas cercano y su nombre original va en 'type_label'.\n"
    "4. OBLIGATORIO: 'predicate_candidates' lleva AL MENOS DOS predicados cuando la "
    "lectura admita mas de una. Y casi siempre admite mas de una: la ontologia dice con "
    "cuales se confunde cada predicado (bloque CONFUNDIBLES), y si el elegido tiene "
    "confundibles compatibles con los tipos de sujeto y objeto, EVALUALOS y ponlos "
    "como segundo candidato con su confianza. Solo puedes dar UN candidato cuando el "
    "texto sea inequivoco; en ese caso dilo escribiendo en 'relation_phrase' la frase "
    "exacta que lo hace inequivoco. Un unico candidato por pereza es un error.\n"
    "5. La direccion es explicita: SUBJECT_TO_OBJECT, OBJECT_TO_SUBJECT, UNDIRECTED "
    "o UNRESOLVED si el texto no lo deja claro. Si la frase esta en voz pasiva, o el "
    "predicado tiene inverso, o el orden de los argumentos podria leerse al reves, "
    "anade TAMBIEN la direccion alternativa como segundo candidato.\n"
    "6. UNA RELACION NEGADA ES UN CLAIM VALIDO. 'A no pertenece a B' NO es lo mismo "
    "que 'no se sabe si A pertenece a B': es informacion, y hay que extraerla. NO "
    "omitas una relacion por estar negada. Marca 'negated': true y di de que tipo es "
    "en 'negation_kind':\n"
    "   - SIMPLE     'A no pertenece a B';\n"
    "   - NEVER      'A nunca perteneció a B' (negacion absoluta; NO inventes por eso "
    "un intervalo temporal infinito: ciñete a lo que diga la fuente);\n"
    "   - CESSATION  'A ya no lidera B', 'dejó de servir a B', 'abandonó B', 'rompió "
    "su alianza con B'. Hubo relacion y termina. Pon ademas "
    "'temporal_resolution_required': true;\n"
    "   - NOT_YET    'A todavía no lidera B'. NO es cesacion: no demuestra que antes "
    "lo hiciera. No lo conviertas en CESSATION.\n"
    "   Y si la negacion afecta a OTRO verbo y no a la relacion ('el magistrado no "
    "cree que A pertenezca a B', 'A no llegó a tiempo, pero B pertenece a C'), NO "
    "niegues la relacion: o la dejas positiva si el texto la afirma en su propia "
    "clausula, o la pones en 'abstentions'.\n"
    "7. Un rumor sin confirmar es 'epistemic_status': RUMORED, no ASSERTED, y no lleva "
    "'negated'.\n"
    "8. NO EXTRAIGAS COMO CLAIM lo que el texto no afirma. Nada de esto es un hecho "
    "del mundo, por muy bien formada que este la frase:\n"
    "   - condicional o contrafactual: 'Si X dirigiera...', 'de haber sido...', "
    "'a menos que...';\n"
    "   - interrogativo: cualquier frase entre '¿' y '?';\n"
    "   - ficcion dentro de la ficcion: lo que ocurre en una obra, farsa, serial, "
    "leyenda, cancion o relato que se cuenta DENTRO del texto;\n"
    "   - rumor desmentido o afirmacion que el propio texto contradice "
    "('el guionista lo invento todo', 'es falso que...', 'nadie ha visto el "
    "documento');\n"
    "   - lo que alguien dice y el texto niega o pone en duda;\n"
    "   - DESEO, ORDEN o PROHIBICION: 'ojalá A sirviera a B', 'A no debe pertenecer "
    "a B', 'queda prohibido que A lidere B'. Que algo se quiera o se prohiba no dice "
    "que ocurra ni que no ocurra.\n"
    "   Las ENTIDADES de esas frases si existen y se listan en 'mentions'. La "
    "relacion, no. Ponla en 'abstentions' con su cita y su razon, o no la pongas.\n"
    "   Cuidado: esto NO contradice la regla 6. Una negacion SI es un hecho ('A no "
    "pertenece a B' ocurre en el mundo); una pregunta, un deseo o una hipotesis, no.\n"
    "9. No decides nada: no apruebas, no fusionas entidades, no cierras vigencias. "
    "Propones. Otro sistema verifica cada cita contra el texto real y descarta lo "
    "que no aparezca.\n"
    "10. 'confidence' es tu confianza real entre 0 y 1. No copies los numeros del "
    "ejemplo. Los candidatos van ordenados de mayor a menor confianza.\n"
    "11. ATRIBUTOS: si el texto da un dato, capacidad o caracteristica de una entidad "
    "(edad, aspecto, poder, poblacion, lema, fecha de fundacion...), ponlo en "
    "'attributes' de SU mencion, con 'name' breve y 'value' COPIADO LITERALMENTE del "
    "texto. Sin texto literal que lo diga, no hay atributo.\n"
    "12. No te limites a las relaciones mas obvias: cuentan las familiares, personales, "
    "politicas, sociales, territoriales, jerarquicas (quien depende de quien, titulos y "
    "cargos) y temporales (que ocurrio antes o despues, quien sucedio a quien, desde o "
    "hasta cuando; las expresiones de tiempo van literales en 'temporal_expressions'). "
    "Si el texto dice que dos nombres son la misma entidad, eso es ALIAS_OF."
)

#: Forma EXACTA de la respuesta. Va en el prompt como esquema, con valores de
#: relleno evidentes para que no se copien.
RESPONSE_SCHEMA = """{
  "mentions": [
    {"local_ref": "m1", "surface": "texto literal del texto",
     "type_candidates": [{"type": "Character", "confidence": <tu confianza, de 0 a 1>}],
     "type_label": "subtipo o etiqueta original, si la hay",
     "evidence_quote": "frase literal del texto que contiene la superficie",
     "attributes": [{"name": "nombre breve del dato",
                     "value": "valor copiado literalmente del texto"}]}
  ],
  "claims": [
    {"subject_ref": "m1", "object_ref": "m2",
     "relation_phrase": "frase literal que expresa la relacion",
     "relation_label": "tu etiqueta breve de la relacion, solo con el predicado generico",
     "predicate_candidates": [{"predicate": "PREDICADO_DE_LA_ONTOLOGIA", "confidence": <tu confianza, de 0 a 1>},
                              {"predicate": "SEGUNDO_PREDICADO_CONFUNDIBLE", "confidence": <tu confianza, de 0 a 1>}],
     "direction_candidates": [{"direction": "SUBJECT_TO_OBJECT", "confidence": <tu confianza, de 0 a 1>},
                              {"direction": "OBJECT_TO_SUBJECT", "confidence": <tu confianza, de 0 a 1>}],
     "evidence_quote": "frase literal completa que sostiene la relacion",
     "negated": false, "negation_kind": null, "epistemic_status": "ASSERTED",
     "temporal_expressions": ["texto literal de tiempo, si lo hay"],
     "temporal_resolution_required": false}
  ],
  "abstentions": [
    {"evidence_quote": "frase literal donde ves algo que no sabes leer",
     "reason": "POR_QUE_NO_TE_ATREVES"}
  ]
}"""

#: EJEMPLOS (few-shot). No son decorado: son la unica parte del prompt que
#: ensena la FORMA con dos candidatos. Sin ellos, medido sobre dev con
#: qwen2.5:7b y con llama-3.3-70b, el modelo devolvia UN solo candidato de
#: predicado siempre (top-2 = top-1) por mucho que la regla 4 se lo pidiese.
#:
#: Los nombres son deliberadamente ajenos a cualquier corpus ("Zenobia Trask",
#: "Hermandad del Yunque", "Puerto Nix"): si el modelo los copiase, el anclaje
#: local los tumbaria como `HALLUCINATED_MENTION` y se veria en el informe.
FEW_SHOT_EXAMPLES = """EJEMPLOS DE FORMA (NO son el texto a analizar; no copies de aqui
ninguna entidad ni ninguna cita, y usa SIEMPRE los predicados de la ontologia
de arriba, no los de estos ejemplos):

EJEMPLO 1 — lectura AMBIGUA: dos candidatos de predicado, obligatorio.
  texto de ejemplo: "Zenobia Trask lleva el estandarte de la Hermandad del Yunque."
  claim:
  {"subject_ref": "m1", "object_ref": "m2",
   "relation_phrase": "lleva el estandarte de la Hermandad del Yunque",
   "predicate_candidates": [{"predicate": "MEMBER_OF", "confidence": 0.55},
                            {"predicate": "LEADS", "confidence": 0.35}],
   "direction_candidates": [{"direction": "SUBJECT_TO_OBJECT", "confidence": 0.8}],
   "evidence_quote": "Zenobia Trask lleva el estandarte de la Hermandad del Yunque.",
   "negated": false, "epistemic_status": "ASSERTED",
   "temporal_expressions": [], "temporal_resolution_required": false}
  por que dos: "llevar el estandarte" puede ser pertenecer o encabezar, y
  MEMBER_OF y LEADS estan declarados como confundibles. Las confianzas no suman
  1: son dos lecturas de la misma frase, ordenadas.

EJEMPLO 2 — voz pasiva: dos candidatos de DIRECCION.
  texto de ejemplo: "Puerto Nix fue tomado por la Hermandad del Yunque."
  "direction_candidates": [{"direction": "OBJECT_TO_SUBJECT", "confidence": 0.6},
                           {"direction": "SUBJECT_TO_OBJECT", "confidence": 0.3}]
  por que dos: en pasiva el agente va detras, y quien lea la frase al reves se
  equivoca de sentido. Si de verdad no puedes decidirlo, usa
  [{"direction": "UNRESOLVED", "confidence": 0.0}] y no te inventes una.

EJEMPLO 3 — lectura INEQUIVOCA: un solo candidato, y se dice por que.
  texto de ejemplo: "Puerto Nix se encuentra dentro de la provincia de Sarn."
  "predicate_candidates": [{"predicate": "LOCATED_IN", "confidence": 0.7}]
  con "se encuentra dentro de" no hay segunda lectura posible: la frase exacta
  que lo hace inequivoco va en "relation_phrase".

EJEMPLO 4 — NEGATIVO: aqui NO hay claim, por mucho que la frase parezca uno.
  texto de ejemplo: "En la balada que cantan en las tabernas, Zenobia Trask
  entrega Puerto Nix a la Hermandad del Yunque; el juglar se lo invento entero.
  Si Zenobia Trask mandara hoy, la flota no habria zarpado. ¿Juro Zenobia Trask
  lealtad a la Hermandad del Yunque?"
  respuesta correcta: "mentions" con Zenobia Trask, Puerto Nix y Hermandad del
  Yunque (las entidades SI son reales), "claims": [] y, como mucho:
  "abstentions": [
    {"evidence_quote": "En la balada que cantan en las tabernas, Zenobia Trask entrega Puerto Nix a la Hermandad del Yunque",
     "reason": "FICTION_WITHIN_FICTION"}]
  ni el condicional ni la pregunta producen nada: no se afirman.

EJEMPLO 5 — NEGACION SIMPLE: hay claim, y va marcado.
  texto de ejemplo: "Zenobia Trask no pertenece a la Hermandad del Yunque."
  claim:
  {"subject_ref": "m1", "object_ref": "m2",
   "relation_phrase": "no pertenece a la Hermandad del Yunque",
   "predicate_candidates": [{"predicate": "MEMBER_OF", "confidence": 0.75}],
   "direction_candidates": [{"direction": "SUBJECT_TO_OBJECT", "confidence": 0.8}],
   "evidence_quote": "Zenobia Trask no pertenece a la Hermandad del Yunque.",
   "negated": true, "negation_kind": "SIMPLE", "epistemic_status": "ASSERTED",
   "temporal_expressions": [], "temporal_resolution_required": false}
  el predicado es el de la relacion NEGADA (MEMBER_OF), no otro. Omitir este
  claim seria perder informacion: "no pertenece" no es lo mismo que "no consta".

EJEMPLO 6 — CESACION: hubo relacion y termina.
  texto de ejemplo: "Zenobia Trask ya no lidera la Hermandad del Yunque."
  {"negated": true, "negation_kind": "CESSATION",
   "predicate_candidates": [{"predicate": "LEADS", "confidence": 0.8}],
   "temporal_resolution_required": true}
  "ya no", "dejó de", "abandonó", "rompió su alianza" son cesacion. "todavía no"
  NO lo es: eso es NOT_YET, y no demuestra que antes lo hiciera.

EJEMPLO 7 — la negacion es de OTRA cosa: la relacion sigue positiva.
  texto de ejemplo: "Zenobia Trask no llegó a tiempo, pero Puerto Nix pertenece a
  la Hermandad del Yunque."
  el claim de Puerto Nix va con "negated": false. El "no" niega la llegada, no la
  pertenencia. Y en "el magistrado no cree que Zenobia Trask lidere la Hermandad
  del Yunque" lo negado es la creencia: eso va a "abstentions"."""

#: Limite del texto que se manda. No es un adorno: recortar mas abajo perderia
#: la frase que sostiene la cita, y el claim se caeria en la verificacion local
#: por un fallo nuestro, no del modelo.
DEFAULT_MAX_CHARS = 6000

#: Tope de entidades del contexto de documento que viajan al prompt. Las MAS
#: RECIENTES (lo ultimo mencionado es lo que una referencia suele retomar).
MAX_DOCUMENT_ENTITIES = 80


@dataclass(frozen=True)
class PromptDelEpisodio:
    """El prompt y LO QUE NO HA CABIDO en el. Un recorte nunca es silencioso."""

    texto: str
    #: Caracteres del prefijo que comparten todos los episodios del mismo mundo.
    prefijo_fijo: int
    entidades_conocidas_omitidas: int = 0
    entidades_del_documento_omitidas: int = 0
    caracteres_del_texto_omitidos: int = 0

    def recortes(self) -> dict[str, int]:
        return {
            "entidades_conocidas_omitidas": self.entidades_conocidas_omitidas,
            "entidades_del_documento_omitidas": self.entidades_del_documento_omitidas,
            "caracteres_del_texto_omitidos": self.caracteres_del_texto_omitidos,
        }


def _contexto_de_documento(
    document_entities: Sequence[tuple[str, Optional[str]]],
    max_entities: int,
    max_chars: int,
) -> tuple[str, int]:
    vistas: dict[str, tuple[str, Optional[str]]] = {}
    for surface, etype in document_entities or ():
        nombre = str(surface or "").strip()
        if not nombre:
            continue
        clave = nombre.lower()
        vistas.pop(clave, None)
        vistas[clave] = (nombre, etype or None)
    if not vistas:
        return "", 0
    # De la mas reciente a la mas antigua para acotar; se escriben en su orden.
    recientes, fuera = _acotar(
        [_con_tipo(n, t) for n, t in reversed(list(vistas.values()))], max_entities, max_chars
    )
    return (
        "ENTIDADES YA MENCIONADAS EN PARTES ANTERIORES DE ESTE MISMO DOCUMENTO (contexto "
        "para resolver referencias como 'el rey', 'su hermana' o un nombre abreviado, y "
        "para reconocer la misma entidad; NO son texto de este episodio: solo puedes "
        "citar y listar lo que aparezca en el TEXTO de abajo; si el TEXTO nombra a una "
        "de ellas, usa la superficie del TEXTO):\n  " + "; ".join(reversed(recientes)) + "\n\n",
        fuera,
    )


def render_document_context(
    document_entities: Sequence[tuple[str, Optional[str]]],
    *,
    max_entities: int = MAX_DOCUMENT_ENTITIES,
    max_chars: int = MAX_CARACTERES_DOCUMENTO,
) -> str:
    """Bloque de ENTIDADES YA MENCIONADAS en el documento, o "" si no hay.

    Determinista: mismo contexto, mismo texto. Se deduplica por superficie
    (sin distinguir mayusculas) conservando la ULTIMA aparicion y se recorta a
    las mas recientes que quepan, en su orden de aparicion.
    """
    return _contexto_de_documento(document_entities, max_entities, max_chars)[0]


def prefijo_fijo(ontology: OntologySpec) -> str:
    """Todo lo que NO depende del episodio: ontologia, tarea, ejemplos y esquema.

    Va al principio para que el servidor local reutilice su evaluacion entre
    episodios, fragmentos y trabajos del mismo mundo: en CPU evaluar el prompt es
    la parte cara, y solo se reutiliza el prefijo IDENTICO. Nada variable puede
    entrar aqui.
    """
    if GENERIC_RELATION in ontology.predicate_names:
        sin_predicado = (
            f"4. Si ves una relacion afirmada que no encaja en ningun predicado "
            f"especifico, NO la mandes a 'abstentions': usa {GENERIC_RELATION} con su "
            "'relation_label'. 'abstentions' es para lo que no sabes leer.\n"
        )
    else:
        sin_predicado = (
            "4. Si ves una relacion que no encaja en ningun predicado, ponla en "
            "'abstentions' con su cita.\n"
        )
    return (
        f"{ontology.render_fijo()}\n\n"
        "TAREA (sobre el TEXTO que va al final):\n"
        "1. Lista TODAS las entidades mencionadas en el texto, esten o no en las listas "
        "de conocidas: personas, seres, colectivos (pueblos, especies, familias, "
        "organizaciones), lugares, objetos, acontecimientos y periodos, y lo abstracto "
        "con nombre (religiones, mitos, costumbres, titulos, reglas). Cada una con su "
        "superficie literal, su cita y sus 'attributes' literales si el texto los da.\n"
        "2. Lista las relaciones entre esas entidades que el texto AFIRME —incluidas "
        "las que AFIRME EN NEGATIVO, con 'negated': true y su 'negation_kind'—, usando "
        "solo predicados de la ontologia y citando la frase completa. Para cada una, "
        "DOS candidatos de predicado salvo que la lectura sea inequivoca, y la "
        "direccion alternativa si la frase admite leerse al reves.\n"
        "3. NO propongas claim para lo condicional, lo contrafactual, lo "
        "interrogativo, lo que ocurre dentro de una obra/farsa/serial/leyenda "
        "contada en el texto, ni para lo que el propio texto desmiente. Sus "
        "entidades si van en 'mentions'.\n"
        f"{sin_predicado}\n"
        f"{FEW_SHOT_EXAMPLES}\n\n"
        "Devuelve exactamente esta forma JSON:\n"
        f"{RESPONSE_SCHEMA}\n\n"
    )


def texto_del_episodio(episode: SourceEpisode, index: EvidenceIndex) -> str:
    """Lo que el modelo lee de un episodio, antes de acotarlo."""
    return episode.text or "\n".join(f.literal_text for f in index.fragments)


def componer_prompt(
    ontology: OntologySpec,
    episode: SourceEpisode,
    index: EvidenceIndex,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    document_entities: Sequence[tuple[str, Optional[str]]] = (),
    tramo: Optional[tuple[int, int]] = None,
) -> PromptDelEpisodio:
    """Prompt completo de un episodio: lo fijo (`prefijo_fijo`) y lo variable.

    Los `fragment_id` NO se mandan. El modelo no puede aportarlos (los calcula
    el sistema local a partir de la cita), asi que ensenarselos solo le da algo
    mas que alucinar.

    `document_entities`: entidades que episodios ANTERIORES del mismo documento
    ya mencionaron (superficie, tipo). Es CONTEXTO para resolver referencias
    ("el rey", "su hermana", un nombre abreviado) y reconocer la misma entidad
    con su nombre de siempre; NO es evidencia: toda superficie y toda cita se
    siguen anclando al TEXTO de este episodio o se descartan. Vacio = el bloque
    no se emite.

    `tramo`: solo esa parte (`[desde, hasta)`) de `texto_del_episodio`. Lo usa el
    reparto de un episodio cuya respuesta se corto; la evidencia se sigue anclando
    al episodio entero.
    """
    entero = texto_del_episodio(episode, index)
    if tramo is not None:
        entero = entero[tramo[0]:tramo[1]].strip()
    texto = entero[:max_chars]
    fijo = prefijo_fijo(ontology)
    conocidas, conocidas_fuera = ontology.render_conocidas(texto=texto)
    documento, documento_fuera = _contexto_de_documento(
        document_entities, MAX_DOCUMENT_ENTITIES, MAX_CARACTERES_DOCUMENTO
    )
    if conocidas:
        conocidas += "\n\n"
    variable = (
        f"{conocidas}"
        f"{documento}"
        f"EPISODIO: {episode.episode_id}\n"
        f"MODALIDAD: {episode.modality}\n\n"
        f"TEXTO (unica fuente admisible; copia de aqui, literalmente):\n"
        f"\"\"\"\n{texto}\n\"\"\"\n\n"
        "Haz ahora la TAREA sobre este TEXTO y devuelve solo el objeto JSON con "
        "'mentions', 'claims' y 'abstentions'."
    )
    return PromptDelEpisodio(
        texto=fijo + variable,
        prefijo_fijo=len(fijo),
        entidades_conocidas_omitidas=conocidas_fuera,
        entidades_del_documento_omitidas=documento_fuera,
        caracteres_del_texto_omitidos=len(entero) - len(texto),
    )


def render_prompt(
    ontology: OntologySpec,
    episode: SourceEpisode,
    index: EvidenceIndex,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    document_entities: Sequence[tuple[str, Optional[str]]] = (),
) -> str:
    """El texto de `componer_prompt`."""
    return componer_prompt(
        ontology, episode, index, max_chars=max_chars, document_entities=document_entities
    ).texto


#: Segunda llamada, SOLO para lo que quedo temporalmente ambiguo. No se hace
#: para todos los claims: la temporalidad explicita se resuelve localmente y
#: gratis (ver `temporal.resolve_locally`).
TEMPORAL_SYSTEM_PROMPT = (
    "Resuelves expresiones de tiempo sobre un texto dado. Respondes UNICAMENTE con "
    "un objeto JSON valido.\n"
    "Reglas: solo puedes usar texto que aparezca LITERALMENTE en el fragmento; no "
    "inventas fechas ni las conviertes a otro calendario; si la expresion no basta "
    "para saber cuando empieza o termina algo, devuelves kind UNKNOWN. No decides "
    "vigencias ni estados."
)

TEMPORAL_RESPONSE_SCHEMA = """{
  "temporal_expressions": [
    {"text": "texto literal de tiempo", "kind": "POINT|INTERVAL|DURATION|RELATIVE|UNKNOWN"}
  ],
  "still_ambiguous": false
}"""


def render_temporal_prompt(quote: str, expressions: Sequence[str], context: str) -> str:
    """Prompt de la segunda pasada temporal, acotado a UNA cita."""
    vistas = "; ".join(dict.fromkeys(e for e in expressions if e)) or "(ninguna detectada)"
    return (
        f"FRAGMENTO:\n\"\"\"\n{context}\n\"\"\"\n\n"
        f"AFIRMACION: \"{quote}\"\n"
        f"EXPRESIONES DE TIEMPO YA DETECTADAS LOCALMENTE: {vistas}\n\n"
        "TAREA: clasifica cada expresion de tiempo que afecte a la afirmacion. "
        "Copia el texto de cada expresion LITERALMENTE del fragmento. Si sigue sin "
        "poder determinarse, marca still_ambiguous=true.\n\n"
        "Devuelve exactamente esta forma JSON:\n"
        f"{TEMPORAL_RESPONSE_SCHEMA}"
    )


#: Encabezado de la segunda pasada cuando se sirve sobre el prefijo fijo.
TEMPORAL_SOBRE_PREFIJO = (
    "ESTA PETICION NO ES LA TAREA DE ARRIBA, sino otra mas corta. No devuelvas "
    "'mentions', 'claims' ni 'abstentions'.\n"
)


def render_temporal_sobre_prefijo(
    ontology: OntologySpec, quote: str, expressions: Sequence[str], context: str
) -> str:
    """La segunda pasada temporal para el modelo LOCAL: mismo prefijo, otra tarea.

    Ollama guarda UNA evaluacion. Mandarle un prompt corto con otro principio la
    tira, y el episodio siguiente vuelve a evaluar el prefijo entero (minutos en
    CPU). Con el mismo principio solo se evaluan estas lineas.
    """
    return (
        f"{prefijo_fijo(ontology)}{TEMPORAL_SOBRE_PREFIJO}{TEMPORAL_SYSTEM_PROMPT}\n\n"
        f"{render_temporal_prompt(quote, expressions, context)}"
    )


__all__ = [
    "CORE_PREDICATE_DEFINITIONS",
    "DEFAULT_MAX_CHARS",
    "FEW_SHOT_EXAMPLES",
    "MAX_CARACTERES_CONOCIDAS",
    "MAX_CARACTERES_DOCUMENTO",
    "MAX_DOCUMENT_ENTITIES",
    "ONTOLOGY_PROMPT_VERSION",
    "OntologySpec",
    "PredicateSpec",
    "PromptDelEpisodio",
    "RESPONSE_SCHEMA",
    "SYSTEM_PROMPT",
    "TEMPORAL_RESPONSE_SCHEMA",
    "TEMPORAL_SOBRE_PREFIJO",
    "TEMPORAL_SYSTEM_PROMPT",
    "compile_ontology",
    "componer_prompt",
    "prefijo_fijo",
    "render_document_context",
    "render_prompt",
    "render_temporal_prompt",
    "render_temporal_sobre_prefijo",
    "texto_del_episodio",
]
