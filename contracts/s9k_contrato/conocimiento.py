"""Salida del motor: KnowledgeBatch v1 (v1 §5.3, §5.4). Lo produce el Equipo A.

Principios que el modelo de datos hace explícitos:
- Mención, identidad y afirmación son objetos distintos. Coincidir en el nombre
  no es ser la misma entidad.
- Una cita encontrada prueba la presencia del texto, no la verdad del hecho:
  publicar exige además `decision.support.verdict = sustenta`.
- Solo `sustentado` se publica como hecho. Lo demás se conserva separado.
- La ontología es abierta: tipos y predicados nuevos con etiqueta castellana.
"""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Self

from pydantic import Field, model_validator

from .comun import (
    AmbitoRef,
    Calificador,
    ConfigId,
    ElementoRef,
    Etiqueta,
    Issue,
    ModelRef,
    Modelo,
    NivelVisibilidad,
    ObjId,
    Postura,
    SchemaVersion,
    Sha256,
    TemporalValue,
    TipoElemento,
    TypedValue,
    Usage,
    VaultId,
    normalizar_texto,
)
from .fuente import BBox
from .ids import prefijo_de


# ----------------------------------------------------------------- estados
class ClaimStatus(StrEnum):
    """Estado de validación (v1 §5.3). Solo `sustentado` se publica como hecho."""

    candidato = "candidato"
    sustentado = "sustentado"
    incierto = "incierto"
    contradictorio = "contradictorio"
    rechazado = "rechazado"


class DecidedBy(StrEnum):
    motor = "motor"
    humano = "humano"


class SupportMethod(StrEnum):
    regla = "regla"          # comprobación determinista
    modelo = "modelo"        # verificación focalizada con un modelo
    humano = "humano"
    no_comprobado = "no_comprobado"


class SupportVerdict(StrEnum):
    sustenta = "sustenta"            # la evidencia sostiene sujeto, predicado, objeto, dirección y polaridad
    parcial = "parcial"
    no_sustenta = "no_sustenta"
    no_comprobado = "no_comprobado"


class SupportCheck(Modelo):
    method: SupportMethod
    verdict: SupportVerdict
    model: str | None = None
    note_es: str | None = None

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if (self.method == SupportMethod.no_comprobado) != (self.verdict == SupportVerdict.no_comprobado):
            raise ValueError("SOPORTE_NO_COMPROBADO: method y verdict 'no_comprobado' van juntos")
        if self.method == SupportMethod.modelo and not self.model:
            raise ValueError("una verificación con modelo debe identificar el modelo")
        return self


class Decision(Modelo):
    """Por qué un objeto tiene su estado. Trazable; sin probabilidades inventadas."""

    status: ClaimStatus
    reason_code: str = Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")
    reason_es: str = Field(min_length=1)
    decided_by: DecidedBy = DecidedBy.motor
    auto_accepted: bool = Field(default=False, description="Publicado sin revisión humana. Debe medirse su precisión (≥ 98 %).")
    support: SupportCheck


def es_publicable(decision: Decision) -> bool:
    """Regla única de publicación (E4): sustentado y, además, aceptado
    automáticamente por el motor o confirmado por una persona. Lo demás
    sustentado queda en revisión pendiente y NO se publica ni cuenta como publicado."""
    return decision.status == ClaimStatus.sustentado and (
        decision.auto_accepted or decision.decided_by == DecidedBy.humano)


# ----------------------------------------------------------------- visibilidad propuesta (1.2.0)
class OrigenRestriccion(StrEnum):
    heredada_de_fuente = "heredada_de_fuente"   # la clasificación de la fuente que lo sustenta
    indicada_en_texto = "indicada_en_texto"     # el texto dice que es secreto, privado…
    modelo = "modelo"                           # propuesta de un modelo: exige evidencias


class RestriccionPropuesta(Modelo):
    """Visibilidad que el motor PROPONE para un elemento (1.2.0). Solo restringe:
    nunca menos restrictiva que la fuente más permisiva que lo sustenta ni
    incomparable con ella (`VISIBILIDAD_AMPLIADA`, validacion.py). El motor no
    clasifica como `denegado` ni propone por un modelo sin evidencias
    (`CLASIFICACION_INVALIDA`). Quien clasifica de verdad es el escritor de B."""

    nivel: NivelVisibilidad
    origen: OrigenRestriccion
    reason_code: str = Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")
    reason_es: str = Field(min_length=1)
    evidence_ids: list[ObjId] = Field(default_factory=list)

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if self.nivel == NivelVisibilidad.denegado:
            raise ValueError("CLASIFICACION_INVALIDA: el motor no propone «denegado»")
        if self.origen == OrigenRestriccion.modelo and not self.evidence_ids:
            raise ValueError("CLASIFICACION_INVALIDA: una restricción propuesta por un modelo necesita evidencias")
        return self


# ----------------------------------------------------------------- menciones
class MentionKind(StrEnum):
    nombre = "nombre"
    alias = "alias"
    titulo = "titulo"
    apodo = "apodo"
    pronombre = "pronombre"
    descripcion = "descripcion"   # «el caballero de la triste figura», «la capital»
    referencia = "referencia"     # referencia indirecta


class ResolutionState(StrEnum):
    resuelta = "resuelta"
    no_resuelta = "no_resuelta"   # se conserva sin inventar identidad
    ambigua = "ambigua"           # varias candidatas plausibles


class Mention(Modelo):
    """Aparición concreta en el texto o en una región visual. Cada aparición conserva su referencia."""

    mention_id: ObjId
    chunk_id: ObjId
    text: str = Field(min_length=1, description="Texto literal, sin traducir.")
    char_start: int | None = Field(default=None, ge=0, description="Posición en el texto normalizado del documento.")
    char_end: int | None = Field(default=None, ge=0)
    region_id: ObjId | None = None
    kind: MentionKind
    suggested_type: Etiqueta | None = None
    resolution: ResolutionState
    entity_id: ObjId | None = None
    candidate_entity_ids: list[ObjId] = Field(default_factory=list)

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if (self.char_start is None) != (self.char_end is None):
            raise ValueError("char_start y char_end van juntos")
        if self.char_start is None and self.region_id is None:
            raise ValueError("una mención necesita posiciones de texto o una región visual")
        if self.char_start is not None and self.char_end <= self.char_start:
            raise ValueError("char_end debe ser mayor que char_start")
        if self.resolution == ResolutionState.resuelta and not self.entity_id:
            raise ValueError("RESOLUCION_INCOHERENTE: una mención resuelta necesita entity_id")
        if self.resolution != ResolutionState.resuelta and self.entity_id:
            raise ValueError("RESOLUCION_INCOHERENTE: solo una mención resuelta lleva entity_id")
        if self.resolution == ResolutionState.ambigua and len(self.candidate_entity_ids) < 2:
            raise ValueError("RESOLUCION_INCOHERENTE: una mención ambigua necesita al menos dos candidatas")
        return self


# ----------------------------------------------------------------- entidades
class AliasKind(StrEnum):
    nombre = "nombre"
    alias = "alias"
    titulo = "titulo"
    apodo = "apodo"
    grafia = "grafia"             # variante ortográfica
    traduccion = "traduccion"     # nombre en otra lengua documentado en la fuente


class Alias(Modelo):
    """Alias documentado. Una referencia o un título no es alias automáticamente: requiere evidencia."""

    text: str = Field(min_length=1)
    kind: AliasKind
    evidence_ids: list[ObjId] = Field(min_length=1)
    restriccion_propuesta: RestriccionPropuesta | None = None


class IdentityState(StrEnum):
    provisional = "provisional"   # creada en este lote
    consolidada = "consolidada"   # ya publicada o confirmada


class Entity(Modelo):
    """Identidad: una entidad de la bóveda, distinta de sus menciones."""

    entity_id: ObjId
    preferred_label: str = Field(min_length=1, description="Nombre original, sin traducir.")
    entity_type: Etiqueta
    is_event: bool = Field(default=False, description="La entidad representa un evento (ver Event).")
    description_es: str | None = Field(default=None, max_length=600, description="Resumen en castellano, solo con hechos sustentados.")
    aliases: list[Alias] = Field(default_factory=list)
    mention_ids: list[ObjId] = Field(default_factory=list)
    evidence_ids: list[ObjId] = Field(default_factory=list)
    identity_state: IdentityState
    decision: Decision
    restriccion_propuesta: RestriccionPropuesta | None = None
    description_evidence_ids: list[ObjId] = Field(
        default_factory=list,
        description="Evidencias usadas para description_es (1.2.0); vacío: el escritor la clasifica con lo más "
                    "restrictivo de todas las evidencias de la entidad.")


class IdentityOp(StrEnum):
    crear = "crear"
    vincular_mencion = "vincular_mencion"
    fusionar = "fusionar"
    separar = "separar"
    corregir = "corregir"
    #: 1.2.0: dos entidades que son la misma pero SIGUEN SEPARADAS, cada una con su
    #: visibilidad (identidad secreta). El escritor nunca la convierte en fusión.
    equivalencia = "equivalencia"


class IdentityOperation(Modelo):
    """Cambio de identidad propuesto por el motor (o recibido de una corrección humana).

    Una fusión o separación decidida por una persona prevalece: el motor no la
    deshace (ver `EntityCandidate.blocked_merge_ids` en motor.py).
    """

    op_id: ObjId
    op: IdentityOp
    entity_ids: list[ObjId] = Field(min_length=1, description="Entidades afectadas (origen).")
    result_entity_ids: list[ObjId] = Field(default_factory=list, description="Entidades resultantes.")
    mention_ids: list[ObjId] = Field(default_factory=list)
    evidence_ids: list[ObjId] = Field(default_factory=list)
    reason_es: str = Field(min_length=1)
    decision: Decision
    restriccion_propuesta: RestriccionPropuesta | None = None

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if self.op == IdentityOp.equivalencia:
            if len(self.entity_ids) != 2 or len(set(self.entity_ids)) != 2:
                raise ValueError("equivalencia: exactamente dos entidades distintas")
            if self.result_entity_ids:
                raise ValueError("equivalencia: las entidades siguen separadas (sin entidades resultantes)")
        if self.op == IdentityOp.fusionar and (len(self.entity_ids) < 2 or len(self.result_entity_ids) != 1):
            raise ValueError("fusionar: al menos dos entidades de origen y una resultante")
        if self.op == IdentityOp.separar and (len(self.entity_ids) != 1 or len(self.result_entity_ids) < 2):
            raise ValueError("separar: una entidad de origen y al menos dos resultantes")
        if self.op == IdentityOp.vincular_mencion and not self.mention_ids:
            raise ValueError("vincular_mencion necesita mention_ids")
        if self.op in (IdentityOp.fusionar, IdentityOp.separar, IdentityOp.equivalencia) and not self.evidence_ids \
                and self.decision.decided_by == DecidedBy.motor:
            raise ValueError("una fusión, separación o equivalencia del motor necesita evidencia contextual")
        return self


# ----------------------------------------------------------------- afirmaciones
class Polarity(StrEnum):
    afirmativa = "afirmativa"
    negativa = "negativa"


class Modality(StrEnum):
    hecho = "hecho"
    posible = "posible"
    hipotetico = "hipotetico"
    condicional = "condicional"
    deseo = "deseo"
    pregunta = "pregunta"
    prediccion = "prediccion"


class AttributionKind(StrEnum):
    narrador = "narrador"
    personaje = "personaje"     # lo dice o cree un personaje
    fuente = "fuente"           # lo afirma una fuente citada
    documento = "documento"     # lo afirma el propio documento
    rumor = "rumor"             # 1.2.0: voz común sin hablante identificable


class Attribution(Modelo):
    """Quién afirma. Lo que un personaje dice o cree no es un hecho establecido."""

    kind: AttributionKind
    speaker_entity_id: ObjId | None = None
    speaker_text: str | None = Field(
        default=None, min_length=1,
        description="Mención literal del hablante tal como la da el texto («un guardia»), sobre todo cuando no "
                    "está resuelto a una entidad. Solo en `personaje` o `fuente`. Con `speaker_entity_id` puede "
                    "conservarse, pero entonces no entra en la identidad (atribucion_canonica).")
    verb_es: str | None = Field(default=None, description="«dice», «cree», «según»…")
    stance: Postura | None = Field(default=None, description="Postura (1.2.0); entra en la clave lógica.")

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if self.kind == AttributionKind.rumor and self.speaker_entity_id:
            raise ValueError("un rumor no tiene hablante identificado")
        if self.speaker_text is not None:
            if not self.speaker_text.strip():
                raise ValueError("speaker_text no puede estar en blanco")
            if self.kind not in (AttributionKind.personaje, AttributionKind.fuente):
                raise ValueError("speaker_text solo en una atribución de personaje o de fuente")
        return self


#: Predicados que ocultan el significado: prohibidos como código (v1 §5.4).
PREDICADOS_GENERICOS = frozenset({
    "relacionado_con", "relacionada_con", "relacion", "relacionado", "related_to", "related",
    "asociado_con", "asociada_con", "vinculado_a", "vinculada_a", "conectado_con",
    "tiene_relacion_con", "tiene_conexion_con", "menciona", "aparece_con", "esta_relacionado_con",
})
#: Raíces que delatan un predicado genérico aunque cambie la forma («se_relaciona_con»).
RAICES_GENERICAS = ("relacion", "related", "vincul", "conexion", "conectad", "asociad", "associated", "linked")


def es_predicado_generico(code: str) -> bool:
    return code in PREDICADOS_GENERICOS or any(r in code for r in RAICES_GENERICAS)


class Claim(Modelo):
    """Afirmación completa: sujeto, predicado, objeto o valor, dirección, polaridad,
    modalidad, atribución, tiempo, evidencia y estado (v1 §5.3).

    Un atributo es una afirmación con `object_value`; una relación entre
    entidades lleva `object_entity_id`.
    """

    claim_id: ObjId
    subject_id: ObjId
    predicate: Etiqueta
    predicate_original: str = Field(min_length=1, description="Expresión original de la fuente (verbo o frase).")
    object_entity_id: ObjId | None = None
    object_value: TypedValue | None = None
    symmetric: bool = Field(default=False, description="Solo si la simetría está demostrada; por defecto la dirección importa.")
    polarity: Polarity = Polarity.afirmativa
    modality: Modality = Modality.hecho
    attribution: Attribution | None = None
    valid_time: TemporalValue | None = Field(
        default=None, description="Momento del acontecimiento en el mundo (desde 1.2.0 solo eso); nunca la fecha de ingesta.")
    vigencia: TemporalValue | None = Field(
        default=None, description="Periodo de validez EXPLÍCITO en la fuente de un estado o relación (1.2.0).")
    qualifiers: list[Calificador] = Field(default_factory=list, description="Calificadores identitarios (1.2.0).")
    evidence_ids: list[ObjId] = Field(default_factory=list)
    contradicts: list[ObjId] = Field(default_factory=list)
    decision: Decision
    restriccion_propuesta: RestriccionPropuesta | None = None

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if (self.object_entity_id is None) == (self.object_value is None):
            raise ValueError("OBJETO_AMBIGUO: exactamente uno de object_entity_id u object_value")
        if self.object_entity_id == self.subject_id:
            raise ValueError("sujeto y objeto no pueden ser la misma entidad")
        if es_predicado_generico(self.predicate.code):
            raise ValueError(f"PREDICADO_GENERICO: '{self.predicate.code}' oculta el significado")
        return self


# ----------------------------------------------------------------- eventos
class Participant(Modelo):
    entity_id: ObjId
    role: Etiqueta
    claim_id: ObjId = Field(description="Afirmación que sustenta la participación.")


class Event(Modelo):
    """Evento: una entidad (`is_event`) con participantes, lugar y tiempo.

    Sus enlaces siguen el contrato de afirmaciones; no es un segundo motor.
    No se fabrican participantes ni fechas.
    """

    event_id: ObjId = Field(description="entity_id de una Entity con is_event = true.")
    participants: list[Participant] = Field(default_factory=list)
    place_entity_id: ObjId | None = None
    time: TemporalValue | None = None
    claim_ids: list[ObjId] = Field(default_factory=list)
    evidence_ids: list[ObjId] = Field(default_factory=list)
    decision: Decision
    restriccion_propuesta: RestriccionPropuesta | None = None


# ----------------------------------------------------------------- revelaciones propuestas (1.2.0)
class TipoDestinatario(StrEnum):
    """Destinatario de una revelación PROPUESTA. Nunca `usuario`: una persona real
    no se infiere del texto (`REVELACION_INDEBIDA`)."""

    personaje = "personaje"
    grupo = "grupo"
    participantes_sesion = "participantes_sesion"


class Comunicacion(StrEnum):
    inequivoca = "inequivoca"           # «X comunicó R a D» está sustentada
    ambigua = "ambigua"
    no_determinada = "no_determinada"


class DestinatarioPropuesto(Modelo):
    tipo: TipoDestinatario
    entity_id: ObjId | None = Field(default=None, description="Personaje resuelto.")
    grupo_id: ObjId | None = Field(default=None, description="Grupo resuelto (grp).")
    texto: str | None = Field(default=None, min_length=1, description="Expresión literal de la fuente.")
    resolution: ResolutionState

    @model_validator(mode="before")
    @classmethod
    def _no_usuario(cls, datos):
        if isinstance(datos, dict) and datos.get("tipo") == "usuario":
            raise ValueError("REVELACION_INDEBIDA: el destinatario de una propuesta del motor nunca es un usuario")
        return datos

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        resuelto = self.entity_id or self.grupo_id
        if self.tipo == TipoDestinatario.personaje and self.grupo_id:
            raise ValueError("un destinatario personaje no lleva grupo_id")
        if self.tipo == TipoDestinatario.grupo and self.entity_id:
            raise ValueError("un destinatario grupo no lleva entity_id")
        if self.tipo == TipoDestinatario.participantes_sesion and resuelto:
            raise ValueError("participantes_sesion no lleva entity_id ni grupo_id: los fija la sesión")
        if self.grupo_id and prefijo_de(self.grupo_id) != "grp":
            raise ValueError("grupo_id debe ser un grupo (grp)")
        if self.tipo != TipoDestinatario.participantes_sesion:
            if (self.resolution == ResolutionState.resuelta) != bool(resuelto):
                raise ValueError("RESOLUCION_INCOHERENTE: solo un destinatario resuelto lleva su id")
            if not resuelto and not self.texto:
                raise ValueError("un destinatario sin resolver conserva su texto literal")
        return self

    def clave(self) -> str:
        """Destinatario normalizado para `ids.propuesta_revelacion_id`: el id si está resuelto;
        si no, el tipo y la forma normalizada de su texto literal."""
        if self.entity_id:
            return f"{TipoDestinatario.personaje.value}:{self.entity_id}"
        if self.grupo_id:
            return f"{TipoDestinatario.grupo.value}:{self.grupo_id}"
        if self.tipo == TipoDestinatario.participantes_sesion:
            return TipoDestinatario.participantes_sesion.value
        return f"{self.tipo.value}:{normalizar_texto(self.texto or '')}"


#: Prefijo de id admitido para cada tipo de elemento de una propuesta (los demás tipos no se restringen aquí).
PREFIJO_DE_ELEMENTO: dict[TipoElemento, frozenset[str]] = {
    **{t: frozenset({"clm"}) for t in (TipoElemento.afirmacion, TipoElemento.atributo, TipoElemento.relacion)},
    **{t: frozenset({"ent"}) for t in (TipoElemento.entidad, TipoElemento.nombre, TipoElemento.alias,
                                       TipoElemento.descripcion, TipoElemento.evento)},
    TipoElemento.equivalencia_identidad: frozenset({"idn"}),
    TipoElemento.evidencia: frozenset({"evd"}),
    TipoElemento.documento: frozenset({"doc"}),
    TipoElemento.fragmento: frozenset({"chk"}),
}


class RevelacionPropuesta(Modelo):
    """Revelación que el motor IDENTIFICA y PROPONE (1.2.0, §5.3.1). Nunca concede:
    la convierte en revelación el escritor de B (regla determinista) o una persona.

    `proposal_id` se deriva con `ids.propuesta_revelacion_id` de la sesión, de la
    IDENTIDAD LÓGICA de los elementos (clave lógica v2 de las afirmaciones) y del
    destinatario normalizado; nunca de un `claim_id` (una reingesta da la misma).
    """

    proposal_id: ObjId = Field(description="Prefijo rvp; ids.propuesta_revelacion_id.")
    elementos: list[ElementoRef] = Field(min_length=1)
    destinatario: DestinatarioPropuesto
    session_id: ObjId | None = None
    session_order: int | None = Field(default=None, ge=0)
    comunicacion: Comunicacion
    evidence_ids: list[ObjId] = Field(min_length=1)
    decision: Decision

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if prefijo_de(self.proposal_id) != "rvp":
            raise ValueError("proposal_id debe ser una revelación propuesta (rvp)")
        for e in self.elementos:
            admitidos = PREFIJO_DE_ELEMENTO.get(e.tipo)
            if admitidos and prefijo_de(e.id) not in admitidos:
                raise ValueError(f"un elemento {e.tipo.value} no puede tener el id {e.id}")
        if (self.session_id is None) != (self.session_order is None):
            raise ValueError("session_id y session_order van juntos")
        if self.session_id and prefijo_de(self.session_id) != "ses":
            raise ValueError("session_id debe ser una sesión (ses)")
        if self.comunicacion == Comunicacion.inequivoca and self.decision.status != ClaimStatus.sustentado:
            raise ValueError("comunicacion inequivoca solo si la comunicación está sustentada")
        return self


# ----------------------------------------------------------------- evidencias
class Evidence(Modelo):
    """Apoyo documental localizable. `anchor_verified` lo calcula el código, no el modelo.

    Dos formas de anclaje:
    - texto: `char_start`/`char_end` en el texto normalizado del documento;
    - región visual: `region_id` (sin posiciones); la cita se busca en el texto
      leído de la región o, si la región es una descripción de visión, en esa
      descripción, y entonces se exige `bbox` y una verificación de soporte
      independiente del modelo que la generó (validacion.py).
    """

    evidence_id: ObjId
    document_id: ObjId
    source_hash: Sha256
    chunk_id: ObjId
    quote: str = Field(min_length=1, description="Cita literal, sin traducir.")
    char_start: int | None = Field(default=None, ge=0, description="Posición en el texto normalizado del documento.")
    char_end: int | None = Field(default=None, gt=0)
    page: int | None = Field(default=None, ge=1)
    region_id: ObjId | None = None
    bbox: BBox | None = None
    anchor_verified: bool

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if (self.char_start is None) != (self.char_end is None):
            raise ValueError("char_start y char_end van juntos")
        if self.char_start is None and self.region_id is None:
            raise ValueError("una evidencia necesita posiciones de texto o una región visual")
        if self.char_start is not None and self.char_end - self.char_start != len(self.quote):
            raise ValueError("la longitud de quote debe coincidir con sus posiciones")
        return self


class ContradictionKind(StrEnum):
    incompatibles = "incompatibles"
    versiones_discrepantes = "versiones_discrepantes"
    temporal = "temporal"


class Contradiction(Modelo):
    """Contradicción detectada. No borra hechos automáticamente."""

    contradiction_id: ObjId
    claim_ids: list[ObjId] = Field(min_length=2)
    kind: ContradictionKind
    note_es: str = Field(min_length=1)


# ----------------------------------------------------------------- lote
class BatchOutcome(StrEnum):
    parcial = "parcial"
    completo = "completo"
    completo_sin_hechos = "completo_sin_hechos"
    fallido = "fallido"


class LibraryRef(Modelo):
    """Biblioteca usada en la ejecución, con su versión exacta (manifiesto reproducible, 1.1.0)."""

    name: str = Field(min_length=1, description="Nombre del paquete publicado, p. ej. 'stanza'.")
    version: str = Field(min_length=1, description="Versión exacta instalada.")
    role_es: str | None = Field(default=None, description="Función en el motor, en castellano.")


class EngineInfo(Modelo):
    name: str
    version: str
    library: str | None = Field(default=None, description="Biblioteca base única (1.0.0). Con varias bibliotecas se usa `libraries`.")
    library_version: str | None = None
    libraries: list[LibraryRef] = Field(default_factory=list, description="Bibliotecas de la ejecución y sus versiones (1.1.0).")
    models: list[ModelRef] = Field(default_factory=list, description="Modelos y recursos usados: generativo, verificador, paquetes lingüísticos y embeddings.")
    instructions_version: str | None = Field(
        default=None, min_length=1,
        description="Versión de las instrucciones del extractor (1.2.0); el escritor la persiste con la clave lógica.")


class BatchMetrics(Modelo):
    chunks_received: int = Field(ge=0)
    chunks_processed: int = Field(ge=0)
    chunks_pending: int = Field(ge=0)
    chunks_failed: int = Field(ge=0)
    usage_generation: Usage = Field(default_factory=Usage)
    usage_embeddings: Usage = Field(default_factory=Usage)
    usage_verification: Usage = Field(default_factory=Usage)
    wall_seconds: float = Field(ge=0)
    mentions: int = Field(ge=0)
    entities_new: int = Field(ge=0)
    entities_linked: int = Field(ge=0, description="Resueltas contra entidades ya publicadas.")
    claims_by_status: dict[ClaimStatus, int] = Field(default_factory=dict)
    discarded_by_reason: dict[str, int] = Field(default_factory=dict, description="reason_code -> número de descartes")


class KnowledgeBatch(Modelo):
    """Lote de conocimiento de una ejecución sobre fragmentos de una bóveda."""

    schema_version: SchemaVersion
    batch_id: ObjId
    vault_id: VaultId
    run_id: ObjId
    job_id: ObjId
    config_snapshot_id: ConfigId
    ambito: AmbitoRef | None = Field(
        default=None, description="Ámbito de TODOS los fragmentos procesados (1.2.0): un lote = un ámbito.")
    engine: EngineInfo
    created_at: datetime = Field(description="Tiempo de observación/ingesta; distinto del tiempo de los hechos.")
    chunk_ids_processed: list[ObjId] = Field(default_factory=list)
    chunk_ids_pending: list[ObjId] = Field(default_factory=list)
    chunk_ids_failed: list[ObjId] = Field(default_factory=list)
    referenced_entity_ids: list[ObjId] = Field(default_factory=list, description="Entidades ya publicadas en la bóveda a las que se refiere el lote.")
    referenced_chunk_ids: list[ObjId] = Field(default_factory=list, description="Fragmentos de lotes anteriores de la bóveda citados como evidencia (contexto previo).")
    mentions: list[Mention] = Field(default_factory=list)
    entities: list[Entity] = Field(default_factory=list)
    identity_operations: list[IdentityOperation] = Field(default_factory=list)
    claims: list[Claim] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)
    evidences: list[Evidence] = Field(default_factory=list)
    contradictions: list[Contradiction] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    revelaciones_propuestas: list[RevelacionPropuesta] = Field(
        default_factory=list, description="Revelaciones identificadas en el texto (1.2.0); nunca concedidas.")
    metrics: BatchMetrics
    outcome: BatchOutcome
