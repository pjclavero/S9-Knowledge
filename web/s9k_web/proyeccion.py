"""Lo que ve UN lector, y nada más. Es el único módulo que toca lo oculto.

Reglas de visibilidad: las del contrato (`decidir_visibilidad`, `mostrar_afirmacion`), a través de
`escritor.lectura`. Aquí solo se AÑADEN condiciones para poder mostrar algo sin delatar otra cosa
(PROPUESTA §5.8); ninguna abre lo que la regla cierra:

- una entidad tiene ficha y nodo solo con un nombre visible (§5.8.2); sin ninguno, lo que dicen de ella las fuentes
  que sí ve se muestra con la cita, y nunca su id;
- una cita, con su fragmento y su documento visibles (§5.8.8);
- lo que apunta a algo que no se muestra (extremos, hablante, periodo, otra afirmación, sesión posterior
  al tope) tampoco se muestra: su id bastaría para saber que existe (§5.8.6).

Todo lo que sale de aquí son modelos de vista o textos ya filtrados. `consultas` no recibe la
instantánea, de modo que no puede contar, ordenar ni puntuar lo que el lector no ve.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import cached_property
from types import MappingProxyType, SimpleNamespace
from typing import Any, Callable, Collection, Iterable, Mapping, NamedTuple, Sequence

from s9k_contrato.comun import (
    AMBITOS_PARTICULARES,
    ElementoRef,
    Etiqueta,
    NivelVisibilidad,
    TemporalValue,
    TipoElemento as T,
    combinar_restrictivo,
    normalizar_texto,
)
from s9k_contrato.conocimiento import AliasKind, Claim
from s9k_contrato.ids import ambito_raiz, derive_id, prefijo_de, sesion_id
from s9k_contrato.publicacion import (
    Concesion,
    CorrectionOp,
    EstadoRevelacion,
    Membresia,
    MotivoNoAplicada,
    PublishedState,
    Sesion,
    Destinatario,
    TipoDestinatario,
)
from s9k_contrato.web import (
    AliasView,
    AtribucionView,
    AuditEntry,
    ClaimView,
    ContextoLector,
    DecisionVisibilidad,
    EstadoElemento,
    EvidenceView,
    Permiso,
    decidir_visibilidad,
)
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.alcance import A_ALGUIEN, DE_FORMA_DIRECTA, Alcance, ElementoAfectado
from s9k_integracion.escritor.apoyos import apoyado_en
from s9k_integracion.escritor.citas import cita_a_la_vista
from s9k_integracion.escritor.contexto import CIERRE_COPIADO, ETIQUETA_DE, POR_DECIDIR, SIN_VERLO, ambito_ref, clave_elemento, ref_de
from s9k_integracion.escritor.fundidas import cierres, con_los_unidos, sigue_aparte
from s9k_integracion.escritor.identidad import orden_apoyo
from s9k_integracion.escritor.lectura import (
    abierta_por,
    avisos_para,
    cadena_del_catalogo,
    concedida,
    concesiones_que_valen,
    con_fuente,
    contradicciones_para,
    de_version,
    descripciones_para,
    efectivas,
    estado_de,
    estado_para,
    eventos_para,
    evidencias_para,
    la_abre,
    nombres_para,
    participantes_para,
    registros_del_elemento,
    revelacion_de,
    revelada_en,
    texto_para,
    tipo_visible,
    ver_afirmacion,
    visible as sostenido,
)
from s9k_integracion.escritor.niveles import (
    Apoyo, apoyos_vistos, con_el_nivel_de, con_su_id, de_lectura, la_que_se_ensena, partes, se_apoya, sostenida_para, su_acontecimiento)
from s9k_integracion.escritor.ocultacion import libre
from s9k_integracion.escritor.quien import DE_CONTROL, DE_OTRAS
from s9k_integracion.escritor.resolucion import ANULADA, RETIRADA

from . import textos
from .instantanea import ETIQUETAS, Instantanea, Registro
from .vistas import (
    CambioView,
    CopiaView,
    CitaCerradaView,
    CorreccionView,
    DejaDeLeerView,
    DeshacerView,
    AmbitoView,
    AvisoView,
    ContradiccionView,
    ElementoPublicadoView,
    ElementoVisible,
    EquivalenciaView, EsperaDocumentoView,
    DocumentoView,
    EventoView,
    FechaEventoView,
    LugarEventoView,
    PiezaEventoView,
    NotaSueltaView,
    FragmentoView,
    GrupoView,
    MiembroView,
    ParejaView,
    ParticipanteView,
    OrdenQueDeniegaView,
    PaginaOriginal,
    PiezaSinCitaView,
    PiezaView,
    PropuestaRevelacionView,
    ReveladaAunqueCerradaView,
    ReveladaView,
    ValeTambienView,
    ReveladoAView,
    RevelacionView,
    SesionView,
    SigueReveladoView,
    SigueSinVerseView,
)

_PUBLICADO = ("vigente", "reemplazada")
#: (etiqueta, id) de un registro.
Clave = tuple[str, str]
_ELEMENTOS = frozenset(ETIQUETA_DE.values())
_POR_PREFIJO = {"ent": M.ENTIDAD, "clm": M.AFIRMACION, "evd": M.EVIDENCIA, "idn": M.EQUIVALENCIA, "doc": M.DOCUMENTO,
                "chk": M.FRAGMENTO, "rev": M.REVELACION, "con": M.CONCESION, "rvp": M.PROPUESTA}
#: Las que llevan sus citas.
_CON_CITAS = (M.ENTIDAD, M.NOMBRE, M.DESCRIPCION, M.EVENTO, M.EQUIVALENCIA)
#: Registros de servicio: no enseñan nada que no esté en lo que tocan.
_INTERNAS = frozenset({M.CLASIFICACION, M.CORRECCION, M.CLAVE_HISTORICA, M.BLOQUEO_FUSION, M.AVISO, M.REVOCACION, M.BOVEDA, M.MIGRACION,
                       M.RECIBO, M.LOTE, M.TEXTO})
#: Lo que no es un elemento, pero cambia lo que se lee de otros.
_DE_QUIEN = {M.APOYO: ((M.EVIDENCIA, "evidencia_id"), (M.AFIRMACION, "afirmacion_id")), M.CONTRADICCION: ((M.AFIRMACION, "afirmaciones"),),
             M.PARTICIPACION: ((M.AFIRMACION, "afirmacion_id"), (M.EVENTO, "evento_id"), (M.ENTIDAD, "entidad_id"))}
#: Además, de qué afirmación es una clave: al unirse dos, cambian las de ambas.
_DE_NOTA = {**_DE_QUIEN, M.CLAVE_HISTORICA: ((M.AFIRMACION, "registro_id"),)}
_USUARIO = NivelVisibilidad.usuario.value
#: Avisos de piezas que pueden no estar ya publicadas: se ven con ver la pieza, y se dan por vistos sin nivel.
DE_LO_QUE_PASO = (SIN_VERLO, CIERRE_COPIADO)
#: El de dos fuentes que no dicen el mismo lugar o la misma fecha: habla de los dos registros (`registros`), que pueden ser de dos ámbitos.
NO_COINCIDEN = "contradiccion"
#: Un registro de un evento, las citas suyas que lee quien mira y, si da una fecha, cuál.
_DatoEvento = tuple[Registro, list[str], Any]
#: En una concesión, que sus palabras constan y se callan al «ver como»: no es que haya que volver a revelar nada.
CALLADAS = "calladas"
#: Cómo se enseña cada `ElementoAfectado.cambio`.
_LISTA_DE = {"abre": "abre", "cierra": "cierra", "aparece": "vuelven", "desaparece": "desaparecen", "cambia": "cambian"}


class _Correccion(NamedTuple):
    registro: Registro
    tocados: frozenset[Clave]
    permiso: Permiso                                  # el que exige la orden, y también deshacerla
    dirige: bool                                      # dirige todo lo que cambió: puede leer el motivo


@dataclass(frozen=True)
class Lectura:
    """Algo que este lector ve y en lo que se lee un nombre."""

    elemento: ElementoRef
    texto_es: str
    contexto_es: str
    registro: Registro
    entera: bool                                      # puede ordenar sobre ella


def registros_de(b: Instantanea, e: ElementoRef) -> list[Registro]:
    """Los de un elemento al que se refiere una concesión; de un hecho o una entidad que ya es parte de otro, el suyo de entonces."""
    etiqueta = ETIQUETA_DE.get(e.tipo)
    suyo = b.nodo(etiqueta, e.id) if etiqueta is not None else None
    return registros_del_elemento(b, e) or ([suyo] if suyo is not None else [])


def _en_espera(b: Instantanea, a: Registro) -> tuple[list[str], list[str]]:
    """(fragmentos, citas) por los que se espera en un aviso «por decidir», de los que siguen publicados."""
    if a["clase"] != POR_DECIDIR:
        return [], []
    f, c = ([i for i in a.get(campo) or [] if (r := b.nodo(etiqueta, i)) is not None and r["estado"] in _PUBLICADO]
            for etiqueta, campo in ((M.FRAGMENTO, "elementos"), (M.EVIDENCIA, "evidencias")))
    return f, c


def documentos_por_clasificar(b: Instantanea) -> list[Registro]:
    """SIN FILTRAR. Los publicados que siguen sin clasificar. Ningún aviso los anuncia."""
    return [d for d in b.todos(M.DOCUMENTO) if d["nivel"] == NivelVisibilidad.pendiente_clasificacion.value and d["estado"] in _PUBLICADO]


def avisos_vivos(b: Instantanea) -> list[Registro]:
    """SIN FILTRAR. Los avisos pendientes sobre algo que sigue publicado: los que alguien tiene que decidir. En los de «sin verlo» no hay
    nada que decidir, y contarlos diría a quien administra, que puede ser quien dio la orden, que tocó algo que no ve."""
    def queda(a: Registro) -> bool:
        if a["clase"] == POR_DECIDIR:
            return any(_en_espera(b, a))
        citas = [b.nodo(M.EVIDENCIA, i) for i in a.get("evidencias") or []]
        return not citas or any(e is not None and e["estado"] in _PUBLICADO for e in citas)

    def sigue(a: Registro) -> bool:
        """De algo que se quedó retirado también hay que decidir: si se recupera. De lo que hoy es parte de otra cosa, nada: tampoco si ha
        vuelto a ser uno con aquello por lo que se cerró. El escritor resuelve el aviso al unirlos, pero deshacer algo anterior lo devuelve."""
        if a["clase"] == CIERRE_COPIADO:
            return any(r["estado"] not in (ANULADA, "fusionada", "unida") and (e != M.EVENTO or any(
                c.orden == a["correccion_id"] and sigue_aparte(b, r, c) for c in cierres(b, r)))
                for e, i in _afectadas(a) if (r := b.nodo(e, i)) is not None)
        return bool(registros_del_elemento(b, ref_de(a))) and all(r["estado"] in _PUBLICADO for r in _los_dos(b, a))
    return [a for a in b.todos(M.AVISO) if a["estado"] == "pendiente" and a["clase"] != SIN_VERLO and sigue(a) and queda(a)]


def sin_permiso_que_los_abra(b: Instantanea, a: Registro) -> tuple[bool, bool]:
    """SIN FILTRAR. (algo del aviso está denegado, algo es de nivel «usuario» o sale de ahí: ningún permiso lo abre)."""
    f, c = _en_espera(b, a)
    piezas = [*(b.nodo(M.FRAGMENTO, i) for i in f), *(b.nodo(M.EVIDENCIA, i) for i in c)]
    rs = [*registros_del_elemento(b, ref_de(a)), *_los_dos(b, a), *_registros_afectados(b, a), *piezas, *(b.nodo(M.DOCUMENTO, x["document_id"]) for x in piezas)]
    if a["clase"] == CIERRE_COPIADO:                         # lo que quedó «denegado» se avisa igual: a quien lo vería con el nivel del aviso
        rs = [r for r in rs if not _denegada(r)]
    niveles = {NivelVisibilidad(n) for n in (a.get("nivel_publicado"), a.get("nivel_fuente"), *(r["nivel"] for r in rs)) if n}
    return NivelVisibilidad.denegado in niveles, NivelVisibilidad.usuario in niveles or any(
        r["nivel"] == NivelVisibilidad.pendiente_clasificacion.value and sin_clasificar_que_ningun_permiso_abre(r) for r in rs)


def sin_clasificar_que_ningun_permiso_abre(r: Registro) -> bool:
    """De un documento, o de una pieza, sin clasificar: ¿sale de algo que solo puede ver una persona? La regla es la del contrato
    (`decidir_visibilidad`): si no consta del todo de qué niveles sale, basta con tener todos los permisos de contenido."""
    origen = {*(r.get("niveles_origen") or ())}
    return NivelVisibilidad.usuario.value in origen and not origen & {NivelVisibilidad.pendiente_clasificacion.value, NivelVisibilidad.denegado.value}


_FECHA = re.compile(r"^(-?\d{1,6})(?:-(\d{2}))?(?:-(\d{2}))?")


def clave_tiempo(t: TemporalValue) -> tuple:
    """Orden dentro de un calendario. Entre calendarios no se compara: cada uno va seguido. Lo que no tiene
    fecha numérica va al final de su calendario, por orden narrativo y luego por texto."""
    calendario = normalizar_texto(t.calendar) or "desconocido"
    m = _FECHA.match((t.start or t.end or "").strip())
    if m:
        return calendario, 0, int(m[1]), int(m[2] or 0), int(m[3] or 0), 0, ""
    return calendario, 1, 0, 0, 0, t.narrative_index if t.narrative_index is not None else 1 << 30, t.original_text or ""


def _afectadas(a: Registro) -> list[Clave]:
    """Las piezas de un aviso de lo que pasó; de otro, ninguna."""
    return [(e, i) for x in (a["afectados"] if a["clase"] in DE_LO_QUE_PASO else ()) for e, i in [x.split()]]


def _los_dos(b: Instantanea, a: Registro) -> list[Registro]:
    """De un aviso de dos datos que no coinciden, sus dos registros; de otro, ninguno."""
    return [r for i in (a["registros"] if a["clase"] == NO_COINCIDEN else ()) if (r := b.nodo(M.EVENTO, i)) is not None]


def _registros_afectados(b: Instantanea, a: Registro) -> list[Registro]:
    """Publicados o no."""
    return [r for x in _afectadas(a) if (r := b.nodo(*x)) is not None]


def _denegada(r: Registro | None) -> bool:
    return r is not None and r["nivel"] == NivelVisibilidad.denegado.value


def es_deshacible(correccion: Registro) -> bool:
    """Una revelación se revoca; un deshacer no se deshace: se repite la orden."""
    return correccion["estado"] == "vigente" and CorrectionOp(correccion["op"]) not in (
        CorrectionOp.revelar, CorrectionOp.revocar_revelacion, CorrectionOp.deshacer)


def _nombra_en(contenido: str, nombre: str) -> bool:
    """¿Se lee en lo que la afirmación dice con texto propio? Los nombres de sus entidades salen de cada una, no de aquí."""
    def textos_de(v: Any) -> Iterable[str]:
        if isinstance(v, dict):
            for k, x in v.items():
                if k not in ("code", "kind", "precision"):
                    yield from textos_de(x)
        elif isinstance(v, list):
            for x in v:
                yield from textos_de(x)
        elif isinstance(v, str) and prefijo_de(v) is None:
            yield v
    c = json.loads(contenido)
    suyos = [c.get(k) for k in ("predicate", "object_value", "valid_time", "vigencia", "qualifiers")] + [(c.get("attribution") or {}).get("verb_es")]
    return any(textos.nombra(x, nombre) for x in textos_de(suyos))


_ENTIDAD = re.compile(r'"(ent:[^"]+)"')


def _cambiar_ids(valor: Any, cambio: Callable[[str], str]) -> Any:
    if isinstance(valor, dict):
        return {k: _cambiar_ids(v, cambio) for k, v in valor.items()}
    if isinstance(valor, list):
        return [_cambiar_ids(v, cambio) for v in valor]
    return cambio(valor) if isinstance(valor, str) and prefijo_de(valor) == "ent" else valor


@dataclass(frozen=True)
class EntidadVisible:
    entity_id: str
    ambito_id: str
    label: str
    tipo: Etiqueta
    es_evento: bool
    aliases: tuple[AliasView, ...]
    descripcion: str | None


@dataclass(frozen=True)
class AfirmacionVisible:
    vista: ClaimView
    frase: str
    simetrica: bool
    #: (ámbito, orden) de las sesiones de sus citas visibles, y solo de sesiones visibles.
    sesiones_origen: tuple[tuple[str, int], ...] = ()


@dataclass
class _Afirmacion:
    decision: DecisionVisibilidad
    contenido: Claim
    registrado_en: str
    #: (quién la aceptó, si fue sin revisión), en la fuente con cuyas palabras se dice.
    aceptada: tuple[str, bool]
    #: Los apoyos que lee enteros.
    apoyos: list[Registro] = field(default_factory=list)
    dicha_con: frozenset[str] = frozenset()            # los mismos, por su id: ninguno, si se le dice con las palabras con que se le reveló
    con_opacos: bool = False                           # nombra alguna entidad de la que no ve ningún nombre


class _ComoVigente:
    """Para preguntar el estado a `estado_para`, que mira los apoyos que ve el lector. El estado guardado no se usa: lo puede haber fijado una
    fuente que no ve."""

    def __init__(self, b: Instantanea) -> None:
        self._b, self.vault_id = b, b.vault_id

    def nodo(self, etiqueta: str, ident: str | None) -> Registro | None:
        r = self._b.nodo(etiqueta, ident)
        return {**r, "estado": "vigente"} if etiqueta == M.AFIRMACION and r is not None and r["estado"] != "unida" else r

    def precargar(self, etiqueta: str, ids: Iterable[str]) -> None:
        self._b.precargar(etiqueta, ids)

    def buscar(self, etiqueta: str, campo: str, valores: Iterable[str]) -> list[Registro]:
        return self._b.buscar(etiqueta, campo, valores)


class _ComoEstaba:
    """Lo que mira la regla de las citas, como estaba al darse una orden: ellas, sus fragmentos y sus documentos. `cambiados`: los que han cambiado
    después, por su id."""

    def __init__(self, b: Instantanea, cambiados: Mapping[str, Registro]) -> None:
        self._b, self.cambiados = b, cambiados

    def nodo(self, etiqueta: str, ident: str | None) -> Registro | None:
        return self.cambiados.get(ident or "") or self._b.nodo(etiqueta, ident)


class Proyeccion:
    def __init__(self, b: Instantanea, ctx: ContextoLector) -> None:
        self._b, self._ctx = b, ctx
        self._cadena = ctx.cadena()
        self._decisiones: dict[tuple[str, str], DecisionVisibilidad] = {}
        self._sostenidos: dict[tuple[str, str], bool] = {}
        self._crudas: dict[str, _Afirmacion | None] = {}
        self._de_entidad: dict[str, list[Registro]] = {}
        self._miden: dict[str, bool] = {}
        self._id_evento: dict[str, str] = {}            # evento publicado -> id con que se muestra
        self._ojos: dict[str, ContextoLector] = {}

    # ------------------------------------------------------------- decisiones
    def _decidir(self, etiqueta: str, r: Registro) -> DecisionVisibilidad:
        clave = (etiqueta, r["id"])
        if clave not in self._decisiones:
            self._decisiones[clave] = decidir_visibilidad(estado_de(self._b, r), self._ctx)
        return self._decisiones[clave]

    def _ve_cita(self, b: Instantanea | _ComoEstaba, e: Registro, alcanza: Callable[[Registro], bool], ojos: ContextoLector | None = None) -> bool:
        """La regla única del escritor. `b`: de dónde salen su fragmento y su documento. `alcanza`: si llega a una pieza por sí misma. `ojos`: con
        los que se mira, si no son los de siempre."""
        return cita_a_la_vista(b, e, alcanza, lambda x: revelada_en(self._b, x, [ojos or self._ctx]))

    def _por_su_nivel(self, etiqueta: str, r: Registro) -> bool:
        """Esté o no publicado. Una cita, con lo que hace falta para verla."""
        if etiqueta != M.EVIDENCIA:
            return self._decidir(etiqueta, r).visible
        return self._ve_cita(self._b, r, lambda x: self._decidir(_POR_PREFIJO[prefijo_de(x["id"]) or ""], x).visible)

    def _ve(self, etiqueta: str, ident: str | None) -> bool:
        """Lo mismo que `lectura.visible`, sin repetir decisiones: ni lo anulado ni lo de una fuente retirada."""
        r = self._b.nodo(etiqueta, ident)
        if r is None or r["estado"] not in _PUBLICADO:
            return False
        if etiqueta in M.CON_APOYOS:                         # la ve quien ve alguno de sus apoyos; el nivel de la pieza no basta
            if (etiqueta, r["id"]) not in self._sostenidos:
                self._sostenidos[(etiqueta, r["id"])] = sostenido(self._b, etiqueta, r["id"], self._ctx)
            return self._sostenidos[(etiqueta, r["id"])]
        if etiqueta == M.EVIDENCIA:
            if (etiqueta, r["id"]) not in self._sostenidos:
                self._sostenidos[(etiqueta, r["id"])] = self._por_su_nivel(etiqueta, r)
            return self._sostenidos[(etiqueta, r["id"])]
        d = self._decidir(etiqueta, r)
        # De un nombre no basta ver la cita que le queda: tiene que ver lo que dice con ella.
        return d.visible and con_fuente(self._b, r, lambda e: e["id"] in evidencias_para(self._b, r, self._ctx) if r.get("aportes") else self._ve(
            M.EVIDENCIA, e["id"]), revelado=d.revelada_desde_sesion is not None)

    def _apoyos_vistos(self, r: Registro) -> list[Apoyo]:
        """De lo que sostiene una pieza, lo que ve. Lo dice el escritor, también de lo que solo lleva citas."""
        return apoyos_vistos(self._b, r, self._llega, lambda i: self._ve(M.EVIDENCIA, i))

    def con_que_lee(self, claim_id: str) -> frozenset[str]:
        """Los apoyos que lee de esa afirmación. Ninguno, si no se le enseña o se le dice con lo que se le reveló."""
        a = self._cruda(claim_id)
        return a.dicha_con if a is not None else frozenset()

    def _sus_apoyos_vistos(self, r: Registro) -> list[Registro]:
        """De una afirmación, los registros de los que ve."""
        vistos = {a.registro for a in self._apoyos_vistos(r)}
        return [a for a in self._apoyos(r) if a["id"] in vistos]

    def nivel_visto(self, etiqueta: str, r: Registro) -> str:
        """El que tiene para quien mira: el de la pieza puede ser el de una fuente que no ve. Si solo se la revelaron, el de la pieza."""
        return ((con_el_nivel_de(r, self._apoyos_vistos(r)) if etiqueta in M.CON_APOYOS else None) or r)["nivel"]

    def dirige(self, ambito_id: str) -> bool:
        return self._dirige(ambito_id)

    def _dirige(self, ambito_id: str) -> bool:
        """¿Dirige este ámbito, en su propia perspectiva? Con un personaje activo, nunca (A3)."""
        return self._tiene(Permiso.dirigir, ambito_id)

    def _concesion(self, etiqueta: str, r: Registro) -> DecisionVisibilidad | None:
        """Si lo ve y además se le ha concedido, con la sesión. No basta el motivo: quien dirige lo ve ya por su nivel. Se pregunta a la
        regla única por lo mismo en un nivel que solo abre una concesión."""
        d = self._decidir(etiqueta, r)
        if not d.visible or d.motivo == "concesion":
            return d if d.visible else None
        e = estado_de(self._b, r)
        if not e.concesiones:
            return None
        d = decidir_visibilidad(e.model_copy(update={"nivel": NivelVisibilidad.usuario}), self._ctx)
        return d if d.visible else None

    def _por_concesion(self, etiqueta: str, r: Registro) -> bool:
        return self._concesion(etiqueta, r) is not None

    # ------------------------------------------------------------- sesiones
    def _en_tope(self, ambito_id: str, orden: int) -> bool:
        """Una sesión posterior al tope del lector no se nombra ni se usa para situar nada."""
        if ambito_id not in self._cadena:
            return False
        tope = self._ctx.tope_efectivo(ambito_id)
        if tope.estado == "valor":
            return orden <= tope.valor                # type: ignore[operator]
        return self._dirige(ambito_id) and orden <= self._ctx.sesion_pedida.get(ambito_id, orden)

    def _ve_sesion(self, r: Registro) -> bool:
        """Además del tope: compartida, suya o dirigida por él. El título de una sesión ajena ya cuenta algo."""
        s = Sesion.model_validate_json(r["contenido"])
        return self._en_tope(s.ambito_id, s.orden) and (
            self._dirige(s.ambito_id) or s.compartida or self._ctx.personaje_activo_id in s.participantes_autorizados)

    def _de_sesion(self, ambito_id: str, orden: int | None) -> tuple[int | None, str | None]:
        """(número, título) de una sesión, para decir cuándo fue algo. El número, solo a quien la dirige: por los que faltan sabría cualquiera
        cuántas no ve. El título, a quien ve la sesión."""
        r = self._b.nodo(M.SESION, sesion_id(self._b.vault_id, ambito_id, orden)) if orden is not None else None
        return orden if self._dirige(ambito_id) else None, r["titulo"] if r is not None and self._ve_sesion(r) else None

    def _revelada_en(self, r: Registro, orden: int | None) -> tuple[int | None, str | None]:
        """La sesión desde la que se le concedió lo que ve: su número se cuenta en el ámbito de la concesión, no en el del elemento."""
        suyos = {c.ambito_id for c in estado_de(self._b, r).concesiones if c.desde_sesion_orden == orden and c.ambito_id in self._cadena and self._vale(c)}
        cuando = [self._de_sesion(a, orden) for a in sorted(suyos, key=self._cadena.index)]
        return next((x for x in cuando if x != (None, None)), (None, None))

    def _sesiones_en_tope(self, contenido: Any) -> bool:
        """Toda sesión citada dentro de un tiempo está registrada y no es posterior al tope."""
        if isinstance(contenido, dict):
            i = contenido.get("session_id")
            if i is not None:
                r = self._b.nodo(M.SESION, i)
                if r is None or not self._en_tope(r["ambito_id"], r["orden"]):
                    return False
            return all(self._sesiones_en_tope(v) for v in contenido.values())
        return all(self._sesiones_en_tope(v) for v in contenido) if isinstance(contenido, list) else True

    @cached_property
    def sesiones(self) -> list[SesionView]:
        res = []
        for r in sorted(self._b.todos(M.SESION), key=lambda r: r["orden"]):
            if self._ve_sesion(r):
                s = Sesion.model_validate_json(r["contenido"])
                quienes = sorted((self.entidades[i].label, i) for i in s.participantes_autorizados if i in self.entidades)
                dirige = self._dirige(s.ambito_id)
                v = SesionView(session_id=s.session_id, ambito_id=s.ambito_id, orden=s.orden if dirige else None, titulo=s.titulo,
                               fecha_juego=s.fecha_juego, compartida=s.compartida if dirige else None,
                               participantes=[n for n, _ in quienes] if dirige else None,
                               participantes_ids=[i for _, i in quienes] if dirige else None)
                # De lo que ve, sin nombres (cambian sin que cambie la sesión). Si participa alguien que no ve, no se nota.
                res.append(v if not dirige else v.model_copy(update={"version": M.huella(
                    "sesion", s.session_id, s.titulo, str(s.fecha_juego), str(s.compartida), *sorted(i for _, i in quienes))}))
        return sorted(res, key=lambda s: self._cadena.index(s.ambito_id))

    # ------------------------------------------------------------- entidades
    def _nombres(self, entidad_id: str) -> list[Registro]:
        """Nombres visibles, el preferido entre ellos primero. Uno que consta en citas exige ver alguna (§5.8.2)."""
        if entidad_id not in self._de_entidad:
            self._de_entidad[entidad_id] = [
                r for r in nombres_para(self._b, entidad_id, self._ctx)
                if r["evidencias"] or not self._b.nodo(M.NOMBRE, r["id"]).get("evidencias") or self._por_concesion(M.NOMBRE, r)]
        return self._de_entidad[entidad_id]

    def _los_suyos(self, r: Registro) -> list[Registro]:
        """Los nombres que ve de esa entidad. Los de una absorbida cuelgan de la que queda, y siguen diciendo de quién eran."""
        queda = r
        while queda["estado"] == "fusionada":
            queda = self._b.nodo(M.ENTIDAD, queda["fusionada_en"])
        rs = self._nombres(queda["id"])
        return rs if queda is r else [n for n in rs if n["elemento_clave"].split("|")[1] == r["id"]]

    def _descripcion(self, entidad_id: str) -> str | None:
        """La primera de las que ve. Es un texto sintetizado: exige ver TODO lo que resume alguna de las fuentes que lo dan (§5.8.7)."""
        return next((r["texto"] for r in descripciones_para(self._b, entidad_id, self._ctx)), None)

    @cached_property
    def entidades(self) -> dict[str, EntidadVisible]:
        res = {}
        for r in self._b.todos(M.ENTIDAD):
            if r["estado"] != "vigente" or not self._ve(M.ENTIDAD, r["id"]):
                continue
            nombres = self._nombres(r["id"])
            if not nombres:
                continue
            vistos, aliases = {nombres[0]["texto"]}, []
            for n in nombres[1:]:
                if n["texto"] not in vistos:
                    vistos.add(n["texto"])
                    aliases.append(AliasView(text=n["texto"], kind=AliasKind(n["clase"])))
            res[r["id"]] = EntidadVisible(
                r["id"], r["ambito_id"], nombres[0]["texto"], tipo_visible(r, lambda i: self._ve(M.EVIDENCIA, i)),
                bool(r.get("es_evento")), tuple(sorted(aliases, key=lambda a: (a.text, a.kind.value))),
                self._descripcion(r["id"]))
        return res

    def _alcanza_entidad(self, i: str) -> bool:
        """La ve, aunque no vea ningún nombre suyo: lo que dicen de ella SUS fuentes se muestra con la cita."""
        r = self._b.nodo(M.ENTIDAD, i)
        return r is not None and r["estado"] == "vigente" and self._ve(M.ENTIDAD, i)

    def _sin_opacos(self, base: str) -> Callable[[str], str]:
        """Cambia el id de cada entidad sin nombre a la vista por uno que solo vale dentro de `base` (algo que sí ve):
        ni lleva a ninguna ficha ni permite atar entre sí lo que se dice de ella en sitios distintos."""
        puestos: dict[str, str] = {}

        def cambio(i: str) -> str:
            if i in self.entidades:
                return i
            return puestos.setdefault(i, derive_id("ent", self._b.vault_id, "sin-nombre", base, str(len(puestos))))
        return cambio

    # ------------------------------------------------------------- citas y afirmaciones
    @staticmethod
    def _titulo(d: Registro) -> str:
        return d.get("titulo") or (d.get("ruta") or "").rsplit("/", 1)[-1] or "Documento sin título"

    @cached_property
    def citadas(self) -> dict[str, tuple[str | None, EvidenceView]]:
        """Las citas de lo que ve, con su documento, en el orden en que se leen. Si no ve el documento, None, y al final por lo que dicen."""
        citas = {e.evidence_id: e for x in [*(a.vista for a in self.afirmaciones.values()), *self.eventos.values(), *self.equivalencias.values()]
                 for e in x.evidences}
        def orden(i: str) -> tuple:
            r, de = self._b.nodo(M.EVIDENCIA, i), self.documento_de(i)
            return (0, de, r["inicio"], i) if de is not None else (1, r["cita"], i)
        return {i: (self.documento_de(i), citas[i]) for i in sorted(citas, key=orden)}

    @cached_property
    def documentos(self) -> set[str]:
        """Documentos de las citas que este lector puede leer."""
        return {d for d, _ in self.citadas.values() if d is not None}

    def _version(self, e: Registro) -> int:
        """Para poner antes la cita de la versión más reciente. Si no ve su fragmento (se le reveló ella), no cuenta."""
        return -(self._b.nodo(M.FRAGMENTO, e["chunk_id"]).get("revision_documento") or 0) if self._ve(M.FRAGMENTO, e["chunk_id"]) else 0

    def _citas(self, ids: Iterable[str]) -> list[EvidenceView]:
        """Una frase que consta en varias versiones del documento sale una vez: la más reciente de las que ve. Si no ve su documento, la cita va
        sin nada de él, al final y ordenada por lo que dice; y la misma frase, una sola vez, y ninguna si ya sale con un documento que ve: que
        salieran dos diría que las dicen dos."""
        def reciente(i: str) -> tuple:
            e = self._b.nodo(M.EVIDENCIA, i)
            return (0, self._version(e), e["inicio"], i) if self.documento_de(i) is not None else (1, i)
        res, dichas, con_el_suyo = [], set(), set()          # estos van antes
        for i in sorted(ids, key=reciente):
            e, de = self._b.nodo(M.EVIDENCIA, i), self.documento_de(i)
            if (de, e["cita"]) in dichas or (de is None and e["cita"] in con_el_suyo):
                continue
            dichas.add((de, e["cita"]))
            if de is None:
                res.append(((1, e["cita"], i), EvidenceView(evidence_id=i, document_title="", vault_path="", quote=e["cita"], char_start=0,
                                                            char_end=len(e["cita"]))))
                continue
            con_el_suyo.add(e["cita"])
            d = self._b.nodo(M.DOCUMENTO, de)
            # La posición mide lo que hay antes, también lo oculto: fuera de quien lo ve todo, se da dentro de la propia cita.
            ini, fin = (e["inicio"], e["fin"]) if self._mide(e["ambito_id"]) else (0, len(e["cita"]))
            res.append(((0, d.get("ruta") or "", e["inicio"], i), EvidenceView(
                evidence_id=i, document_title=self._titulo(d), vault_path=d.get("ruta") or "", page=e.get("pagina"), quote=e["cita"],
                char_start=ini, char_end=fin)))
        return [v for _, v in sorted(res, key=lambda x: x[0])]

    def _mide(self, ambito_id: str) -> bool:
        """Clasifica en ese ámbito y ve hasta lo que está sin clasificar."""
        if ambito_id not in self._miden:
            self._miden[ambito_id] = self.sin_clasificar_visible(self._b.vault_id, ambito_id)
        return self._miden[ambito_id]

    def _apoyos(self, r: Registro) -> list[Registro]:
        campo = "afirmacion_origen_id" if r["estado"] == "unida" else "afirmacion_id"
        return self._b.buscar(M.APOYO, campo, [r["id"]])

    def _referido_visible(self, i: str) -> bool:
        return self._cruda(i) is not None if prefijo_de(i) == "clm" else self._alcanza_entidad(i)

    def _cruda(self, ident: str) -> _Afirmacion | None:
        """¿Se puede mostrar? Con las citas que ve este lector."""
        if ident not in self._crudas:
            self._crudas[ident] = None                # referencia circular: no se muestra
            self._crudas[ident] = self._calcular(ident)
        return self._crudas[ident]

    def _calcular(self, ident: str) -> _Afirmacion | None:
        r = self._b.nodo(M.AFIRMACION, ident)
        d = ver_afirmacion(self._b, ident, self._ctx)
        if not d.visible or not all(self._referido_visible(i) for i in r["referidos"]):
            return None
        vistos = self._apoyos_vistos(r)
        enteros = {a.registro for a in vistos}
        apoyos = sorted((a for a in self._apoyos(r) if a["id"] in enteros and a["evidencia_id"] in d.evidencias_visibles), key=orden_apoyo)
        if not apoyos and not self._por_concesion(M.AFIRMACION, r):
            return None
        # Con qué palabras se dice lo decide el escritor; consta desde la primera fuente que lee. Sin palabras, no se enseña nada de ella.
        crudo = texto_para(self._b, ident, self._ctx)
        if crudo is None:
            return None
        c = self._b.claim(crudo)
        if not apoyos and any(i not in self.entidades for i in (c.subject_id, c.object_entity_id) if i):
            return None                               # ni nombre ni cita: no hay con qué decirla
        if not self._sesiones_en_tope(c.model_dump(mode="json")):
            return None
        aceptada, desde = (r["decidida_por"], r["auto_aceptada"]), r["registrado_en"]
        if apoyos:
            suya = next((a for a in apoyos if con_su_id(a["contenido"], r["id"]) == crudo), apoyos[0])
            decision, desde = json.loads(suya["afirmacion_lote"])["decision"], apoyos[0]["registrado_en"]
            aceptada = decision["decided_by"], decision["auto_accepted"]
        return _Afirmacion(d, c, desde, aceptada, apoyos, frozenset(a["id"] for a in apoyos), any(i not in self.entidades for i in _ENTIDAD.findall(crudo)))

    def contenido(self, claim_id: str) -> dict[str, Any] | None:
        """Lo que dice una afirmación, con las palabras con que la lee."""
        a = self._cruda(claim_id)
        return a.contenido.model_dump(mode="json") if a is not None else None

    def _corregida(self, r: Registro, a: _Afirmacion) -> bool:
        """¿Son de una persona las palabras que lee? Que la pieza conste corregida puede ser por una fuente que no ve. Si la edición hizo que el
        hecho fuera otro también le llega, sin marca, a quien no lee ninguna de las editadas: solo lo sabe si ve esa orden."""
        if any(self._b.nodo(M.APOYO, i).get("editado") for i in a.dicha_con):
            return True
        ordenes = [x.registro for x in self._correcciones.values()] if r.get("corregida") else []
        return any(o["op"] == CorrectionOp.editar.value and o["estado"] == "vigente" and any(
            (e, i) == (M.AFIRMACION, r["id"]) and "clave_logica" in props and props["clave_logica"][0] != props["clave_logica"][1]
            for e, i, props in json.loads(o["cambios"])["cambios"]) for o in ordenes)

    def _estado(self, r: Registro) -> PublishedState:
        return PublishedState(estado_para(_ComoVigente(self._b), r["id"], self._ctx))

    def _afirmacion(self, r: Registro, a: _Afirmacion) -> AfirmacionVisible:
        c, citas = a.contenido, [x["evidencia_id"] for x in a.apoyos]
        concedida = self._concesion(M.AFIRMACION, r)
        numero, titulo = self._revelada_en(r, concedida.revelada_desde_sesion) if concedida else (None, None)
        nombre = {i: self.entidades[i].label for i in r["referidos"] if i in self.entidades}
        valor = c.object_value
        at = c.attribution
        vista = ClaimView(
            claim_id=r["id"], subject_id=c.subject_id, subject_label=nombre.get(c.subject_id, textos.SIN_NOMBRE), predicate=c.predicate,
            object_entity_id=c.object_entity_id, object_value=valor,
            object_label=nombre.get(c.object_entity_id, textos.SIN_NOMBRE) if c.object_entity_id else (valor.text_es or valor.original_text),
            polarity=c.polarity, modality=c.modality,
            attribution=AtribucionView(kind=at.kind, speaker_entity_id=at.speaker_entity_id if at.speaker_entity_id in self.entidades else None, verb_es=at.verb_es,
                                       stance=at.stance) if at else None,
            valid_time=c.valid_time, vigencia=c.vigencia, qualifiers=c.qualifiers, evidences=self._citas(citas),
            decided_by=a.aceptada[0], auto_accepted=a.aceptada[1], corrected=self._corregida(r, a),
            state=self._estado(r), ambito_id=r["ambito_id"], registrado_en=a.registrado_en,
            revelada_desde_sesion=numero, fuente_revelacion_es=textos.revelado(numero, titulo) if concedida else None,
            nivel_visibilidad=NivelVisibilidad(self.nivel_visto(M.AFIRMACION, r)) if self._dirige(r["ambito_id"]) else None)
        anonima = any(i not in nombre for i in (c.subject_id, c.object_entity_id) if i)
        frase = textos.cita(vista.evidences[0].quote) if anonima else textos.frase(vista, nombre.get(at.speaker_entity_id) if at else None)
        if a.con_opacos:
            vista = ClaimView.model_validate(_cambiar_ids(vista.model_dump(mode="json"), self._sin_opacos(r["id"])))
        origen = set()
        for i in citas:
            f = self._b.nodo(M.FRAGMENTO, self._b.nodo(M.EVIDENCIA, i)["chunk_id"])
            s = self._b.nodo(M.SESION, f.get("session_id")) if f is not None and self._ve(M.FRAGMENTO, f["id"]) else None
            if s is not None and self._ve_sesion(s):
                origen.add((s["ambito_id"], s["orden"]))
        return AfirmacionVisible(vista, frase, c.symmetric, tuple(sorted(origen)))

    def canonica(self, ident: str) -> str | None:
        """La afirmación con la que se muestra `ident`: la que la absorbió, si también la ve."""
        actual, visible = ident, ident if self._cruda(ident) is not None else None
        if visible is None:
            return None
        while (r := self._b.nodo(M.AFIRMACION, actual)) is not None and r["estado"] == "unida":
            actual = r["unida_a"]
            if self._b.nodo(M.AFIRMACION, actual) is not None and self._cruda(actual) is not None:
                visible = actual
        return visible

    @cached_property
    def afirmaciones(self) -> dict[str, AfirmacionVisible]:
        res = {}
        for r in self._b.todos(M.AFIRMACION):
            a = self._cruda(r["id"])
            if a is not None and self.canonica(r["id"]) == r["id"]:
                res[r["id"]] = self._afirmacion(r, a)
        return res

    # ------------------------------------------------------------- eventos y referencias cruzadas
    def _con_cita(self, etiqueta: str, r: Registro) -> list[str] | None:
        """Citas legibles; None si no se puede mostrar (ni cita ni concesión)."""
        citas = [*dict.fromkeys(i for a in self._apoyos_vistos(r) for i in a.citas)]
        return citas if self._ve(etiqueta, r["id"]) and (citas or self._por_concesion(etiqueta, r)) else None

    def muestra(self, etiqueta: str, r: Registro) -> bool:
        """¿Sale en lo que lee? No basta alcanzarlo por su nivel: sin ninguna cita a la vista, solo sale lo que se le concedió."""
        if etiqueta == M.AFIRMACION:
            return self._cruda(r["id"]) is not None
        if etiqueta == M.EVENTO:
            return self._con_cita(etiqueta, r) is not None
        if etiqueta == M.NOMBRE:
            return any(n["id"] == r["id"] for n in self._nombres(r["titular_id"]))
        return self._ve(etiqueta, r["id"])

    def _datos_evento(self, de: Iterable[str] | None = None) -> dict[str, list[_DatoEvento]]:
        """Por evento, lo que ve de él: el propio registro y los de sus lugares y sus fechas. `de`: solo de esas entidades."""
        res: dict[str, list[_DatoEvento]] = {}
        for entidad in sorted({r["entidad_id"] for r in self._b.todos(M.EVENTO)} if de is None else set(de)):
            if not self._alcanza_entidad(entidad):
                continue
            for r in eventos_para(self._b, entidad, self._ctx):
                citas = self._con_cita(M.EVENTO, r)
                tiempo = json.loads(r["tiempo"]) if r.get("tiempo") else None
                if citas is not None and all(self._referido_visible(i) for i in r["referidos"]) and self._sesiones_en_tope(tiempo):
                    res.setdefault(r.get("detalle_de") or r["id"], []).append((r, citas, tiempo))
        return res

    def _dato(self, ident: str) -> _DatoEvento | None:
        """Un registro de un evento, si se le enseña."""
        r = self._b.nodo(M.EVENTO, ident)
        return next((d for ds in self._datos_evento([r["entidad_id"]]).values() for d in ds if d[0]["id"] == ident), None) if r is not None else None

    @staticmethod
    def _por_valor(datos: Iterable[_DatoEvento], valor: Callable[[_DatoEvento], str | None]) -> list[list[_DatoEvento]]:
        """Juntos los que dicen lo mismo, por lo que dicen: nunca por cuál llegó antes."""
        res: dict[str, list[_DatoEvento]] = {}
        for d in datos:
            if (v := valor(d)) is not None:
                res.setdefault(v, []).append(d)
        return [res[v] for v in sorted(res)]

    def _de_donde(self, datos: Collection[_DatoEvento], nombrado: bool) -> dict[str, Any]:
        """Sus citas y, si puede clasificarlos, sus registros. De un evento sin nombre a la vista no: su id lo haría reconocible en otro sitio."""
        return {"evidences": self._citas({i for _, suyas, _ in datos for i in suyas}), "piezas": [
            PiezaEventoView(elemento=ref_de(r), ambito_id=r["ambito_id"]) for r, _, _ in sorted(datos, key=lambda d: d[0]["id"])
            if nombrado and self._tiene(Permiso.clasificar, r["ambito_id"])]}

    def _lugares(self, datos: Iterable[_DatoEvento], nombrado: bool) -> list[LugarEventoView]:
        """Cada lugar distinto que dicen, con las citas de las fuentes que lo dicen y ninguna más."""
        res = []
        for ds in self._por_valor(datos, lambda d: d[0].get("lugar_id")):
            sitio = self.entidades.get(ds[0][0]["lugar_id"])
            res.append(LugarEventoView(lugar_id=sitio.entity_id if sitio else None, lugar=sitio.label if sitio else textos.SIN_NOMBRE,
                                       **self._de_donde(ds, nombrado)))
        return sorted(res, key=lambda x: (normalizar_texto(x.lugar), x.lugar))

    def _fechas(self, datos: Iterable[_DatoEvento], nombrado: bool, cambio: Callable[[str], str]) -> list[FechaEventoView]:
        """Lo mismo con las fechas. Una misma dicha con otras palabras es la misma. En el orden de la cronología."""
        def valor(d: _DatoEvento) -> str | None:
            return json.dumps({k: v for k, v in d[2].items() if k != "original_text"}, sort_keys=True) if d[2] else None
        res = [FechaEventoView(tiempo=TemporalValue.model_validate(_cambiar_ids(min(ds, key=lambda d: d[0]["id"])[2], cambio)),
                               **self._de_donde(ds, nombrado)) for ds in self._por_valor(datos, valor)]
        return sorted(res, key=lambda x: clave_tiempo(x.tiempo))

    @cached_property
    def eventos(self) -> dict[str, EventoView]:
        res = {}
        for ident, datos in self._datos_evento().items():
            datos.sort(key=lambda d: (d[0]["id"] != ident, d[0]["id"]))
            quienes = {}
            for p in participantes_para(self._b, ident, self._ctx):
                claim = self.canonica(p["afirmacion_id"])
                if claim is not None and self._alcanza_entidad(p["entidad_id"]):
                    quien = self.entidades.get(p["entidad_id"])
                    quienes[(p["entidad_id"], p["rol_codigo"], claim)] = ParticipanteView(
                        entity_id=quien.entity_id if quien else None, label=quien.label if quien else textos.SIN_NOMBRE,
                        rol=Etiqueta(code=p["rol_codigo"], label_es=p["rol_es"]), claim_id=claim)
            primero, citas = datos[0][0], self._citas({i for _, suyas, _ in datos for i in suyas})
            suyo = self.entidades.get(primero["entidad_id"])
            if suyo is None and not citas:
                continue
            visto = ident if suyo else derive_id("ent", self._b.vault_id, "sin-nombre", "evento", citas[0].evidence_id, str(len(res)))
            self._id_evento[ident] = visto
            res[visto] = EventoView(
                event_id=visto, ambito_id=primero["ambito_id"], label=suyo.label if suyo else textos.cita(citas[0].quote),
                lugares=self._lugares(datos, suyo is not None), fechas=self._fechas(datos, suyo is not None, self._sin_opacos(visto)),
                evidences=citas,
                participantes=sorted(quienes.values(), key=lambda p: (p.label, p.rol.code, p.claim_id)))
        return res

    def evento_de(self, ident: str) -> EventoView | None:
        """El evento publicado como `ident`, si lo ve."""
        eventos = self.eventos                        # primero: al calcularlos se llena `_id_evento`
        return eventos.get(self._id_evento.get(ident, ""))

    def evento_del_dato(self, ident: str) -> EventoView | None:
        """El evento del que ese registro da el lugar o la fecha, si se le enseña."""
        r = self._b.nodo(M.EVENTO, ident)
        return self.evento_de(r["detalle_de"]) if r is not None and r.get("detalle_de") and self._dato(ident) is not None else None

    @cached_property
    def equivalencias(self) -> dict[str, EquivalenciaView]:
        """Las que ve por alguno de sus apoyos, con las citas de esos y de ninguno más. Si la puso una persona, puede no tener."""
        res = {}
        for r in self._b.todos(M.EQUIVALENCIA):
            if self._ve(M.EQUIVALENCIA, r["id"]) and all(i in self.entidades for i in r["entidades"]):
                res[r["id"]] = EquivalenciaView(equivalencia_id=r["id"], entidades=r["entidades"],
                                                nombres=[self.entidades[i].label for i in r["entidades"]],
                                                evidences=self._citas(evidencias_para(self._b, r, self._ctx)))
        return res

    @cached_property
    def contradicciones(self) -> list[ContradiccionView]:
        """Solo si se ven TODAS sus afirmaciones y alguna cita de su fuente. La nota es de la primera fuente que la
        señaló, que puede no ser la que ve: solo se muestra a quien ve todo lo que depende de permisos."""
        res = []
        for x in self._b.todos(M.CONTRADICCION):
            r = next((r for r in contradicciones_para(self._b, x["afirmaciones"][0], self._ctx) if r["id"] == x["id"]), None)
            if r is None:
                continue
            ids = [self.canonica(i) for i in r["afirmaciones"]]
            if all(i is not None for i in ids) and len(set(ids)) > 1:
                nota = r.get("nota_es") if self.sin_clasificar_visible(self._b.vault_id, r["ambito_id"]) else None
                res.append(ContradiccionView(contradiccion_id=r["id"], clase=r["clase"], nota_es=nota, claim_ids=sorted(set(ids))))
        return res

    # ------------------------------------------------------------- revelaciones
    def _con_ficha(self, entidad_id: str) -> bool:
        """Lo mismo que estar en `entidades`, sin calcularlas todas."""
        return self._alcanza_entidad(entidad_id) and bool(self._nombres(entidad_id))

    def _hay_evento(self, ident: str) -> bool:
        """Lo mismo que `evento_de`, sin calcularlos todos."""
        r = self._b.nodo(M.EVENTO, ident)
        if r is None or r.get("detalle_de"):
            return False
        datos = sorted(self._datos_evento([r["entidad_id"]]).get(ident, []), key=lambda d: (d[0]["id"] != ident, d[0]["id"]))
        return bool(datos) and (any(citas for _, citas, _ in datos) or self._con_ficha(datos[0][0]["entidad_id"]))

    def _se_muestra(self, e: ElementoRef) -> bool:
        """Lo mismo que tener `_texto_elemento`, mirando solo ese elemento."""
        if e.tipo in (T.entidad, T.nombre, T.alias, T.descripcion):
            if not self._con_ficha(e.id):
                return False
            if e.tipo == T.entidad:
                return True
            if e.tipo == T.descripcion:
                return any(self._ve(M.DESCRIPCION, r["id"]) for r in self._b.buscar(M.DESCRIPCION, "elemento_clave", [clave_elemento(e)]))
            return any(r["elemento_clave"] == clave_elemento(e) for r in self._nombres(e.id))
        if e.tipo == T.afirmacion:
            return self.canonica(e.id) is not None
        if e.tipo == T.evento:
            if not self._ve(M.EVENTO, e.id):
                return False
            base = self._b.nodo(M.EVENTO, e.id).get("detalle_de")
            return self._hay_evento(base or e.id) and (not base or self._dato(e.id) is not None)
        if e.tipo == T.equivalencia_identidad:
            r = self._b.nodo(M.EQUIVALENCIA, e.id)
            return self._ve(M.EQUIVALENCIA, e.id) and all(self._con_ficha(i) for i in r["entidades"])
        return e.tipo in (T.documento, T.fragmento, T.evidencia) and self._ve(ETIQUETA_DE[e.tipo], e.id)

    def _texto_elemento(self, e: ElementoRef) -> str | None:
        """Texto de un elemento que este lector puede ver, o None."""
        if e.tipo == T.entidad:
            x = self.entidades.get(e.id)
            return x.label if x else None
        if e.tipo in (T.nombre, T.alias):
            if e.id not in self.entidades:
                return None
            return next((r["texto"] for r in self._nombres(e.id) if r["elemento_clave"] == clave_elemento(e)), None)
        if e.tipo == T.afirmacion:
            i = self.canonica(e.id)
            return self.afirmaciones[i].frase if i else None
        if e.tipo == T.evento:
            if not self._ve(M.EVENTO, e.id):
                return None
            if not self._b.nodo(M.EVENTO, e.id).get("detalle_de"):
                return v.label if (v := self.evento_de(e.id)) else None
            v, d = self.evento_del_dato(e.id), self._dato(e.id)
            return textos.dato_de_evento(v.label, self._valor(d), bool(d[0].get("lugar_id"))) if v and d else None
        if e.tipo == T.equivalencia_identidad:
            q = self.equivalencias.get(e.id)
            return textos.misma_identidad(q.nombres) if q else None
        if e.tipo == T.evidencia:
            return f"«{self._b.nodo(M.EVIDENCIA, e.id)['cita']}»" if self._ve(M.EVIDENCIA, e.id) else None
        if e.tipo in (T.documento, T.fragmento):
            r = self._b.nodo(ETIQUETA_DE[e.tipo], e.id)
            if not self._ve(ETIQUETA_DE[e.tipo], e.id):
                return None
            return self._titulo(r) if e.tipo == T.documento else "Fragmento de un documento"
        if e.tipo == T.descripcion and e.id in self.entidades:
            ve = any(self._ve(M.DESCRIPCION, r["id"]) for r in self._b.buscar(M.DESCRIPCION, "elemento_clave", [clave_elemento(e)]))
            return f"Descripción de {self.entidades[e.id].label}" if ve else None
        return None

    def _elementos(self, refs: Iterable[ElementoRef]) -> list[ElementoVisible]:
        vistos = [ElementoVisible(elemento=e, texto_es=t) for e in refs if (t := self._texto_elemento(e)) is not None]
        return sorted(vistos, key=lambda v: (v.elemento.tipo.value, v.texto_es, clave_elemento(v.elemento)))

    def _una_vez(self, vistos: list[ElementoVisible]) -> list[ElementoVisible]:
        """Como en `_citas`: de las citas de las que no ve el documento, la misma frase no sale dos veces."""
        de = {v.elemento.id: self.documento_de(v.elemento.id) for v in vistos if v.elemento.tipo == T.evidencia}
        dichas, fuera = {v.texto_es for v in vistos if de.get(v.elemento.id) is not None}, set()
        for v in vistos:
            if v.elemento.tipo == T.evidencia and de[v.elemento.id] is None:
                fuera |= {v.elemento.id} if v.texto_es in dichas else set()
                dichas.add(v.texto_es)
        return [v for v in vistos if v.elemento.tipo != T.evidencia or v.elemento.id not in fuera]

    def _vale(self, c: Concesion) -> bool:
        """¿Vale esta concesión para el lector (perspectiva, ámbito y tope)? Se pregunta a la regla única con
        un elemento que solo se abre por concesión, en el ámbito de la concesión."""
        ambito = ambito_ref(self._b, c.ambito_id)
        eje = c.ambito_id if self._b.buscar(M.SESION, "ambito_id", [c.ambito_id]) else None
        return decidir_visibilidad(EstadoElemento(
            elemento=c.elemento, vault_id=c.vault_id, ambito_id=c.ambito_id, nivel_ambito=ambito.nivel if ambito else None,
            nivel=NivelVisibilidad.usuario, concesiones=[c], eje_sesiones=eje), self._ctx).visible

    def _la_abre_aun(self, c: Concesion) -> bool:
        """¿Sigue abriéndole algo, o lo cerró después una persona?"""
        return any(x.concesion_id == c.concesion_id for r in registros_de(self._b, c.elemento)
                   for x in concesiones_que_valen(self._b, r, de={c.beneficiario.id}))

    def _destinatario(self, tipo: str, ident: str | None) -> str | None:
        if tipo == TipoDestinatario.participantes_sesion.value:
            return "Participantes de la sesión"
        if tipo == TipoDestinatario.usuario.value:
            return "Una persona"
        if tipo == TipoDestinatario.grupo.value:
            g = self._b.nodo(M.GRUPO, ident)
            return f"Grupo {g['nombre']}" if g is not None and self._dirige(g["ambito_id"]) else None
        return self.entidades[ident].label if ident in self.entidades else None

    @property
    def revelaciones(self) -> list[RevelacionView]:
        return [v for _, v in self.reveladas]

    def _sin_palabras(self, r: Registro, suyas: Iterable[Registro], elementos: list[ElementoVisible]) -> list[ElementoVisible]:
        """Los hechos de esa revelación de los que no consta con qué palabras se contaron: a quien no vea su fuente no se le enseñan.
        Es del historial: si además se cerró algo, tampoco se dice."""
        mudas = [c for c in suyas if not (c.get("palabras") or c.get(CALLADAS))] if r["estado"] == EstadoRevelacion.vigente.value else []
        claves = {clave_elemento(c.elemento) for c in efectivas(self._b, mudas)}
        return [x for x in elementos if x.elemento.tipo == T.afirmacion and clave_elemento(x.elemento) in claves]

    def _ve_lo_revelado(self, e: ElementoRef, concesiones: Iterable[Registro]) -> bool:
        """El mismo nombre puede constar dos veces: si se reveló uno que no ve, ver el otro no le da a conocer la revelación."""
        suyas = [c for c in concesiones if c["elemento_clave"] == clave_elemento(e)]
        return all(c.get("registros") is None for c in suyas) or any(
            la_abre(c, r) and self._ve(ETIQUETA_DE[e.tipo], r["id"]) for c in suyas for r in registros_del_elemento(self._b, e))

    @cached_property
    def reveladas(self) -> list[tuple[int | None, RevelacionView]]:
        """En orden, cada una con el número de su sesión, que solo sirve para ordenar. Las de una sesión que no ve van al final y por su
        texto: en su sitio dirían entre cuáles cae.

        Quien dirige ve el historial de su ámbito, también lo que ya no lee nadie por algo que se cerró: aquí no se dice, porque lo que se cerró
        puede no verlo. Los demás, lo que se les ha revelado a ellos y aún se les abre, sin saber a quién más. De una
        revelación con elementos que el lector no ve, solo se muestran los que ve."""
        concedidos: dict[str, list[ElementoRef]] = {}
        for c in efectivas(self._b, self._b.todos(M.CONCESION)):
            if self._vale(c) and (self._dirige(c.ambito_id) or self._la_abre_aun(c)):
                concedidos.setdefault(c.revelacion_id, []).append(c.elemento)
        res = []
        for r in self._b.todos(M.REVELACION):
            v = revelacion_de(r)
            dirige = self._dirige(v.ambito_id)
            if v.revoca_a is not None or not (dirige or r["id"] in concedidos):
                continue
            if v.session_order is not None and not self._en_tope(v.ambito_id, v.session_order):
                continue
            suyas = self._b.buscar(M.CONCESION, "revelacion_id", [r["id"]])
            elementos = self._elementos(e for e in (v.elementos if dirige else concedidos[r["id"]]) if self._ve_lo_revelado(e, suyas))
            extra: dict[str, Any] = {}
            if dirige:
                quien = self._destinatario(v.destinatario.tipo.value, v.destinatario.id)
                if quien is None:
                    continue
                completa = len(elementos) == len(v.elementos)      # la nota puede nombrar lo que falta
                extra = dict(destinatario_es=quien, estado=EstadoRevelacion(r["estado"]),
                             nota_es=v.fuente.nota_es if completa else None, sin_palabras=self._sin_palabras(r, suyas, elementos))
            if elementos:
                numero, titulo = self._de_sesion(v.ambito_id, v.session_order)
                res.append((v.session_order, RevelacionView(revelacion_id=r["id"], ambito_id=v.ambito_id, sesion_orden=numero, sesion_titulo=titulo,
                                                            texto_es=textos.revelado(numero, titulo), elementos=self._una_vez(elementos), **extra)))

        def sitio(x: tuple[int | None, RevelacionView]) -> tuple[Any, ...]:
            orden, v = x
            sin_ver = v.sesion_orden is None and v.sesion_titulo is None
            return self._cadena.index(v.ambito_id), sin_ver, 0 if sin_ver else orden, [e.texto_es for e in v.elementos], v.revelacion_id
        return sorted(res, key=sitio)

    @cached_property
    def propuestas(self) -> list[PropuestaRevelacionView]:
        res = []
        for r in self._b.todos(M.PROPUESTA):
            if r["estado"] != "pendiente" or not self._dirige(r["ambito_id"]):
                continue
            refs = [ElementoRef.model_validate_json(e) for e in r["elementos"]]
            elementos = self._elementos(refs)
            quien = self._destinatario(r["destinatario_tipo"], r.get("destinatario_id")) if r["destinatario_resuelto"] \
                else "Sin identificar"
            orden = r.get("session_order")
            if len(elementos) != len(refs) or quien is None or not all(self._ve(M.EVIDENCIA, i) for i in r["evidencias"]) or (
                    orden is not None and not self._en_tope(r["ambito_id"], orden)):
                continue
            m = MotivoNoAplicada(r["motivo_no_aplicada"]) if r.get("motivo_no_aplicada") else None
            res.append(PropuestaRevelacionView(propuesta_id=r["id"], ambito_id=r["ambito_id"], sesion_orden=orden,
                                               sesion_titulo=self._de_sesion(r["ambito_id"], orden)[1],
                                               destinatario_es=quien, elementos=elementos, motivo_no_aplicada=m,
                                               motivo_es=textos.texto(m) if m else None))
        return res

    @cached_property
    def _avisados(self) -> dict[str, Registro]:
        return {a["id"]: a for a in avisos_para(self._b, self._ctx)}

    def le_sale(self, a: Registro) -> bool:
        """¿Está en su lista de trabajo? Quién lo ve lo decide `avisos_para`; además, tiene que poder mostrarse el elemento y ver todo lo
        que espera, o no sale. Mira solo lo de ese aviso: no hace falta proyectar la bóveda."""
        if a["id"] not in self._avisados:
            return False
        if a["clase"] in DE_LO_QUE_PASO:                     # pueden no estar ya publicadas: basta con que las vea
            # Lo que quedó «denegado» no lo ve nadie: que le conste lo ha dicho ya el escritor, y se enseña sin decir qué es.
            suyas = [x for x in _afectadas(a) if not (a["clase"] == CIERRE_COPIADO and _denegada(self._b.nodo(*x)))]
            return all(self._alcanza(x, None, (), {}) for x in suyas) and (a["clase"] == SIN_VERLO or all(
                self._dato(i) is not None if e == M.EVENTO else e != M.AFIRMACION or self._texto_hecho(self._b.nodo(e, i)) is not None
                for e, i in suyas))                          # de un acontecimiento, con alguna cita que lea; de un hecho, con sus palabras
        esperan, dudosas = _en_espera(self._b, a)
        if a["clase"] == POR_DECIDIR and not esperan and not dudosas:
            return False
        if a["clase"] == NO_COINCIDEN and not all(self._dato(i) is not None for i in a["registros"]):
            return False
        return self._se_muestra(ref_de(a)) and all(self._ve(M.FRAGMENTO, i) for i in esperan) and all(self._ve(M.EVIDENCIA, i) for i in dudosas)

    @cached_property
    def avisos(self) -> list[AvisoView]:
        """Los que le salen (`le_sale`), con lo que se enseña de cada uno."""
        res = []
        for a in self._avisados.values():
            e = ref_de(a)
            if a["clase"] in DE_LO_QUE_PASO:
                res += [self._aviso_de_lo_que_paso(a)] if self.le_sale(a) else []
                continue
            if a["clase"] == NO_COINCIDEN:
                res += [self._aviso_de_dos_datos(a)] if self.le_sale(a) else []
                continue
            esperan, dudosas = _en_espera(self._b, a)
            if self.le_sale(a) and (t := self._texto_elemento(e)) is not None:
                dicen = [i for i in esperan if self._b.nodo(M.FRAGMENTO, i).get("hereda_de")]
                nuevos = [i for i in esperan if i not in dicen]
                citas = self._citas(i for i in a["evidencias"] if self._ve(M.EVIDENCIA, i))
                res.append(AvisoView(aviso_id=a["id"], ambito_id=a["ambito_id"], elemento=e, texto_es=t, document_id=self._documento_del_aviso(e),
                                     nivel_publicado=a["nivel_publicado"], nivel_fuente=a["nivel_fuente"],
                                     clase=a["clase"], evidences=citas,
                                     documentos={c.evidence_id: d for c in citas if (d := self.documento_de(c.evidence_id)) is not None},
                                     elementos=[ElementoRef(tipo=T.fragmento, id=i) for i in nuevos],
                                     uno_a_uno=[*(ElementoRef(tipo=T.fragmento, id=i) for i in dicen),
                                                *(ElementoRef(tipo=T.evidencia, id=i) for i in dudosas)],
                                     ocultacion_es=self._ocultacion(e, a["ambito_id"]) if a["clase"] == "nivel" else
                                     textos.espera(nuevos, [*dicen, *dudosas]) if a["clase"] == POR_DECIDIR else None))
        return sorted(res, key=lambda v: (v.texto_es, v.aviso_id))

    def _con_sus_nombres(self, x: Clave, r: Registro) -> str:
        """Como `_texto_tocado`; una identidad, publicada o no, con los de las dos si los ve. Una entidad retirada o absorbida, con el suyo; un hecho
        retirado, con las palabras que lee de él."""
        if x[0] == M.ENTIDAD and x[1] not in self.entidades and (suyos := self._los_suyos(r)):
            return suyos[0]["texto"]
        if x[0] == M.AFIRMACION:
            t = self._texto_tocado(x, r, {})
            return t if t != textos.texto(T.afirmacion) else self._texto_hecho(r) or t
        con_nombre = x[0] == M.EQUIVALENCIA and self.entidades.keys() >= {*r["entidades"]}
        return textos.misma_identidad(self.pareja(r).nombres) if con_nombre else self._texto_tocado(x, r, {})

    def _texto_hecho(self, r: Registro) -> str | None:
        """Lo que dice un hecho que alcanza, esté o no publicado. None: no consta ninguna palabra que pueda leer."""
        return self._texto_elemento(ref_de(r)) if r["estado"] != "retractada" else self._sin_publicar(r)

    def _aviso_de_lo_que_paso(self, a: Registro) -> AvisoView:
        """Qué cambió una orden de alguien que no lo ve, o qué sigue cerrado por lo que se decidió de otra cosa. Solo para quien lo ve. Cuál
        fue la orden de la que le viene, solo a quien podría darla: habla de otra pieza, que quizá no vea."""
        rs = [(x, self._b.nodo(*x)) for x in _afectadas(a)]
        copia = a["clase"] == CIERRE_COPIADO
        suyas = {clave_elemento(ref_de(r)): ElementoVisible(elemento=ref_de(r), texto_es=textos.DENEGADO if copia and _denegada(r) else
                                                            self._con_sus_nombres(x, r)) for x, r in rs}
        aparte = bool(a.get("junto_a"))
        e, copiado = ref_de(a), self._copiado(a, rs[0][1]) if copia else {
            "ocultacion_es": textos.SIGUE_APARTE if aparte else textos.ORDEN_SIN_VERLO, "aparte": aparte}
        return AvisoView(aviso_id=a["id"], ambito_id=a["ambito_id"], elemento=e, texto_es=suyas[clave_elemento(e)].texto_es,
                         document_id=self._documento_del_aviso(e), nivel_publicado=a["nivel_publicado"], nivel_fuente=a["nivel_fuente"],
                         clase=a["clase"], afectados=[suyas[k] for k in sorted(suyas)], **copiado)

    def _copiado(self, a: Registro, r: Registro) -> dict[str, Any]:
        """Qué es lo que sigue cerrado o retirado, y por qué orden. De una identidad las dice `copias_de`: deshacerlas no basta."""
        tipo, retirada, suya = ref_de(r).tipo, r["estado"] not in _PUBLICADO, a.get("correccion_id")
        if tipo == T.equivalencia_identidad:
            return {"copiado_es": "identidad", "retirada": retirada, "denegada": not retirada and _denegada(r), "ocultacion_es": textos.SIGUE_COPIADO}
        que = {T.afirmacion: "hecho", T.entidad: "entidad"}.get(
            tipo, "acontecimiento" if not r.get("detalle_de") else "lugar" if r.get("lugar_id") else "fecha")
        si_retirada = textos.SIGUE_RETIRADO_SIENDO_UNO if tipo == T.afirmacion else textos.SIGUE_RETIRADA_SIENDO_UNA
        return {"copiado_es": que, "retirada": retirada, "denegada": not retirada and _denegada(r), "ordenes": [suya] if suya in self._correcciones else [],
                "ocultacion_es": si_retirada if retirada else textos.SIGUE_SIENDO_UNO}

    def tambien(self, a: Alcance, ident: str) -> list[ElementoVisible]:
        """Lo que esa orden sobre `ident` cierra de otros acontecimientos porque hoy son uno con el suyo. Cuáles, y solo los que ve quien
        ordena, lo dice el escritor. Mientras son uno se llaman igual: se distinguen por lo que dice su fuente."""
        def de(i: str) -> str:
            return self._b.nodo(M.EVENTO, i).get("detalle_de") or i
        otros = {x.id for x in a.elementos if x.etiqueta == M.EVENTO and x.cambio == "cierra" and de(x.id) != de(ident)}
        res = []
        for i in otros:
            e = ElementoRef(tipo=T.evento, id=i)
            if (i == de(i) or de(i) not in otros) and (t := self._texto_elemento(e)) is not None:     # con uno van su lugar y su fecha
                citas = self._citas(d[1]) if (d := self._dato(i)) is not None else []
                res.append(ElementoVisible(elemento=e, texto_es=f"{t} ({textos.cita(citas[0].quote)})" if citas else t))
        return sorted(res, key=lambda v: (v.texto_es, v.elemento.id))

    def _aviso_de_dos_datos(self, a: Registro) -> AvisoView:
        """Los dos lugares o las dos fechas, cada uno con sus citas. Están publicados los dos: ninguno es «el nuevo»."""
        datos: list[_DatoEvento] = [self._dato(i) for i in a["registros"]]                           # type: ignore[misc]
        v = self.evento_de(datos[0][0]["detalle_de"])
        nombrado = datos[0][0]["entidad_id"] in self.entidades
        citas = self._citas({i for _, suyas, _ in datos for i in suyas})
        return AvisoView(aviso_id=a["id"], ambito_id=a["ambito_id"], elemento=ref_de(a), texto_es=v.label,                  # type: ignore[union-attr]
                         nivel_publicado=a["nivel_publicado"], nivel_fuente=a["nivel_fuente"], clase=a["clase"], evidences=citas,
                         documentos={c.evidence_id: d for c in citas if (d := self.documento_de(c.evidence_id)) is not None},
                         lugares=self._lugares(datos, nombrado), fechas=self._fechas(datos, nombrado, self._sin_opacos(v.event_id)))   # type: ignore[union-attr]

    @cached_property
    def esperas(self) -> list[EsperaDocumentoView]:
        """Los avisos debidos a algo ocultado: el escritor lleva uno por documento. Salen de `avisos`: no cuentan nada que este
        lector no vea."""
        return [EsperaDocumentoView(document_id=a.elemento.id, ambito_id=a.ambito_id, documento_es=a.texto_es, aviso_id=a.aviso_id,
                                    texto_nuevo=a.elementos, dice_ocultado=a.uno_a_uno, aviso_es=a.ocultacion_es or "")
                for a in self.avisos if a.clase == POR_DECIDIR]

    def _valor(self, d: _DatoEvento) -> str:
        """El lugar o la fecha que da ese registro."""
        if i := d[0].get("lugar_id"):
            return self.entidades[i].label if i in self.entidades else textos.SIN_NOMBRE
        t = d[2] or {}
        return t.get("original_text") or t.get("start") or t.get("end") or "sin precisar"

    def _ocultacion(self, e: ElementoRef, ambito_id: str) -> str | None:
        rs = [r for r in registros_del_elemento(self._b, e) if r["ambito_id"] == ambito_id]
        if any(r.get("cautela_de") for r in rs):
            return textos.OCULTACION_DUDOSA
        return textos.OCULTACION_SEGUIDA if any(r.get("hereda_de") for r in rs) else None

    @cached_property
    def grupos(self) -> list[GrupoView]:
        """Solo para quien dirige. De los miembros, los que ve y desde sesiones de su tope."""
        res = []
        for g in self._b.todos(M.GRUPO):
            if not self._dirige(g["ambito_id"]):
                continue
            ms = [Membresia.model_validate_json(r["contenido"]) for r in self._b.buscar(M.MEMBRESIA, "grupo_id", [g["id"]])]
            res.append(GrupoView(grupo_id=g["id"], ambito_id=g["ambito_id"], nombre=g["nombre"], miembros=sorted((
                MiembroView(personaje_id=m.personaje_id, nombre=self.entidades[m.personaje_id].label,
                            desde_sesion_orden=m.desde_sesion_orden, hasta_sesion_orden=m.hasta_sesion_orden,
                            version=M.huella("miembro", m.membresia_id, m.estado, str(m.hasta_sesion_orden)))
                for m in ms if m.personaje_id in self.entidades and self._en_tope(m.ambito_id, m.desde_sesion_orden)),
                key=lambda x: (x.nombre, x.personaje_id, x.desde_sesion_orden))))
        return sorted(res, key=lambda v: (v.nombre, v.grupo_id))

    # ------------------------------------------------------------- documentos y órdenes
    @cached_property
    def fuentes(self) -> dict[str, DocumentoView]:
        """Documentos que ve, tengan o no citas, con los fragmentos que ve de la versión publicada."""
        res = {}
        for d in self._b.todos(M.DOCUMENTO):
            if self._ve(M.DOCUMENTO, d["id"]):
                fs = [f for f in self._b.buscar(M.FRAGMENTO, "document_id", [d["id"]])
                      if de_version(f, d["source_hash"], d["revision"]) and self._ve(M.FRAGMENTO, f["id"])]
                res[d["id"]] = DocumentoView(document_id=d["id"], ambito_id=d["ambito_id"], titulo=self._titulo(d),
                                             ruta=d.get("ruta") or "", fragmentos=len(fs),
                                             sin_clasificar=d["nivel"] == NivelVisibilidad.pendiente_clasificacion.value
                                             and self._tiene(Permiso.clasificar, d["ambito_id"]))
        return res

    def veria_documento(self, ident: str) -> bool:
        """Lo vería aunque ahora esté retirado: para decidir sobre él cuando vuelve."""
        r = self._b.nodo(M.DOCUMENTO, ident)
        return r is not None and self._decidir(M.DOCUMENTO, r).visible

    @cached_property
    def _avisos_de_piezas(self) -> tuple[set[tuple[str, str]], set[str]]:
        """De los avisos que le salen: (clave, ámbito) de los de nivel, y los fragmentos y citas que esperan."""
        return ({(clave_elemento(a.elemento), a.ambito_id) for a in self.avisos if a.clase == "nivel"},
                {e.id for a in self.avisos if a.clase == POR_DECIDIR for e in (*a.elementos, *a.uno_a_uno)})

    def por_decidir(self, etiqueta: str, r: Registro) -> bool:
        """¿Consta en un aviso que le sale, ella o la cita o el fragmento de los que sale? Si el aviso no le sale porque espera también
        algo que no ve, no se dice: una pieza «por decidir» sin su aviso delataría a la otra."""
        de_nivel, piezas = self._avisos_de_piezas
        if r["id"] in piezas or (clave_elemento(ref_de(r)), r["ambito_id"]) in de_nivel:
            return True
        if not (r.get("hereda_de") or r.get("cautela_de")):
            return False
        ids = [r["id"]] if etiqueta == M.EVIDENCIA else [a["evidencia_id"] for a in self._sus_apoyos_vistos(r)] if etiqueta == M.AFIRMACION else \
            evidencias_para(self._b, r, self._ctx)
        return any(self._ve(M.EVIDENCIA, i) and (i in piezas or self._b.nodo(M.EVIDENCIA, i)["chunk_id"] in piezas) for i in ids)

    def sin_decidir(self, e: ElementoRef) -> bool:
        """Sin filtrar, y no se enseña: si al decidir sobre ella hay que mandar la orden aunque se quede con su nivel."""
        r = self._b.nodo(ETIQUETA_DE[e.tipo], e.id)
        return r["id"] in self._esperan or bool(r.get("hereda_de") or r.get("cautela_de"))

    @cached_property
    def _esperan(self) -> set[str]:
        """Lo que espera a que alguien lo decida, sin filtrar. Puede no llevar ninguna marca de ocultación."""
        return {i for a in self._b.todos(M.AVISO) if a["estado"] == "pendiente" and a["clase"] == POR_DECIDIR
                for ids in _en_espera(self._b, a) for i in ids}

    def _pieza(self, etiqueta: str, r: Registro, ambito_id: str, otras: bool = False) -> PiezaView | None:
        e = ref_de(r)
        if not self.ve_elemento(e, ambito_id):
            return None
        return PiezaView(elemento=e, texto_es=self._texto_elemento(e), nivel=self.nivel_visto(etiqueta, r), otras_fuentes=otras,
                         por_decidir=self.por_decidir(etiqueta, r), dice_ocultado=bool(r.get("hereda_de")))

    def fragmento(self, ident: str, ambito_id: str) -> FragmentoView | None:
        """El fragmento con sus citas y las afirmaciones que se apoyan en ellas: lo que ve y puede clasificar ahí."""
        f = self._b.nodo(M.FRAGMENTO, ident)
        suyo = self._pieza(M.FRAGMENTO, f, ambito_id) if f is not None and self._ve(M.DOCUMENTO, f["document_id"]) else None
        if suyo is None:
            return None
        citas = {e["id"]: v for e in self._b.buscar(M.EVIDENCIA, "document_id", [f["document_id"]]) if e["chunk_id"] == ident
                 and (v := self._pieza(M.EVIDENCIA, e, ambito_id)) is not None}
        afirmaciones, dichas = [], {self._dicho(i) for i in citas}      # la misma frase en otra versión no es otra fuente
        frases = {frase for _, frase in dichas}
        for i in sorted({a["afirmacion_id"] for a in self._b.buscar(M.APOYO, "document_id", [f["document_id"]]) if a["evidencia_id"] in citas}):
            r = self._b.nodo(M.AFIRMACION, i)
            suyas = [a["evidencia_id"] for a in self._sus_apoyos_vistos(r)]
            if not citas.keys() & {*suyas}:                  # que esa cita la sostiene también puede estar reservado
                continue
            # Ni otra cita que dice la misma frase, si no ve de dónde es: sabría que hay otro documento.
            otras = any(self._dicho(x) not in dichas and (self.documento_de(x) is not None or self._dicho(x)[1] not in frases) for x in suyas)
            if (v := self._pieza(M.AFIRMACION, r, ambito_id, otras)) is not None:
                afirmaciones.append(v)
        return FragmentoView(fragmento=suyo, document_id=f["document_id"], ambito_id=ambito_id,
                             documento_es=self._titulo(self._b.nodo(M.DOCUMENTO, f["document_id"])), citas=list(citas.values()),
                             afirmaciones=afirmaciones)

    def donde_se_lee(self, nombre: str) -> list[Lectura]:
        """Citas, afirmaciones y descripciones que ve y en las que se lee `nombre`; las citas, de la versión más reciente a la más
        antigua. De una afirmación cuenta lo que dice cada fuente que ve: otro lector puede leer la de cualquiera de ellas."""
        def orden(e: Registro) -> tuple:
            de = self.documento_de(e["id"])
            return (0, de, self._version(e), e["inicio"], e["id"]) if de is not None else (1, e["cita"], e["id"])

        citas = [e for e in self._b.todos(M.EVIDENCIA) if textos.nombra(e["cita"], nombre) and self._ve(M.EVIDENCIA, e["id"])]
        res = [Lectura(ref_de(e), textos.cita(e["cita"]), "Cita" if (de := self.documento_de(e["id"])) is None else self._titulo(
            self._b.nodo(M.DOCUMENTO, de)), e, True) for e in sorted(citas, key=orden)]
        for r in self._b.todos(M.AFIRMACION):
            a = self._cruda(r["id"])
            if a is None or self.canonica(r["id"]) != r["id"]:
                continue
            leidos = [a.contenido.model_dump_json(), *(x["contenido"] for x in a.apoyos)]
            if any(_nombra_en(x, nombre) for x in leidos):
                res.append(Lectura(ref_de(r), self._afirmacion(r, a).frase, "Afirmación", r, self._ve(M.AFIRMACION, r["id"])))
        for r in self._b.todos(M.DESCRIPCION):
            if textos.nombra(r["texto"], nombre) and r["titular_id"] in self.entidades and self._ve(M.DESCRIPCION, r["id"]):
                res.append(Lectura(ref_de(r), r["texto"], f"Descripción de {self.entidades[r['titular_id']].label}", r,
                                   self.ve_elemento(ref_de(r), r["ambito_id"])))
        return res

    def documentos_que_nombran(self, nombre: str) -> list[tuple[str, Registro]]:
        """Documentos que ve con `nombre` en el título o en la ruta."""
        return [(self._titulo(d), d) for d in self._b.todos(M.DOCUMENTO)
                if (textos.nombra(self._titulo(d), nombre) or textos.nombra(d.get("ruta") or "", nombre)) and self._ve(M.DOCUMENTO, d["id"])]

    def _dicho(self, evidencia_id: str) -> tuple[str, str]:
        e = self._b.nodo(M.EVIDENCIA, evidencia_id)
        return e["document_id"], e["cita"]

    def fragmentos(self, documento_id: str, ambito_id: str) -> list[FragmentoView]:
        """Los de la versión publicada y la última, y los de otras que tengan algo por decidir."""
        d = self._b.nodo(M.DOCUMENTO, documento_id)
        if d is None or not self._ve(M.DOCUMENTO, documento_id):
            return []
        res = []
        for f in sorted(self._b.buscar(M.FRAGMENTO, "document_id", [documento_id]),
                        key=lambda f: (-(f.get("revision_documento") or 0), f["inicio"], f["id"])):
            v = self.fragmento(f["id"], ambito_id)
            actual = de_version(f, d["source_hash"], d["revision"]) or (
                bool(d.get("ultimo_hash")) and de_version(f, d["ultimo_hash"], d["ultima_revision"]))
            if v is not None and (actual or any(x.por_decidir or x.dice_ocultado for x in (v.fragmento, *v.citas, *v.afirmaciones))):
                res.append(v)
        return res

    def lo_de_un_documento(self, documento_id: str) -> dict[tuple[str, str], str]:
        """De lo que el escritor vuelve a mirar al abrirlo (`visto._de_que_trata`), y de lo que se apoya en él (`apoyado_en`): lo que se le
        enseña a quien mira, y cómo lo lee. Lo que no ve no consta: que cambie no se nota."""
        citas = [e for e in self._b.buscar(M.EVIDENCIA, "document_id", [documento_id]) if e["estado"] != ANULADA]
        apoyado = apoyado_en(de_lectura(self._b), documento_id, {e["id"] for e in citas})      # type: ignore[arg-type]
        res = {}
        for etiqueta, r in (*((M.FRAGMENTO, f) for f in self._b.buscar(M.FRAGMENTO, "document_id", [documento_id])),
                            *((M.EVIDENCIA, e) for e in citas), *((e, r) for e, r, _ in apoyado)):
            if not self.muestra(etiqueta, r) or (texto := self._texto_elemento(ref_de(r))) is None:
                continue
            hecho = self.afirmaciones.get(r["id"]) if etiqueta == M.AFIRMACION else None
            espera = etiqueta in (M.FRAGMENTO, M.EVIDENCIA, M.AFIRMACION) and self.por_decidir(etiqueta, r)
            res[(etiqueta, r["id"])] = json.dumps([
                r["texto"] if etiqueta == M.DESCRIPCION else texto, self.nivel_visto(etiqueta, r), espera,
                bool(r.get("hereda_de") or r.get("cautela_de")), hecho.vista.model_dump_json() if hecho is not None else None])
        return res

    def lee_entero(self, documento_id: str) -> bool:
        """¿Puede ver sus páginas tal como están? En ellas está todo: lo de los fragmentos que no ve, y lo que aún nadie ha clasificado o no se
        llegó a leer. Hace falta ver el documento, lo sin clasificar de su ámbito y cada fragmento, con sus regiones, y cita, también de otras
        versiones."""
        d = self._b.nodo(M.DOCUMENTO, documento_id)
        return d is not None and self._ve(M.DOCUMENTO, documento_id) and self.sin_clasificar_visible(self._b.vault_id, d["ambito_id"]) and all(
            self._por_su_nivel(e, r) for e in (M.FRAGMENTO, M.EVIDENCIA) for r in self._b.buscar(e, "document_id", [documento_id])) and all(
            map(self._ve_sus_regiones, self._b.buscar(M.FRAGMENTO, "document_id", [documento_id])))

    def _ve_sus_regiones(self, f: Registro) -> bool:
        """Una región de la página puede ser más reservada que su fragmento. Si no la cita nadie, solo consta en `nivel_contexto`, que es el del
        fragmento al llegar con el de todas ellas. Si basta con el que le dio su fuente, o con el que tiene, no lo añadió ninguna: que alguien lo
        haya clasificado después no cierra nada. Sin clasificar porque no se comparan, no se sabe cuál hay dentro: no."""
        contexto, *dados = map(NivelVisibilidad, (f.get("nivel_contexto") or f["nivel"], *(f.get("niveles_origen") or [f["nivel"]])))
        if contexto in (combinar_restrictivo(*dados), combinar_restrictivo(*dados, NivelVisibilidad(f["nivel"]))):
            return True
        como = estado_de(self._b, {**f, "nivel": contexto.value, "niveles_origen": [contexto.value]}).model_copy(update={"concesiones": []})
        return contexto != NivelVisibilidad.pendiente_clasificacion and decidir_visibilidad(como, self._ctx).visible

    def pagina_de(self, evidence_id: str) -> PaginaOriginal | None:
        """La de una cita, si puede verla entera."""
        i = self.documento_de(evidence_id)
        if i is None or not self.lee_entero(i):
            return None
        e, d = self._b.nodo(M.EVIDENCIA, evidence_id), self._b.nodo(M.DOCUMENTO, i)
        return None if e.get("pagina") is None or not d.get("ruta") else PaginaOriginal(
            vault_id=self._b.vault_id, ruta=d["ruta"], source_hash=e["source_hash"], pagina=e["pagina"])

    def sin_clasificar_visible(self, vault_id: str, ambito_id: str) -> bool:
        """¿Vería algo sin clasificar de ese ámbito? Decide la regla única (cuarentena sin niveles conocidos)."""
        a = ambito_ref(self._b, ambito_id)
        return a is not None and decidir_visibilidad(EstadoElemento(
            elemento=ElementoRef(tipo=T.documento, id=derive_id("doc", vault_id, "sin-clasificar")), vault_id=vault_id,
            ambito_id=ambito_id, nivel_ambito=a.nivel, nivel=None), self._ctx).visible

    def publicado_en(self, e: ElementoRef) -> list[ElementoPublicadoView]:
        """Cada registro suyo que se le muestra. El mismo nombre puede constar en varios ámbitos, cada uno con su nivel. Varias descripciones de
        un ámbito pueden compartir elemento: sale la que cambiaría una orden sobre él (`_cambiar_visibilidad`, en el escritor)."""
        texto, etiqueta = self._texto_elemento(e), ETIQUETA_DE.get(e.tipo)
        if texto is None or etiqueta is None:
            return []
        rs = [r for r in registros_del_elemento(self._b, e) if r["ambito_id"] in self._cadena and self.muestra(etiqueta, r)]
        if etiqueta == M.DESCRIPCION:
            de = {a: [r for r in rs if r["ambito_id"] == a] for a in self._cadena}
            rs = [r for suyas in de.values() if (r := self._la_ofrecida(suyas)) is not None]
        res = [ElementoPublicadoView(elemento=e, texto_es=r["texto"] if etiqueta in (M.NOMBRE, M.DESCRIPCION) else texto, ambito_id=r["ambito_id"],
                                     nivel=self.nivel_visto(etiqueta, r)
                                     if any(self._tiene(p, r["ambito_id"]) for p in (Permiso.clasificar, Permiso.dirigir)) else None)
               for r in rs]
        return sorted(res, key=lambda v: (self._cadena.index(v.ambito_id), v.model_dump_json()))

    def _la_que_se_ensena(self, rs: list[Registro]) -> Registro | None:
        """Como la elige el escritor (`QuienOrdena.descripcion`): por el nivel que tiene cada una para quien mira."""
        return la_que_se_ensena(rs, (), lambda r: con_el_nivel_de(r, self._apoyos_vistos(r)))

    def _la_ofrecida(self, suyas: list[Registro]) -> Registro | None:
        """De las descripciones de un ámbito que ve y se llaman igual, la que se ofrece clasificar."""
        return self._la_que_se_ensena([r for r in suyas if r["nivel"] != _USUARIO] or suyas)

    def la_que_cambiaria(self, e: ElementoRef, ambito_id: str, n: NivelVisibilidad) -> Registro:
        """De las descripciones que ve y se llaman así, la que nombra una orden que la deja en `n`."""
        suyas = [r for r in registros_del_elemento(self._b, e) if r["ambito_id"] == ambito_id and self._ve(M.DESCRIPCION, r["id"])]
        return self._la_que_se_ensena(suyas) if n == NivelVisibilidad.usuario else self._la_ofrecida(suyas)      # type: ignore[return-value]

    def nombres_y_descripciones(self, entity_id: str) -> list[ElementoPublicadoView]:
        refs = {clave_elemento(e): e for etiqueta in (M.NOMBRE, M.DESCRIPCION) for r in self._b.buscar(etiqueta, "titular_id", [entity_id])
                for e in [ref_de(r)]}
        return [v for _, e in sorted(refs.items()) for v in self.publicado_en(e)]

    def documento_de(self, evidence_id: str) -> str | None:
        """El documento de una cita que puede leer, si también ve el documento: lo mismo que `lectura.documento_de_la_cita`, sin repetir decisiones."""
        r = self._b.nodo(M.EVIDENCIA, evidence_id) if self._ve(M.EVIDENCIA, evidence_id) else None
        return r["document_id"] if r is not None and self._ve(M.DOCUMENTO, r["document_id"]) else None

    def _documento_del_aviso(self, e: ElementoRef) -> str | None:
        r = self._b.nodo(ETIQUETA_DE[e.tipo], e.id) if e.tipo in (T.documento, T.fragmento, T.evidencia) else None
        i = None if r is None else r["id"] if e.tipo == T.documento else r["document_id"]
        return i if i is not None and self._ve(M.DOCUMENTO, i) else None

    def texto(self, e: ElementoRef) -> str | None:
        """Cómo ve este lector el elemento, o None si no lo ve."""
        return self._texto_elemento(e)

    def destinatario(self, d: Destinatario) -> str | None:
        """Su nombre, si lo ve."""
        return self._destinatario(d.tipo.value, d.id)

    def visibles(self, refs: Iterable[ElementoRef]) -> list[ElementoVisible]:
        """De esos elementos, los que ve."""
        return self._elementos({clave_elemento(e): e for e in refs}.values())

    def ve_registro(self, etiqueta: str, ident: str) -> bool:
        """Ese registro concreto: el mismo nombre puede constar en varios ámbitos, cada uno con su nivel."""
        return self._ve(etiqueta, ident)

    def ve_elemento(self, e: ElementoRef, ambito_id: str) -> bool:
        """¿Puede dar una orden sobre este elemento de este ámbito? Tiene que poder mostrarse, y ver ahí alguno de sus registros. Si hay
        otro que no ve, el escritor no lo toca: negarse por él diría que está."""
        return self._texto_elemento(e) is not None and any(
            r["ambito_id"] == ambito_id and self._ve(ETIQUETA_DE[e.tipo], r["id"]) for r in registros_del_elemento(self._b, e))

    # ------------------------------------------------------------- auditoría
    def _tocado_visible(self, etiqueta: str, ident: str) -> bool:
        """Para la auditoría cuenta el nivel, aunque el objeto esté retirado o fusionado, o dado de baja el documento que lo sostenía."""
        r = self._b.nodo(etiqueta, ident)
        if r is None:
            return False
        if etiqueta in ETIQUETA_DE.values():
            llega = self._por_sus_apoyos(r, b=self._con_retiradas) if etiqueta in M.CON_APOYOS else self._por_su_nivel(etiqueta, r)
            return self._dirige(r["ambito_id"]) and llega and all(
                self._tocado_visible(M.AFIRMACION if prefijo_de(i) == "clm" else M.ENTIDAD, i) for i in r.get("referidos") or []
                if i != ident)
        if etiqueta == M.APOYO:
            return self._tocado_visible(M.EVIDENCIA, r["evidencia_id"])
        if etiqueta == M.PARTICIPACION:
            return self._tocado_visible(M.AFIRMACION, r["afirmacion_id"])
        if etiqueta in (M.REVELACION, M.CONCESION, M.PROPUESTA):
            e = r["elementos"] if etiqueta == M.PROPUESTA else json.loads(r["contenido"]).get("elementos") or \
                [json.loads(r["contenido"]).get("elemento")]
            return self._dirige(r["ambito_id"]) and all(
                self._texto_elemento(ElementoRef.model_validate(json.loads(x) if isinstance(x, str) else x)) is not None for x in e)
        return False

    @cached_property
    def _con_retiradas(self) -> Instantanea:
        """Lo publicado, con las citas de los documentos dados de baja como si siguieran: lo que se decidió entonces se apoyaba en ellas."""
        def con() -> Instantanea:
            citas = self._b.todos(M.EVIDENCIA)
            if not any(e["estado"] == RETIRADA for e in citas):
                return self._b
            return self._b.con({M.EVIDENCIA: [{**e, "estado": "vigente"} if e["estado"] == RETIRADA else e for e in citas]})
        return self._b.recordar("con_retiradas", con)

    def _a_ciegas(self, r: Registro) -> bool:
        """¿Cambió el nivel de algo que antes o después no veía quien mira? Como en `_correcciones`: el motivo le hablaría de ello."""
        for e, i, props in json.loads(r["cambios"])["cambios"]:
            hoy = self._b.nodo(e, i) if e in _ELEMENTOS else None
            for n, lado in zip(props.get("nivel") or (), ("antes", "despues")):
                if hoy is not None and n and (e, i) not in self._calculadas(r, lado) \
                        and not self._llega({**hoy, "nivel": n}, self._donde_estaba((e, i), r)):
                    return True
        return bool(self._no_llegaba.get(r["id"]))

    @cached_property
    def auditoria(self) -> list[AuditEntry]:
        """El motivo es texto libre: solo lo ve quien dirige y ve TODO lo que la corrección tocó (§5.8.6). Las que podría haber dado
        (`_correcciones`), con dirigir donde está lo que cambiaron: también si hablan de algo de un ámbito superior que solo lee, y si ya no
        está publicado."""
        suyas = {i for i, c in self._correcciones.items() if c.dirige}
        visibles = {}
        rs = sorted(self._b.todos(M.CORRECCION), key=lambda r: (r["registrado_en"], r["id"]))
        for r in rs:
            cambios = json.loads(r["cambios"])
            tocados = self._objetivos(r)
            tocados |= {(e, i) for e, i, *_ in [*cambios["altas"], *cambios["cambios"]] if e not in _INTERNAS}
            tocados |= self._nombraba(r)
            visibles[r["id"]] = r["id"] in suyas or not self._sin_nombrar(r) and all(
                e and self._tocado_visible(e, i) for e, i in tocados) and not self._a_ciegas(r)
        return [AuditEntry(correction_id=r["id"], op=r["op"], author=r["autor"], reason_es=r["motivo_es"],
                           created_at=r["registrado_en"], undone=r["estado"] == "deshecha")
                for r in rs if visibles[r["id"]] and (not r.get("deshace") or visibles.get(r["deshace"], False))]

    # ------------------------------------------------------------- historial y deshacer
    def _tiene(self, permiso: Permiso, ambito_id: str) -> bool:
        if self._ctx.personaje_activo_id is not None or ambito_id not in self._cadena:
            return False
        return any(permiso in self._ctx.permisos_por_ambito.get(a, set()) for a in self._cadena[: self._cadena.index(ambito_id) + 1])

    @property
    def permisos(self) -> frozenset[Permiso]:
        """Los que tiene en el ámbito activo, por ese o por uno que lo contenga. Con un personaje, ninguno."""
        return frozenset(p for p in Permiso if self._tiene(p, self._ctx.ambito_activo_id))

    def _habla_de(self, etiqueta: str, ident: str) -> list[Clave]:
        """El elemento o, si el registro no es uno (un apoyo, un papel, una concesión…), aquellos de los que habla."""
        r = self._b.nodo(etiqueta, ident)
        if r is not None and etiqueta == M.CONCESION:
            e = ref_de(r)
            suyos = [(ETIQUETA_DE[e.tipo], x["id"]) for x in registros_del_elemento(self._b, e) if la_abre(r, x)]
        else:
            suyos = [(e, i) for e, campo in _DE_QUIEN.get(etiqueta, ()) if r is not None
                     for v in [r.get(campo)] for i in (v if isinstance(v, list) else [v]) if i is not None]
        return suyos or [(etiqueta, ident)]

    # ------------------------------------------------------------- notas personales
    def nota_ajena(self, etiqueta: str, r: Registro | None) -> bool:
        """De nivel «usuario» (o por clasificar y salida de ahí) y de otra persona. Ni quien dirige sabe que existe, así que ninguna orden puede
        negarse, avisar ni cambiar de respuesta por ella."""
        r = (self._b.nodo(etiqueta, r["id"]) if r is not None and etiqueta in ETIQUETAS else None) or r
        if r is None or not (etiqueta in _ELEMENTOS or etiqueta == M.AVISO):
            return False
        origen = r.get("niveles_origen") or () if r.get("nivel") == NivelVisibilidad.pendiente_clasificacion.value else ()
        if _USUARIO not in {r.get("nivel"), r.get("nivel_publicado"), r.get("nivel_fuente"), *origen}:
            return False
        return r["id"] not in self._avisados if etiqueta == M.AVISO else not self._decidir(etiqueta, r).visible

    @staticmethod
    def _nombrados(etiqueta: str, r: Registro) -> list[Clave]:
        return [(e, i) for e, campo in _DE_NOTA.get(etiqueta, ()) for v in [r.get(campo)] for i in (v if isinstance(v, list) else [v]) if i]

    def _de_una_nota(self, etiqueta: str, r: Registro) -> bool:
        """Un apoyo, un papel, una contradicción o una clave de una nota ajena."""
        return any(self.nota_ajena(e, self._b.nodo(e, i)) for e, i in self._nombrados(etiqueta, r))

    def _sin_publicar(self, r: Registro) -> str | None:
        """Lo que dice un hecho que no sale en las fichas, con las palabras que lee de él. None: no consta ninguna."""
        def nombre(i: str | None) -> str | None:
            return None if i is None else self.entidades[i].label if i in self.entidades else next(
                (n["texto"] for n in nombres_para(self._b, i, self._ctx)), textos.SIN_NOMBRE)
        if (crudo := texto_para(self._b, r["id"], self._ctx)) is None:
            return None
        c = self._b.claim(crudo)
        if not self._sesiones_en_tope(c.model_dump(mode="json")):
            return None
        citas = self._citas(a["evidencia_id"] for a in self._sus_apoyos_vistos(r))
        v = c.object_value
        objeto = nombre(c.object_entity_id) or (v.text_es or v.original_text if v is not None else "")
        return textos.cita(citas[0].quote) if citas else textos.frase(SimpleNamespace(
            subject_label=nombre(c.subject_id), object_label=objeto, polarity=c.polarity, predicate=c.predicate, modality=c.modality,
            attribution=c.attribution), nombre(c.attribution.speaker_entity_id) if c.attribution else None)

    @cached_property
    def notas_sueltas(self) -> list[NotaSueltaView]:
        """Las suyas sobre algo que alguien ha retirado. Al deshacerlo vuelven a su sitio."""
        def retirada(i: str) -> bool:
            e = self._b.nodo(M.ENTIDAD, i)
            return e is not None and e["estado"] == "retractada"
        res = []
        for r in self._b.todos(M.AFIRMACION):
            if r["nivel"] != _USUARIO or not any(map(retirada, r["referidos"])) or not self._ve(M.AFIRMACION, r["id"]):
                continue
            if (texto := self._sin_publicar(r)) is None:
                continue
            res.append(NotaSueltaView(claim_id=r["id"], ambito_id=r["ambito_id"], texto_es=texto, aviso_es=textos.NOTA_SUELTA))
        return sorted(res, key=lambda n: (n.texto_es, n.claim_id))

    # ------------------------------------------------------------- documentos que han pasado de un ámbito a otro
    @cached_property
    def _traslados(self) -> dict[str, list[tuple[int, str]]]:
        """De cada documento, en orden: la revisión en que se movió y el ámbito que dejó."""
        res: dict[str, list[tuple[int, str]]] = {}
        for r in sorted((r for r in self._b.todos(M.MIGRACION) if r.get("clase") == "ambito"), key=lambda r: r["revision"]):
            res.setdefault(r["documento_id"], []).append((r["revision"], r["origen_id"]))
        return res

    def _donde_estaba(self, x: Clave, orden: Registro) -> str | None:
        """El ámbito en el que estaba esa pieza al darse la orden, si no es el de hoy. El documento, sus fragmentos y sus citas se mueven y
        conservan su id. Lo demás se publica de nuevo con otro, salvo un evento o una entidad que se anularon al irse su documento y han
        vuelto a nacer con el suyo donde los dice otra fuente, o la misma."""
        etiqueta, ident = x
        if etiqueta not in (M.DOCUMENTO, M.FRAGMENTO, M.EVIDENCIA, M.EVENTO, M.ENTIDAD) or not self._traslados \
                or (hoy := self._b.nodo(etiqueta, ident)) is None:
            return None
        if etiqueta == M.ENTIDAD:
            if hoy["registrado_en"] <= orden["aplicada_en"]:
                return None
            return next(iter(sorted({n["ambito_id"] for n in self._b.buscar(M.NOMBRE, "titular_id", [ident])
                                     if n["estado"] == ANULADA and n["registrado_en"] <= orden["aplicada_en"]} - {hoy["ambito_id"]})), None)
        if etiqueta == M.EVENTO:
            if (nacio := hoy.get("revision") or 0) <= orden["revision"]:
                return None
            doc = next((d for d, suyos in self._traslados.items() if any(revision == nacio for revision, _ in suyos)), None)
        else:
            doc = ident if etiqueta == M.DOCUMENTO else hoy["document_id"]
        de = next((origen for revision, origen in self._traslados.get(doc, ()) if revision > orden["revision"]), None)
        if doc is None:                                      # lo trajo otro documento: no consta dónde estaba, así que no se dice
            de = ambito_raiz(self._b.vault_id)
        return de if de != hoy["ambito_id"] else None

    def _dirige_en(self, ambito_id: str) -> bool:
        """Como `_dirige`, también fuera de la cadena del ámbito activo."""
        if self._ctx.personaje_activo_id is not None:
            return False
        suyo = self._b.nodo(M.AMBITO, ambito_id) or {}
        return any(Permiso.dirigir in self._ctx.permisos_por_ambito.get(a, ()) for a in [*(suyo.get("cadena") or ()), ambito_id])

    def _ojos_en(self, ambito_id: str) -> ContextoLector:
        """Con los que mira desde ese ámbito, si lo dirige: lo que se decidió allí se juzga como allí. Si no, los de siempre."""
        if ambito_id in self._cadena or not self._dirige_en(ambito_id):
            return self._ctx
        if ambito_id not in self._ojos:
            cadena, niveles = cadena_del_catalogo(self._b, ambito_id)
            self._ojos[ambito_id] = self._ctx.model_copy(update={
                "ambito_activo_id": ambito_id, "cadena_ambitos": cadena, "niveles_ambito": niveles,
                "pertenencias": sorted({*self._ctx.pertenencias, *(a for a, n in niveles.items() if n in AMBITOS_PARTICULARES)})})
        return self._ojos[ambito_id]

    def _llega(self, r: Registro, de: str | None = None) -> bool:
        """¿Lo ve con ese nivel? `de`: mirado desde ese ámbito, como si siguiera en él."""
        return decidir_visibilidad(estado_de(self._b, r if de is None else {**r, "ambito_id": de}),
                                   self._ctx if de is None else self._ojos_en(de)).visible

    def _movidas(self, orden: Registro) -> dict[Clave, str]:
        """De lo que tocó o nombró esa orden, lo que ha pasado después a otro ámbito, y en cuál estaba. Su motivo es cosa de aquel: hay
        que dirigirlo también."""
        if not self._traslados:
            return {}
        cambios = json.loads(orden["cambios"])
        suyas = self._objetivos(orden) | self._nombraba(orden) | {
            (e, i) for e, i, *_ in [*cambios["altas"], *cambios["cambios"]]}
        return {x: de for e, i in suyas if e in ETIQUETAS and e not in _INTERNAS for x in self._habla_de(e, i)
                if (de := self._donde_estaba(x, orden)) is not None}

    def _alcanza(self, x: Clave, permiso: Permiso | None, niveles: Iterable[str], nuevos: Mapping[Clave, Registro],
                 movida: Registro | None = None) -> bool:
        """Lo ve con esos niveles y con los suyos, hoy y después, y todo lo que nombra; y, si se pide, tiene ese permiso en su ámbito. Lo
        retirado o fusionado, por su nivel; el que le dan a una pieza sus apoyos puede ser de uno que no ve, así que no cuenta: tiene que ver
        alguno. Lo que no se conoce, no. `movida`: la orden que le dio esos niveles, si algo suyo ha pasado después a otro ámbito; cada
        pieza se mira entonces desde el suyo, si lo dirige, porque lo que se decía por el documento se quedó en el antiguo."""
        etiqueta, ident = x
        hoy = self._b.nodo(etiqueta, ident) if etiqueta in ETIQUETAS else None
        rs = [r for r in (hoy, nuevos.get(x)) if r is not None]
        puede = self._tiene if movida is None else lambda _, ambito: self._dirige_en(ambito)
        if not rs or not all(r.get("elemento_clave") and (permiso is None or puede(permiso, r["ambito_id"])) for r in rs):
            return False
        if hoy is not None and etiqueta in _ELEMENTOS and hoy["estado"] in _PUBLICADO and not self._ve(etiqueta, ident) and (
                movida is None or hoy["ambito_id"] in self._cadena):
            return False

        def llega(r: Registro, de: str | None) -> bool:
            return self._llega(r, de) if etiqueta != M.EVIDENCIA else self._ve_cita(
                self._b, r, lambda y: self._llega(y, de), None if de is None else self._ojos_en(de))
        apoyadas = [r for r in rs if etiqueta in M.CON_APOYOS and libre(r)]
        dichos, suyos = {*niveles} - {None}, {r.get("nivel") for r in rs if r not in apoyadas} - {None}
        nombra = {i for r in rs for i in r.get("referidos") or []} - {ident}
        return bool(dichos or suyos or apoyadas) and all(self._por_sus_apoyos(r, nuevos, movida=movida) for r in apoyadas) \
            and all(llega({**r, "nivel": n}, movida and r["ambito_id"]) for r in rs for n in suyos) \
            and all(llega({**r, "nivel": n}, movida and (self._donde_estaba(x, movida) or r["ambito_id"])) for r in rs for n in dichos) \
            and all(self._alcanza((M.AFIRMACION if prefijo_de(i) == "clm" else M.ENTIDAD, i), None, (), nuevos, movida) for i in nombra)

    def _por_sus_apoyos(self, r: Registro, nuevos: Mapping[Clave, Registro] = MappingProxyType({}), *, b: Instantanea | None = None,
                        movida: Registro | None = None) -> bool:
        """Ve alguno de los que la sostienen, o se lo revelaron. Esté o no publicada; los de una afirmación que aún no lo está son nuevos.
        `b`: dónde se miran sus citas, si no es en lo de hoy. `movida`: como en `_alcanza`."""
        b = self._b if b is None else b

        def llega(x: Registro) -> bool:
            return self._llega(x, movida and x["ambito_id"])

        def ve_cita(i: str) -> bool:
            e = b.nodo(M.EVIDENCIA, i)
            return e is not None and e["estado"] in _PUBLICADO and (
                self._por_su_nivel(M.EVIDENCIA, e) if movida is None else self._ve_cita(b, e, llega, self._ojos_en(e["ambito_id"])))
        if concedida(self._b, r, self._ctx):
            return True
        if prefijo_de(r["id"]) == "clm" and self._b.nodo(M.AFIRMACION, r["id"]) is None:
            dichos = [partes(x) for (e, _), a in nuevos.items() if e == M.APOYO and a["afirmacion_id"] == r["id"] for x in a.get("aportes") or ()]
            return any(all(self._alcanza((M.EVIDENCIA, i), None, (), nuevos, movida) for i in citas)
                       and (propio is None or llega({**r, "nivel": propio.value})) for citas, propio, _ in dichos)
        return sostenida_para(b, r, llega, ve_cita)

    @cached_property
    def _correcciones(self) -> dict[str, _Correccion]:
        """Las que podría haber dado y de las que ve todo lo que tocaron, sin contar lo que tampoco vio quien las dio: que faltara en su lista
        se lo diría. El permiso se exige donde está lo que cambiaron. Las revelaciones, aparte."""
        res: dict[str, _Correccion] = {}
        sin_verlas: dict[str, set[Clave]] = {}
        for a in self._b.todos(M.AVISO):
            if a["clase"] == SIN_VERLO:
                sin_verlas.setdefault(a["correccion_id"], set()).update(_afectadas(a))
        for r in sorted(self._b.todos(M.CORRECCION), key=lambda r: (r["revision"], r["id"])):
            op = CorrectionOp(r["op"])
            if op in (CorrectionOp.revelar, CorrectionOp.revocar_revelacion) or (op == CorrectionOp.deshacer and r["deshace"] not in res) \
                    or self._sin_nombrar(r):
                continue
            permiso = res[r["deshace"]].permiso if op == CorrectionOp.deshacer else \
                Permiso.clasificar if op == CorrectionOp.cambiar_visibilidad else Permiso.dirigir
            cambios = json.loads(r["cambios"])
            # El nivel que era, o pasó a ser, el de sus apoyos no lo decidió nadie: puede venir de una fuente que no ve, y basta con que
            # llegara a alguna de las que tenía (`_no_llegaba`). Si no consta, cuenta.
            de_apoyos = [self._calculadas(r, lado).keys() for lado in ("antes", "despues")]
            niveles: dict[Clave, set[str]] = {x: set() for x in self._objetivos(r)}
            objetivos, propios = set(niveles), set()
            cuentan = {*objetivos}                           # lo demás solo cambia en la contabilidad del escritor, que no avisa de ello
            for e, i, props in [*((e, i, {}) for e, i in cambios["altas"]), *cambios["cambios"]]:
                if e in _INTERNAS or e == M.REVELACION:      # de una revelación hablan sus concesiones
                    continue
                hoy = self._b.nodo(e, i) if permiso == Permiso.dirigir and e in ETIQUETAS else None     # editar, retirar, fusionar y separar
                if hoy is not None and (e, i) not in objetivos and (self.nota_ajena(e, hoy) or self._de_una_nota(e, hoy)):
                    continue
                if e == M.APOYO and self._sin_verlo_quien_edito(r, i):
                    continue
                propios |= {(e, i)} if e in _ELEMENTOS else set()
                for x in self._habla_de(e, i):
                    cuentan |= {x} if not props or {*props} - DE_CONTROL - DE_OTRAS else set()
                    niveles.setdefault(x, set()).update(
                        n for n, sin_decidir in zip(props.get("nivel") or (), de_apoyos) if n and (e, i) not in sin_decidir)
            suyas, ocultas = self._nombraba(r), self._no_llegaba.get(r["id"], set())
            movida = r if self._movidas(r) else None
            cuentan |= suyas
            niveles = {**{x: set() for x in suyas}, **niveles}
            sobran = {x for x, ns in niveles.items() if (x not in cuentan or x in sin_verlas.get(r["id"], ()))
                      and (x in ocultas or not self._alcanza(x, None, ns, {}, movida))}
            niveles = {x: ns for x, ns in niveles.items() if x not in sobran}
            propios = (propios - sobran) or objetivos
            if ocultas & niveles.keys():
                continue
            if all(self._alcanza(x, permiso if x in propios else None, ns, {}, movida) for x, ns in niveles.items()):
                dirige = self._dirige if movida is None else self._dirige_en
                res[r["id"]] = _Correccion(r, frozenset(niveles), permiso, all(dirige(self._b.nodo(*x)["ambito_id"]) for x in propios))
        return res

    def _sin_verlo_quien_edito(self, r: Registro, apoyo: str) -> bool:
        """Al editar un hecho, lo que cambió en una fuente que no veía quien lo editó: que por eso le faltara su orden se lo diría. Lo anota
        el escritor en ella; de una que se deshace, en la original."""
        de = self._b.nodo(M.CORRECCION, r["deshace"]) if r.get("deshace") else r
        return de is not None and apoyo in (de.get("apoyos_sin_ver") or ())

    @staticmethod
    def _calculadas(r: Registro, lado: str) -> dict[Clave, list[tuple[str, list[str]]]]:
        """De lo que cambió esa orden, las piezas cuyo nivel era («antes») o pasó a ser («despues») el de sus apoyos, con el nivel de cada uno y
        de qué niveles sale. En una guardada antes de que el escritor anotara los apoyos no se sabe: ninguna."""
        if r.get(f"apoyos_calculados_{lado}") is None:
            return {}
        res: dict[Clave, list[tuple[str, list[str]]]] = {(e, i): [] for x in r.get(f"niveles_calculados_{lado}") or () for e, i in [x.split()]}
        for x in r[f"apoyos_calculados_{lado}"]:
            e, i, nivel, origenes = x.split()
            res.setdefault((e, i), []).append((nivel, origenes.split(",")))
        return res

    @cached_property
    def _no_llegaba(self) -> dict[str, set[Clave]]:
        """De cada corrección, las piezas a las que quien mira no llegaba antes o después de ella, aunque hoy se le enseñen: esa orden le diría
        que estaban ocultas, y su motivo, quizá por qué. Son las que tenían el nivel de sus apoyos y las que nombra, cambiaran o no. Se va
        hacia atrás, devolviendo a cada cita y a cada pieza el nivel que tenían: lo que llega nuevo no abre lo ya publicado, así que lo
        dicen las propias órdenes. Lo que se sostiene en sus apoyos no lo necesita: se mira en cada uno. Y lo que ha llegado después de un
        ámbito que no dirige (`_movidas`)."""
        res: dict[str, set[Clave]] = {}
        citas: dict[str, Registro] = {}                      # ellas, sus fragmentos y sus documentos: los que han cambiado desde entonces, como estaban
        estaban: dict[Clave, str] = {}                       # el nivel que tenían antes de lo que se ordenó después
        abrian: dict[Clave, str | None] = {}                 # y lo más cerrado que abría quien lo había decidido
        for r in sorted(self._b.todos(M.CORRECCION), key=lambda r: (r["revision"], r["id"]), reverse=True):
            cambios = json.loads(r["cambios"])["cambios"]
            niveles = {(e, i): props["nivel"] for e, i, props in cambios if e in _ELEMENTOS and props.get("nivel")}
            abiertos = {(e, i): props["nivel_abierto"] for e, i, props in cambios if "nivel_abierto" in props}
            tocadas, nombradas = {(e, i) for e, i, _ in cambios}, {x for x in self._nombraba(r) if x[0] in _ELEMENTOS}
            for lado, cual in ((1, "despues"), (0, "antes")):
                if lado == 0:
                    for e, i, props in cambios:
                        if e in (M.EVIDENCIA, M.FRAGMENTO, M.DOCUMENTO) and (hoy := citas.get(i) or self._b.nodo(e, i)) is not None:
                            citas[i] = {**hoy, **{k: v[0] for k, v in props.items()}}
                calculadas, entonces = self._calculadas(r, cual), _ComoEstaba(self._b, citas)
                for x in {*niveles, *nombradas}:
                    hoy = self._b.nodo(*x)
                    n = niveles[x][lado] if x in niveles else estaban.get(x, (hoy or {}).get("nivel"))
                    de_apoyos = x in calculadas if x in tocadas else x[0] in M.CON_APOYOS and hoy is not None and libre(hoy)
                    abierto = abiertos[x][lado] if x in abiertos else abrian.get(x, (hoy or {}).get("nivel_abierto"))
                    if n and (de_apoyos or x in nombradas) and not self._llegaba(
                            x[0], hoy, n, abierto, entonces, r, de_apoyos, (calculadas[x] or [(n, [n])]) if x in calculadas else None):
                        res.setdefault(r["id"], set()).add(x)
            if ajenas := {x for x, de in self._movidas(r).items() if not self._dirige_en(de)}:
                res.setdefault(r["id"], set()).update(ajenas)
            estaban.update({x: antes for x, (antes, _) in niveles.items() if antes})
            abrian.update({x: antes for x, (antes, _) in abiertos.items()})
        return res

    def _llegaba(self, etiqueta: str, r: Registro | None, nivel: str, abierto: str | None, entonces: _ComoEstaba, orden: Registro,
                 de_apoyos: bool, anotados: list[tuple[str, list[str]]] | None) -> bool:
        """Al darse `orden`, ¿llegaba a `r` con ese nivel y sus citas así, o se la revelaron? Si se sostiene en sus apoyos, hace falta ver
        alguno, con la pieza como estaba: con el nivel que le daban (`de_apoyos`), o con el que decidió alguien, que abrió hasta `abierto`. Un
        hecho, un nombre o una entidad, que no salga solo de notas de otra persona. Lo que se citó después no cuenta. `entonces`: las citas, sus
        fragmentos y sus documentos como estaban. `anotados`: el nivel de cada apoyo, si la orden lo dejó anotado, y de cuáles sale; sin ninguno
        en pie, el que tenía la pieza."""
        cuando = orden["aplicada_en"]

        def llega(x: Registro, e: str = etiqueta) -> bool:
            return self._llega(x, self._donde_estaba((e, x["id"]), orden) or x["ambito_id"])

        def como_estaba(i: str) -> Registro | None:
            return entonces.nodo(M.EVIDENCIA, i)

        def llegaba(i: str) -> bool:
            e = como_estaba(i)
            return e is not None and e["registrado_en"] <= cuando and self._ve_cita(
                entonces, e, lambda x: llega(x, _POR_PREFIJO[prefijo_de(x["id"]) or ""]))

        def ajena(i: str) -> bool:
            e = como_estaba(i)
            origen = e.get("niveles_origen") or () if e["nivel"] == NivelVisibilidad.pendiente_clasificacion.value else ()      # type: ignore
            return _USUARIO in {e["nivel"], *origen} and not llega(e, M.EVIDENCIA)                                             # type: ignore
        if r is None or concedida(self._b, r, self._ctx):
            return r is not None
        if anotados is not None:
            return any(llega({**r, "nivel": n, "niveles_origen": o}) for n, o in anotados)
        if se_apoya(self._b, r):
            suyo: dict[str, Any] = {} if libre(r) else {k: None for k in ("nivel_humano", "nivel_propio", "hereda_de", "cautela_de")}
            if not de_apoyos:
                suyo = {"nivel_humano": True, "en_bloque": None, "nivel_abierto": abierto}
            return bool(apoyos_vistos(self._con_retiradas, {**r, "nivel": nivel, **suyo}, llega, llegaba,
                                      {i: NivelVisibilidad(e["nivel"]) for i, e in entonces.cambiados.items() if prefijo_de(i) == "evd"}))
        if not llega({**r, "nivel": nivel}):
            return False
        if etiqueta not in _CON_CITAS or r.get("separada_de"):       # la que alguien separó no nace de ninguna cita
            return True
        dicen = [i for i in r.get("evidencias") or () if (e := como_estaba(i)) is not None and e["registrado_en"] <= cuando]
        if not dicen:                                        # se las llevó su documento a otro ámbito: queda de qué nivel eran
            return _USUARIO not in (r.get("niveles_origen") or ())
        return not all(map(ajena, dicen))

    @staticmethod
    def _sin_nombrar(r: Registro) -> bool:
        """Una guardada antes de que el escritor anotara de qué hablaba: puede ser de algo que no ve, así que no sale. En una revelación lo
        dicen sus concesiones; en un deshacer, la que deshace."""
        return r.get("nombradas") is None and CorrectionOp(r["op"]) not in (
            CorrectionOp.revelar, CorrectionOp.revocar_revelacion, CorrectionOp.deshacer)

    def _objetivos(self, r: Registro) -> set[Clave]:
        """Lo que nombra la orden. El lugar y la fecha de un evento llevan un id con la forma de los de entidad."""
        def cual(i: str) -> str:
            e = _POR_PREFIJO.get(prefijo_de(i) or "", "")
            return M.EVENTO if e == M.ENTIDAD and self._b.nodo(e, i) is None and self._b.nodo(M.EVENTO, i) is not None else e
        return {(cual(i), i) for i in r["objetivos"]}

    @staticmethod
    def _nombraba(r: Registro) -> set[Clave]:
        """Las piezas de las que hablaba la orden, cambiaran o no. De un nombre, una descripción o un evento, el objetivo es su entidad."""
        return {(e, i) for x in r.get("nombradas") or () for e, i in [x.split()]}

    def correccion(self, ident: str) -> tuple[Registro, Permiso] | None:
        """El registro y el permiso que exige deshacerla: el de la orden original."""
        x = self._correcciones.get(ident) if isinstance(ident, str) else None
        return (x.registro, x.permiso) if x is not None else None

    def historial(self, e: ElementoRef | None = None) -> list[CorreccionView]:
        """Todas, o las que tocaron ese elemento; en una entidad, también sus nombres y descripciones; en un evento, su lugar y su fecha."""
        def suyo(x: Clave) -> bool:
            if e is None:
                return True
            r = self._b.nodo(*x)
            return r["elemento_clave"] == clave_elemento(e) or (e.tipo == T.entidad and ref_de(r).id == e.id) or (
                e.tipo == T.evento and r.get("detalle_de") == e.id)
        return [CorreccionView(correction_id=i, op=r["op"], op_es=textos.texto(CorrectionOp(r["op"])), permiso=c.permiso.value,
                               author=r["autor"], created_at=r["registrado_en"],
                               motivo_es=r["motivo_es"] if c.dirige else None,
                               undone=r["estado"] == "deshecha", deshacible=es_deshacible(r), copias=self.copias_de(r))
                for i, c in self._correcciones.items() for r in [c.registro] if any(suyo(x) for x in c.tocados)]

    @cached_property
    def _copias(self) -> list[Registro]:
        """Las que ve, publicadas o no."""
        return [q for q in self._b.todos(M.EQUIVALENCIA) if q.get("copia_de") and q["estado"] != ANULADA
                and self._alcanza((M.EQUIVALENCIA, q["id"]), None, (), {})]

    def copias_de(self, correccion: Registro) -> list[str]:
        """Las que quizá siguen cerradas o retiradas por esa orden: para ofrecerlo. Si es así, y si se pueden recuperar, lo dice el escritor
        al pedirlas (`tras_deshacer`).

        PROVISIONAL: repite cuáles son según `tras_deshacer`, porque de una corrección ya deshecha el escritor aún no lo dice sin que se le
        pida alguna. Se quita cuando lo diga."""
        if not self._copias or CorrectionOp(correccion["op"]) not in (CorrectionOp.cambiar_visibilidad, CorrectionOp.retractar):
            return []
        suyas = {i for e, i, props in json.loads(correccion["cambios"])["cambios"] if e == M.EQUIVALENCIA
                 and {"estado", "nivel", "nivel_humano"} & {*props}}
        return [q["id"] for q in self._copias if suyas & {*q["copia_de"]}]

    def ve_afectados(self, a: Alcance, permiso: Permiso) -> bool:
        """¿Ve todos los ámbitos y todos los niveles, los de hoy y los de después, de lo que dice el escritor? Sin niveles no se sabe: no,
        salvo que se la revelaran a quien ordena, que entonces no tiene ninguno que decirle. Y el permiso, en el ámbito de todo lo que cambia;
        no en el de lo que solo se nombra."""
        def ve(x: ElementoAfectado) -> bool:
            clave, niveles = (x.etiqueta, x.id), set(x.niveles)
            suyo, r = permiso if clave in a.registros or x.cambio in ("abre", "cierra", "aparece", "desaparece") else None, x.despues or x.antes
            if not niveles and not (x.etiqueta in M.CON_APOYOS and r is not None and concedida(self._b, r, self._ctx)):
                return False
            if x.etiqueta in M.CON_APOYOS:                   # con el que la ve por sus apoyos no hay nada que comprobar: `_alcanza` los mira
                niveles -= {x.nivel_visto_antes, x.nivel_visto_despues}
            return set(x.ambitos) <= set(self._cadena) and self._alcanza(clave, suyo, niveles, a.registros)
        return all(map(ve, a.elementos))

    def documentos_de(self, afirmacion_id: str) -> set[str]:
        """Los de sus citas, también si ya no está publicada. Sin filtrar: son para comprobarlos."""
        return {a["document_id"] for a in self._b.buscar(M.APOYO, "afirmacion_id", [afirmacion_id])}

    def _texto_tocado(self, x: Clave, r: Registro, nuevos: Mapping[Clave, Registro]) -> str:
        """De algo que ve por su nivel, esté o no publicado ahora."""
        etiqueta, ident = x
        if etiqueta in (M.NOMBRE, M.DESCRIPCION):
            return r["texto"]
        if etiqueta == M.EVIDENCIA:
            return textos.cita(r["cita"])
        e, citas = ref_de(r), []
        if etiqueta == M.FRAGMENTO:
            citas = [c for c in self._b.buscar(M.EVIDENCIA, "document_id", [r["document_id"]]) if c["chunk_id"] == ident]
        elif self._b.nodo(etiqueta, ident) is not None and (t := self._texto_elemento(e)) is not None:
            return t
        elif etiqueta == M.AFIRMACION:
            apoyos = [*self._sus_apoyos_vistos(r),
                      *(a for (y, _), a in nuevos.items() if y == M.APOYO and a["afirmacion_id"] == ident)]
            citas = [self._b.nodo(M.EVIDENCIA, a["evidencia_id"]) or nuevos.get((M.EVIDENCIA, a["evidencia_id"])) for a in apoyos]
        suya = next((c["cita"] for c in citas if c is not None and self._alcanza((M.EVIDENCIA, c["id"]), None, (), nuevos)), None)
        return f"{textos.texto(e.tipo)}: {textos.cita(suya)}" if suya else textos.texto(e.tipo)

    def _nombradas(self, ids: Iterable[str]) -> list[tuple[Registro, ElementoVisible]]:
        """De esas identidades, publicadas o no, las que ve."""
        res = [(r, ElementoVisible(elemento=ref_de(r), texto_es=self._con_sus_nombres((M.EQUIVALENCIA, i), r))) for i in {*ids}
               if (r := self._b.nodo(M.EQUIVALENCIA, i)) is not None and self._alcanza((M.EQUIVALENCIA, i), None, (), {})]
        return sorted(res, key=lambda x: (x[1].texto_es, x[0]["id"]))

    def _tras_deshacer(self, a: Alcance, pedidas: Collection[str]) -> list[CopiaView]:
        """Las que se piden y las que, según el escritor, seguirían como están."""
        return [CopiaView(elemento=v.elemento, texto_es=v.texto_es, ambito_id=r["ambito_id"], nivel=self.nivel_visto(M.EQUIVALENCIA, r),
                          retirada=r["estado"] not in _PUBLICADO, recuperable=bool(r.get("clave_par")), pedida=r["id"] in pedidas,
                          sigue=r["id"] in a.copias_cerradas) for r, v in self._nombradas([*a.copias_cerradas, *pedidas])]

    def al_deshacer(self, a: Alcance, sustituidas: list[ElementoVisible], pedidas: Collection[str] = (), ya_deshecha: bool = False,
                    siguen: Sequence[SigueReveladoView] = (), dejan: Sequence[DejaDeLeerView] = (),
                    vale: Sequence[ValeTambienView] = (), tapan: Sequence[SigueSinVerseView] = ()) -> DeshacerView:
        """Cómo se enseña. Solo después de `ve_afectados`."""
        listas: dict[str, list[CambioView]] = {k: [] for k in (*_LISTA_DE.values(), "esperan")}
        for x in a.elementos:
            r = x.despues or x.antes
            if x.etiqueta not in _ELEMENTOS or r is None:    # un aviso: lo que espera ya sale como pieza
                continue
            for lista in filter(None, (_LISTA_DE.get(x.cambio or ""), "esperan" if x.pasa_a_esperar else None)):
                listas[lista].append(CambioView(elemento=ref_de(r), texto_es=self._texto_tocado((x.etiqueta, x.id), r, a.registros),
                                                ambito_id=r["ambito_id"], nivel_actual=x.nivel_visto_antes,
                                                nivel_nuevo=x.nivel_visto_despues))
        sin_cita = self.sin_cita(a.abiertas_sin_cita, {x.id for x in a.elementos}, a.denegado_por)
        for v in listas.values():
            v.sort(key=lambda c: (c.elemento.tipo.value, c.texto_es, c.model_dump_json()))
        avisos = [t for t, hay in ((textos.DESHACE_ABRE, listas["abre"]), (textos.DESHACE_CIERRA, listas["cierra"]),
                                   (textos.DESHACE_ESPERA, listas["esperan"]), (textos.SUSTITUYE_DECISIONES, sustituidas)) if hay]
        copias, vacias = self._tras_deshacer(a, pedidas), [v for _, v in self._nombradas(a.ya_no_estan)]
        return DeshacerView(huella=M.huella("deshacer", *(f"{k}|{c.model_dump_json()}" for k, v in listas.items() for c in v), "sustituidas",
                                            *(s.model_dump_json() for s in sustituidas), "copias", *(c.model_dump_json() for c in copias),
                                            "ya no están", *(v.model_dump_json() for v in vacias), str(ya_deshecha), *(s.model_dump_json() for s in sin_cita),
                                            "siguen revelados", *(s.model_dump_json() for s in siguen), "dejan de leer",
                                            *(s.model_dump_json() for s in dejan), "vale también", *(s.model_dump_json() for s in vale),
                                            "siguen sin verse", *(s.model_dump_json() for s in tapan)),
                            siguen_sin_verse=list(tapan), dejan_de_leer=list(dejan), vale_tambien=list(vale),
                            sustituidas=sustituidas, sin_cita=sin_cita, siguen_revelados=list(siguen), copias=copias, ya_no_estan=vacias, ya_deshecha=ya_deshecha,
                            aviso_es=" ".join(avisos) or None, **listas)

    def sin_cita(self, abiertas: Mapping[str, Iterable[str]], afectados: Collection[str] = (),
                 denegado_por: Mapping[str, Iterable[str]] = MappingProxyType({})) -> list[PiezaSinCitaView]:
        """Lo que dice el escritor que se abre y no se verá (`Alcance.abiertas_sin_cita`), de lo que ve quien ordena; de sus citas, también solo
        las que ve. `afectados`: lo que ya ha pasado por `ve_afectados`, esté o no publicado. `denegado_por`: las órdenes por las que está
        denegado lo que las sostiene (`Alcance.denegado_por`); se dicen las que le constan, como en `correcciones`, y de las demás nada."""
        res = []
        for i, citas in abiertas.items():
            x = next(((e, i) for e in M.CON_APOYOS if self._b.nodo(e, i) is not None), None)
            if x is None or not (i in afectados or self._ve(*x)):
                continue
            r, suyas = self._b.nodo(*x), [self._b.nodo(M.EVIDENCIA, c) for c in citas if self._ve(M.EVIDENCIA, c)]
            # Como en `_citas`: si no ve de dónde es una, que no se note que otra dice lo mismo.
            con = {c["cita"] for c in suyas if self.documento_de(c["id"]) is not None}
            suyas = [c for c in suyas if self.documento_de(c["id"]) is not None] + [*{
                c["cita"]: c for c in suyas if self.documento_de(c["id"]) is None and c["cita"] not in con}.values()]
            res.append(PiezaSinCitaView(elemento=ref_de(r), texto_es=self._texto_tocado(x, r, {}), citas=[CitaCerradaView(
                evidence_id=c["id"], document_id=self.documento_de(c["id"]), ambito_id=c["ambito_id"], texto_es=textos.cita(c["cita"]),
                decidible=self._tiene(Permiso.clasificar, c["ambito_id"]) and any(
                    y.elemento.id == c["id"] for v in self.fragmentos(c["document_id"], c["ambito_id"]) for y in v.citas)) for c in suyas],
                denegada_por=[OrdenQueDeniegaView(correction_id=o, op_es=textos.texto(CorrectionOp(q["op"])), author=q["autor"], created_at=q["registrado_en"])
                              for o in sorted(denegado_por.get(i, ())) if (suya := self.correccion(o)) is not None for q in [suya[0]]]))
        return sorted(res, key=lambda v: (v.elemento.tipo.value, v.texto_es, clave_elemento(v.elemento)))

    def pieza(self, clave: str) -> ElementoVisible | None:
        """Una pieza publicada, si se le muestra. `clave`: «etiqueta id», como la da el escritor: un acontecimiento tiene el id de su entidad."""
        etiqueta, ident = clave.split()
        r = self._b.nodo(etiqueta, ident)
        if r is None or not self.muestra(etiqueta, r):
            return None
        return ElementoVisible(elemento=ref_de(r), texto_es=self._texto_tocado((etiqueta, ident), r, {}))

    def sigue_sin_verse(self, clave: str, tapan: Iterable[str]) -> SigueSinVerseView | None:
        """Una cita que se abre y no se leerá, con lo que falta por abrir o clasificar (`Alcance.siguen_sin_verse`): de ello, lo que ve. None: no ve
        la cita, o nada de lo que le falta."""
        cita, suyos = self.pieza(clave), [v for x in tapan if (v := self.pieza(x)) is not None]
        return SigueSinVerseView(elemento=cita.elemento, texto_es=cita.texto_es, falta=suyos) if cita is not None and suyos else None

    def quien_es(self, beneficiario_id: str) -> str:
        """Un personaje o una cuenta a quien se le reveló algo. Si no sabe quién es, o no le toca, «alguien»."""
        if beneficiario_id in (A_ALGUIEN, DE_FORMA_DIRECTA):
            return textos.A_ALGUIEN
        return self._destinatario(TipoDestinatario.usuario.value if prefijo_de(beneficiario_id) == "usr" else TipoDestinatario.personaje.value,
                                  beneficiario_id) or textos.A_ALGUIEN

    def tambien_vale(self, clave: str, que: str) -> ValeTambienView | None:
        """Otra a la que alcanza lo que se decide de la que se nombra («etiqueta id», como la da el escritor), publicada o no, si la ve y puede
        decir cuál es: con su propio nombre o con las palabras que lee de ella."""
        etiqueta, ident = clave.split()
        r = self._b.nodo(etiqueta, ident)
        if r is None or not self._alcanza((etiqueta, ident), None, (), {}):
            return None
        if (etiqueta == M.ENTIDAD and not self._los_suyos(r)) or (etiqueta == M.AFIRMACION and self._texto_hecho(r) is None):
            return None
        return ValeTambienView(elemento=ref_de(r), texto_es=self._con_sus_nombres((etiqueta, ident), r), que=que)

    def reveladas_aunque_cerrado(self, de: Mapping[str, Iterable[str]]) -> list[ReveladaAunqueCerradaView]:
        """Las citas que se revelan aunque alguien cerró su documento o su fragmento (`Alcance.revelada_aunque_cerrado`). Si no ve ninguno de los
        dos, no se le dice: sabría que hay algo cerrado."""
        res = []
        for i, cierran in de.items():
            cita, suyos = self.pieza(f"{M.EVIDENCIA} {i}"), [v for x in cierran if (v := self.pieza(f"{_POR_PREFIJO[prefijo_de(x) or '']} {x}"))]
            if cita is not None and suyos:
                res.append(ReveladaAunqueCerradaView(elemento=cita.elemento, texto_es=cita.texto_es, cerrados=suyos))
        return sorted(res, key=lambda v: (v.texto_es, v.elemento.id))

    def revelado_a(self, clave: str, beneficiario_id: str) -> ReveladoAView | None:
        """A quién se le reveló esa pieza, o un hecho que es parte de ella, y con qué revelaciones de las que podría anular: las ve quien dirige
        donde se hicieron. Si no sabe quién es, «alguien»: que lo sigue leyendo lo ha dicho el escritor. None: esta pieza no está aquí.
        `clave`: como en `pieza`; lo que se reveló de un acontecimiento no es lo de su entidad."""
        if beneficiario_id == A_ALGUIEN:
            return ReveladoAView(quien_es=textos.A_ALGUIEN, revelaciones=[])      # no dirige donde se hizo: solo que cerrarlo no basta
        quien = self.quien_es(beneficiario_id)
        etiqueta = clave.split()[0]
        r = self._b.nodo(etiqueta, clave.split()[1])
        if r is None:
            return None
        rs = [self._b.nodo(etiqueta, i) for i in con_los_unidos(self._b, r, lambda e, i: self._alcanza((e, i), None, (), {}))] if etiqueta == M.AFIRMACION else [r]
        con = [(x, y["elemento_clave"]) for x in rs for y in (x, su_acontecimiento(self._b, x)) if y is not None]      # con él, su lugar y su fecha
        suyas = {c["revelacion_id"] for x, clave in con for c in self._b.buscar(M.CONCESION, "elemento_clave", [clave])
                 if c["beneficiario_id"] == beneficiario_id and abierta_por(self._b, c, x)}
        return ReveladoAView(quien_es=quien, revelaciones=[
            ReveladaView(revelacion_id=x.revelacion_id, ambito_id=x.ambito_id, texto_es=x.texto_es) for x in self.revelaciones
            if x.revelacion_id in suyas and x.estado == EstadoRevelacion.vigente])

    def quedan_sin_clasificar(self, a: Alcance) -> list[ElementoVisible]:
        """Lo que dejaría de verse hasta que alguien lo clasifique. Solo después de `ve_afectados`."""
        res = [ElementoVisible(elemento=ref_de(x.antes), texto_es=self._texto_tocado((x.etiqueta, x.id), x.antes, a.registros))
               for x in a.elementos if x.id in a.sin_clasificar and x.etiqueta in _ELEMENTOS and x.antes is not None]
        return sorted(res, key=lambda v: (v.elemento.tipo.value, v.texto_es, clave_elemento(v.elemento)))

    def pareja(self, equivalencia: Registro) -> ParejaView:
        """Las dos entidades de una equivalencia, publicada o por publicar, sin su id: aún puede no existir."""
        ids = equivalencia["entidades"]
        return ParejaView(entidades=ids, nombres=[self.entidades[i].label for i in ids])

    # ------------------------------------------------------------- ámbitos
    def con_algo_en(self, ambito_id: str) -> bool:
        """Mira solo lo que hay en ese ámbito: no hace falta proyectar la bóveda entera."""
        def de(etiqueta: str) -> list[Registro]:
            return [r for r in self._b.todos(etiqueta) if r["ambito_id"] == ambito_id]
        return any(self._con_ficha(r["id"]) for r in de(M.ENTIDAD)) or any(
            self.canonica(r["id"]) == r["id"] for r in de(M.AFIRMACION)) or any(self._se_muestra(ref_de(r)) for r in de(M.EVENTO))

    def calcular(self) -> None:
        """Lo costoso, de una vez: después se puede leer desde varios hilos."""
        _ = self.afirmaciones, self.eventos, self.ordenadas, self.por_entidad, self.eventos_de

    # ------------------------------------------------------------- índices, solo de lo visible
    @cached_property
    def ordenadas(self) -> list[AfirmacionVisible]:
        return sorted(self.afirmaciones.values(), key=lambda a: (normalizar_texto(a.frase), a.frase, a.vista.claim_id))

    @cached_property
    def por_entidad(self) -> dict[str, list[AfirmacionVisible]]:
        """Las que la tienen por sujeto u objeto, en el mismo orden."""
        res: dict[str, list[AfirmacionVisible]] = {}
        for a in self.ordenadas:
            for i in {a.vista.subject_id, a.vista.object_entity_id} - {None}:
                res.setdefault(i, []).append(a)
        return res

    @cached_property
    def eventos_de(self) -> dict[str, list[EventoView]]:
        """Los que ocurren en ella o en los que participa."""
        res: dict[str, list[EventoView]] = {}
        for v in self.eventos.values():
            for i in {*(x.lugar_id for x in v.lugares), *(q.entity_id for q in v.participantes)} - {None}:
                res.setdefault(i, []).append(v)
        return res

    @property
    def nombre_boveda(self) -> str:
        return self._b.nodo(M.AMBITO, ambito_raiz(self._b.vault_id))["nombre"]


def vista_ambito(b: Instantanea, ambito_id: str) -> AmbitoView:
    r = b.nodo(M.AMBITO, ambito_id)
    return AmbitoView(ambito_id=ambito_id, nivel=r["nivel_ambito"], nombre=r["nombre"], padre_id=r.get("padre_id"))
