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

from s9k_contrato.ids import ambito_raiz
from s9k_contrato.web import VaultSummary

from .. import textos
from ..acceso import Seleccion
from ..autenticacion import Autenticacion
from ..consultas import Consultas
from ..directorio import AdministracionAccesos
from ..errores import NoEncontrado, PeticionInvalida, SesionNoValida, SinPermiso
from ..ordenes import ServicioOrdenes
from ..servicio import ServicioLectura
from . import etiquetas
from .sesion import COOKIE, Formulario, Red, token

AQUI = Path(__file__).parent
LIMITE = 50

#: Mensajes tras una orden. A la página llega solo la clave: nunca se enseña un texto que venga en la dirección.
AVISOS = {
    "sesion_cerrada": "Has cerrado la sesión.",
    "sesion_caducada": "La sesión había caducado. No se ha cambiado nada: entra de nuevo y repítelo.",
    "contrasena_cambiada": "Contraseña cambiada. Se han cerrado todas tus sesiones: entra con la nueva.",
    "cuenta_creada": "Cuenta creada. Todavía no tiene acceso a ninguna bóveda.",
    "contrasena_restablecida": "Contraseña restablecida. Se han cerrado las sesiones de esa cuenta.",
    "cuenta_cambiada": "Cuenta cambiada. Se han cerrado sus sesiones.",
}


@dataclass(frozen=True)
class Servicios:
    cuentas: Autenticacion
    lectura: ServicioLectura
    ordenes: ServicioOrdenes
    accesos: AdministracionAccesos
    #: Ids de las bóvedas que hay. Cuáles ve cada persona lo decide `lectura.abrir`, una a una.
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
        self.entorno.filters.update(es=etiquetas.es, tiempo=etiquetas.tiempo, instante=etiquetas.instante, quien_decide=etiquetas.quien_decide)
        self.entorno.globals.update(matices=etiquetas.matices, anonima=etiquetas.anonima, niega=etiquetas.niega, SIN_NOMBRE=textos.SIN_NOMBRE)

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
        base = {"nombre": None, "administra": False, "csrf": "", "aviso": None, "boveda": None}
        return HTMLResponse(self.entorno.get_template(plantilla).render({**base, **datos}), estado)

    def pagina(self, request: Request, plantilla: str, estado: int = 200, **datos: Any) -> HTMLResponse:
        persona = self.persona(request)
        propios: dict[str, Any] = {"aviso": AVISOS.get(request.query_params.get("aviso", ""))}
        if persona is not None:
            propios |= {"nombre": self.s.cuentas.nombre_de(persona), "administra": self.administra(persona), "csrf": token(request.cookies[COOKIE])}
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


def entero(request: Request, nombre: str) -> int:
    """Cero si no viene."""
    v = request.query_params.get(nombre) or "0"
    if not re.fullmatch(r"[0-9]{1,9}", v):
        raise PeticionInvalida
    return int(v)


class Boveda:
    """Una bóveda abierta para quien pide, con lo que haya elegido. La elección va en la dirección y la valida el servidor."""

    def __init__(self, web: Web, request: Request, vault_id: str) -> None:
        self.id, self.persona = vault_id, web.persona(request)
        self.ambito = request.query_params.get("ambito") or None
        self.q: Consultas = web.s.lectura.abrir(vault_id, self.persona, Seleccion(ambito_id=self.ambito))
        self.resumen: VaultSummary = self.q.resumen()
        self.nombre, self.ambitos = self.resumen.name, self.q.ambitos()
        self.activo = self.ambito or ambito_raiz(vault_id)
        self._nombres: dict[str, str | None] = {}

    def enlace(self, ruta: str = "", **q: Any) -> str:
        """Una página de esta bóveda, con la misma elección."""
        datos = {k: v for k, v in {"ambito": self.ambito, **q}.items() if v not in (None, "")}
        return f"/bovedas/{quote(self.id, safe='')}{ruta}" + (f"?{urlencode(datos)}" if datos else "")

    def nombre_ambito(self, ambito_id: str | None) -> str | None:
        return next((a.nombre for a in self.ambitos if a.ambito_id == ambito_id), None)

    def nombrar(self, entity_id: str | None) -> str | None:
        """El nombre con el que quien lee ve una entidad, o `None`."""
        if entity_id is None:
            return None
        if entity_id not in self._nombres:
            try:
                self._nombres[entity_id] = self.q.ficha(entity_id).preferred_label
            except NoEncontrado:
                self._nombres[entity_id] = None
        return self._nombres[entity_id]
