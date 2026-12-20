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
from typing import Sequence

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
    # 1.2.0: organización, visibilidad y revelaciones (docs/PROPUESTA_CONTRATO_1_2.md §5.1).
    "amb": "ámbito de conocimiento",
    "ses": "sesión",
    "grp": "grupo",
    "mem": "membresía",
    "usr": "usuario de la web",
    "rev": "revelación",
    "con": "concesión",
    "rvc": "revocación de concesión",
    "rvp": "revelación propuesta",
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


def ambito_raiz(vault_id: str) -> str:
    """Ámbito raíz de una bóveda (1.2.0): el de todo lo que no declara un ámbito más concreto."""
    return derive_id("amb", vault_id, "raiz")


def sesion_id(vault_id: str, ambito_id: str, orden: int) -> str:
    """Id determinista de una sesión (1.2.0): bóveda + ámbito + orden, único por ámbito.

    El ámbito debe ser un id de ámbito (`amb`) de la misma bóveda; el orden, un
    entero no negativo (`0` es una sesión real, no un valor por defecto).
    """
    if prefijo_de(ambito_id) != "amb" or vault_de(ambito_id) != vault_id:
        raise ValueError(f"ambito_id debe ser un ámbito de la bóveda {vault_id!r}: {ambito_id!r}")
    if isinstance(orden, bool) or not isinstance(orden, int) or orden < 0:
        raise ValueError(f"orden de sesión inválido: {orden!r}")
    return derive_id("ses", vault_id, ambito_id, str(orden))


def propuesta_revelacion_id(vault_id: str, session_id: str | None,
                            identidades: Sequence[str], destinatario: str) -> str:
    """Id determinista de una revelación propuesta (1.2.0).

    Se deriva de la sesión, de la IDENTIDAD LÓGICA de los elementos (la clave
    lógica de una afirmación; el id de entidad, equivalencia o evento en los
    demás casos), sin depender de su orden, y del destinatario ya normalizado.
    Nunca del `claim_id` de un lote: una reingesta da la misma propuesta.
    """
    if not identidades or any(not i for i in identidades):
        raise ValueError("una propuesta necesita al menos una identidad de elemento no vacía")
    if not destinatario:
        raise ValueError("una propuesta necesita un destinatario normalizado")
    if session_id is not None and (prefijo_de(session_id) != "ses" or vault_de(session_id) != vault_id):
        raise ValueError(f"session_id debe ser una sesión de la bóveda {vault_id!r}: {session_id!r}")
    return derive_id("rvp", vault_id, session_id or "-", *sorted(set(identidades)), destinatario)
