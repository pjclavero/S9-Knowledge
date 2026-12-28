"""Cookies, CSRF, origen de la petición y dirección del cliente.

El token CSRF se deriva del valor de la sesión (HMAC): no hay nada más que guardar, y al cambiar de sesión deja de
valer. Antes de entrar se deriva de una cookie previa, que solo sirve para eso."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import secrets
from typing import AsyncGenerator, Iterable
from urllib.parse import parse_qsl

from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import Request
from starlette.responses import Response

from ..errores import DemasiadoLento, ErrorLectura, PeticionInvalida, SesionNoValida

#: `__Host-`: el navegador solo la acepta con Secure, sin dominio y para todo el sitio; ningún subdominio puede ponerla.
COOKIE, COOKIE_PREVIA = "__Host-s9k_sesion", "__Host-s9k_previa"
CAMPO_CSRF = "csrf"
ENTRAR, CODIGO = "/entrar", "/codigo"
#: Las que se usan sin haber entrado.
SIN_ENTRAR = (ENTRAR, CODIGO)
CUERPO_MAXIMO, CAMPOS_MAXIMOS = 64 * 1024, 200
#: En total, para recibir un fichero.
PLAZO_RECIBIR_S = 600.0

Red = ipaddress.IPv4Network | ipaddress.IPv6Network


class FormularioCaducado(ErrorLectura):
    estado = 403
    mensaje_es = "El formulario ha caducado o no salió de esta página. No se ha cambiado nada: vuelve a cargarla y repítelo."


class DemasiadoGrande(ErrorLectura):
    estado = 413
    mensaje_es = "Lo que has enviado es demasiado grande. No se ha cambiado nada."


def token(valor: str) -> str:
    return hmac.new(valor.encode("utf-8"), b"s9k-csrf-v1", hashlib.sha256).hexdigest()


def poner(r: Response, nombre: str, valor: str) -> None:
    """Sin caducidad: el navegador la olvida al cerrarse. La de verdad la lleva el servidor."""
    r.set_cookie(nombre, valor, path="/", secure=True, httponly=True, samesite="lax")


def quitar(r: Response, nombre: str) -> None:
    r.delete_cookie(nombre, path="/", secure=True, httponly=True, samesite="lax")


def previa(request: Request) -> tuple[str, bool]:
    """(valor, si hay que ponerla)."""
    valor = request.cookies.get(COOKIE_PREVIA)
    return (valor, False) if valor and len(valor) >= 32 else (secrets.token_urlsafe(32), True)


class Formulario:
    """Los campos enviados. Uno repetido donde se espera uno solo es una petición mal formada."""

    def __init__(self, pares: Iterable[tuple[str, str]], fichero: UploadFile | None = None) -> None:
        self.fichero = fichero
        self._campos: dict[str, list[str]] = {}
        for k, v in pares:
            self._campos.setdefault(k, []).append(v)

    def lista(self, nombre: str) -> list[str]:
        return self._campos.get(nombre, [])

    def texto(self, nombre: str) -> str:
        """Vacío si no viene."""
        vs = self.lista(nombre)
        if len(vs) > 1:
            raise PeticionInvalida
        return vs[0] if vs else ""

    def cerrar(self) -> None:
        if self.fichero is not None:
            self.fichero.file.close()


async def leer_formulario(request: Request, origenes: frozenset[str], fichero_maximo: int = 0) -> Formulario:
    """El formulario de una escritura, solo si salió de una página nuestra. Se comprueba para TODA ruta que no sea de lectura.
    `fichero_maximo`: lo que puede medir el fichero, en la única ruta que lo admite; en las demás, un formulario con ficheros no vale."""
    origen = request.headers.get("origin")
    if origen is not None and origen not in origenes:
        raise FormularioCaducado
    tipo = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if tipo != "application/x-www-form-urlencoded" and not (fichero_maximo and tipo == "multipart/form-data"):
        raise PeticionInvalida
    if fichero_maximo and origen is None:                     # la única que escribe fuera: aquí la cabecera no puede faltar
        raise FormularioCaducado
    f = await (_campos(request) if tipo != "multipart/form-data" else _con_fichero(request, fichero_maximo))
    try:
        _exigir_nuestro(request, f)
    except ErrorLectura:
        f.cerrar()
        raise
    return f


async def _campos(request: Request) -> Formulario:
    cuerpo = bytearray()
    async for trozo in request.stream():
        cuerpo += trozo
        if len(cuerpo) > CUERPO_MAXIMO:
            raise DemasiadoGrande
    try:
        return Formulario(parse_qsl(cuerpo.decode("utf-8"), keep_blank_values=True, errors="strict", max_num_fields=CAMPOS_MAXIMOS))
    except ValueError:                                        # también lo que no es UTF-8
        raise PeticionInvalida from None


async def _con_fichero(request: Request, maximo: int) -> Formulario:
    """Los mismos campos y un fichero como mucho. Se guarda en un temporal mientras llega; se corta en cuanto pasa de lo que cabe."""
    async def trozos() -> AsyncGenerator[bytes, None]:
        leido = 0
        async for trozo in request.stream():
            leido += len(trozo)
            if leido > maximo + CUERPO_MAXIMO:
                raise DemasiadoGrande
            yield trozo
    try:
        async with asyncio.timeout(PLAZO_RECIBIR_S):
            datos = await MultiPartParser(request.headers, trozos(), max_files=1, max_fields=CAMPOS_MAXIMOS, max_part_size=CUERPO_MAXIMO).parse()
    except TimeoutError:
        raise DemasiadoLento from None
    except MultiPartException:
        raise PeticionInvalida from None
    pares = datos.multi_items()
    return Formulario(((k, v) for k, v in pares if isinstance(v, str)), next((v for _, v in pares if not isinstance(v, str)), None))


def _exigir_nuestro(request: Request, f: Formulario) -> None:
    entrando = request.url.path in SIN_ENTRAR
    valor = request.cookies.get(COOKIE_PREVIA if entrando else COOKIE)
    if not valor:
        raise FormularioCaducado if entrando else SesionNoValida
    if not hmac.compare_digest(f.texto(CAMPO_CSRF).encode("utf-8"), token(valor).encode("ascii")):
        raise FormularioCaducado


def _en(direccion: str, redes: Iterable[Red]) -> bool:
    try:
        ip = ipaddress.ip_address(direccion)
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip in r for r in redes if r.version == ip.version)


def origen_de(request: Request, proxies: Iterable[Red]) -> str:
    """La dirección real del cliente, para el freno de los inicios de sesión.

    Solo si la conexión viene de un proxy de confianza se mira `X-Forwarded-For`, y solo el ÚLTIMO valor, que es el que añade
    ese proxy: lo anterior lo puede haber escrito el cliente. Si falta o no es una dirección, se usa la de la conexión: comparte
    freno con otras personas, pero no lo esquiva nadie."""
    directa = request.client.host if request.client else ""
    if not _en(directa, proxies):
        return directa
    valores = request.headers.getlist("x-forwarded-for")
    ultimo = valores[-1].rsplit(",", 1)[-1].strip() if valores else ""
    try:
        return str(ipaddress.ip_address(ultimo))
    except ValueError:
        return directa
