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
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Iterator, Mapping, Sequence

from pydantic import ValidationError

from s9k_contrato import CONTRACT_VERSION
from s9k_contrato.comun import MENOS_RESTRICTIVO, ElementoRef, NivelAmbito, NivelVisibilidad, TipoElemento as T
from s9k_contrato.ids import ambito_raiz, derive_id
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
from s9k_integracion.escritor.contexto import NoAplicable
from s9k_integracion.escritor.reclasificacion import InformeReclasificacion

from .acceso import Seleccion
from .autenticacion import Autenticacion
from .base import Base
from .directorio import AdministracionAccesos
from .errores import AmbitoNoDisponible, ErrorLectura, FaltaDecidir, NoEncontrado, OrdenNoAplicable, PeticionInvalida, SinPermiso
from .instantanea import Instantanea
from .proyeccion import Proyeccion, vista_ambito
from .servicio import ServicioLectura
from .trabajos import CANCELABLES, REANUDABLES, Trabajos
from .vistas import AmbitoView, DesaparecidoView, FragmentoView, ParadaView, TrabajoView

_CON_AMBITO = frozenset({T.nombre, T.alias, T.descripcion, T.evento})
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
    def __init__(self, b: Instantanea, p: Proyeccion | None, vault_id: str, ambito_id: str, persona_id: str, nombre: str) -> None:
        self.b, self.p, self.vault_id, self.ambito_id, self.persona_id, self.nombre = b, p, vault_id, ambito_id, persona_id, nombre
        self.solicitar: Callable[[], None] = lambda: None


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

    def _raiz(self, vault_id: str) -> str:
        """Ámbito raíz; el de una bóveda mal escrita no existe y se deniega como otro cualquiera."""
        try:
            return ambito_raiz(vault_id)
        except (ValueError, TypeError):
            raise NoEncontrado from None

    def _gestionar(self, persona_id: str, vault_id: str, ambito_id: str, permiso: Permiso) -> _Contexto:
        if not isinstance(ambito_id, str) or not isinstance(persona_id, str):
            raise PeticionInvalida
        self._accesos.exigir(persona_id, vault_id, ambito_id, {permiso})
        return _Contexto(self._lectura.publicado(vault_id), None, vault_id, ambito_id, persona_id, self._cuentas.nombre_de(persona_id))

    def _anotar(self, persona_id: str, accion: str, resultado: str, **kw: Any) -> None:
        with self._b.cambiar() as c:
            self._b.anotar(c, persona_id, accion, resultado=resultado, **kw)

    @contextlib.contextmanager
    def _orden(self, persona_id: str, vault_id: str, ambito_id: str, permiso: Permiso, accion: str, objeto: str, *,
               gestion: bool = False, **detalle: Any) -> Iterator[_Contexto]:
        """Autoriza y, al salir, deja constancia del resultado. Dentro: buscar el objeto, `_solicitar` y ejecutar.
        `gestion`: órdenes que no tocan contenido; basta administrar el ámbito, sin pertenecer a él, y no hay proyección."""
        kw = dict(vault_id=vault_id, ambito_id=ambito_id, objeto=objeto)
        try:
            cx = self._autorizar(persona_id, vault_id, ambito_id, permiso) if not gestion else \
                self._gestionar(persona_id, vault_id, ambito_id, permiso)
            cx.solicitar = lambda: self._anotar(persona_id, accion, "solicitada", **kw, **detalle)
            yield cx
        except (NoEncontrado, SinPermiso):
            # Sin bóveda, ámbito ni objeto: quien administra un ámbito no debe enterarse por aquí de qué se buscaba.
            self._anotar(persona_id, accion, "denegada")
            raise
        except OrdenNoAplicable as e:
            self._anotar(persona_id, accion, "rechazada", **kw, codigos=getattr(e, "codigos", []))
            raise
        except ErrorLectura:
            raise
        except Exception as e:
            self._anotar(persona_id, accion, "fallida", **kw, error=type(e).__name__)
            raise
        self._anotar(persona_id, accion, "hecha", **kw)

    @staticmethod
    def _exigir(r: PublicationReceipt) -> None:
        if r.state != PublicationState.publicado:
            e = OrdenNoAplicable()
            e.codigos = sorted({x.code for x in r.rejected})  # type: ignore[attr-defined]
            raise e

    def _corregir(self, cx: _Contexto, op: CorrectionOp, objetivos: Sequence[str], payload: dict[str, Any], motivo: str) -> None:
        motivo = _motivo(motivo)
        cx.solicitar()
        self._exigir(self._escritor.apply_correction(Correction(
            schema_version=CONTRACT_VERSION, correction_id=derive_id("cor", cx.vault_id, uuid.uuid4().hex), vault_id=cx.vault_id,
            op=op, target_ids=list(objetivos), payload=payload, reason_es=motivo, author=cx.nombre,
            created_at=self._reloj())))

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

    def _clasificar(self, cx: _Contexto, e: ElementoRef, n: NivelVisibilidad, motivo: str) -> None:
        payload: dict[str, Any] = {"nivel": n.value}
        if e.tipo in _CON_AMBITO:
            payload |= {"elementos": [e.model_dump(mode="json")], "ambito_id": cx.ambito_id}
        self._corregir(cx, CorrectionOp.cambiar_visibilidad, [e.id], payload, motivo)

    def clasificar(self, persona_id: str, vault_id: str, ambito_id: str, elemento: ElementoRef, nivel: str, motivo: str) -> None:
        """Clasifica lo que está en cuarentena o cambia el nivel de lo ya clasificado. `ambito_id`: el del elemento."""
        n = self._nivel(nivel)
        if elemento.tipo not in _CLASIFICABLES:
            raise PeticionInvalida
        with self._orden(persona_id, vault_id, ambito_id, Permiso.clasificar, "clasificar", elemento.id, nivel=n.value,
                         tipo=elemento.tipo.value) as cx:
            if not cx.p.ve_elemento(elemento, ambito_id):
                raise NoEncontrado
            self._clasificar(cx, elemento, n, motivo)

    def fragmentos(self, persona_id: str, vault_id: str, ambito_id: str, document_id: str) -> list[FragmentoView]:
        """Cada fragmento con sus citas y afirmaciones, para decidirlas a la vez. Uno que no ve: lista vacía."""
        return self._autorizar(persona_id, vault_id, ambito_id, Permiso.clasificar).p.fragmentos(document_id, ambito_id)

    def decidir_fragmento(self, persona_id: str, vault_id: str, ambito_id: str, fragmento_id: str, niveles: Mapping[str, str],
                          motivo: str) -> None:
        """Oculta o abre un fragmento con sus citas y afirmaciones. `niveles`: id -> nivel de TODO lo que muestra
        `fragmentos`; si falta algo no se hace nada. Primero lo más reservado: si algo fallara a medias, quedaría cerrado."""
        if not isinstance(niveles, Mapping) or fragmento_id not in niveles:
            raise PeticionInvalida
        elegidos, motivo = {i: self._nivel(n) for i, n in niveles.items()}, _motivo(motivo)
        with self._orden(persona_id, vault_id, ambito_id, Permiso.clasificar, "decidir_fragmento", fragmento_id,
                         niveles=sorted({n.value for n in elegidos.values()})) as cx:
            v = cx.p.fragmento(fragmento_id, ambito_id)
            piezas = {x.elemento.id: x for x in (v.fragmento, *v.citas, *v.afirmaciones)} if v is not None else {}
            if v is None or set(elegidos) - set(piezas):
                raise NoEncontrado
            if set(piezas) - set(elegidos):
                raise FaltaDecidir
            cambian = [i for i, x in piezas.items() if x.por_decidir or x.nivel != elegidos[i]]
            if fragmento_id in cambian:                      # el escritor arrastra las citas: se fija después cada una
                cambian = [fragmento_id, *(x.elemento.id for x in v.citas), *(x.elemento.id for x in v.afirmaciones if x.elemento.id in cambian)]
            for n in sorted({elegidos[i] for i in cambian}, key=lambda n: (-sum((m, n) in MENOS_RESTRICTIVO for m in NivelVisibilidad), n.value)):
                self._corregir(cx, CorrectionOp.cambiar_visibilidad, [i for i in cambian if elegidos[i] == n], {"nivel": n.value}, motivo)

    def resolver_aviso(self, persona_id: str, vault_id: str, ambito_id: str, aviso_id: str, nivel: str | None, motivo: str) -> None:
        """De nivel: elige el del elemento avisado (el publicado, el de la fuente nueva u otro). De contradicción: sin
        nivel, se da por visto y se deja lo publicado; cambiar el dato es una corrección."""
        n, motivo = self._nivel(nivel) if nivel is not None else None, _motivo(motivo)
        with self._orden(persona_id, vault_id, ambito_id, Permiso.clasificar, "resolver_aviso", aviso_id,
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
                return
            if a.elemento.tipo == T.fragmento:
                raise FaltaDecidir
            self._clasificar(cx, a.elemento, n, motivo)

    # ------------------------------------------------------------- revelaciones
    def revelar(self, persona_id: str, vault_id: str, ambito_id: str, elementos: Sequence[ElementoRef],
                destinatario: Destinatario, session_id: str | None, motivo: str) -> None:
        """Repetir una revelación vigente no hace nada; si se había revocado, es otra generación y lo cita."""
        if not elementos or len({(e.tipo, e.id, e.subclave) for e in elementos}) != len(elementos) or \
                any(e.tipo in (T.atributo, T.relacion) for e in elementos):
            raise PeticionInvalida
        motivo = _motivo(motivo)
        objeto = ",".join(sorted(e.id for e in elementos))
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "revelar", objeto, sesion=session_id,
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
            self._exigir(self._escritor.apply_revelation(r))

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
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "revocar", revelacion) as cx:
            if not any(r.revelacion_id == revelacion and r.ambito_id == ambito_id for r in cx.p.revelaciones):
                raise NoEncontrado
            self._corregir(cx, CorrectionOp.revocar_revelacion, [revelacion], {}, motivo)

    def resolver_propuesta(self, persona_id: str, vault_id: str, ambito_id: str, propuesta_id: str, aceptar: bool, motivo: str) -> None:
        if type(aceptar) is not bool:
            raise PeticionInvalida
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "resolver_propuesta", propuesta_id, aceptar=aceptar) as cx:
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

    def _de_trabajo(self, persona_id: str, vault_id: str, ambito_id: str, job_id: str, accion: str, estados,
                    hacer: Callable[[_Contexto, TrabajoView], Any]) -> None:
        t = self._con_trabajos()
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, accion, job_id) as cx:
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
        self._de_trabajo(persona_id, vault_id, ambito_id, job_id, "reanudar_trabajo", REANUDABLES,
                         lambda cx, v: self._con_trabajos().reanudar(v, cx.nombre, motivo))

    def descartar_trabajo(self, persona_id: str, vault_id: str, ambito_id: str, job_id: str, motivo: str) -> None:
        """Decisión de NO continuar un trabajo parado: deja de estar pendiente."""
        motivo = _motivo(motivo)

        def hacer(cx: _Contexto, v: TrabajoView) -> None:
            if not v.requiere_decision:
                raise OrdenNoAplicable
            self._con_trabajos().descartar(v, cx.nombre, motivo)
        self._de_trabajo(persona_id, vault_id, ambito_id, job_id, "descartar_trabajo", REANUDABLES, hacer)

    def parada(self, persona_id: str, vault_id: str) -> ParadaView | None:
        """La parada de emergencia, si la hay, con el aviso de lo que supone levantarla."""
        self._gestionar(persona_id, vault_id, self._raiz(vault_id), Permiso.administrar)
        return self._con_trabajos().parada()

    def levantar_parada(self, persona_id: str, vault_id: str, desde: float, motivo: str) -> None:
        """La cola vuelve a trabajar, para todas las bóvedas. `desde`: el de la parada que se le mostró; si entretanto hubo otra, no
        se levanta. Exige administrar la bóveda entera."""
        motivo, t = _motivo(motivo), self._con_trabajos()
        with self._orden(persona_id, vault_id, self._raiz(vault_id), Permiso.administrar, "levantar_parada", "cola", gestion=True) as cx:
            p = t.parada()
            if p is None or p.desde != desde:
                raise OrdenNoAplicable
            cx.solicitar()
            with _sin_detalles():
                t.decisiones.levantar_parada(autor=cx.nombre, motivo=motivo)

    def cancelar_trabajo(self, persona_id: str, vault_id: str, ambito_id: str, job_id: str) -> None:
        self._de_trabajo(persona_id, vault_id, ambito_id, job_id, "cancelar_trabajo", CANCELABLES,
                         lambda cx, v: self._con_trabajos().cola.pedir_cancelacion(job_id))

    def resolver_desaparecido(self, persona_id: str, vault_id: str, ambito_id: str, document_id: str, conservar: bool, motivo: str) -> None:
        """Conservar lo publicado, o confirmar la baja: su fuente deja de verse y de sostener afirmaciones. Nunca borra."""
        if type(conservar) is not bool:
            raise PeticionInvalida
        motivo, t = _motivo(motivo), self._con_trabajos()
        with self._orden(persona_id, vault_id, ambito_id, Permiso.dirigir, "resolver_desaparecido", document_id, conservar=conservar) as cx:
            if not any(x.document_id == document_id for x in t.desaparecidos(cx.b, cx.p)):
                raise NoEncontrado
            cx.solicitar()
            with _sin_detalles():
                (t.decisiones.conservar if conservar else t.decisiones.confirmar_baja)(vault_id, document_id, autor=cx.nombre, motivo=motivo)

    # ------------------------------------------------------------- campañas, partidas y cambio de ámbito
    def crear_ambito(self, persona_id: str, vault_id: str, padre_id: str, nivel: str, nombre: str) -> AmbitoView:
        """Registra una campaña, una partida, una obra… dentro de `padre_id`, que tiene que administrar. Repetirla no crea
        otra. Nadie entra en ella hasta que se le dé la pertenencia (`AdministracionAccesos`)."""
        try:
            n = NivelAmbito(nivel)
        except ValueError:
            raise PeticionInvalida from None
        if n == NivelAmbito.boveda or not isinstance(nombre, str) or not 0 < len(nombre.strip()) <= 200:
            raise PeticionInvalida
        with self._orden(persona_id, vault_id, padre_id, Permiso.administrar, "crear_ambito", " ".join(nombre.split()), gestion=True,
                         nivel=n.value) as cx:
            cx.solicitar()
            with _sin_detalles():
                a = self._escritor.crear_ambito(vault_id, n, nombre, cx.nombre, padre_id)
        return AmbitoView(ambito_id=a.ambito_id, nivel=a.nivel, nombre=" ".join(nombre.split()), padre_id=padre_id)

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
        with self._orden(persona_id, vault_id, ambito_id, Permiso.clasificar, "reclasificar_documento", document_id, destino=destino_id,
                         simular=huella_simulada is None) as cx:
            if not cx.p.sin_clasificar_visible(vault_id, ambito_id):
                raise SinPermiso
            if not self._es_destino(cx.b, persona_id, destino_id):
                raise AmbitoNoDisponible
            if not cx.p.ve_elemento(ElementoRef(tipo=T.documento, id=document_id), ambito_id):
                raise NoEncontrado
            cx.solicitar()
            with _sin_detalles():
                return self._escritor.reclasificar_ambito(vault_id, document_id, destino_id, cx.nombre, motivo, nivel=n,
                                                          simular=huella_simulada is None, huella_simulada=huella_simulada)

    # ------------------------------------------------------------- proveedores de IA
    def proveedores(self, persona_id: str, orden: str, *args: Any, **kw: Any) -> Any:
        """Solo para quien administra el sistema: no son de ninguna bóveda. `AdministracionProveedores` impone sus
        propias reglas; aquí se autoriza y se anota, sin los argumentos (uno puede ser una credencial)."""
        self._cuentas.exigir_sistema(persona_id)
        if self._proveedores is None:
            raise OrdenNoAplicable
        if orden in CONSULTAS_PROVEEDORES:
            return getattr(self._proveedores, orden)(*args, **kw)
        if orden not in CAMBIOS_PROVEEDORES:
            raise PeticionInvalida
        accion = f"proveedores_{orden}"
        self._anotar(persona_id, accion, "solicitada")
        try:
            r = getattr(self._proveedores, orden)(persona_id, *args, **kw)
        except Exception as e:
            self._anotar(persona_id, accion, "rechazada" if isinstance(e, ErrorIntegracion) else "fallida", error=type(e).__name__)
            raise
        self._anotar(persona_id, accion, "hecha")
        return r
