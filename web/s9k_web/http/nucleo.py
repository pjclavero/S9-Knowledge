"""Lo común de todas las rutas: servicios, ajustes, plantillas y quién pide."""
from __future__ import annotations

import contextlib
import ipaddress
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import quote, urlencode, urlsplit

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from s9k_contrato.comun import NivelAmbito, subclave_texto
from s9k_contrato.ids import ambito_raiz
from s9k_contrato.web import Permiso, VaultSummary

from .. import textos
from ..acceso import Seleccion
from ..autenticacion import Autenticacion
from ..consultas import Consultas
from ..directorio import GESTION, AdministracionAccesos, DirectorioPersistente
from ..errores import ErrorLectura, NoDisponible, NoEncontrado, PeticionInvalida, SesionNoValida, SinPermiso, SoloLectura
from ..ordenes import ServicioOrdenes
from ..servicio import ServicioLectura
from ..vistas import AccesoExcepcionalView, PerspectivaView
from . import etiquetas
from .sesion import COOKIE, Formulario, Red, token

AQUI = Path(__file__).parent
LIMITE = 50

#: Mensajes tras una orden. A la página llega solo la clave: nunca se enseña un texto que venga en la dirección.
AVISOS = {
    "sesion_cerrada": "Has cerrado la sesión.",
    "sesion_caducada": "La sesión había caducado. No se ha cambiado nada: entra de nuevo y repítelo.",
    "contrasena_cambiada": "Contraseña cambiada. Se han cerrado todas tus sesiones: entra con la nueva.",
    "cuenta_cambiada": "Cuenta cambiada. Se han cerrado sus sesiones.",
    "correccion_deshecha": "Corrección deshecha.",
    "contrasena_puesta": "Contraseña puesta. Ya puedes entrar con ella.",
    "acceso_dado": "Ya tiene acceso a la bóveda. Todavía no pertenece a ningún ámbito ni tiene permisos.",
    "acceso_quitado": "Ya no tiene acceso a la bóveda ni nada de lo que tenía en ella.",
    "permisos_cambiados": "Permisos cambiados. Valen desde ahora.",
    "pertenencia_cambiada": "Pertenencia cambiada. Vale desde ahora.",
    "tope_cambiado": "Última sesión cambiada. Vale desde ahora.",
    "excepcional_cerrado": "Acceso excepcional cerrado.",
    "aviso_visto": "Aviso dado por visto. Lo publicado sigue igual.",
    "boveda_publicada": "La bóveda es pública desde ahora. Se ha avisado a quienes dirigen algo en ella.",
    "personaje_cambiado": "Personaje cambiado. Vale desde ahora.",
    "sesion_registrada": "Sesión guardada.",
    "grupo_registrado": "Grupo añadido. Todavía no tiene a nadie.",
    "grupo_ya_estaba": "Ya había un grupo con ese nombre: es este.",
    "miembro_registrado": "Grupo cambiado.",
    "revelado": "Revelado. Quien lo recibe ya puede verlo.",
    "revelacion_anulada": "Revelación anulada. Deja de verse por ella; queda en el historial.",
    "propuesta_aceptada": "Propuesta aceptada: ya está revelado.",
    "propuesta_descartada": "Propuesta descartada. No se ha revelado nada.",
    "cola_encolado": "Está en la cola. Se procesará cuando le toque.",
    "cola_ya_en_cola": "Ya estaba en la cola.",
    "cola_ya_procesado": "Ya se había procesado: no hay nada nuevo que leer en él.",
    "cola_encolado_en_pausa": "Está en la cola, que está en pausa: esperará a que se quite.",
    "boveda_encolada": "Lo nuevo y lo cambiado está en la cola. Lo que ya se había procesado no se repite.",
    "pausada": "En pausa. Lo que estaba en marcha para al acabar el fragmento que está leyendo, y conserva lo hecho.",
    "ya_pausada": "Ya estaba en pausa.",
    "sin_pausa": "Pausa quitada.",
    "no_pausada": "Esa pausa no estaba puesta.",
    "parada_levantada": "Paradas levantadas: la cola vuelve a trabajar.",
    "trabajo_reanudado": "Sigue desde donde se quedó: lo que falta está en la cola.",
    "trabajo_descartado": "No se continuará. Lo que ya se publicó sigue publicado.",
    "trabajo_cancelado": "Cancelación pedida. Lo que estaba en marcha para al acabar el fragmento que está leyendo.",
    "documento_conservado": "Lo publicado se conserva, aunque el fichero ya no esté.",
    "documento_de_baja": "Dado de baja: su fuente deja de verse y de sostener lo publicado. No se ha borrado nada.",
    "documento_readmitido": "Readmitido.",
    "baja_mantenida": "Sigue de baja.",
    "proveedor_cambiado": "Hecho. Vale para lo próximo que se procese.",
    "proveedor_quitado": "Proveedor quitado, con su credencial y sus permisos.",
    "conexion_cambiada": "Hecho.",
    "conexion_quitada": "Conexión quitada, con su credencial. En el servidor no se ha tocado nada.",
    "boveda_no_publicada": "La bóveda ya no es pública. Se ha avisado a quienes dirigen algo en ella.",
}


class ListaNoDisponible(ErrorLectura):
    estado = 503
    mensaje_es = "Ahora mismo no se puede leer la lista de bóvedas. Vuelve a intentarlo en unos segundos."


#: Las que pide una página para ponerse al día sola, sin que nadie haga nada: no alargan la sesión. Solo estas, y solo con GET.
PASIVAS = re.compile("/bovedas/[^/]+/procesamiento/al-dia")


def es_pasiva(request: Request) -> bool:
    """Lo dice la dirección, nunca un dato de la petición."""
    return request.method == "GET" and PASIVAS.fullmatch(request.scope["path"]) is not None


def personajes_de(directorio: DirectorioPersistente) -> Callable[[str, str], list[tuple[str, str]]]:
    """(personaje, ámbito en que se juega) de los que encarna una persona en una bóveda."""
    def suyos(persona: str, vault_id: str) -> list[tuple[str, str]]:
        c = directorio.cuenta(vault_id, persona)
        return [(i, p.ambito_id) for i in sorted(c.personajes) if (p := directorio.perspectiva(vault_id, i)) is not None] if c is not None else []
    return suyos


@dataclass(frozen=True)
class Servicios:
    cuentas: Autenticacion
    lectura: ServicioLectura
    ordenes: ServicioOrdenes
    accesos: AdministracionAccesos
    #: Las que puede abrir una persona, o quien no ha entrado.
    bovedas_de: Callable[[str | None], Iterable[str]]
    #: Todas las que hay, para darles acceso. Solo se enseñan a quien administra el sistema.
    bovedas: Callable[[], Iterable[str]]
    #: Los que encarna una persona en una bóveda, con el ámbito de cada uno: véase `personajes_de`.
    personajes_de: Callable[[str, str], Iterable[tuple[str, str]]]


@dataclass(frozen=True)
class Ajustes:
    """`origenes`: las direcciones públicas de la web («https://…»). `proxies`: redes desde las que se acepta `X-Forwarded-For`."""

    origenes: frozenset[str]
    proxies: tuple[Red, ...] = field(default=())

    def __post_init__(self) -> None:
        if not self.origenes:
            raise ValueError("falta la dirección pública de la web")
        for o in self.origenes:
            u = urlsplit(o)
            local = u.hostname in ("localhost", "127.0.0.1", "::1")
            if u.scheme not in ("https", "http") or not u.hostname or f"{u.scheme}://{u.netloc}" != o or (u.scheme == "http" and not local):
                raise ValueError("una dirección pública tiene la forma https://nombre, sin ruta ni barra final")

    @classmethod
    def de_textos(cls, origenes: str, proxies: str = "") -> "Ajustes":
        """Separados por comas."""
        def partes(t: str) -> list[str]:
            return [x.strip() for x in t.split(",") if x.strip()]
        return cls(frozenset(partes(origenes)), tuple(ipaddress.ip_network(x) for x in partes(proxies)))


class Web:
    def __init__(self, servicios: Servicios, ajustes: Ajustes) -> None:
        self.s, self.ajustes = servicios, ajustes
        # `autoescape` siempre: los textos vienen de documentos. Una variable que falte es un fallo, no un hueco en blanco.
        self.entorno = Environment(loader=FileSystemLoader(AQUI / "plantillas"), autoescape=True, undefined=StrictUndefined,
                                   trim_blocks=True, lstrip_blocks=True, auto_reload=False)
        self.entorno.filters.update(es=etiquetas.es, tiempo=etiquetas.tiempo, instante=etiquetas.instante, fecha=etiquetas.fecha, legible=etiquetas.legible, cifra=etiquetas.cifra, cuantos=etiquetas.cuantos, a_ojo=etiquetas.a_ojo,
                                     euros=etiquetas.euros, duracion=etiquetas.duracion, estado_de_cola=etiquetas.estado_de_cola, etapa=etiquetas.etapa,
                                     quien_decide=etiquetas.quien_decide)
        self.entorno.globals.update(matices=etiquetas.matices, anonima=etiquetas.anonima, niega=etiquetas.niega, gemelas=etiquetas.gemelas, reservado=etiquetas.reservado, PERIODOS=PERIODOS,
                                    SIN_NOMBRE=textos.SIN_NOMBRE, SIN_CLASIFICAR=textos.SIN_CLASIFICAR, LO_QUE_VES=textos.LO_QUE_VES,
                                    NIVELES=etiquetas.NIVELES, subclave=subclave_texto,
                                    PERMISOS=tuple(Permiso), ADMINISTRAR=Permiso.administrar, CONCEDER_DIRIGIR=textos.CONCEDER_DIRIGIR, ayuda_nivel=etiquetas.AYUDA_NIVEL)

    # ------------------------------------------------------------- quién pide
    def persona(self, request: Request) -> str | None:
        """`None` si no ha entrado o su sesión ya no vale."""
        if not hasattr(request.state, "persona"):
            try:
                request.state.persona = self.s.cuentas.persona_de(request.cookies.get(COOKIE), pasiva=es_pasiva(request))
            except SesionNoValida:
                request.state.persona = None
        return request.state.persona

    def exigir_persona(self, request: Request) -> str:
        p = self.persona(request)
        if p is None:
            raise SesionNoValida
        return p

    def administra(self, persona: str) -> bool:
        """Solo para saber si se enseña el menú: cada orden lo vuelve a comprobar."""
        try:
            self.s.cuentas.exigir_sistema(persona)
        except SinPermiso:
            return False
        return True

    def ordenes_del_panel(self) -> ServicioOrdenes:
        """Sin ninguna bóveda abierta. Desde una, `Boveda.ordenar`."""
        return self.s.ordenes.en(Seleccion())

    def accesos(self, seleccion: Seleccion = Seleccion()) -> AdministracionAccesos:
        """El ÚNICO paso a los accesos y personajes: sin `seleccion`, desde el panel; desde una bóveda, con la de su vista. Al mirar como
        otro o con un acceso excepcional los niega el servicio, salvo ver y cerrar los excepcionales propios; con un personaje, aquí."""
        if seleccion.personaje_id is not None:
            raise SoloLectura
        return self.s.accesos.en(seleccion)

    def todas(self) -> set[str]:
        """Las bóvedas que hay, para quien administra el sistema."""
        try:
            return set(self.s.bovedas())
        except OSError:                                       # el montaje no contesta
            raise ListaNoDisponible from None

    def nombres_de_bovedas(self, yo: str, cuales: set[str]) -> dict[str, str]:
        """Cómo se llama cada una, para quien administra el sistema: lo dice la administración de accesos, por las cuentas que entran en ella.
        De la que aún no tiene nada publicado, o no tiene a nadie, su identificador; también si dos se llaman igual."""
        res: dict[str, str] = {}
        for c in self.s.cuentas.cuentas(yo):
            if cuales <= {*res}:
                break
            with contextlib.suppress(NoDisponible):           # la página vale igual con los identificadores
                for v in self.accesos().accesos_de(yo, c["persona_id"]):
                    res |= {v.vault_id: x.ambito.nombre for x in v.ambitos if x.ambito.ambito_id == ambito_raiz(v.vault_id)}
        nombres = [res.get(v) for v in cuales]
        return {v: f"{res[v]} ({v})" if v in res and nombres.count(res[v]) > 1 else res.get(v, v) for v in cuales}

    def con_algo_sin_nadie(self, yo: str) -> tuple[dict[str, str], bool]:
        """Las bóvedas en las que hay algo pendiente que no ve nadie, con su nombre, y si se ha podido mirar en todas."""
        cuales: set[str] = set()
        completo = True
        try:
            todas = self.todas()
        except ListaNoDisponible:
            return {}, False
        for v in sorted(todas):
            try:
                if self.accesos().avisos_sin_nadie(yo, v, ambito_raiz(v)):
                    cuales.add(v)
            except NoEncontrado:                              # aún no se ha publicado nada en ella
                continue
            except NoDisponible:
                completo = False
        return self.nombres_de_bovedas(yo, cuales) if cuales else {}, completo

    # ------------------------------------------------------------- respuestas
    def html(self, plantilla: str, estado: int = 200, **datos: Any) -> HTMLResponse:
        base = {"nombre": None, "administra": False, "csrf": "", "aviso": None, "boveda": None, "avisos_cuenta": [], "en_administracion": False}
        return HTMLResponse(self.entorno.get_template(plantilla).render({**base, **datos}), estado)

    def pagina(self, request: Request, plantilla: str, estado: int = 200, **datos: Any) -> HTMLResponse:
        persona = self.persona(request)
        propios: dict[str, Any] = {"aviso": AVISOS.get(request.query_params.get("aviso", ""))}
        if persona is not None:
            propios |= {"nombre": self.s.cuentas.nombre_de(persona), "administra": self.administra(persona),
                        "en_administracion": request.url.path.startswith("/administracion"), "csrf": token(request.cookies[COOKIE]),
                        "avisos_cuenta": self.s.cuentas.avisos_de_cuenta(persona)}
        return self.html(plantilla, estado, **{**propios, **datos})

    def error(self, request: Request, estado: int, mensaje: str) -> HTMLResponse:
        """La misma página para lo que no existe y lo que no se ve: no dice qué se pidió ni dónde."""
        return self.pagina(request, "error.html", estado, mensaje=mensaje, aviso=None)


def consulta(q: Mapping[str, Any]) -> str:
    """La parte de la dirección que sigue a la ruta. Los identificadores llevan «:», que ahí vale tal cual."""
    return f"?{urlencode(q, safe=':')}" if q else ""


def ir(ruta: str, **q: str) -> Response:
    """Tras una escritura, a una página de lectura: recargar no la repite."""
    return RedirectResponse(ruta + consulta(q), 303)


def formulario(request: Request) -> Formulario:
    """Ya leído y comprobado por la protección común."""
    return request.state.formulario


def falta_motivo(texto: str) -> list[str]:
    return [] if 0 < len(texto.strip()) <= 500 else ["Escribe el motivo: queda en el registro."]


def entero(request: Request, nombre: str, omision: int = 0) -> int:
    v = request.query_params.get(nombre) or str(omision)
    if not re.fullmatch(r"[0-9]{1,9}", v):
        raise PeticionInvalida
    return int(v)


#: Desde cuándo se cuenta, en días; vacío, desde siempre.
PERIODOS = {"1": "Último día", "7": "Última semana", "30": "Últimos 30 días", "": "Desde siempre"}


def periodo(request: Request, omision: str = "30") -> tuple[str, float | None]:
    """(lo elegido, desde qué instante)."""
    dias = request.query_params.get("dias", omision)
    if dias not in PERIODOS:
        raise PeticionInvalida
    return dias, time.time() - int(dias) * 86400 if dias else None


class Boveda:
    """Una bóveda abierta para quien pide, con lo que haya elegido. La elección va en la dirección y la valida el servidor."""

    def __init__(self, web: Web, request: Request, vault_id: str) -> None:
        self.id, self.persona = vault_id, web.persona(request)
        self.ambito = request.query_params.get("ambito") or None
        #: Leer con el acceso excepcional abierto en ese ámbito. Se pide en cada página, y cada una queda en el registro.
        self.excepcional = request.query_params.get("excepcional") == "si"
        #: Mirar como otro, y hasta qué sesión del ámbito elegido; o con un personaje propio.
        self.como, self.personaje = (request.query_params.get(k) or None for k in ("como", "personaje"))
        self.sesion = entero(request, "sesion") if request.query_params.get("sesion") else None
        if (self.ambito is None and (self.como or self.personaje)) or (self.sesion is not None and self.como is None):
            raise PeticionInvalida
        #: Quien no mira con sus propios ojos no da órdenes.
        self.solo_lectura = self.excepcional or self.como is not None or self.personaje is not None
        self.eleccion = {k: v for k, v in {
            "ambito": self.ambito, "excepcional": "si" if self.excepcional else None, "como": self.como, "personaje": self.personaje,
            "sesion": str(self.sesion) if self.sesion is not None else None}.items() if v}
        self.q: Consultas = web.s.lectura.abrir(vault_id, self.persona, Seleccion(
            ambito_id=self.ambito, personaje_id=self.personaje, ver_como=self.como, excepcional=self.excepcional,
            sesiones={self.ambito: self.sesion} if self.ambito and self.sesion is not None else {}))
        self.resumen: VaultSummary = self.q.resumen()
        self.nombre, self.ambitos = self.resumen.name, self.q.ambitos()
        self.activo = self.ambito or ambito_raiz(vault_id)
        self._web = web
        self._clasifica: dict[str, bool] = {}
        self._dirige: dict[str, bool] = {}
        self.ruta = f"/bovedas/{quote(vault_id, safe='')}"

    # ------------------------------------------------------------- órdenes
    def ordenar(self, orden: str, *datos: Any, ambito: str | None = None, **mas: Any) -> Any:
        """El ÚNICO paso a las órdenes de una bóveda, y a sus consultas de trabajo: de quien pide, en el ámbito elegido (o `ambito`) y desde
        la vista que tiene abierta. Ninguna ruta llama a `ServicioOrdenes` por su cuenta."""
        quien = self.exigir_ordenes()
        return getattr(self._web.s.ordenes.en(self.q.seleccion), orden)(quien, self.id, ambito or self.activo, *datos, **mas)

    def de_la_cola(self, orden: str, *datos: Any) -> Any:
        """Las de la cola de la bóveda entera: no son de ningún ámbito."""
        quien = self.exigir_ordenes()
        return getattr(self._web.s.ordenes.en(self.q.seleccion), orden)(quien, *datos)

    def accesos(self) -> AdministracionAccesos:
        """Los accesos y personajes, desde la vista que tiene abierta."""
        self.exigir_ordenes()
        return self._web.accesos(self.q.seleccion)

    def exigir_ordenes(self) -> str:
        """Quien pide. Mientras se lee con un acceso excepcional, como otro o con un personaje no se da ninguna orden, aunque se tenga
        permiso."""
        if self.persona is None:
            raise SesionNoValida
        if self.solo_lectura:
            raise SoloLectura
        return self.persona

    def exigir_clasificar(self, ambito_id: str | None = None) -> None:
        """Lo decide el servicio, antes de mirar qué se pide."""
        self.ordenar("fragmentos", "", ambito=ambito_id)      # de ningún documento: solo comprueba el permiso

    def exigir_dirigir(self) -> str:
        """Igual, para lo que pide dirigir el ámbito elegido."""
        quien = self.exigir_ordenes()
        if not self.dirige():
            raise SinPermiso
        return quien

    def puede_clasificar(self, ambito_id: str | None = None) -> bool:
        """Para enseñar o no el enlace a una orden: la orden lo vuelve a comprobar."""
        a = ambito_id or self.activo
        if a == self.activo:
            return self.tiene(Permiso.clasificar)
        if a not in self._clasifica:
            try:
                self.exigir_clasificar(a)
                self._clasifica[a] = True
            except (SinPermiso, NoEncontrado, SesionNoValida):
                self._clasifica[a] = False
        return self._clasifica[a]

    def gestiona(self) -> bool:
        """Administra o dirige el ámbito elegido. Igual que arriba: solo para enseñar el enlace."""
        if self.persona is None or self.solo_lectura:
            return False
        try:
            self.accesos().exigir(self.persona, self.id, self.activo, GESTION)
        except (SinPermiso, NoEncontrado):
            return False
        return True

    def dirige(self, ambito_id: str | None = None) -> bool:
        """El ámbito elegido, u otro que ve. Para enseñar el enlace a una orden: la orden lo vuelve a comprobar."""
        a = ambito_id or self.activo
        if a == self.activo or self.persona is None or self.solo_lectura:
            return self.tiene(Permiso.dirigir)
        if a not in self._dirige:
            try:
                self._web.s.lectura.perspectivas(self.id, self.persona, a)
                self._dirige[a] = True
            except (SinPermiso, NoEncontrado):
                self._dirige[a] = False
        return self._dirige[a]

    def es_campana(self) -> bool:
        return any(a.ambito_id == self.activo and a.nivel == NivelAmbito.campana for a in self.ambitos)

    def en_partida(self) -> bool:
        """El ámbito elegido es una campaña o una partida: lo único que tiene sesiones, personajes y revelaciones."""
        return any(a.ambito_id == self.activo and a.nivel in (NivelAmbito.campana, NivelAmbito.partida) for a in self.ambitos)

    def tiene(self, permiso: Permiso) -> bool:
        """En el ámbito elegido, para dar órdenes: ninguno si solo se mira."""
        return self.persona is not None and not self.solo_lectura and permiso in self.q.permisos()

    # ------------------------------------------------------------- mirar como otro, o con un personaje propio
    def mirado(self) -> PerspectivaView | None:
        """Como quién se mira. Sale de los ámbitos que dirige quien mira, no de la dirección."""
        for a in sorted((a.ambito_id for a in self.ambitos), key=lambda a: a != self.activo):
            try:
                if v := next((v for v in self._web.s.lectura.perspectivas(self.id, self.persona or "", a) if v.id == self.como), None):
                    return v
            except (SinPermiso, NoEncontrado):
                continue
        return None

    def mis_personajes(self) -> list[tuple[str, str, str | None]]:
        """(personaje, su ámbito, su nombre si se ve desde aquí)."""
        if self.persona is None or self.excepcional or self.como is not None:
            return []
        return [(i, a, self.nombrar(i)) for i, a in self._web.s.personajes_de(self.persona, self.id)]

    def propia(self, ruta: str = "") -> str:
        """Una página de esta bóveda y de este ámbito, mirando otra vez con los propios ojos."""
        return self.ruta + ruta + consulta({"ambito": self.ambito} if self.ambito else {})

    def al_dia(self) -> None:
        """Tras una orden: la lectura admite unos segundos de retraso, y quien la dio tiene que ver ya el resultado."""
        try:
            self.exigir_clasificar()                          # cualquier orden parte de lo último publicado, y lo deja leído
        except ErrorLectura:                                  # la orden ya está hecha; si no, se verá un poco después
            pass

    def enlace(self, ruta: str = "", **q: Any) -> str:
        """Una página de esta bóveda, con la misma elección."""
        datos = {k: v for k, v in {**self.eleccion, **q}.items() if v not in (None, "")}
        return self.ruta + ruta + consulta(datos)

    def nombre_ambito(self, ambito_id: str | None) -> str | None:
        return next((a.nombre for a in self.ambitos if a.ambito_id == ambito_id), None)

    def en_sesion(self, orden: int, session_id: str | None = None) -> str:
        """« en la sesión 3» para quien dirige. A los demás, su título si la ven: el número diría cuántas hay que no ven."""
        if self.dirige():
            return f" en la sesión {orden}"
        titulo = next((s.titulo for s in self.q.sesiones() if s.session_id == session_id), None)
        return f" en la sesión «{titulo}»" if titulo else ""

    def nombrar(self, entity_id: str | None) -> str | None:
        """El nombre con el que quien lee ve una entidad, o `None`."""
        return self.q.etiqueta(entity_id) if entity_id is not None else None

    def el_excepcional(self) -> AccesoExcepcionalView | None:
        """El que se está usando, para decir hasta cuándo vale y poder cerrarlo."""
        if not self.excepcional or self.persona is None:
            return None
        return next((x for x in self._web.accesos(self.q.seleccion).excepcionales(self.persona, self.id, self.activo) if x.persona_id == self.persona), None)
