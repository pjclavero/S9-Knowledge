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
POLITICA_VERSION = "1"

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
    #: `entity_id -> entity_type` de las altas que la politica aprueba: solo
    #: las que nombra alguna propuesta `ACEPTAR_AUTO`.
    altas_aprobadas: dict = field(default_factory=dict)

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
    """`entity_id -> None` si el alta se puede aprobar sola, o `(grupo, motivo)`.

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

    # C1/C3. Hallazgos del motor.
    descartar: list = []
    for codigo in codigos:
        if codigo in _CANONICOS:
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
        if codigo in _GRUPO_POR_CANONICO and codigo != "REVIEW_ENTITY":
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
    cuerpo = propuesta.get("proposal") or {}
    predicado = str(cuerpo.get("predicate") or decision.get("predicate") or "")
    direccion = str(cuerpo.get("direction") or decision.get("direction") or "")
    if predicado in ("", UNKNOWN) or direccion in ("", UNKNOWN):
        motivos.append("PREDICATE_OR_DIRECTION_UNKNOWN")
        grupos.append(GRUPO_PREDICADO)

    # Extremos: alta asentada de esta corrida, o entidad OBSERVADA en el grafo.
    declaradas = bloque.get(ALTAS_KEY) if isinstance(bloque.get(ALTAS_KEY), Mapping) else {}
    anclas = bloque.get(ANCHORS_KEY) if isinstance(bloque.get(ANCHORS_KEY), Mapping) else {}
    if altas is None:
        altas = clasificar_altas(declaradas)
    for extremo in _resuelto(propuesta):
        if not extremo or extremo == NOT_AVAILABLE:
            motivos.append("EXTREMO_SIN_RESOLVER")
            grupos.append(GRUPO_IDENTIDAD)
            continue
        if extremo in declaradas:
            veredicto_alta = altas.get(extremo, (GRUPO_IDENTIDAD, "ALTA_ILEGIBLE"))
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


def clasificar_corrida(propuestas: Sequence[Mapping[str, Any]], job_id: str,
                      visibilidad_de_la_ruta: Optional[str] = None) -> ResultadoCorrida:
    """Clasifica TODAS las propuestas de la corrida `job_id`.

    Ademas de clasificar una a una: dos propuestas que escribirian la misma
    afirmacion no entran las dos (se incorpora la primera por `proposal_id` y la
    otra se descarta, C6), y se calculan las altas que la politica aprueba.
    """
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
    vistas: set = set()
    for propuesta in de_la_corrida:
        clasificacion = clasificar_propuesta(
            propuesta, job_id, altas, visibilidad_de_la_ruta=visibilidad_de_la_ruta)
        if clasificacion.veredicto == ACEPTAR_AUTO:
            bloque = (propuesta.get("plan_context_by_run") or {}).get(job_id) or {}
            decision = (bloque.get("decisions") or {}).get(clasificacion.proposal_id) or {}
            clave = _clave_de_afirmacion(propuesta, decision)
            if clave in vistas:
                clasificacion = Clasificacion(
                    clasificacion.proposal_id, DESCARTAR, None, (DESCARTE_DUPLICADO_EN_LOTE,))
            else:
                vistas.add(clave)
                for extremo in _resuelto(propuesta):
                    if extremo in declaradas and altas.get(extremo) is None:
                        resultado.altas_aprobadas[extremo] = str(
                            declaradas[extremo].get("entity_type") or "")
        resultado.clasificaciones.append(clasificacion)
    return resultado


__all__ = [
    "ACEPTAR_AUTO", "REVISAR", "DESCARTAR", "VEREDICTOS", "SISTEMA",
    "OPERADOR_SISTEMA", "POLITICA_VERSION", "GRUPOS", "GRUPO_ETIQUETAS",
    "CRITERIOS", "Clasificacion", "ResultadoCorrida", "clasificar_altas",
    "clasificar_propuesta", "clasificar_corrida", "normalizar_nombre",
    "VISIBILIDADES_AUTOMATICAS",
]
