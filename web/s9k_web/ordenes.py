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
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Collection, Iterable, Iterator, Mapping, Sequence

from pydantic import ValidationError

from s9k_contrato import CONTRACT_VERSION
from s9k_contrato.comun import MENOS_RESTRICTIVO, ElementoRef, NivelAmbito, NivelVisibilidad, TipoElemento as T, comparar_restriccion
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import (
    Correction,
    CorrectionOp,
    Destinatario,
    EstadoRevelacion,
    FuenteRevelacion,
    ProcedenciaRevelacion,
    PublicationReceipt,
    PublicationState,
    Revelacion,
    TipoDestinatario,
    revelacion_id,
)
from s9k_contrato.web import Permiso
from s9k_integracion.administracion_proveedores import AdministracionProveedores
from s9k_integracion.cola import ParadasSinVer
from s9k_integracion.errores import ErrorIntegracion, RegresoCambiado as RegresoYaEsOtro
from s9k_integracion.escritor import EscritorCanonico, modelo as M
from s9k_integracion.escritor.catalogo import YA_EXISTE
from s9k_integracion.escritor.contexto import ETIQUETA_DE, POR_DECIDIR, Contexto, NoAplicable, clave_elemento, ref_de
from s9k_integracion.escritor.correcciones import ANTES_LA_POSTERIOR, EN_OTRO_AMBITO, aplicar_correccion
from s9k_integracion.escritor.estado import Borrador
from s9k_integracion.escritor.fuentes import CLASIFICACION_CAMBIADA
from s9k_integracion.escritor.lectura import registros_del_elemento
from s9k_integracion.escritor.reclasificacion import InformeReclasificacion, reproyectar
from s9k_integracion.escritor.visto import VISTA_CAMBIADA

from .acceso import Seleccion
from .autenticacion import Autenticacion
from .base import Base, motivo_valido
from .directorio import AdministracionAccesos
from .errores import (AbiertoEnOtroAmbito, AbrirUnoAUno, AmbitoNoDisponible, AmbitoYaRegistrado, AplicadaEnParte, CierreSinVer,
                      ClasificacionCambiada, DeshacerAntesOtra, DeshacerSinVer, DocumentoMasReservado, ErrorLectura, FaltaDecidir, NoSePuedeDeshacer,
                      FaltanPiezas, HayMasPorDecidir, NoDisponible, NoEncontrado, OrdenNoAplicable, OtraParada, PeticionInvalida, RegresoCambiado,
                      SinConfirmar, SinPermiso, VistaCambiada)
from .instantanea import Instantanea, Registro
from .proyeccion import Proyeccion, es_deshacible, vista_ambito
from .servicio import ServicioLectura
from .trabajos import CANCELABLES, REANUDABLES, Trabajos
from .textos import (ASIGNAR_DIRECCION, CIERRE_DOCUMENTO, NOMBRE_EN_TITULOS, NOMBRE_LIMITES, NOMBRE_SE_LEE, NOMBRE_SIN_COMPROBAR, REVELADO_SIGUE,
                     SIGUEN_OCULTOS, SUSTITUYE_DECISIONES)
from .vistas import (AlcanceView, AmbitoCreadoView, AmbitoView, DesaparecidoView, DeshacerView, ElementoVisible, FragmentoView, NombreLegibleView,
                     ParadasView, PiezaCerradaView, PiezaConNombreView, PiezaView, RegresoView, TrabajoView)

_CON_AMBITO = frozenset({T.nombre, T.alias, T.descripcion, T.evento})
_NOMBRES = frozenset({T.nombre, T.alias})
_CLASIFICABLES = _CON_AMBITO | {T.entidad, T.afirmacion, T.equivalencia_identidad, T.evidencia, T.documento}       # un fragmento: `decidir_fragmento`

#: Órdenes de `AdministracionProveedores` que se ofrecen. `construir`, `politica` y `configuracion` no: son del motor.
CONSULTAS_PROVEEDORES = frozenset({"listar", "ver", "ajustes", "auditoria", "coste_maximo_prueba"})
CAMBIOS_PROVEEDORES = frozenset({
    "alta", "editar", "baja", "permitir_externos", "activar", "guardar_credencial", "borrar_credencial", "aceptar_privado",
    "retirar_privado", "autorizar_en_evaluacion", "retirar_de_evaluacion", "seleccionar", "probar"})


#: Lo que tiene nivel propio y se enseña al cerrar un documento. Los fragmentos se enseñan por sus citas.
_CON_NIVEL = (M.EVIDENCIA, M.AFIRMACION, M.EVENTO, M.EQUIVALENCIA, M.DESCRIPCION, M.NOMBRE, M.ENTIDAD)
_RECHAZOS: dict[str, type[OrdenNoAplicable]] = {
    CLASIFICACION_CAMBIADA: ClasificacionCambiada, YA_EXISTE: AmbitoYaRegistrado, VISTA_CAMBIADA: VistaCambiada,
    RegresoYaEsOtro.codigo: RegresoCambiado}
#: Con uno de estos se puede dar alguna corrección; cuál exige cada una lo dice `Proyeccion.correccion`.
_DE_CORREGIR = frozenset({Permiso.clasificar, Permiso.dirigir})
#: Veces que se reenvía una orden de visibilidad porque lo publicado cambió sin que cambiase lo que ve quien la da.
REENVIOS = 3
#: (piezas, objetivos, cambio): una corrección de una orden de visibilidad.
Paso = tuple[list[str], list[str], dict[str, Any]]
#: Lo que se decide, como lo ve quien ordena: por clave, su texto con su nivel, y los registros que hay detrás.
Vista = dict[str, tuple[str, frozenset[str]]]


def _rechazo(codigos: list[str]) -> OrdenNoAplicable:
    """El error de ese rechazo: uno propio si se puede explicar sin nombrar nada; si no, el general. Los códigos, al registro."""
    e = next((_RECHAZOS[c] for c in codigos if c in _RECHAZOS), OrdenNoAplicable)()
    e.codigos = codigos                                       # type: ignore[attr-defined]
    return e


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


def _impedimento(cx: _Contexto, codigo: str, antes: Sequence[str]) -> OrdenNoAplicable:
    """Para quien ya ve todo lo afectado. Que hay otras órdenes, y cuáles, solo si también las ve todas."""
    e: OrdenNoAplicable = NoSePuedeDeshacer()
    if codigo == ANTES_LA_POSTERIOR and antes and all(cx.p.correccion(i) is not None for i in antes):
        e = DeshacerAntesOtra(antes)
    elif codigo == EN_OTRO_AMBITO:
        e = AbiertoEnOtroAmbito()
    e.codigos = [codigo]                                      # type: ignore[attr-defined]
    return e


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


class ServicioOrdenes:
    def __init__(self, lectura: ServicioLectura, escritor: EscritorCanonico, base: Base, *, trabajos: Trabajos | None = None,
                 proveedores: AdministracionProveedores | None = None,
                 reloj: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._lectura, self._escritor, self._b, self._reloj = lectura, escritor, base, reloj
        self._trabajos, self._proveedores, self._cuentas = trabajos, proveedores, Autenticacion(base)
        self._accesos = AdministracionAccesos(base, lectura)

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

    def _gestionar(self, persona_id: str, vault_id: str, ambito_id: str, permiso: Permiso) -> _Contexto:
        if not isinstance(ambito_id, str) or not isinstance(persona_id, str):
            raise PeticionInvalida
        self._accesos.exigir(persona_id, vault_id, ambito_id, {permiso})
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
        c = self._correccion(cx, op, objetivos, payload, motivo, deshace)
        cx.solicitar()
        r = self._ejecutar(cx, lambda: self._escritor.apply_correction(c), M.CORRECCION, c.correction_id)
        if op == CorrectionOp.cambiar_visibilidad:
            cx.tras.append(c.correction_id)
        cx.sustituidas |= set((r.get("decisiones_sustituidas") if isinstance(r, dict) else getattr(r, "decisiones_sustituidas", None)) or ())

    def _correccion(self, cx: _Contexto, op: CorrectionOp, objetivos: Sequence[str], payload: dict[str, Any], motivo: str,
                    deshace: str | None = None) -> Correction:
        return Correction(
            schema_version=CONTRACT_VERSION, correction_id=self._id_nuevo(cx), vault_id=cx.vault_id, op=op, target_ids=list(objetivos),
            payload=payload, reason_es=motivo_valido(motivo), author=cx.nombre, undo_of=deshace, created_at=self._reloj())

    def _ejecutar(self, cx: _Contexto, mandar: Callable[[], PublicationReceipt], etiqueta: str, ident: str) -> PublicationReceipt | Registro:
        """Si falla, se mira lo publicado y no la respuesta: pudo aplicarse y perderse la confirmación. Devuelve el recibo o, si se
        perdió, lo que quedó publicado."""
        cx.consta = None
        try:
            r = mandar()
        except Exception:
            cx.consta, publicado = self._consta(cx.vault_id, etiqueta, ident)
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
        claves = {(r["elemento_clave"], r["ambito_id"]) for i in ids for e in (*_CON_NIVEL, M.FRAGMENTO) if (r := ahora.b.nodo(e, i)) is not None}
        propias = {r["revision"] for r in aplicadas}
        historial = self._lectura.ensayar(cx.vault_id, lambda b: b.buscar(M.CLASIFICACION, "elemento_clave", sorted({k for k, _ in claves}))) if claves else []
        return not any(x["revision"] > cx.b.revision and x["revision"] not in propias and (x["elemento_clave"], x["ambito_id"]) in claves
                       for x in historial)

    @staticmethod
    def _mirar(cx: _Contexto, e: ElementoRef) -> Vista:
        """El elemento con su nivel. Si ya no lo ve, para esa persona no existe."""
        if not cx.p.ve_elemento(e, cx.ambito_id):
            raise NoEncontrado
        rs = sorted((r["id"], r["nivel"], bool(r.get("hereda_de") or r.get("cautela_de")))
                    for r in registros_del_elemento(cx.b, e) if r["ambito_id"] == cx.ambito_id)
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

    def _clasificar(self, cx: _Contexto, e: ElementoRef, n: NivelVisibilidad, piezas: Mapping[str, str] | None, motivo: str,
                    vista: str | None = None) -> NombreLegibleView | AlcanceView:
        payload: dict[str, Any] = {"nivel": n.value}
        if e.tipo in _CON_AMBITO:
            payload |= {"elementos": [e.model_dump(mode="json")], "ambito_id": cx.ambito_id}
        if e.tipo in _NOMBRES:
            return self._clasificar_nombre(cx, e, n, piezas or {}, payload, motivo)
        if piezas:
            raise PeticionInvalida
        cierre = self._al_cerrar(cx, e.id, n) if e.tipo == T.documento else None
        if cierre is not None and cierre.cerradas and vista != cierre.huella:
            raise CierreSinVer

        def mirar(c: _Contexto) -> Vista:
            v = self._mirar(c, e)
            if cierre is not None:
                ahora = cierre if c is cx else self._al_cerrar(c, e.id, n)
                v["cierre"] = (ahora.huella if ahora is not None else "", frozenset())
            elif e.tipo == T.documento:                      # al abrirlo cuenta lo que contiene
                v |= self._mirar_fragmentos(c.p.fragmentos(e.id, c.ambito_id))
            return v
        self._visibilidad(cx, [([e.id], [e.id], payload)], mirar, motivo)
        return self._alcance(cx, cierre)

    # ............................................................. lo que cambia además del elemento
    @staticmethod
    def _sustituidas(cx: _Contexto, ids: Iterable[str], salvo: Collection[str] = ()) -> list[ElementoVisible]:
        """Las que ve, tal como las veía antes de la orden. `salvo`: lo que la propia orden decide."""
        rs = [r for i in sorted(set(ids) - set(salvo)) for e in (*_CON_NIVEL, M.FRAGMENTO)
              if (r := cx.b.nodo(e, i)) is not None and cx.p.ve_registro(e, i)]
        return cx.p.visibles(ref_de(r) for r in rs)

    def _alcance(self, cx: _Contexto, cierre: AlcanceView | None = None, salvo: Collection[str] = ()) -> AlcanceView:
        suyas = self._sustituidas(cx, cx.sustituidas, salvo)
        avisos = [*([CIERRE_DOCUMENTO, REVELADO_SIGUE] if cierre is not None else []), *([SUSTITUYE_DECISIONES] if suyas else [])]
        return (cierre or AlcanceView()).model_copy(update={"sustituidas": suyas, "aviso_es": " ".join(avisos) or None})

    def _al_cerrar(self, cx: _Contexto, document_id: str, n: NivelVisibilidad) -> AlcanceView | None:
        """Qué cerraría dejar el documento en `n`, según el propio escritor y sin escribir nada. None si no es más reservado."""
        if comparar_restriccion(n, NivelVisibilidad(cx.b.nodo(M.DOCUMENTO, document_id)["nivel"])) in ("menor", "igual"):
            return None
        c = self._correccion(cx, CorrectionOp.cambiar_visibilidad, [document_id], {"nivel": n.value}, "ensayo")

        def ensayo(b: Borrador) -> tuple[list[tuple[str, Registro, str]], set[str]]:
            borrador = Contexto(b, self._reloj())
            aplicar_correccion(borrador, c)
            cambios = b.plan().cambiar
            return [(e, r, nuevo["nivel"]) for e in _CON_NIVEL for i, nuevo in cambios.get(e, ())
                    if nuevo.get("nivel") and (r := cx.b.nodo(e, i)) is not None], borrador.sustituidas
        with _sin_detalles():
            cambian, decididas = self._lectura.ensayar(cx.vault_id, ensayo)
        cerradas, refs = [], set()
        for etiqueta, r, nivel in cambian:
            if not cx.p.ve_registro(etiqueta, r["id"]):      # aunque vea lo mismo en otro ámbito: ni su nivel ni que existe
                continue
            e = ref_de(r)
            refs.add(clave_elemento(e))
            for v in cx.p.visibles([e]):
                cerradas.append(PiezaCerradaView(elemento=e, texto_es=v.texto_es, ambito_id=r["ambito_id"], nivel_actual=r["nivel"],
                                                 nivel_nuevo=nivel))
        cerradas.sort(key=lambda x: (x.elemento.tipo.value, x.texto_es, x.model_dump_json()))
        suyas = self._sustituidas(cx, decididas)
        siguen = {r.revelacion_id: r for _, p in self._alcances(cx) for r in p.revelaciones      # también en las partidas que cuelgan de él
                  if r.estado in (None, EstadoRevelacion.vigente) and any(clave_elemento(x.elemento) in refs for x in r.elementos)}
        huella = M.huella("cierre", document_id, n.value, *(x.model_dump_json() for x in cerradas), "sustituidas", *(x.model_dump_json() for x in suyas))
        return AlcanceView(huella=huella, cerradas=cerradas, sustituidas=suyas, revelaciones=list(siguen.values()),
                           aviso_es=" ".join([CIERRE_DOCUMENTO, REVELADO_SIGUE, *([SUSTITUYE_DECISIONES] if suyas else [])]))

    def que_cierra(self, persona_id: str, vault_id: str, ambito_id: str, document_id: str, nivel: str) -> AlcanceView:
        """Lo que se cerraría con el documento al pasarlo a `nivel`. Su `huella` se devuelve en `clasificar` o `resolver_aviso`."""
        n = self._nivel(nivel)
        cx = self._autorizar(persona_id, vault_id, ambito_id, Permiso.clasificar)
        if not isinstance(document_id, str) or not cx.p.ve_elemento(ElementoRef(tipo=T.documento, id=document_id), ambito_id):
            raise NoEncontrado
        return self._al_cerrar(cx, document_id, n) or AlcanceView()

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
                que = (r["document_id"], r["cita"]) if e.tipo == T.evidencia else clave_elemento(e)
                grupos.setdefault((e.tipo, suyo, que, puede), []).append(x)
        res = {}
        for (tipo, suyo, _, puede), xs in grupos.items():
            e, rs = xs[0].elemento, [x.registro for x in xs]
            clave = f"{clave_elemento(e)}|{suyo}" if tipo in _CON_AMBITO else e.id
            res[clave] = (PiezaConNombreView(
                clave=clave, ambito_id=suyo, contexto_es=xs[0].contexto_es, decidible=puede,
                pieza=PiezaView(elemento=e, texto_es=" / ".join(dict.fromkeys(x.texto_es for x in xs)),
                                nivel=max((NivelVisibilidad(r["nivel"]) for r in rs), key=self._reserva),
                                por_decidir=any(r.get("hereda_de") or r.get("cautela_de") for r in rs))), rs)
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
                           motivo: str) -> NombreLegibleView:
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
        cambian = [i for i, x in elegidos.items() if hay[i][0].pieza.por_decidir or any(r["nivel"] != x for r in hay[i][1])]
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
        self._aplicar(cx, [*elegidos, suyo], [*pasos, ([suyo], [e.id], payload)], mirar, motivo)
        suyas = self._sustituidas(cx, cx.sustituidas, {r["id"] for i in elegidos for r in hay[i][1]})
        try:                                                 # lo que queda abierto, también lo publicado después del último paso
            ahora = _Contexto(self._lectura.publicado(cx.vault_id), None, cx.vault_id, cx.ambito_id, cx.persona_id, cx.nombre)
            v = self._legible(ahora, e, nombre, n, [v for v, _ in self._con_nombre(ahora, nombre).values()])
        except Exception:  # noqa: BLE001 - la orden ya está aplicada: se dice lo que se sabe
            v = self._legible(cx, e, nombre, n, [
                x.model_copy(update={"pieza": x.pieza.model_copy(update={"nivel": elegidos.get(i, x.pieza.nivel)})}) for i, (x, _) in hay.items()])
            v = v.model_copy(update={"aviso_es": f"{NOMBRE_SIN_COMPROBAR} {v.aviso_es}"})
        return v.model_copy(update={"sustituidas": suyas, "aviso_es": f"{SUSTITUYE_DECISIONES} {v.aviso_es}"}) if suyas else v

    def clasificar(self, persona_id: str, vault_id: str, ambito_id: str, elemento: ElementoRef, nivel: str, motivo: str, *,
                   piezas: Mapping[str, str] | None = None, vista: str | None = None) -> NombreLegibleView | AlcanceView:
        """Clasifica lo que está en cuarentena o cambia el nivel de lo ya clasificado. `ambito_id`: el del elemento.
        Un nombre o alias se decide con las `piezas` (clave -> nivel) que enseña `donde_se_lee`; devuelve
        las que quedan abiertas. Un documento más reservado cierra otras cosas: exige en `vista` la huella de `que_cierra`."""
        n, motivo = self._nivel(nivel), motivo_valido(motivo)
        if elemento.tipo not in _CLASIFICABLES:
            raise PeticionInvalida
        with self._orden(persona_id, vault_id, ambito_id, Permiso.clasificar, "clasificar", elemento.id, motivo=motivo, nivel=n.value,
                         tipo=elemento.tipo.value) as cx:
            if not cx.p.ve_elemento(elemento, ambito_id):
                raise NoEncontrado
            return self._clasificar(cx, elemento, n, piezas, motivo, vista)

    def fragmentos(self, persona_id: str, vault_id: str, ambito_id: str, document_id: str) -> list[FragmentoView]:
        """Cada fragmento con sus citas y afirmaciones, para decidirlas a la vez. Uno que no ve: lista vacía."""
        return self._autorizar(persona_id, vault_id, ambito_id, Permiso.clasificar).p.fragmentos(document_id, ambito_id)

    def decidir_fragmento(self, persona_id: str, vault_id: str, ambito_id: str, fragmento_id: str, niveles: Mapping[str, str],
                          motivo: str) -> AlcanceView:
        """Oculta o abre un fragmento con sus citas y afirmaciones. `niveles`: id -> nivel de TODO lo que muestra
        `fragmentos`; si falta algo no se hace nada. Primero lo más reservado; si falla a medias, `AplicadaEnParte` dice qué
        falta, y repetir la misma orden hace solo eso."""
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
            cambian = [i for i, x in piezas.items() if x.por_decidir or x.nivel != elegidos[i]]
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
            self._aplicar(cx, list(piezas), pasos, lambda c: self._mirar_fragmentos([c.p.fragmento(fragmento_id, ambito_id)]), motivo)
            return self._alcance(cx, salvo=elegidos)

    def resolver_aviso(self, persona_id: str, vault_id: str, ambito_id: str, aviso_id: str, nivel: str | None, motivo: str, *,
                       piezas: Mapping[str, str] | None = None, vista: str | None = None,
                       vistos: Collection[str] = ()) -> NombreLegibleView | AlcanceView | None:
        """De nivel: elige el del elemento avisado (el publicado, el de la fuente nueva u otro). De contradicción: sin
        nivel, se da por visto y se deja lo publicado; cambiar el dato es una corrección. `piezas` y `vista`: como en
        `clasificar`. Por decidir: un nivel para todos los fragmentos que esperan, y en `vistos` los ids de los que se enseñaron, los de
        `elementos` y los de `uno_a_uno`; estos últimos no se abren así, sino uno a uno: un fragmento con `decidir_fragmento`; una cita, con `clasificar`."""
        n, motivo = self._nivel(nivel) if nivel is not None else None, motivo_valido(motivo)
        with self._orden(persona_id, vault_id, ambito_id, Permiso.clasificar, "resolver_aviso", aviso_id, motivo=motivo,
                         nivel=n.value if n else None) as cx:
            a = next((x for x in cx.p.avisos if x.aviso_id == aviso_id and x.ambito_id == ambito_id), None)
            if a is None or not cx.p.ve_elemento(a.elemento, ambito_id):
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

                def mirar(c: _Contexto) -> Vista:
                    esperan = [x for y in c.p.avisos if y.clase == POR_DECIDIR and (y.elemento, y.ambito_id) == (doc, ambito_id)
                               for x in (*y.elementos, *y.uno_a_uno)]
                    v = self._mirar(c, doc) | {f"espera|{x.id}": ("", frozenset()) for x in esperan} | self._mirar_fragmentos(
                        c.p.fragmento(x.id, ambito_id) for x in esperan if x.tipo == T.fragmento)
                    for x in esperan:
                        v |= self._mirar(c, x) if x.tipo == T.evidencia else {}
                    return v
                self._visibilidad(cx, [([doc.id], [doc.id], {"nivel": n.value, "por_decidir": True})], mirar, motivo)
                v = self._alcance(cx)
                return v.model_copy(update={"siguen": siguen, "aviso_es": " ".join(filter(None, [SIGUEN_OCULTOS, v.aviso_es]))}) if siguen else v
            if a.elemento.tipo == T.fragmento:
                raise FaltaDecidir
            return self._clasificar(cx, a.elemento, n, piezas, motivo, vista)

    # ------------------------------------------------------------- deshacer
    def _quedaria(self, cx: _Contexto, c: Correction) -> tuple[int, list[tuple[str, Registro]]]:
        """La revisión y cómo quedaría cada registro, sin escribir nada: los mismos pasos que da el escritor. Es para enseñarlo; a qué afecta
        y si se puede lo dice `alcance_de_deshacer`."""
        def ensayo(b: Borrador) -> tuple[int, list[tuple[str, Registro]]]:
            borrador = Contexto(b, self._reloj())
            aplicar_correccion(borrador, c)
            reproyectar(borrador, c.undo_of)
            p = b.plan()
            return borrador.revision, [(e, r) for e, rs in p.crear.items() for r in rs] + [
                (e, b.nodo(e, i)) for e, filas in p.cambiar.items() for i, _ in filas]
        return self._lectura.ensayar(cx.vault_id, ensayo)

    def _al_deshacer(self, cx: _Contexto, correction_id: str) -> tuple[Registro, DeshacerView, int]:
        """La corrección, lo que cambiaría y la revisión en que se ha mirado todo."""
        for _ in range(REENVIOS):
            suya = cx.p.correccion(correction_id)
            if suya is None:                                 # no existe, tocó algo que no ve o no la podría haber dado
                raise NoEncontrado
            r, permiso = suya
            if not es_deshacible(r):
                raise NoSePuedeDeshacer
            quedaria: list[tuple[str, Registro]] = []
            with _rechazo_al_deshacer(), _sin_detalles():
                a = self._escritor.alcance_de_deshacer(cx.vault_id, correction_id)
                revision = a.revision
                if a.codigo is None and revision == cx.b.revision:
                    revision, quedaria = self._quedaria(cx, self._correccion(cx, CorrectionOp.deshacer, r["objetivos"], {}, "ensayo", correction_id))
            if not a.revision == revision == cx.b.revision:  # se ha publicado algo entretanto
                cx = self._autorizar(cx.persona_id, cx.vault_id, cx.ambito_id, _DE_CORREGIR)
                continue
            if not cx.p.ve_afectados(a.elementos, permiso, {(e, x["id"]): x for e, x in quedaria}):
                raise NoSePuedeDeshacer                      # antes de esto no se dice nada, tampoco qué lo impide
            if a.codigo is not None:
                raise _impedimento(cx, a.codigo, a.deshacer_antes)
            v = cx.p.al_deshacer(quedaria, permiso)
            if v is None:
                raise NoSePuedeDeshacer
            return r, v, revision
        raise NoDisponible

    def que_deshace(self, persona_id: str, vault_id: str, ambito_id: str, correction_id: str) -> DeshacerView:
        """Lo que se abriría, se cerraría o cambiaría. Su `huella` se devuelve en `deshacer`. Las correcciones: `Consultas.historial`."""
        return self._al_deshacer(self._autorizar(persona_id, vault_id, ambito_id, _DE_CORREGIR), correction_id)[1]

    def deshacer(self, persona_id: str, vault_id: str, ambito_id: str, correction_id: str, motivo: str, *, huella: str | None = None) -> DeshacerView:
        """Con el permiso de la orden original, y solo quien ve todo lo que tocó y todo lo que cambiaría. Devuelve lo que ha cambiado.
        Si algo se mueve justo entonces, se vuelve a comprobar todo, y se reenvía solo si quien ordena vería lo mismo."""
        motivo = motivo_valido(motivo)
        with self._orden(persona_id, vault_id, ambito_id, _DE_CORREGIR, "deshacer", correction_id, motivo=motivo) as cx:
            r, v, revision = self._al_deshacer(cx, correction_id)
            if v.huella != huella:
                raise DeshacerSinVer
            for _ in range(REENVIOS + 1):
                try:
                    with _rechazo_al_deshacer():
                        self._corregir(cx, CorrectionOp.deshacer, r["objetivos"], {"vista": {"revision": revision}}, motivo, correction_id)
                    return v
                except VistaCambiada:
                    r, ahora, revision = self._al_deshacer(self._autorizar(persona_id, vault_id, ambito_id, _DE_CORREGIR), correction_id)
                    if ahora.huella != v.huella:
                        raise
            raise NoDisponible

    # ------------------------------------------------------------- revelaciones
    def revelar(self, persona_id: str, vault_id: str, ambito_id: str, elementos: Sequence[ElementoRef],
                destinatario: Destinatario, session_id: str | None, motivo: str) -> None:
        """Repetir una revelación vigente no hace nada; si se había revocado, es otra generación y lo cita."""
        if not elementos or len({(e.tipo, e.id, e.subclave) for e in elementos}) != len(elementos) or \
                any(e.tipo in (T.atributo, T.relacion) for e in elementos):
            raise PeticionInvalida
        motivo = motivo_valido(motivo)
        objeto = ",".join(sorted(e.id for e in elementos))
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "revelar", objeto, motivo=motivo, sesion=session_id,
                         destinatario=destinatario.canonico()) as cx:
            p = cx.p
            if any(p.texto(e) is None for e in elementos):
                raise NoEncontrado
            sesion = next((s for s in p.sesiones if s.session_id == session_id and s.ambito_id == ambito_id), None)
            if session_id is not None and sesion is None:
                raise NoEncontrado
            d = destinatario
            conocido = {TipoDestinatario.personaje: lambda: d.id in p.entidades,
                        TipoDestinatario.grupo: lambda: any(g.grupo_id == d.id and g.ambito_id == ambito_id for g in p.grupos),
                        TipoDestinatario.participantes_sesion: lambda: True}.get(d.tipo, lambda: False)
            if not conocido():
                raise NoEncontrado
            generacion, cita = self._generacion(cx, elementos, d, session_id)
            if generacion is None:
                return                                       # ya está revelado
            try:
                r = Revelacion(
                    schema_version=CONTRACT_VERSION, vault_id=vault_id, ambito_id=ambito_id, elementos=list(elementos), destinatario=d,
                    revelacion_id=revelacion_id(vault_id, ambito_id, elementos, d, session_id, generacion=generacion),
                    session_id=session_id, session_order=sesion.orden if sesion else None, concedida_por=cx.nombre,
                    fuente=FuenteRevelacion(nota_es=motivo), procedencia=ProcedenciaRevelacion.manual, generacion=generacion,
                    tras_revocacion=cita, registrada_en=self._reloj(), motivo_es=motivo)
            except ValidationError:
                raise PeticionInvalida from None
            cx.solicitar()
            self._ejecutar(cx, lambda: self._escritor.apply_revelation(r), M.REVELACION, r.revelacion_id)

    @staticmethod
    def _generacion(cx: _Contexto, elementos: Sequence[ElementoRef], d: Destinatario, session_id: str | None) \
            -> tuple[int | None, str | None]:
        """La primera generación libre y la revocación que cita; (None, None) si hay una vigente que concede algo."""
        b, cita, n = cx.b, None, 0
        while (r := b.nodo(M.REVELACION, i := revelacion_id(cx.vault_id, cx.ambito_id, elementos, d, session_id, generacion=n))):
            concesiones = b.buscar(M.CONCESION, "revelacion_id", [i])
            revocadas = [x for x in (b.nodo(M.REVOCACION, M.huella("revocacion", k["id"])) for k in concesiones) if x is not None]
            if r["estado"] == "vigente" and len(revocadas) < len(concesiones):
                return None, None
            registros = b.buscar(M.REVELACION, "revoca_a", [i])
            cita = registros[0]["id"] if registros else revocadas[0]["revocacion_id"] if revocadas else None
            if cita is None:
                raise OrdenNoAplicable
            n += 1
        return n, cita

    def revocar(self, persona_id: str, vault_id: str, ambito_id: str, revelacion: str, motivo: str) -> None:
        """Revoca una revelación entera. El historial se conserva."""
        motivo = motivo_valido(motivo)
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "revocar", revelacion, motivo=motivo) as cx:
            if not any(r.revelacion_id == revelacion and r.ambito_id == ambito_id for r in cx.p.revelaciones):
                raise NoEncontrado
            self._corregir(cx, CorrectionOp.revocar_revelacion, [revelacion], {}, motivo)

    def resolver_propuesta(self, persona_id: str, vault_id: str, ambito_id: str, propuesta_id: str, aceptar: bool, motivo: str) -> None:
        if type(aceptar) is not bool:
            raise PeticionInvalida
        motivo = motivo_valido(motivo)
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "resolver_propuesta", propuesta_id, motivo=motivo, aceptar=aceptar) as cx:
            if not any(x.propuesta_id == propuesta_id and x.ambito_id == ambito_id for x in cx.p.propuestas):
                raise NoEncontrado
            self._corregir(cx, CorrectionOp.revelar, [propuesta_id],
                           {"propuesta_id": propuesta_id, **({} if aceptar else {"descartar": True})}, motivo)

    # ------------------------------------------------------------- cola y desaparecidos
    def _con_trabajos(self) -> Trabajos:
        if self._trabajos is None:
            raise OrdenNoAplicable
        return self._trabajos

    def _perspectiva(self, persona_id: str, vault_id: str, ambito_id: str) -> tuple[Instantanea, Proyeccion]:
        b, _, p, _ = self._lectura.perspectiva(vault_id, persona_id, Seleccion(ambito_id=ambito_id))
        return b, p

    def trabajos(self, persona_id: str, vault_id: str, ambito_id: str) -> list[TrabajoView]:
        """La cola que puede ver; para quien no puede ver nada, una lista vacía."""
        return self._con_trabajos().trabajos(*self._perspectiva(persona_id, vault_id, ambito_id))

    def desaparecidos(self, persona_id: str, vault_id: str, ambito_id: str) -> list[DesaparecidoView]:
        return self._con_trabajos().desaparecidos(*self._perspectiva(persona_id, vault_id, ambito_id))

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

    def reanudar_trabajo(self, persona_id: str, vault_id: str, ambito_id: str, job_id: str, motivo: str) -> None:
        """Decisión expresa sobre un trabajo parcial, fallido o parado por emergencia: encola lo que falta."""
        motivo = motivo_valido(motivo)
        self._de_trabajo(persona_id, vault_id, ambito_id, job_id, "reanudar_trabajo", motivo, REANUDABLES,
                         lambda cx, v: self._con_trabajos().reanudar(v, cx.nombre, motivo))

    def descartar_trabajo(self, persona_id: str, vault_id: str, ambito_id: str, job_id: str, motivo: str) -> None:
        """Decisión de NO continuar un trabajo parado: deja de estar pendiente."""
        motivo = motivo_valido(motivo)

        def hacer(cx: _Contexto, v: TrabajoView) -> None:
            if not v.requiere_decision:
                raise OrdenNoAplicable
            self._con_trabajos().descartar(v, cx.nombre, motivo)
        self._de_trabajo(persona_id, vault_id, ambito_id, job_id, "descartar_trabajo", motivo, REANUDABLES, hacer)

    def paradas(self, persona_id: str) -> ParadasView | None:
        """Las paradas de emergencia en pie, todas, con el aviso de lo que supone levantarlas. Son de todas las bóvedas: solo las ve y
        las levanta quien administra el sistema."""
        self._cuentas.exigir_sistema(persona_id)
        return self._con_trabajos().paradas()

    def levantar_parada(self, persona_id: str, vistas: Collection[int], motivo: str) -> None:
        """La cola vuelve a trabajar. `vistas`: el `n` de todas las que se le mostraron; si hay otra en pie, `OtraParada`."""
        if not isinstance(vistas, (list, tuple, set, frozenset)) or not vistas or any(type(n) is not int for n in vistas):
            raise PeticionInvalida
        motivo, t = motivo_valido(motivo), self._con_trabajos()
        with self._orden(persona_id, None, None, None, "levantar_parada", "cola", motivo=motivo, paradas=sorted(vistas)) as cx:
            cx.solicitar()
            with _sin_detalles():
                t.levantar(vistas, cx.nombre, motivo)

    def cancelar_trabajo(self, persona_id: str, vault_id: str, ambito_id: str, job_id: str, motivo: str) -> None:
        self._de_trabajo(persona_id, vault_id, ambito_id, job_id, "cancelar_trabajo", motivo, CANCELABLES,
                         lambda cx, v: self._con_trabajos().cola.pedir_cancelacion(job_id))

    def resolver_desaparecido(self, persona_id: str, vault_id: str, ambito_id: str, document_id: str, conservar: bool, motivo: str) -> None:
        """Conservar lo publicado, o confirmar la baja: su fuente deja de verse y de sostener afirmaciones. Nunca borra."""
        if type(conservar) is not bool:
            raise PeticionInvalida
        motivo, t = motivo_valido(motivo), self._con_trabajos()
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "resolver_desaparecido", document_id, motivo=motivo,
                         conservar=conservar) as cx:
            if not any(x.document_id == document_id for x in t.desaparecidos(cx.b, cx.p)):
                raise NoEncontrado
            cx.solicitar()
            with _sin_detalles():
                (t.decisiones.conservar if conservar else t.decisiones.confirmar_baja)(vault_id, document_id, autor=cx.nombre, motivo=motivo)

    def regresos(self, persona_id: str, vault_id: str, ambito_id: str) -> list[RegresoView]:
        return self._con_trabajos().regresos(*self._perspectiva(persona_id, vault_id, ambito_id))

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

    def destinos(self, persona_id: str, vault_id: str, ambito_id: str) -> list[AmbitoView]:
        """Ámbitos a los que puede pasar un documento de `ambito_id`."""
        b = self._autorizar(persona_id, vault_id, ambito_id, Permiso.clasificar).b
        res = [vista_ambito(b, r["id"]) for r in b.todos(M.AMBITO) if r["id"] != ambito_id and self._es_destino(b, persona_id, r["id"])]
        return sorted(res, key=lambda v: (v.nombre, v.ambito_id))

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

    # ------------------------------------------------------------- proveedores de IA
    def proveedores(self, persona_id: str, orden: str, *args: Any, motivo: str | None = None, **kw: Any) -> Any:
        """Solo para quien administra el sistema: no son de ninguna bóveda. `AdministracionProveedores` impone sus
        propias reglas; aquí se autoriza y se anota, sin los argumentos (uno puede ser una credencial). Un cambio exige
        `motivo`."""
        self._cuentas.exigir_sistema(persona_id)
        if self._proveedores is None:
            raise OrdenNoAplicable
        if orden in CONSULTAS_PROVEEDORES:
            return getattr(self._proveedores, orden)(*args, **kw)
        if orden not in CAMBIOS_PROVEEDORES:
            raise PeticionInvalida
        motivo, accion, numero = motivo_valido(motivo), f"proveedores_{orden}", uuid.uuid4().hex
        self._anotar(persona_id, accion, "solicitada", orden=numero, motivo=motivo)
        try:
            r = getattr(self._proveedores, orden)(persona_id, *args, **kw)
        except BaseException as e:
            self._anotar(persona_id, accion, "rechazada" if isinstance(e, ErrorIntegracion) else "sin_confirmar", orden=numero, error=type(e).__name__)
            raise
        self._anotar(persona_id, accion, "hecha", orden=numero)
        return r
