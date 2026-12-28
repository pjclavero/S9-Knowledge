"""Vistas de lectura que el contrato aún no define (`web.py` 1.2.0). Las demás se usan tal cual.

Se proponen para el próximo MINOR: `AmbitoView`, `SesionView`, `RevelacionView` y
`PropuestaRevelacionView` ya figuran en PROPUESTA §5.7 sin modelo."""
from __future__ import annotations

from datetime import date
from typing import Generic, Literal, TypeVar

from pydantic import Field

from s9k_contrato.comun import ElementoRef, Etiqueta, Modelo, NivelAmbito, NivelVisibilidad, ObjId, TemporalValue
from s9k_contrato.conocimiento import Modality
from s9k_contrato.ejecucion import JobProgress
from s9k_contrato.publicacion import EstadoRevelacion, MotivoNoAplicada, PublishedState
from s9k_contrato.web import AtribucionView, EvidenceView, GraphEdge, GraphView

T = TypeVar("T")


class Pagina(Modelo, Generic[T]):
    elementos: list[T]
    total: int = Field(ge=0, description="De lo visible para este lector; nunca se dice que haya más.")
    desde: int = Field(ge=0)
    limite: int = Field(ge=1)


class AmbitoView(Modelo):
    ambito_id: ObjId
    nivel: NivelAmbito
    nombre: str
    padre_id: ObjId | None = None


class PerspectivaView(Modelo):
    """Una opción de «ver como». `id` va en `Seleccion.ver_como`."""

    id: str
    clase: Literal["personaje", "grupo", "persona"]
    nombre: str


class CodigoView(Modelo):
    """Para entregárselo a la persona. Solo sale aquí: se guarda su huella."""

    persona_id: str
    codigo: str = Field(repr=False)
    caduca: float


class AvisoCuentaView(Modelo):
    instante: float
    accion: str
    texto_es: str
    vault_id: str | None = Field(default=None, description="Si es de una bóveda que dirige, cuál.")
    por: str | None = Field(default=None, description="Quien lo hizo, si no consta la propia persona.")


class AccesoExcepcionalView(Modelo):
    excepcional_id: str
    ambito_id: str
    persona_id: str
    persona: str
    desde: float
    caduca: float
    motivo: str | None = Field(default=None, description="Solo para quien lo abrió y para quien dirige el ámbito.")


class AccesoAmbitoView(Modelo):
    ambito: AmbitoView
    permisos: list[str]
    pertenece: bool
    tope: int | None = None


class AccesoBovedaView(Modelo):
    """Una bóveda a la que accede una persona y lo que tiene en cada ámbito que administra quien pregunta, también donde no tiene nada."""

    vault_id: str
    ambitos: list[AccesoAmbitoView]


class AmbitoCreadoView(AmbitoView):
    siguiente: str = Field(default="asignar_direccion", description="`fijar_pertenencia` y `fijar_permisos`, de `AdministracionAccesos`.")
    siguiente_es: str


class ElementoVisible(Modelo):
    elemento: ElementoRef
    texto_es: str


class ElementoPublicadoView(ElementoVisible):
    """Un elemento en uno de los ámbitos en los que consta. En nombres y descripciones, `texto_es` es el suyo."""

    ambito_id: ObjId
    nivel: NivelVisibilidad | None = Field(default=None, description="Solo para quien clasifica o dirige en ese ámbito.")


class IgualView(ElementoPublicadoView):
    """Otro enlace entre las mismas dos entidades: también dice que son la misma. Solo los que ve quien ordena."""

    entidades: list[ObjId] = Field(min_length=2, max_length=2)
    cambia: bool = Field(description="La orden lo cambia también. Si no, sigue como está.")


class SesionView(Modelo):
    session_id: ObjId
    ambito_id: ObjId
    orden: int | None = Field(default=None, ge=0, description="Solo para quien dirige ese ámbito: los que faltan delatarían sesiones ocultas. "
                              "La lista ya va en orden.")
    titulo: str
    fecha_juego: date | None = Field(default=None, description="Fecha real de la partida, no tiempo del mundo.")
    participantes: list[str] | None = Field(default=None, description="Solo para quien dirige ese ámbito.")
    participantes_ids: list[ObjId] | None = Field(default=None, description="Los mismos, en el mismo orden: al cambiarla hay que darlos todos.")
    compartida: bool | None = Field(default=None, description="Solo para quien dirige ese ámbito.")
    version: str | None = Field(default=None, description="Solo para quien dirige: huella de lo que aquí ve. Se devuelve al cambiarla.")


class MiembroView(Modelo):
    personaje_id: ObjId
    nombre: str
    desde_sesion_orden: int = Field(ge=0)
    hasta_sesion_orden: int | None = None
    version: str = Field(description="Huella de esta membresía. Se devuelve al cambiarla.")


class RevelacionView(Modelo):
    revelacion_id: ObjId
    ambito_id: ObjId
    sesion_titulo: str | None = Field(default=None, description="Si ve esa sesión.")
    texto_es: str
    elementos: list[ElementoVisible]
    # Solo para quien dirige ese ámbito:
    sesion_orden: int | None = None
    destinatario_es: str | None = None
    estado: EstadoRevelacion | None = None
    nota_es: str | None = None
    sin_palabras: list[ElementoVisible] = Field(default_factory=list, description="No consta con qué palabras se contaron: hay que volver a revelarlos.")


class LlegaView(Modelo):
    personaje_id: ObjId
    nombre: str
    personas: list[str] = Field(default_factory=list, description="Nombres de quienes lo juegan.")


class RevelarView(Modelo):
    """Qué se revelaría y a quién, antes de confirmarlo. Solo lo que ve quien lo ordena."""

    huella: str = Field(description="Se devuelve con la orden.")
    elementos: list[ElementoVisible]
    destinatario_es: str
    sesion: SesionView | None = None
    llega: list[LlegaView] = Field(default_factory=list, description="Vacío si ya está revelado.")
    reveladas_aunque_cerrado: list[ReveladaAunqueCerradaView] = Field(default_factory=list, description="Las abre solo a quien llega.")
    siguen_sin_verse: list[SigueSinVerseView] = Field(default_factory=list, description="Se revelan, y no las leerá: antes hay que abrir lo que falta.")
    ya_revelado: bool = Field(default=False, description="Confirmarlo no hace nada.")
    aviso_es: str


class RegistrarView(Modelo):
    """Qué abre registrar o cambiar una sesión o la pertenencia a un grupo. Solo lo que ve quien lo ordena."""

    huella: str = Field(description="Se devuelve con la orden.")
    abre: list[RevelacionView] = Field(default_factory=list, description="Lo que la regla automática revelaría, y a quién.")
    aparecen: list[ElementoVisible] = Field(default_factory=list, description="Lo que cita esa sesión: hasta que se registra no lo ve nadie.")
    aviso_es: str


class PropuestaRevelacionView(Modelo):
    """Solo para quien dirige ese ámbito."""

    propuesta_id: ObjId
    ambito_id: ObjId
    sesion_orden: int | None = None
    sesion_titulo: str | None = Field(default=None, description="Si ve esa sesión.")
    destinatario_es: str
    elementos: list[ElementoVisible]
    motivo_no_aplicada: MotivoNoAplicada | None = None
    motivo_es: str | None = None


class GrupoView(Modelo):
    """Solo para quien dirige ese ámbito."""

    grupo_id: ObjId
    ambito_id: ObjId
    nombre: str
    miembros: list[MiembroView] = Field(default_factory=list)


class DocumentoView(Modelo):
    document_id: ObjId
    ambito_id: ObjId
    titulo: str
    ruta: str
    fragmentos: int = Field(ge=0, description="Los que ve este lector; no se dice si hay más.")
    sin_clasificar: bool = Field(default=False, description="Solo para quien puede clasificarlo: hasta entonces, nadie que juegue lee sus citas.")


class CitaView(Modelo):
    cita: EvidenceView
    documento: DocumentoView


class PaginaOriginal(Modelo):
    """De dónde sale la imagen de una página. No se envía: lleva lo que el servidor necesita para dibujarla."""

    vault_id: str
    ruta: str
    source_hash: str
    pagina: int


class DocumentoLeidoView(Modelo):
    """Lo que este lector puede leer de un documento: las citas de lo que ve, en orden. No dice si hay más texto."""

    documento: DocumentoView
    citas: list[EvidenceView]


class PiezaView(Modelo):
    elemento: ElementoRef
    texto_es: str
    nivel: NivelVisibilidad
    por_decidir: bool = Field(description="Consta en un aviso pendiente que le sale a quien lee.")
    dice_ocultado: bool = Field(default=False, description="Dice algo de lo que alguien ocultó: solo se abre nombrándolo.")
    otras_fuentes: bool = Field(default=False, description="La dicen también otras citas que ve: su nivel vale para todas.")


class FragmentoView(Modelo):
    """Un fragmento con todo lo que se decide con él. Solo para quien clasifica en su ámbito."""

    fragmento: PiezaView
    document_id: ObjId
    ambito_id: ObjId
    documento_es: str
    citas: list[PiezaView]
    afirmaciones: list[PiezaView]


class TrabajoView(Modelo):
    """Solo para quien puede ver todo lo que el documento pueda contener (`trabajos`)."""

    ruta: str
    document_id: ObjId | None = None
    progreso: JobProgress
    requiere_decision: bool = Field(description="Parado: no sigue hasta que alguien lo reanude.")


class ProgresoDocumentoView(Modelo):
    """De la revisión vigente. Lo que aún no se sabe (sin fragmentar) es `None`, nunca cero."""

    document_id: ObjId
    ruta: str
    vigente: bool = Field(description="False: ha desaparecido del origen o se dio de baja. No se procesa.")
    revision: int
    job_id: ObjId | None = None
    estado: str = Field(description="El del último trabajo, o «sin_trabajo».")
    etapa: str | None = None
    requiere_decision: bool = False
    ultima_incidencia: str | None = Field(default=None, description="Su código.")
    fragmentos_total: int | None = None
    fragmentos_confirmados: int = 0
    fragmentos_fallidos: int | None = None
    fragmentos_pendientes: int | None = None


class ProgresoBovedaView(Modelo):
    """Solo cuenta los documentos vigentes que este lector puede ver en la cola; no dice que haya más."""

    en_pausa: bool = Field(description="Por la pausa de la bóveda o por la de toda la cola.")
    documentos: int
    por_estado: dict[str, int]
    requieren_decision: int
    documentos_sin_fragmentar: int
    fragmentos_total: int = Field(description="De los ya fragmentados.")
    fragmentos_confirmados: int
    fragmentos_fallidos: int
    fragmentos_pendientes: int
    por_documento: list[ProgresoDocumentoView]


class ProcesarView(Modelo):
    resultado: Literal["encolado", "ya_en_cola", "ya_procesado"]
    job_id: ObjId
    en_pausa: bool = Field(description="Con la cola en pausa, espera a que se quite.")


class PausaView(Modelo):
    vault_id: str | None = Field(description="None: de toda la cola.")
    desde: float
    autor: str | None = Field(default=None, description="El de la pausa de toda la cola, y su motivo, solo para quien administra el sistema.")
    motivo: str | None = None


class IncidenciaView(Modelo):
    job_id: ObjId
    document_id: ObjId | None = None
    ruta: str
    estado: str = Field(description="El del trabajo.")
    requiere_decision: bool
    codigo: str
    severidad: str
    mensaje_es: str | None = None
    instante: float


class DesaparecidoView(Modelo):
    ruta: str
    document_id: ObjId


class OmitidoView(Modelo):
    """Algo de la carpeta que el lector de bóvedas no puede leer: nunca llega a la cola."""

    ruta: str
    motivo: str


class RegresoView(Modelo):
    """Un documento dado de baja que ha vuelto a su bóveda. Hasta que alguien decida, ni se ve ni se procesa."""

    ruta: str
    document_id: ObjId
    ambito_id: ObjId = Field(description="Donde se decide: el suyo o, si nunca se publicó, la raíz.")
    huella: str = Field(description="Se devuelve al decidir: si ha vuelto a cambiar, no se aplica.")
    mismo_contenido: bool
    aviso_es: str


class PiezaCerradaView(Modelo):
    elemento: ElementoRef
    texto_es: str
    ambito_id: ObjId
    nivel_actual: NivelVisibilidad
    nivel_nuevo: NivelVisibilidad


class CitaCerradaView(Modelo):
    """Una cita que no se vería, porque está más cerrada ella, su fragmento o su documento, y sin la que no se ve lo que se abre. Solo si la ve
    quien ordena; si no ve su documento, va sin él."""

    evidence_id: ObjId
    document_id: ObjId | None = Field(description="Solo si lo ve quien ordena.")
    ambito_id: ObjId
    texto_es: str
    decidible: bool = Field(description="Puede cambiar su nivel desde aquí.")


class OrdenQueDeniegaView(Modelo):
    """Una orden que cerró a «denegado» lo que sostiene una pieza. Solo si le consta a quien ordena, que entonces puede deshacerla."""

    correction_id: ObjId
    op_es: str
    author: str
    created_at: str


class PiezaSinCitaView(Modelo):
    """Algo que se abre y aun así no se verá: ninguna de sus citas se ve con ese nivel, y sin citas solo se le enseña a quien se le reveló."""

    elemento: ElementoRef
    texto_es: str
    citas: list[CitaCerradaView] = Field(description="Vacía: no ve cuáles. No se le dice que las hay.")
    denegada_por: list[OrdenQueDeniegaView] = Field(default_factory=list, description="Lo que la sostiene está «denegado» por estas órdenes. Si "
                                                    "hay alguna que no le consta, no se le dice.")


class ReveladaView(Modelo):
    """Una revelación vigente que podría anular quien ordena."""

    revelacion_id: ObjId
    ambito_id: ObjId
    texto_es: str


class ReveladoAView(Modelo):
    quien_es: str
    revelaciones: list[ReveladaView] = Field(description="Por las que lo lee. Vacía, si no puede anularlas quien ordena.")


class SigueReveladoView(Modelo):
    """Algo que la orden cierra, corrige o deja sin una de sus fuentes, y que alguien seguiría leyendo solo porque se le reveló; un hecho, como
    se le contó. Lo dice el escritor, y solo de lo que ve quien ordena: la pieza, la revelación y a quién se hizo."""

    elemento: ElementoRef
    texto_es: str
    quienes: list[ReveladoAView] = Field(min_length=1)


class DejaDeLeerView(Modelo):
    """Algo que se le había revelado a alguien y que la orden le vuelve a cerrar. Para que lo lea, hay que revelárselo otra vez."""

    elemento: ElementoRef
    texto_es: str
    quienes: list[str] = Field(min_length=1, description="Como en `ReveladoAView.quien_es`.")
    con_todo_lo_suyo: bool = Field(default=False, description="Una entidad: con ella dejan de leerse sus nombres y los hechos que hablan de ella.")


class SigueSinVerseView(Modelo):
    """Una cita que se abre o se revela y aun así no leerá nadie que juegue: su fragmento o su documento está sin clasificar o «denegado»."""

    elemento: ElementoRef
    texto_es: str
    falta: list[ElementoVisible] = Field(min_length=1, description="Lo que hay que abrir o clasificar antes, de lo que ve quien ordena.")


class ValeTambienView(Modelo):
    """Otra que es una con la que se nombra, o que se quedó cerrada por ella, y qué le pasa. Solo si la ve quien ordena."""

    elemento: ElementoRef
    texto_es: str
    que: Literal["cierra", "retira", "deja_de_cerrar", "sigue_cerrada"]


class ReveladaAunqueCerradaView(Modelo):
    """Una cita que se revela aunque una persona cerró su documento o su fragmento: la leerá quien la recibe, y solo esa persona."""

    elemento: ElementoRef
    texto_es: str
    cerrados: list[ElementoVisible] = Field(min_length=1, description="De los que cerró alguien, los que ve quien ordena.")


class AlcanceView(Modelo):
    """Lo que una clasificación cambia además del elemento. Solo lo que ve quien ordena."""

    huella: str | None = Field(default=None, description="Al hacer más reservado un documento: se devuelve con la orden.")
    cerradas: list[PiezaCerradaView] = Field(default_factory=list)
    sustituidas: list[ElementoVisible] = Field(default_factory=list, description="Con una decisión anterior de una persona que esta cambia.")
    revelaciones: list[RevelacionView] = Field(default_factory=list, description="Vigentes sobre lo que se cierra: siguen valiendo.")
    siguen: list[ElementoRef] = Field(default_factory=list, description="Al decidir de una vez: lo que hay que abrir uno a uno.")
    iguales: list[IgualView] | None = Field(default=None, description="De una identidad, los otros enlaces que dicen lo mismo. None: no es una, "
                                           "o no se ha mirado.")
    tambien: list[ElementoVisible] = Field(default_factory=list, description="De un acontecimiento, su lugar o su fecha: lo que se cierra con él "
                                           "porque hoy son uno, y seguirá cerrado aunque se separen.")
    sin_cita: list[PiezaSinCitaView] = Field(default_factory=list, description="Se abre, y no se verá.")
    siguen_revelados: list[SigueReveladoView] = Field(default_factory=list, description="Se cierra, y alguien lo seguirá leyendo.")
    confirma: bool = Field(default=False, description="El documento ya tiene ese nivel, y confirmarlo también cierra: exige su `huella`.")
    dejan_de_leer: list[DejaDeLeerView] = Field(default_factory=list, description="Lo que alguien leía porque se le reveló, y dejará de leer.")
    vale_tambien: list[ValeTambienView] = Field(default_factory=list, description="Otras a las que alcanza lo que se decide de esta.")
    siguen_sin_verse: list[SigueSinVerseView] = Field(default_factory=list, description="Citas que se abren, y no se leerán.")
    aviso_es: str | None = None


class CierreDescripcionView(Modelo):
    """La descripción que cambiaría la orden y las otras que se cerrarían con ella: se llaman igual en el contrato. Solo las que ve quien ordena."""

    huella: str = Field(description="Se devuelve con la orden: si ya no fuera esa, o no fueran esas, no se hace.")
    texto_es: str
    otras: list[ElementoVisible]
    sin_cita: list[PiezaSinCitaView] = Field(default_factory=list, description="Como en `AlcanceView`.")
    siguen_revelados: list[SigueReveladoView] = Field(default_factory=list, description="Como en `AlcanceView`.")
    dejan_de_leer: list[DejaDeLeerView] = Field(default_factory=list, description="Como en `AlcanceView`.")


class PiezaConNombreView(Modelo):
    """Una cita, una afirmación o una descripción abierta en la que se lee un nombre que se quiere ocultar. La misma cita en varias
    versiones del documento sale una vez."""

    clave: str = Field(description="Con la que se elige su nivel al dar la orden.")
    pieza: PiezaView
    ambito_id: ObjId
    contexto_es: str = Field(description="El documento de la cita, o de qué es la descripción.")
    decidible: bool = Field(description="False: la ve, pero no clasifica en su ámbito. Se queda abierta.")


class NombreLegibleView(Modelo):
    elemento: ElementoRef
    piezas: list[PiezaConNombreView] = Field(description="Las que siguen, o seguirían, más abiertas que el nombre.")
    titulos: list[str] = Field(description="Documentos más abiertos que el nombre cuyo título o ruta lo contiene. Solo es un aviso.")
    aviso_es: str
    sustituidas: list[ElementoVisible] = Field(default_factory=list, description="Como en `AlcanceView`.")
    sin_cita: list[PiezaSinCitaView] = Field(default_factory=list, description="Como en `AlcanceView`.")
    siguen_revelados: list[SigueReveladoView] = Field(default_factory=list, description="Como en `AlcanceView`.")
    dejan_de_leer: list[DejaDeLeerView] = Field(default_factory=list, description="Como en `AlcanceView`.")
    vale_tambien: list[ValeTambienView] = Field(default_factory=list, description="Como en `AlcanceView`.")
    siguen_sin_verse: list[SigueSinVerseView] = Field(default_factory=list, description="Como en `AlcanceView`.")


class ParadaView(Modelo):
    n: int = Field(description="Se devuelven los de todas al levantarlas: si hay otra, no se levanta ninguna.")
    motivo: str
    job_id: ObjId | None = None
    desde: float


class ModeloSaludView(Modelo):
    proveedor_id: str
    modelo: str
    contesta: bool
    error: str | None = None


class SaludView(Modelo):
    """Si funciona cada parte de la instalación, sin nada de ninguna bóveda. Lo que no se sabe va a `None`."""

    worker_vivo: bool | None = Field(description="Ha dado señales hace poco: una pasada, o el latido de lo que está leyendo.")
    ultima_senal: float | None
    detenido: Literal["parada", "volviendo"] | None = Field(default=None, description="Por una parada: en pie, o levantada hace poco y sin que "
                                                            "haya vuelto a dar señales.")
    leyendo: int | None = Field(description="Trabajos en marcha.")
    ultima_pasada: float | None
    avisos: list[OmitidoView] = Field(description="Lo que la última pasada no pudo mirar; `ruta`, la bóveda, o vacía si es todo.")
    carpetas: Literal["se_lee", "vacia", "no_se_lee"] | None = Field(description="La carpeta de las bóvedas. Vacía: no hay ninguna bóveda en ella.")
    publicado: bool = Field(description="Contesta la base de lo publicado.")
    modelos: list[ModeloSaludView]


class ParadasView(Modelo):
    """La cola entera está detenida: todas las paradas en pie, de la más antigua a la más reciente. Solo para quien administra el sistema."""

    paradas: list[ParadaView]
    aviso_es: str


class ParticipanteView(Modelo):
    entity_id: ObjId | None = Field(default=None, description="None si no ve ningún nombre suyo.")
    label: str
    rol: Etiqueta
    claim_id: ObjId


class PiezaEventoView(Modelo):
    """Un lugar o una fecha tal como está publicado, para clasificarlo aparte de su evento."""

    elemento: ElementoRef
    ambito_id: ObjId


class LugarEventoView(Modelo):
    lugar_id: ObjId | None = Field(default=None, description="None si no ve ningún nombre suyo.")
    lugar: str
    evidences: list[EvidenceView] = Field(default_factory=list, description="Solo las que dicen este.")
    piezas: list[PiezaEventoView] = Field(default_factory=list, description="Las que puede clasificar quien mira. Puede constar en varios ámbitos.")


class FechaEventoView(Modelo):
    tiempo: TemporalValue
    evidences: list[EvidenceView] = Field(default_factory=list, description="Solo las que dicen esta.")
    piezas: list[PiezaEventoView] = Field(default_factory=list, description="Como en `LugarEventoView`.")


class EventoView(Modelo):
    """Si no ve ningún nombre del evento, `label` es la cita y `event_id` uno propio de esta vista. Si las fuentes que ve no coinciden, tiene
    varios lugares o varias fechas; de lo que dicen las que no ve, nada."""

    event_id: ObjId
    ambito_id: ObjId
    label: str
    lugares: list[LugarEventoView] = Field(default_factory=list)
    fechas: list[FechaEventoView] = Field(default_factory=list)
    participantes: list[ParticipanteView] = Field(default_factory=list)
    evidences: list[EvidenceView] = Field(default_factory=list, description="Todas, también las de cada lugar y cada fecha.")


class EquivalenciaView(Modelo):
    """Dos fichas separadas que este lector sabe que son la misma identidad."""

    equivalencia_id: ObjId
    entidades: list[ObjId] = Field(min_length=2, max_length=2)
    nombres: list[str] = Field(min_length=2, max_length=2)
    evidences: list[EvidenceView] = Field(default_factory=list, description="De las fuentes por las que la ve. Si la puso una persona, puede no "
                                          "haber ninguna.")


class ParejaView(Modelo):
    """Dos entidades de las que se diría que son la misma, sin fundirlas."""

    entidades: list[ObjId] = Field(min_length=2, max_length=2)
    nombres: list[str] = Field(min_length=2, max_length=2)


class ContradiccionView(Modelo):
    contradiccion_id: ObjId
    clase: str
    nota_es: str | None = None
    claim_ids: list[ObjId]


class AvisoView(Modelo):
    """Una fuente posterior tiene otro nivel que lo publicado. Solo para quien clasifica y ve los dos niveles."""

    aviso_id: str
    ambito_id: ObjId
    elemento: ElementoRef
    texto_es: str
    nivel_publicado: NivelVisibilidad
    nivel_fuente: NivelVisibilidad
    document_id: ObjId | None = Field(default=None, description="Si el aviso es de un documento, un fragmento o una cita, el suyo.")
    clase: str = Field(description="nivel: se resuelve clasificando. contradiccion: dos fuentes no coinciden y están publicados los dos datos. "
                                   "por_decidir: fragmentos que podrían decir lo que alguien ocultó. Los enseña `fragmentos`. "
                                   "sin_verlo: una orden cambió algo que quien la dio no ve; se da por visto, sin nivel. "
                                   "cierre_copiado: algo sigue cerrado o retirado por lo que se decidió de otra cosa cuando eran una; igual.")
    afectados: list[ElementoVisible] = Field(default_factory=list, description="En «sin_verlo» y «cierre_copiado», de qué habla, publicado o no. "
                                             "`nivel_publicado` y `nivel_fuente` son los de antes y después.")
    copiado_es: str | None = Field(default=None, description="En «cierre_copiado», qué es: identidad, entidad, acontecimiento, lugar, fecha o hecho.")
    retirada: bool = Field(default=False, description="En «cierre_copiado»: no quedó cerrado, sino retirado.")
    denegada: bool = Field(default=False, description="En «cierre_copiado»: quedó «denegado», y no se dice qué es.")
    aparte: bool = Field(default=False, description="En «sin_verlo»: no cambió. La orden cerró o retiró otro igual, y este se sigue leyendo.")
    ordenes: list[ObjId] = Field(default_factory=list, description="En «cierre_copiado», salvo de una identidad: la orden por la que sigue así, "
                                 "si podría deshacerla quien lee. Al deshacerla se quita de todas las que eran una. Hay un aviso por orden.")
    elementos: list[ElementoRef] = Field(default_factory=list, description="Por decidir, texto nuevo: se deciden de una vez, o uno a uno.")
    uno_a_uno: list[ElementoRef] = Field(default_factory=list, description="Por decidir, dicen algo de lo ocultado: de una vez solo se cierran.")
    lugares: list[LugarEventoView] = Field(default_factory=list, description="En una contradicción de lugar, los dos.")
    fechas: list[FechaEventoView] = Field(default_factory=list, description="En una de fecha, las dos.")
    evidences: list[EvidenceView] = Field(default_factory=list)
    documentos: dict[str, ObjId] = Field(default_factory=dict, description="De cada cita de `evidences`, el documento.")
    ocultacion_es: str | None = Field(default=None, description="Lo que hay que saber para decidirlo: p. ej., que está restringido por algo que se ocultó.")


class EsperaDocumentoView(Modelo):
    """Lo que en un documento espera decisión por algo que alguien ocultó. Solo para quien puede decidirlo y lo ve todo."""

    document_id: ObjId
    ambito_id: ObjId
    documento_es: str
    aviso_id: str = Field(description="Con el que `resolver_aviso` decide `texto_nuevo` de una vez.")
    texto_nuevo: list[ElementoRef] = Field(default_factory=list, description="Fragmentos.")
    dice_ocultado: list[ElementoRef] = Field(default_factory=list, description="Fragmentos, y citas de otros fragmentos. Se abren uno a uno.")
    aviso_es: str


class SinNadieView(Modelo):
    """Avisos de un ámbito que hoy nadie puede decidir, y documentos suyos sin clasificar que no ve nadie. Solo cuántos: administrar no abre
    contenido."""

    ambito_id: ObjId
    avisos: int
    documentos: int = Field(description="Sin clasificar: mientras no los clasifique nadie, sus citas no se leen.")
    denegados: int = Field(description="De ellos, los que ningún permiso ni revelación abre.")
    con_permisos: int = Field(description="De avisos y documentos, cada uno una vez, los que se abren concediendo permisos. Los demás pueden ser de una "
                                          "persona: la pantalla no dice cuántos son.")
    aviso_es: str


class CorreccionView(Modelo):
    """Una corrección que afectó a un elemento. Solo para quien ve todo lo que tocó y podría haberla dado."""

    correction_id: ObjId
    op: str
    op_es: str
    permiso: str = Field(description="El que hace falta para deshacerla, y que tiene quien la recibe: «dirigir» o «clasificar».")
    author: str
    created_at: str
    motivo_es: str | None = Field(default=None, description="Texto libre: solo para quien dirige.")
    undone: bool
    deshacible: bool = Field(description="Se puede pedir. `que_deshace` dice qué cambiaría, o que no es posible.")
    copias: list[ObjId] = Field(default_factory=list, description="Identidades que siguen cerradas o retiradas por lo que decidió de otra, de las "
                                "que ve. Se recuperan con `deshacer`, también si ya está deshecha.")


class NotaSueltaView(Modelo):
    """Una nota personal de quien lee sobre una entidad que se ha retirado: ya no sale en ninguna ficha."""

    claim_id: ObjId
    ambito_id: ObjId
    texto_es: str
    aviso_es: str


class CambioView(Modelo):
    elemento: ElementoRef
    texto_es: str
    ambito_id: ObjId
    nivel_actual: NivelVisibilidad | None = None
    nivel_nuevo: NivelVisibilidad | None = None


class CopiaView(ElementoVisible):
    """Una identidad que nadie nombró: al separar dos entidades se quedó cerrada o retirada por lo que se había decidido de otra."""

    ambito_id: ObjId
    nivel: NivelVisibilidad | None = None
    retirada: bool
    recuperable: bool = Field(description="False: hoy no se puede pedir.")
    pedida: bool
    sigue: bool = Field(description="Con esta orden seguiría como está. Aunque se pida, si algo más la cierra.")


class DeshacerView(Modelo):
    """Lo que cambia al deshacer una corrección. Quien lo recibe ve todo lo afectado."""

    huella: str = Field(description="Se devuelve en `deshacer`.")
    abre: list[CambioView] = Field(default_factory=list, description="Quedaría más a la vista, o a la vista de otras personas.")
    cierra: list[CambioView] = Field(default_factory=list)
    vuelven: list[CambioView] = Field(default_factory=list, description="No estaba publicado y volvería a estarlo.")
    desaparecen: list[CambioView] = Field(default_factory=list)
    cambian: list[CambioView] = Field(default_factory=list, description="Con el mismo nivel, otro contenido u otras citas.")
    esperan: list[CambioView] = Field(default_factory=list, description="Quedaría por decidir.")
    sustituidas: list[ElementoVisible] = Field(default_factory=list, description="Lo que alguien había decidido antes y esto cambia.")
    copias: list[CopiaView] = Field(default_factory=list, description="Al deshacer: las que ve de las que esa orden dejó cerradas o retiradas.")
    ya_no_estan: list[ElementoVisible] = Field(default_factory=list, description="Al deshacer: las que nombraba y ya no dicen nada. Con la orden ya "
                                               "deshecha y sin pedir ninguna copia, no se sabe: vacío no es que no las haya.")
    ya_deshecha: bool = Field(default=False, description="La corrección ya lo estaba: solo se recuperan copias.")
    sin_cita: list[PiezaSinCitaView] = Field(default_factory=list, description="Como en `AlcanceView`.")
    siguen_revelados: list[SigueReveladoView] = Field(default_factory=list, description="Como en `AlcanceView`.")
    dejan_de_leer: list[DejaDeLeerView] = Field(default_factory=list, description="Como en `AlcanceView`.")
    vale_tambien: list[ValeTambienView] = Field(default_factory=list, description="Como en `AlcanceView`.")
    siguen_sin_verse: list[SigueSinVerseView] = Field(default_factory=list, description="Como en `AlcanceView`.")
    aviso_es: str | None = None


class CambiosView(DeshacerView):
    """Lo que cambia al editar, retirar o fusionar. La `huella` vale para esa misma orden."""

    arrastra: list[ElementoVisible] = Field(default_factory=list, description="Al retirar una entidad: lo que deja de mostrarse con ella.")
    no_se_funden: list[ParejaView] = Field(default_factory=list, description="Al fusionar: las que NO se fundirían, porque revelaría que son la "
                                           "misma. Quedaría dicho que lo son; para fundirlas se confirma aparte (`revela_identidad`).")
    identidad_revelada: bool = Field(default=False, description="Al fusionar: se ha confirmado que se revela, y se revelaría.")
    sin_clasificar: list[ElementoVisible] = Field(default_factory=list, description="Dejaría de verse hasta que alguien lo clasifique.")
    iguales: list[IgualView] | None = Field(default=None, description="Al retirar una identidad, los otros enlaces que dicen lo mismo.")


class AristaView(GraphEdge):
    """La arista dice si lo que muestra es un hecho o un rumor, una creencia, una hipótesis…"""

    texto_es: str
    modality: Modality
    attribution: AtribucionView | None = None
    state: PublishedState


class GrafoView(GraphView):
    edges: list[AristaView]                           # type: ignore[assignment]


class ResultadoBusqueda(Modelo):
    elemento: ElementoRef
    titulo_es: str
    detalle_es: str
    puntuacion: float


class Sugerencia(Modelo):
    entity_id: ObjId
    texto: str
    etiqueta: str = Field(description="Nombre con el que este lector ve la entidad.")
