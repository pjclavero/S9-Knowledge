"""Publicación canónica y correcciones (v1 §5.7). Lo implementa el Equipo B.

Una única vía de publicación: el escritor canónico de B. El motor (A) y la
biblioteca que use (p. ej. Graphiti) nunca escriben hechos canónicos.

Reglas que el escritor garantiza:
- Publica solo lo que cumple `es_publicable` (sustentado y aceptado
  automáticamente o confirmado por una persona) y pasa `validar_lote`; lo
  sustentado sin aceptar queda en revisión pendiente y el resto, fuera del
  grafo canónico: nada de ello es visible como hecho en la web.
- Rechaza ids de otra bóveda (nunca resuelve ni deduplica entre bóvedas).
- Idempotencia por clave lógica (`clave_logica_afirmacion`): reprocesar no duplica.
- Integridad de extremos: no publica una afirmación cuyo sujeto u objeto no
  está publicado o en el mismo lote.
- Lote transaccional o checkpoint recuperable; tras un fallo se reanuda.
- Versiones documentales: una afirmación sostenida solo por una versión
  anterior del documento queda en estado `reemplazada` (PublishedState), no se
  borra; la historia se conserva.
- Las correcciones humanas prevalecen sobre el motor y se registran con autor
  y deshacer.
- Sin Cypher con etiquetas o predicados concatenados: el predicado se guarda
  como propiedad (código + etiqueta castellana).
- Espacio de nombres propio, distinto del de Graphiti (ESPACIO_CANONICO).
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Iterable, Literal, Mapping, Protocol, Self

from pydantic import Field, model_validator

from .comun import (
    ElementoRef,
    Modelo,
    NivelVisibilidad,
    ObjId,
    SchemaVersion,
    VaultId,
    atribucion_canonica,
    calificador_canonico,
    normalizar_texto,
    tiempo_canonico,
    valor_canonico,
)
from .conocimiento import Claim, ClaimStatus, Decision, KnowledgeBatch, SupportVerdict
from .ids import ambito_raiz, derive_id, prefijo_de, sesion_id, vault_de
from .version import VERSION_CLAVE_LOGICA

if TYPE_CHECKING:
    from .fuente import SourceChunk

#: Etiquetas y tipos de relación que usa Graphiti 1.x en la misma base: el
#: grafo canónico no puede usarlos (ver docs/DECISIONES_TECNICAS.md, DT-12).
RESERVADOS_GRAPHITI = frozenset({
    "Entity", "Episodic", "Community", "Saga",
    "RELATES_TO", "MENTIONS", "HAS_MEMBER", "HAS_EPISODE", "NEXT_EPISODE",
})

#: Prefijo obligatorio de las etiquetas del grafo canónico. El esquema exacto
#: lo define B en B06 dentro de este espacio.
ESPACIO_CANONICO = "S9K"


# ----------------------------------------------------------------- clave lógica v2 (§4.2)
def _objeto_canonico(claim: Claim) -> Any:
    if claim.object_entity_id is not None:
        return claim.object_entity_id
    return valor_canonico(claim.object_value)  # type: ignore[arg-type]


def material_clave_logica(claim: Claim, ambito_id: str | None = None) -> dict[str, Any]:
    """Material identitario de una afirmación (normativo, PROPUESTA §4.2).

    Entra: bóveda, ámbito, sujeto, predicado (código), objeto o valor canónico,
    simetría, polaridad, modalidad, atribución canónica (con postura), tiempo
    del mundo, vigencia y calificadores. Excluidos a propósito: `claim_id`,
    evidencias, decisión, `contradicts`, `label_es`, `predicate_original`,
    `text_es`, `verb_es` y todo lo de visibilidad (clasificación, concesiones,
    revelaciones, sesión de origen y registro).
    """
    vault = vault_de(claim.claim_id)
    if vault is None:
        raise ValueError(f"claim_id sin bóveda reconocible: {claim.claim_id!r}")
    ambito = ambito_id or ambito_raiz(vault)
    if prefijo_de(ambito) != "amb" or vault_de(ambito) != vault:
        raise ValueError(f"AISLAMIENTO_AMBITO: el ámbito {ambito!r} no es de la bóveda {vault!r}")
    s, o = claim.subject_id, _objeto_canonico(claim)
    if claim.symmetric and claim.object_entity_id:
        s, o = sorted([s, o])
    a = claim.attribution
    # vigencia, qualifiers y stance llegan con la parte de A (conocimiento.py 1.2.0); un
    # Claim que aún no los tiene equivale a «sin vigencia, sin calificadores, postura ausente».
    return {
        "v": VERSION_CLAVE_LOGICA, "b": vault, "a": ambito,
        "s": s, "p": claim.predicate.code, "o": o, "sym": claim.symmetric,
        "pol": claim.polarity.value, "mod": claim.modality.value,
        # La mención del hablante sin resolver (speaker_text, de A) también distingue la atribución.
        "attr": atribucion_canonica(a.kind, a.speaker_entity_id, getattr(a, "stance", None), getattr(a, "speaker_text", None))
        if a is not None else atribucion_canonica(None, None, None, None),
        "t": tiempo_canonico(claim.valid_time),
        "vig": tiempo_canonico(getattr(claim, "vigencia", None)),
        # Un calificador repetido no cambia la identidad.
        "q": sorted(set(calificador_canonico(q) for q in (getattr(claim, "qualifiers", None) or []))),
    }


def clave_logica_afirmacion(claim: Claim, ambito_id: str | None = None) -> str:
    """Clave de idempotencia v2: misma afirmación lógica (en la misma bóveda y ámbito) => misma clave.

    El escritor la calcula SIEMPRE con el ámbito del lote (`KnowledgeBatch.ambito`); sin
    ámbito se usa la raíz de la bóveda. Se persiste con `VERSION_CLAVE_LOGICA` (§4.3).
    """
    material = json.dumps(material_clave_logica(claim, ambito_id), sort_keys=True, ensure_ascii=False)
    return "sha256:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


class PublicationState(StrEnum):
    publicado = "publicado"
    parcial = "parcial"
    rechazado = "rechazado"


class Rejection(Modelo):
    object_id: str
    code: str
    message_es: str


class PublishedState(StrEnum):
    """Estado de un hecho ya publicado en el grafo canónico."""

    vigente = "vigente"
    reemplazada = "reemplazada"   # sostenida solo por una versión anterior del documento
    retractada = "retractada"     # retirada por una corrección humana (deshacer posible)


class PublicationReceipt(Modelo):
    """Recibo de escritura: lo que B confirma haber publicado. Base de los contadores de la web."""

    schema_version: SchemaVersion
    receipt_id: ObjId
    batch_id: ObjId
    vault_id: VaultId
    state: PublicationState
    entities_created: int = Field(ge=0)
    entities_updated: int = Field(ge=0)
    claims_written: int = Field(ge=0)
    claims_unchanged: int = Field(ge=0, description="Ya publicadas: idempotencia.")
    claims_superseded: int = Field(ge=0, description="Reemplazadas por una versión nueva del documento.")
    objects_pending_review: int = Field(ge=0, description="Sustentados sin aceptación automática ni confirmación humana.")
    objects_not_published: int = Field(ge=0, description="No sustentados: se conservan fuera del grafo canónico.")
    rejected: list[Rejection] = Field(default_factory=list)
    confirmed_chunk_ids: list[ObjId] = Field(default_factory=list, description="Fragmentos cuya escritura queda confirmada (para el checkpoint).")
    graph_revision: int = Field(ge=0)
    published_at: datetime
    # 1.2.0
    revelaciones_aplicadas: int = Field(default=0, ge=0)
    revelaciones_pendientes: int = Field(default=0, ge=0, description="Propuestas que la regla no aplicó (con su motivo).")
    concesiones_creadas: int = Field(default=0, ge=0)
    concesiones_revocadas: int = Field(default=0, ge=0)
    objetos_en_cuarentena: int = Field(default=0, ge=0, description="pendiente_clasificacion o ámbito sin declarar.")
    clave_logica_version: int = Field(default=VERSION_CLAVE_LOGICA, ge=1)


class CorrectionOp(StrEnum):
    editar = "editar"
    retractar = "retractar"
    fusionar = "fusionar"
    separar = "separar"
    cambiar_visibilidad = "cambiar_visibilidad"   # reclasifica (registro Clasificacion); nunca cambia la clave
    deshacer = "deshacer"
    revelar = "revelar"                           # 1.2.0: registra una Revelacion manual o acepta una propuesta
    revocar_revelacion = "revocar_revelacion"     # 1.2.0: revoca en cascada sus concesiones


class Correction(Modelo):
    """Corrección desde la web. Prevalece sobre el motor y llega a A como contexto."""

    schema_version: SchemaVersion
    correction_id: ObjId
    vault_id: VaultId
    op: CorrectionOp
    target_ids: list[ObjId] = Field(min_length=1)
    payload: dict[str, Any] = Field(default_factory=dict)
    reason_es: str = Field(min_length=1)
    author: str = Field(min_length=1, description="Usuario de la web, nunca un secreto.")
    undo_of: ObjId | None = None
    created_at: datetime


class KnowledgeWriter(Protocol):
    """Escritor canónico único (B)."""

    def publish(self, batch: KnowledgeBatch,
                chunks: Mapping[str, SourceChunk] | None = None) -> PublicationReceipt:
        """Publica un lote válido. 1.2.0: recibe además los fragmentos, llama a
        `validacion.pendientes_del_escritor(batch, chunks)` y no publica ningún elemento
        con un pendiente sin resolver. Un lote 1.2.0 sin sus fragmentos se rechaza."""
        ...

    def apply_correction(self, correction: Correction) -> PublicationReceipt: ...

    def apply_revelation(self, revelacion: "Revelacion") -> PublicationReceipt:
        """1.2.0: materializa (o revoca en cascada) las concesiones de una revelación."""
        ...


# =============================================================================
# 1.2.0 — catálogo, clasificación, revelaciones y concesiones (PROPUESTA §5.6)
#
# Reglas que el escritor garantiza además de las de 1.1.0:
# - guarda ámbito y clasificación por elemento y por evidencia; una afirmación
#   consolidada NO adopta la política más permisiva de sus evidencias;
# - deduplica por clave lógica dentro de bóveda y ámbito; nunca resuelve ni
#   fusiona entre partidas hermanas (AISLAMIENTO_AMBITO);
# - lo `pendiente_clasificacion` queda en cuarentena, visible solo a quien clasifica;
# - una fusión no amplía nada: cada concesión sigue ligada a su elemento de origen;
# - una reingesta no crea revelaciones ni concesiones nuevas ni cambia sus sesiones;
# - editar participantes, membresías o grupos después de materializar no cambia
#   lo ya concedido: solo correcciones explícitas (revelación corregida o revocación).
# =============================================================================

#: Precisión mínima medida (por el evaluador independiente) de la detección de
#: `comunicacion = inequivoca` para poder activar la regla automática (D2).
PRECISION_MINIMA_REGLA_AUTOMATICA = 0.98
CONCEDIDA_POR_REGLA = "regla:sesion_compartida"


def _misma_boveda(vault_id: str, ids: Iterable[str | None]) -> None:
    ajenos = [i for i in ids if i is not None and vault_de(i) != vault_id]
    if ajenos:
        raise ValueError(f"AISLAMIENTO_BOVEDA: ids de otra bóveda: {ajenos}")


def _prefijo(i: str | None, *prefijos: str, campo: str) -> None:
    if i is not None and prefijo_de(i) not in prefijos:
        raise ValueError(f"{campo} debe tener prefijo {'/'.join(prefijos)}: {i!r}")


def _elemento_canonico(e: ElementoRef) -> str:
    return f"{e.tipo.value}|{e.id}|{e.subclave or ''}"


# ----------------------------------------------------------------- catálogo
class EstadoRegistro(StrEnum):
    vigente = "vigente"
    anulado = "anulado"


class Sesion(Modelo):
    """Sesión de juego de una campaña o partida. `fecha_juego` es la fecha REAL de la
    partida, nunca tiempo del mundo. Cada ámbito con sesiones tiene su propio eje."""

    session_id: ObjId = Field(description="sesion_id(bóveda, ámbito, orden): único por ámbito.")
    vault_id: VaultId
    ambito_id: ObjId = Field(description="Campaña o partida.")
    orden: int = Field(ge=0, description="0 es una sesión real, no un valor por defecto.")
    titulo: str = Field(min_length=1)
    fecha_juego: date | None = None
    compartida: bool = False
    participantes_autorizados: list[ObjId] = Field(default_factory=list, description="Personajes (ent).")
    registrada_por: str = Field(min_length=1)
    registrada_en: datetime

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        _misma_boveda(self.vault_id, [self.session_id, self.ambito_id, *self.participantes_autorizados])
        for p in self.participantes_autorizados:
            _prefijo(p, "ent", campo="participantes_autorizados")
        if self.session_id != sesion_id(self.vault_id, self.ambito_id, self.orden):
            raise ValueError("session_id debe ser sesion_id(vault_id, ambito_id, orden)")
        if len(set(self.participantes_autorizados)) != len(self.participantes_autorizados):
            raise ValueError("participantes repetidos")
        return self


def grupo_id(vault_id: str, ambito_id: str, nombre: str) -> str:
    return derive_id("grp", vault_id, ambito_id, normalizar_texto(nombre))


class Grupo(Modelo):
    """Grupo de personajes. NO es una ACL: es fuente de concesiones para sus miembros de ese momento."""

    grupo_id: ObjId
    vault_id: VaultId
    ambito_id: ObjId
    nombre: str = Field(min_length=1)
    registrado_por: str = Field(min_length=1)
    registrado_en: datetime
    estado: EstadoRegistro = EstadoRegistro.vigente

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        _misma_boveda(self.vault_id, [self.grupo_id, self.ambito_id])
        _prefijo(self.ambito_id, "amb", campo="ambito_id")
        if self.grupo_id != grupo_id(self.vault_id, self.ambito_id, self.nombre):
            raise ValueError("grupo_id debe ser grupo_id(vault_id, ambito_id, nombre)")
        return self


def membresia_id(vault_id: str, grupo: str, personaje: str, desde: int) -> str:
    return derive_id("mem", vault_id, grupo, personaje, str(desde))


class Membresia(Modelo):
    """Pertenencia de un personaje a un grupo en un rango de sesiones [desde, hasta)."""

    membresia_id: ObjId
    vault_id: VaultId
    ambito_id: ObjId
    grupo_id: ObjId
    personaje_id: ObjId
    desde_sesion_orden: int = Field(ge=0)
    hasta_sesion_orden: int | None = Field(default=None, description="EXCLUSIVO; None = abierta.")
    registrada_por: str = Field(min_length=1)
    registrada_en: datetime
    estado: Literal["vigente", "anulada"] = "vigente"

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        _misma_boveda(self.vault_id, [self.membresia_id, self.ambito_id, self.grupo_id, self.personaje_id])
        _prefijo(self.grupo_id, "grp", campo="grupo_id")
        _prefijo(self.personaje_id, "ent", campo="personaje_id")
        if self.hasta_sesion_orden is not None and self.hasta_sesion_orden <= self.desde_sesion_orden:
            raise ValueError("hasta_sesion_orden (exclusivo) debe ser mayor que desde_sesion_orden")
        if self.membresia_id != membresia_id(self.vault_id, self.grupo_id, self.personaje_id, self.desde_sesion_orden):
            raise ValueError("membresia_id debe ser membresia_id(vault_id, grupo_id, personaje_id, desde)")
        return self

    def cubre(self, orden: int) -> bool:
        return self.estado == "vigente" and self.desde_sesion_orden <= orden and (
            self.hasta_sesion_orden is None or orden < self.hasta_sesion_orden)


def comprobar_membresias(membresias: Iterable[Membresia]) -> None:
    """Prohíbe membresías vigentes solapadas del mismo personaje en el mismo grupo."""
    por: dict[tuple[str, str], list[Membresia]] = {}
    for m in membresias:
        if m.estado == "vigente":
            por.setdefault((m.grupo_id, m.personaje_id), []).append(m)
    for ms in por.values():
        ms.sort(key=lambda m: m.desde_sesion_orden)
        for a, b in zip(ms, ms[1:]):
            if a.hasta_sesion_orden is None or a.hasta_sesion_orden > b.desde_sesion_orden:
                raise ValueError(f"membresías vigentes solapadas: {a.membresia_id} y {b.membresia_id}")


# ----------------------------------------------------------------- clasificación
class OrigenClasificacion(StrEnum):
    fuente = "fuente"
    motor = "motor"
    humano = "humano"


class Clasificacion(Modelo):
    """Registro (solo se añade) de la clasificación de un elemento en un ámbito."""

    elemento: ElementoRef
    nivel: NivelVisibilidad
    ambito_id: ObjId
    origen: OrigenClasificacion
    decidida_por: str = Field(min_length=1)
    registrada_en: datetime

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        _prefijo(self.ambito_id, "amb", campo="ambito_id")
        _misma_boveda(vault_de(self.ambito_id) or "", [self.elemento.id])
        if self.origen == OrigenClasificacion.motor and self.nivel == NivelVisibilidad.denegado:
            raise ValueError("CLASIFICACION_INVALIDA: el motor no clasifica como denegado")
        return self


# ----------------------------------------------------------------- revelaciones
class TipoDestinatario(StrEnum):
    personaje = "personaje"
    grupo = "grupo"
    participantes_sesion = "participantes_sesion"
    usuario = "usuario"     # persona real: solo por revelación manual, nunca inferido del texto


_PREFIJO_DESTINATARIO = {TipoDestinatario.personaje: "ent", TipoDestinatario.grupo: "grp",
                         TipoDestinatario.usuario: "usr"}


class Destinatario(Modelo):
    tipo: TipoDestinatario
    id: ObjId | None = Field(default=None, description="ent, grp o usr; None solo con participantes_sesion.")

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if self.tipo == TipoDestinatario.participantes_sesion:
            if self.id is not None:
                raise ValueError("participantes_sesion no lleva id: son los participantes autorizados de la sesión")
        else:
            if self.id is None:
                raise ValueError(f"un destinatario {self.tipo.value} necesita id")
            _prefijo(self.id, _PREFIJO_DESTINATARIO[self.tipo], campo="destinatario.id")
        return self

    def canonico(self) -> str:
        return f"{self.tipo.value}|{self.id or ''}"


class FuenteRevelacion(Modelo):
    evidence_ids: list[ObjId] = Field(default_factory=list)
    document_id: ObjId | None = None
    nota_es: str | None = None

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if not (self.evidence_ids or self.document_id or (self.nota_es or "").strip()):
            raise ValueError("una revelación necesita fuente: evidence_ids, document_id o nota_es")
        return self


class ProcedenciaRevelacion(StrEnum):
    manual = "manual"
    propuesta_aceptada = "propuesta_aceptada"
    regla_sesion_compartida = "regla_sesion_compartida"
    importada = "importada"


class EstadoRevelacion(StrEnum):
    vigente = "vigente"
    corregida = "corregida"
    revocada = "revocada"


def revelacion_id(vault_id: str, ambito_id: str, elementos: Iterable[ElementoRef], destinatario: Destinatario,
                  session_id: str | None, corrige_a: str | None = None, revoca_a: str | None = None,
                  generacion: int = 0) -> str:
    """Id determinista: no depende del instante ni del claim_id (una reingesta no duplica, caso M).

    `revoca_a` y `generacion` solo entran si están (los ids sin ellos no cambian): un registro de
    revocación nunca comparte id con lo que revoca (M8c) y revelar de nuevo lo revocado es otra
    generación, con concesiones nuevas (M8b)."""
    extra = ([f"revoca:{revoca_a}"] if revoca_a else []) + ([f"generacion:{generacion}"] if generacion else [])
    return derive_id("rev", vault_id, ambito_id, session_id or "-", destinatario.canonico(), corrige_a or "-",
                     *extra, *sorted({_elemento_canonico(e) for e in elementos}))


class Revelacion(Modelo):
    """Hecho de que un destinatario llega a conocer unos elementos desde una sesión.

    Los elementos son explícitos: ninguna expansión automática a alias, equivalencias ni extremos.
    """

    schema_version: SchemaVersion
    revelacion_id: ObjId
    vault_id: VaultId
    ambito_id: ObjId = Field(description="Campaña o partida (obligatorio).")
    elementos: list[ElementoRef] = Field(min_length=1)
    destinatario: Destinatario
    session_id: ObjId | None = None
    session_order: int | None = Field(default=None, ge=0)
    concedida_por: str = Field(min_length=1, description="Usuario de la web o 'regla:sesion_compartida'.")
    fuente: FuenteRevelacion
    procedencia: ProcedenciaRevelacion
    propuesta_id: ObjId | None = None
    registrada_en: datetime
    estado: EstadoRevelacion = EstadoRevelacion.vigente
    corrige_a: ObjId | None = None
    revoca_a: ObjId | None = Field(default=None, description="Registro de revocación: nunca concede (M8c).")
    generacion: int = Field(default=0, ge=0, description="Se incrementa al revelar de nuevo lo que se revocó (M8b).")
    tras_revocacion: ObjId | None = Field(default=None, description="Con generacion > 0, la revocación previa que "
                                          "cita: una RevocacionConcesion (rvc) o un registro con revoca_a (rev) (N6).")
    motivo_es: str | None = None
    miembros_materializados: list[ObjId] = Field(default_factory=list, description="Lo rellena el escritor en la "
                                                 "primera materialización; después la fija (M8a).")

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        ids = [self.revelacion_id, self.ambito_id, self.session_id, self.propuesta_id, self.corrige_a,
               self.revoca_a, self.tras_revocacion, self.destinatario.id, *[e.id for e in self.elementos],
               *self.fuente.evidence_ids, self.fuente.document_id, *self.miembros_materializados]
        _misma_boveda(self.vault_id, ids)
        _prefijo(self.ambito_id, "amb", campo="ambito_id")
        _prefijo(self.session_id, "ses", campo="session_id")
        _prefijo(self.propuesta_id, "rvp", campo="propuesta_id")
        _prefijo(self.corrige_a, "rev", campo="corrige_a")
        _prefijo(self.revoca_a, "rev", campo="revoca_a")
        if (self.session_id is None) != (self.session_order is None):
            raise ValueError("session_id y session_order van juntos")
        if self.session_id and self.session_id != sesion_id(self.vault_id, self.ambito_id, self.session_order):
            raise ValueError("session_id no corresponde a (bóveda, ámbito, session_order)")
        if self.procedencia != ProcedenciaRevelacion.manual and self.propuesta_id is None:
            raise ValueError("propuesta_id es obligatorio salvo en una revelación manual")
        if (self.procedencia == ProcedenciaRevelacion.regla_sesion_compartida) != (self.concedida_por == CONCEDIDA_POR_REGLA):
            raise ValueError(f"concedida_por = {CONCEDIDA_POR_REGLA!r} si y solo si procede de la regla automática")
        if self.procedencia == ProcedenciaRevelacion.regla_sesion_compartida and self.destinatario.tipo == TipoDestinatario.usuario:
            raise ValueError("REVELACION_INDEBIDA: la regla automática nunca revela a un usuario")
        if len({_elemento_canonico(e) for e in self.elementos}) != len(self.elementos):
            raise ValueError("elementos repetidos")
        if self.corrige_a and self.revoca_a:
            raise ValueError("un registro corrige o revoca, no ambas cosas")
        if (self.generacion > 0) != (self.tras_revocacion is not None):
            raise ValueError("una generación > 0 cita la revocación previa (tras_revocacion), y solo ella")
        _prefijo(self.tras_revocacion, "rvc", "rev", campo="tras_revocacion")
        if self.revoca_a and self.miembros_materializados:
            raise ValueError("un registro de revocación no materializa miembros")
        esperado = revelacion_id(self.vault_id, self.ambito_id, self.elementos, self.destinatario,
                                 self.session_id, self.corrige_a, self.revoca_a, self.generacion)
        if self.revelacion_id != esperado:
            raise ValueError("revelacion_id no es el determinista (ámbito, sesión, destinatario, elementos, "
                             "corrige_a, revoca_a, generación)")
        return self


class TipoBeneficiario(StrEnum):
    personaje = "personaje"
    usuario = "usuario"


class Beneficiario(Modelo):
    tipo: TipoBeneficiario
    id: ObjId

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        _prefijo(self.id, "ent" if self.tipo == TipoBeneficiario.personaje else "usr", campo="beneficiario.id")
        return self


def concesion_id(revelacion: str, elemento: ElementoRef, beneficiario: Beneficiario) -> str:
    return derive_id("con", vault_de(revelacion) or "", revelacion, _elemento_canonico(elemento),
                     f"{beneficiario.tipo.value}|{beneficiario.id}")


class Concesion(Modelo):
    """Concesión materializada (inmutable, solo se añade). Vale en su ámbito y sus
    descendientes, nunca en una partida hermana."""

    model_config = Modelo.model_config | {"frozen": True}

    concesion_id: ObjId
    vault_id: VaultId
    ambito_id: ObjId
    elemento: ElementoRef
    beneficiario: Beneficiario
    revelacion_id: ObjId
    desde_sesion_orden: int | None = Field(default=None, ge=0, description="None solo si el ámbito no tiene eje de sesiones.")
    registrada_en: datetime

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        _misma_boveda(self.vault_id, [self.concesion_id, self.ambito_id, self.elemento.id, self.beneficiario.id,
                                      self.revelacion_id])
        _prefijo(self.ambito_id, "amb", campo="ambito_id")
        _prefijo(self.revelacion_id, "rev", campo="revelacion_id")
        if self.concesion_id != concesion_id(self.revelacion_id, self.elemento, self.beneficiario):
            raise ValueError("concesion_id no es el determinista (revelación, elemento, beneficiario)")
        return self


class CausaRevocacion(StrEnum):
    concesion_incorrecta = "concesion_incorrecta"
    revelacion_corregida = "revelacion_corregida"
    revelacion_revocada = "revelacion_revocada"


class RevocacionConcesion(Modelo):
    """Anula una concesión incorrecta (inmutable, solo se añade). No es olvido narrativo."""

    model_config = Modelo.model_config | {"frozen": True}

    revocacion_id: ObjId
    concesion_id: ObjId
    causa: CausaRevocacion
    revocada_por: str = Field(min_length=1)
    revocada_en: datetime
    motivo_es: str = Field(min_length=1)

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        _prefijo(self.concesion_id, "con", campo="concesion_id")
        _misma_boveda(vault_de(self.concesion_id) or "", [self.revocacion_id])
        if self.revocacion_id != derive_id("rvc", vault_de(self.concesion_id) or "", self.concesion_id):
            raise ValueError("revocacion_id no es el determinista (una revocación por concesión)")
        return self


def revocar(concesion: Concesion, causa: CausaRevocacion, revocada_por: str, revocada_en: datetime,
            motivo_es: str) -> RevocacionConcesion:
    return RevocacionConcesion(revocacion_id=derive_id("rvc", concesion.vault_id, concesion.concesion_id),
                               concesion_id=concesion.concesion_id, causa=causa, revocada_por=revocada_por,
                               revocada_en=revocada_en, motivo_es=motivo_es)


def revocar_en_cascada(revelacion: Revelacion, concesiones: Iterable[Concesion],
                       revocaciones: Iterable[RevocacionConcesion], causa: CausaRevocacion, revocada_por: str,
                       revocada_en: datetime, motivo_es: str) -> list[RevocacionConcesion]:
    """Corregir o revocar una revelación revoca TODAS sus concesiones aún efectivas (una por cada una)."""
    if causa == CausaRevocacion.concesion_incorrecta:
        raise ValueError("la cascada se debe a una revelación corregida o revocada")
    ya = {r.concesion_id for r in revocaciones}
    return [revocar(c, causa, revocada_por, revocada_en, motivo_es)
            for c in sorted(concesiones, key=lambda c: c.concesion_id)
            if c.revelacion_id == revelacion.revelacion_id and c.concesion_id not in ya]


def _base_de_generacion(r: Revelacion) -> str:
    """La misma revelación en cualquier generación (su id en la generación 0)."""
    return revelacion_id(r.vault_id, r.ambito_id, r.elementos, r.destinatario, r.session_id, r.corrige_a, r.revoca_a)


def concesiones_efectivas(concesiones: Iterable[Concesion], revocaciones: Iterable[RevocacionConcesion], *,
                          revelaciones: Iterable[Revelacion]) -> list[Concesion]:
    """Concesiones no revocadas de la ÚLTIMA generación de cada revelación (N6): revocar una generación
    nunca deja efectiva una anterior. Una concesión cuya revelación no se proporciona, no está
    vigente o tiene un registro que la revoca no es efectiva, aunque falte su revocación en cascada."""
    revocadas = {r.concesion_id for r in revocaciones}
    revs = {r.revelacion_id: r for r in revelaciones}
    anuladas = {r.revoca_a for r in revs.values() if r.revoca_a is not None}
    ultima: dict[str, int] = {}
    for r in revs.values():
        b = _base_de_generacion(r)
        ultima[b] = max(ultima.get(b, 0), r.generacion)
    return [c for c in concesiones if c.concesion_id not in revocadas and c.revelacion_id in revs
            and revs[c.revelacion_id].estado == EstadoRevelacion.vigente and c.revelacion_id not in anuladas
            and revs[c.revelacion_id].generacion == ultima[_base_de_generacion(revs[c.revelacion_id])]]


# ----------------------------------------------------------------- materialización (§5.6.3)
class ResultadoMaterializacion(Modelo):
    concesiones: list[Concesion] = Field(default_factory=list)
    beneficiarios: list[ObjId] = Field(default_factory=list, description="Para Revelacion.miembros_materializados.")
    pendiente: Literal["sin_destinatarios", "revelacion_no_vigente", "registro_de_revocacion"] | None = None


def materializar_concesiones(revelacion: Revelacion, sesion: Sesion | None, membresias: Iterable[Membresia],
                             registrada_en: datetime) -> ResultadoMaterializacion:
    """Pura e idempotente: mismas entradas => mismas concesiones (ids deterministas).

    - personaje/usuario: una concesión por elemento;
    - grupo: una por miembro con Membresia vigente que cubra session_order (desde <= orden < hasta)
      y por elemento; quien entra después no hereda (caso F);
    - participantes_sesion: los participantes autorizados de la sesión;
    - sin destinatarios: ninguna concesión y `pendiente = sin_destinatarios`;
    - si `miembros_materializados` ya está, los beneficiarios son exactamente esos: rematerializar no
      concede a quien se añadió después a la sesión o al grupo (M8a);
    - un registro con `revoca_a` nunca concede (M8c).
    """
    if revelacion.revoca_a is not None:
        return ResultadoMaterializacion(pendiente="registro_de_revocacion")
    if revelacion.estado != EstadoRevelacion.vigente:
        return ResultadoMaterializacion(pendiente="revelacion_no_vigente")
    if revelacion.session_id is not None:
        if sesion is None or sesion.session_id != revelacion.session_id:
            raise ValueError("la sesión dada no es la de la revelación")
    elif sesion is not None:
        raise ValueError("la revelación no tiene sesión y se ha dado una")
    membresias = [m for m in membresias if m.vault_id == revelacion.vault_id]
    comprobar_membresias(membresias)
    d = revelacion.destinatario
    if d.tipo == TipoDestinatario.personaje:
        bens = [Beneficiario(tipo=TipoBeneficiario.personaje, id=d.id)]
    elif d.tipo == TipoDestinatario.usuario:
        bens = [Beneficiario(tipo=TipoBeneficiario.usuario, id=d.id)]
    elif d.tipo == TipoDestinatario.grupo:
        orden = revelacion.session_order
        ids = sorted({m.personaje_id for m in membresias
                      if m.grupo_id == d.id and m.ambito_id == revelacion.ambito_id
                      and orden is not None and m.cubre(orden)})
        bens = [Beneficiario(tipo=TipoBeneficiario.personaje, id=i) for i in ids]
    else:
        ids = sorted(set(sesion.participantes_autorizados)) if sesion is not None else []
        bens = [Beneficiario(tipo=TipoBeneficiario.personaje, id=i) for i in ids]
    fijados = revelacion.miembros_materializados
    if fijados:
        tipo = TipoBeneficiario.usuario if d.tipo == TipoDestinatario.usuario else TipoBeneficiario.personaje
        if d.tipo in (TipoDestinatario.personaje, TipoDestinatario.usuario) and fijados != [d.id]:
            raise ValueError("miembros_materializados no corresponde al destinatario de la revelación")
        bens = [Beneficiario(tipo=tipo, id=i) for i in sorted(set(fijados))]
    if not bens:
        return ResultadoMaterializacion(pendiente="sin_destinatarios")
    concesiones = [
        Concesion(concesion_id=concesion_id(revelacion.revelacion_id, e, b), vault_id=revelacion.vault_id,
                  ambito_id=revelacion.ambito_id, elemento=e, beneficiario=b,
                  revelacion_id=revelacion.revelacion_id, desde_sesion_orden=revelacion.session_order,
                  registrada_en=registrada_en)
        for b in bens for e in sorted(revelacion.elementos, key=_elemento_canonico)]
    return ResultadoMaterializacion(concesiones=concesiones, beneficiarios=[b.id for b in bens])


# ----------------------------------------------------------------- regla automática (§5.6.3, D2)
class MotivoNoAplicada(StrEnum):
    regla_no_activada = "regla_no_activada"
    sesion_no_compartida = "sesion_no_compartida"
    destinatarios_no_autorizados = "destinatarios_no_autorizados"
    destinatario_no_resuelto = "destinatario_no_resuelto"
    comunicacion_ambigua = "comunicacion_ambigua"
    evidencia_insuficiente = "evidencia_insuficiente"
    nivel_no_admisible = "nivel_no_admisible"
    cierre_incompleto = "cierre_incompleto"
    elemento_no_publicado = "elemento_no_publicado"
    sin_destinatarios = "sin_destinatarios"


#: Solo estos niveles admiten revelación automática; secreto, director y futuro solo por persona,
#: y lo no clasificado o denegado nunca.
NIVELES_REVELACION_AUTOMATICA = frozenset({NivelVisibilidad.general, NivelVisibilidad.referencia,
                                           NivelVisibilidad.campana, NivelVisibilidad.partida,
                                           NivelVisibilidad.grupo, NivelVisibilidad.personaje})


class CondicionesRegla(Modelo):
    """Lo que el escritor sabe de una propuesta al evaluar la regla (hechos, no inferencias)."""

    interruptor_activado: bool = False
    precision_medida: float | None = Field(default=None, ge=0, le=1,
                                           description="Registrada por el evaluador independiente; None = sin medir.")
    destinatario: Destinatario
    destinatario_resuelto: bool
    comunicacion: Literal["inequivoca", "ambigua", "no_determinada"]
    decision: Decision
    evidencia_anclada_en_sesion: bool
    niveles_elementos: list[NivelVisibilidad | None] = Field(min_length=1)
    elementos_publicados: bool
    cierre_visible_para_todos: bool = Field(description="Extremos y evidencias necesarios ya visibles para todos.")


class ResultadoRegla(Modelo):
    aplicar: bool
    motivo_no_aplicada: MotivoNoAplicada | None = None


def evaluar_regla_sesion_compartida(c: CondicionesRegla, sesion: Sesion | None,
                                    membresias: Iterable[Membresia]) -> ResultadoRegla:
    """¿Convierte el escritor la propuesta en Revelacion sin intervención? Solo si concurren las seis
    condiciones; si no, la propuesta queda pendiente con el primer motivo que falla."""
    M = MotivoNoAplicada

    def no(m: MotivoNoAplicada) -> ResultadoRegla:
        return ResultadoRegla(aplicar=False, motivo_no_aplicada=m)

    if not c.interruptor_activado or c.precision_medida is None or c.precision_medida < PRECISION_MINIMA_REGLA_AUTOMATICA:
        return no(M.regla_no_activada)
    if sesion is None or not sesion.compartida or not sesion.participantes_autorizados:
        return no(M.sesion_no_compartida)
    if not c.destinatario_resuelto:
        return no(M.destinatario_no_resuelto)
    if c.comunicacion != "inequivoca":
        return no(M.comunicacion_ambigua)
    participantes = set(sesion.participantes_autorizados)
    d = c.destinatario
    if d.tipo == TipoDestinatario.usuario:
        return no(M.destinatarios_no_autorizados)
    if d.tipo == TipoDestinatario.personaje and d.id not in participantes:
        return no(M.destinatarios_no_autorizados)
    if d.tipo == TipoDestinatario.grupo:
        miembros = {m.personaje_id for m in membresias
                    if m.grupo_id == d.id and m.ambito_id == sesion.ambito_id and m.cubre(sesion.orden)}
        if not miembros:
            return no(M.sin_destinatarios)
        if not miembros <= participantes:
            return no(M.destinatarios_no_autorizados)
    if not (c.decision.status == ClaimStatus.sustentado and c.decision.support.verdict == SupportVerdict.sustenta
            and c.evidencia_anclada_en_sesion):
        return no(M.evidencia_insuficiente)
    if any(n is None or n not in NIVELES_REVELACION_AUTOMATICA for n in c.niveles_elementos):
        return no(M.nivel_no_admisible)
    if not c.elementos_publicados:
        return no(M.elemento_no_publicado)
    if not c.cierre_visible_para_todos:
        return no(M.cierre_incompleto)
    return ResultadoRegla(aplicar=True)
