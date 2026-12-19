# -*- coding: utf-8 -*-
"""POLITICA DE ACEPTACION AUTOMATICA. Pura: no lee ni escribe nada.

POR QUE EXISTE
--------------
Orden del operador: la intervencion humana debe ser MINIMA. Lo que cumple los
criterios de aceptacion ya aprobados se incorpora solo al grafo; a revision
van UNICAMENTE las excepciones previstas, agrupadas; y nada inventado ni nada
reservado se publica por el camino.

Medido antes de este modulo: el motor decidia `ACCEPT`, pero el exportador de
revision OMITIA esos claims (`review_export.EXPORTED_DECISIONS`) y la ruta de
la UI solo aplica lo que una persona aprueba, de modo que NINGUN `ACCEPT` del
motor llegaba nunca al grafo por el producto. Y en una primera ingesta (grafo
vacio) todo claim sale `REVIEW` por `ENTITY_RESOLUTION_DEFERRED`: cientos de
aprobaciones una a una para un solo libro.

NO ES UN CUARTO MOTOR
---------------------
Aqui no se decide nada que el motor no haya decidido ya. Se LEE su decision y
sus hallazgos y se aplican las reglas YA APROBADAS:

  C1  `ACCEPT` del motor -> se incorpora. Las invariantes sin umbral del motor
      (docs/v3/05 §4 «Las invariantes sin umbral», `engine/decision.py`) ya
      garantizan evidencia literal verificada, ausencia de contradiccion,
      predicado/direccion/extremos fijados y confianza >= suelo duro.
  C2  `ABSTAIN` y `REJECT_INVALID` -> se DESCARTAN con su motivo. docs/v3/05 §4:
      `ABSTAIN` va por encima de `REVIEW` precisamente porque mandarlo a
      revision «solo inunda la cola»; `REJECT_INVALID` es incompatible con la
      ontologia o demostrablemente falso.
  C3  `REVIEW` cuyo UNICO motivo de gravedad `REVIEW` es
      `ENTITY_RESOLUTION_DEFERRED` y cuyos extremos son altas `CREATE_NEW` de
      la propia corrida (o entidades ya observadas en el grafo) -> se
      incorpora. El aplazamiento existe porque el motor no asienta identidad
      con un alta (`engine/identity.py`): la identidad la decide el resolutor,
      que solo emite `CREATE_NEW` con tipo conocido, confianza de mencion >=
      0.90, superficie >= 3 y sin rival > 0.30 (docs/v3/04 §3,
      `resolution/config.py`). Se exigen ademas, igual que a un `ACCEPT`, las
      cuatro invariantes del motor. Cualquier otro motivo `REVIEW` es una
      EXCEPCION y va a revision, agrupada por su canonico.
  C4  Visibilidad (docs/89 §3): la decide la TABLA de la ruta y se aplica tal
      cual. `player`, `reference` y `narrator` (este, de `reservado/`) se
      incorporan solos, SIEMPRE con la visibilidad de la tabla (el plan la
      estampa y el visor la aplica: `narrator` escrito como `narrator` no se
      revela a los jugadores). `secret`, NO DECLARADA, no verificada contra la
      tabla, o distinta de la que da la tabla -> revision (`RESERVADO`).
  C5  Procedencia completa: cita literal, fragmentos citados presentes en el
      material de procedencia y fuente identificada. Sin ella -> revision
      (`SIN_PROCEDENCIA`): no se publica nada que no se pueda rastrear.
  C6  Duplicados: un alta cuyo nombre normalizado coincide con otra alta
      distinta de la misma corrida es un DUPLICADO DUDOSO -> revision. Dos
      propuestas que escribirian la misma afirmacion -> se incorpora UNA y la
      otra se descarta (`DUPLICADO_EN_LOTE`), que es lo que el motor hace con
      `DUPLICATE_IN_BATCH`. Lo ya afirmado en el grafo (`ALREADY_ASSERTED`) se
      descarta: no se escribe dos veces.
  C7  LO QUE PROPONE EL MODELO LOCAL. Todo claim del extractor semantico nace
      con revision pedida (`EXTRACTOR_REQUESTED_REVIEW`) y sus menciones van
      topadas en 0.7, de modo que el resolutor las da de alta como
      `CREATE_PROVISIONAL` (confianza <= 0.50) y sus repeticiones dentro de la
      misma corrida enlazan con un id que el grafo aun no tiene. Son marcas
      puestas POR EL ORIGEN, iguales para todas: no dicen que ESTE hecho sea
      dudoso. Con ellas, en un juego sin glosario, el cien por cien de lo
      extraido iba a una persona. C7 admite esas marcas, y SOLO esas, cuando el
      hecho se sostiene por si mismo: cita literal cotejada por el motor,
      afirmacion asertiva, predicado y direccion fijados, confianza >= suelo
      duro, procedencia y visibilidad completas, y los dos extremos con tipo y
      nombre, sin parecidos ni homonimos. Una relacion generica
      (`RELATED_TO`), cuya confianza esta topada por construccion, se admite
      solo con etiqueta propia. Todo lo que el motor senala por OTRO motivo
      —lectura ambigua, tipos en conflicto, parecidos, negacion de alcance
      dudoso, contradiccion— sigue yendo a revision. Lo propuesto por un
      proveedor EXTERNO no entra por aqui.
      Con extremos sin asentar el motor no puede buscar contradicciones; las
      que haya dentro de la corrida (mismo enunciado con signo opuesto, o
      sentidos opuestos de una relacion asimetrica) se buscan aqui -> revision
      (`CONFLICTO`).
  C8  ENTIDADES SIN RELACION. Una entidad que el extractor semantico LOCAL
      ancla en el texto se incorpora aunque no participe en ninguna relacion
      aceptada: sin esto, de 14 entidades propuestas solo se escribian las 2
      de la unica relacion. Mismas exigencias que a un extremo de C7: alta
      limpia (`clasificar_altas`: CREATE_NEW asentada o provisional sin motivos
      de identidad, con tipo, nombre y confianza; sin otra alta con el mismo
      nombre), propuesta por `extract.semantic` y por ningun proveedor
      externo, con sus fragmentos en el material de procedencia de la corrida
      (C5), el nombre LITERALMENTE en alguno de ellos y la visibilidad de la
      tabla de la ruta (C4). Se escribe como `:Entity` con su evidencia por el
      MISMO sellado, APPLY y writer; si ya existe en el grafo no se duplica.

Lo que NO esta definido en los contratos se resuelve con el criterio MAS
CONSERVADOR definido, y se declara aqui:

  * Un codigo de motivo que este modulo no conoce -> revision (`OTRAS`), nunca
    aceptacion.
  * La CESACION (`CESSATION_*`) cierra una afirmacion vigente; el sellado de
    revision no ejerce la supersesion, asi que no puede expresarla -> revision
    (`TEMPORAL`).
  * Un extremo anclado en un catalogo DECLARADO (no observado en el grafo) no
    se da por bueno -> revision (`IDENTIDAD`), por la misma razon por la que
    el sellado no proyecta sobre un ancla no observada.
  * Estatus epistemico distinto de `ASSERTED` -> revision (`INCERTIDUMBRE`).

SALIDA
------
`clasificar_corrida` devuelve, por propuesta, `ACEPTAR_AUTO`, `REVISAR` (con
su grupo) o `DESCARTAR` (con su motivo), y las altas de entidad que la
politica aprueba. No aprueba nada por si misma: quien la usa registra las
decisiones con identidad `SISTEMA` en la misma autoridad de revision y sella
por la MISMA ruta del producto (sellado, APPLY, writer con todas sus guardas).
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Sequence

from .engine import findings as F
from .engine.config import HARD_CONFIDENCE_FLOOR
from .generic_ontology import GENERIC_RELATION
from .resolution.config import ResolutionConfig
from .review_plan import (
    ALTAS_KEY,
    ANCHORS_KEY,
    NOT_AVAILABLE,
    PROVENANCE_KEY,
    UNKNOWN,
    VISIBILIDAD_KEY,
    _resuelto,
)

#: Version de la politica. Entra en la identidad del sistema y en cada
#: decision que registra: cambiar una regla es cambiar de version.
POLITICA_VERSION = "3"

#: La identidad con la que el sistema decide (`decided_by`). Fija por version.
SISTEMA = f"sistema/politica@{POLITICA_VERSION}"

#: El `operator_id` que el gate del writer admite (`writer/gate.py`,
#: `^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$`): la forma del gate NO se relaja, asi
#: que la misma identidad se escribe con los separadores que admite.
OPERADOR_SISTEMA = f"sistema.politica.{POLITICA_VERSION}"

ACEPTAR_AUTO = "ACEPTAR_AUTO"
REVISAR = "REVISAR"
DESCARTAR = "DESCARTAR"
VEREDICTOS = (ACEPTAR_AUTO, REVISAR, DESCARTAR)

#: Visibilidades que se incorporan solas (docs/89 §3), con la visibilidad de la
#: tabla. `secret` -- y la ausencia de declaracion -- van a revision.
VISIBILIDADES_AUTOMATICAS = frozenset({"player", "reference", "narrator"})

#: Los grupos de EXCEPCION. Orden = precedencia cuando una propuesta tiene
#: varios motivos: el primero que aplica es el grupo que la pantalla ensena.
GRUPO_RESERVADO = "RESERVADO"
GRUPO_SIN_PROCEDENCIA = "SIN_PROCEDENCIA"
GRUPO_CONFLICTO = "CONFLICTO"
GRUPO_TEMPORAL = "TEMPORAL"
GRUPO_DUPLICADO_DUDOSO = "DUPLICADO_DUDOSO"
GRUPO_INCERTIDUMBRE = "INCERTIDUMBRE"
GRUPO_PREDICADO = "PREDICADO"
GRUPO_IDENTIDAD = "IDENTIDAD"
GRUPO_SIN_CONTEXTO = "SIN_CONTEXTO"
GRUPO_OTRAS = "OTRAS"
GRUPOS = (
    GRUPO_RESERVADO, GRUPO_SIN_PROCEDENCIA, GRUPO_CONFLICTO, GRUPO_TEMPORAL,
    GRUPO_DUPLICADO_DUDOSO, GRUPO_INCERTIDUMBRE, GRUPO_PREDICADO,
    GRUPO_IDENTIDAD, GRUPO_SIN_CONTEXTO, GRUPO_OTRAS,
)

#: Lo que la pantalla dice de cada grupo. Una frase, sin identidades.
GRUPO_ETIQUETAS = {
    GRUPO_RESERVADO: "Material secreto, sin visibilidad declarada o distinta de la de su carpeta",
    GRUPO_SIN_PROCEDENCIA: "Sin procedencia completa (cita, fragmento o fuente)",
    GRUPO_CONFLICTO: "Contradice lo que ya está en el conocimiento",
    GRUPO_TEMPORAL: "Contradicción o cambio temporal",
    GRUPO_DUPLICADO_DUDOSO: "Posible duplicado de otra entidad",
    GRUPO_INCERTIDUMBRE: "Incertidumbre (evidencia, confianza o afirmación no asertiva)",
    GRUPO_PREDICADO: "Relación o dirección dudosa",
    GRUPO_IDENTIDAD: "Identidad de entidad sin resolver",
    GRUPO_SIN_CONTEXTO: "La ingesta no dejó contexto para incorporarla",
    GRUPO_OTRAS: "Otros motivos del motor",
}

#: Motivos de DESCARTE propios (los del motor se conservan tal cual).
DESCARTE_YA_EN_EL_GRAFO = "YA_EN_EL_GRAFO"
DESCARTE_DUPLICADO_EN_LOTE = "DUPLICADO_EN_LOTE"

_GRUPO_POR_CANONICO = {
    "REVIEW_ENTITY": GRUPO_IDENTIDAD,
    "REVIEW_PREDICATE": GRUPO_PREDICADO,
    "REVIEW_DIRECTION": GRUPO_PREDICADO,
    "REVIEW_TEMPORALITY": GRUPO_TEMPORAL,
    "REVIEW_EVIDENCE": GRUPO_INCERTIDUMBRE,
    "CONFLICT_WITH_EXISTING": GRUPO_CONFLICTO,
}

#: El UNICO motivo `REVIEW` que la politica admite (C3), y solo con extremos
#: que la cumplan.
MOTIVO_APLAZADO = "ENTITY_RESOLUTION_DEFERRED"
#: Cesacion: el sellado de revision no ejerce supersesion (declarado arriba).
MOTIVOS_DE_CESACION = frozenset({"CESSATION_CLOSES_ASSERTION", "CESSATION_SHADOW_PLAN"})
MOTIVO_YA_AFIRMADO = "ALREADY_ASSERTED"
MOTIVO_DUPLICADO_EN_LOTE = "DUPLICATE_IN_BATCH"
MOTIVO_EVIDENCIA_VERIFICADA = "EVIDENCE_LITERAL_VERIFIED"

#: Del resolutor: solo `CREATE_NEW` es un alta asentada (docs/v3/04 §3).
ACCION_CREATE_NEW = "CREATE_NEW"
#: Motivos de alta que `entity_decisions.reconcile` pone cuando la identidad NO
#: esta limpia: nunca se aprueban solas.
MOTIVOS_DE_ALTA_DUDOSA = frozenset({"ENLACE_SIN_RESPALDO_EN_GRAFO", "ALTA_CON_ID_YA_EXISTENTE"})
CONFIANZA_MINIMA_DE_ALTA = ResolutionConfig().create_new_min_confidence

# -- C7: lo que propone el modelo local -------------------------------------
MOTIVO_LLM_LOCAL = "OLLAMA_PROPOSAL"
MOTIVO_EXTERNO = "EXTERNAL_PROPOSAL"
#: Marca ciega del extractor semantico: la lleva todo claim suyo.
MOTIVO_REVISION_PEDIDA = "EXTRACTOR_REQUESTED_REVIEW"
#: Como se ve, desde el motor, un extremo que es un alta de la propia corrida.
#: Solo se admiten si de verdad hay un extremo asi (`_marcas_de_origen`).
MOTIVOS_DE_ALTA_PROPIA = frozenset({
    "ENTITY_PROVISIONAL", "ENTITY_LOW_CONFIDENCE", "ENTITY_NOT_IN_SNAPSHOT"})
#: La relacion generica lleva su confianza topada por debajo de ese umbral.
MOTIVO_PREDICADO_BAJO = "PREDICATE_LOW_CONFIDENCE"
ACCION_CREATE_PROVISIONAL = "CREATE_PROVISIONAL"
#: Los UNICOS motivos con los que un alta provisional es «nadie la conoce aun».
#: Lista cerrada: superficie corta, sin tipo, parecida a otra, ambigua o
#: cualquier motivo futuro la dejan en revision.
MOTIVOS_DE_ALTA_LIMPIA = frozenset({
    "NO_CANDIDATE", "LOW_SUPPORT", "DERIVED_ID", "AUSENTE_DEL_GRAFO",
    "WORKSPACE_ISOLATED", "PARTIDA_ISOLATED"})
#: Veredicto de `clasificar_altas` para un alta provisional limpia: se aprueba,
#: pero solo de la mano de una propuesta que entre por C7.
ALTA_SOLO_C7 = "C7"

#: Las reglas aplicadas, con su fuente. Lo pinta la pantalla de
#: administracion y lo cita la PR: una regla sin fuente no es una regla
#: aprobada.
CRITERIOS = (
    ("C1", "ACCEPT del motor se incorpora", "docs/v3/05-local-engine.md §4 (invariantes sin umbral); engine/decision.py"),
    ("C2", "ABSTAIN y REJECT_INVALID se descartan con su motivo", "docs/v3/05-local-engine.md §4"),
    ("C3", "REVIEW solo por identidad aplazada, con altas CREATE_NEW o entidades observadas, se incorpora", "docs/v3/04-resolution.md §3; engine/identity.py; resolution/config.py"),
    ("C4", "player, reference y narrator se incorporan con la visibilidad de la tabla de la ruta; secret, sin declarar o distinta de la ruta va a revisión", "docs/89-bovedas-esquema-carpetas.md §3"),
    ("C5", "Procedencia completa obligatoria (cita, fragmentos, fuente)", "docs/v3/60-ruta-canonica-de-aplicacion.md §3; review_plan.provenance_from_context"),
    ("C6", "Duplicado dudoso a revisión; duplicado exacto y ya afirmado se descartan", "engine/findings.py (DUPLICATE_IN_BATCH, ALREADY_ASSERTED); entity_decisions.reconcile"),
    ("C7", "Lo que propone el modelo local se incorpora si solo arrastra las marcas de su origen (revisión pedida, alta provisional) y tiene cita literal cotejada, tipo, predicado y dirección; las dudas reales van a revisión", "docs/v3/12-semantic-extractor.md §9; extraction/payload.py (force_review, tope de confianza); resolution/config.py"),
    ("C8", "Una entidad que el modelo local ancla en el texto se incorpora aunque no tenga relación, con alta limpia, su cita literal en un fragmento de la procedencia y la visibilidad de la ruta", "docs/v3/12-semantic-extractor.md §9; review_export.run_entity_altas"),
)


@dataclass(frozen=True)
class Clasificacion:
    """El veredicto de la politica sobre UNA propuesta."""

    proposal_id: str
    veredicto: str
    grupo: Optional[str] = None
    motivos: tuple = ()

    def to_dict(self) -> dict:
        return {
            "proposal_id": self.proposal_id,
            "veredicto": self.veredicto,
            "grupo": self.grupo,
            "motivos": list(self.motivos),
        }


@dataclass
class ResultadoCorrida:
    """La clasificacion de una corrida entera."""

    job_id: str
    clasificaciones: list = field(default_factory=list)
    #: `entity_id -> entity_type` de las altas que la politica aprueba: las
    #: que nombra alguna propuesta `ACEPTAR_AUTO` y las de C8.
    altas_aprobadas: dict = field(default_factory=dict)
    #: C8: las de `altas_aprobadas` que entran SIN relacion aceptada.
    altas_sin_relacion: list = field(default_factory=list)

    def por_veredicto(self, veredicto: str) -> list:
        return [c for c in self.clasificaciones if c.veredicto == veredicto]

    def grupos(self) -> dict:
        cuenta: dict = {}
        for c in self.por_veredicto(REVISAR):
            cuenta[c.grupo] = cuenta.get(c.grupo, 0) + 1
        return {g: cuenta[g] for g in GRUPOS if g in cuenta}

    def resumen(self) -> dict:
        return {
            "politica": SISTEMA,
            "aceptadas": len(self.por_veredicto(ACEPTAR_AUTO)),
            "revisar": len(self.por_veredicto(REVISAR)),
            "descartadas": len(self.por_veredicto(DESCARTAR)),
            "grupos": self.grupos(),
            "altas": sorted(self.altas_aprobadas),
            **({"entidades_sin_relacion": len(self.altas_sin_relacion)}
               if self.altas_sin_relacion else {}),
        }


# ---------------------------------------------------------------------------
# El catalogo de hallazgos, LEIDO, no copiado
# ---------------------------------------------------------------------------

def _catalogo() -> dict:
    """`codigo descriptivo -> (gravedad, canonico)`, derivado de `findings`.

    Mismo procedimiento que `findings.emittable_reason_codes`: cada entrada del
    catalogo es un constructor; invocarlo da el `Finding` con su codigo, su
    gravedad y su canonico. Una copia a mano se desalinearia con el motor.
    """
    tabla: dict = {}
    for nombre, valor in list(vars(F).items()):
        if nombre.startswith("_") or not callable(valor):
            continue
        try:
            hallazgo = valor()
        except Exception:  # noqa: BLE001 - no es un constructor del catalogo
            continue
        if isinstance(hallazgo, F.Finding):
            tabla[hallazgo.code] = (hallazgo.severity, hallazgo.canonical)
    return tabla


_CATALOGO = _catalogo()
_CANONICOS = frozenset(c for _s, c in _CATALOGO.values() if c) | F.ACCEPT_REASON_CODES


def _grupo_de_codigo(codigo: str) -> str:
    gravedad_canonico = _CATALOGO.get(codigo)
    if gravedad_canonico is not None:
        return _GRUPO_POR_CANONICO.get(gravedad_canonico[1] or "", GRUPO_OTRAS)
    return _GRUPO_POR_CANONICO.get(codigo, GRUPO_OTRAS)


def normalizar_nombre(nombre: Any) -> str:
    """Nombre comparable: sin tildes, sin mayusculas, espacios colapsados."""
    texto = unicodedata.normalize("NFKD", str(nombre or ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return " ".join(texto.casefold().split())


# ---------------------------------------------------------------------------
# Altas de entidad
# ---------------------------------------------------------------------------

def clasificar_altas(declaradas: Mapping[str, Mapping[str, Any]]) -> dict:
    """`entity_id -> None` si el alta se puede aprobar sola, `ALTA_SOLO_C7` si
    solo de la mano de una propuesta de C7, o `(grupo, motivo)`.

    Solo `CREATE_NEW` (docs/v3/04 §3), con tipo y nombre, con confianza >= la
    del resolutor para crear, sin motivos de identidad sucia y sin otra alta de
    la corrida con el mismo nombre normalizado (DUPLICADO DUDOSO, C6).
    """
    nombres: dict = {}
    for entity_id, alta in declaradas.items():
        if not isinstance(alta, Mapping):
            continue
        claves = {normalizar_nombre(alta.get("name"))}
        claves |= {normalizar_nombre(a) for a in (alta.get("aliases") or ())}
        for clave in claves:
            if clave:
                nombres.setdefault(clave, set()).add(str(entity_id))
    salida: dict = {}
    for entity_id, alta in declaradas.items():
        entity_id = str(entity_id)
        if not isinstance(alta, Mapping):
            salida[entity_id] = (GRUPO_IDENTIDAD, "ALTA_ILEGIBLE")
            continue
        motivos = {str(m) for m in (alta.get("reason_codes") or ())}
        nombre = normalizar_nombre(alta.get("name"))
        claves = {nombre} | {normalizar_nombre(a) for a in (alta.get("aliases") or ())}
        if any(len(nombres.get(c, ())) > 1 for c in claves if c):
            salida[entity_id] = (GRUPO_DUPLICADO_DUDOSO, "ALTA_NOMBRE_COMPARTIDO")
        elif motivos & MOTIVOS_DE_ALTA_DUDOSA:
            salida[entity_id] = (GRUPO_DUPLICADO_DUDOSO, sorted(motivos & MOTIVOS_DE_ALTA_DUDOSA)[0])
        elif (
            alta.get("resolution_action") == ACCION_CREATE_PROVISIONAL
            and motivos <= MOTIVOS_DE_ALTA_LIMPIA
            and alta.get("entity_type") and nombre
            and _confianza(alta.get("confidence"), HARD_CONFIDENCE_FLOOR)
        ):
            salida[entity_id] = ALTA_SOLO_C7
        elif alta.get("resolution_action") != ACCION_CREATE_NEW:
            salida[entity_id] = (GRUPO_IDENTIDAD, "ALTA_NO_ASENTADA")
        elif not alta.get("entity_type"):
            salida[entity_id] = (GRUPO_IDENTIDAD, "ALTA_SIN_TIPO")
        elif not nombre:
            salida[entity_id] = (GRUPO_IDENTIDAD, "ALTA_SIN_NOMBRE")
        elif not _confianza(alta.get("confidence"), CONFIANZA_MINIMA_DE_ALTA):
            salida[entity_id] = (GRUPO_IDENTIDAD, "ALTA_BAJA_CONFIANZA")
        else:
            salida[entity_id] = None
    return salida


def _confianza(valor: Any, minimo: float) -> bool:
    try:
        return float(valor) >= minimo
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# Propuestas
# ---------------------------------------------------------------------------

def _procedencia_completa(propuesta: Mapping[str, Any], decision: Mapping[str, Any],
                          bloque: Mapping[str, Any]) -> bool:
    """C5. Cita literal + fragmentos citados presentes + fuente identificada."""
    literal = str((propuesta.get("evidence") or {}).get("literal_text") or "")
    if not literal.strip():
        return False
    citados = [str(f) for f in (decision.get("evidence_fragment_ids") or ()) if f]
    if not citados:
        return False
    material = bloque.get(PROVENANCE_KEY)
    if not isinstance(material, Mapping) or not material.get("source_asset"):
        return False
    presentes = {
        str((f or {}).get("fragment_id") or "")
        for f in (material.get("fragments") or ())
        if isinstance(f, Mapping)
    }
    return all(c in presentes for c in citados)


def _clave_de_afirmacion(propuesta: Mapping[str, Any], decision: Mapping[str, Any]) -> tuple:
    sujeto, objeto = _resuelto(propuesta)
    cuerpo = propuesta.get("proposal") or {}
    return (
        sujeto, objeto,
        str(cuerpo.get("predicate") or decision.get("predicate") or ""),
        str(cuerpo.get("direction") or decision.get("direction") or ""),
        bool(cuerpo.get("negated", False)),
        # Dos relaciones GENERICAS con etiqueta propia distinta entre los
        # mismos extremos no son la misma afirmacion (tienen `assertion_id`
        # distinto, `engine/planner.assertion_identity`). Vacio en el resto.
        str(cuerpo.get("relation_label") or ""),
    )


def _revisar(pid: str, motivos: Iterable[str], grupos: Iterable[str]) -> Clasificacion:
    lista = set(grupos)
    grupo = next((g for g in GRUPOS if g in lista), GRUPO_OTRAS)
    return Clasificacion(pid, REVISAR, grupo, tuple(sorted(set(motivos))))


def _marcas_de_origen(codigos: Sequence[str], propuesta: Mapping[str, Any],
                      predicado: str, altas: Mapping[str, Any]) -> frozenset:
    """C7. Los motivos `REVIEW` de esta propuesta que son SOLO marca de origen.

    Cada uno se admite unicamente si se comprueba que viene de donde dice venir:
    los de identidad, si algun extremo es un alta aprobable de esta corrida; el
    de predicado, si es la relacion generica y trae etiqueta. Vacio para lo
    propuesto por un proveedor externo.
    """
    presentes = set(codigos)
    if MOTIVO_EXTERNO in presentes:
        return frozenset()
    admitidos: set = set()
    if any(e in altas and altas[e] in (None, ALTA_SOLO_C7) for e in _resuelto(propuesta)):
        admitidos |= MOTIVOS_DE_ALTA_PROPIA
    if MOTIVO_LLM_LOCAL in presentes:
        admitidos.add(MOTIVO_REVISION_PEDIDA)
        etiqueta = str((propuesta.get("proposal") or {}).get("relation_label") or "").strip()
        if predicado == GENERIC_RELATION and etiqueta:
            admitidos.add(MOTIVO_PREDICADO_BAJO)
    return frozenset(admitidos & presentes)


def _contradictorias(aceptadas: Mapping[str, tuple]) -> frozenset:
    """`proposal_id` que chocan ENTRE SI dentro de la corrida. Los dos de cada par.

    El criterio de `engine/contradiction.batch_conflicts` (mismo enunciado con
    signo opuesto; sentidos opuestos de una relacion con sentido), que el motor
    solo puede aplicar dentro de UN fragmento y con extremos asentados.
    `aceptadas` es `proposal_id -> _clave_de_afirmacion`.
    """
    por_relacion: dict = {}
    for pid, (sujeto, objeto, predicado, direccion, negado, etiqueta) in aceptadas.items():
        origen, destino = (objeto, sujeto) if direccion == "OBJECT_TO_SUBJECT" else (sujeto, objeto)
        if direccion == "UNDIRECTED":
            origen, destino = sorted((str(sujeto), str(objeto)))
        pareja = (frozenset((origen, destino)), predicado, etiqueta)
        por_relacion.setdefault(pareja, {}).setdefault((origen, destino, negado), []).append(pid)
    return frozenset(
        pid for variantes in por_relacion.values() if len(variantes) > 1
        for pids in variantes.values() for pid in pids)


def clasificar_propuesta(
    propuesta: Mapping[str, Any],
    job_id: str,
    altas: Optional[Mapping[str, Any]] = None,
    visibilidad_de_la_ruta: Optional[str] = None,
) -> Clasificacion:
    """El veredicto de UNA propuesta en la corrida `job_id`.

    `altas` es el resultado de `clasificar_altas` sobre las altas declaradas
    por la corrida; si no se da, se calcula del propio contexto.

    `visibilidad_de_la_ruta` es la que la TABLA de la boveda da a la fuente,
    VERIFICADA (lo declarado por el trabajo coincide con la ruta). `None` = no
    verificada: nada se incorpora solo.
    """
    pid = str(propuesta.get("proposal_id") or "")
    bloque = (propuesta.get("plan_context_by_run") or {}).get(job_id)
    if not isinstance(bloque, Mapping) or not bloque.get("snapshot_id"):
        return _revisar(pid, ["PROPOSAL_WITHOUT_RUN_CONTEXT"], [GRUPO_SIN_CONTEXTO])
    motor = propuesta.get("engine_decision") or {}
    veredicto_motor = str(motor.get("decision") or "")
    codigos = [str(c) for c in (motor.get("reason_codes") or ()) if c]

    # C2. Lo que el motor no sostiene no se revisa ni se escribe.
    if veredicto_motor in ("ABSTAIN", "REJECT_INVALID"):
        return Clasificacion(pid, DESCARTAR, None,
                             tuple(sorted({veredicto_motor, *codigos})))
    if veredicto_motor not in ("ACCEPT", "REVIEW"):
        return _revisar(pid, ["ENGINE_DECISION_UNKNOWN"], [GRUPO_OTRAS])

    motivos: list = []
    grupos: list = []

    # C4. Visibilidad.
    visibilidad = bloque.get(VISIBILIDAD_KEY)
    if visibilidad not in VISIBILIDADES_AUTOMATICAS:
        motivos.append(f"VISIBILIDAD_{str(visibilidad or 'NO_DECLARADA').upper()}")
        grupos.append(GRUPO_RESERVADO)
    elif visibilidad != visibilidad_de_la_ruta:
        # Lo que va a estamparse no es lo que la tabla da a la ruta (o la ruta
        # no se pudo verificar): una persona decide.
        motivos.append("VISIBILIDAD_DISTINTA_DE_LA_RUTA")
        grupos.append(GRUPO_RESERVADO)

    decision = (bloque.get("decisions") or {}).get(pid)
    if not isinstance(decision, Mapping):
        motivos.append("PROPOSAL_WITHOUT_DECISION")
        grupos.append(GRUPO_SIN_CONTEXTO)
        return _revisar(pid, motivos, grupos)

    # C5. Procedencia.
    if not _procedencia_completa(propuesta, decision, bloque):
        motivos.append("PROCEDENCIA_INCOMPLETA")
        grupos.append(GRUPO_SIN_PROCEDENCIA)

    cuerpo = propuesta.get("proposal") or {}
    predicado = str(cuerpo.get("predicate") or decision.get("predicate") or "")
    direccion = str(cuerpo.get("direction") or decision.get("direction") or "")
    declaradas = bloque.get(ALTAS_KEY) if isinstance(bloque.get(ALTAS_KEY), Mapping) else {}
    anclas = bloque.get(ANCHORS_KEY) if isinstance(bloque.get(ANCHORS_KEY), Mapping) else {}
    if altas is None:
        altas = clasificar_altas(declaradas)
    # C7. Marcas de origen que no cuentan como duda, y sus canonicos.
    de_origen = _marcas_de_origen(codigos, propuesta, predicado, altas)
    canonicos_de_origen = {_CATALOGO[c][1] for c in de_origen if c in _CATALOGO}

    # C1/C3. Hallazgos del motor.
    descartar: list = []
    for codigo in codigos:
        if codigo in _CANONICOS or codigo in de_origen:
            continue
        info = _CATALOGO.get(codigo)
        if info is None:
            motivos.append(codigo)
            grupos.append(GRUPO_OTRAS)
            continue
        gravedad, _canonico = info
        if codigo in MOTIVOS_DE_CESACION:
            motivos.append(codigo)
            grupos.append(GRUPO_TEMPORAL)
        elif codigo == MOTIVO_YA_AFIRMADO:
            descartar.append(DESCARTE_YA_EN_EL_GRAFO)
        elif codigo == MOTIVO_DUPLICADO_EN_LOTE:
            descartar.append(DESCARTE_DUPLICADO_EN_LOTE)
        elif gravedad >= F.Severity.REVIEW and codigo != MOTIVO_APLAZADO:
            motivos.append(codigo)
            grupos.append(_grupo_de_codigo(codigo))
    # Un canonico que no casa con los descriptivos tampoco pasa en silencio.
    for codigo in codigos:
        if (codigo in _GRUPO_POR_CANONICO and codigo != "REVIEW_ENTITY"
                and codigo not in canonicos_de_origen):
            if _GRUPO_POR_CANONICO[codigo] not in grupos:
                motivos.append(codigo)
                grupos.append(_GRUPO_POR_CANONICO[codigo])

    # Las cuatro invariantes del motor, exigidas tambien a lo que no es ACCEPT.
    if MOTIVO_EVIDENCIA_VERIFICADA not in codigos:
        motivos.append("EVIDENCE_NOT_VERIFIED")
        grupos.append(GRUPO_INCERTIDUMBRE)
    if not _confianza(decision.get("confidence"), HARD_CONFIDENCE_FLOOR):
        motivos.append("CONFIDENCE_BELOW_HARD_FLOOR")
        grupos.append(GRUPO_INCERTIDUMBRE)
    if str(decision.get("epistemic_status") or UNKNOWN) != "ASSERTED":
        motivos.append("EPISTEMIC_NOT_ASSERTED")
        grupos.append(GRUPO_INCERTIDUMBRE)
    if predicado in ("", UNKNOWN) or direccion in ("", UNKNOWN):
        motivos.append("PREDICATE_OR_DIRECTION_UNKNOWN")
        grupos.append(GRUPO_PREDICADO)

    # Extremos: alta asentada de esta corrida, o entidad OBSERVADA en el grafo.
    for extremo in _resuelto(propuesta):
        if not extremo or extremo == NOT_AVAILABLE:
            motivos.append("EXTREMO_SIN_RESOLVER")
            grupos.append(GRUPO_IDENTIDAD)
            continue
        if extremo in declaradas:
            veredicto_alta = altas.get(extremo, (GRUPO_IDENTIDAD, "ALTA_ILEGIBLE"))
            if veredicto_alta == ALTA_SOLO_C7:
                # Sin la marca del motor que la acompana no es el caso de C7.
                veredicto_alta = (None if de_origen & MOTIVOS_DE_ALTA_PROPIA
                                  else (GRUPO_IDENTIDAD, "ALTA_NO_ASENTADA"))
            if veredicto_alta is not None:
                motivos.append(veredicto_alta[1])
                grupos.append(veredicto_alta[0])
            continue
        ancla = anclas.get(extremo)
        if not isinstance(ancla, Mapping):
            motivos.append("EXTREMO_SIN_ANCLA")
            grupos.append(GRUPO_IDENTIDAD)
        elif ancla.get("pending_creation") or not ancla.get("observed"):
            motivos.append("EXTREMO_NO_OBSERVADO")
            grupos.append(GRUPO_IDENTIDAD)

    if grupos:
        return _revisar(pid, motivos, grupos)
    if descartar:
        return Clasificacion(pid, DESCARTAR, None, tuple(sorted(set(descartar))))
    return Clasificacion(pid, ACEPTAR_AUTO, None, tuple(sorted(set(codigos))))


#: C8. El paso del extractor semantico (`extraction.semantic.SEMANTIC_STEP`;
#: una prueba ata la copia) y la clase de proveedor que nunca entra sola.
PASO_SEMANTICO = "extract.semantic"
PROVEEDOR_EXTERNO = "external"


def alta_sin_relacion_admisible(alta: Mapping[str, Any], veredicto: Any,
                                bloque: Mapping[str, Any],
                                visibilidad_de_la_ruta: Optional[str]) -> bool:
    """C8: ¿se incorpora esta alta aunque no tenga relacion aceptada?"""
    if veredicto not in (None, ALTA_SOLO_C7) or not isinstance(alta, Mapping):
        return False
    nombre = normalizar_nombre(alta.get("name"))
    if not alta.get("entity_type") or not nombre:
        return False
    if PASO_SEMANTICO not in (alta.get("produced_by") or ()):
        return False
    proveedores = set(alta.get("providers") or ())
    if not proveedores or PROVEEDOR_EXTERNO in proveedores:
        return False
    visibilidad = bloque.get(VISIBILIDAD_KEY)
    if visibilidad not in VISIBILIDADES_AUTOMATICAS or visibilidad != visibilidad_de_la_ruta:
        return False
    material = bloque.get(PROVENANCE_KEY) if isinstance(bloque.get(PROVENANCE_KEY), Mapping) else {}
    textos = {
        str(f.get("fragment_id") or ""): normalizar_nombre(f.get("literal_text"))
        for f in (material.get("fragments") or ()) if isinstance(f, Mapping)
    }
    fragmentos = [str(f) for f in (alta.get("evidence_fragment_ids") or ()) if f]
    if not fragmentos or any(f not in textos for f in fragmentos):
        return False
    # LA CITA LITERAL: el nombre (o un alias) esta, tal cual, en su evidencia.
    nombres = {nombre} | {normalizar_nombre(a) for a in (alta.get("aliases") or ())}
    return any(n and n in textos[f] for f in fragmentos for n in nombres)


def clasificar_corrida(propuestas: Sequence[Mapping[str, Any]], job_id: str,
                      visibilidad_de_la_ruta: Optional[str] = None,
                      ya_en_el_grafo: Iterable[str] = (),
                      contrarias_en_el_grafo: Iterable[str] = ()) -> ResultadoCorrida:
    """Clasifica TODAS las propuestas de la corrida `job_id`.

    Ademas de clasificar una a una: dos propuestas que escribirian la misma
    afirmacion no entran las dos (se incorpora la primera por `proposal_id` y la
    otra se descarta, C6); las que se contradicen entre si van las dos a
    revision (C7); y se calculan las altas que la politica aprueba.

    `ya_en_el_grafo` y `contrarias_en_el_grafo` son `proposal_id` que quien
    llama COMPROBO en el grafo (esta politica no lo lee): lo ya escrito se
    descarta y lo que contradice algo escrito va a revision.
    """
    repetidas = frozenset(ya_en_el_grafo)
    contrarias = frozenset(contrarias_en_el_grafo)
    resultado = ResultadoCorrida(job_id=job_id)
    de_la_corrida = sorted(
        (p for p in propuestas if job_id in (p.get("package_runs") or ())),
        key=lambda p: str(p.get("proposal_id") or ""),
    )
    declaradas: dict = {}
    for propuesta in de_la_corrida:
        bloque = (propuesta.get("plan_context_by_run") or {}).get(job_id) or {}
        for entity_id, alta in (bloque.get(ALTAS_KEY) or {}).items():
            declaradas.setdefault(str(entity_id), alta)
    altas = clasificar_altas(declaradas)
    clasificadas = []
    claves: dict = {}
    for propuesta in de_la_corrida:
        clasificacion = clasificar_propuesta(
            propuesta, job_id, altas, visibilidad_de_la_ruta=visibilidad_de_la_ruta)
        pid = clasificacion.proposal_id
        if clasificacion.veredicto == ACEPTAR_AUTO and pid in contrarias:
            clasificacion = _revisar(pid, ["CONTRADICE_LO_ESCRITO"], [GRUPO_CONFLICTO])
        elif clasificacion.veredicto == ACEPTAR_AUTO:
            bloque = (propuesta.get("plan_context_by_run") or {}).get(job_id) or {}
            decision = (bloque.get("decisions") or {}).get(pid) or {}
            claves[pid] = _clave_de_afirmacion(propuesta, decision)
        clasificadas.append((propuesta, clasificacion))
    enfrentadas = _contradictorias(claves)
    vistas: set = set()
    for propuesta, clasificacion in clasificadas:
        pid = clasificacion.proposal_id
        if clasificacion.veredicto == ACEPTAR_AUTO:
            if pid in enfrentadas:
                clasificacion = _revisar(pid, ["CONTRADICCION_EN_LA_CORRIDA"], [GRUPO_CONFLICTO])
            elif pid in repetidas:
                clasificacion = Clasificacion(
                    pid, DESCARTAR, None, (DESCARTE_YA_EN_EL_GRAFO,))
            elif claves[pid] in vistas:
                clasificacion = Clasificacion(
                    pid, DESCARTAR, None, (DESCARTE_DUPLICADO_EN_LOTE,))
            else:
                vistas.add(claves[pid])
                for extremo in _resuelto(propuesta):
                    if extremo in declaradas and altas.get(extremo) in (None, ALTA_SOLO_C7):
                        resultado.altas_aprobadas[extremo] = str(
                            declaradas[extremo].get("entity_type") or "")
        resultado.clasificaciones.append(clasificacion)
    # C8. Las altas limpias que no entran de la mano de ninguna relacion.
    bloque_corrida = next((
        b for b in ((p.get("plan_context_by_run") or {}).get(job_id) for p in de_la_corrida)
        if isinstance(b, Mapping) and b.get("snapshot_id")), None)
    if bloque_corrida is not None:
        for entity_id in sorted(declaradas):
            if entity_id in resultado.altas_aprobadas:
                continue
            if alta_sin_relacion_admisible(declaradas[entity_id], altas.get(entity_id),
                                           bloque_corrida, visibilidad_de_la_ruta):
                resultado.altas_aprobadas[entity_id] = str(
                    declaradas[entity_id].get("entity_type") or "")
                resultado.altas_sin_relacion.append(entity_id)
    return resultado


__all__ = [
    "ACEPTAR_AUTO", "REVISAR", "DESCARTAR", "VEREDICTOS", "SISTEMA",
    "OPERADOR_SISTEMA", "POLITICA_VERSION", "GRUPOS", "GRUPO_ETIQUETAS",
    "CRITERIOS", "Clasificacion", "ResultadoCorrida", "clasificar_altas",
    "clasificar_propuesta", "clasificar_corrida", "normalizar_nombre",
    "VISIBILIDADES_AUTOMATICAS", "alta_sin_relacion_admisible", "PASO_SEMANTICO",
]
