"""Origen documental independiente del servidor (§10): conexión, inventario y estados.

Desarrollo nuevo con la regla de `legacy/v3/viewer/app/vault_mount.py@v3-archivada`
(«no pude mirar» no es «miré y no había nada»: un montaje ausente no se lee
como bóveda vacía) y la detección de bóvedas de `bovedas.py`.

- `ConexionDocumental`: nombre, URL WebDAV, usuario, referencia de la
  credencial (nunca el valor), raíz y plazo. Es configuración del despliegue y
  de la web: **no entra en ninguna identidad**.
- Identidad: bóveda = nombre de la carpeta de primer nivel bajo la raíz;
  documento = `derive_id("doc", bóveda, ruta relativa a la bóveda)`; versión =
  hash del contenido. Ni IP, ni servidor, ni URL, ni ruta absoluta: cambiar de
  servidor, de montaje o de raíz con el mismo contenido conserva los ids.
- Desconexión no es borrado: si el origen o la bóveda no se pueden listar, sus
  documentos quedan `no_disponible`; solo es `borrado` lo que falta en una
  bóveda que sí se ha listado correctamente.

`OrigenLocal` lee un directorio (un montaje de solo lectura o una copia de
pruebas). El cliente WebDAV directo y la pantalla de conexión son de B06/B07.
"""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Iterable, Protocol

from s9k_contrato.ids import sha256_de

from .bovedas import Boveda, detectar_bovedas, documentos_de
from .errores import ConfiguracionInvalida, OrigenNoDisponible
from .externos import validar_url_base
from .fragmentacion import id_documento
from .seguridad import buscar_secretos

_REF_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{1,60}$")


@dataclass(frozen=True)
class ConexionDocumental:
    """Configuración de una conexión a un servidor de documentos (Nextcloud u otro WebDAV)."""

    nombre: str
    url_webdav: str
    usuario: str
    credencial_ref: str
    raiz: str = ""
    timeout_s: float = 30.0

    def __post_init__(self) -> None:
        if not self.nombre.strip() or len(self.nombre) > 60:
            raise ConfiguracionInvalida("la conexión necesita un nombre (≤60 caracteres)")
        object.__setattr__(self, "url_webdav", validar_url_base(self.url_webdav))
        if not self.usuario.strip() or any(c in self.usuario for c in "/:@ \t\n"):
            raise ConfiguracionInvalida("usuario de conexión no válido")
        if not _REF_RE.fullmatch(self.credencial_ref) or buscar_secretos(self.credencial_ref):
            raise ConfiguracionInvalida("credencial_ref es el NOMBRE de la credencial en el almacén, no su valor")
        object.__setattr__(self, "raiz", normalizar_raiz(self.raiz))
        if not 1 <= float(self.timeout_s) <= 600:
            raise ConfiguracionInvalida("timeout de conexión fuera de 1-600 s")

    def __repr__(self) -> str:   # sin URL: puede nombrar un servidor interno
        return f"ConexionDocumental(nombre={self.nombre!r}, raiz={self.raiz!r})"


def normalizar_raiz(raiz: str) -> str:
    """Ruta relativa POSIX dentro del servidor, sin `..` ni barra inicial."""
    t = (raiz or "").replace("\\", "/").strip("/")
    partes = [p for p in t.split("/") if p not in ("", ".")]
    if any(p == ".." for p in partes):
        raise ConfiguracionInvalida("la raíz no puede contener '..'")
    return "/".join(partes)


def ruta_relativa_valida(ruta: str) -> str:
    p = PurePosixPath(ruta.replace("\\", "/"))
    if p.is_absolute() or ".." in p.parts or not p.parts:
        raise ConfiguracionInvalida("la ruta de un documento es relativa a su bóveda y sin '..'")
    return p.as_posix()


@dataclass(frozen=True)
class EntradaDocumento:
    vault_id: str
    ruta_relativa: str
    document_id: str
    source_hash: str
    tamano: int


class OrigenDocumental(Protocol):
    nombre: str

    def listar_bovedas(self) -> list[str]: ...
    def listar(self, vault_id: str) -> list[EntradaDocumento]: ...
    def leer(self, vault_id: str, ruta_relativa: str) -> bytes: ...


class OrigenLocal:
    """Directorio de documentos (montaje de solo lectura o copia de prueba). Solo lectura."""

    def __init__(self, raiz: Path | str, nombre: str = "local") -> None:
        self._raiz = Path(raiz)
        self.nombre = nombre

    def __repr__(self) -> str:   # sin ruta absoluta
        return f"OrigenLocal(nombre={self.nombre!r})"

    def _comprobar(self) -> None:
        try:
            if not self._raiz.is_dir():
                raise OrigenNoDisponible(f"{self.nombre}: la raíz no está disponible")
            os.listdir(self._raiz)
        except OSError:
            raise OrigenNoDisponible(f"{self.nombre}: la raíz no se puede listar") from None

    def _boveda(self, vault_id: str) -> Boveda:
        self._comprobar()
        validas, _ = detectar_bovedas(self._raiz)
        for b in validas:
            if b.vault_id == vault_id:
                return b
        raise OrigenNoDisponible(f"{self.nombre}: la bóveda {vault_id} no está en el origen")

    def listar_bovedas(self) -> list[str]:
        self._comprobar()
        try:
            return [b.vault_id for b in detectar_bovedas(self._raiz)[0]]
        except OSError:
            raise OrigenNoDisponible(f"{self.nombre}: la raíz no se puede listar") from None

    def listar(self, vault_id: str) -> list[EntradaDocumento]:
        b = self._boveda(vault_id)
        out = []
        try:
            for rel in documentos_de(b):
                datos = (b.carpeta / rel).read_bytes()
                out.append(EntradaDocumento(vault_id, rel, id_documento(vault_id, rel), sha256_de(datos), len(datos)))
        except OSError:
            raise OrigenNoDisponible(f"{self.nombre}: la bóveda {vault_id} no se puede listar") from None
        return out

    def leer(self, vault_id: str, ruta_relativa: str) -> bytes:
        rel = ruta_relativa_valida(ruta_relativa)
        b = self._boveda(vault_id)
        destino = (b.carpeta / rel)
        try:
            if destino.is_symlink() or not destino.resolve().is_relative_to(b.carpeta.resolve()):
                raise ConfiguracionInvalida("la ruta sale de la bóveda")
            return destino.read_bytes()
        except OSError:
            raise OrigenNoDisponible(f"{self.nombre}: el documento no se puede leer") from None


class EstadoDocumento(StrEnum):
    nuevo = "nuevo"
    sin_cambios = "sin_cambios"
    modificado = "modificado"          # mismo document_id, nueva revisión
    no_disponible = "no_disponible"    # origen o bóveda inaccesibles: NO es borrado
    borrado = "borrado"                # falta en una bóveda listada correctamente


@dataclass(frozen=True)
class Cambio:
    vault_id: str
    document_id: str
    ruta_relativa: str
    estado: EstadoDocumento
    source_hash: str | None
    hash_anterior: str | None = None


@dataclass
class Inventario:
    """Último estado conocido: `document_id -> (vault_id, ruta, source_hash)`. Sin servidor ni rutas absolutas."""

    documentos: dict[str, tuple[str, str, str]] = field(default_factory=dict)

    def huella(self) -> str:
        filas = sorted(f"{d}\x1f{v}\x1f{r}\x1f{h}" for d, (v, r, h) in self.documentos.items())
        return hashlib.sha256("\n".join(filas).encode("utf-8")).hexdigest()


def reconciliar(previo: Inventario, origen: OrigenDocumental,
                bovedas: Iterable[str] | None = None) -> tuple[list[Cambio], Inventario]:
    """Compara el origen con el inventario previo. Devuelve cambios y el nuevo inventario.

    Un documento que estaba y no se puede comprobar conserva su entrada (`no_disponible`)."""
    nuevo = Inventario(dict(previo.documentos))
    cambios: list[Cambio] = []
    try:
        listadas = list(bovedas) if bovedas is not None else origen.listar_bovedas()
        origen_ok = True
    except OrigenNoDisponible:
        listadas, origen_ok = sorted({v for v, _, _ in previo.documentos.values()}), False
    conocidas = {v for v, _, _ in previo.documentos.values()}
    for vault in sorted(set(listadas) | conocidas):
        previos = {d: t for d, t in previo.documentos.items() if t[0] == vault}
        entradas = None
        if origen_ok and vault in listadas:   # una bóveda que ya no aparece no prueba que sus documentos se borraran
            try:
                entradas = origen.listar(vault)
            except OrigenNoDisponible:
                entradas = None
        if entradas is None:
            cambios += [Cambio(vault, d, r, EstadoDocumento.no_disponible, None, h) for d, (_, r, h) in sorted(previos.items())]
            continue
        vistos = set()
        for e in entradas:
            vistos.add(e.document_id)
            antes = previos.get(e.document_id)
            if antes is None:
                estado = EstadoDocumento.nuevo
            elif antes[2] == e.source_hash:
                estado = EstadoDocumento.sin_cambios
            else:
                estado = EstadoDocumento.modificado
            cambios.append(Cambio(vault, e.document_id, e.ruta_relativa, estado, e.source_hash, antes[2] if antes else None))
            nuevo.documentos[e.document_id] = (vault, e.ruta_relativa, e.source_hash)
        for d, (_, r, h) in sorted(previos.items()):
            if d not in vistos:
                cambios.append(Cambio(vault, d, r, EstadoDocumento.borrado, None, h))
                del nuevo.documentos[d]
    return cambios, nuevo
