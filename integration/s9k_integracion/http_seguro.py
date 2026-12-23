"""Transporte HTTP acotado para el servidor de IA.

Copiado y adaptado de
`legacy/v3/data-engine/app/external_processing/http_safe.py@v3-archivada`
(`_NoRedirectHandler`, `safe_urlopen`, `read_bounded`). Se conservan las tres
defensas demostradas en la V3: no se sigue ninguna redirección, el plazo es de
pared (lectura con `read1`) y la respuesta se lee con tope de bytes. Cambia solo
la jerarquía de errores, que pasa a la de `s9k_integracion.errores`.

Añadido (desarrollo nuevo): el destino se comprueba **al conectar**, sobre la dirección ya resuelta,
y se conecta a esa misma dirección (un DNS que cambia entre la comprobación y el uso no lo elude):

- proveedor externo: HTTPS y solo direcciones públicas (nada de red propia, bucle local ni metadatos);
- proveedor local: solo direcciones propias (bucle local o red privada). Así, marcar como «local» un
  servicio público no sirve para sacar material `privado` o `reservado`;
- enlace local (donde viven los metadatos de las nubes), multidifusión y sin especificar: nunca;
- no se usan los proxies del entorno: verían el contenido y harían inútil la comprobación.
"""
from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import time
import urllib.request
from urllib.parse import urlsplit

from .errores import DestinoNoPermitido, PlazoAgotado, RedireccionRechazada, RespuestaDemasiadoGrande

READ_CHUNK_BYTES = 64 * 1024


class _SinRedirecciones(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        # Sin repetir el destino: lo escribe el servicio y podría llevar dentro la credencial.
        raise RedireccionRechazada(f"redirección HTTP {code} rechazada")


#: Servicio de metadatos por IPv6, que no está en el rango de enlace local.
_METADATOS = frozenset({ipaddress.ip_address("fd00:ec2::254")})
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
#: Formas de escribir una IPv4 dentro de una IPv6 que no hacen falta y ocultan a dónde se va: el NAT64
#: de uso local (RFC 8215; no se sabe dónde lleva la IPv4) y las «compatibles», retiradas (::a.b.c.d).
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")
_COMPATIBLES = ipaddress.ip_network("::/96")


def _efectivas(ip) -> list:
    """La dirección y, si es IPv6 con una IPv4 incrustada, también esa IPv4."""
    if ip.version == 4:
        return [ip]
    if ip.ipv4_mapped is not None:
        return [ip.ipv4_mapped]
    if ip in _NAT64:
        return [ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)]
    return [ip] + [x for x in (ip.sixtofour, (ip.teredo or (None, None))[1]) if x is not None]


def direccion_admitida(direccion: str, *, local: bool) -> bool:
    """¿Se puede conectar a esta IP (ya resuelta) para un proveedor local o externo?"""
    original = ipaddress.ip_address(direccion)
    if original.version == 6 and (original in _NAT64_LOCAL or (original in _COMPATIBLES and not original.is_loopback)):
        return False
    for ip in _efectivas(original):
        if ip in _METADATOS or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            return False
        if ip.is_global == local:
            return False
    return True


def comprobar_destino(url: str, *, local: bool) -> None:
    """Comprobación previa, sin red: esquema e IP literal. La definitiva se hace al conectar."""
    p = urlsplit(url)
    if not local and p.scheme != "https":
        raise DestinoNoPermitido("un proveedor externo exige https: la credencial y el texto viajarían en claro")
    try:
        ipaddress.ip_address(p.hostname or "")
    except ValueError:
        return          # un nombre: se resuelve y se comprueba al conectar
    if not direccion_admitida(p.hostname, local=local):
        raise DestinoNoPermitido(_motivo_destino(local))


def _motivo_destino(local: bool) -> str:
    return ("el proveedor se declaró local, pero su dirección no pertenece a la red propia" if local
            else "el proveedor es externo, pero su dirección no es pública")


def _conector(local: bool):
    def crear(destino, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, **_kw):
        servidor, puerto = destino
        try:
            infos = socket.getaddrinfo(servidor, puerto, type=socket.SOCK_STREAM)
        except UnicodeError:
            raise OSError("nombre de servidor no válido") from None
        ips = [i[4][0] for i in infos if direccion_admitida(i[4][0], local=local)]
        if not ips:
            raise DestinoNoPermitido(_motivo_destino(local))
        fallo: OSError | None = None
        for ip in ips:
            try:
                return socket.create_connection((ip, puerto), timeout, source_address)
            except OSError as exc:
                fallo = exc
        raise fallo
    return crear


def _abridor(local: bool):
    conectar = _conector(local)

    class _Comprobada:
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self._create_connection = conectar

        def connect(self):
            try:
                super().connect()
            except OSError as exc:       # también el saludo TLS: aún no se ha enviado la petición
                exc.s9k_sin_conexion = True
                raise

    class http_(_Comprobada, http.client.HTTPConnection):
        pass

    class https_(_Comprobada, http.client.HTTPSConnection):      # el certificado se valida contra el nombre, no la IP
        pass

    class _HTTP(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(http_, req)

    class _HTTPS(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(https_, req, context=ssl.create_default_context())

    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _SinRedirecciones, _HTTP, _HTTPS)


_ABRIDORES = {True: _abridor(True), False: _abridor(False)}


def abrir_local(req, timeout=None):
    """`urlopen` hacia la red propia: sin redirecciones ni proxies y solo a direcciones propias."""
    return _ABRIDORES[True].open(req, timeout=timeout)


def abrir_externo(req, timeout=None):
    """`urlopen` hacia un servicio público: sin redirecciones ni proxies y solo a direcciones públicas."""
    return _ABRIDORES[False].open(req, timeout=timeout)


def leer_acotado(resp, max_bytes: int, *, deadline: float | None = None, que: str = "respuesta") -> bytes:
    """Lee como mucho `max_bytes` y como mucho hasta `deadline` (`time.monotonic()`)."""
    trozos: list[bytes] = []
    total = 0
    while True:
        if deadline is not None and time.monotonic() > deadline:
            raise PlazoAgotado(f"plazo agotado leyendo la {que} ({total} bytes recibidos)")
        quiero = min(READ_CHUNK_BYTES, max_bytes + 1 - total)
        if quiero <= 0:
            break
        lector = getattr(resp, "read1", None) or resp.read
        trozo = lector(quiero)
        if not trozo:
            break
        trozos.append(trozo)
        total += len(trozo)
        if total > max_bytes:
            raise RespuestaDemasiadoGrande(f"{que} por encima del tope ({max_bytes} bytes)")
    return b"".join(trozos)
