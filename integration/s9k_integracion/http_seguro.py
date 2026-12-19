"""Transporte HTTP acotado para el servidor de IA.

Copiado y adaptado de
`legacy/v3/data-engine/app/external_processing/http_safe.py@v3-archivada`
(`_NoRedirectHandler`, `safe_urlopen`, `read_bounded`). Se conservan las tres
defensas demostradas en la V3: no se sigue ninguna redirección, el plazo es de
pared (lectura con `read1`) y la respuesta se lee con tope de bytes. Cambia solo
la jerarquía de errores, que pasa a la de `s9k_integracion.errores`.
"""
from __future__ import annotations

import time
import urllib.request
from urllib.parse import urlparse

from .errores import PlazoAgotado, RedireccionRechazada, RespuestaDemasiadoGrande

READ_CHUNK_BYTES = 64 * 1024


class _SinRedirecciones(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        host = urlparse(newurl).hostname or ""
        raise RedireccionRechazada(f"redirección HTTP {code} rechazada (destino: {host})")


_ABRIDOR = urllib.request.build_opener(_SinRedirecciones)


def abrir_seguro(req, timeout=None):
    """`urlopen` que rechaza redirecciones."""
    return _ABRIDOR.open(req, timeout=timeout)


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
