"""Órdenes administrativas. Todas siguen el mismo camino, en `_orden`:

1. la perspectiva de quien ordena, en su propio nombre (nunca la de un personaje) y en el ámbito indicado:
   si no lo ve o no existe, `NoEncontrado`;
2. el permiso en ESE ámbito o en uno que lo contenga: si falta, `SinPermiso`, sin haber mirado el objeto;
3. el objeto, buscado solo entre lo que ve: si no está, `NoEncontrado`, exista o no;
4. la anotación en el registro ANTES de ejecutar (si no se puede anotar, no se ejecuta) y otra con el
   resultado;
5. si el escritor la rechaza, `OrdenNoAplicable` sin su texto, que puede nombrar cosas ocultas.
"""
from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import uuid
from dataclasses import replace
from datetime import date, datetime, timezone
from functools import partial
from typing import Any, BinaryIO, Callable, Collection, Iterable, Iterator, Mapping, NamedTuple, Sequence

from pydantic import ValidationError

from s9k_contrato import CONTRACT_VERSION
from s9k_contrato.comun import MENOS_RESTRICTIVO, AmbitoRef, ElementoRef, Etiqueta, NivelAmbito, NivelVisibilidad, TipoElemento as T, comparar_restriccion
from s9k_contrato.conocimiento import Claim
from s9k_contrato.ids import VAULT_ID_PATTERN, ambito_raiz, derive_id, prefijo_de, sesion_id
from s9k_contrato.publicacion import (
    Correction,
    CorrectionOp,
    Destinatario,
    EstadoRevelacion,
    FuenteRevelacion,
    Grupo,
    Membresia,
    ProcedenciaRevelacion,
    PublicationReceipt,
    PublicationState,
    Revelacion,
    Sesion,
    TipoDestinatario,
    grupo_id,
    materializar_concesiones,
    membresia_id,
    revelacion_id,
)
from s9k_contrato.web import ContextoLector, Permiso
from s9k_integracion.administracion_proveedores import AdministracionProveedores
from s9k_integracion.cola import ParadasSinVer
from s9k_integracion.errores import ErrorIntegracion, RegresoCambiado as RegresoYaEsOtro, SubidaPudoSustituir, SubidaRechazada, SubidaSinConfirmar
from s9k_integracion.escritor import EscritorCanonico, catalogo, fuentes, modelo as M
from s9k_integracion.escritor.alcance import (A_ALGUIEN, DE_FORMA_DIRECTA, Alcance, abiertas_sin_cita, con_todo_lo_suyo, dejan_de_leer, denegado_por,
                                              planificar_correccion, siguen_revelados, siguen_sin_verse, vale_tambien)
from s9k_integracion.escritor.catalogo import YA_EXISTE
from s9k_integracion.escritor.contexto import ETIQUETA_DE, POR_DECIDIR, Contexto, NoAplicable, clave_elemento, ref_de, volcar
from s9k_integracion.escritor.correcciones import ANTES_LA_POSTERIOR, EDITABLES, EN_OTRO_AMBITO
from s9k_integracion.escritor.estado import Borrador
from s9k_integracion.escritor.fuentes import CLASIFICACION_CAMBIADA
from s9k_integracion.escritor.lectura import registros_del_elemento, revelacion_de
from s9k_integracion.escritor.quien import QuienOrdena
from s9k_integracion.escritor.reclasificacion import InformeReclasificacion
from s9k_integracion.escritor.resolucion import RECLASIFICADO
from s9k_integracion.escritor.revelaciones import INDEBIDA, destinatario_de, generacion_libre, las_suyas
from s9k_integracion.escritor.visto import VISTA_CAMBIADA
from s9k_integracion.origenes import AdministracionOrigenes

from . import textos
from .acceso import Seleccion
from .autenticacion import Autenticacion
from .base import Base, motivo_valido
from .directorio import GESTION, AdministracionAccesos
from .errores import (AbiertasSinCita, AbiertoEnOtroAmbito, AbrirUnoAUno, AmbitoNoDisponible, AmbitoYaRegistrado, AplicadaEnParte, CierreSinVer,
                      ClasificacionCambiada, DeshacerAntesOtra, DeshacerSinVer, DocumentoMasReservado, ErrorLectura, FaltaDecidir, NoSePuedeDeshacer,
                      FaltanPiezas, HayMasPorDecidir, NadaQueProcesar,
                      NoDisponible, NoEncontrado, NoSePuedeCorregir, NoSePuedeSubir, OrdenNoAplicable, OtraParada, PeticionInvalida,
                      PudoSustituirse, RegresoCambiado, RevelacionNoAdmitida, SiguenRevelados, SinConfirmar, SinDestinatarios, SinPermiso, SoloVistaPrevia,
                      VistaCambiada)
from .instantanea import ETIQUETAS, Instantanea, Registro
from .proyeccion import DE_LO_QUE_PASO, NO_COINCIDEN, Proyeccion, es_deshacible, vista_ambito
from .salud import Sondas
from .servicio import ServicioLectura
from .trabajos import CANCELABLES, REANUDABLES, Trabajos
from .textos import (AL_REGISTRAR_MIEMBRO, AL_REGISTRAR_SESION, AL_REVELAR, ASIGNAR_DIRECCION,
                     CIERRE_DOCUMENTO, CONFIRMA_DOCUMENTO, FUSION_APARTE, FUSION_REVELA, NOMBRE_EN_TITULOS, NOMBRE_LIMITES, NOMBRE_SE_LEE, NOMBRE_SIN_COMPROBAR,
                     NOTAS_AJENAS, PRIMERA_SESION, QUEDA_SIN_CLASIFICAR, REVELADO_SIGUE,
                     SIGUEN_OCULTOS, SUSTITUYE_DECISIONES)
from .vista import DesdeUnaVista, de_una_boveda, del_sistema, todas_declaradas
from .vistas import (AlcanceView, AmbitoCreadoView, AmbitoView, CambiosView, DejaDeLeerView, DesaparecidoView, DeshacerView, ElementoVisible,
                     FragmentoView, GrupoView, IgualView,
                     CierreDescripcionView, IncidenciaView, LlegaView, ModeloSaludView,
                     RegistrarView, ReveladoAView, RevelarView, SesionView, SigueReveladoView, SigueSinVerseView,
                     NombreLegibleView, OmitidoView, ParadasView, PausaView, PiezaCerradaView, PiezaConNombreView, PiezaSinCitaView, PiezaView, ProcesarView,
                     ProgresoBovedaView,
                     ProgresoDocumentoView, RegresoView, SaludView, TrabajoView, ValeTambienView)

_CON_AMBITO = frozenset({T.nombre, T.alias, T.descripcion, T.evento})
_NOMBRES = frozenset({T.nombre, T.alias})
#: Lo que se clasifica solo. Una descripción va con otras (`que_cambia_descripcion`); un nombre, con aquello en lo que se lee.
_SOLAS = frozenset({T.entidad, T.afirmacion, T.evento, T.equivalencia_identidad, T.evidencia})
_CLASIFICABLES = _CON_AMBITO | {T.entidad, T.afirmacion, T.equivalencia_identidad, T.evidencia, T.documento}       # un fragmento: `decidir_fragmento`

#: Lo que se puede retirar: su tipo, por el prefijo del id.
_RETIRABLES = {"ent": T.entidad, "clm": T.afirmacion, "idn": T.equivalencia_identidad}
#: Lo que nombra una entidad y no se muestra sin ella.
_DE_ENTIDAD = ((M.AFIRMACION, "referidos"), (M.EVENTO, "referidos"), (M.EQUIVALENCIA, "entidades"))
#: Del uso de UNA bóveda, todo lo que se da: con una cuenta de llamadas se sabría cuántos trabajos ha habido.
#: Y sin afinar: con la cifra exacta se sabría, sumando, qué llamadas son suyas. De cada una, (partes, paso): partes en que se cuenta su
#: unidad y de cuántas en cuántas se redondea. Tokens al millar, coste al céntimo y tiempo al minuto.
_CONSUMO = {"tokens_entrada": (1, 1000), "tokens_salida": (1, 1000), "coste_eur": (100, 1), "pared_s": (1, 60)}

_DIA = 86400

#: Órdenes de `AdministracionProveedores` que se ofrecen. `construir`, `politica` y `configuracion` no: son del motor.
CONSULTAS_PROVEEDORES = frozenset({"listar", "ver", "ajustes", "auditoria", "coste_maximo_prueba", "uso", "resumen_uso"})
CAMBIOS_PROVEEDORES = frozenset({
    "alta", "editar", "baja", "permitir_externos", "activar", "guardar_credencial", "borrar_credencial", "aceptar_privado",
    "retirar_privado", "autorizar_en_evaluacion", "retirar_de_evaluacion", "seleccionar", "probar"})
#: Las de `AdministracionOrigenes` (Nextcloud). Subir un documento no es de ellas: va con `subir_documento`. `probar` y `listar_bovedas` se conectan.
CONSULTAS_ORIGENES = frozenset({"listar", "ver", "auditoria", "listar_bovedas"})
CAMBIOS_ORIGENES = frozenset({"alta", "guardar_credencial", "borrar_credencial", "baja", "probar", "admitir_subidas"})


#: Lo que tiene nivel propio y se enseña al cerrar un documento. Los fragmentos se enseñan por sus citas.
_CON_NIVEL = (M.EVIDENCIA, M.AFIRMACION, M.EVENTO, M.EQUIVALENCIA, M.DESCRIPCION, M.NOMBRE, M.ENTIDAD)
_RECHAZOS: dict[str, type[OrdenNoAplicable]] = {
    CLASIFICACION_CAMBIADA: ClasificacionCambiada, YA_EXISTE: AmbitoYaRegistrado, VISTA_CAMBIADA: VistaCambiada,
    RegresoYaEsOtro.codigo: RegresoCambiado, INDEBIDA: RevelacionNoAdmitida}
#: Con uno de estos se puede dar alguna corrección; cuál exige cada una lo dice `Proyeccion.correccion`.
_DE_CORREGIR = frozenset({Permiso.clasificar, Permiso.dirigir})
#: Veces que se reenvía una orden de visibilidad porque lo publicado cambió sin que cambiase lo que ve quien la da.
REENVIOS = 3
#: (piezas, objetivos, cambio): una corrección de una orden de visibilidad.
Paso = tuple[list[str], list[str], dict[str, Any]]
#: Lo que se decide, como lo ve quien ordena: por clave, su texto con su nivel, y los registros que hay detrás.
Vista = dict[str, tuple[str, frozenset[str]]]


class _Deja(NamedTuple):
    """Lo que una orden abre y no se verá, lo que cierra y alguien seguirá leyendo, lo revelado que alguien dejará de leer, las otras a las que
    alcanza, y las citas que abre y no se leerán por lo que tienen encima."""

    sin_cita: Sequence[PiezaSinCitaView] = ()
    siguen: Sequence[SigueReveladoView] = ()
    dejan: Sequence[DejaDeLeerView] = ()
    vale: Sequence[ValeTambienView] = ()
    tapan: Sequence[SigueSinVerseView] = ()

    @classmethod
    def de(cls, v: AlcanceView) -> _Deja:
        return cls(v.sin_cita, v.siguen_revelados, v.dejan_de_leer, v.vale_tambien, v.siguen_sin_verse)

    def en_la_vista(self) -> dict[str, Any]:
        return {"sin_cita": list(self.sin_cita), "siguen_revelados": list(self.siguen), "dejan_de_leer": list(self.dejan),
                "vale_tambien": list(self.vale), "siguen_sin_verse": list(self.tapan)}


def _rechazo(codigos: list[str]) -> OrdenNoAplicable:
    """El error de ese rechazo: uno propio si se puede explicar sin nombrar nada; si no, el general. Los códigos, al registro."""
    e = next((_RECHAZOS[c] for c in codigos if c in _RECHAZOS), OrdenNoAplicable)()
    e.codigos = codigos                                       # type: ignore[attr-defined]
    return e


def _huella_sin_cita(xs: Sequence[PiezaSinCitaView] = (), siguen: Sequence[SigueReveladoView] = (), dejan: Sequence[DejaDeLeerView] = (),
                     vale: Sequence[ValeTambienView] = (), tapan: Sequence[SigueSinVerseView] = ()) -> str:
    """De un `_Deja`. Vacía, si no hay nada que enseñar."""
    return M.huella("sin cita", *(x.model_dump_json() for x in xs), "siguen", *(x.model_dump_json() for x in siguen), "dejan",
                    *(x.model_dump_json() for x in dejan), "vale", *(x.model_dump_json() for x in vale), "tapan",
                    *(x.model_dump_json() for x in tapan)) if xs or siguen or dejan or vale or tapan else ""


def _ids_en(v: Any) -> Iterator[str]:
    """Los identificadores que hay en un valor, a cualquier profundidad."""
    if isinstance(v, dict):
        v = list(v.values())
    if isinstance(v, list):
        for x in v:
            yield from _ids_en(x)
    elif isinstance(v, str) and prefijo_de(v) is not None:
        yield v


def _textos(*xs: Any) -> bool:
    return all(isinstance(x, str) and x for x in xs)


def _ident(f: Callable[..., str], *partes: Any) -> str:
    """Con un ámbito o una bóveda que no lo son, lo mismo que si no existieran."""
    try:
        return f(*partes)
    except ValueError:
        raise NoEncontrado from None


def _nombre_valido(x: Any) -> str:
    if not isinstance(x, str) or not 0 < len(x.strip()) <= 200:
        raise PeticionInvalida
    return " ".join(x.split())


def _dia(x: Any) -> float | None:
    """Un día, o su medianoche UTC, en ISO 8601. Con otra hora o zona, no."""
    if x is None:
        return None
    if not isinstance(x, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(T00:00(:00)?(Z|[+]00:00))?", x):
        raise PeticionInvalida
    try:
        return datetime.fromisoformat(x[:10]).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        raise PeticionInvalida from None


def _iso(t: float | None) -> str | None:
    return None if t is None else datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")


def _periodo(*instantes: Any) -> None:
    if any(x is not None and type(x) not in (int, float) for x in instantes):
        raise PeticionInvalida


@contextlib.contextmanager
def _sin_detalles() -> Iterator[None]:
    """Un rechazo del escritor o de la ingesta: al registro va su código; a quien ordena, que no se pudo."""
    try:
        yield
    except (NoAplicable, ErrorIntegracion, ValueError) as e:
        orden = OtraParada() if isinstance(e.__cause__, ParadasSinVer) else _rechazo([str(getattr(e, "codigo", type(e).__name__))])
        raise orden from None


@contextlib.contextmanager
def _rechazo_al_deshacer() -> Iterator[None]:
    """Sin un error propio, el mismo que si afectara a algo que no ve: no dice qué lo impide."""
    try:
        yield
    except OrdenNoAplicable as e:
        if type(e) is not OrdenNoAplicable:
            raise
        otro = NoSePuedeDeshacer()
        otro.codigos = getattr(e, "codigos", [])              # type: ignore[attr-defined]
        raise otro from None


class _Contexto:
    def __init__(self, b: Instantanea | None, p: Proyeccion | None, vault_id: str | None, ambito_id: str | None, persona_id: str, nombre: str) -> None:
        self.b, self.p, self.vault_id, self.ambito_id, self.persona_id, self.nombre = b, p, vault_id, ambito_id, persona_id, nombre
        self.solicitar: Callable[[], None] = lambda: None
        self.solicitada = False
        self.consta: bool | None = None                      # si lo último que se mandó al escritor está publicado; None: no se sabe
        self.objeto: str | None = None                       # id que se conoce al ejecutar
        self.sustituidas: set[str] = set()                   # con una decisión anterior que esta orden ha cambiado
        self.tras: list[str] = []                            # correcciones de visibilidad que esta orden ya ha aplicado
        self.pasos: list[Paso] = []                          # las que le quedan; la primera es la que se está mandando


#: Los objetivos de una corrección, sus datos y lo que deja de mostrarse además de lo que cambia.
_Preparada = tuple[list[str], dict[str, Any], list[ElementoVisible]]


class _PorMandar(NamedTuple):
    """Sin `objetivos`, no hay nada que hacer. `huella`: de lo que ve quien ordena."""

    objetivos: list[str]
    payload: dict[str, Any]
    vista: Any
    revision: int
    huella: str


#: Con lo publicado hoy, lo que hay que registrar y lo que cuenta de ello para saber si algo ha cambiado.
_PorRegistrar = Callable[[_Contexto, Contexto], tuple[Any, tuple[Any, ...]]]
_ORDEN_MAXIMO = 1_000_000

#: Desactivado: se activa quitándolo de aquí, cuando lo aprueben la revisión y la segunda parte de la prueba del Equipo A.
_SOLO_VISTA_PREVIA = frozenset({CorrectionOp.fusionar})


class _PorCorregir(NamedTuple):
    objetivos: list[str]
    payload: dict[str, Any]
    vista: CambiosView
    revision: int


def _es_la_que_vio(version: str | None, hay: bool, ahora: str | None) -> None:
    """Antes de cambiar una sesión o una membresía: `version`, la que tenía al abrir el formulario; `None`, que no existía."""
    if hay and (version is None or version != ahora) or not hay and version is not None:
        raise VistaCambiada


def _consumo(*rs: Mapping[str, Any]) -> dict[str, Any]:
    """La suma, redondeada. En `menos_de`, las cantidades que no llegan a la unidad: se dan como la unidad entera, nunca como cero."""
    res: dict[str, Any] = {"menos_de": []}
    for k, (partes, paso) in _CONSUMO.items():
        n = sum(r.get(k) or 0 for r in rs) * partes / paso
        if 0 < n < 1:
            res["menos_de"].append(k)
            n = 1
        n = int(n + 0.5) * paso
        res[k] = n / partes if partes > 1 else n
    return res


@todas_declaradas
class ServicioOrdenes(DesdeUnaVista):
    """Las órdenes de una bóveda se piden con `en(seleccion)`; las del sistema, directamente. Cada una declara de cuáles es."""

    def __init__(self, lectura: ServicioLectura, escritor: EscritorCanonico, base: Base, *, trabajos: Trabajos | None = None,
                 proveedores: AdministracionProveedores | None = None, origenes: AdministracionOrigenes | None = None,
                 reloj: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._lectura, self._escritor, self._b, self._reloj = lectura, escritor, base, reloj
        self._trabajos, self._proveedores, self._origenes, self._cuentas = trabajos, proveedores, origenes, Autenticacion(base)
        self._accesos, self._sondas = AdministracionAccesos(base, lectura), Sondas()

    # ------------------------------------------------------------- camino común
    def _autorizar(self, persona_id: str, vault_id: str, ambito_id: str, permiso: Permiso | frozenset[Permiso]) -> _Contexto:
        """`permiso`: ese, o cualquiera de esos."""
        pedidos = {permiso} if isinstance(permiso, Permiso) else permiso
        if not isinstance(ambito_id, str) or not isinstance(persona_id, str):
            raise PeticionInvalida
        b, lector, p, _ = self._lectura.perspectiva(vault_id, persona_id, Seleccion(ambito_id=ambito_id))
        if not any(p_ in lector.ctx.permisos_por_ambito.get(a, ()) for a in lector.ctx.cadena() for p_ in pedidos):
            raise SinPermiso
        return _Contexto(b, p, vault_id, ambito_id, persona_id, self._cuentas.nombre_de(persona_id))

    def _gestionar(self, persona_id: str, vault_id: str, ambito_id: str, permiso: Permiso | frozenset[Permiso]) -> _Contexto:
        if not isinstance(ambito_id, str) or not isinstance(persona_id, str):
            raise PeticionInvalida
        self._accesos.exigir(persona_id, vault_id, ambito_id, {permiso} if isinstance(permiso, Permiso) else permiso)
        return _Contexto(self._lectura.publicado(vault_id, respaldo=True), None, vault_id, ambito_id, persona_id, self._cuentas.nombre_de(persona_id))

    def _del_sistema(self, persona_id: str) -> _Contexto:
        self._cuentas.exigir_sistema(persona_id)
        return _Contexto(None, None, None, None, persona_id, self._cuentas.nombre_de(persona_id))

    def _anotar(self, persona_id: str, accion: str, resultado: str, **kw: Any) -> None:
        with self._b.cambiar() as c:
            self._b.anotar(c, persona_id, accion, resultado=resultado, **kw)

    @contextlib.contextmanager
    def _orden(self, persona_id: str, vault_id: str | None, ambito_id: str | None, permiso: Permiso | frozenset[Permiso] | None, accion: str,
               objeto: str | None, *, motivo: str, gestion: bool = False, **detalle: Any) -> Iterator[_Contexto]:
        """Autoriza y, al salir, deja constancia del resultado: toda orden «solicitada» tiene su cierre, con el mismo número de
        orden. Dentro: buscar el objeto, `solicitar` y ejecutar.
        `gestion`: órdenes que no tocan contenido; basta administrar el ámbito, sin pertenecer a él, y no hay proyección.
        Sin `permiso`: las que valen para todas las bóvedas; hay que administrar el sistema."""
        numero, cx = uuid.uuid4().hex, None

        def cerrar(resultado: str, **mas: Any) -> None:
            pedida = cx is not None and cx.solicitada
            self._anotar(persona_id, accion, resultado, vault_id=vault_id, ambito_id=ambito_id, objeto=(cx.objeto if cx else None) or objeto,
                         orden=numero, **({} if pedida else {"motivo": motivo}), **mas)
        try:
            cx = self._del_sistema(persona_id) if permiso is None else \
                self._gestionar(persona_id, vault_id, ambito_id, permiso) if gestion else \
                self._autorizar(persona_id, vault_id, ambito_id, permiso)

            def solicitar() -> None:
                if not cx.solicitada:
                    self._anotar(persona_id, accion, "solicitada", vault_id=vault_id, ambito_id=ambito_id, objeto=objeto, orden=numero,
                                 motivo=motivo, **detalle)
                    cx.solicitada = True
            cx.solicitar = solicitar
            yield cx
        except (NoEncontrado, SinPermiso):
            # Sin bóveda, ámbito, objeto ni motivo: quien administra un ámbito no debe enterarse por aquí de qué se buscaba.
            self._anotar(persona_id, accion, "denegada", orden=numero)
            raise
        except OrdenNoAplicable as e:
            cerrar("rechazada", codigos=getattr(e, "codigos", []),
                   **({"aplicadas": len(e.aplicadas), "pendientes": len(e.pendientes), "sin_confirmar": len(e.sin_confirmar)}
                      if isinstance(e, AplicadaEnParte) else {}))
            raise
        except SinConfirmar as e:
            cerrar("sin_confirmar", codigos=[type(e).__name__])
            raise
        except ErrorLectura as e:
            if cx is not None and cx.solicitada:
                cerrar("rechazada", codigos=[type(e).__name__])
            raise
        except BaseException as e:
            dudosa = cx is not None and cx.solicitada and cx.consta is not False
            cerrar("sin_confirmar" if dudosa else "fallida", error=type(e).__name__)
            if dudosa and isinstance(e, Exception):
                raise SinConfirmar from e
            raise
        try:
            cerrar("hecha")
        except sqlite3.Error as e:                           # se ejecutó y no se puede anotar: queda «solicitada», sin cierre
            raise SinConfirmar from e

    @staticmethod
    def _exigir(r: PublicationReceipt) -> None:
        if r.state != PublicationState.publicado:
            e = _rechazo(sorted({str(x.code) for x in r.rejected}))
            raise e

    def _corregir(self, cx: _Contexto, op: CorrectionOp, objetivos: Sequence[str], payload: dict[str, Any], motivo: str,
                  deshace: str | None = None) -> None:
        cx.consta = False
        c, lectores = self._correccion(cx, op, objetivos, payload, motivo, deshace), self._lectores(cx)
        cx.solicitar()
        r = self._ejecutar(cx, lambda: self._escritor.apply_correction(c, lectores=lectores), M.CORRECCION, c.correction_id)
        if op == CorrectionOp.cambiar_visibilidad:
            cx.tras.append(c.correction_id)
        cx.sustituidas |= {*((r.get("decisiones_sustituidas") or ()) if isinstance(r, dict) else r.decisiones_sustituidas)}      # type: ignore[union-attr]

    def _lectores(self, cx: _Contexto) -> list[ContextoLector]:
        """Con qué ojos mira quien ordena. A quien ya se ha autorizado nunca le falta al menos uno: que no haya es un fallo nuestro, no algo que
        el escritor rechace, y en el registro consta como «fallida». Por eso no es un `ValueError`, que contaría como rechazo."""
        res = self._lectura.lectores(cx.b, cx.persona_id)
        if not res:
            raise RuntimeError("quien ordena no alcanza ningún ámbito: no se manda la orden")
        return res

    def _alcance_de(self, cx: _Contexto, op: CorrectionOp, objetivos: Sequence[str], payload: dict[str, Any]) -> Alcance:
        """Qué haría esa corrección, sin escribirla y sin contar nada que quien ordena no vea."""
        return self._escritor.alcance_de(self._correccion(cx, op, objetivos, payload, "consulta"), lectores=self._lectores(cx))

    def _correccion(self, cx: _Contexto, op: CorrectionOp, objetivos: Sequence[str], payload: dict[str, Any], motivo: str,
                    deshace: str | None = None) -> Correction:
        return Correction(
            schema_version=CONTRACT_VERSION, correction_id=self._id_nuevo(cx), vault_id=cx.vault_id, op=op, target_ids=list(objetivos),
            payload=payload, reason_es=motivo_valido(motivo), author=cx.nombre, undo_of=deshace, created_at=self._reloj())

    def _ejecutar(self, cx: _Contexto, mandar: Callable[[], PublicationReceipt], etiqueta: str, ident: str,
                  contenido: str | None = None) -> PublicationReceipt | Registro:
        """Si falla, se mira lo publicado y no la respuesta: pudo aplicarse y perderse la confirmación. Devuelve el recibo o, si se
        perdió, lo que quedó publicado. `contenido`: el que tiene que tener, si ya podía existir con otro."""
        cx.consta = None
        try:
            r = mandar()
        except Exception:
            cx.consta, publicado = self._consta(cx.vault_id, etiqueta, ident)
            if contenido is not None and cx.consta:
                cx.consta = publicado.get("contenido") == contenido
            if cx.consta:
                return publicado
            raise
        cx.consta = r.state == PublicationState.publicado
        self._exigir(r)
        return r

    @staticmethod
    def _id_nuevo(cx: _Contexto) -> str:
        return derive_id("cor", cx.vault_id, uuid.uuid4().hex)

    def _consta(self, vault_id: str, etiqueta: str, ident: str) -> tuple[bool | None, Registro]:
        """¿Quedó publicada? None si ahora mismo no se puede saber. Y con qué."""
        try:
            b = self._lectura.publicado(vault_id)
        except Exception:  # noqa: BLE001 - se está atendiendo otro fallo
            return None, {}
        r = b.nodo(etiqueta, ident) if b is not None else None
        return None if b is None else r is not None, r or {}

    def _visibilidad(self, cx: _Contexto, pasos: Iterable[Paso], mirar: Callable[[_Contexto], Vista], motivo: str) -> None:
        """Manda cada paso diciendo qué revisión se comparó. Si el escritor avisa de que algo ha cambiado, se vuelve a mirar: si quien
        ordena vería lo mismo, se reenvía sin decirle nada (lo que cambió no lo ve, y contárselo lo delataría); si no, `VistaCambiada`."""
        revision, quedan, cx.pasos = cx.b.revision, REENVIOS, list(pasos)
        while cx.pasos:
            _, objetivos, cambio = cx.pasos[0]
            vista = {"revision": revision, "tras": list(cx.tras)}
            try:
                self._corregir(cx, CorrectionOp.cambiar_visibilidad, objetivos, {**cambio, "vista": vista}, motivo)
            except VistaCambiada:
                ahora = self._autorizar(cx.persona_id, cx.vault_id, cx.ambito_id, Permiso.clasificar)
                if not self._ve_lo_mismo(cx, ahora, mirar(cx), mirar(ahora)):
                    raise
                if not quedan:
                    raise NoDisponible from None
                quedan, revision = quedan - 1, ahora.b.revision
                continue
            cx.pasos.pop(0)

    def _ve_lo_mismo(self, cx: _Contexto, ahora: _Contexto, antes: Vista, despues: Vista) -> bool:
        """Lo que ya han cambiado los pasos anteriores de esta orden no cuenta, salvo que otra persona lo haya vuelto a clasificar."""
        aplicadas = [r for i in cx.tras if (r := ahora.b.nodo(M.CORRECCION, i)) is not None]
        cambios = [json.loads(r["cambios"]) for r in aplicadas]
        suyos = {x[1] for c in cambios for x in (*c["altas"], *c["cambios"])}
        tocadas = {k for v in (antes, despues) for k, (_, ids) in v.items() if ids & suyos}
        if {k: v for k, v in antes.items() if k not in tocadas} != {k: v for k, v in despues.items() if k not in tocadas}:
            return False
        ids = {i for k in tocadas if k in antes for i in antes[k][1]}
        if any(not despues[k][1] <= ids for k in tocadas if k in despues):       # otra copia, que nadie ha decidido
            return False
        claves = {r["elemento_clave"] for i in ids for e in (*_CON_NIVEL, M.FRAGMENTO) if (r := ahora.b.nodo(e, i)) is not None}
        propias = {r["revision"] for r in aplicadas}
        historial = self._lectura.ensayar(cx.vault_id, lambda b: b.buscar(M.CLASIFICACION, "elemento_clave", sorted(claves))) if claves else []
        return not any(x["revision"] > cx.b.revision and x["revision"] not in propias and x["registro_id"] in ids
                       for x in historial)                   # de otro registro con el mismo nombre, que no ve, nada

    @staticmethod
    def _mirar(cx: _Contexto, e: ElementoRef) -> Vista:
        """El elemento con el nivel de los registros que ve. Si ya no ve ninguno, para esa persona no existe."""
        if not cx.p.ve_elemento(e, cx.ambito_id):
            raise NoEncontrado
        rs = sorted((r["id"], cx.p.nivel_visto(ETIQUETA_DE[e.tipo], r), bool(r.get("hereda_de") or r.get("cautela_de")))
                    for r in registros_del_elemento(cx.b, e) if r["ambito_id"] == cx.ambito_id and cx.p.ve_registro(ETIQUETA_DE[e.tipo], r["id"]))
        return {clave_elemento(e): (json.dumps([cx.p.texto(e), rs]), frozenset(i for i, _, _ in rs))}

    @staticmethod
    def _mirar_fragmentos(vs: Iterable[FragmentoView | None]) -> Vista:
        return {x.elemento.id: (x.model_dump_json(), frozenset({x.elemento.id})) for v in vs if v is not None
                for x in (v.fragmento, *v.citas, *v.afirmaciones)}

    def _aplicar(self, cx: _Contexto, todas: Sequence[str], pasos: Sequence[Paso], mirar: Callable[[_Contexto], Vista], motivo: str) -> None:
        """Varias correcciones seguidas. Cada una es atómica; el conjunto, no."""
        try:
            self._visibilidad(cx, pasos, mirar, motivo)
        except Exception as e:  # noqa: BLE001 - también una caída de la base
            consta = cx.consta
            if not cx.tras and consta is False:
                raise                                        # no se ha aplicado nada
            dudosas = list(cx.pasos[0][0]) if consta is None else []
            pendientes = [x for ps, _, _ in cx.pasos for x in ps if x not in dudosas]
            parte = AplicadaEnParte([x for x in todas if x not in {*pendientes, *dudosas}], pendientes, dudosas)
            parte.codigos = getattr(e, "codigos", [type(e).__name__])      # type: ignore[attr-defined]
            raise parte from None

    @staticmethod
    def _reserva(n: NivelVisibilidad) -> tuple[int, str]:
        """Para ordenar de más a menos reservado."""
        return -sum((m, n) in MENOS_RESTRICTIVO for m in NivelVisibilidad), n.value

    # ------------------------------------------------------------- clasificación
    @staticmethod
    def _nivel(nivel: str) -> NivelVisibilidad:
        try:
            n = NivelVisibilidad(nivel)
        except ValueError:
            raise PeticionInvalida from None
        if n == NivelVisibilidad.pendiente_clasificacion:
            raise PeticionInvalida                           # clasificar es elegir un nivel
        return n

    @staticmethod
    def _con_nivel(cx: _Contexto, e: ElementoRef, n: NivelVisibilidad) -> dict[str, Any]:
        return {"nivel": n.value, **({"elementos": [e.model_dump(mode="json")], "ambito_id": cx.ambito_id} if e.tipo in _CON_AMBITO else {})}

    def _clasificar(self, cx: _Contexto, e: ElementoRef, n: NivelVisibilidad, piezas: Mapping[str, str] | None, motivo: str,
                    vista: str | None = None) -> NombreLegibleView | AlcanceView:
        payload = self._con_nivel(cx, e, n)
        if e.tipo in _NOMBRES:
            return self._clasificar_nombre(cx, e, n, piezas or {}, payload, motivo, vista)
        if piezas:
            raise PeticionInvalida
        cierre = self._al_cerrar(cx, e.id, n) if e.tipo == T.documento else None
        if cierre is not None and (cierre.confirma or cierre.cerradas or cierre.siguen_revelados or cierre.dejan_de_leer) and vista != cierre.huella:
            raise CierreSinVer
        # Como `visto._abre`, también con uno que no se compara, que deja de cerrarlo a quien ve ese. Salvo de «pendiente» a «denegado», que
        # allí cuenta como abrirlo y aquí no: lo cierra, y lo que cambia con él lo mira `_al_cerrar`.
        se_abre = e.tipo == T.documento and comparar_restriccion(n, NivelVisibilidad(cx.b.nodo(M.DOCUMENTO, e.id)["nivel"])) not in ("igual", "mayor")
        pasos, deja, suya = [([e.id], [e.id], payload)], None, None
        if e.tipo == T.descripcion:
            d = self._al_cambiar_descripcion(cx, e, n)
            if vista != d.huella:
                raise VistaCambiada
            deja = _Deja(d.sin_cita, d.siguen_revelados, d.dejan_de_leer)
        elif e.tipo in _SOLAS and vista is not None:
            suya = self._al_abrir(cx, e, n)
            if vista != (suya.huella or ""):
                raise VistaCambiada
            deja = _Deja.de(suya)

        def mirar(c: _Contexto) -> Vista:
            v = self._mirar(c, e)
            if suya is not None:                             # lo que no se verá y, de una identidad, los que dicen lo mismo
                v["suya"] = ((suya if c is cx else self._al_abrir(c, e, n)).huella or "", frozenset())
            elif deja is not None:
                v["sin cita"] = (_huella_sin_cita(*(deja if c is cx else self._deja(c, pasos))), frozenset())
            if cierre is not None:
                ahora = cierre if c is cx else self._al_cerrar(c, e.id, n)
                v["cierre"] = (ahora.huella if ahora is not None else "", frozenset())
            if se_abre:                                      # cuenta lo que contiene, también si algo de ello se cierra
                v |= {f"{lector.ctx.ambito_activo_id}|{de}|{i}": (como, frozenset({i})) for lector, p in self._alcances(c)
                      for (de, i), como in p.lo_de_un_documento(e.id).items()}
            return v
        self._visibilidad(cx, pasos, mirar, motivo)
        return self._alcance(cx, cierre, deja=deja or _Deja()).model_copy(
            update={"iguales": suya.iguales, "tambien": suya.tambien} if suya is not None else {})

    # ............................................................. lo que cambia además del elemento
    @staticmethod
    def _sustituidas(cx: _Contexto, ids: Iterable[str], salvo: Collection[str] = ()) -> list[ElementoVisible]:
        """Las que ve, tal como las veía antes de la orden. `ids`: «etiqueta id», como los da el escritor; una entidad y su acontecimiento tienen el
        mismo id. `salvo`: lo que la propia orden decide, igual."""
        rs = [r for x in sorted(set(ids) - set(salvo)) for e, i in [x.split()]
              if e in (*_CON_NIVEL, M.FRAGMENTO) and (r := cx.b.nodo(e, i)) is not None and cx.p.ve_registro(e, i)]
        return cx.p.visibles(ref_de(r) for r in rs)

    def _deja(self, cx: _Contexto, pasos: Sequence[Paso]) -> _Deja:
        """Lo que esa orden abre y no se verá, y lo que cierra y alguien seguirá leyendo, según el propio escritor: todos sus pasos sobre un
        borrador que nunca se escribe, porque uno puede abrir o cerrar la cita de lo que abre otro. Si no se puede dar, nada: lo dirá la orden."""
        def ensayo(hoy: Contexto) -> None:
            for _, objetivos, cambio in pasos:
                planificar_correccion(hoy, self._correccion(cx, CorrectionOp.cambiar_visibilidad, objetivos, cambio, "consulta"))
        try:
            return self._ensayada(cx, ensayo)
        except (NoAplicable, ErrorIntegracion, ValueError):
            return _Deja()

    def _ensayada(self, cx: _Contexto, planificar: Callable[[Contexto], None]) -> _Deja:
        lectores = tuple(self._lectores(cx))

        def ensayo(b: Borrador) -> tuple[dict[str, Any], ...]:
            hoy = Contexto(b, self._reloj())
            hoy.lectores = lectores
            planificar(hoy)
            return abiertas_sin_cita(hoy), denegado_por(hoy), siguen_revelados(hoy), dejan_de_leer(hoy), vale_tambien(hoy), siguen_sin_verse(hoy)
        sin_cita, denegado, siguen, dejan, vale, tapan = self._lectura.ensayar(cx.vault_id, ensayo)
        return _Deja(cx.p.sin_cita(sin_cita, (), denegado), self._siguen(cx, siguen), self._dejan(cx, dejan), self._vale(cx, vale),
                     self._tapan(cx, tapan))

    def _siguen(self, cx: _Contexto, de: Mapping[str, Sequence[str]]) -> list[SigueReveladoView]:
        """Lo que dice el escritor que alguien sigue leyendo solo porque se le reveló (`Alcance.siguen_revelados`: «etiqueta id» -> a quiénes), con las
        revelaciones que podría anular quien ordena. Se mira también en las partidas que cuelgan del ámbito: de allí son quienes juegan, y allí
        se sabe cómo se llaman. Si no dirige donde se reveló, se le dice una sola vez, y no si fue a un personaje o a una cuenta."""
        ps, res = [cx.p, *(p for _, p in self._alcances(cx))] if de else [], []
        for clave, quienes in de.items():
            suyos = []
            for quien in sorted({A_ALGUIEN if x == DE_FORMA_DIRECTA else x for x in quienes}):
                vs = [v for p in ps if (v := p.revelado_a(clave, quien)) is not None]
                if vs:
                    por = {x.revelacion_id: x for v in vs for x in v.revelaciones}
                    suyos.append(ReveladoAView(quien_es=next((v.quien_es for v in vs if v.quien_es != textos.A_ALGUIEN), textos.A_ALGUIEN),
                                               revelaciones=[por[k] for k in sorted(por)]))
            pieza = next((v for p in ps if (v := p.pieza(clave)) is not None), None)
            if pieza is not None and suyos:
                res.append(SigueReveladoView(elemento=pieza.elemento, texto_es=pieza.texto_es, quienes=sorted(
                    suyos, key=lambda v: (v.quien_es, v.model_dump_json()))))
        return sorted(res, key=lambda v: (v.elemento.tipo.value, v.texto_es, clave_elemento(v.elemento)))

    def _dejan(self, cx: _Contexto, de: Mapping[str, Iterable[str]]) -> list[DejaDeLeerView]:
        """Lo que alguien deja de leer (`Alcance.dejan_de_leer`: «etiqueta id» -> a quiénes), mirando donde `_siguen`. De las citas, la misma
        frase de documentos que no ve quien ordena, una vez."""
        ps, res, enteras = [cx.p, *(p for _, p in self._alcances(cx))] if de else [], {}, set(con_todo_lo_suyo(de))
        for clave, quienes in de.items():
            pieza = next((v for p in ps if (v := p.pieza(clave)) is not None), None)
            if pieza is None:
                continue
            suyo = pieza.elemento.tipo != T.evidencia or any(p.documento_de(pieza.elemento.id) is not None for p in ps)
            de_quien = {next((n for p in ps if (n := p.quien_es(x)) != textos.A_ALGUIEN), textos.A_ALGUIEN) for x in quienes}
            res.setdefault((pieza.texto_es, clave if suyo else ""), (pieza, set()))[1].update(de_quien)
        for texto, i in [k for k in res if not k[1]]:        # como en `Proyeccion._citas`
            if (con := min((k for k in res if k[0] == texto and k[1].startswith(M.EVIDENCIA)), default=None)) is not None:
                res[con][1].update(res.pop((texto, i))[1])
        return [DejaDeLeerView(elemento=v.elemento, texto_es=v.texto_es, quienes=sorted(ns), con_todo_lo_suyo=k[1] in enteras)
                for k, (v, ns) in sorted(res.items(), key=lambda x: x[0])]

    def _vale(self, cx: _Contexto, de: Mapping[str, str]) -> list[ValeTambienView]:
        """A qué otras alcanza (`Alcance.vale_tambien`), mirando donde `_siguen`: una puede ser de una partida que cuelga del ámbito."""
        ps = [cx.p, *(p for _, p in self._alcances(cx))] if de else []
        res = [next((v for p in ps if (v := p.tambien_vale(clave, que)) is not None), None) for clave, que in de.items()]
        return sorted((v for v in res if v is not None), key=lambda v: (v.que, v.texto_es, clave_elemento(v.elemento)))

    def _tapan(self, cx: _Contexto, de: Mapping[str, Sequence[str]]) -> list[SigueSinVerseView]:
        """Las que se abren y no se leerán (`Alcance.siguen_sin_verse`), mirando donde `_siguen`."""
        ps = [cx.p, *(p for _, p in self._alcances(cx))] if de else []
        res = [next((v for p in ps if (v := p.sigue_sin_verse(clave, tapan)) is not None), None) for clave, tapan in de.items()]
        return sorted((v for v in res if v is not None), key=lambda v: (v.texto_es, v.elemento.id))

    def _ya_visto(self, cx: _Contexto, pasos: Sequence[Paso], vista: str | None) -> _Deja:
        """En una orden de varias piezas, los niveles se eligen al darla: lo que no se verá, y lo que alguien seguirá leyendo, se enseña entonces y se
        repite con su huella. Si al repetirla se han elegido otros y ya no hay nada que enseñar, se da."""
        res = self._deja(cx, pasos) if vista is not None else _Deja()
        if (huella := _huella_sin_cita(*res)) and vista != huella:
            raise AbiertasSinCita(res.sin_cita, huella, *res[1:])
        return res

    @de_una_boveda
    def que_abre(self, persona_id: str, vault_id: str, ambito_id: str, elemento: ElementoRef, nivel: str) -> AlcanceView:
        """De lo que se clasifica solo: si con ese nivel quedaría abierto y sin verse (`sin_cita`), o cerrado y alguien lo seguiría leyendo porque
        se le reveló (`siguen_revelados`; de una cita, lo que se dice con ella), o lo dejaría de leer (`dejan_de_leer`), si es una cita que no se leerá por lo que
        tiene encima (`siguen_sin_verse`), o si vale para otras (`vale_tambien`); de una identidad, los otros enlaces que dicen lo mismo
        (`iguales`): cuáles cambiarían con ella y cuáles seguirían como están; y de un evento, su lugar o su fecha, lo que se cerraría de otros que
        hoy son uno con él (`tambien`). Solo lo que ve; que haya más no se nota. Su `huella`, si la hay, es de todo ello y se devuelve en
        `clasificar`."""
        n = self._nivel(nivel)
        if not isinstance(elemento, ElementoRef) or elemento.tipo not in _SOLAS:
            raise PeticionInvalida
        for _ in range(REENVIOS):
            cx = self._autorizar(persona_id, vault_id, ambito_id, Permiso.clasificar)
            if cx.p.ve_elemento(elemento, ambito_id) is False:
                raise NoEncontrado
            with contextlib.suppress(VistaCambiada):         # se ha publicado algo entretanto
                return self._al_abrir(cx, elemento, n)
        raise NoDisponible

    def _al_abrir(self, cx: _Contexto, e: ElementoRef, n: NivelVisibilidad) -> AlcanceView:
        deja = self._deja(cx, [([e.id], [e.id], self._con_nivel(cx, e, n))])
        if e.tipo != T.equivalencia_identidad:
            tambien, huella = self._tambien(cx, e, n) if e.tipo == T.evento else [], _huella_sin_cita(*deja)
            if tambien:
                huella = M.huella("también", *(x.model_dump_json() for x in tambien), "sin cita", huella)
            return AlcanceView(huella=huella or None, tambien=tambien, **deja.en_la_vista())
        with _sin_detalles():
            a = self._alcance_de(cx, CorrectionOp.cambiar_visibilidad, [e.id], {"nivel": n.value})
        if a.codigo is not None:
            raise _rechazo([a.codigo])
        iguales, hoy = self._iguales(cx, e.id, a), cx.p.nivel_visto(M.EQUIVALENCIA, cx.b.nodo(M.EQUIVALENCIA, e.id))
        return AlcanceView(huella=M.huella("identidad", e.id, n.value, hoy or "", *(x.model_dump_json() for x in iguales), "sin cita",
                                           _huella_sin_cita(*deja)),
                           iguales=iguales, **deja.en_la_vista())

    def _tambien(self, cx: _Contexto, e: ElementoRef, n: NivelVisibilidad) -> list[ElementoVisible]:
        """Si no se puede dar, nada: lo dirá la orden."""
        try:
            a = self._alcance_de(cx, CorrectionOp.cambiar_visibilidad, [e.id], self._con_nivel(cx, e, n))
        except (NoAplicable, ErrorIntegracion, ValueError):
            return []
        if a.codigo is not None:
            return []
        if a.revision != cx.b.revision:
            raise VistaCambiada                              # nombra piezas de otra revisión: puede haber alguna que en esta no está
        return cx.p.tambien(a, e.id)

    def _alcance(self, cx: _Contexto, cierre: AlcanceView | None = None, salvo: Collection[str] = (),
                 deja: _Deja = _Deja()) -> AlcanceView:
        suyas = self._sustituidas(cx, cx.sustituidas, salvo)
        avisos = [*(self._que_es_cerrar(cierre.confirma) if cierre is not None else []), *([SUSTITUYE_DECISIONES] if suyas else [])]
        return (cierre or AlcanceView()).model_copy(update={
            **(deja.en_la_vista() if cierre is None else {}), "sustituidas": suyas, "aviso_es": " ".join(avisos) or None})

    @staticmethod
    def _que_es_cerrar(confirma: bool) -> list[str]:
        return [CONFIRMA_DOCUMENTO] if confirma else [CIERRE_DOCUMENTO, REVELADO_SIGUE]

    def _al_cerrar(self, cx: _Contexto, document_id: str, n: NivelVisibilidad) -> AlcanceView | None:
        """Qué cerraría dejar el documento en `n`, según el propio escritor y sin escribir nada. Con el mismo nivel (`confirma`)
        también se cierra: pasa a tenerlo cerrado una persona, y no solo su fuente (`citas.encima_de`). Con uno menos reservado solo se cierra algo si
        aún lo es más que lo que dio su fuente: lo que alguien había abierto dentro de él. None, si de lo que ve quien ordena no se cierra nada."""
        como = comparar_restriccion(n, NivelVisibilidad(cx.b.nodo(M.DOCUMENTO, document_id)["nivel"]))
        with _sin_detalles():
            a = self._alcance_de(cx, CorrectionOp.cambiar_visibilidad, [document_id], {"nivel": n.value})
        if a.codigo is not None:
            if como == "menor":
                return None                                  # lo dirá la orden
            raise _rechazo([a.codigo])
        cerradas, refs = [], set()
        for x in a.elementos:
            r = x.antes
            if x.etiqueta not in _CON_NIVEL or r is None or x.nivel_visto_antes in (None, x.nivel_visto_despues):
                continue                                     # None: se lo revelaron, y no ve nada de lo que la sostiene
            if como == "menor" and x.cambio != "cierra":
                continue
            if not cx.p.ve_registro(x.etiqueta, x.id):       # aunque vea lo mismo en otro ámbito: ni su nivel ni que existe
                continue
            e = ref_de(r)
            refs.add(clave_elemento(e))
            for v in cx.p.visibles([e]):
                cerradas.append(PiezaCerradaView(elemento=e, texto_es=v.texto_es, ambito_id=r["ambito_id"], nivel_actual=x.nivel_visto_antes,
                                                 nivel_nuevo=x.nivel_visto_despues or n.value))     # None: solo ve la que se cierra
        cerradas.sort(key=lambda x: (x.elemento.tipo.value, x.texto_es, x.model_dump_json()))
        suyas = self._sustituidas(cx, a.decisiones_sustituidas)
        leen, dejan = self._siguen(cx, a.siguen_revelados), self._dejan(cx, a.dejan_de_leer)
        if como == "menor" and not (cerradas or leen or dejan):
            return None
        refs -= {clave_elemento(x.elemento) for x in dejan}   # esas no siguen
        siguen = {r.revelacion_id: r for _, p in self._alcances(cx) for r in p.revelaciones      # también en las partidas que cuelgan de él
                  if r.estado in (None, EstadoRevelacion.vigente) and any(clave_elemento(x.elemento) in refs for x in r.elementos)}
        huella = M.huella("cierre", document_id, n.value, como, *(x.model_dump_json() for x in cerradas), "sustituidas", *(x.model_dump_json() for x in suyas),
                         "siguen", *(x.model_dump_json() for x in leen), "dejan", *(x.model_dump_json() for x in dejan))
        return AlcanceView(huella=huella, cerradas=cerradas, sustituidas=suyas, revelaciones=list(siguen.values()), siguen_revelados=leen,
                           dejan_de_leer=dejan, confirma=como == "igual",
                           aviso_es=" ".join([*self._que_es_cerrar(como == "igual"), *([SUSTITUYE_DECISIONES] if suyas else [])]))

    @de_una_boveda
    def que_cierra(self, persona_id: str, vault_id: str, ambito_id: str, document_id: str, nivel: str) -> AlcanceView:
        """Lo que se cerraría con el documento al pasarlo a `nivel`. Su `huella` se devuelve en `clasificar` o `resolver_aviso`."""
        n = self._nivel(nivel)
        cx = self._autorizar(persona_id, vault_id, ambito_id, Permiso.clasificar)
        if not isinstance(document_id, str) or not cx.p.ve_elemento(ElementoRef(tipo=T.documento, id=document_id), ambito_id):
            raise NoEncontrado
        return self._al_cerrar(cx, document_id, n) or AlcanceView()

    @de_una_boveda
    def que_cambia_descripcion(self, persona_id: str, vault_id: str, ambito_id: str, elemento: ElementoRef, nivel: str) -> CierreDescripcionView:
        """La descripción que cambiaría pasar esa a `nivel` y las OTRAS que se cerrarían. Solo las que ve; que haya más no se nota. Su `huella` se
        devuelve en `clasificar`."""
        n = self._nivel(nivel)
        if not isinstance(elemento, ElementoRef) or elemento.tipo != T.descripcion:
            raise PeticionInvalida
        cx = self._autorizar(persona_id, vault_id, ambito_id, Permiso.clasificar)
        if not cx.p.ve_elemento(elemento, ambito_id):
            raise NoEncontrado
        return self._al_cambiar_descripcion(cx, elemento, n)

    def _al_cambiar_descripcion(self, cx: _Contexto, e: ElementoRef, n: NivelVisibilidad) -> CierreDescripcionView:
        """Según el propio escritor, que solo cierra las que quien ordena ve más abiertas. De esas, tampoco las que no ve en este ámbito."""
        suya = cx.p.la_que_cambiaria(e, cx.ambito_id, n)
        with _sin_detalles():
            a = self._alcance_de(cx, CorrectionOp.cambiar_visibilidad, [e.id], {
                "nivel": n.value, "elementos": [e.model_dump(mode="json")], "ambito_id": cx.ambito_id})
        if a.codigo is not None:
            raise _rechazo([a.codigo])
        otras = sorted(x.antes["texto"] for x in a.elementos if x.etiqueta == M.DESCRIPCION and x.antes is not None and x.id != suya["id"]
                       and cx.p.ve_registro(x.etiqueta, x.id))
        sin_cita, siguen = cx.p.sin_cita(a.abiertas_sin_cita, (), a.denegado_por), self._siguen(cx, a.siguen_revelados)
        dejan = self._dejan(cx, a.dejan_de_leer)
        return CierreDescripcionView(
            huella=M.huella("descripcion", clave_elemento(e), cx.ambito_id, n.value, cx.p.nivel_visto(M.DESCRIPCION, suya), suya["texto"], *otras,
                            _huella_sin_cita(sin_cita, siguen, dejan)),
            texto_es=suya["texto"], sin_cita=sin_cita, siguen_revelados=siguen, dejan_de_leer=dejan, otras=[ElementoVisible(elemento=e, texto_es=x) for x in otras])

    # ............................................................. una identidad y los otros enlaces que dicen lo mismo
    def _iguales(self, cx: _Contexto, ident: str, a: Alcance) -> list[IgualView]:
        """Los que ve entre esas mismas dos entidades, en el ámbito de la orden, en los que lo contienen y en los que cuelgan de él. Cuáles
        cambian con él lo dice el escritor. Que haya otros que no ve no se nota."""
        par, res = {*cx.b.nodo(M.EQUIVALENCIA, ident)["entidades"]}, {}
        cambian = {x.id for x in a.elementos if x.etiqueta == M.EQUIVALENCIA and x.cambio not in ("igual", None)}
        for _, p in self._alcances(cx):
            for i, q in p.equivalencias.items():
                if i != ident and {*q.entidades} == par:
                    for v in p.publicado_en(ElementoRef(tipo=T.equivalencia_identidad, id=i)):
                        res.setdefault(i, IgualView(elemento=v.elemento, texto_es=v.texto_es, ambito_id=v.ambito_id, nivel=v.nivel,
                                                    entidades=q.entidades, cambia=i in cambian))
        return sorted(res.values(), key=lambda v: (not v.cambia, v.texto_es, v.elemento.id))

    # ............................................................. un nombre y todo aquello en lo que se lee
    def _alcances(self, cx: _Contexto) -> Iterator[tuple[Any, Proyeccion]]:
        """El ámbito de la orden y los que cuelgan de él, si quien ordena los alcanza."""
        for a in sorted({cx.ambito_id, *(r["id"] for r in cx.b.todos(M.AMBITO) if cx.ambito_id in (r.get("cadena") or []))}):
            try:
                yield self._lectura.alcance(cx.b, cx.persona_id, a)
            except NoEncontrado:
                continue

    def _con_nombre(self, cx: _Contexto, nombre: str) -> dict[str, tuple[PiezaConNombreView, list[dict[str, Any]]]]:
        """Por clave, cada pieza que ve en la que se lee, con sus registros. Una cita, con sus copias en otras versiones del documento:
        se deciden juntas."""
        grupos: dict[tuple, list] = {}
        vistas = set()
        for lector, p in self._alcances(cx):
            for x in p.donde_se_lee(nombre):
                r, e = x.registro, x.elemento
                if (e.tipo, r["id"]) in vistas:
                    continue
                vistas.add((e.tipo, r["id"]))
                suyo = r["ambito_id"]
                cadena = (cx.b.nodo(M.AMBITO, suyo) or {}).get("cadena") or []
                puede = x.entera and any(Permiso.clasificar in lector.ctx.permisos_por_ambito.get(i, ()) for i in [*cadena, suyo])
                que = (p.documento_de(r["id"]), r["cita"]) if e.tipo == T.evidencia else clave_elemento(e)
                visto = replace(x, registro={**r, "nivel": p.nivel_visto(ETIQUETA_DE[e.tipo], r)})       # el suyo puede ser de algo que no ve
                grupos.setdefault((e.tipo, suyo, que, puede), []).append((visto, p.por_decidir(ETIQUETA_DE[e.tipo], r)))
        res = {}
        for (tipo, suyo, _, puede), pares in grupos.items():
            xs = [x for x, _ in pares]
            e, rs = xs[0].elemento, [x.registro for x in xs]
            clave = f"{clave_elemento(e)}|{suyo}" if tipo in _CON_AMBITO else e.id
            res[clave] = (PiezaConNombreView(
                clave=clave, ambito_id=suyo, contexto_es=xs[0].contexto_es, decidible=puede,
                pieza=PiezaView(elemento=e, texto_es=" / ".join(dict.fromkeys(x.texto_es for x in xs)),
                                nivel=max((NivelVisibilidad(r["nivel"]) for r in rs), key=self._reserva),
                                por_decidir=any(espera for _, espera in pares))), rs)
        return res

    @staticmethod
    def _abierta(nivel: NivelVisibilidad, nombre: NivelVisibilidad) -> bool:
        return nivel != NivelVisibilidad.pendiente_clasificacion and comparar_restriccion(nivel, nombre) not in ("igual", "mayor")

    def _legible(self, cx: _Contexto, e: ElementoRef, nombre: str, n: NivelVisibilidad, piezas: Iterable[PiezaConNombreView]) -> NombreLegibleView:
        quedan = sorted((x for x in piezas if self._abierta(x.pieza.nivel, n)), key=lambda x: (x.pieza.elemento.tipo.value, x.contexto_es,
                                                                                              x.pieza.texto_es, x.clave))
        titulos = {d["id"]: titulo for _, p in self._alcances(cx) for titulo, d in p.documentos_que_nombran(nombre)
                   if self._abierta(NivelVisibilidad(d["nivel"]), n)}
        avisos = [*([NOMBRE_SE_LEE] if quedan else []), *([NOMBRE_EN_TITULOS] if titulos else []), NOMBRE_LIMITES]
        return NombreLegibleView(elemento=e, piezas=quedan, titulos=sorted(titulos.values()), aviso_es=" ".join(avisos))

    @de_una_boveda
    def donde_se_lee(self, persona_id: str, vault_id: str, ambito_id: str, elemento: ElementoRef, nivel: str) -> NombreLegibleView:
        """Lo que hay que decidir con el nombre o alias para pasarlo a `nivel`: las citas, afirmaciones y descripciones abiertas en las
        que se seguiría leyendo."""
        n = self._nivel(nivel)
        if elemento.tipo not in _NOMBRES:
            raise PeticionInvalida
        cx = self._autorizar(persona_id, vault_id, ambito_id, Permiso.clasificar)
        if not cx.p.ve_elemento(elemento, ambito_id):
            raise NoEncontrado
        nombre = cx.p.texto(elemento)
        return self._legible(cx, elemento, nombre, n, [v for v, _ in self._con_nombre(cx, nombre).values()])

    def _clasificar_nombre(self, cx: _Contexto, e: ElementoRef, n: NivelVisibilidad, piezas: Mapping[str, str], payload: dict[str, Any],
                           motivo: str, vista: str | None = None) -> NombreLegibleView:
        """Primero las piezas y al final el nombre: si falla a medias, se sigue viendo el nombre y se puede repetir."""
        if not isinstance(piezas, Mapping):
            raise PeticionInvalida
        nombre = cx.p.texto(e)
        elegidos, hay = {i: self._nivel(x) for i, x in piezas.items()}, self._con_nombre(cx, nombre)
        if set(elegidos) - set(hay):
            raise NoEncontrado
        if any(not hay[i][0].decidible for i in elegidos):
            raise PeticionInvalida
        if any(v.decidible and self._abierta(v.pieza.nivel, n) and i not in elegidos for i, (v, _) in hay.items()):
            raise FaltanPiezas
        cambian = [i for i, x in elegidos.items() if hay[i][0].pieza.por_decidir or any(
            r["nivel"] != x or r.get("hereda_de") or r.get("cautela_de") for r in hay[i][1])]
        pasos = []
        for x in sorted({elegidos[i] for i in cambian}, key=self._reserva):
            suyas = [i for i in cambian if elegidos[i] == x]
            sueltas = [i for i in suyas if hay[i][0].pieza.elemento.tipo not in _CON_AMBITO]
            if sueltas:
                pasos.append((sueltas, [r["id"] for i in sueltas for r in hay[i][1]], {"nivel": x.value}))
            for a in sorted({hay[i][0].ambito_id for i in suyas if i not in sueltas}):       # el escritor pide su ámbito
                de_a = [i for i in suyas if i not in sueltas and hay[i][0].ambito_id == a]
                refs = [hay[i][0].pieza.elemento for i in de_a]
                pasos.append((de_a, list(dict.fromkeys(r.id for r in refs)),
                              {"nivel": x.value, "ambito_id": a, "elementos": [r.model_dump(mode="json") for r in refs]}))
        suyo = clave_elemento(e)

        def mirar(c: _Contexto) -> Vista:                    # lo que enseña `donde_se_lee`, y lo que se ha decidido
            return self._mirar(c, e) | {i: (v.model_dump_json(), frozenset(r["id"] for r in rs))
                                        for i, (v, rs) in (hay if c is cx else self._con_nombre(c, nombre)).items()
                                        if i in elegidos or self._abierta(v.pieza.nivel, n)}
        pasos.append(([suyo], [e.id], payload))
        deja = self._ya_visto(cx, pasos, vista)
        self._aplicar(cx, [*elegidos, suyo], pasos, mirar, motivo)
        suyas = self._sustituidas(cx, cx.sustituidas, {f"{ETIQUETA_DE[hay[i][0].pieza.elemento.tipo]} {r['id']}" for i in elegidos for r in hay[i][1]})
        try:                                                 # lo que queda abierto, también lo publicado después del último paso
            ahora = _Contexto(self._lectura.publicado(cx.vault_id), None, cx.vault_id, cx.ambito_id, cx.persona_id, cx.nombre)
            v = self._legible(ahora, e, nombre, n, [v for v, _ in self._con_nombre(ahora, nombre).values()])
        except Exception:  # noqa: BLE001 - la orden ya está aplicada: se dice lo que se sabe
            v = self._legible(cx, e, nombre, n, [
                x.model_copy(update={"pieza": x.pieza.model_copy(update={"nivel": elegidos.get(i, x.pieza.nivel)})}) for i, (x, _) in hay.items()])
            v = v.model_copy(update={"aviso_es": f"{NOMBRE_SIN_COMPROBAR} {v.aviso_es}"})
        return v.model_copy(update={**deja.en_la_vista(), **({
            "sustituidas": suyas, "aviso_es": f"{SUSTITUYE_DECISIONES} {v.aviso_es}"} if suyas else {})})

    @de_una_boveda
    def clasificar(self, persona_id: str, vault_id: str, ambito_id: str, elemento: ElementoRef, nivel: str, motivo: str, *,
                   piezas: Mapping[str, str] | None = None, vista: str | None = None) -> NombreLegibleView | AlcanceView:
        """Clasifica lo que está en cuarentena o cambia el nivel de lo ya clasificado. `ambito_id`: el del elemento.
        Un nombre o alias se decide con las `piezas` (clave -> nivel) que enseña `donde_se_lee`; devuelve
        las que quedan abiertas. Un documento más reservado cierra otras cosas: exige en `vista` la huella de `que_cierra`.
        De una descripción, exige la de `que_cambia_descripcion`: sin ella, o si ya no cambiaría lo mismo, `VistaCambiada`. De lo que se
        clasifica solo, la de `que_abre`, vacía si no la hay; de un nombre, la de `AbiertasSinCita`, vacía la primera vez. Sin `vista` (None), no
        se comprueba si lo que se abre se verá, ni qué otros enlaces dicen lo mismo: una pantalla la manda siempre."""
        n, motivo = self._nivel(nivel), motivo_valido(motivo)
        if elemento.tipo not in _CLASIFICABLES:
            raise PeticionInvalida
        with self._orden(persona_id, vault_id, ambito_id, Permiso.clasificar, "clasificar", elemento.id, motivo=motivo, nivel=n.value,
                         tipo=elemento.tipo.value) as cx:
            if not cx.p.ve_elemento(elemento, ambito_id):
                raise NoEncontrado
            return self._clasificar(cx, elemento, n, piezas, motivo, vista)

    @de_una_boveda
    def fragmentos(self, persona_id: str, vault_id: str, ambito_id: str, document_id: str) -> list[FragmentoView]:
        """Cada fragmento con sus citas y afirmaciones, para decidirlas a la vez. Uno que no ve: lista vacía."""
        return self._autorizar(persona_id, vault_id, ambito_id, Permiso.clasificar).p.fragmentos(document_id, ambito_id)

    @de_una_boveda
    def decidir_fragmento(self, persona_id: str, vault_id: str, ambito_id: str, fragmento_id: str, niveles: Mapping[str, str],
                          motivo: str, *, vista: str | None = None) -> AlcanceView:
        """Oculta o abre un fragmento con sus citas y afirmaciones. `niveles`: id -> nivel de TODO lo que muestra
        `fragmentos`; si falta algo no se hace nada. Primero lo más reservado; si falla a medias, `AplicadaEnParte` dice qué
        falta, y repetir la misma orden hace solo eso. `vista`: como la de un nombre en `clasificar`."""
        if not isinstance(niveles, Mapping) or fragmento_id not in niveles:
            raise PeticionInvalida
        elegidos, motivo = {i: self._nivel(n) for i, n in niveles.items()}, motivo_valido(motivo)
        with self._orden(persona_id, vault_id, ambito_id, Permiso.clasificar, "decidir_fragmento", fragmento_id, motivo=motivo,
                         niveles=sorted({n.value for n in elegidos.values()})) as cx:
            v = cx.p.fragmento(fragmento_id, ambito_id)
            piezas = {x.elemento.id: x for x in (v.fragmento, *v.citas, *v.afirmaciones)} if v is not None else {}
            if v is None or set(elegidos) - set(piezas):
                raise NoEncontrado
            if set(piezas) - set(elegidos):
                raise FaltaDecidir
            cambian = [i for i, x in piezas.items() if x.por_decidir or cx.p.sin_decidir(x.elemento) or x.nivel != elegidos[i]]
            suyo = elegidos[fragmento_id]
            despues = {x.elemento.id for x in v.citas if comparar_restriccion(elegidos[x.elemento.id], suyo) in ("menor", "incomparable")}
            if fragmento_id in cambian:                      # el escritor cierra con él sus citas: las más abiertas se fijan después
                cambian = [i for i in piezas if i in cambian or i in despues]
            pasos = []
            for tarde in (False, True):
                grupo = [i for i in cambian if (i in despues) is tarde]
                for n in sorted({elegidos[i] for i in grupo}, key=self._reserva):
                    ids = [i for i in grupo if elegidos[i] == n]
                    pasos.append((ids, ids, {"nivel": n.value}))
            deja = self._ya_visto(cx, pasos, vista)
            self._aplicar(cx, list(piezas), pasos, lambda c: self._mirar_fragmentos([c.p.fragmento(fragmento_id, ambito_id)]), motivo)
            return self._alcance(cx, salvo={f"{ETIQUETA_DE[x.elemento.tipo]} {i}" for i, x in piezas.items()}, deja=deja)

    @de_una_boveda
    def resolver_aviso(self, persona_id: str, vault_id: str, ambito_id: str, aviso_id: str, nivel: str | None, motivo: str, *,
                       piezas: Mapping[str, str] | None = None, vista: str | None = None,
                       vistos: Collection[str] = ()) -> NombreLegibleView | AlcanceView | None:
        """De nivel: elige el del elemento avisado (el publicado, el de la fuente nueva u otro). De contradicción: sin
        nivel, se da por visto y se deja lo publicado; cambiar el dato es una corrección. Las de `DE_LO_QUE_PASO`: igual, sin nivel. `piezas` y `vista`: como en
        `clasificar`. Por decidir: un nivel para todos los fragmentos que esperan, y en `vistos` los ids de los que se enseñaron, los de
        `elementos` y los de `uno_a_uno`; estos últimos no se abren así, sino uno a uno: un fragmento con `decidir_fragmento`; una cita, con `clasificar`.
        Su `vista`, como la de `decidir_fragmento`."""
        n, motivo = self._nivel(nivel) if nivel is not None else None, motivo_valido(motivo)
        with self._orden(persona_id, vault_id, ambito_id, Permiso.clasificar, "resolver_aviso", aviso_id, motivo=motivo,
                         nivel=n.value if n else None) as cx:
            a = next((x for x in cx.p.avisos if x.aviso_id == aviso_id and x.ambito_id == ambito_id), None)
            if a is None or (a.clase not in (*DE_LO_QUE_PASO, NO_COINCIDEN) and not cx.p.ve_elemento(a.elemento, ambito_id)):
                raise NoEncontrado
            if (a.clase in ("nivel", POR_DECIDIR)) != (n is not None):
                raise PeticionInvalida
            if n is None:
                cx.solicitar()
                with _sin_detalles():
                    self._escritor.resolver_aviso(vault_id, aviso_id, autor=cx.nombre, motivo=motivo)
                return None
            if a.clase == POR_DECIDIR:
                doc, esperaban = a.elemento, [*a.elementos, *a.uno_a_uno]
                if {e.id for e in esperaban} != set(vistos):
                    raise HayMasPorDecidir
                if comparar_restriccion(n, NivelVisibilidad(cx.b.nodo(M.DOCUMENTO, doc.id)["nivel"])) == "menor":
                    raise DocumentoMasReservado
                siguen = [e for e in a.uno_a_uno               # de una vez se cierran, pero no se abren
                          if comparar_restriccion(n, NivelVisibilidad(cx.b.nodo(ETIQUETA_DE[e.tipo], e.id)["nivel"])) not in ("igual", "mayor")]
                if len(siguen) == len(esperaban):
                    raise AbrirUnoAUno
                pasos: list[Paso] = [([doc.id], [doc.id], {"nivel": n.value, "por_decidir": True})]
                deja = self._ya_visto(cx, pasos, vista)

                def mirar(c: _Contexto) -> Vista:
                    esperan = [x for y in c.p.avisos if y.clase == POR_DECIDIR and (y.elemento, y.ambito_id) == (doc, ambito_id)
                               for x in (*y.elementos, *y.uno_a_uno)]
                    v = self._mirar(c, doc) | {f"espera|{x.id}": ("", frozenset()) for x in esperan} | self._mirar_fragmentos(
                        c.p.fragmento(x.id, ambito_id) for x in esperan if x.tipo == T.fragmento)
                    for x in esperan:
                        v |= self._mirar(c, x) if x.tipo == T.evidencia else {}
                    if vista is not None:
                        v["sin cita"] = (_huella_sin_cita(*(deja if c is cx else self._deja(c, pasos))), frozenset())
                    return v
                self._visibilidad(cx, pasos, mirar, motivo)
                v = self._alcance(cx, deja=deja)
                return v.model_copy(update={"siguen": siguen, "aviso_es": " ".join(filter(None, [SIGUEN_OCULTOS, v.aviso_es]))}) if siguen else v
            if a.elemento.tipo == T.fragmento:
                raise FaltaDecidir
            return self._clasificar(cx, a.elemento, n, piezas, motivo, vista)

    # ------------------------------------------------------------- deshacer
    def _al_deshacer(self, cx: _Contexto, correction_id: str, copias: Collection[str] = ()) -> tuple[Registro, DeshacerView, int]:
        """La corrección, lo que cambiaría y la revisión en que se ha mirado todo. De una ya deshecha solo se pueden recuperar las `copias` que
        quedaron; sin elegir ninguna, se dice cuáles son."""
        for _ in range(REENVIOS):
            suya = cx.p.correccion(correction_id)
            if suya is None:                                 # no existe, tocó algo que no ve o no la podría haber dado
                raise NoEncontrado
            r, permiso = suya
            quedan = cx.p.copias_de(r) if (ya := r["estado"] == "deshecha") else []
            if not es_deshacible(r) and not quedan:
                raise NoSePuedeDeshacer
            if ya and not copias:                            # aún no hay nada que ordenar
                return r, cx.p.al_deshacer(Alcance(correction_id, cx.b.revision, [], copias_cerradas=quedan), [], ya_deshecha=True), cx.b.revision
            with _rechazo_al_deshacer(), _sin_detalles():
                a = self._escritor.alcance_de_deshacer(cx.vault_id, correction_id, copias=copias, lectores=self._lectores(cx))
            if a.revision != cx.b.revision:                  # se ha publicado algo entretanto
                cx = self._autorizar(cx.persona_id, cx.vault_id, cx.ambito_id, _DE_CORREGIR)
                continue
            if not cx.p.ve_afectados(a, permiso):
                raise NoSePuedeDeshacer                      # antes de esto no se dice nada, tampoco qué lo impide
            if a.codigo is not None:
                raise self._impedimento(cx, a)
            return r, cx.p.al_deshacer(a, self._sustituidas(cx, a.decisiones_sustituidas), copias, ya, self._siguen(cx, a.siguen_revelados),
                                      self._dejan(cx, a.dejan_de_leer), self._vale(cx, a.vale_tambien), self._tapan(cx, a.siguen_sin_verse)), a.revision
        raise NoDisponible

    def _impedimento(self, cx: _Contexto, a: Alcance) -> OrdenNoAplicable:
        """Para quien ya ve todo lo afectado. Que hay otras órdenes, y cuáles, solo si también las ve todas; que algo está ahora en otro
        ámbito, solo si allí ve los documentos que lo dicen."""
        e: OrdenNoAplicable = NoSePuedeDeshacer()
        if a.codigo == ANTES_LA_POSTERIOR and a.deshacer_antes and all(cx.p.correccion(i) is not None for i in a.deshacer_antes):
            e = DeshacerAntesOtra(a.deshacer_antes)
        elif a.codigo == EN_OTRO_AMBITO and self._ve_adonde_fue(cx, a):
            e = AbiertoEnOtroAmbito()
        e.codigos = [a.codigo]                                # type: ignore[attr-defined]
        return e

    def _ve_adonde_fue(self, cx: _Contexto, a: Alcance) -> bool:
        """De lo que se fue con su documento. Si no se sabe adónde, no."""
        def ve(document_id: str) -> bool:
            d = cx.b.nodo(M.DOCUMENTO, document_id)
            try:
                return d is not None and self._lectura.alcance(cx.b, cx.persona_id, d["ambito_id"])[1].ve_registro(M.DOCUMENTO, document_id)
            except NoEncontrado:
                return False
        idos = [x for x in a.elementos if (x.antes or {}).get("motivo_estado") == RECLASIFICADO]
        docs = [cx.p.documentos_de(x.id) if x.etiqueta == M.AFIRMACION else set() for x in idos]
        return bool(docs) and all(ds and all(ve(i) for i in ds) for ds in docs)

    @de_una_boveda
    def que_deshace(self, persona_id: str, vault_id: str, ambito_id: str, correction_id: str, *, copias: Collection[str] = ()) -> DeshacerView:
        """Lo que se abriría, se cerraría o cambiaría. Su `huella` se devuelve en `deshacer`. Las correcciones: `Consultas.historial`.
        `DeshacerView.copias`: las identidades que esa orden dejó cerradas o retiradas al separar dos entidades. No vuelven solas: las que se
        quieran recuperar se dan aquí en `copias` (sus ids) y se vuelve a mirar. También si la corrección ya está deshecha."""
        return self._al_deshacer(self._autorizar(persona_id, vault_id, ambito_id, _DE_CORREGIR), correction_id, self._pedidas(copias))[1]

    @staticmethod
    def _pedidas(copias: Collection[str]) -> list[str]:
        if not isinstance(copias, (list, tuple, set, frozenset)) or not all(isinstance(i, str) and prefijo_de(i) == "idn" for i in copias):
            raise PeticionInvalida
        return sorted({*copias})

    @de_una_boveda
    def deshacer(self, persona_id: str, vault_id: str, ambito_id: str, correction_id: str, motivo: str, *, copias: Collection[str] = (),
                 huella: str | None = None) -> DeshacerView:
        """Con el permiso de la orden original, y solo quien ve todo lo que tocó y todo lo que cambiaría. Devuelve lo que ha cambiado.
        `copias`: las mismas que en `que_deshace`; van en la huella. Lo que se devuelve es lo que se enseñó, que es lo que se ha hecho, y no el
        recibo: el de una orden repetida trae sus listas vacías.
        Si algo se mueve justo entonces, se vuelve a comprobar todo, y se reenvía solo si quien ordena vería lo mismo."""
        pedidas = self._pedidas(copias)
        motivo = motivo_valido(motivo)
        with self._orden(persona_id, vault_id, ambito_id, _DE_CORREGIR, "deshacer", correction_id, motivo=motivo) as cx:
            r, v, revision = self._al_deshacer(cx, correction_id, pedidas)
            if v.huella != huella:
                raise DeshacerSinVer
            suyas = {"copias": pedidas} if pedidas else {}
            for _ in range(REENVIOS + 1):
                try:
                    with _rechazo_al_deshacer():
                        self._corregir(cx, CorrectionOp.deshacer, r["objetivos"], {"vista": {"revision": revision}, **suyas}, motivo, correction_id)
                    return v
                except VistaCambiada:
                    r, ahora, revision = self._al_deshacer(self._autorizar(persona_id, vault_id, ambito_id, _DE_CORREGIR), correction_id, pedidas)
                    if ahora.huella != v.huella:
                        raise
            raise NoDisponible

    # ------------------------------------------------------------- editar, retirar y fusionar
    def _corrige(self, persona_id: str, vault_id: str, ambito_id: str, op: CorrectionOp, accion: str, objeto: str,
                 preparar: Callable[[_Contexto], _Preparada], motivo: str, huella: str | None) -> CambiosView:
        """Sin `huella`, solo dice qué cambiaría; para ordenarlo se repite con la suya. Exige dirigir donde está todo lo que cambia y ver
        todo lo afectado: si no, `NoSePuedeCorregir`, sin decir qué falta."""
        motivo = motivo_valido(motivo)
        if huella is None:
            return self._al_corregir(self._autorizar(persona_id, vault_id, ambito_id, Permiso.dirigir), op, preparar).vista
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, accion, objeto, motivo=motivo) as cx:
            x = self._al_corregir(cx, op, preparar)
            if x.vista.huella != huella:
                raise VistaCambiada
            for _ in range(REENVIOS + 1):
                payload = {**x.payload, "vista": {"revision": x.revision}}
                if op in _SOLO_VISTA_PREVIA or not self._admite_vista(cx, op, x.objetivos, payload):
                    raise SoloVistaPrevia
                try:
                    with _sin_detalles():
                        self._corregir(cx, op, x.objetivos, payload, motivo)
                    return x.vista
                except VistaCambiada:                        # si quien ordena vería lo mismo, se reenvía sin decírselo
                    x = self._al_corregir(self._autorizar(persona_id, vault_id, ambito_id, Permiso.dirigir), op, preparar)
                    if x.vista.huella != huella:
                        raise
                except OrdenNoAplicable as e:
                    raise self._no_se_puede(getattr(e, "codigos", [])) from None
            raise NoDisponible

    def _admite_vista(self, cx: _Contexto, op: CorrectionOp, objetivos: list[str], payload: dict[str, Any]) -> bool:
        """¿Comprueba ya el escritor, en esta operación, que nada ha cambiado desde la revisión que se enseñó? Se le pregunta sin escribir nada:
        cuando lo admita, confirmar funciona sin tocar esto."""
        try:
            a = self._alcance_de(cx, op, objetivos, payload)
        except (NoAplicable, ErrorIntegracion, ValueError):
            return False
        return a.codigo in (None, VISTA_CAMBIADA)

    @staticmethod
    def _no_se_puede(codigos: list[str]) -> NoSePuedeCorregir:
        e = NoSePuedeCorregir()
        e.codigos = codigos                                   # type: ignore[attr-defined]
        return e

    def _al_corregir(self, cx: _Contexto, op: CorrectionOp, preparar: Callable[[_Contexto], _Preparada]) \
            -> _PorCorregir:
        for _ in range(REENVIOS):
            objetivos, payload, arrastra = preparar(cx)
            try:
                a = self._alcance_de(cx, op, objetivos, payload)
            except (NoAplicable, ErrorIntegracion, ValueError) as e:
                raise self._no_se_puede([str(getattr(e, "codigo", type(e).__name__))]) from None
            if a.revision != cx.b.revision:                  # se ha publicado algo entretanto
                ahora = self._autorizar(cx.persona_id, cx.vault_id, cx.ambito_id, Permiso.dirigir)
                cx.b, cx.p = ahora.b, ahora.p
                continue
            if not cx.p.ve_afectados(a, Permiso.dirigir) or a.codigo is not None:
                raise self._no_se_puede([a.codigo] if a.codigo is not None else [])
            parejas = [cx.p.pareja(a.registros.get((M.EQUIVALENCIA, i)) or cx.b.nodo(M.EQUIVALENCIA, i)) for i in a.equivalencias]
            parejas.sort(key=lambda x: (x.nombres, x.entidades))
            # La que nacería sale ahí y no en las listas: aún no existe, y no se puede pedir por su id.
            a = replace(a, elementos=[x for x in a.elementos if x.antes is not None or x.id not in a.equivalencias])
            v = cx.p.al_deshacer(a, self._sustituidas(cx, a.decisiones_sustituidas), siguen=self._siguen(cx, a.siguen_revelados),
                                      dejan=self._dejan(cx, a.dejan_de_leer), vale=self._vale(cx, a.vale_tambien),
                                      tapan=self._tapan(cx, a.siguen_sin_verse))
            iguales = self._iguales(cx, objetivos[0], a) if op == CorrectionOp.retractar and prefijo_de(objetivos[0]) == "idn" else None
            fusion = {"no_se_funden": parejas, "identidad_revelada": a.identidad_revelada, "sin_clasificar": cx.p.quedan_sin_clasificar(a)}
            datos = {k: getattr(v, k) for k in type(v).model_fields} | {
                "huella": M.huella("corregir", op.value, *objetivos, json.dumps(payload, sort_keys=True, ensure_ascii=False), v.huella,
                                 *(x.model_dump_json() for x in arrastra), "fusión", str(a.identidad_revelada),
                                 *(x.model_dump_json() for x in parejas), "sin clasificar", *(x.model_dump_json() for x in fusion["sin_clasificar"]),
                                 "iguales", *(x.model_dump_json() for x in iguales or ())),
                "arrastra": arrastra, "iguales": iguales, **fusion,
                "aviso_es": " ".join([*(t for t, hay in ((FUSION_APARTE, parejas), (FUSION_REVELA, a.identidad_revelada), (
                    QUEDA_SIN_CLASIFICAR, fusion["sin_clasificar"]), (SUSTITUYE_DECISIONES, v.sustituidas)) if hay), NOTAS_AJENAS])}
            return _PorCorregir(objetivos, payload, CambiosView(**datos), a.revision)
        raise NoDisponible

    @de_una_boveda
    def editar_afirmacion(self, persona_id: str, vault_id: str, ambito_id: str, claim_id: str, cambios: Mapping[str, Any], motivo: str, *,
                          huella: str | None = None) -> CambiosView:
        """`cambios`: campos de `Claim` de los que admite el escritor (`EDITABLES`), en JSON. Lo que no se nombra se queda como está."""
        if not isinstance(claim_id, str) or not isinstance(cambios, Mapping) or not cambios or not set(cambios) <= EDITABLES:
            raise PeticionInvalida
        try:
            suyos = json.loads(json.dumps(dict(cambios), allow_nan=False))
        except (TypeError, ValueError):
            raise PeticionInvalida from None

        def preparar(cx: _Contexto) -> _Preparada:
            if cx.p.canonica(claim_id) != claim_id or not all(self._conoce(cx.p, i) for i in _ids_en(suyos)):
                raise NoEncontrado
            try:
                Claim.model_validate({**(cx.p.contenido(claim_id) or {}), **suyos})
            except ValidationError:
                raise PeticionInvalida from None
            return [claim_id], {"cambios": suyos}, []
        return self._corrige(persona_id, vault_id, ambito_id, CorrectionOp.editar, "editar_afirmacion", claim_id, preparar, motivo, huella)

    @staticmethod
    def _conoce(p: Proyeccion, i: str) -> bool:
        """¿Es una entidad, una afirmación o una sesión que ve? Lo de otra clase, no."""
        return i in p.entidades or (prefijo_de(i) == "clm" and p.canonica(i) is not None) or any(s.session_id == i for s in p.sesiones)

    @de_una_boveda
    def editar_entidad(self, persona_id: str, vault_id: str, ambito_id: str, entity_id: str, motivo: str, *, nombre: str | None = None,
                       tipo: Etiqueta | None = None, huella: str | None = None) -> CambiosView:
        """Su nombre preferido, su tipo o los dos. El nombre anterior sigue constando, y el nuevo nace con su mismo nivel."""
        if not isinstance(entity_id, str) or (nombre is None and tipo is None) or not isinstance(tipo, Etiqueta | None) or (
                nombre is not None and (not isinstance(nombre, str) or not 0 < len(nombre.strip()) <= 200)):
            raise PeticionInvalida
        payload = {**({"nombre": " ".join(nombre.split())} if nombre is not None else {}), **({"tipo": tipo.model_dump(mode="json")} if tipo else {})}

        def preparar(cx: _Contexto) -> _Preparada:
            if entity_id not in cx.p.entidades:
                raise NoEncontrado
            return [entity_id], payload, []
        return self._corrige(persona_id, vault_id, ambito_id, CorrectionOp.editar, "editar_entidad", entity_id, preparar, motivo, huella)

    @de_una_boveda
    def retirar(self, persona_id: str, vault_id: str, ambito_id: str, ident: str, motivo: str, *, huella: str | None = None) -> CambiosView:
        """Una entidad, una afirmación o una identidad deja de estar publicada. No borra nada: se puede deshacer. Con una
        entidad deja de mostrarse también lo que se dice de ella (`arrastra`)."""
        tipo = _RETIRABLES.get(prefijo_de(ident) or "") if isinstance(ident, str) else None
        if tipo is None:
            raise PeticionInvalida

        def preparar(cx: _Contexto) -> _Preparada:
            if cx.p.texto(ElementoRef(tipo=tipo, id=ident)) is None or (tipo == T.afirmacion and cx.p.canonica(ident) != ident):
                raise NoEncontrado
            quien = QuienOrdena(cx.b, self._lectores(cx))
            suyos = [(e, r) for e, campo in (_DE_ENTIDAD if tipo == T.entidad else ()) for r in cx.b.buscar(e, campo, [ident])
                     if r["estado"] in ("vigente", "reemplazada") and quien.ve(e, r["id"])]
            if not all(cx.p.ve_registro(e, r["id"]) for e, r in suyos):
                raise self._no_se_puede([])                  # algo que ve desde otro ámbito; de lo que no ve en ninguno, avisa el escritor
            return [ident], {}, cx.p.visibles(ref_de(r) for _, r in suyos)
        return self._corrige(persona_id, vault_id, ambito_id, CorrectionOp.retractar, "retirar", ident, preparar, motivo, huella)

    @de_una_boveda
    def fusionar(self, persona_id: str, vault_id: str, ambito_id: str, superviviente_id: str, absorbidas: Collection[str], motivo: str, *,
                 revela_identidad: bool = False, huella: str | None = None) -> CambiosView:
        """Varias entidades son la misma: queda la primera, con los nombres y las afirmaciones de todas. Se puede deshacer. Las que al fundirse
        revelarían a alguien que son la misma no se funden (`no_se_funden`), salvo con `revela_identidad`, que se confirma aparte: cambia la
        huella, así que antes hay que volver a mirar."""
        if type(revela_identidad) is not bool:
            raise PeticionInvalida
        if not isinstance(absorbidas, (list, tuple, set, frozenset)) or not all(isinstance(i, str) for i in (superviviente_id, *absorbidas)):
            raise PeticionInvalida
        otras = sorted(set(absorbidas) - {superviviente_id})
        if not otras:
            raise PeticionInvalida

        def preparar(cx: _Contexto) -> _Preparada:
            if not {superviviente_id, *otras} <= cx.p.entidades.keys():
                raise NoEncontrado
            if not all(cx.p.dirige(cx.p.entidades[i].ambito_id) for i in otras):      # aunque no se fundan, se diría algo de ellas en su ámbito
                raise self._no_se_puede([])
            return [superviviente_id, *otras], {"superviviente": superviviente_id, **({"revela_identidad": True} if revela_identidad else {})}, []
        return self._corrige(persona_id, vault_id, ambito_id, CorrectionOp.fusionar, "fusionar", ",".join([superviviente_id, *otras]), preparar,
                             motivo, huella)

    # ------------------------------------------------------------- revelaciones
    def _manda(self, cx: _Contexto, op: CorrectionOp, mirar: Callable[[_Contexto], _PorMandar], motivo: str, huella: str | None = None,
               *, con_huella: bool = True) -> Any:
        """Manda la orden diciendo qué revisión se vio. Si el escritor avisa de que algo ha cambiado, se vuelve a mirar: si quien ordena vería
        lo mismo, se reenvía sin decírselo; si no, `VistaCambiada`. `con_huella`: exige la de lo que se le enseñó."""
        x = mirar(cx)
        if con_huella and x.huella != huella:
            raise VistaCambiada
        vista = x.huella
        for _ in range(REENVIOS + 1):
            if not x.objetivos:
                return x.vista                               # ya está hecho
            try:
                with _sin_detalles():
                    self._corregir(cx, op, x.objetivos, {**x.payload, "vista": {"revision": x.revision}}, motivo)
                return x.vista
            except VistaCambiada:
                x = mirar(self._autorizar(cx.persona_id, cx.vault_id, cx.ambito_id, Permiso.dirigir))
                if x.huella != vista:
                    raise
        raise NoDisponible

    def _revelacion(self, cx: _Contexto, elementos: Sequence[ElementoRef], d: Destinatario, sesion: SesionView | None, motivo: str,
                    generacion: int, cita: str | None) -> Revelacion:
        session_id = sesion.session_id if sesion else None
        try:
            return Revelacion(
                schema_version=CONTRACT_VERSION, vault_id=cx.vault_id, ambito_id=cx.ambito_id, elementos=list(elementos), destinatario=d,
                revelacion_id=revelacion_id(cx.vault_id, cx.ambito_id, elementos, d, session_id, generacion=generacion),
                session_id=session_id, session_order=sesion.orden if sesion else None, concedida_por=cx.nombre,
                fuente=FuenteRevelacion(nota_es=motivo), procedencia=ProcedenciaRevelacion.manual, generacion=generacion,
                tras_revocacion=cita, registrada_en=self._reloj(), motivo_es=motivo)
        except ValidationError:
            raise PeticionInvalida from None

    def _revelado(self, cx: _Contexto, elementos: Sequence[ElementoRef], d: Destinatario, sesion: SesionView | None, motivo: str,
                  generacion: int | None, cita: str | None = None) -> tuple[Revelacion | None, RevelarView]:
        """La revelación y a quién llega, con la misma regla con la que el escritor la concede. Sin `generacion`, ya está hecha."""
        r, llega, quien = None, [], cx.p.destinatario(d)
        if quien is None:
            raise NoEncontrado
        if generacion is not None:
            r = self._revelacion(cx, elementos, d, sesion, motivo, generacion, cita)
            s = cx.b.nodo(M.SESION, r.session_id)
            miembros = [Membresia.model_validate_json(m["contenido"]) for m in cx.b.buscar(M.MEMBRESIA, "ambito_id", [cx.ambito_id])
                        if (g := cx.b.nodo(M.GRUPO, m["grupo_id"])) is not None and g["estado"] == "vigente"]
            with _sin_detalles():
                ids = materializar_concesiones(r, Sesion.model_validate_json(s["contenido"]) if s is not None else None, miembros,
                                               self._reloj()).beneficiarios
            juegan = self._accesos.quien_juega(cx.vault_id)
            llega = sorted((LlegaView(personaje_id=i, nombre=cx.p.entidades[i].label, personas=[n for _, n in juegan.get(i, [])])
                            for i in ids if i in cx.p.entidades), key=lambda x: (x.nombre, x.personaje_id))
            if not llega:                                    # haya o no alguien que no ve
                raise SinDestinatarios
        vistos = cx.p.visibles(elementos)
        huella = M.huella("revelar", d.canonico(), str(generacion), sesion.model_dump_json() if sesion else "",
                          *(x.model_dump_json() for x in vistos), "llega", *(x.model_dump_json() for x in llega))
        return r, RevelarView(huella=huella, elementos=vistos, destinatario_es=quien, sesion=sesion, llega=llega, ya_revelado=r is None,
                              aviso_es=AL_REVELAR)

    def _exige_que_se_pueda(self, cx: _Contexto, objetivos: list[str], payload: dict[str, Any]) -> Alcance:
        """Lo que el escritor no admitiría, dicho ya al mirar. Si se puede, lo que dice que pasaría."""
        with _sin_detalles():
            a = self._alcance_de(cx, CorrectionOp.revelar, objetivos, payload)
        if a.codigo is not None:
            raise _rechazo([a.codigo])
        return a

    def _con_lo_cerrado(self, cx: _Contexto, v: RevelarView, a: Alcance) -> RevelarView:
        """Y, de las citas que se revelan, aquellas cuyo documento o fragmento había cerrado alguien: que se le abren a quien llega se sabe antes. Y
        las que ni así leerá, porque está sin clasificar o denegado."""
        suyas, tapan = cx.p.reveladas_aunque_cerrado(a.revelada_aunque_cerrado), self._tapan(cx, a.siguen_sin_verse)
        return v.model_copy(update={"reveladas_aunque_cerrado": suyas, "siguen_sin_verse": tapan, "huella": M.huella(
            "aunque cerrado", v.huella, *(x.model_dump_json() for x in suyas), "sin verse", *(x.model_dump_json() for x in tapan))
            }) if suyas or tapan else v

    def _por_revelar(self, elementos: Sequence[ElementoRef], destinatario: Destinatario, session_id: str | None, motivo: str) \
            -> Callable[[_Contexto], _PorMandar]:
        if not elementos or len({(e.tipo, e.id, e.subclave) for e in elementos}) != len(elementos) or \
                any(e.tipo in (T.atributo, T.relacion) for e in elementos):
            raise PeticionInvalida

        def mirar(cx: _Contexto) -> _PorMandar:
            p, d = cx.p, destinatario
            if any(p.texto(e) is None for e in elementos):
                raise NoEncontrado
            sesion = next((s for s in p.sesiones if s.session_id == session_id and s.ambito_id == cx.ambito_id), None)
            if session_id is not None and sesion is None:
                raise NoEncontrado
            conocido = {TipoDestinatario.personaje: lambda: d.id in p.entidades,
                        TipoDestinatario.grupo: lambda: any(g.grupo_id == d.id and g.ambito_id == cx.ambito_id for g in p.grupos),
                        TipoDestinatario.participantes_sesion: lambda: True}.get(d.tipo, lambda: False)
            if not conocido():
                raise NoEncontrado
            objetivos, lectores = sorted({e.id for e in elementos}), self._lectores(cx)
            generacion, cita = generacion_libre(cx.b, cx.ambito_id, elementos, d, session_id, lectores)
            if generacion is None:                           # si no abrió todo lo que ve quien la repite, no está hecha: lo dice el escritor
                r = self._revelacion(cx, elementos, d, sesion, motivo, *self._la_vigente(cx, elementos, d, session_id, lectores))
                self._exige_que_se_pueda(cx, objetivos, {"revelacion": r.model_dump(mode="json")})
            r, v = self._revelado(cx, elementos, d, sesion, motivo, generacion, cita)
            if r is None:
                return _PorMandar([], {}, v, cx.b.revision, v.huella)
            payload = {"revelacion": r.model_dump(mode="json")}
            v = self._con_lo_cerrado(cx, v, self._exige_que_se_pueda(cx, objetivos, payload))
            return _PorMandar(objetivos, payload, v, cx.b.revision, v.huella)
        return mirar

    @de_una_boveda
    def que_revela(self, persona_id: str, vault_id: str, ambito_id: str, elementos: Sequence[ElementoRef], destinatario: Destinatario,
                   session_id: str | None) -> RevelarView:
        """Qué se revelaría, a qué personajes llega y quién juega cada uno. No cambia nada."""
        mirar = self._por_revelar(elementos, destinatario, session_id, "consulta")
        return mirar(self._autorizar(persona_id, vault_id, ambito_id, Permiso.dirigir)).vista

    @de_una_boveda
    def revelar(self, persona_id: str, vault_id: str, ambito_id: str, elementos: Sequence[ElementoRef],
                destinatario: Destinatario, session_id: str | None, motivo: str, *, huella: str | None = None) -> RevelarView:
        """Con la huella de `que_revela`: si ha cambiado a quién llega, no se revela nada. Repetir una revelación vigente no hace nada, salvo que la
        diera la regla automática o se haya cerrado algo después: entonces es otra orden, la de quien la repite. O
        `RevelacionNoAdmitida` si no abrió todo lo que ve quien la repite; si se había revocado, es otra generación y lo cita."""
        motivo = motivo_valido(motivo)
        mirar = self._por_revelar(elementos, destinatario, session_id, motivo)
        objeto = ",".join(sorted(e.id for e in elementos))
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "revelar", objeto, motivo=motivo, sesion=session_id,
                         destinatario=destinatario.canonico()) as cx:
            return self._manda(cx, CorrectionOp.revelar, mirar, motivo, huella)

    @staticmethod
    def _la_vigente(cx: _Contexto, elementos: Sequence[ElementoRef], d: Destinatario, session_id: str | None,
                    lectores: Sequence[ContextoLector]) -> tuple[int, str | None]:
        """Generación y cita de la suya que sigue en pie. Solo si `generacion_libre` dice que la hay."""
        quien, n, res = QuienOrdena(cx.b, lectores), 0, (0, None)
        while hay := las_suyas(cx.b, elementos, revelacion_id(cx.vault_id, cx.ambito_id, elementos, d, session_id, generacion=n), quien):
            res = next(((n, revelacion_de(x).tras_revocacion) for x in hay if x["estado"] == "vigente"), res)
            n += 1
        return res

    @de_una_boveda
    def revocar(self, persona_id: str, vault_id: str, ambito_id: str, revelacion: str, motivo: str) -> None:
        """Revoca una revelación entera, si se ve algo de cada cosa que reveló. El historial se conserva."""
        motivo = motivo_valido(motivo)

        def mirar(cx: _Contexto) -> _PorMandar:
            r = next((r for r in cx.p.revelaciones if r.revelacion_id == revelacion and r.ambito_id == ambito_id), None)
            if r is None:
                raise NoEncontrado
            return _PorMandar([revelacion], {}, None, cx.b.revision, r.model_dump_json())

        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "revocar", revelacion, motivo=motivo) as cx:
            try:
                self._manda(cx, CorrectionOp.revocar_revelacion, mirar, motivo, con_huella=False)
            except RevelacionNoAdmitida as e:                # su texto es para quien revela
                no = OrdenNoAplicable()
                no.codigos = getattr(e, "codigos", [])       # type: ignore[attr-defined]
                raise no from None

    def _por_resolver(self, propuesta_id: str, aceptar: bool) -> Callable[[_Contexto], _PorMandar]:
        def mirar(cx: _Contexto) -> _PorMandar:
            x = next((x for x in cx.p.propuestas if x.propuesta_id == propuesta_id and x.ambito_id == cx.ambito_id), None)
            if x is None:
                raise NoEncontrado
            payload = {"propuesta_id": propuesta_id, **({} if aceptar else {"descartar": True})}
            if not aceptar:
                return _PorMandar([propuesta_id], payload, None, cx.b.revision, x.model_dump_json())
            r = cx.b.nodo(M.PROPUESTA, propuesta_id)
            d, elementos = destinatario_de(r), [e.elemento for e in x.elementos]
            if d is None:
                raise SinDestinatarios
            sesion = next((s for s in cx.p.sesiones if s.session_id == r.get("session_id")), None)
            if sesion is None and r.get("session_id") is not None:
                raise NoEncontrado
            _, v = self._revelado(cx, elementos, d, sesion, "consulta", 0)
            v = self._con_lo_cerrado(cx, v, self._exige_que_se_pueda(cx, [propuesta_id], payload))
            return _PorMandar([propuesta_id], payload, v, cx.b.revision, v.huella)
        return mirar

    @de_una_boveda
    def que_revela_propuesta(self, persona_id: str, vault_id: str, ambito_id: str, propuesta_id: str) -> RevelarView:
        """Lo mismo que `que_revela`, de una propuesta: su huella se devuelve al aceptarla."""
        return self._por_resolver(propuesta_id, True)(self._autorizar(persona_id, vault_id, ambito_id, Permiso.dirigir)).vista

    @de_una_boveda
    def resolver_propuesta(self, persona_id: str, vault_id: str, ambito_id: str, propuesta_id: str, aceptar: bool, motivo: str, *,
                           huella: str | None = None) -> None:
        """Para aceptarla, con la huella de `que_revela_propuesta`; descartarla no enseña nada a nadie."""
        if type(aceptar) is not bool:
            raise PeticionInvalida
        motivo = motivo_valido(motivo)
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "resolver_propuesta", propuesta_id, motivo=motivo, aceptar=aceptar) as cx:
            self._manda(cx, CorrectionOp.revelar, self._por_resolver(propuesta_id, aceptar), motivo, huella, con_huella=aceptar)

    # ------------------------------------------------------------- cola y desaparecidos
    def _con_trabajos(self) -> Trabajos:
        if self._trabajos is None:
            raise OrdenNoAplicable
        return self._trabajos

    def _perspectiva(self, persona_id: str, vault_id: str, ambito_id: str) -> tuple[Instantanea, Proyeccion]:
        b, _, p, _ = self._lectura.perspectiva(vault_id, persona_id, Seleccion(ambito_id=ambito_id))
        return b, p

    @de_una_boveda
    def trabajos(self, persona_id: str, vault_id: str, ambito_id: str) -> list[TrabajoView]:
        """La cola que puede ver; para quien no puede ver nada, una lista vacía."""
        return self._con_trabajos().trabajos(*self._perspectiva(persona_id, vault_id, ambito_id))

    @de_una_boveda
    def desaparecidos(self, persona_id: str, vault_id: str, ambito_id: str) -> list[DesaparecidoView]:
        return self._con_trabajos().desaparecidos(*self._perspectiva(persona_id, vault_id, ambito_id))

    @de_una_boveda
    def omitidos(self, persona_id: str, vault_id: str, ambito_id: str) -> list[OmitidoView]:
        """Los ficheros que no se pueden leer: no llegan a la cola, y sin esto nadie sabría por qué faltan."""
        return self._con_trabajos().omitidos(*self._perspectiva(persona_id, vault_id, ambito_id))

    @del_sistema
    def carpetas_omitidas(self, persona_id: str) -> list[OmitidoView]:
        """Las carpetas que no pueden ser una bóveda, y por qué. Lanza `OSError` si el montaje no contesta."""
        self._cuentas.exigir_sistema(persona_id)
        return self._con_trabajos().carpetas_omitidas()

    @del_sistema
    def salud(self, persona_id: str) -> SaludView:
        """Si funciona cada parte, para quien administra el sistema. Pregunta a los modelos locales qué tienen, sin cargar ninguno. La que no
        contesta a tiempo cuenta como que no contesta."""
        self._cuentas.exigir_sistema(persona_id)
        nada = {"worker_vivo": None, "ultima_senal": None, "leyendo": None, "ultima_pasada": None, "avisos": []}
        ps = [] if self._proveedores is None else self._proveedores.modelos_locales()
        tarde = {"contesta": False, "error": "No ha contestado a tiempo."}
        r = self._sondas.preguntar({
            "publicado": self._lectura.contesta, **({"carpetas": self._trabajos.carpetas} if self._trabajos is not None else {}),
            **{f"modelo {x['proveedor_id']}": partial(self._proveedores.modelo_contesta, x["proveedor_id"]) for x in ps}})
        return SaludView(**(nada if self._trabajos is None else self._trabajos.salud()), publicado=bool(r["publicado"]),
                         carpetas=(r["carpetas"] or "no_se_lee") if "carpetas" in r else None,
                         modelos=[ModeloSaludView(**x, **(r[f"modelo {x['proveedor_id']}"] or tarde)) for x in ps])

    def _de_trabajo(self, persona_id: str, vault_id: str, ambito_id: str, job_id: str, accion: str, motivo: str, estados,
                    hacer: Callable[[_Contexto, TrabajoView], Any]) -> None:
        motivo, t = motivo_valido(motivo), self._con_trabajos()
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, accion, job_id, motivo=motivo) as cx:
            v = next((x for x in t.trabajos(cx.b, cx.p) if x.progreso.job_id == job_id), None)
            if v is None:
                raise NoEncontrado
            if v.progreso.state not in estados:
                raise OrdenNoAplicable
            cx.solicitar()
            with _sin_detalles():                            # p. ej., cambió de estado entretanto
                hacer(cx, v)

    @de_una_boveda
    def reanudar_trabajo(self, persona_id: str, vault_id: str, ambito_id: str, job_id: str, motivo: str) -> None:
        """Decisión expresa sobre un trabajo parcial, fallido o parado por emergencia: encola lo que falta."""
        motivo = motivo_valido(motivo)
        self._de_trabajo(persona_id, vault_id, ambito_id, job_id, "reanudar_trabajo", motivo, REANUDABLES,
                         lambda cx, v: self._con_trabajos().reanudar(v, cx.nombre, motivo))

    @de_una_boveda
    def descartar_trabajo(self, persona_id: str, vault_id: str, ambito_id: str, job_id: str, motivo: str) -> None:
        """Decisión de NO continuar un trabajo parado: deja de estar pendiente."""
        motivo = motivo_valido(motivo)

        def hacer(cx: _Contexto, v: TrabajoView) -> None:
            if not v.requiere_decision:
                raise OrdenNoAplicable
            self._con_trabajos().descartar(v, cx.nombre, motivo)
        self._de_trabajo(persona_id, vault_id, ambito_id, job_id, "descartar_trabajo", motivo, REANUDABLES, hacer)

    @de_una_boveda
    def procesar_documento(self, persona_id: str, vault_id: str, ambito_id: str, document_id: str, motivo: str) -> ProcesarView:
        """Encola su revisión vigente si aún no tiene trabajo, o si el último se canceló: repetirlo no duplica nada."""
        motivo, t = motivo_valido(motivo), self._con_trabajos()
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "procesar_documento", document_id, motivo=motivo) as cx:
            d = t.progreso_documento(cx.b, cx.p, document_id)
            if d is None:
                raise NoEncontrado
            if not d.vigente:
                raise OrdenNoAplicable
            cx.solicitar()
            with _sin_detalles():
                r = t.control.procesar_documento(vault_id, document_id)
            if r["job_id"] is None:                            # dejó de estar entretanto
                raise OrdenNoAplicable
        return ProcesarView(resultado=r["resultado"], job_id=r["job_id"], en_pausa=r["en_pausa"])

    @de_una_boveda
    def progreso_documento(self, persona_id: str, vault_id: str, ambito_id: str, document_id: str) -> ProgresoDocumentoView:
        v = self._con_trabajos().progreso_documento(*self._perspectiva(persona_id, vault_id, ambito_id), document_id)
        if v is None:
            raise NoEncontrado
        return v

    @de_una_boveda
    def progreso_boveda(self, persona_id: str, vault_id: str, ambito_id: str) -> ProgresoBovedaView:
        """De los documentos que puede ver en la cola; para quien no puede ver ninguno, cero."""
        return self._con_trabajos().progreso_boveda(*self._perspectiva(persona_id, vault_id, ambito_id))

    @de_una_boveda
    def incidencias(self, persona_id: str, vault_id: str, ambito_id: str, *, codigo: str | None = None, desde: float | None = None,
                    hasta: float | None = None, limite: int = 100) -> list[IncidenciaView]:
        """Las de los trabajos que puede ver, la más reciente primero. `desde` y `hasta`: segundos desde 1970 (UTC)."""
        _periodo(desde, hasta)
        if type(limite) is not int or not 1 <= limite <= 500 or not isinstance(codigo, str | None):
            raise PeticionInvalida
        return self._con_trabajos().incidencias(*self._perspectiva(persona_id, vault_id, ambito_id), codigo, desde, hasta, limite)

    @del_sistema
    def metricas(self, persona_id: str, vault_id: str | None = None, *, desde: float | None = None, hasta: float | None = None) -> dict[str, Any]:
        """Solo para quien administra el sistema. De todas: los agregados de la cola y del uso de proveedores (`ControlWorker.metricas`). De
        una: solo su consumo y por días completos, porque cuántos trabajos o documentos tiene contaría los que no ve. `hasta`: hasta dónde llega.
        Redondeado (`_consumo`)."""
        self._cuentas.exigir_sistema(persona_id)
        _periodo(desde, hasta)
        if vault_id is not None:
            desde, hasta = self._dias_completos(desde, hasta)
        m = self._con_trabajos().control.metricas(vault_id, desde=desde, hasta=hasta)
        if vault_id is None:
            return m
        por = (m["uso"] or {}).get("por_proveedor", {})
        return {"vault_id": vault_id, "hasta": hasta, "consumo": _consumo(*por.values()),
                "por_proveedor": {i: _consumo(x) for i, x in por.items()}}

    def _dias_completos(self, desde: float | None, hasta: float | None) -> tuple[float | None, float]:
        """Con ventanas cortas, o preguntando cada poco por el día en curso, el consumo de una bóveda diría cuántas llamadas hubo y cuándo. Solo
        días UTC enteros y ya terminados; sin `hasta`, hasta el último."""
        hoy = int(self._reloj().timestamp()) // _DIA * _DIA
        if any(x is not None and (x < 0 or x % _DIA) for x in (desde, hasta)) or (hasta is not None and hasta > hoy):
            raise PeticionInvalida
        hasta = hoy if hasta is None else hasta
        if desde is not None and desde >= hasta:
            raise PeticionInvalida
        return desde, hasta

    # Lo que es de la cola de una bóveda entera: administrar o dirigir su raíz, o administrar el sistema. No abre contenido, así
    # que no devuelve ni una cuenta: puede haber documentos que quien lo ordena no ve.
    def _es_del_sistema(self, persona_id: str) -> bool:
        try:
            self._cuentas.exigir_sistema(persona_id)
        except SinPermiso:
            return False
        return True

    def _de_la_cola(self, persona_id: str, vault_id: str | None, accion: str, motivo: str) -> contextlib.AbstractContextManager[_Contexto]:
        """Quien administra el sistema puede también con una bóveda de la que aún no se ha publicado nada."""
        t = self._con_trabajos()
        if vault_id is None:
            return self._orden(persona_id, None, None, None, accion, "cola", motivo=motivo)
        if not isinstance(vault_id, str):
            raise PeticionInvalida
        raiz = ambito_raiz(vault_id)
        if not self._es_del_sistema(persona_id):
            return self._orden(persona_id, vault_id, raiz, GESTION, accion, "cola", motivo=motivo, gestion=True)
        if not self._hay_boveda(t, vault_id):
            raise NoEncontrado
        return self._orden(persona_id, vault_id, raiz, None, accion, "cola", motivo=motivo)

    @staticmethod
    def _hay_boveda(t: Trabajos, vault_id: str) -> bool:
        """Con documentos, en pausa o con su carpeta, aunque aún no se haya mirado: antes de empezar es cuando más falta hace pausarla."""
        if t.lector.documentos(vault_id) or any(x.vault_id == vault_id for x in t.pausas(vault_id)):
            return True
        try:
            return vault_id in t.lector.bovedas()[0]
        except OSError as e:                                  # el montaje no contesta: no se sabe
            raise NoDisponible from e

    @de_una_boveda
    def procesar_boveda(self, persona_id: str, vault_id: str, motivo: str) -> None:
        """Encola todo lo nuevo o cambiado. Lo que pasa después, en `progreso_boveda`: solo de lo que cada uno ve."""
        if vault_id is None:
            raise PeticionInvalida
        motivo = motivo_valido(motivo)
        with self._de_la_cola(persona_id, vault_id, "procesar_boveda", motivo) as cx:
            # Solo a quien administra el sistema: a quien gestiona sin leer no se le dice si hay documentos.
            if self._es_del_sistema(persona_id) and not any(x["estado"] == "vigente" for x in self._con_trabajos().lector.documentos(vault_id).values()):
                raise NadaQueProcesar
            cx.solicitar()
            with _sin_detalles():
                self._con_trabajos().control.procesar_boveda(vault_id)

    @de_una_boveda
    def admite_subidas(self, persona_id: str, vault_id: str) -> bool:
        """Si se ofrece `subir_documento`, a quien podría darla. Sin conectar con el servidor."""
        self._autorizar(persona_id, vault_id, ambito_raiz(vault_id), Permiso.dirigir)
        try:
            return self._origenes is not None and self._origenes.admite_subidas()
        except ErrorIntegracion:                              # las conexiones no se pueden leer: lo dice su pantalla
            return False

    @de_una_boveda
    def subir_documento(self, persona_id: str, vault_id: str, nombre: str, fichero: BinaryIO, tamano: int, motivo: str) -> None:
        """Lo añade a la carpeta de la bóveda en Nextcloud, sin sobrescribir nada. Entra como cualquier otro: lo encuentra el lector y queda sin
        clasificar. Quien dirige la bóveda entera, y solo por una conexión que las admita. El nombre no va al registro.
        LÍMITE: si ya hay algo con ese nombre se le dice, aunque en la web no lo vea; sin decirlo no sabría qué cambiar."""
        motivo, raiz = motivo_valido(motivo), ambito_raiz(vault_id)
        with self._orden(persona_id, vault_id, raiz, Permiso.dirigir, "subir_documento", None, motivo=motivo) as cx:
            if self._origenes is None:
                raise NoSePuedeSubir("sin_conexion")
            cx.solicitar()
            try:
                self._origenes.subir(persona_id, vault_id, nombre, fichero, tamano)
            except SubidaRechazada as e:
                raise NoSePuedeSubir(e.codigo) from None
            except SubidaPudoSustituir:
                raise PudoSustituirse from None
            except SubidaSinConfirmar:                        # `_orden` lo anota y lo dice así
                raise
            except ErrorIntegracion as e:                      # antes de enviar nada
                raise NoSePuedeSubir(e.codigo) from None

    @de_una_boveda
    def pausar(self, persona_id: str, motivo: str, vault_id: str | None = None) -> bool:
        """La de una bóveda o, sin ella, la de toda la cola (solo quien administra el sistema). Lo que está en marcha cede entre
        fragmentos y conserva lo hecho. `False` si ya estaba. No es la parada de emergencia."""
        return self._pausa(persona_id, motivo, vault_id, "pausar")

    @de_una_boveda
    def quitar_pausa(self, persona_id: str, motivo: str, vault_id: str | None = None) -> bool:
        """Quita esa pausa y ninguna otra: con la de toda la cola puesta, la bóveda sigue parada. `False` si no estaba."""
        return self._pausa(persona_id, motivo, vault_id, "quitar_pausa")

    def _pausa(self, persona_id: str, motivo: str, vault_id: str | None, accion: str) -> bool:
        motivo = motivo_valido(motivo)
        with self._de_la_cola(persona_id, vault_id, accion, motivo) as cx:
            cx.solicitar()
            with _sin_detalles():
                return getattr(self._con_trabajos().cola, accion)(autor=cx.nombre, motivo=motivo, vault_id=vault_id)

    @de_una_boveda
    def pausas(self, persona_id: str, vault_id: str | None = None) -> list[PausaView]:
        """Las que hay, para quien puede ponerlas."""
        if not self._es_del_sistema(persona_id):
            if not isinstance(vault_id, str):
                raise SinPermiso
            self._accesos.exigir(persona_id, vault_id, ambito_raiz(vault_id), GESTION)
        return self._con_trabajos().pausas(vault_id)

    @del_sistema
    def paradas(self, persona_id: str) -> ParadasView | None:
        """Las paradas de emergencia en pie, todas, con el aviso de lo que supone levantarlas. Son de todas las bóvedas: solo las ve y
        las levanta quien administra el sistema."""
        self._cuentas.exigir_sistema(persona_id)
        return self._con_trabajos().paradas()

    @del_sistema
    def levantar_parada(self, persona_id: str, vistas: Collection[int], motivo: str) -> None:
        """La cola vuelve a trabajar. `vistas`: el `n` de todas las que se le mostraron; si hay otra en pie, `OtraParada`."""
        if not isinstance(vistas, (list, tuple, set, frozenset)) or not vistas or any(type(n) is not int for n in vistas):
            raise PeticionInvalida
        motivo, t = motivo_valido(motivo), self._con_trabajos()
        with self._orden(persona_id, None, None, None, "levantar_parada", "cola", motivo=motivo, paradas=sorted(vistas)) as cx:
            cx.solicitar()
            with _sin_detalles():
                t.levantar(vistas, cx.nombre, motivo)

    @de_una_boveda
    def cancelar_trabajo(self, persona_id: str, vault_id: str, ambito_id: str, job_id: str, motivo: str) -> None:
        self._de_trabajo(persona_id, vault_id, ambito_id, job_id, "cancelar_trabajo", motivo, CANCELABLES,
                         lambda cx, v: self._con_trabajos().cola.pedir_cancelacion(job_id))

    @de_una_boveda
    def resolver_desaparecido(self, persona_id: str, vault_id: str, ambito_id: str, document_id: str, conservar: bool, motivo: str, *,
                              huella: str | None = None) -> AlcanceView | None:
        """Conservar lo publicado, o confirmar la baja: su fuente deja de verse y de sostener afirmaciones. Nunca borra. Si alguien seguiría
        leyendo algo de lo que dice porque se le reveló, `SiguenRevelados`, y se repite con su huella. Devuelve lo que se sigue leyendo."""
        if type(conservar) is not bool:
            raise PeticionInvalida
        motivo, t = motivo_valido(motivo), self._con_trabajos()
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "resolver_desaparecido", document_id, motivo=motivo,
                         conservar=conservar) as cx:
            if not any(x.document_id == document_id for x in t.desaparecidos(cx.b, cx.p)):
                raise NoEncontrado
            if not conservar:
                with _sin_detalles():
                    siguen = self._ensayada(cx, lambda hoy: fuentes.retirar(hoy, document_id, cx.nombre, "consulta")).siguen
                if siguen and huella != _huella_sin_cita([], siguen):
                    raise SiguenRevelados(siguen, _huella_sin_cita([], siguen))
            cx.solicitar()
            with _sin_detalles():
                r = (t.decisiones.conservar if conservar else t.decisiones.confirmar_baja)(
                    vault_id, document_id, autor=cx.nombre, motivo=motivo, **({} if conservar else {"lectores": self._lectores(cx)}))
            return None if conservar else AlcanceView(siguen_revelados=self._siguen(cx, r["siguen_revelados"]))

    @de_una_boveda
    def regresos(self, persona_id: str, vault_id: str, ambito_id: str) -> list[RegresoView]:
        return self._con_trabajos().regresos(*self._perspectiva(persona_id, vault_id, ambito_id))

    @de_una_boveda
    def resolver_regreso(self, persona_id: str, vault_id: str, ambito_id: str, document_id: str, huella: str, readmitir: bool, motivo: str) -> None:
        """Un documento dado de baja ha vuelto: readmitirlo, o mantener la baja. `ambito_id` y `huella`: los que enseña `regresos`."""
        if type(readmitir) is not bool:
            raise PeticionInvalida
        motivo, t = motivo_valido(motivo), self._con_trabajos()
        with self._orden(persona_id, vault_id, ambito_id, Permiso.clasificar, "resolver_regreso", document_id, motivo=motivo,
                         readmitir=readmitir) as cx:
            v = next((x for x in t.regresos(cx.b, cx.p) if x.document_id == document_id and x.ambito_id == ambito_id), None)
            if v is None:
                raise NoEncontrado
            if v.huella != huella:
                raise RegresoCambiado
            cx.solicitar()
            with _sin_detalles():
                t.resolver_regreso(vault_id, v, readmitir, cx.nombre, motivo)

    # ------------------------------------------------------------- campañas, partidas y cambio de ámbito
    @de_una_boveda
    def preparar_boveda(self, persona_id: str, vault_id: str, nombre: str, motivo: str) -> None:
        """Le pone nombre, y si aún no se ha publicado nada en ella la deja lista para crear ámbitos y dar permisos antes de leer el primer
        documento. No la lee nadie por esto: el acceso se da aparte. Solo quien administra el sistema."""
        if not isinstance(vault_id, str) or not re.fullmatch(VAULT_ID_PATTERN, vault_id) or not isinstance(nombre, str) \
                or not 0 < len(nombre.strip()) <= 200:
            raise PeticionInvalida
        motivo, raiz = motivo_valido(motivo), ambito_raiz(vault_id)
        with self._orden(persona_id, vault_id, raiz, None, "preparar_boveda", raiz, motivo=motivo) as cx:
            cx.solicitar()                                   # el nombre puede contar algo: al registro va solo el id
            with _sin_detalles():
                r = self._escritor.registrar_ambito(AmbitoRef(ambito_id=raiz, nivel=NivelAmbito.boveda), " ".join(nombre.split()), cx.nombre)
            self._exigir(r)

    @de_una_boveda
    def crear_ambito(self, persona_id: str, vault_id: str, padre_id: str, nivel: str, nombre: str, motivo: str) -> AmbitoCreadoView:
        """Registra una campaña, una partida, una obra… dentro de `padre_id`, que tiene que administrar. Repetirla no crea
        otra. Nadie entra en ella hasta que se le dé la pertenencia (`AdministracionAccesos`)."""
        try:
            n = NivelAmbito(nivel)
        except ValueError:
            raise PeticionInvalida from None
        if n == NivelAmbito.boveda or not isinstance(nombre, str) or not 0 < len(nombre.strip()) <= 200:
            raise PeticionInvalida
        motivo = motivo_valido(motivo)
        with self._orden(persona_id, vault_id, padre_id, Permiso.administrar, "crear_ambito", None, motivo=motivo, gestion=True,
                         nivel=n.value) as cx:
            cx.solicitar()
            with _sin_detalles():
                a = self._escritor.crear_ambito(vault_id, n, nombre, cx.nombre, padre_id)
            cx.objeto = a.ambito_id                          # el nombre puede contar algo: al registro va solo el id
        return AmbitoCreadoView(ambito_id=a.ambito_id, nivel=a.nivel, nombre=" ".join(nombre.split()), padre_id=padre_id,
                                siguiente_es=ASIGNAR_DIRECCION)

    # ............................................................. sesiones y grupos
    def _registra(self, persona_id: str, vault_id: str, ambito_id: str, accion: str, objeto: str, etiqueta: str, preparar: _PorRegistrar,
                  registrar: Callable[[Contexto, Any], Any], mandar: Callable[..., PublicationReceipt], motivo: str, huella: str | None,
                  aviso: Callable[[_Contexto], str]) -> RegistrarView:
        """Sin `huella`, solo dice qué se abriría y a quién; para registrarlo se repite con la suya. Si entretanto otra persona cambió lo que se
        vio (participantes, «compartida», la membresía), no se registra."""
        motivo = motivo_valido(motivo)
        if huella is None:
            return self._al_registrar(self._autorizar(persona_id, vault_id, ambito_id, Permiso.dirigir), preparar, registrar, aviso)[1]
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, accion, objeto, motivo=motivo) as cx:
            for _ in range(REENVIOS + 1):
                nuevo, v = self._al_registrar(cx, preparar, registrar, aviso)
                if v.huella != huella:
                    raise VistaCambiada
                lectores = self._lectores(cx)
                cx.solicitar()
                try:
                    with _sin_detalles():
                        self._ejecutar(cx, lambda: mandar(nuevo, {"revision": cx.b.revision}, lectores), etiqueta, objeto, volcar(nuevo))
                    return v
                except VistaCambiada:                        # se vuelve a mirar: solo se reenvía si quien ordena vería lo mismo
                    ahora = self._autorizar(persona_id, vault_id, ambito_id, Permiso.dirigir)
                    cx.b, cx.p = ahora.b, ahora.p
            raise NoDisponible

    def _al_registrar(self, cx: _Contexto, preparar: _PorRegistrar, registrar: Callable[[Contexto, Any], Any],
                      aviso: Callable[[_Contexto], str]) -> tuple[Any, RegistrarView]:
        """Lo que se registraría y lo que quien ordena vería de más. Lo calcula el escritor sobre un borrador que nunca se escribe."""
        def ensayo(b: Borrador) -> tuple[Any, tuple[Any, ...], dict[str, list[Registro]]] | None:
            hoy = Contexto(b, self._reloj())
            if hoy.revision != cx.b.revision:                # se ha publicado algo entretanto
                return None
            nuevo, pedido = preparar(cx, hoy)
            registrar(hoy, nuevo)
            plan, tocados = b.plan(), {}
            for e in {*plan.crear, *plan.cambiar} & {*ETIQUETAS}:
                ids = [*(r["id"] for r in plan.crear.get(e, ())), *(i for i, _ in plan.cambiar.get(e, ()))]
                tocados[e] = [r for i in ids if (r := b.nodo(e, i)) is not None]
            return nuevo, pedido, tocados
        for _ in range(REENVIOS):
            with _sin_detalles():
                x = self._lectura.ensayar(cx.vault_id, ensayo)
            if x is None:
                ahora = self._autorizar(cx.persona_id, cx.vault_id, cx.ambito_id, Permiso.dirigir)
                cx.b, cx.p = ahora.b, ahora.p
                continue
            nuevo, pedido, tocados = x
            despues = cx.b.con({e: [*{r["id"]: r for r in (*cx.b.todos(e), *rs)}.values()] for e, rs in tocados.items()})
            p = self._lectura.alcance(despues, cx.persona_id, cx.ambito_id)[1]
            habia = {r.revelacion_id for r in cx.p.revelaciones}
            abre = [r for r in p.revelaciones if r.revelacion_id not in habia]
            citan = []
            if isinstance(nuevo, Sesion) and cx.b.nodo(M.SESION, nuevo.session_id) is None:
                citan = [ref_de(r) for e in (M.AFIRMACION, M.EVENTO) for r in cx.b.todos(e)
                         if any(isinstance(v, str) and nuevo.session_id in v for v in r.values())]
            salian = {clave_elemento(v.elemento) for v in cx.p.visibles(citan)}
            aparecen = [v for v in p.visibles(citan) if clave_elemento(v.elemento) not in salian]
            dice = aviso(cx)
            huella = M.huella("registrar", json.dumps(pedido, ensure_ascii=False), *(r.model_dump_json() for r in abre), "aparecen",
                              *(v.model_dump_json() for v in aparecen), dice)
            return nuevo, RegistrarView(huella=huella, abre=abre, aparecen=aparecen, aviso_es=dice)
        raise NoDisponible

    def _personajes(self, cx: _Contexto) -> frozenset[str]:
        """Los que se juegan en su ámbito, o en uno que cuelga de él, y ve quien ordena. Los demás son como si no existieran."""
        suyos = {r["id"] for r in cx.b.todos(M.AMBITO) if cx.ambito_id in (r["id"], *(r.get("cadena") or ()))}
        return frozenset(i for i in self._accesos.personajes_de(cx.vault_id, suyos) if i in cx.p.entidades)

    @de_una_boveda
    def registrar_sesion(self, persona_id: str, vault_id: str, ambito_id: str, orden: int, titulo: str, motivo: str, *,
                         fecha_juego: date | None = None, participantes: Sequence[str] = (), compartida: bool = False,
                         version: str | None = None, huella: str | None = None) -> RegistrarView:
        """Registra la sesión número `orden` o la cambia: queda con lo que se da aquí. Para cambiarla, `version`, la de `SesionView` al abrir
        el formulario: si ya no es esa, o si se creía nueva y no lo es, `VistaCambiada`, también al mirar. Si en ella participa alguien que quien ordena no ve,
        sigue en ella sin que se le diga."""
        titulo = _nombre_valido(titulo)
        if type(orden) is not int or not 0 <= orden <= _ORDEN_MAXIMO or type(compartida) is not bool or not _textos(vault_id, ambito_id) or \
                isinstance(participantes, str) or not _textos(*participantes) or len({*participantes}) != len(participantes) or \
                not (fecha_juego is None or type(fecha_juego) is date) or not isinstance(version, str | None):
            raise PeticionInvalida
        ident = _ident(sesion_id, vault_id, ambito_id, orden)

        def preparar(cx: _Contexto, hoy: Contexto) -> tuple[Sesion, tuple[Any, ...]]:
            r = hoy.b.nodo(M.SESION, ident)
            ya = Sesion.model_validate_json(r["contenido"]) if r is not None else None
            estaban = {hoy.resolver(i) for i in ya.participantes_autorizados} if ya is not None else set()
            if not {*participantes} <= (estaban & {*cx.p.entidades}) | self._personajes(cx):
                raise NoEncontrado
            cadena = hoy.cadena(ambito_id)
            sin_ver = {i for i in estaban if i not in cx.p.entidades and hoy.disponible(i, cadena) is None}
            datos = dict(session_id=ident, vault_id=vault_id, ambito_id=ambito_id, orden=orden, titulo=titulo, fecha_juego=fecha_juego,
                         compartida=compartida, participantes_autorizados=sorted({*participantes} | sin_ver))
            igual = ya is not None and all(getattr(ya, k) == v for k, v in datos.items())
            suya = next((s for s in cx.p.sesiones if s.session_id == ident), None)
            if not igual:
                _es_la_que_vio(version, ya is not None, suya.version if suya is not None else None)
            vista = suya.model_dump_json() if suya is not None else None
            return ya if igual else Sesion(**datos, registrada_por=cx.nombre, registrada_en=self._reloj()), (
                vista, orden, titulo, str(fecha_juego), compartida, sorted(participantes))

        def aviso(cx: _Contexto) -> str:
            return AL_REGISTRAR_SESION if cx.b.buscar(M.SESION, "ambito_id", [ambito_id]) else f"{PRIMERA_SESION} {AL_REGISTRAR_SESION}"
        return self._registra(persona_id, vault_id, ambito_id, "registrar_sesion", ident, M.SESION, preparar, catalogo.registrar_sesion,
                              lambda s, vista, lectores: self._escritor.registrar_sesion(s, vista=vista, lectores=lectores), motivo, huella, aviso)

    @de_una_boveda
    def registrar_grupo(self, persona_id: str, vault_id: str, ambito_id: str, nombre: str, motivo: str) -> GrupoView:
        """Un grupo sin nadie: no abre nada. Repetirlo no crea otro, ni cambia cómo está escrito el que hay."""
        nombre, motivo = _nombre_valido(nombre), motivo_valido(motivo)
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "registrar_grupo", None, motivo=motivo) as cx:
            cx.objeto = ident = grupo_id(vault_id, ambito_id, nombre)       # el nombre puede contar algo: al registro va solo el id
            if (ya := next((g for g in cx.p.grupos if g.grupo_id == ident), None)) is not None:
                return ya
            g = Grupo(grupo_id=ident, vault_id=vault_id, ambito_id=ambito_id, nombre=nombre, registrado_por=cx.nombre, registrado_en=self._reloj())
            cx.solicitar()
            with _sin_detalles():
                self._ejecutar(cx, lambda: self._escritor.registrar_grupo(g), M.GRUPO, ident, volcar(g))
        return GrupoView(grupo_id=ident, ambito_id=ambito_id, nombre=nombre)

    @de_una_boveda
    def registrar_membresia(self, persona_id: str, vault_id: str, ambito_id: str, grupo: str, personaje_id: str, desde: int, hasta: int | None,
                            motivo: str, *, version: str | None = None, huella: str | None = None) -> RegistrarView:
        """Un personaje es del grupo desde la sesión `desde` hasta antes de `hasta`; sin `hasta`, sigue. Repetirla con otro `hasta` la cierra
        o la reabre, con la `version` de su `MiembroView` al abrir el formulario, como en `registrar_sesion`. No puede
        solaparse con otra suya."""
        if not _textos(vault_id, ambito_id, grupo, personaje_id) or not isinstance(version, str | None) or \
                type(desde) is not int or not 0 <= desde <= _ORDEN_MAXIMO or \
                (hasta is not None and (type(hasta) is not int or not desde < hasta <= _ORDEN_MAXIMO)):
            raise PeticionInvalida
        ident = _ident(membresia_id, vault_id, grupo, personaje_id, desde)

        def preparar(cx: _Contexto, hoy: Contexto) -> tuple[Membresia, tuple[Any, ...]]:
            g = next((g for g in cx.p.grupos if g.grupo_id == grupo and g.ambito_id == ambito_id), None)
            if g is None:
                raise NoEncontrado
            suyas = [m.model_dump() for m in g.miembros if m.personaje_id == personaje_id]
            if personaje_id not in self._personajes(cx) and not suyas:
                raise NoEncontrado
            r = hoy.b.nodo(M.MEMBRESIA, ident)
            ya = Membresia.model_validate_json(r["contenido"]) if r is not None else None
            if ya is None or ya.estado != "vigente" or ya.hasta_sesion_orden != hasta:
                _es_la_que_vio(version, ya is not None, next((m["version"] for m in suyas if m["desde_sesion_orden"] == desde), None))
                ya = Membresia(membresia_id=ident, vault_id=vault_id, ambito_id=ambito_id, grupo_id=grupo, personaje_id=personaje_id,
                               desde_sesion_orden=desde, hasta_sesion_orden=hasta, registrada_por=cx.nombre, registrada_en=self._reloj())
            return ya, (g.nombre, suyas, ident, hasta)
        return self._registra(persona_id, vault_id, ambito_id, "registrar_membresia", ident, M.MEMBRESIA, preparar, catalogo.registrar_membresia,
                              lambda m, vista, _: self._escritor.registrar_membresia(m, vista=vista), motivo, huella, lambda cx: AL_REGISTRAR_MIEMBRO)

    def _es_destino(self, b: Instantanea, persona_id: str, ambito_id: str) -> bool:
        """Registrado, a su alcance, y clasifica en él viendo todo lo que dependa de permisos."""
        if not isinstance(ambito_id, str):
            raise PeticionInvalida
        try:
            lector, p = self._lectura.alcance(b, persona_id, ambito_id)
        except NoEncontrado:
            return False
        return any(Permiso.clasificar in lector.ctx.permisos_por_ambito.get(a, ()) for a in lector.ctx.cadena()) and \
            p.sin_clasificar_visible(b.vault_id, ambito_id)

    @de_una_boveda
    def destinos(self, persona_id: str, vault_id: str, ambito_id: str) -> list[AmbitoView]:
        """Ámbitos a los que puede pasar un documento de `ambito_id`."""
        b = self._autorizar(persona_id, vault_id, ambito_id, Permiso.clasificar).b
        res = [vista_ambito(b, r["id"]) for r in b.todos(M.AMBITO) if r["id"] != ambito_id and self._es_destino(b, persona_id, r["id"])]
        return sorted(res, key=lambda v: (v.nombre, v.ambito_id))

    @de_una_boveda
    def reclasificar_documento(self, persona_id: str, vault_id: str, ambito_id: str, document_id: str, destino_id: str, motivo: str, *,
                               nivel: str | None = None, huella_simulada: str | None = None) -> InformeReclasificacion:
        """Pasa un documento de ámbito. Sin `huella_simulada` solo simula; para ejecutar se repite con la del informe.
        El informe cuenta también lo que no se ve en el ámbito: exige todos los permisos de contenido en los dos."""
        n, motivo = self._nivel(nivel) if nivel is not None else None, motivo_valido(motivo)
        with self._orden(persona_id, vault_id, ambito_id, Permiso.clasificar, "reclasificar_documento", document_id, motivo=motivo, destino=destino_id,
                         simular=huella_simulada is None) as cx:
            if not cx.p.sin_clasificar_visible(vault_id, ambito_id):
                raise SinPermiso
            if not self._es_destino(cx.b, persona_id, destino_id):
                raise AmbitoNoDisponible
            if not cx.p.ve_elemento(ElementoRef(tipo=T.documento, id=document_id), ambito_id):
                raise NoEncontrado
            cx.solicitar()
            cx.consta = False if huella_simulada is None else None          # simular no cambia nada
            with _sin_detalles():
                return self._escritor.reclasificar_ambito(vault_id, document_id, destino_id, cx.nombre, motivo, nivel=n,
                                                          simular=huella_simulada is None, huella_simulada=huella_simulada)

    # ------------------------------------------------------------- proveedores de IA y conexiones con el origen
    @del_sistema
    def proveedores(self, persona_id: str, orden: str, *args: Any, motivo: str | None = None, **kw: Any) -> Any:
        """Solo para quien administra el sistema: no son de ninguna bóveda. `AdministracionProveedores` impone sus propias reglas;
        aquí se autoriza y se anota. Un cambio exige `motivo`. Qué bóveda puede salir a un externo: `autorizar_externo`."""
        if orden in ("uso", "resumen_uso"):
            return self._uso(persona_id, orden, args, kw)
        return self._delegar(persona_id, self._proveedores, "proveedores", CONSULTAS_PROVEEDORES, CAMBIOS_PROVEEDORES, orden, args, kw, motivo)

    @de_una_boveda
    def autorizar_externo(self, persona_id: str, vault_id: str, proveedor_id: str, autorizado: bool, motivo: str) -> None:
        """Que un proveedor externo pueda recibir material de esa bóveda, o deje de poder. Lo decide quien administra el sistema y consta en el
        registro de la bóveda."""
        if type(autorizado) is not bool or not isinstance(vault_id, str) or not isinstance(proveedor_id, str):
            raise PeticionInvalida
        orden = "autorizar_boveda" if autorizado else "retirar_boveda"
        self._delegar(persona_id, self._proveedores, "proveedores", frozenset(), frozenset({orden}), orden, (proveedor_id, vault_id), {}, motivo,
                      vault_id=vault_id, ambito_id=ambito_raiz(vault_id))

    def _uso(self, persona_id: str, orden: str, args: tuple[Any, ...], kw: dict[str, Any]) -> Any:
        """El historial dice cuántas llamadas hubo. De una bóveda, eso es cuántos trabajos: solo se da lo que consumió. Las llamadas, una a
        una, van sin bóveda ni trabajo."""
        self._cuentas.exigir_sistema(persona_id)
        if self._proveedores is None:
            raise OrdenNoAplicable
        if args or (orden == "uso" and kw.get("vault_id") is not None):
            raise PeticionInvalida
        de_una = orden == "resumen_uso" and (kw.get("vault_id") is not None or kw.get("por") == "vault_id")
        if de_una:                                           # mismos días que `metricas`
            desde, hasta = self._dias_completos(_dia(kw.get("desde")), _dia(kw.get("hasta")))
            kw = {**kw, "desde": _iso(desde), "hasta": _iso(hasta)}
        r = getattr(self._proveedores, orden)(**kw)
        if orden == "uso":
            return [{k: v for k, v in x.items() if k not in ("vault_id", "job_id")} for x in r]
        return {i: _consumo(x) for i, x in r.items()} if de_una else r

    @del_sistema
    def origenes(self, persona_id: str, orden: str, *args: Any, motivo: str | None = None, **kw: Any) -> Any:
        """Las conexiones con Nextcloud, con las mismas reglas que `proveedores`."""
        return self._delegar(persona_id, self._origenes, "origenes", CONSULTAS_ORIGENES, CAMBIOS_ORIGENES, orden, args, kw, motivo)

    def _delegar(self, persona_id: str, servicio: Any, nombre: str, consultas: frozenset[str], cambios: frozenset[str], orden: str,
                 args: tuple[Any, ...], kw: dict[str, Any], motivo: str | None, **donde: str) -> Any:
        """Se anota sin los argumentos: uno puede ser una credencial."""
        self._cuentas.exigir_sistema(persona_id)
        if servicio is None:
            raise OrdenNoAplicable
        if orden in consultas:
            return getattr(servicio, orden)(*args, **kw)
        if orden not in cambios:
            raise PeticionInvalida
        motivo, accion, numero = motivo_valido(motivo), f"{nombre}_{orden}", uuid.uuid4().hex
        self._anotar(persona_id, accion, "solicitada", orden=numero, motivo=motivo, **donde)
        try:
            r = getattr(servicio, orden)(persona_id, *args, **kw)
        except BaseException as e:
            self._anotar(persona_id, accion, "rechazada" if isinstance(e, ErrorIntegracion) else "sin_confirmar", orden=numero, error=type(e).__name__, **donde)
            raise
        self._anotar(persona_id, accion, "hecha", orden=numero, **donde)
        return r
