"""Identificadores deterministas del contrato.

Los identificadores los calcula el código, nunca el modelo (v1 §5.3). Todo
identificador de un objeto de conocimiento incrusta el `vault_id`: un objeto
de otra bóveda es reconocible sin consultar nada, y el validador lo rechaza
(aislamiento, REQ-08).

Formato: ``<prefijo>:<vault_id>:<32 hex>``.

Mismo principio que `legacy/v3/data-engine/app/knowledge_v3/multimodal/ids.py@v3-archivada`
(SHA-256 de un material canónico); diseño nuevo que añade la bóveda al id.
"""
from __future__ import annotations

import hashlib
import re

from .version import CONTRACT_MAJOR

VAULT_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{1,62}$"

#: Prefijo -> tipo de objeto.
PREFIJOS = {
    "doc": "documento",
    "chk": "fragmento",
    "men": "mención",
    "ent": "entidad",
    "clm": "afirmación",
    "evd": "evidencia",
    "idn": "operación de identidad",
    "ctr": "contradicción",
    "iss": "incidencia",
    "bat": "lote",
    "run": "ejecución",
    "job": "trabajo",
    "cor": "corrección",
    "rcp": "recibo de publicación",
    "reg": "región visual",
}

ID_PATTERN = r"^(%s):([a-z0-9][a-z0-9_-]{1,62}):([0-9a-f]{32})$" % "|".join(PREFIJOS)
CONFIG_ID_PATTERN = r"^cfg:[0-9a-f]{32}$"
SHA256_PATTERN = r"^sha256:[0-9a-f]{64}$"

_ID_RE = re.compile(ID_PATTERN)


def derive_id(prefijo: str, vault_id: str, *partes: str) -> str:
    """Id determinista: mismo prefijo, bóveda y partes => mismo id."""
    if prefijo not in PREFIJOS:
        raise ValueError(f"prefijo desconocido: {prefijo!r}")
    if not re.match(VAULT_ID_PATTERN, vault_id):
        raise ValueError(f"vault_id inválido: {vault_id!r}")
    material = "\x1f".join([CONTRACT_MAJOR, prefijo, vault_id, *partes]).encode("utf-8")
    return f"{prefijo}:{vault_id}:{hashlib.sha256(material).hexdigest()[:32]}"


def config_id(*partes: str) -> str:
    """Id de una instantánea de configuración (sin secretos)."""
    material = "\x1f".join([CONTRACT_MAJOR, "cfg", *partes]).encode("utf-8")
    return f"cfg:{hashlib.sha256(material).hexdigest()[:32]}"


def sha256_de(datos: bytes) -> str:
    return "sha256:" + hashlib.sha256(datos).hexdigest()


def vault_de(identificador: str) -> str | None:
    """Bóveda incrustada en un id, o None si el id no tiene el formato."""
    m = _ID_RE.match(identificador)
    return m.group(2) if m else None


def prefijo_de(identificador: str) -> str | None:
    m = _ID_RE.match(identificador)
    return m.group(1) if m else None
