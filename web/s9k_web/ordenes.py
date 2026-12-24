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
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

from pydantic import ValidationError

from s9k_contrato import CONTRACT_VERSION
from s9k_contrato.comun import MENOS_RESTRICTIVO, ElementoRef, NivelAmbito, NivelVisibilidad, TipoElemento as T, comparar_restriccion
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import (
    Correction,
    CorrectionOp,
    Destinatario,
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
from s9k_integracion.errores import ErrorIntegracion
from s9k_integracion.escritor import EscritorCanonico, modelo as M
from s9k_integracion.escritor.contexto import NoAplicable, clave_elemento
from s9k_integracion.escritor.reclasificacion import InformeReclasificacion

from .acceso import Seleccion
from .autenticacion import Autenticacion
from .base import Base
from .directorio import AdministracionAccesos
from .errores import (AmbitoNoDisponible, AplicadaEnParte, ErrorLectura, FaltaDecidir, FaltanPiezas, NoEncontrado, OrdenNoAplicable, PeticionInvalida,
                      SinConfirmar, SinPermiso)
from .instantanea import Instantanea
from .proyeccion import Proyeccion, vista_ambito
from .servicio import ServicioLectura
from .trabajos import CANCELABLES, REANUDABLES, Trabajos
from .textos import ASIGNAR_DIRECCION, NOMBRE_EN_TITULOS, NOMBRE_LIMITES, NOMBRE_SE_LEE, NOMBRE_SIN_COMPROBAR
from .vistas import (AmbitoCreadoView, AmbitoView, DesaparecidoView, FragmentoView, NombreLegibleView, ParadaView, PiezaConNombreView, PiezaView,
                     TrabajoView)

_CON_AMBITO = frozenset({T.nombre, T.alias, T.descripcion, T.evento})
_NOMBRES = frozenset({T.nombre, T.alias})
_CLASIFICABLES = _CON_AMBITO | {T.entidad, T.afirmacion, T.equivalencia_identidad, T.evidencia, T.documento}       # un fragmento: `decidir_fragmento`

#: Órdenes de `AdministracionProveedores` que se ofrecen. `construir`, `politica` y `configuracion` no: son del motor.
CONSULTAS_PROVEEDORES = frozenset({"listar", "ver", "ajustes", "auditoria", "coste_maximo_prueba"})
CAMBIOS_PROVEEDORES = frozenset({
    "alta", "editar", "baja", "permitir_externos", "activar", "guardar_credencial", "borrar_credencial", "aceptar_privado",
    "retirar_privado", "autorizar_en_evaluacion", "retirar_de_evaluacion", "seleccionar", "probar"})


def _motivo(motivo: str) -> str:
    if not isinstance(motivo, str) or not 0 < len(motivo.strip()) <= 500:
        raise PeticionInvalida
    return motivo.strip()


@contextlib.contextmanager
def _sin_detalles() -> Iterator[None]:
    """Un rechazo del escritor o de la ingesta: al registro va su código; a quien ordena, que no se pudo."""
    try:
        yield
    except (NoAplicable, ErrorIntegracion, ValueError) as e:
        orden = OrdenNoAplicable()
        orden.codigos = [str(getattr(e, "codigo", type(e).__name__))]  # type: ignore[attr-defined]
        raise orden from None


class _Contexto:
    def __init__(self, b: Instantanea | None, p: Proyeccion | None, vault_id: str | None, ambito_id: str | None, persona_id: str, nombre: str) -> None:
        self.b, self.p, self.vault_id, self.ambito_id, self.persona_id, self.nombre = b, p, vault_id, ambito_id, persona_id, nombre
        self.solicitar: Callable[[], None] = lambda: None
        self.solicitada = False
        self.consta: bool | None = None                      # si lo último que se mandó al escritor está publicado; None: no se sabe
        self.objeto: str | None = None                       # id que se conoce al ejecutar


class ServicioOrdenes:
    def __init__(self, lectura: ServicioLectura, escritor: EscritorCanonico, base: Base, *, trabajos: Trabajos | None = None,
                 proveedores: AdministracionProveedores | None = None,
                 reloj: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self._lectura, self._escritor, self._b, self._reloj = lectura, escritor, base, reloj
        self._trabajos, self._proveedores, self._cuentas = trabajos, proveedores, Autenticacion(base)
        self._accesos = AdministracionAccesos(base, lectura)

    # ------------------------------------------------------------- camino común
    def _autorizar(self, persona_id: str, vault_id: str, ambito_id: str, permiso: Permiso) -> _Contexto:
        if not isinstance(ambito_id, str) or not isinstance(persona_id, str):
            raise PeticionInvalida
        b, lector, p, _ = self._lectura.perspectiva(vault_id, persona_id, Seleccion(ambito_id=ambito_id))
        if not any(permiso in lector.ctx.permisos_por_ambito.get(a, ()) for a in lector.ctx.cadena()):
            raise SinPermiso
        return _Contexto(b, p, vault_id, ambito_id, persona_id, self._cuentas.nombre_de(persona_id))

    def _gestionar(self, persona_id: str, vault_id: str, ambito_id: str, permiso: Permiso) -> _Contexto:
        if not isinstance(ambito_id, str) or not isinstance(persona_id, str):
            raise PeticionInvalida
        self._accesos.exigir(persona_id, vault_id, ambito_id, {permiso})
        return _Contexto(self._lectura.publicado(vault_id), None, vault_id, ambito_id, persona_id, self._cuentas.nombre_de(persona_id))

    def _del_sistema(self, persona_id: str) -> _Contexto:
        self._cuentas.exigir_sistema(persona_id)
        return _Contexto(None, None, None, None, persona_id, self._cuentas.nombre_de(persona_id))

    def _anotar(self, persona_id: str, accion: str, resultado: str, **kw: Any) -> None:
        with self._b.cambiar() as c:
            self._b.anotar(c, persona_id, accion, resultado=resultado, **kw)

    @contextlib.contextmanager
    def _orden(self, persona_id: str, vault_id: str | None, ambito_id: str | None, permiso: Permiso | None, accion: str, objeto: str | None, *,
               motivo: str, gestion: bool = False, **detalle: Any) -> Iterator[_Contexto]:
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
            e = OrdenNoAplicable()
            e.codigos = sorted({x.code for x in r.rejected})  # type: ignore[attr-defined]
            raise e

    def _corregir(self, cx: _Contexto, op: CorrectionOp, objetivos: Sequence[str], payload: dict[str, Any], motivo: str) -> None:
        cx.consta = False
        c = Correction(
            schema_version=CONTRACT_VERSION, correction_id=self._id_nuevo(cx), vault_id=cx.vault_id, op=op, target_ids=list(objetivos),
            payload=payload, reason_es=_motivo(motivo), author=cx.nombre, created_at=self._reloj())
        cx.solicitar()
        self._ejecutar(cx, lambda: self._escritor.apply_correction(c), M.CORRECCION, c.correction_id)

    def _ejecutar(self, cx: _Contexto, mandar: Callable[[], PublicationReceipt], etiqueta: str, ident: str) -> None:
        """Si falla, se mira lo publicado y no la respuesta: pudo aplicarse y perderse la confirmación."""
        cx.consta = None
        try:
            r = mandar()
        except Exception:
            cx.consta = self._consta(cx.vault_id, etiqueta, ident)
            if cx.consta:
                return
            raise
        cx.consta = r.state == PublicationState.publicado
        self._exigir(r)

    @staticmethod
    def _id_nuevo(cx: _Contexto) -> str:
        return derive_id("cor", cx.vault_id, uuid.uuid4().hex)

    def _consta(self, vault_id: str, etiqueta: str, ident: str) -> bool | None:
        """¿Quedó publicada? None si ahora mismo no se puede saber."""
        try:
            b = self._lectura.publicado(vault_id)
        except Exception:  # noqa: BLE001 - se está atendiendo otro fallo
            return None
        return None if b is None else b.nodo(etiqueta, ident) is not None

    def _aplicar(self, cx: _Contexto, todas: Sequence[str], pasos: Sequence[tuple[list[str], list[str], dict[str, Any]]], motivo: str) -> None:
        """Varias correcciones seguidas: (piezas, objetivos, cambio). Cada una es atómica; el conjunto, no."""
        for k, (piezas, objetivos, payload) in enumerate(pasos):
            try:
                self._corregir(cx, CorrectionOp.cambiar_visibilidad, objetivos, payload, motivo)
            except Exception as e:  # noqa: BLE001 - también una caída de la base
                consta = cx.consta
                if k == 0 and consta is False:
                    raise                                    # no se ha aplicado nada
                dudosas = list(piezas) if consta is None else []
                pendientes = [x for ps, _, _ in pasos[k:] for x in ps if x not in dudosas]
                parte = AplicadaEnParte([x for x in todas if x not in {*pendientes, *dudosas}], pendientes, dudosas)
                parte.codigos = getattr(e, "codigos", [type(e).__name__])  # type: ignore[attr-defined]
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

    def _clasificar(self, cx: _Contexto, e: ElementoRef, n: NivelVisibilidad, piezas: Mapping[str, str] | None, motivo: str) \
            -> NombreLegibleView | None:
        payload: dict[str, Any] = {"nivel": n.value}
        if e.tipo in _CON_AMBITO:
            payload |= {"elementos": [e.model_dump(mode="json")], "ambito_id": cx.ambito_id}
        if e.tipo in _NOMBRES:
            return self._clasificar_nombre(cx, e, n, piezas or {}, payload, motivo)
        if piezas:
            raise PeticionInvalida
        self._corregir(cx, CorrectionOp.cambiar_visibilidad, [e.id], payload, motivo)
        return None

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
        self._aplicar(cx, [*elegidos, suyo], [*pasos, ([suyo], [e.id], payload)], motivo)
        try:                                                 # lo publicado mientras se ejecutaba no estaba en la lista
            ahora = _Contexto(self._lectura.publicado(cx.vault_id), None, cx.vault_id, cx.ambito_id, cx.persona_id, cx.nombre)
            return self._legible(ahora, e, nombre, n, [v for v, _ in self._con_nombre(ahora, nombre).values()])
        except Exception:  # noqa: BLE001 - la orden ya está aplicada: se dice lo que se sabe
            v = self._legible(cx, e, nombre, n, [
                x.model_copy(update={"pieza": x.pieza.model_copy(update={"nivel": elegidos.get(i, x.pieza.nivel)})}) for i, (x, _) in hay.items()])
            return v.model_copy(update={"aviso_es": f"{NOMBRE_SIN_COMPROBAR} {v.aviso_es}"})

    def clasificar(self, persona_id: str, vault_id: str, ambito_id: str, elemento: ElementoRef, nivel: str, motivo: str, *,
                   piezas: Mapping[str, str] | None = None) -> NombreLegibleView | None:
        """Clasifica lo que está en cuarentena o cambia el nivel de lo ya clasificado. `ambito_id`: el del elemento.
        Un nombre o alias se decide con las `piezas` (clave -> nivel) que enseña `donde_se_lee`; devuelve
        las que quedan abiertas."""
        n, motivo = self._nivel(nivel), _motivo(motivo)
        if elemento.tipo not in _CLASIFICABLES:
            raise PeticionInvalida
        with self._orden(persona_id, vault_id, ambito_id, Permiso.clasificar, "clasificar", elemento.id, motivo=motivo, nivel=n.value,
                         tipo=elemento.tipo.value) as cx:
            if not cx.p.ve_elemento(elemento, ambito_id):
                raise NoEncontrado
            return self._clasificar(cx, elemento, n, piezas, motivo)

    def fragmentos(self, persona_id: str, vault_id: str, ambito_id: str, document_id: str) -> list[FragmentoView]:
        """Cada fragmento con sus citas y afirmaciones, para decidirlas a la vez. Uno que no ve: lista vacía."""
        return self._autorizar(persona_id, vault_id, ambito_id, Permiso.clasificar).p.fragmentos(document_id, ambito_id)

    def decidir_fragmento(self, persona_id: str, vault_id: str, ambito_id: str, fragmento_id: str, niveles: Mapping[str, str],
                          motivo: str) -> None:
        """Oculta o abre un fragmento con sus citas y afirmaciones. `niveles`: id -> nivel de TODO lo que muestra
        `fragmentos`; si falta algo no se hace nada. Primero lo más reservado; si falla a medias, `AplicadaEnParte` dice qué
        falta, y repetir la misma orden hace solo eso."""
        if not isinstance(niveles, Mapping) or fragmento_id not in niveles:
            raise PeticionInvalida
        elegidos, motivo = {i: self._nivel(n) for i, n in niveles.items()}, _motivo(motivo)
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
            self._aplicar(cx, list(piezas), pasos, motivo)

    def resolver_aviso(self, persona_id: str, vault_id: str, ambito_id: str, aviso_id: str, nivel: str | None, motivo: str, *,
                       piezas: Mapping[str, str] | None = None) -> NombreLegibleView | None:
        """De nivel: elige el del elemento avisado (el publicado, el de la fuente nueva u otro). De contradicción: sin
        nivel, se da por visto y se deja lo publicado; cambiar el dato es una corrección. `piezas`: como en `clasificar`."""
        n, motivo = self._nivel(nivel) if nivel is not None else None, _motivo(motivo)
        with self._orden(persona_id, vault_id, ambito_id, Permiso.clasificar, "resolver_aviso", aviso_id, motivo=motivo,
                         nivel=n.value if n else None) as cx:
            a = next((x for x in cx.p.avisos if x.aviso_id == aviso_id and x.ambito_id == ambito_id), None)
            if a is None or not cx.p.ve_elemento(a.elemento, ambito_id):
                raise NoEncontrado
            if (a.clase == "nivel") != (n is not None):
                raise PeticionInvalida
            if n is None:
                cx.solicitar()
                with _sin_detalles():
                    self._escritor.resolver_aviso(vault_id, aviso_id, autor=cx.nombre, motivo=motivo)
                return None
            if a.elemento.tipo == T.fragmento:
                raise FaltaDecidir
            return self._clasificar(cx, a.elemento, n, piezas, motivo)

    # ------------------------------------------------------------- revelaciones
    def revelar(self, persona_id: str, vault_id: str, ambito_id: str, elementos: Sequence[ElementoRef],
                destinatario: Destinatario, session_id: str | None, motivo: str) -> None:
        """Repetir una revelación vigente no hace nada; si se había revocado, es otra generación y lo cita."""
        if not elementos or len({(e.tipo, e.id, e.subclave) for e in elementos}) != len(elementos) or \
                any(e.tipo in (T.atributo, T.relacion) for e in elementos):
            raise PeticionInvalida
        motivo = _motivo(motivo)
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
        motivo = _motivo(motivo)
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "revocar", revelacion, motivo=motivo) as cx:
            if not any(r.revelacion_id == revelacion and r.ambito_id == ambito_id for r in cx.p.revelaciones):
                raise NoEncontrado
            self._corregir(cx, CorrectionOp.revocar_revelacion, [revelacion], {}, motivo)

    def resolver_propuesta(self, persona_id: str, vault_id: str, ambito_id: str, propuesta_id: str, aceptar: bool, motivo: str) -> None:
        if type(aceptar) is not bool:
            raise PeticionInvalida
        motivo = _motivo(motivo)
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
        motivo, t = _motivo(motivo), self._con_trabajos()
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
        motivo = _motivo(motivo)
        self._de_trabajo(persona_id, vault_id, ambito_id, job_id, "reanudar_trabajo", motivo, REANUDABLES,
                         lambda cx, v: self._con_trabajos().reanudar(v, cx.nombre, motivo))

    def descartar_trabajo(self, persona_id: str, vault_id: str, ambito_id: str, job_id: str, motivo: str) -> None:
        """Decisión de NO continuar un trabajo parado: deja de estar pendiente."""
        motivo = _motivo(motivo)

        def hacer(cx: _Contexto, v: TrabajoView) -> None:
            if not v.requiere_decision:
                raise OrdenNoAplicable
            self._con_trabajos().descartar(v, cx.nombre, motivo)
        self._de_trabajo(persona_id, vault_id, ambito_id, job_id, "descartar_trabajo", motivo, REANUDABLES, hacer)

    def parada(self, persona_id: str) -> ParadaView | None:
        """La parada de emergencia, si la hay, con el aviso de lo que supone levantarla. Es de todas las bóvedas: solo la ve y la
        levanta quien administra el sistema."""
        self._cuentas.exigir_sistema(persona_id)
        return self._con_trabajos().parada()

    def levantar_parada(self, persona_id: str, desde: float, motivo: str) -> None:
        """La cola vuelve a trabajar. `desde`: el de la parada que se le mostró; si entretanto hubo otra, no se levanta."""
        motivo, t = _motivo(motivo), self._con_trabajos()
        with self._orden(persona_id, None, None, None, "levantar_parada", "cola", motivo=motivo) as cx:
            p = t.parada()
            if p is None or p.desde != desde:
                raise OrdenNoAplicable
            cx.solicitar()
            with _sin_detalles():
                t.levantar(desde, cx.nombre, motivo)

    def cancelar_trabajo(self, persona_id: str, vault_id: str, ambito_id: str, job_id: str, motivo: str) -> None:
        self._de_trabajo(persona_id, vault_id, ambito_id, job_id, "cancelar_trabajo", motivo, CANCELABLES,
                         lambda cx, v: self._con_trabajos().cola.pedir_cancelacion(job_id))

    def resolver_desaparecido(self, persona_id: str, vault_id: str, ambito_id: str, document_id: str, conservar: bool, motivo: str) -> None:
        """Conservar lo publicado, o confirmar la baja: su fuente deja de verse y de sostener afirmaciones. Nunca borra."""
        if type(conservar) is not bool:
            raise PeticionInvalida
        motivo, t = _motivo(motivo), self._con_trabajos()
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "resolver_desaparecido", document_id, motivo=motivo,
                         conservar=conservar) as cx:
            if not any(x.document_id == document_id for x in t.desaparecidos(cx.b, cx.p)):
                raise NoEncontrado
            cx.solicitar()
            with _sin_detalles():
                (t.decisiones.conservar if conservar else t.decisiones.confirmar_baja)(vault_id, document_id, autor=cx.nombre, motivo=motivo)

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
        motivo = _motivo(motivo)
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
        n, motivo = self._nivel(nivel) if nivel is not None else None, _motivo(motivo)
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
        motivo, accion, numero = _motivo(motivo), f"proveedores_{orden}", uuid.uuid4().hex
        self._anotar(persona_id, accion, "solicitada", orden=numero, motivo=motivo)
        try:
            r = getattr(self._proveedores, orden)(persona_id, *args, **kw)
        except BaseException as e:
            self._anotar(persona_id, accion, "rechazada" if isinstance(e, ErrorIntegracion) else "sin_confirmar", orden=numero, error=type(e).__name__)
            raise
        self._anotar(persona_id, accion, "hecha", orden=numero)
        return r
