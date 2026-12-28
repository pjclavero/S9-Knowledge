"""Guarda de secretos en lo que sale hacia un proveedor.

Copiado y adaptado de `legacy/v3/data-engine/app/external_ai/security.py@v3-archivada`
(`_SECRET_PATTERNS`, `find_secrets`, `assert_no_secrets`). Se conserva la regla de
la V3: si la carga contiene algo con forma de credencial, NO se envía (falla
cerrado) y el error solo dice cuántos patrones se vieron, nunca el valor.
Cambios: sin la sanitización de `review.export_import` (no existe aquí) y con una
comprobación adicional exacta de la credencial que se va a usar.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .errores import SecretoEnCarga

_PATRONES = [
    re.compile(r"nvapi-[A-Za-z0-9_\-]{16,}"),            # NVIDIA
    re.compile(r"sk-(?:ant-)?[A-Za-z0-9_\-]{20,}"),       # OpenAI / Anthropic
    re.compile(r"AIza[0-9A-Za-z_\-]{30,}"),               # Google
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),            # GitHub
    re.compile(r"AKIA[0-9A-Z]{16}"),                      # AWS
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{20,}"),
    re.compile(r"-----BEGIN[ A-Z]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(api[_-]?key|secret|password|token)\b\s*[:=]\s*['\"][^'\"]{8,}"),
]


def _texto(obj: Any) -> str:
    return obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, default=str)


def buscar_secretos(obj: Any) -> int:
    """Número de patrones de credencial presentes (nunca devuelve el valor)."""
    t = _texto(obj)
    return sum(1 for p in _PATRONES if p.search(t))


def asegurar_sin_secretos(obj: Any, *, credencial: str | None = None) -> None:
    """Lanza `SecretoEnCarga` si la carga contiene una credencial. Se llama ANTES de enviar."""
    t = _texto(obj)
    if credencial and credencial in t:
        raise SecretoEnCarga("la carga contiene la credencial del propio proveedor; envío bloqueado")
    n = buscar_secretos(t)
    if n:
        raise SecretoEnCarga(f"la carga contiene posibles credenciales ({n} patrón/es); envío bloqueado")
