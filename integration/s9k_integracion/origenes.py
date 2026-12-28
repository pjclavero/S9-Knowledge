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
pruebas).

Conexiones para la web (`AdministracionOrigenes`, desarrollo nuevo): alta de una conexión a Nextcloud (WebDAV),
credencial cifrada que no vuelve a salir, prueba de conexión y listado de bóvedas. El cliente (`ClienteWebDAV`)
solo sabe hacer `PROPFIND` con profundidad 1 y, en una conexión que admita subidas (`admite_subidas`, apagado por
defecto), `PUT` de un fichero NUEVO en la carpeta de una bóveda que ya existe: ni sobrescribe, ni borra, ni mueve,
ni crea carpetas. No toca el montaje, que sigue siendo de solo lectura. El producto no depende de una instalación concreta: por defecto, solo red propia
(`http_seguro.abrir_local`, http o https); una dirección pública se admite solo si es https (certificado válido
para su nombre, que se comprueba al conectar) y quien administra lo confirma expresamente al darla de alta
(`confirmar_publica` = el nombre de la conexión); entonces se conecta solo a direcciones públicas
(`http_seguro.abrir_externo`). En ningún caso se siguen redirecciones ni se conecta a enlace local o metadatos. La
lectura de documentos sigue siendo la del montaje (`lector_bovedas`); la conexión real es de B08.
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import http.client
import json
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import Future
from dataclasses import dataclass, field
from enum import StrEnum
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Callable, Iterable, Mapping, Protocol
from urllib.parse import quote, unquote, urlsplit

from s9k_contrato.ids import sha256_de

from .bovedas import Boveda, detectar_bovedas, documentos_de
from . import http_seguro
from .credenciales import AlmacenCredenciales, validar_credencial
from .errores import ConfiguracionInvalida, CredencialNoDisponible, ErrorIntegracion, OrigenNoDisponible, SubidaPudoSustituir, SubidaRechazada, SubidaSinConfirmar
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
    #: Servidor en Internet, confirmado por quien administra: solo https y solo direcciones públicas.
    publica: bool = False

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
        if self.publica and not self.url_webdav.startswith("https://"):
            raise ConfiguracionInvalida("un servidor en Internet solo se admite con https (certificado válido)")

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


# ===================================================================== conexiones para la web
_NOMBRE_CONEXION = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
#: Lo único que hace el cliente: listar una carpeta y añadir un fichero que no esté. Nada que mueva, borre o cree carpetas.
METODOS_WEBDAV = frozenset({"PROPFIND", "PUT"})
MAX_SUBIDA = 200 * 1024 * 1024
#: De cada espera (el servidor puede tardar en contestar después de recibirlo entero) y del envío completo.
PLAZO_SUBIDA_S, PLAZO_ENVIO_S = 120.0, 600.0
_CUERPO_PROPFIND = (b'<?xml version="1.0" encoding="utf-8"?>'
                    b'<d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/></d:prop></d:propfind>')
MAX_RESPUESTA_WEBDAV = 4 * 1024 * 1024
AVISO_HTTP = "La conexión no va cifrada (http): la credencial viaja en claro por la red propia."
AVISO_PUBLICA = ("El servidor está en Internet: la credencial y los nombres de las carpetas salen de la red propia "
                 "(cifrados, https con certificado válido).")


class ClienteWebDAV:
    """Lista carpetas de un servidor WebDAV (Nextcloud). Solo `PROPFIND` con `Depth: 1`, sin redirecciones ni
    proxies y con la respuesta acotada; a la red propia o, si la conexión es pública, solo a direcciones públicas
    por https. Lo único que escribe es un fichero nuevo (`subir`)."""

    def __init__(self, conexion: ConexionDocumental, credencial: str) -> None:
        self.conexion = conexion
        self._auth = "Basic " + base64.b64encode(f"{conexion.usuario}:{credencial}".encode("utf-8")).decode("ascii")

    def __repr__(self) -> str:   # ni credencial ni dirección
        return f"ClienteWebDAV(conexion={self.conexion.nombre!r})"

    def _url(self, relativa: str) -> str:
        partes = [x for x in (self.conexion.raiz, relativa) if x]
        return self.conexion.url_webdav + "/" + "/".join(quote(x, safe="/") for x in partes) + ("/" if partes else "")

    def carpetas(self, relativa: str = "") -> list[str]:
        """Nombres de las subcarpetas inmediatas (sin la propia carpeta)."""
        return sorted(n for n, es_carpeta in self._contenido(relativa) if es_carpeta)

    def subir(self, carpeta: str, nombre: str, fichero: BinaryIO, tamano: int) -> None:
        """Un fichero nuevo en esa carpeta, que ya tiene que existir. Dos cierres para no pisar nada: se mira antes, y se pide al
        servidor que lo rechace si ya está (`If-None-Match: *`). LÍMITE: con un servidor que no haga caso de esa cabecera, algo que
        aparezca con ese nombre entre lo uno y lo otro se sustituiría; se sabe por su respuesta, y se dice (`SubidaPudoSustituir`).
        Pasado `PLAZO_ENVIO_S` se deja de esperar; el envío se corta en cuanto quien llama cierra el fichero."""
        if any(_igualado(n) == _igualado(nombre) for n, _ in self._contenido(carpeta, con_la_propia=True)):
            raise SubidaRechazada("ya hay algo con ese nombre", codigo="ya_existe")
        _en_plazo(lambda: self._enviar(carpeta, nombre, fichero, tamano), PLAZO_ENVIO_S)

    def _enviar(self, carpeta: str, nombre: str, fichero: BinaryIO, tamano: int) -> None:
        metodo = "PUT"
        assert metodo in METODOS_WEBDAV
        req = urllib.request.Request(self._url(carpeta) + quote(nombre, safe=""), data=fichero, method=metodo, headers={
            "Authorization": self._auth, "Content-Type": "application/octet-stream", "Content-Length": str(tamano),
            "If-None-Match": "*"})
        abrir = http_seguro.abrir_externo if self.conexion.publica else http_seguro.abrir_local
        try:
            with abrir(req, timeout=max(self.conexion.timeout_s, PLAZO_SUBIDA_S)) as resp:
                estado = resp.status
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code < 500 or exc.code == 507:             # lo ha rechazado él; con otro 5xx no se sabe hasta dónde llegó
                codigo = {401: "autenticacion_rechazada", 403: "sin_permiso", 412: "ya_existe", 413: "demasiado_grande",
                          507: "sin_espacio"}.get(exc.code)
                raise SubidaRechazada(f"el servidor respondió HTTP {exc.code}", codigo=codigo) from None
            raise SubidaSinConfirmar(f"el servidor respondió HTTP {exc.code}") from None
        except ErrorIntegracion as exc:                        # destino no permitido o redirección: no llegó a guardarse
            raise SubidaRechazada(str(exc)) from None
        except (OSError, ValueError, http.client.HTTPException) as exc:
            if getattr(getattr(exc, "reason", exc), "s9k_sin_conexion", False):
                raise SubidaRechazada("no se pudo conectar") from None
            raise SubidaSinConfirmar(f"la conexión se cortó ({type(exc).__name__})") from None
        if estado in (200, 204):
            raise SubidaPudoSustituir(f"el servidor respondió HTTP {estado}")
        if estado != 201:                                      # «creado» es la única respuesta que lo confirma
            raise SubidaSinConfirmar(f"el servidor respondió HTTP {estado}")

    def _contenido(self, relativa: str, *, con_la_propia: bool = False) -> list[tuple[str, bool]]:
        """(nombre, si es una carpeta) de lo que hay dentro. `con_la_propia`: solo vale si la respuesta trae también la carpeta que se
        pidió; sin ella no se sabe si lo que falta no está o es que se ha contestado de otra."""
        metodo = "PROPFIND"
        assert metodo in METODOS_WEBDAV
        url = self._url(relativa)
        req = urllib.request.Request(url, data=_CUERPO_PROPFIND, method=metodo, headers={
            "Depth": "1", "Authorization": self._auth, "Content-Type": "application/xml; charset=utf-8"})
        limite = time.monotonic() + self.conexion.timeout_s
        try:
            abrir = http_seguro.abrir_externo if self.conexion.publica else http_seguro.abrir_local
            with abrir(req, timeout=self.conexion.timeout_s) as resp:
                crudo = http_seguro.leer_acotado(resp, MAX_RESPUESTA_WEBDAV, deadline=limite, que="respuesta WebDAV")
        except urllib.error.HTTPError as exc:
            codigo = {401: "autenticacion_rechazada", 403: "sin_permiso", 404: "raiz_no_encontrada"}.get(exc.code)
            raise OrigenNoDisponible(f"{self.conexion.nombre}: el servidor respondió HTTP {exc.code}",
                                     codigo=codigo or "origen_no_disponible") from None
        except ErrorIntegracion:
            raise
        except (OSError, ValueError) as exc:
            raise OrigenNoDisponible(f"{self.conexion.nombre}: no se pudo conectar ({type(exc).__name__})") from None
        dentro, propia = self._leido(crudo, urlsplit(url).path)
        if con_la_propia and not propia:
            raise SubidaRechazada("el servidor no contestó de la carpeta pedida", codigo="respuesta_no_valida")
        return dentro

    def _leido(self, crudo: bytes, propia: str) -> tuple[list[tuple[str, bool]], bool]:
        if b"<!DOCTYPE" in crudo.upper() or b"<!ENTITY" in crudo.upper():
            raise OrigenNoDisponible(f"{self.conexion.nombre}: respuesta WebDAV con declaraciones no admitidas",
                                     codigo="respuesta_no_valida")
        try:
            raiz = ET.fromstring(crudo)
        except ET.ParseError:
            raise OrigenNoDisponible(f"{self.conexion.nombre}: respuesta WebDAV ilegible",
                                     codigo="respuesta_no_valida") from None
        nfc = lambda x: unicodedata.normalize("NFC", x)  # noqa: E731  (los acentos pueden volver escritos de otra forma)
        propia, sale, out = nfc(unquote(propia).rstrip("/")), False, []
        for r in raiz.iter("{DAV:}response"):
            href = r.findtext("{DAV:}href") or ""
            ruta = unquote(urlsplit(href).path).rstrip("/")
            padre, _, nombre = ruta.rpartition("/")
            sale = sale or nfc(ruta) == propia
            if nfc(ruta) != propia and nfc(padre) == propia and nombre:
                out.append((nombre, r.find(".//{DAV:}resourcetype/{DAV:}collection") is not None))
        return out, sale


def _en_plazo(hacer: Callable[[], None], plazo_s: float) -> None:
    """`hacer` en otro hilo, para no esperarlo más de `plazo_s` en total: los plazos de la red son de cada operación."""
    hecho: Future[None] = Future()

    def hilo() -> None:
        try:
            hacer()
        except BaseException as exc:
            hecho.set_exception(exc)
        else:
            hecho.set_result(None)
    try:
        threading.Thread(target=hilo, name="s9k-subida", daemon=True).start()
    except RuntimeError:
        raise SubidaRechazada("no caben más hilos") from None
    try:
        hecho.result(timeout=plazo_s)
    except TimeoutError:
        raise SubidaSinConfirmar("no acabó a tiempo") from None


def _igualado(nombre: str) -> str:
    """Para comparar: hay servidores y equipos que no distinguen mayúsculas ni cómo se escriben los acentos."""
    return unicodedata.normalize("NFC", nombre).casefold()


def nombre_de_subida(nombre: str) -> str:
    """El nombre con el que se guardará, si el lector lo leería después y no puede salirse de su carpeta."""
    from .lector_bovedas import EXTENSIONES, excluido

    n = unicodedata.normalize("NFC", (nombre or "").strip())
    if not n or any(c in '/\\:*?"<>|' or unicodedata.category(c)[0] == "C" for c in n) or n.endswith(".") or excluido(n) \
            or len(n.encode("utf-8")) > 200:
        raise SubidaRechazada("el nombre del fichero no sirve", codigo="nombre_no_valido")
    if PurePosixPath(n).suffix.lower() not in EXTENSIONES:
        raise SubidaRechazada("ese formato no se lee", codigo="formato_no_admitido")
    return n


def _ahora_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class AdministracionOrigenes:
    """Conexiones documentales que da de alta la web. Directorio del despliegue (0700, fuera del repositorio):
    `conexiones.json`, `credenciales.json` (cifradas) y `auditoria.jsonl`. Cada cambio pide `actor` y queda
    anotado sin secretos; si no se puede anotar, no se hace."""

    def __init__(self, directorio: Path | str, *, env: Mapping[str, str] | None = None) -> None:
        self.directorio = Path(directorio)
        self.directorio.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.credenciales = AlmacenCredenciales(self.directorio / "credenciales.json", env=env)
        self._estado = self.directorio / "conexiones.json"
        self._auditoria = self.directorio / "auditoria.jsonl"

    # ------------------------------------------------------------------ estado y registro
    def _leer(self) -> dict[str, dict[str, Any]]:
        if not self._estado.exists():
            return {}
        try:
            d = json.loads(self._estado.read_text(encoding="utf-8"))
            if not isinstance(d, dict):
                raise ValueError
            return d
        except (OSError, ValueError):
            raise ConfiguracionInvalida("la configuración de conexiones no se puede leer") from None

    def _abrir(self, ruta: Path, modo: int):
        return os.fdopen(os.open(ruta, os.O_WRONLY | os.O_CREAT | modo, 0o600), "w", encoding="utf-8")

    def _cambiar(self, actor: str, accion: str, nombre: str, cambio, detalle: dict | None = None) -> Any:
        actor = (actor or "").strip()
        if not actor or len(actor) > 120 or buscar_secretos(actor):
            raise ConfiguracionInvalida("falta un identificador válido de quien hace el cambio")
        with self._abrir(self.directorio / ".cerrojo", 0) as cerrojo:
            fcntl.flock(cerrojo, fcntl.LOCK_EX)
            d = self._leer()
            r = cambio(d)                       # valida y modifica; si falla, nada queda anotado ni escrito
            entrada = {"momento": _ahora_iso(), "actor": actor, "accion": accion, "conexion": nombre,
                       "detalle": detalle or {}}
            if buscar_secretos(entrada):
                entrada["detalle"] = "omitido: contenía algo con forma de credencial"
            with self._abrir(self._auditoria, os.O_APPEND) as f:
                f.write(json.dumps(entrada, ensure_ascii=False) + "\n")
            tmp = self._estado.with_suffix(".tmp")
            with self._abrir(tmp, os.O_TRUNC) as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
            tmp.replace(self._estado)
        return r

    def auditoria(self, limite: int = 100) -> list[dict[str, Any]]:
        if not self._auditoria.exists():
            return []
        return [json.loads(x) for x in reversed(self._auditoria.read_text(encoding="utf-8").splitlines()[-max(1, limite):])]

    @staticmethod
    def _ref(nombre: str) -> str:
        return f"origen-{nombre}"

    @staticmethod
    def _conexion(datos: dict[str, Any]) -> ConexionDocumental:
        return ConexionDocumental(**{k: datos[k] for k in ("nombre", "url_webdav", "usuario", "credencial_ref",
                                                            "raiz", "timeout_s")}, publica=datos.get("publica") is True)

    def _ficha(self, d: dict, nombre: str) -> dict[str, Any]:
        if nombre not in d:
            raise ConfiguracionInvalida("no existe esa conexión")
        return d[nombre]

    # ------------------------------------------------------------------ consulta
    def listar(self) -> list[dict[str, Any]]:
        d = self._leer()
        return [self.ver(n, d) for n in sorted(d)]

    def ver(self, nombre: str, d: dict | None = None) -> dict[str, Any]:
        f = self._ficha(self._leer() if d is None else d, nombre)
        c = self._conexion(f)
        existe = self.credenciales.existe(c.credencial_ref)
        return {"nombre": c.nombre, "url_webdav": c.url_webdav, "usuario": c.usuario, "raiz": c.raiz,
                "timeout_s": c.timeout_s, "admite_subidas": f.get("admite_subidas") is True, "publica": c.publica,
                "credencial": {"existe": existe,
                               "pista": self.credenciales.pista(c.credencial_ref, c.url_webdav) if existe else None},
                "ultima_prueba": f.get("ultima_prueba"),
                "avisos": [AVISO_HTTP] if c.url_webdav.startswith("http:") else [AVISO_PUBLICA] if c.publica else []}

    # ------------------------------------------------------------------ cambios
    def alta(self, actor: str, *, nombre: str, url_webdav: str, usuario: str, raiz: str = "",
             timeout_s: float = 30.0, confirmar_publica: str | None = None) -> dict[str, Any]:
        """Da de alta una conexión, sin credencial (va aparte). La dirección no puede llevar usuario ni clave.
        Por defecto, de la red propia (http o https). Un servidor en Internet exige https y la confirmación
        expresa de quien administra: `confirmar_publica` igual al nombre de la conexión."""
        if not _NOMBRE_CONEXION.fullmatch(nombre or ""):
            raise ConfiguracionInvalida("el nombre de la conexión: minúsculas, cifras, «-» y «_» (≤41)")
        publica = confirmar_publica is not None
        if publica and confirmar_publica != nombre:
            raise ConfiguracionInvalida("para un servidor en Internet, confirme escribiendo el nombre de la conexión")
        c = ConexionDocumental(nombre=nombre, url_webdav=url_webdav, usuario=usuario,
                               credencial_ref=self._ref(nombre), raiz=raiz, timeout_s=timeout_s, publica=publica)
        http_seguro.comprobar_destino(c.url_webdav, local=not publica)
        if buscar_secretos({"url": c.url_webdav, "usuario": c.usuario, "raiz": c.raiz}):
            raise ConfiguracionInvalida("la configuración contiene algo con forma de credencial: guárdela aparte")

        def cambio(d):
            if nombre in d:
                raise ConfiguracionInvalida("ya existe una conexión con ese nombre")
            d[nombre] = {"nombre": c.nombre, "url_webdav": c.url_webdav, "usuario": c.usuario,
                         "credencial_ref": c.credencial_ref, "raiz": c.raiz, "timeout_s": float(c.timeout_s),
                         "publica": c.publica}
        self._cambiar(actor, "alta", nombre, cambio, {"url_webdav": c.url_webdav, "usuario": c.usuario, "raiz": c.raiz,
                                                      "publica": c.publica})
        self.credenciales.borrar(c.credencial_ref)          # restos de una baja interrumpida
        return self.ver(nombre)

    def guardar_credencial(self, actor: str, nombre: str, valor: str) -> dict[str, Any]:
        """Cifrada y ligada a la dirección de la conexión. No se devuelve ni se registra, ni entera ni en parte."""
        validar_credencial(valor)
        f = self._ficha(self._leer(), nombre)
        self._cambiar(actor, "credencial_guardada", nombre, lambda d: self._ficha(d, nombre))
        self.credenciales.guardar(f["credencial_ref"], valor, f["url_webdav"])
        return self.ver(nombre)["credencial"]

    def borrar_credencial(self, actor: str, nombre: str) -> None:
        f = self._ficha(self._leer(), nombre)
        self._cambiar(actor, "credencial_borrada", nombre, lambda d: self._ficha(d, nombre))
        self.credenciales.borrar(f["credencial_ref"])

    def admitir_subidas(self, actor: str, nombre: str, admite: bool) -> dict[str, Any]:
        """Si por esta conexión se pueden añadir documentos a sus bóvedas (`subir`). Apagado mientras no se diga."""
        self._cambiar(actor, "subidas_admitidas" if admite else "subidas_retiradas", nombre,
                      lambda d: self._ficha(d, nombre).update(admite_subidas=admite is True))
        return self.ver(nombre)

    def baja(self, actor: str, nombre: str) -> None:
        """Quita la conexión y su credencial. No toca el servidor, el montaje ni nada de lo ingerido."""
        f = self._ficha(self._leer(), nombre)
        self._cambiar(actor, "baja", nombre, lambda d: d.pop(nombre) if self._ficha(d, nombre) else None)
        self.credenciales.borrar(f["credencial_ref"])

    # ------------------------------------------------------------------ servidor
    def _cliente(self, nombre: str) -> ClienteWebDAV:
        c = self._conexion(self._ficha(self._leer(), nombre))
        return ClienteWebDAV(c, self.credenciales.obtener(c.credencial_ref, c.url_webdav))

    def probar(self, actor: str, nombre: str) -> dict[str, Any]:
        """Lista la raíz una vez (PROPFIND). `ok`, `error` (código, sin la credencial) y cuántas carpetas ve."""
        out: dict[str, Any] = {"ok": False, "error": None, "carpetas": None, "momento": _ahora_iso()}
        try:
            out.update(ok=True, carpetas=len(self._cliente(nombre).carpetas()))
        except CredencialNoDisponible as exc:
            out["error"] = f"sin_credencial: {exc}"
        except ErrorIntegracion as exc:
            out["error"] = f"{exc.codigo}: {exc}"

        def cambio(d):
            self._ficha(d, nombre)["ultima_prueba"] = {k: out[k] for k in ("ok", "error", "momento")}
        self._cambiar(actor, "prueba_de_conexion", nombre, cambio, {"ok": out["ok"], "error": out["error"]})
        return out

    def listar_bovedas(self, nombre: str) -> dict[str, Any]:
        """Las bóvedas que hay en la raíz de la conexión, con el `vault_id` que les dará el lector, y las carpetas
        descartadas con su motivo. Solo lectura."""
        from .lector_bovedas import visible

        bovedas, descartadas = self._bovedas_en(self._cliente(nombre))
        return {"conexion": nombre, "bovedas": [{"vault_id": v, "carpeta": visible(c)} for v, c in bovedas.items()],
                "descartadas": descartadas}

    @staticmethod
    def _bovedas_en(cliente: ClienteWebDAV) -> tuple[dict[str, str], list[dict[str, str]]]:
        """(carpeta de cada bóveda, descartadas)."""
        from .lector_bovedas import excluido, vault_id_de, visible

        vistas: dict[str, list[str]] = {}
        descartadas = []
        for carpeta in cliente.carpetas():
            if excluido(carpeta):
                continue
            v = vault_id_de(carpeta)
            if v is None:
                descartadas.append({"carpeta": visible(carpeta), "motivo": "nombre_de_boveda_invalido"})
            else:
                vistas.setdefault(v, []).append(carpeta)
        bovedas = {}
        for v, cs in sorted(vistas.items()):
            if len(cs) > 1:
                descartadas += [{"carpeta": visible(c), "motivo": "id_de_boveda_repetido"} for c in sorted(cs)]
            else:
                bovedas[v] = cs[0]
        return bovedas, descartadas

    # ------------------------------------------------------------------ subidas
    def admite_subidas(self) -> bool:
        """Si alguna conexión las admite. Sin conectar con nadie: si llega a una bóveda concreta se mira al subir."""
        return any(f.get("admite_subidas") is True for f in self._leer().values())

    def subir(self, actor: str, vault_id: str, nombre: str, fichero: BinaryIO, tamano: int) -> None:
        """Añade un documento a la carpeta de esa bóveda, por la conexión que las admita y la tenga. El lector lo encontrará por el
        montaje, como cualquier otro. En la auditoría, antes de enviarlo y después; sin su nombre, que puede contar algo."""
        nombre = nombre_de_subida(nombre)
        if not 0 < tamano <= MAX_SUBIDA:
            raise SubidaRechazada("está vacío" if tamano <= 0 else "es demasiado grande", codigo="vacio" if tamano <= 0 else "demasiado_grande")
        donde = []
        for n in sorted(n for n, f in self._leer().items() if f.get("admite_subidas") is True):
            try:
                cliente = self._cliente(n)
                carpeta = self._bovedas_en(cliente)[0].get(vault_id)
            except ErrorIntegracion:                           # podría ser esta la suya, o tenerla también: no se elige otra a ciegas
                raise SubidaRechazada("no se ha podido mirar en todas las conexiones que las admiten", codigo="sin_mirar") from None
            if carpeta is not None:
                donde.append((n, cliente, carpeta))
        if not donde:
            raise SubidaRechazada("ninguna conexión que las admita tiene esa bóveda", codigo="sin_conexion")
        if len(donde) > 1:                                     # dos cuentas con una carpeta que se llama igual: no se adivina
            raise SubidaRechazada("la tiene más de una conexión", codigo="varias_conexiones")
        n, cliente, carpeta = donde[0]

        def aun(d):
            if self._ficha(d, n).get("admite_subidas") is not True:
                raise SubidaRechazada("la conexión ha dejado de admitirlas", codigo="sin_conexion")
        self._cambiar(actor, "subida", n, aun, {"vault_id": vault_id, "bytes": tamano})
        resultado = "subida_sin_confirmar"
        try:
            cliente.subir(carpeta, nombre, fichero, tamano)
            resultado = "hecha"
        except ErrorIntegracion as exc:
            resultado = exc.codigo
            raise
        finally:
            # Ya está enviado: si esto no se puede anotar, queda la entrada de antes, sin su final.
            with contextlib.suppress(ErrorIntegracion, OSError):
                self._cambiar(actor, "subida_terminada", n, lambda d: None, {"vault_id": vault_id, "resultado": resultado})
