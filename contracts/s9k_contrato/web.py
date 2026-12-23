"""Modelos de lectura para la web (v1 §5.7). B los sirve desde el grafo canónico.

Solo hechos publicados (sustentados). Todo lo visible lleva etiqueta castellana;
los nombres propios y las citas se muestran en original.
"""
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Iterable, Literal, Mapping, Self

from pydantic import Field, model_validator

from .comun import (
    AMBITOS_PARTICULARES,
    Calificador,
    ElementoRef,
    Etiqueta,
    Modelo,
    NivelAmbito,
    Postura,
    NivelVisibilidad,
    ObjId,
    TemporalValue,
    TypedValue,
    VaultId,
)
from .conocimiento import AliasKind, AttributionKind, Modality, Polarity
from .ejecucion import JobProgress, JobState
from .ids import prefijo_de, vault_de
from .publicacion import Concesion, PublishedState, TipoBeneficiario


class VaultSummary(Modelo):
    vault_id: VaultId
    name: str = Field(description="Nombre visible elegido en la web.")
    documents: int = Field(ge=0)
    entities: int = Field(ge=0)
    claims: int = Field(ge=0)
    last_job: JobProgress | None = None


class EvidenceView(Modelo):
    evidence_id: ObjId
    document_title: str
    vault_path: str
    page: int | None = None
    quote: str
    char_start: int
    char_end: int


class AtribucionView(Modelo):
    """Atribución tal como la ve el lector (M6: la web no reutiliza modelos del motor)."""

    kind: AttributionKind
    speaker_entity_id: ObjId | None = Field(default=None, description="Solo si el hablante es visible (M5).")
    verb_es: str | None = None
    stance: Postura | None = None


class AliasView(Modelo):
    """Alias visible: solo texto y tipo. Nunca la restricción propuesta, las evidencias internas
    ni ningún otro campo del motor (M6)."""

    text: str = Field(min_length=1)
    kind: AliasKind


class ClaimView(Modelo):
    claim_id: ObjId
    subject_id: ObjId
    subject_label: str
    predicate: Etiqueta
    object_entity_id: ObjId | None = None
    object_label: str | None = None
    object_value: TypedValue | None = None
    polarity: Polarity
    modality: Modality
    attribution: AtribucionView | None = None
    valid_time: TemporalValue | None = None
    evidences: list[EvidenceView] = Field(default_factory=list, description="Solo evidencias visibles para el lector; "
                                          "0 solo si la afirmación se muestra por revelación (fuente_revelacion_es).")
    decided_by: str
    auto_accepted: bool
    state: PublishedState = PublishedState.vigente
    corrected: bool = False
    # 1.2.0
    ambito_id: ObjId | None = None
    vigencia: TemporalValue | None = None
    qualifiers: list[Calificador] = Field(default_factory=list)
    revelada_desde_sesion: int | None = Field(default=None, ge=0)
    fuente_revelacion_es: str | None = Field(default=None, description="«Revelado por la dirección en la sesión N» (D3).")
    registrado_en: datetime | None = Field(default=None, description="Tiempo de registro; no es tiempo del mundo.")
    registro_cerrado_en: datetime | None = None
    nivel_visibilidad: NivelVisibilidad | None = Field(default=None, description="Solo para quien dirige ese ámbito.")

    @model_validator(mode="after")
    def _con_fuente(self) -> Self:
        if not self.evidences and not (self.fuente_revelacion_es or "").strip():
            raise ValueError("una afirmación sin evidencia visible solo se muestra con fuente_revelacion_es")
        return self


class DocumentView(Modelo):
    """Documento de la bóveda con su estado de procesamiento."""

    document_id: ObjId
    vault_path: str
    title: str | None = None
    revision: int = Field(ge=1)
    state: JobState
    chunks_total: int | None = Field(default=None, ge=0)
    chunks_processed: int = Field(default=0, ge=0)
    chunks_failed: int = Field(default=0, ge=0)
    claims_published: int = Field(default=0, ge=0)


class EntityCard(Modelo):
    """Ficha de entidad: identidad, alias, tipo, atributos, relaciones, eventos y evidencias."""

    entity_id: ObjId
    vault_id: VaultId
    ambito_id: ObjId | None = Field(default=None, description="1.2.0: ámbito de nacimiento.")
    preferred_label: str
    entity_type: Etiqueta
    is_event: bool = False
    description_es: str | None = None
    aliases: list[AliasView] = Field(default_factory=list, description="Solo alias visibles (M6).")
    attributes: list[ClaimView] = Field(default_factory=list)
    outgoing: list[ClaimView] = Field(default_factory=list)
    incoming: list[ClaimView] = Field(default_factory=list)
    events: list[ObjId] = Field(default_factory=list)


class GraphNode(Modelo):
    entity_id: ObjId
    label: str
    entity_type: Etiqueta


class GraphEdge(Modelo):
    claim_id: ObjId
    source: ObjId
    target: ObjId
    predicate: Etiqueta
    directed: bool = True
    polarity: Polarity = Polarity.afirmativa


class GraphView(Modelo):
    vault_id: VaultId
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    truncated: bool = Field(default=False, description="True si se recortó: la web lo dice, no lo oculta.")


class TreeNode(Modelo):
    """Árbol de conocimiento: agrupación por tipo (o por la jerarquía documentada)."""

    key: str
    label_es: str
    count: int = Field(ge=0)
    entity_id: ObjId | None = None
    children: list["TreeNode"] = Field(default_factory=list)


class DimensionTemporal(StrEnum):
    """Las cinco dimensiones temporales (1.2.0, PROPUESTA §3): nunca se mezclan en un eje."""

    mundo = "mundo"
    vigencia = "vigencia"
    sesion_origen = "sesion_origen"
    revelacion = "revelacion"
    registro = "registro"


class TimelineItem(Modelo):
    """Elemento de la navegación temporal. Por defecto, tiempo del mundo (nunca el de ingesta)."""

    time: TemporalValue
    event_id: ObjId | None = None
    claim_id: ObjId | None = None
    label_es: str
    dimension: DimensionTemporal = DimensionTemporal.mundo
    session_order: int | None = Field(default=None, ge=0, description="Solo en sesion_origen y revelacion.")

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        con_sesion = {DimensionTemporal.sesion_origen, DimensionTemporal.revelacion}
        if (self.session_order is not None) != (self.dimension in con_sesion):
            raise ValueError("session_order va con las dimensiones sesion_origen y revelacion, y solo con ellas")
        return self


class AuditEntry(Modelo):
    """Corrección, fusión, retractación o deshacer visible en la web."""

    correction_id: ObjId
    op: str
    author: str
    reason_es: str
    created_at: datetime
    undone: bool = False


# =============================================================================
# 1.2.0 — decisión única de visibilidad (PROPUESTA §5.7). La usan escritor, API,
# búsqueda, exportación y web. Denegación por defecto: la primera negativa gana.
# =============================================================================
class AccesoBoveda(StrEnum):
    ninguno = "ninguno"
    publico = "publico"      # bóveda declarada pública: solo general y referencia
    miembro = "miembro"


class Permiso(StrEnum):
    ver_referencia = "ver_referencia"
    dirigir = "dirigir"
    ver_secreto = "ver_secreto"
    ver_futuro = "ver_futuro"
    clasificar = "clasificar"
    administrar = "administrar"     # funciones administrativas; NUNCA da contenido (D4)


class TopeSesion(Modelo):
    """Tope de sesión del lector en un eje, en tres estados (nunca un número por defecto)."""

    estado: Literal["valor", "no_aplica", "ausente"]
    valor: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if (self.estado == "valor") != (self.valor is not None):
            raise ValueError("el tope lleva valor si y solo si su estado es 'valor'")
        return self


TOPE_AUSENTE = TopeSesion(estado="ausente")


class ContextoLector(Modelo):
    """Quién lee y desde dónde. Pertenecer a un grupo NO concede nada."""

    usuario_id: ObjId | None = Field(default=None, description="usr; None = anónimo.")
    vault_id: VaultId
    acceso_boveda: AccesoBoveda = AccesoBoveda.ninguno
    pertenencias: list[ObjId] = Field(default_factory=list, description="Campañas y partidas a las que pertenece.")
    ambito_activo_id: ObjId | None = None
    cadena_ambitos: list[ObjId] = Field(default_factory=list, description="Ancestros del ámbito activo desde la raíz.")
    personaje_activo_id: ObjId | None = None
    topes: dict[str, TopeSesion] = Field(default_factory=dict, description="MÁXIMO AUTORIZADO por eje de sesiones "
                                         "(id de ámbito); lo fija el servidor, nunca el cliente.")
    sesion_pedida: dict[str, int] = Field(default_factory=dict, description="Sesión que el lector pide ver por eje "
                                          "(selector «ver como en la sesión N»). Se aplica siempre el menor entre lo "
                                          "pedido y el máximo autorizado (M4).")
    permisos_por_ambito: dict[str, set[Permiso]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        ids = [self.usuario_id, self.ambito_activo_id, self.personaje_activo_id, *self.pertenencias,
               *self.cadena_ambitos, *self.topes, *self.sesion_pedida, *self.permisos_por_ambito]
        ajenos = [i for i in ids if i is not None and vault_de(i) != self.vault_id]
        if ajenos:
            raise ValueError(f"AISLAMIENTO_BOVEDA: ids de otra bóveda en el contexto: {ajenos}")
        for i, pref in ((self.usuario_id, "usr"), (self.personaje_activo_id, "ent")):
            if i is not None and prefijo_de(i) != pref:
                raise ValueError(f"{i!r} debe tener prefijo {pref}")
        if any(prefijo_de(i) != "amb" for i in [*self.cadena_ambitos, *self.pertenencias, *self.topes,
                                                *self.sesion_pedida, *self.permisos_por_ambito, *([self.ambito_activo_id] if self.ambito_activo_id else [])]):
            raise ValueError("ámbitos, pertenencias, topes y permisos se indexan por id de ámbito (amb)")
        if any(v < 0 for v in self.sesion_pedida.values()):
            raise ValueError("la sesión pedida es un orden de sesión (>= 0)")
        if self.usuario_id is None and (self.acceso_boveda == AccesoBoveda.miembro or self.pertenencias
                                        or self.personaje_activo_id or any(self.permisos_por_ambito.values())):
            raise ValueError("un lector anónimo no es miembro, no pertenece, no encarna personajes ni tiene permisos")
        return self

    def cadena(self) -> list[str]:
        """Cadena del lector desde la raíz hasta el ámbito activo (incluido)."""
        return [*self.cadena_ambitos, self.ambito_activo_id] if self.ambito_activo_id else []

    def tope_efectivo(self, eje: str) -> TopeSesion:
        """El menor entre la sesión pedida y el máximo autorizado (M4). Pedir una sesión en un eje
        sin máximo numérico autorizado no abre nada: cuenta como tope ausente."""
        autorizado = self.topes.get(eje, TOPE_AUSENTE)
        pedida = self.sesion_pedida.get(eje)
        if pedida is None:
            return autorizado
        if autorizado.estado != "valor":
            return TOPE_AUSENTE
        return TopeSesion(estado="valor", valor=min(pedida, autorizado.valor))  # type: ignore[type-var]


class EstadoElemento(Modelo):
    """Lo que el escritor sabe de un elemento para decidir su visibilidad."""

    elemento: ElementoRef
    vault_id: VaultId
    ambito_id: ObjId
    nivel_ambito: NivelAmbito | None = Field(default=None, description="None = se trata como particular (exige pertenencia).")
    nivel: NivelVisibilidad | None = Field(default=None, description="None = pendiente_clasificacion.")
    concesiones: list[Concesion] = Field(default_factory=list, description="Efectivas: ya sin las revocadas.")
    eje_sesiones: ObjId | None = Field(default=None, description="Eje de sesiones del ámbito del elemento; None = sin "
                                       "sesiones. Cada concesión se mide en el eje de SU ámbito (A1).")
    niveles_origen: list[NivelVisibilidad] | None = Field(
        default=None, description="Niveles cuya combinación produjo `pendiente_clasificacion` (M7). Si están, "
                                  "clasificar exige además poder ver cada uno de ellos.")

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        ids = [self.elemento.id, self.ambito_id, self.eje_sesiones]
        ajenos = [i for i in ids if i is not None and vault_de(i) != self.vault_id]
        if ajenos:
            raise ValueError(f"AISLAMIENTO_BOVEDA: {ajenos}")
        if any(c.elemento != self.elemento for c in self.concesiones):
            raise ValueError("una concesión de otro elemento no abre este")
        return self


class DecisionVisibilidad(Modelo):
    """`motivo` es SOLO para auditoría y registros: nunca llega al cliente (404 indistinguible)."""

    visible: bool
    motivo: str
    sin_cita: bool = False
    revelada_desde_sesion: int | None = None
    evidencias_visibles: list[ObjId] = Field(default_factory=list)


def _no(motivo: str) -> DecisionVisibilidad:
    return DecisionVisibilidad(visible=False, motivo=motivo)


def _concesion_valida(c: Concesion, e: EstadoElemento, ctx: ContextoLector, cadena: list[str]) -> bool:
    """Concesión efectiva para ESTA perspectiva, en la cadena del lector y dentro del tope."""
    if c.vault_id != ctx.vault_id or c.ambito_id not in cadena:
        return False                                             # nunca en una partida hermana
    if ctx.personaje_activo_id is not None:
        if not (c.beneficiario.tipo == TipoBeneficiario.personaje and c.beneficiario.id == ctx.personaje_activo_id):
            return False
    elif not (c.beneficiario.tipo == TipoBeneficiario.usuario and c.beneficiario.id == ctx.usuario_id):
        return False
    # A1: el tope se mide en el eje de sesiones del ámbito de la CONCESIÓN, no en el del elemento:
    # una concesión de la campaña se mide con el tope de la campaña. Sin tope en ese eje, se deniega.
    tope = ctx.tope_efectivo(c.ambito_id)
    if c.desde_sesion_orden is None:                             # §5.6.2: solo sin eje de sesiones
        # Incoherente (y denegado): una concesión sin sesión en el ámbito que el elemento declara con sesiones.
        return c.ambito_id != e.eje_sesiones and tope.estado == "no_aplica"
    return tope.estado == "valor" and tope.valor >= c.desde_sesion_orden  # type: ignore[operator]


def decidir_visibilidad(estado: EstadoElemento, ctx: ContextoLector) -> DecisionVisibilidad:
    """Decisión pura y única. Orden: denegado; bóveda; ámbito; cuarentena; nivel; revelación."""
    N = NivelVisibilidad
    nivel = estado.nivel or N.pendiente_clasificacion
    if nivel == N.denegado:
        return _no("denegado")                                   # absoluto, también con administrar
    if estado.vault_id != ctx.vault_id or ctx.acceso_boveda == AccesoBoveda.ninguno:
        return _no("boveda")
    cadena = ctx.cadena()
    if estado.ambito_id not in cadena:
        return _no("ambito_fuera_de_la_cadena")                  # partida hermana u otro ámbito
    hasta = cadena[: cadena.index(estado.ambito_id) + 1]         # el ámbito del elemento y sus ancestros
    permisos: set[Permiso] = set().union(*(ctx.permisos_por_ambito.get(a, set()) for a in hasta))
    if ctx.personaje_activo_id is not None:
        permisos = set()          # A3: con personaje activo, la proyección es la del personaje (sin permisos)
    publico = ctx.acceso_boveda == AccesoBoveda.publico
    particular = estado.nivel_ambito is None or estado.nivel_ambito in AMBITOS_PARTICULARES
    if particular and (publico or estado.ambito_id not in ctx.pertenencias):
        return _no("sin_pertenencia_al_ambito")
    if nivel == N.pendiente_clasificacion:
        if Permiso.clasificar not in permisos or publico:
            return _no("pendiente_clasificacion")
        # M7: quien clasifica una mezcla de niveles incomparables debe poder ver cada parte.
        for n in estado.niveles_origen or ():
            if not decidir_visibilidad(estado.model_copy(update={"nivel": n, "niveles_origen": None}), ctx).visible:
                return _no("clasificar_sin_ver_un_nivel_de_origen")
        return DecisionVisibilidad(visible=True, motivo="clasificar")
    if publico:                                                  # anónimo o bóveda pública: nada más
        return DecisionVisibilidad(visible=True, motivo="publico") if nivel in (N.general, N.referencia) \
            else _no("boveda_publica_limitada")
    por_nivel = {
        N.general: True,
        N.referencia: Permiso.ver_referencia in permisos,
        N.campana: any(a in ctx.pertenencias for a in hasta),
        N.partida: any(a in ctx.pertenencias for a in hasta),
        N.director: Permiso.dirigir in permisos,
        N.secreto: {Permiso.dirigir, Permiso.ver_secreto} <= permisos,
        N.futuro: {Permiso.dirigir, Permiso.ver_futuro} <= permisos,
    }.get(nivel, False)                                          # grupo, personaje, usuario: solo por concesión
    if por_nivel:
        return DecisionVisibilidad(visible=True, motivo=f"nivel_{nivel.value}")
    validas = [c for c in estado.concesiones if _concesion_valida(c, estado, ctx, cadena)]
    if validas:
        desde = [c.desde_sesion_orden for c in validas if c.desde_sesion_orden is not None]
        return DecisionVisibilidad(visible=True, motivo="concesion", revelada_desde_sesion=min(desde) if desde else None)
    return _no(f"nivel_{nivel.value}_sin_concesion")


class ApoyoEvidencia(Modelo):
    """Una evidencia candidata a cita: su estado de visibilidad y si sustenta la afirmación por sí sola."""

    evidence_id: ObjId
    estado: EstadoElemento
    anclada: bool
    sustenta: bool


def ids_referidos(attribution: object | None = None, qualifiers: Iterable[Calificador] = (),
                  *tiempos: TemporalValue | None) -> list[str]:
    """Ids que una afirmación arrastra además de sujeto y objeto (M5): hablante, entidades de los
    calificadores y, en cada tiempo (del mundo, vigencia), `period_entity_id` y `relative_to_id`."""
    ids = {getattr(attribution, "speaker_entity_id", None)}
    ids |= {q.entity_id for q in qualifiers}
    for t in tiempos:
        if t is not None:
            ids |= {t.period_entity_id, t.relative_to_id}
    return sorted(i for i in ids if i is not None)


def mostrar_afirmacion(afirmacion: EstadoElemento, sujeto: EstadoElemento, objeto: EstadoElemento | None,
                       evidencias: Iterable[ApoyoEvidencia], ctx: ContextoLector, *,
                       referidos: Mapping[str, EstadoElemento | None]) -> DecisionVisibilidad:
    """La afirmación, su sujeto, su objeto y todo lo que referencia (hablante, calificadores, periodo y
    referencia temporal: `referidos`, con las claves de `ids_referidos`) deben ser visibles, y al menos
    una evidencia visible que la sustente por sí sola. Sin ninguna, pero con una concesión efectiva, se
    muestra SIN CITA (D3). Un referido oculto o sin estado conocido oculta la afirmación entera: ni se
    muestra ni viaja su id (M5). `referidos` es obligatorio para que ningún llamador lo olvide."""
    for e, nombre in ((afirmacion, "afirmacion"), (sujeto, "sujeto"), (objeto, "objeto")):
        if e is not None and not decidir_visibilidad(e, ctx).visible:
            return _no(f"{nombre}_no_visible")
    for i, e in referidos.items():
        if e is None or e.elemento.id != i or not decidir_visibilidad(e, ctx).visible:
            return _no("referido_no_visible")
    d = decidir_visibilidad(afirmacion, ctx)
    citas = [a.evidence_id for a in evidencias
             if a.anclada and a.sustenta and decidir_visibilidad(a.estado, ctx).visible]
    if citas:
        return DecisionVisibilidad(visible=True, motivo="con_cita", evidencias_visibles=citas,
                                   revelada_desde_sesion=d.revelada_desde_sesion)
    if d.motivo == "concesion":
        return DecisionVisibilidad(visible=True, motivo="revelada_sin_cita", sin_cita=True,
                                   revelada_desde_sesion=d.revelada_desde_sesion)
    return _no("sin_evidencia_visible")
