"""Detección de bóvedas en la raíz de documentos (solo lectura).

Adaptado de `legacy/v3/viewer/app/boveda_juegos.py@v3-archivada`
(`es_carpeta_de_juego`, `carpetas_de_juego`, `_entradas`), sin el «perfil de
juego»: una bóveda es una carpeta de primer nivel que no empieza por `_`
(plantilla) ni por `.` (oculta) y que no es un enlace simbólico. Su `vault_id` es
el nombre de la carpeta TAL CUAL si cumple el patrón del contrato; no se
normaliza (normalizar haría que dos carpetas distintas fueran la misma bóveda
sin que nadie lo decidiera). Una carpeta con nombre no válido se declara, con su
motivo, en lugar de ignorarse.

Los documentos de una bóveda se recorren sin seguir enlaces y con rutas
relativas a la bóveda (las que exige `SourceRef.vault_path`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from s9k_contrato.ids import VAULT_ID_PATTERN

_VAULT_RE = re.compile(VAULT_ID_PATTERN)
EXTENSIONES = (".pdf", ".txt", ".text", ".md", ".markdown", ".note")


@dataclass(frozen=True)
class Boveda:
    vault_id: str
    carpeta: Path


@dataclass(frozen=True)
class CarpetaDescartada:
    nombre: str
    motivo: str


def es_carpeta_de_boveda(ruta: Path) -> bool:
    nombre = ruta.name
    if not nombre or nombre.startswith(("_", ".")):
        return False
    if ruta.is_symlink():
        return False
    return ruta.is_dir()


def detectar_bovedas(raiz: Path) -> tuple[list[Boveda], list[CarpetaDescartada]]:
    """Bóvedas válidas y carpetas candidatas descartadas (con motivo). Raíz ilegible -> OSError."""
    validas: list[Boveda] = []
    descartadas: list[CarpetaDescartada] = []
    for p in sorted(raiz.iterdir()):
        if p.name.startswith(("_", ".")):
            continue
        if p.is_symlink():
            descartadas.append(CarpetaDescartada(p.name, "enlace_simbolico"))
            continue
        if not p.is_dir():
            continue
        if _VAULT_RE.fullmatch(p.name):
            validas.append(Boveda(p.name, p))
        else:
            descartadas.append(CarpetaDescartada(p.name, "nombre_no_valido_como_vault_id"))
    return validas, descartadas


def documentos_de(boveda: Boveda) -> list[str]:
    """Rutas relativas (POSIX) de los documentos admitidos, sin seguir enlaces ni entrar en `_`/`.`."""
    out: list[str] = []
    pendientes = [boveda.carpeta]
    while pendientes:
        d = pendientes.pop()
        for p in sorted(d.iterdir()):
            if p.name.startswith(("_", ".")) or p.is_symlink():
                continue
            if p.is_dir():
                pendientes.append(p)
            elif p.is_file() and p.suffix.lower() in EXTENSIONES:
                out.append(p.relative_to(boveda.carpeta).as_posix())
    return sorted(out)
