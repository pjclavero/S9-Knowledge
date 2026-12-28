"""Credenciales de proveedores: cifradas en reposo y resueltas solo al enviar.

Copiado y adaptado de `legacy/v3/data-engine/app/knowledge_v3/proveedores_ia.py@v3-archivada`
(`_material_de_clave`, `cifrar`, `descifrar`, `enmascarar`, `descifrar_credencial`):

- AES-GCM con nonce aleatorio y la referencia de la credencial como dato
  asociado (AAD): copiar el cifrado de una referencia a otra no lo descifra;
- la clave sale de una clave maestra (HKDF-SHA256) que entrega el despliegue
  por variable de entorno o fichero; **sin ruta por defecto** en el código;
- ningún error, `repr` ni traza contiene la credencial ni el cifrado.

Cambios: en lugar de la tabla SQLite de la V3 (eso será de la web, B06/B07) se
usa un fichero JSON `{referencia: cifrado}` fuera del repositorio con permisos
0600 exigidos. `ProviderConfig.secret_ref` es la referencia; el valor nunca
viaja por la configuración, la línea de órdenes ni los registros. `cryptography`
ya está en el lock común (`engine/requirements.lock`).
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets as _secrets
import stat
from pathlib import Path
from typing import Mapping, Protocol

from .errores import CredencialNoDisponible
from .seguridad import buscar_secretos

ENV_CLAVE_MAESTRA = "S9K_PROVIDERS_MASTER_KEY"
ENV_FICHERO_CLAVE = "S9K_PROVIDERS_MASTER_KEY_FILE"
LONGITUD_MINIMA_CLAVE = 32
_PREFIJO = "v1."
_LIGADA = "destino:"       # la credencial solo se descifra para la dirección con la que se guardó
_REF_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{1,60}$")


class ResolutorCredenciales(Protocol):
    def obtener(self, ref: str, destino: str | None = None) -> str: ...


def _permisos_privados(ruta: Path) -> None:
    modo = stat.S_IMODE(ruta.stat().st_mode)
    if modo & 0o077:
        raise CredencialNoDisponible(f"{ruta.name}: permisos {oct(modo)}; se exige 0600")


def material_de_clave(env: Mapping[str, str] | None = None) -> bytes:
    entorno = os.environ if env is None else env
    crudo = str(entorno.get(ENV_CLAVE_MAESTRA) or "").strip()
    if not crudo:
        ruta = str(entorno.get(ENV_FICHERO_CLAVE) or "").strip()
        if not ruta:
            raise CredencialNoDisponible("no hay clave maestra de credenciales en el despliegue")
        p = Path(ruta)
        try:
            _permisos_privados(p)
            crudo = p.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            raise CredencialNoDisponible("la clave maestra de credenciales no se puede leer") from None
    if len(crudo) < LONGITUD_MINIMA_CLAVE:
        raise CredencialNoDisponible("la clave maestra de credenciales es demasiado corta")
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"s9k-proveedores-ia",
                info=b"credenciales/v1").derive(crudo.encode("utf-8"))


def cifrar(texto: str, asociado: str, *, env: Mapping[str, str] | None = None) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = _secrets.token_bytes(12)
    cifrado = AESGCM(material_de_clave(env)).encrypt(nonce, texto.encode("utf-8"), asociado.encode("utf-8"))
    return _PREFIJO + base64.urlsafe_b64encode(nonce + cifrado).decode("ascii")


def descifrar(token: str, asociado: str, *, env: Mapping[str, str] | None = None) -> str:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not token or not token.startswith(_PREFIJO):
        raise CredencialNoDisponible("la credencial guardada no tiene un formato reconocible")
    try:
        crudo = base64.urlsafe_b64decode(token[len(_PREFIJO):].encode("ascii"))
        claro = AESGCM(material_de_clave(env)).decrypt(crudo[:12], crudo[12:], asociado.encode("utf-8"))
    except (InvalidTag, ValueError):
        raise CredencialNoDisponible("la credencial guardada no se puede descifrar con la clave actual o para este destino") from None
    return claro.decode("utf-8")


def validar_credencial(valor: str) -> None:
    if not valor or not valor.strip():
        raise CredencialNoDisponible("credencial vacía")
    # Va en una cabecera HTTP: con un salto de línea, el error de la biblioteca repetiría el valor.
    if not re.fullmatch(r"[\x21-\x7e]+", valor.strip()):
        raise CredencialNoDisponible("la credencial contiene espacios o caracteres no válidos")


def enmascarar(credencial: str) -> str:
    """`nvapi-…3f7a`: prefijo declarativo y cuatro últimos, nada más."""
    t = (credencial or "").strip()
    if len(t) < 12:
        return "••••"
    g = t.find("-")
    return f"{t[:g + 1] if 0 < g <= 7 else ''}…{t[-4:]}"


class AlmacenCredenciales:
    """Fichero `{referencia: cifrado}` con permisos 0600. `obtener` solo lo llama el transporte."""

    def __init__(self, ruta: Path | str, *, env: Mapping[str, str] | None = None) -> None:
        self._ruta = Path(ruta)
        self._env = env

    def __repr__(self) -> str:  # nunca contenido
        return "AlmacenCredenciales(<fichero 0600>)"

    def _leer(self) -> dict[str, str]:
        if not self._ruta.exists():
            return {}
        _permisos_privados(self._ruta)
        try:
            datos = json.loads(self._ruta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise CredencialNoDisponible("el almacén de credenciales no se puede leer") from None
        if not isinstance(datos, dict):
            raise CredencialNoDisponible("el almacén de credenciales no tiene el formato esperado")
        return {str(k): str(v) for k, v in datos.items()}

    @staticmethod
    def _asociado(ref: str, destino: str | None) -> str:
        return ref if destino is None else f"{ref}\n{_LIGADA}{destino}"

    def guardar(self, ref: str, valor: str, destino: str | None = None) -> None:
        """Con `destino` (la URL base del proveedor), la credencial queda ligada a él en el dato asociado
        del cifrado: quien la pida para otra dirección no puede descifrarla."""
        if not _REF_RE.fullmatch(ref) or buscar_secretos(ref):
            raise CredencialNoDisponible("referencia de credencial no válida")
        validar_credencial(valor)
        datos = self._leer()
        datos[ref] = cifrar(valor.strip(), self._asociado(ref, destino), env=self._env)
        self._escribir(datos)

    def borrar(self, ref: str) -> bool:
        datos = self._leer()
        if datos.pop(ref, None) is None:
            return False
        self._escribir(datos)
        return True

    def _escribir(self, datos: dict[str, str]) -> None:
        tmp = self._ruta.with_name(self._ruta.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(datos, f)
        os.replace(tmp, self._ruta)

    def obtener(self, ref: str, destino: str | None = None) -> str:
        token = self._leer().get(ref)
        if token is None:
            raise CredencialNoDisponible("no hay credencial guardada para esa referencia")
        return descifrar(token, self._asociado(ref, destino), env=self._env)

    def existe(self, ref: str | None) -> bool:
        return ref is not None and ref in self._leer()

    def pista(self, ref: str, destino: str | None = None) -> str | None:
        try:
            return enmascarar(self.obtener(ref, destino))
        except CredencialNoDisponible:
            return None
