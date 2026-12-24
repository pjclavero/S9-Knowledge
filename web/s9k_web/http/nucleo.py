"""Lo común de todas las rutas: servicios, ajustes, plantillas y quién pide."""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import quote, urlencode, urlsplit

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from s9k_contrato.comun import subclave_texto
from s9k_contrato.ids import ambito_raiz
from s9k_contrato.web import Permiso, VaultSummary

from .. import textos
from ..acceso import Seleccion
from ..autenticacion import Autenticacion
from ..consultas import Consultas
from ..directorio import GESTION, AdministracionAccesos
from ..errores import ErrorLectura, NoEncontrado, PeticionInvalida, SesionNoValida, SinPermiso
from ..ordenes import ServicioOrdenes
from ..servicio import ServicioLectura
from ..vistas import AccesoExcepcionalView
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
}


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
        self.entorno.filters.update(es=etiquetas.es, tiempo=etiquetas.tiempo, instante=etiquetas.instante, fecha=etiquetas.fecha, quien_decide=etiquetas.quien_decide)
        self.entorno.globals.update(matices=etiquetas.matices, anonima=etiquetas.anonima, niega=etiquetas.niega, gemelas=etiquetas.gemelas,
                                    SIN_NOMBRE=textos.SIN_NOMBRE,
                                    NIVELES=etiquetas.NIVELES, subclave=subclave_texto,
                                    PERMISOS=tuple(Permiso), CONCEDER_DIRIGIR=textos.CONCEDER_DIRIGIR, ayuda_nivel=etiquetas.AYUDA_NIVEL)

    # ------------------------------------------------------------- quién pide
    def persona(self, request: Request) -> str | None:
        """`None` si no ha entrado o su sesión ya no vale."""
        if not hasattr(request.state, "persona"):
            try:
                request.state.persona = self.s.cuentas.persona_de(request.cookies.get(COOKIE))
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

    # ------------------------------------------------------------- respuestas
    def html(self, plantilla: str, estado: int = 200, **datos: Any) -> HTMLResponse:
        base = {"nombre": None, "administra": False, "csrf": "", "aviso": None, "boveda": None, "avisos_cuenta": []}
        return HTMLResponse(self.entorno.get_template(plantilla).render({**base, **datos}), estado)

    def pagina(self, request: Request, plantilla: str, estado: int = 200, **datos: Any) -> HTMLResponse:
        persona = self.persona(request)
        propios: dict[str, Any] = {"aviso": AVISOS.get(request.query_params.get("aviso", ""))}
        if persona is not None:
            propios |= {"nombre": self.s.cuentas.nombre_de(persona), "administra": self.administra(persona), "csrf": token(request.cookies[COOKIE]),
                        "avisos_cuenta": self.s.cuentas.avisos_de_cuenta(persona)}
        return self.html(plantilla, estado, **{**propios, **datos})

    def error(self, request: Request, estado: int, mensaje: str) -> HTMLResponse:
        """La misma página para lo que no existe y lo que no se ve: no dice qué se pidió ni dónde."""
        return self.pagina(request, "error.html", estado, mensaje=mensaje, aviso=None)


def ir(ruta: str, **q: str) -> Response:
    """Tras una escritura, a una página de lectura: recargar no la repite."""
    return RedirectResponse(ruta + (f"?{urlencode(q)}" if q else ""), 303)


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


class Boveda:
    """Una bóveda abierta para quien pide, con lo que haya elegido. La elección va en la dirección y la valida el servidor."""

    def __init__(self, web: Web, request: Request, vault_id: str) -> None:
        self.id, self.persona = vault_id, web.persona(request)
        self.ambito = request.query_params.get("ambito") or None
        #: Leer con el acceso excepcional abierto en ese ámbito. Se pide en cada página, y cada una queda en el registro.
        self.excepcional = request.query_params.get("excepcional") == "si"
        self.eleccion = {k: v for k, v in {"ambito": self.ambito, "excepcional": "si" if self.excepcional else None}.items() if v}
        self.q: Consultas = web.s.lectura.abrir(vault_id, self.persona, Seleccion(ambito_id=self.ambito, excepcional=self.excepcional))
        self.resumen: VaultSummary = self.q.resumen()
        self.nombre, self.ambitos = self.resumen.name, self.q.ambitos()
        self.activo = self.ambito or ambito_raiz(vault_id)
        self._web = web
        self._clasifica: dict[str, bool] = {}
        self.ruta = f"/bovedas/{quote(vault_id, safe='')}"

    def exigir_clasificar(self, ambito_id: str) -> str:
        """Quien pide, si puede clasificar en ese ámbito. Lo decide el servicio, antes de mirar qué se pide."""
        quien = self.exigir_ordenes()
        self._web.s.ordenes.fragmentos(quien, self.id, ambito_id, "")             # de ningún documento: solo comprueba el permiso
        return quien

    def exigir_ordenes(self) -> str:
        """Quien pide. Mientras se lee con un acceso excepcional no se da ninguna orden, aunque se tenga permiso para ella."""
        if self.persona is None:
            raise SesionNoValida
        if self.excepcional:
            raise SinPermiso
        return self.persona

    def puede_clasificar(self, ambito_id: str | None = None) -> bool:
        """Para enseñar o no el enlace a una orden: la orden lo vuelve a comprobar."""
        a = ambito_id or self.activo
        if a not in self._clasifica:
            try:
                self._clasifica[a] = bool(self.exigir_clasificar(a))
            except (SinPermiso, NoEncontrado, SesionNoValida):
                self._clasifica[a] = False
        return self._clasifica[a]

    def gestiona(self) -> bool:
        """Administra o dirige el ámbito elegido. Igual que arriba: solo para enseñar el enlace."""
        if self.persona is None or self.excepcional:
            return False
        try:
            self._web.s.accesos.exigir(self.persona, self.id, self.activo, GESTION)
        except (SinPermiso, NoEncontrado):
            return False
        return True

    def al_dia(self) -> None:
        """Tras una orden: la lectura admite unos segundos de retraso, y quien la dio tiene que ver ya el resultado."""
        self._clasifica.clear()
        try:
            self.puede_clasificar()
        except ErrorLectura:                                  # la orden ya está hecha; se verá un poco después
            pass

    def enlace(self, ruta: str = "", **q: Any) -> str:
        """Una página de esta bóveda, con la misma elección."""
        datos = {k: v for k, v in {**self.eleccion, **q}.items() if v not in (None, "")}
        return self.ruta + ruta + (f"?{urlencode(datos)}" if datos else "")

    def nombre_ambito(self, ambito_id: str | None) -> str | None:
        return next((a.nombre for a in self.ambitos if a.ambito_id == ambito_id), None)

    def nombrar(self, entity_id: str | None) -> str | None:
        """El nombre con el que quien lee ve una entidad, o `None`."""
        return self.q.etiqueta(entity_id) if entity_id is not None else None

    def el_excepcional(self) -> AccesoExcepcionalView | None:
        """El que se está usando, para decir hasta cuándo vale y poder cerrarlo."""
        if not self.excepcional or self.persona is None:
            return None
        yo = self._web.s.cuentas.nombre_de(self.persona)
        return next((x for x in self._web.s.accesos.excepcionales(self.persona, self.id, self.activo) if x.persona == yo), None)
