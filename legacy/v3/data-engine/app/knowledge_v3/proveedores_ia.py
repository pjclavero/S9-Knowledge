# -*- coding: utf-8 -*-
"""Almacen de proveedores de IA, compartido por visor y worker (Encargo D).

QUE CIERRA
----------
Hasta aqui, elegir proveedor o modelo exigia editar `worker.env` por consola
(`S9K_OLLAMA_*`, `S9K_NVIDIA_*`) y cada carril admitia UN proveedor. Este modulo
es la fuente persistida que sustituye a esas variables: la escribe el visor
(pantalla `/admin/proveedores-ia`, solo administracion) y la lee el worker en
CADA trabajo (`knowledge_v3.providers.cadena`). El entorno queda como SIEMBRA:
si el almacen nunca se ha configurado, se siembra una vez desde las variables
de arranque y el despliegue actual sigue funcionando sin tocar nada (D10).

DONDE VIVE
----------
En `review.sqlite3`, el MISMO fichero que ya comparten visor y worker a traves
de `S9K_V3_REVIEW_DATABASE_PATH` (resolucion canonica: `review_paths`). No hay
una segunda ruta que declarar ni una segunda autoridad: las tablas `ia_*` se
crean dentro del almacen que el despliegue ya crea y protege. Con la ruta
DECLARADA nada aqui crea el fichero (`sqlite_uri` solo admite `ro`/`rw`).

CREDENCIALES
------------
* Cifradas en reposo con AES-GCM. La clave sale de una CLAVE MAESTRA que
  crea el instalador (`deploy.sh`, paso 5b) en el almacen de secretos
  (`<config>/secrets/proveedores-ia.key`, politica SECRET) o que el entorno
  declara (`S9K_PROVIDERS_MASTER_KEY` / `S9K_PROVIDERS_MASTER_KEY_FILE`).
  El dato asociado (AAD) es el identificador del proveedor: copiar el cifrado
  de una fila a otra no lo descifra.
* NUNCA se devuelven al visor: la pantalla recibe `pista` (`nvapi-…3f7a`) y si
  hay credencial o no. `descifrar_credencial` solo la llama el transporte, en
  el momento de enviar, y ningun mensaje de error la contiene.

PRIVACIDAD (D11, `PRIVATE_CONTENT_STAYS_LOCAL`)
----------------------------------------------
Las visibilidades que un proveedor REMOTO puede recibir tienen un TOPE EN EL
CODIGO (`VISIBILIDADES_REMOTO_MAX`): `narrator` y `secret` (lo reservado) no
entran nunca, aunque el formulario las marque. No es una casilla: la funcion
`visibilidades_admitidas` recorta lo guardado contra el tope en cada lectura.

Lo que este modulo NO hace: llamar a un modelo con contenido de documentos.
La prueba de conexion consulta el listado de modelos (`/api/tags` en Ollama,
`/models` en los compatibles con OpenAI) y, en los remotos, una peticion
minima con un texto FIJO que no sale de ningun documento.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re
import secrets as _secrets
import sqlite3
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

log = logging.getLogger("knowledge_v3.proveedores_ia")

# ===========================================================================
# Vocabulario
# ===========================================================================

TIPO_OLLAMA = "ollama"
TIPO_OPENAI = "openai_compatible"
TIPO_NVIDIA = "nvidia_nim"
TIPOS = (TIPO_OLLAMA, TIPO_OPENAI, TIPO_NVIDIA)
#: Tipos que corren DENTRO de la infraestructura del operador. Todo lo demas es
#: remoto. Es una regla del codigo, no un campo editable: un compatible con
#: OpenAI puede ser cualquier cosa, y ante la duda es remoto (fail-closed).
TIPOS_LOCALES = frozenset({TIPO_OLLAMA})

ETIQUETA_TIPO = {
    TIPO_OLLAMA: "Ollama (en tu infraestructura)",
    TIPO_OPENAI: "Servicio compatible con OpenAI (remoto)",
    TIPO_NVIDIA: "NVIDIA NIM (remoto)",
}

#: Funciones que se pueden asignar. `capacidad` es el nombre de `V3Capability`
#: (no se importa: este modulo lo importa tambien el visor y no arrastra la
#: capa de proveedores). `en_uso` dice, sin adornos, si HOY algun proceso del
#: producto la consume: una eleccion guardada para una funcion sin carril no
#: debe parecer activa.
FUNCIONES = {
    "extraccion": {"etiqueta": "Extracción semántica de la ingesta",
                   "capacidad": "EXTRACTION", "en_uso": True},
    "revision": {"etiqueta": "Revisión asistida de candidatos",
                 "capacidad": "REVIEW", "en_uso": False},
    # Carril C: la ingesta de imagenes, mapas, dibujos y manuscritos la
    # consume (`pipeline.ingest_cli.resolver_vision`). El proveedor tiene que
    # admitir imagenes (un modelo multimodal); la prueba de conexion solo
    # comprueba que el modelo existe, no manda imagenes.
    "vision": {"etiqueta": "Interpretación de imágenes (visión)",
               "capacidad": "VISION", "en_uso": True},
}

#: Cuando se usa un proveedor dentro de su funcion.
USO_SIEMPRE = "siempre"
USO_ALTERNATIVA = "alternativa"
USO_BAJO_CARGA = "bajo_carga"
USOS = (USO_SIEMPRE, USO_ALTERNATIVA, USO_BAJO_CARGA)
ETIQUETA_USO = {
    USO_SIEMPRE: "Siempre que le toque por orden",
    USO_ALTERNATIVA: "Solo como alternativa si los anteriores fallan",
    USO_BAJO_CARGA: "Solo cuando el servidor local está bajo carga",
}

#: Vocabulario cerrado del writer (`writer.visibility.NIVELES_INICIALES`).
VISIBILIDADES = ("player", "reference", "narrator", "secret")
ETIQUETA_VISIBILIDAD = {
    "player": "Material de jugadores",
    "reference": "Material de referencia",
    "narrator": "Reservado al narrador",
    "secret": "Secreto",
}
#: Lo que NO es reservado. `None` (no declarada) cuenta como reservado: el
#: writer la estampa `secret`.
VISIBILIDADES_PUBLICAS = frozenset({"player", "reference"})
#: TOPE EN EL CODIGO para un remoto. Lo reservado (`narrator`, `secret`) no
#: sale de la infraestructura del operador aunque alguien lo marque.
VISIBILIDADES_REMOTO_MAX = VISIBILIDADES_PUBLICAS

#: Defectos CONSERVADORES de un proveedor. El coordinador los puede ajustar
#: desde la web tras el diagnostico de carga (docs/v3/17).
#:
#: `num_ctx` 16384 (antes 8192) y `tiempo_max_s` 900. El prompt del extractor
#: semantico con la ontologia general completa, el contexto acotado de entidades
#: y los 3072 tokens de respuesta necesita entre 9k y 15k tokens: con 8192 cada
#: peticion de extraccion se ampliaba y la siguiente volvia atras, y Ollama
#: RECARGA el modelo en cada cambio de `num_ctx`. Con 16384 caben todas y no
#: cambia nunca. Memoria (estimada, qwen2.5 7B Q4): ~4,7 GB de pesos, ~0,9 GB de
#: cache KV a 16384 y ~0,5 GB de computo. Si se declara menos, la primera
#: peticion que no cabe sube el contexto y ya no baja
#: (`extraction.ollama_client.contexto_estable`).
OPCIONES_POR_DEFECTO = {
    "num_ctx": 16384,
    "num_thread": None,
    "keep_alive": "30m",
    "concurrencia": 1,
    "tiempo_max_s": 900,
    "reintentos": 1,
    "uso": USO_SIEMPRE,
    "max_kb": None,
    #: Carril C: el modelo acepta imagenes (multimodal). Sin declararlo, el
    #: proveedor no se usa para la funcion `vision`.
    "admite_imagenes": False,
    "visibilidades": list(VISIBILIDADES),
}

#: Umbrales de carga (docs/v3/17 §5, «De la medicion a la politica de desvio»).
#: Son SENALES orientativas, no leyes; se editan en la web. La histeresis es
#: `factor_retorno`: se entra en carga por encima del umbral y se sale solo por
#: debajo de `umbral * factor_retorno` (para la memoria, al reves).
UMBRALES_POR_DEFECTO = {
    "psi_memoria_some_avg60": 10.0,
    "psi_io_some_avg60": 30.0,
    "memoria_disponible_min_mb": 1024,
    "latencia_max_s": 120.0,
    "cola_max": 5,
    "paginas_local_max": 20,
    "paginas_rafaga_min": 60,
    "factor_retorno": 0.7,
    "espera_reservado_s": 120,
    "modelo_frio_con_presion": True,
}

DEFECTO_ENDPOINT_NVIDIA = "https://integrate.api.nvidia.com/v1"
DEFECTO_MODELO_NVIDIA = "meta/llama-3.3-70b-instruct"
DEFECTO_MODELO_OLLAMA = "qwen2.5:7b"

# Claves de `ia_ajustes`.
AJUSTE_CONFIGURADO = "configurado"
AJUSTE_ORIGEN = "origen"
AJUSTE_EXTERNOS = "externos_permitidos"
AJUSTE_UMBRALES = "umbrales"
AJUSTE_ESTADO_CARGA = "estado_carga"

MAX_DECISIONES = 200

ESQUEMA = """
CREATE TABLE IF NOT EXISTS ia_proveedores (
  proveedor_id TEXT PRIMARY KEY,
  nombre TEXT NOT NULL UNIQUE,
  tipo TEXT NOT NULL,
  endpoint TEXT NOT NULL,
  modelo TEXT NOT NULL,
  activo INTEGER NOT NULL DEFAULT 1,
  saturado INTEGER NOT NULL DEFAULT 0,
  credencial_cifrada TEXT,
  credencial_pista TEXT,
  opciones_json TEXT NOT NULL,
  creado_en TEXT NOT NULL,
  actualizado_en TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ia_funciones (
  funcion TEXT NOT NULL,
  proveedor_id TEXT NOT NULL,
  orden INTEGER NOT NULL,
  modelo TEXT,
  PRIMARY KEY (funcion, proveedor_id)
);
CREATE TABLE IF NOT EXISTS ia_ajustes (
  clave TEXT PRIMARY KEY,
  valor TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ia_decisiones (
  decision_seq INTEGER PRIMARY KEY AUTOINCREMENT,
  momento TEXT NOT NULL,
  trabajo TEXT,
  funcion TEXT NOT NULL,
  proveedor TEXT,
  motivo TEXT NOT NULL,
  reservado INTEGER NOT NULL
);
"""

# ===========================================================================
# Errores
# ===========================================================================


class ErrorDeProveedores(RuntimeError):
    """Error expresado para una persona. `codigo` estable; sin secretos ni rutas."""

    codigo = "IA_PROVEEDORES_ERROR"

    def __init__(self, mensaje: str, codigo: Optional[str] = None):
        super().__init__(mensaje)
        self.mensaje = mensaje
        if codigo:
            self.codigo = codigo


class ClaveMaestraAusente(ErrorDeProveedores):
    codigo = "IA_CLAVE_MAESTRA_AUSENTE"


class AlmacenNoDisponible(ErrorDeProveedores):
    codigo = "IA_ALMACEN_NO_DISPONIBLE"


class DatoInvalido(ErrorDeProveedores):
    codigo = "IA_DATO_INVALIDO"


# ===========================================================================
# Clave maestra y cifrado
# ===========================================================================

ENV_CLAVE_MAESTRA = "S9K_PROVIDERS_MASTER_KEY"
ENV_FICHERO_CLAVE = "S9K_PROVIDERS_MASTER_KEY_FILE"
#: Donde la deja el instalador oficial (politica SECRET: root:grupo 0640). No
#: es un secreto ni una direccion de la instalacion: es la ruta canonica del
#: almacen de secretos de `deploy/README.md`.
RUTA_CLAVE_POR_DEFECTO = "/etc/s9-knowledge/secrets/proveedores-ia.key"
LONGITUD_MINIMA_CLAVE = 32
_PREFIJO_CIFRADO = "v1."


def _material_de_clave(env: Optional[dict] = None) -> bytes:
    entorno = os.environ if env is None else env
    crudo = str(entorno.get(ENV_CLAVE_MAESTRA) or "").strip()
    if not crudo:
        ruta = str(entorno.get(ENV_FICHERO_CLAVE) or "").strip() or RUTA_CLAVE_POR_DEFECTO
        try:
            crudo = Path(ruta).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            raise ClaveMaestraAusente(
                "No hay clave maestra para cifrar credenciales: el instalador la "
                "crea en el almacén de secretos. Sin ella se pueden usar "
                "proveedores sin credencial (Ollama), pero no guardar claves."
            ) from None
    if len(crudo) < LONGITUD_MINIMA_CLAVE:
        raise ClaveMaestraAusente(
            "La clave maestra de credenciales es demasiado corta: el instalador "
            "la genera con 64 caracteres aleatorios.")
    from cryptography.hazmat.primitives import hashes  # noqa: PLC0415
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF  # noqa: PLC0415

    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"s9k-proveedores-ia",
                info=b"credenciales/v1").derive(crudo.encode("utf-8"))


def hay_clave_maestra(env: Optional[dict] = None) -> bool:
    try:
        _material_de_clave(env)
        return True
    except ClaveMaestraAusente:
        return False


def cifrar(texto: str, asociado: str, *, env: Optional[dict] = None) -> str:
    """AES-GCM con nonce aleatorio; `asociado` (el id del proveedor) va de AAD."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: PLC0415

    nonce = _secrets.token_bytes(12)
    cifrado = AESGCM(_material_de_clave(env)).encrypt(
        nonce, texto.encode("utf-8"), asociado.encode("utf-8"))
    return _PREFIJO_CIFRADO + base64.urlsafe_b64encode(nonce + cifrado).decode("ascii")


def descifrar(token: str, asociado: str, *, env: Optional[dict] = None) -> str:
    from cryptography.exceptions import InvalidTag  # noqa: PLC0415
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: PLC0415

    if not token or not token.startswith(_PREFIJO_CIFRADO):
        raise ErrorDeProveedores("La credencial guardada no tiene un formato reconocible.",
                                 "IA_CREDENCIAL_ILEGIBLE")
    try:
        crudo = base64.urlsafe_b64decode(token[len(_PREFIJO_CIFRADO):].encode("ascii"))
        claro = AESGCM(_material_de_clave(env)).decrypt(
            crudo[:12], crudo[12:], asociado.encode("utf-8"))
    except (InvalidTag, ValueError):
        # Texto propio y `from None`: ni el cifrado ni la clave viajan en la traza.
        raise ErrorDeProveedores(
            "La credencial guardada no se puede descifrar con la clave maestra "
            "actual. Vuelve a introducirla en la pantalla de proveedores.",
            "IA_CREDENCIAL_ILEGIBLE") from None
    return claro.decode("utf-8")


def enmascarar(credencial: str) -> str:
    """`nvapi-…3f7a`: el prefijo declarativo y los cuatro ultimos, nada mas."""
    texto = (credencial or "").strip()
    if len(texto) < 12:
        return "••••"
    prefijo = ""
    guion = texto.find("-")
    if 0 < guion <= 7:
        prefijo = texto[:guion + 1]
    return f"{prefijo}…{texto[-4:]}"


# ===========================================================================
# Modelo
# ===========================================================================


@dataclass(frozen=True)
class Proveedor:
    proveedor_id: str
    nombre: str
    tipo: str
    endpoint: str
    modelo: str
    activo: bool = True
    saturado: bool = False
    pista: Optional[str] = None
    opciones: dict = field(default_factory=dict)
    actualizado_en: str = ""
    #: Cifrado en reposo. `repr=False`: un `log.info("%r", proveedor)` no lo
    #: escribe (aunque el cifrado no sea el secreto, no tiene por que viajar).
    credencial_cifrada: Optional[str] = field(default=None, repr=False)
    #: Solo para la configuracion EN MEMORIA de arranque (almacen inutilizable):
    #: el NOMBRE de la variable que trae la credencial, nunca su valor.
    credencial_de_entorno: Optional[str] = field(default=None, repr=False)

    @property
    def remoto(self) -> bool:
        return self.tipo not in TIPOS_LOCALES

    @property
    def tiene_credencial(self) -> bool:
        return bool(self.credencial_cifrada or self.credencial_de_entorno)

    def opcion(self, nombre: str) -> Any:
        valor = self.opciones.get(nombre, OPCIONES_POR_DEFECTO.get(nombre))
        return valor

    @property
    def uso(self) -> str:
        valor = self.opcion("uso")
        return valor if valor in USOS else USO_SIEMPRE

    def visibilidades_admitidas(self) -> frozenset:
        """Lo guardado, RECORTADO contra el tope del codigo si es remoto."""
        guardadas = self.opcion("visibilidades")
        if not isinstance(guardadas, (list, tuple)):
            guardadas = list(VISIBILIDADES)
        admitidas = frozenset(v for v in guardadas if v in VISIBILIDADES)
        if self.remoto:
            admitidas = admitidas & VISIBILIDADES_REMOTO_MAX
        return admitidas


@dataclass(frozen=True)
class Asignacion:
    funcion: str
    proveedor_id: str
    orden: int
    modelo: Optional[str] = None


@dataclass(frozen=True)
class ConfiguracionIA:
    """Instantanea inmutable que consume el resolver. Sin credenciales en claro."""

    proveedores: tuple = ()
    asignaciones: tuple = ()
    externos_permitidos: bool = False
    umbrales: dict = field(default_factory=lambda: dict(UMBRALES_POR_DEFECTO))
    #: `almacen` (configurado por web o sembrado), `entorno` (en memoria, el
    #: almacen no se pudo usar) o `vacia`.
    origen: str = "vacia"
    estado_carga: dict = field(default_factory=dict)

    @property
    def configurada(self) -> bool:
        return bool(self.proveedores)

    def proveedor(self, proveedor_id: str) -> Optional[Proveedor]:
        for p in self.proveedores:
            if p.proveedor_id == proveedor_id:
                return p
        return None

    def de_funcion(self, funcion: str) -> list:
        """`[(Proveedor, modelo_efectivo)]` en el orden declarado (estable)."""
        filas = sorted((a for a in self.asignaciones if a.funcion == funcion),
                       key=lambda a: (a.orden, a.proveedor_id))
        salida = []
        for a in filas:
            p = self.proveedor(a.proveedor_id)
            if p is not None:
                salida.append((p, a.modelo or p.modelo))
        return salida

    def umbral(self, nombre: str) -> Any:
        return self.umbrales.get(nombre, UMBRALES_POR_DEFECTO.get(nombre))


def descifrar_credencial(proveedor: Proveedor, *, env: Optional[dict] = None) -> str:
    """La credencial EN CLARO, por demanda. Solo la llama el transporte."""
    if proveedor.credencial_cifrada:
        return descifrar(proveedor.credencial_cifrada, proveedor.proveedor_id, env=env)
    if proveedor.credencial_de_entorno:
        entorno = os.environ if env is None else env
        valor = str(entorno.get(proveedor.credencial_de_entorno) or "").strip()
        if valor:
            return valor
    raise ErrorDeProveedores("Este proveedor no tiene credencial guardada.",
                             "IA_SIN_CREDENCIAL")


# ===========================================================================
# Validacion de lo que llega del formulario
# ===========================================================================

_NOMBRE_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,60}$")
_MODELO_RE = re.compile(r"^[A-Za-z0-9._:/@+\-]{1,200}$")
_KEEP_ALIVE_RE = re.compile(r"^(-1|0|[0-9]{1,6}(s|m|h)?)$")


def _entero(valor: Any, nombre: str, minimo: int, maximo: int,
            opcional: bool = False) -> Optional[int]:
    if valor in (None, ""):
        if opcional:
            return None
        raise DatoInvalido(f"Falta el valor de «{nombre}».")
    try:
        numero = int(str(valor).strip())
    except ValueError:
        raise DatoInvalido(f"«{nombre}» tiene que ser un número entero.") from None
    if not minimo <= numero <= maximo:
        raise DatoInvalido(f"«{nombre}» tiene que estar entre {minimo} y {maximo}.")
    return numero


def _real(valor: Any, nombre: str, minimo: float, maximo: float) -> float:
    try:
        numero = float(str(valor).strip().replace(",", "."))
    except ValueError:
        raise DatoInvalido(f"«{nombre}» tiene que ser un número.") from None
    if not minimo <= numero <= maximo:
        raise DatoInvalido(f"«{nombre}» tiene que estar entre {minimo:g} y {maximo:g}.")
    return numero


def validar_endpoint(crudo: str) -> str:
    from urllib.parse import urlsplit  # noqa: PLC0415

    texto = (crudo or "").strip().rstrip("/")
    partes = urlsplit(texto)
    if partes.scheme not in ("http", "https") or not partes.hostname:
        raise DatoInvalido("La dirección tiene que empezar por http:// o https:// "
                           "y nombrar un servidor.")
    if partes.username or partes.password:
        raise DatoInvalido("La dirección no puede llevar usuario ni contraseña: la "
                           "credencial va en su campo, cifrada.")
    if partes.query or partes.fragment:
        raise DatoInvalido("La dirección no puede llevar parámetros (?…) ni #.")
    if any(ord(c) < 33 for c in texto):
        raise DatoInvalido("La dirección no puede llevar espacios ni caracteres de control.")
    return texto


def validar_opciones(datos: dict, *, remoto: bool) -> dict:
    """Opciones de un proveedor desde el formulario. Fail-closed."""
    opciones = {
        "num_ctx": _entero(datos.get("num_ctx", OPCIONES_POR_DEFECTO["num_ctx"]),
                           "contexto (num_ctx)", 256, 262144),
        "num_thread": _entero(datos.get("num_thread"), "hilos (num_thread)", 1, 256,
                              opcional=True),
        "concurrencia": _entero(datos.get("concurrencia", 1), "concurrencia máxima", 1, 16),
        "tiempo_max_s": _entero(datos.get("tiempo_max_s", OPCIONES_POR_DEFECTO["tiempo_max_s"]),
                                "tiempo máximo por llamada",
                                5, 1800),
        "reintentos": _entero(datos.get("reintentos", 1), "reintentos", 0, 5),
        "max_kb": _entero(datos.get("max_kb"), "tamaño máximo del trabajo (KB)", 1,
                          10_000_000, opcional=True),
    }
    keep = str(datos.get("keep_alive", OPCIONES_POR_DEFECTO["keep_alive"]) or "").strip()
    if not _KEEP_ALIVE_RE.match(keep):
        raise DatoInvalido("«Mantener cargado» admite 30m, 2h, 600s, 0 o -1.")
    opciones["keep_alive"] = keep
    uso = str(datos.get("uso") or USO_SIEMPRE)
    if uso not in USOS:
        raise DatoInvalido("Cuándo se usa: valor desconocido.")
    opciones["uso"] = uso
    marcadas = datos.get("visibilidades")
    if marcadas is None:
        marcadas = list(VISIBILIDADES_REMOTO_MAX if remoto else VISIBILIDADES)
    elegidas = [v for v in VISIBILIDADES if v in set(marcadas)]
    if remoto:
        # TOPE: lo reservado no se guarda para un remoto aunque llegue marcado.
        elegidas = [v for v in elegidas if v in VISIBILIDADES_REMOTO_MAX]
    opciones["visibilidades"] = elegidas
    opciones["admite_imagenes"] = _booleano(datos.get("admite_imagenes"),
                                            "«Admite imágenes»")
    return opciones


#: Valores de formulario admitidos para una casilla (ademas de `bool`).
_VERDADEROS = frozenset({"true", "1", "on", "si", "sí", "yes"})
_FALSOS = frozenset({"false", "0", "off", "no", ""})


def _booleano(valor: Any, nombre: str) -> bool:
    """Casilla del formulario. Ausente = `False`; algo que no es un si/no, error.

    `admite_imagenes` (carril C): solo un proveedor que lo declara recibe la
    funcion `vision`. Un valor raro no se interpreta como «si».
    """
    if valor is None:
        return False
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, int) and valor in (0, 1):
        return bool(valor)
    if isinstance(valor, str) and valor.strip().lower() in _VERDADEROS | _FALSOS:
        return valor.strip().lower() in _VERDADEROS
    raise DatoInvalido(f"{nombre}: se esperaba sí o no.")


def validar_umbrales(datos: dict) -> dict:
    u = dict(UMBRALES_POR_DEFECTO)
    u["psi_memoria_some_avg60"] = _real(datos.get("psi_memoria_some_avg60",
                                              u["psi_memoria_some_avg60"]),
                                        "presión de memoria (%)", 0.1, 100)
    u["psi_io_some_avg60"] = _real(datos.get("psi_io_some_avg60", u["psi_io_some_avg60"]),
                                   "presión de disco (%)", 0.1, 100)
    u["memoria_disponible_min_mb"] = _entero(
        datos.get("memoria_disponible_min_mb", u["memoria_disponible_min_mb"]),
        "memoria libre mínima (MB)", 0, 1_048_576)
    u["latencia_max_s"] = _real(datos.get("latencia_max_s", u["latencia_max_s"]),
                                "latencia máxima (s)", 1, 3600)
    u["cola_max"] = _entero(datos.get("cola_max", u["cola_max"]),
                            "trabajos en cola", 1, 100_000)
    u["paginas_local_max"] = _entero(datos.get("paginas_local_max", u["paginas_local_max"]),
                                     "páginas que caben en local", 1, 1_000_000)
    u["paginas_rafaga_min"] = _entero(datos.get("paginas_rafaga_min",
                                                u["paginas_rafaga_min"]),
                                      "páginas para derivar todo", 1, 1_000_000)
    u["factor_retorno"] = _real(datos.get("factor_retorno", u["factor_retorno"]),
                                "factor de retorno", 0.1, 0.95)
    u["espera_reservado_s"] = _entero(datos.get("espera_reservado_s",
                                                u["espera_reservado_s"]),
                                      "espera del contenido reservado (s)", 0, 3600)
    u["modelo_frio_con_presion"] = str(datos.get("modelo_frio_con_presion",
                                                 "1")).strip().lower() in ("1", "true", "si", "on")
    if u["paginas_rafaga_min"] < u["paginas_local_max"]:
        raise DatoInvalido("Las páginas para derivar todo no pueden ser menos que las "
                           "que caben en local.")
    return u


# ===========================================================================
# El almacen
# ===========================================================================


def _ahora() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _review_paths():
    from knowledge_v3 import review_paths  # noqa: PLC0415

    return review_paths


class AlmacenProveedores:
    """Tablas `ia_*` dentro de `review.sqlite3`. Ver la cabecera del modulo."""

    def __init__(self, ruta: Optional[Path] = None, *, declarada: Optional[bool] = None):
        if ruta is None:
            paths = _review_paths()
            try:
                ref = paths.resolve_review_db()
            except paths.ReviewDbConfigError as exc:
                log.error("almacen de proveedores mal declarado: %s", exc)
                raise AlmacenNoDisponible(
                    "El almacén de configuración no está bien declarado en este "
                    "despliegue. Avisa a quien administra el servicio.") from None
            self.ruta, self.declarada = Path(ref.path), bool(ref.declarada)
        else:
            self.ruta = Path(ruta)
            self.declarada = True if declarada is None else bool(declarada)

    # -- conexion -----------------------------------------------------------
    @contextmanager
    def _conexion(self, escritura: bool) -> Iterator[Optional[sqlite3.Connection]]:
        if not self.ruta.exists():
            if self.declarada or not escritura:
                if escritura:
                    raise AlmacenNoDisponible(
                        "El almacén de configuración no existe: lo crea el instalador.")
                yield None
                return
            self.ruta.parent.mkdir(parents=True, exist_ok=True)
        try:
            if self.declarada:
                uri = _review_paths().sqlite_uri(self.ruta, "rw" if escritura else "ro")
                conn = sqlite3.connect(uri, uri=True, timeout=10)
            else:
                conn = sqlite3.connect(str(self.ruta), timeout=10)
        except sqlite3.Error:
            raise AlmacenNoDisponible("No se puede abrir el almacén de configuración.") from None
        try:
            if escritura:
                conn.executescript(ESQUEMA)
            yield conn
            if escritura:
                conn.commit()
        except sqlite3.Error as exc:
            conn.rollback()
            texto = str(exc).lower()
            if "readonly" in texto or "permission" in texto or "unable to open" in texto:
                raise AlmacenNoDisponible(
                    "Sin permisos de escritura sobre el almacén de configuración.") from None
            raise AlmacenNoDisponible(
                "El almacén de configuración no responde como se esperaba.") from None
        finally:
            conn.close()

    @staticmethod
    def _tiene_tablas(conn: sqlite3.Connection) -> bool:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ia_proveedores'"
        ).fetchone() is not None

    # -- lectura ------------------------------------------------------------
    def leer(self) -> ConfiguracionIA:
        """Lectura SIN escribir nada (un GET del visor no crea tablas)."""
        with self._conexion(False) as conn:
            if conn is None or not self._tiene_tablas(conn):
                return ConfiguracionIA()
            ajustes = dict(conn.execute("SELECT clave, valor FROM ia_ajustes"))
            proveedores = tuple(
                _fila_a_proveedor(f) for f in conn.execute(
                    "SELECT proveedor_id, nombre, tipo, endpoint, modelo, activo, saturado,"
                    " credencial_cifrada, credencial_pista, opciones_json, actualizado_en"
                    " FROM ia_proveedores ORDER BY nombre"))
            asignaciones = tuple(
                Asignacion(f[0], f[1], int(f[2]), f[3] or None) for f in conn.execute(
                    "SELECT funcion, proveedor_id, orden, modelo FROM ia_funciones"))
        umbrales = dict(UMBRALES_POR_DEFECTO)
        umbrales.update(_json(ajustes.get(AJUSTE_UMBRALES), {}))
        return ConfiguracionIA(
            proveedores=proveedores,
            asignaciones=asignaciones,
            externos_permitidos=ajustes.get(AJUSTE_EXTERNOS) == "1",
            umbrales=umbrales,
            origen="almacen" if (proveedores or ajustes.get(AJUSTE_CONFIGURADO)) else "vacia",
            estado_carga=_json(ajustes.get(AJUSTE_ESTADO_CARGA), {}),
        )

    def configurado(self) -> bool:
        with self._conexion(False) as conn:
            if conn is None or not self._tiene_tablas(conn):
                return False
            return conn.execute("SELECT 1 FROM ia_ajustes WHERE clave=?",
                                (AJUSTE_CONFIGURADO,)).fetchone() is not None

    def decisiones(self, limite: int = 30) -> list:
        with self._conexion(False) as conn:
            if conn is None or not self._tiene_tablas(conn):
                return []
            return [
                {"momento": f[0], "trabajo": f[1], "funcion": f[2], "proveedor": f[3],
                 "motivo": f[4], "reservado": bool(f[5])}
                for f in conn.execute(
                    "SELECT momento, trabajo, funcion, proveedor, motivo, reservado"
                    " FROM ia_decisiones ORDER BY decision_seq DESC LIMIT ?", (int(limite),))
            ]

    # -- escritura ----------------------------------------------------------
    def _marcar_configurado(self, conn: sqlite3.Connection, origen: str) -> None:
        conn.execute("INSERT OR REPLACE INTO ia_ajustes(clave, valor) VALUES (?, '1')",
                     (AJUSTE_CONFIGURADO,))
        conn.execute("INSERT OR IGNORE INTO ia_ajustes(clave, valor) VALUES (?, ?)",
                     (AJUSTE_ORIGEN, origen))

    def guardar_proveedor(self, datos: dict, *, credencial: Optional[str] = None,
                          borrar_credencial: bool = False,
                          proveedor_id: Optional[str] = None,
                          env: Optional[dict] = None) -> str:
        """Alta (sin `proveedor_id`) o edicion. Devuelve el id."""
        nombre = str(datos.get("nombre") or "").strip()
        if not _NOMBRE_RE.match(nombre):
            raise DatoInvalido("El nombre es obligatorio (hasta 60 caracteres).")
        tipo = str(datos.get("tipo") or "")
        if tipo not in TIPOS:
            raise DatoInvalido("Tipo de proveedor desconocido.")
        endpoint = validar_endpoint(str(datos.get("endpoint") or ""))
        modelo = str(datos.get("modelo") or "").strip()
        if not _MODELO_RE.match(modelo):
            raise DatoInvalido("El modelo es obligatorio y solo admite letras, números "
                               "y . _ : / @ + -")
        remoto = tipo not in TIPOS_LOCALES
        opciones = validar_opciones(datos, remoto=remoto)
        activo = 1 if str(datos.get("activo", "1")) in ("1", "true", "on", "si") else 0
        nuevo = proveedor_id is None
        pid = proveedor_id or "prov-" + uuid.uuid4().hex[:12]
        cifrada = pista = None
        if credencial is not None and credencial.strip():
            texto = credencial.strip()
            if any(ord(c) < 33 for c in texto):
                raise DatoInvalido("La credencial no puede llevar espacios ni saltos de línea.")
            cifrada = cifrar(texto, pid, env=env)
            pista = enmascarar(texto)
        ahora = _ahora()
        with self._conexion(True) as conn:
            if nuevo:
                try:
                    conn.execute(
                        "INSERT INTO ia_proveedores(proveedor_id, nombre, tipo, endpoint, modelo,"
                        " activo, saturado, credencial_cifrada, credencial_pista, opciones_json,"
                        " creado_en, actualizado_en) VALUES (?,?,?,?,?,?,0,?,?,?,?,?)",
                        (pid, nombre, tipo, endpoint, modelo, activo, cifrada, pista,
                         json.dumps(opciones, sort_keys=True), ahora, ahora))
                except sqlite3.IntegrityError:
                    raise DatoInvalido("Ya hay un proveedor con ese nombre.") from None
            else:
                fila = conn.execute("SELECT tipo FROM ia_proveedores WHERE proveedor_id=?",
                                    (pid,)).fetchone()
                if fila is None:
                    raise DatoInvalido("Ese proveedor ya no existe.")
                try:
                    conn.execute(
                        "UPDATE ia_proveedores SET nombre=?, tipo=?, endpoint=?, modelo=?,"
                        " activo=?, opciones_json=?, actualizado_en=? WHERE proveedor_id=?",
                        (nombre, tipo, endpoint, modelo, activo,
                         json.dumps(opciones, sort_keys=True), ahora, pid))
                except sqlite3.IntegrityError:
                    raise DatoInvalido("Ya hay un proveedor con ese nombre.") from None
                if cifrada is not None:
                    conn.execute("UPDATE ia_proveedores SET credencial_cifrada=?,"
                                 " credencial_pista=? WHERE proveedor_id=?",
                                 (cifrada, pista, pid))
                elif borrar_credencial or fila[0] != tipo and tipo in TIPOS_LOCALES:
                    conn.execute("UPDATE ia_proveedores SET credencial_cifrada=NULL,"
                                 " credencial_pista=NULL WHERE proveedor_id=?", (pid,))
            self._marcar_configurado(conn, "web")
        return pid

    def activar(self, proveedor_id: str, activo: bool) -> None:
        self._actualizar(proveedor_id, "activo", 1 if activo else 0)

    def marcar_saturado(self, proveedor_id: str, saturado: bool) -> None:
        self._actualizar(proveedor_id, "saturado", 1 if saturado else 0)

    def _actualizar(self, proveedor_id: str, columna: str, valor: int) -> None:
        assert columna in ("activo", "saturado")
        with self._conexion(True) as conn:
            cur = conn.execute(
                f"UPDATE ia_proveedores SET {columna}=?, actualizado_en=? WHERE proveedor_id=?",
                (valor, _ahora(), proveedor_id))
            if cur.rowcount != 1:
                raise DatoInvalido("Ese proveedor ya no existe.")
            self._marcar_configurado(conn, "web")

    def borrar_proveedor(self, proveedor_id: str) -> None:
        with self._conexion(True) as conn:
            conn.execute("DELETE FROM ia_funciones WHERE proveedor_id=?", (proveedor_id,))
            cur = conn.execute("DELETE FROM ia_proveedores WHERE proveedor_id=?",
                               (proveedor_id,))
            if cur.rowcount != 1:
                raise DatoInvalido("Ese proveedor ya no existe.")
            self._marcar_configurado(conn, "web")

    def asignar_funcion(self, funcion: str, elegidos: list) -> None:
        """`elegidos = [(proveedor_id, modelo_o_None)]` en orden de preferencia."""
        if funcion not in FUNCIONES:
            raise DatoInvalido("Función desconocida.")
        vistos = set()
        with self._conexion(True) as conn:
            existentes = {f[0] for f in conn.execute("SELECT proveedor_id FROM ia_proveedores")}
            conn.execute("DELETE FROM ia_funciones WHERE funcion=?", (funcion,))
            for orden, (pid, modelo) in enumerate(elegidos):
                if pid in vistos:
                    continue
                if pid not in existentes:
                    raise DatoInvalido("Uno de los proveedores elegidos ya no existe.")
                modelo = (modelo or "").strip() or None
                if modelo is not None and not _MODELO_RE.match(modelo):
                    raise DatoInvalido("El modelo de la función no es válido.")
                vistos.add(pid)
                conn.execute("INSERT INTO ia_funciones(funcion, proveedor_id, orden, modelo)"
                             " VALUES (?,?,?,?)", (funcion, pid, orden, modelo))
            self._marcar_configurado(conn, "web")

    def mover(self, funcion: str, proveedor_id: str, delta: int) -> None:
        cfg = self.leer()
        filas = [(p.proveedor_id, m if m != p.modelo else None)
                 for p, m in cfg.de_funcion(funcion)]
        ids = [f[0] for f in filas]
        if proveedor_id not in ids:
            raise DatoInvalido("Ese proveedor no está en esa función.")
        i = ids.index(proveedor_id)
        j = max(0, min(len(filas) - 1, i + (1 if delta > 0 else -1)))
        filas[i], filas[j] = filas[j], filas[i]
        self.asignar_funcion(funcion, filas)

    def fijar_politica(self, externos_permitidos: bool, umbrales: Optional[dict] = None) -> None:
        with self._conexion(True) as conn:
            conn.execute("INSERT OR REPLACE INTO ia_ajustes(clave, valor) VALUES (?, ?)",
                         (AJUSTE_EXTERNOS, "1" if externos_permitidos else "0"))
            if umbrales is not None:
                conn.execute("INSERT OR REPLACE INTO ia_ajustes(clave, valor) VALUES (?, ?)",
                             (AJUSTE_UMBRALES, json.dumps(umbrales, sort_keys=True)))
            self._marcar_configurado(conn, "web")

    def guardar_estado_carga(self, estado: dict) -> None:
        with self._conexion(True) as conn:
            conn.execute("INSERT OR REPLACE INTO ia_ajustes(clave, valor) VALUES (?, ?)",
                         (AJUSTE_ESTADO_CARGA, json.dumps(estado, sort_keys=True)))

    def registrar_decisiones(self, trabajo: Optional[str], filas: list) -> None:
        """Cada decision de enrutado: funcion, proveedor (nombre), motivo, reservado."""
        if not filas:
            return
        momento = _ahora()
        with self._conexion(True) as conn:
            for f in filas:
                conn.execute(
                    "INSERT INTO ia_decisiones(momento, trabajo, funcion, proveedor, motivo,"
                    " reservado) VALUES (?,?,?,?,?,?)",
                    (momento, trabajo, f.get("funcion") or "extraccion", f.get("proveedor"),
                     str(f.get("motivo") or ""), 1 if f.get("reservado") else 0))
            conn.execute(
                "DELETE FROM ia_decisiones WHERE decision_seq NOT IN (SELECT decision_seq"
                " FROM ia_decisiones ORDER BY decision_seq DESC LIMIT ?)", (MAX_DECISIONES,))

    # -- siembra (D10) ------------------------------------------------------
    def sembrar_si_vacio(self, env: Optional[dict] = None) -> bool:
        """Siembra UNA vez desde el entorno de arranque. Despues manda la web."""
        entorno = os.environ if env is None else env
        semilla = semilla_de_entorno(entorno)
        if not semilla["proveedores"]:
            return False
        with self._conexion(True) as conn:
            if conn.execute("SELECT 1 FROM ia_ajustes WHERE clave=?",
                            (AJUSTE_CONFIGURADO,)).fetchone() is not None:
                return False
            ahora = _ahora()
            for p in semilla["proveedores"]:
                cifrada = pista = None
                if p.get("credencial_env"):
                    valor = str(entorno.get(p["credencial_env"]) or "").strip()
                    if valor:
                        try:
                            cifrada = cifrar(valor, p["proveedor_id"], env=entorno)
                            pista = enmascarar(valor)
                        except ClaveMaestraAusente:
                            log.warning("siembra: sin clave maestra; el proveedor %s queda "
                                        "sin credencial hasta introducirla en la web",
                                        p["nombre"])
                conn.execute(
                    "INSERT OR IGNORE INTO ia_proveedores(proveedor_id, nombre, tipo, endpoint,"
                    " modelo, activo, saturado, credencial_cifrada, credencial_pista,"
                    " opciones_json, creado_en, actualizado_en) VALUES (?,?,?,?,?,?,0,?,?,?,?,?)",
                    (p["proveedor_id"], p["nombre"], p["tipo"], p["endpoint"], p["modelo"],
                     1 if p["activo"] else 0, cifrada, pista,
                     json.dumps(p["opciones"], sort_keys=True), ahora, ahora))
            for funcion, ids in semilla["funciones"].items():
                for orden, pid in enumerate(ids):
                    conn.execute("INSERT OR IGNORE INTO ia_funciones(funcion, proveedor_id,"
                                 " orden, modelo) VALUES (?,?,?,NULL)", (funcion, pid, orden))
            conn.execute("INSERT OR REPLACE INTO ia_ajustes(clave, valor) VALUES (?, ?)",
                         (AJUSTE_EXTERNOS, "1" if semilla["externos_permitidos"] else "0"))
            self._marcar_configurado(conn, "entorno")
        log.info("proveedores de IA sembrados desde la configuracion de arranque (%d)",
                 len(semilla["proveedores"]))
        return True


def _json(texto: Optional[str], defecto):
    if not texto:
        return defecto
    try:
        valor = json.loads(texto)
    except (TypeError, ValueError):
        return defecto
    return valor if isinstance(valor, type(defecto)) else defecto


def _fila_a_proveedor(f) -> Proveedor:
    return Proveedor(
        proveedor_id=f[0], nombre=f[1], tipo=f[2], endpoint=f[3], modelo=f[4],
        activo=bool(f[5]), saturado=bool(f[6]), credencial_cifrada=f[7] or None,
        pista=f[8] or None, opciones=_json(f[9], {}), actualizado_en=f[10] or "",
    )


# ===========================================================================
# Siembra desde el entorno (D10)
# ===========================================================================

ID_SEMILLA_OLLAMA = "prov-arranque-ollama"
ID_SEMILLA_NVIDIA = "prov-arranque-nvidia"


def _num(crudo: Any, defecto, tipo):
    try:
        return tipo(crudo) if crudo not in (None, "") else defecto
    except (TypeError, ValueError):
        return defecto


def semilla_de_entorno(entorno: dict) -> dict:
    """Lo que dicen hoy `S9K_OLLAMA_*` y `S9K_NVIDIA_*`, como proveedores."""
    proveedores, orden = [], []
    url = str(entorno.get("S9K_OLLAMA_URL") or "").strip().rstrip("/")
    if url:
        opciones = dict(OPCIONES_POR_DEFECTO)
        opciones["tiempo_max_s"] = int(_num(entorno.get("S9K_OLLAMA_TIMEOUT"),
                                            float(OPCIONES_POR_DEFECTO["tiempo_max_s"]), float))
        opciones["reintentos"] = _num(entorno.get("S9K_OLLAMA_RETRIES"), 1, int)
        proveedores.append({
            "proveedor_id": ID_SEMILLA_OLLAMA, "nombre": "Ollama (configuración de arranque)",
            "tipo": TIPO_OLLAMA, "endpoint": url,
            "modelo": str(entorno.get("S9K_OLLAMA_MODEL") or DEFECTO_MODELO_OLLAMA).strip(),
            "activo": True, "opciones": opciones, "credencial_env": None,
        })
        orden.append(ID_SEMILLA_OLLAMA)
    if str(entorno.get("S9K_NVIDIA_API_KEY") or "").strip():
        opciones = dict(OPCIONES_POR_DEFECTO)
        opciones["visibilidades"] = sorted(VISIBILIDADES_REMOTO_MAX)
        opciones["uso"] = USO_ALTERNATIVA
        opciones["tiempo_max_s"] = _num(entorno.get("S9K_NVIDIA_TIMEOUT_SECONDS"), 180, int)
        proveedores.append({
            "proveedor_id": ID_SEMILLA_NVIDIA, "nombre": "NVIDIA (configuración de arranque)",
            "tipo": TIPO_NVIDIA,
            "endpoint": str(entorno.get("S9K_NVIDIA_BASE_URL")
                            or DEFECTO_ENDPOINT_NVIDIA).strip().rstrip("/"),
            "modelo": DEFECTO_MODELO_NVIDIA,
            "activo": str(entorno.get("S9K_NVIDIA_ENABLED") or "").strip().lower() == "true",
            "opciones": opciones, "credencial_env": "S9K_NVIDIA_API_KEY",
        })
        orden.append(ID_SEMILLA_NVIDIA)
    return {
        "proveedores": proveedores,
        "funciones": {"extraccion": list(orden), "revision": list(orden)} if orden else {},
        "externos_permitidos": str(entorno.get("S9K_V3_EXTERNAL_ENABLED") or "")
        .strip().lower() == "true",
    }


def configuracion_de_entorno(entorno: dict) -> ConfiguracionIA:
    """La semilla EN MEMORIA, para cuando el almacen no se puede usar."""
    semilla = semilla_de_entorno(entorno)
    proveedores = tuple(
        Proveedor(proveedor_id=p["proveedor_id"], nombre=p["nombre"], tipo=p["tipo"],
                  endpoint=p["endpoint"], modelo=p["modelo"], activo=p["activo"],
                  opciones=p["opciones"], credencial_de_entorno=p["credencial_env"])
        for p in semilla["proveedores"])
    asignaciones = tuple(Asignacion(f, pid, i)
                         for f, ids in semilla["funciones"].items()
                         for i, pid in enumerate(ids))
    return ConfiguracionIA(proveedores=proveedores, asignaciones=asignaciones,
                           externos_permitidos=semilla["externos_permitidos"],
                           origen="entorno" if proveedores else "vacia")


def configuracion_para_el_worker(env: Optional[dict] = None,
                                 almacen: Optional[AlmacenProveedores] = None
                                 ) -> tuple:
    """`(ConfiguracionIA, AlmacenProveedores | None)` para UN trabajo.

    Precedencia: lo configurado en el almacen (web o siembra previa) > siembra
    desde el entorno de arranque (se persiste una vez) > la semilla en memoria
    si el almacen no se puede usar > nada.
    """
    entorno = os.environ if env is None else env
    try:
        alm = almacen or AlmacenProveedores()
    except AlmacenNoDisponible as exc:
        log.warning("proveedores de IA: %s; se usa la configuracion de arranque", exc.mensaje)
        return configuracion_de_entorno(entorno), None
    # Solo se SIEMBRA un almacen DECLARADO (instalacion). Sin declaracion
    # (desarrollo) el worker no escribe en el arbol del repositorio: usa la
    # semilla en memoria salvo que el visor ya haya configurado ese almacen.
    if alm.declarada:
        try:
            alm.sembrar_si_vacio(entorno)
        except AlmacenNoDisponible as exc:
            log.warning("proveedores de IA: no se pudo sembrar el almacen (%s)", exc.mensaje)
    try:
        cfg = alm.leer()
    except AlmacenNoDisponible as exc:
        log.warning("proveedores de IA: %s; se usa la configuracion de arranque", exc.mensaje)
        return configuracion_de_entorno(entorno), None
    if cfg.origen == "almacen":
        return cfg, alm
    return configuracion_de_entorno(entorno), alm


# ===========================================================================
# Prueba de conexion (D12)
# ===========================================================================


@dataclass(frozen=True)
class ResultadoPrueba:
    ok: bool
    codigo_http: Optional[int]
    latencia_ms: int
    modelo_existe: Optional[bool]
    mensaje: str
    modelos_vistos: int = 0
    #: Solo remotos: codigo de una peticion minima con texto FIJO (no de
    #: documentos). Un modelo LISTADO no es un modelo DISPONIBLE (doc 30, D).
    codigo_respuesta: Optional[int] = None


_TEXTO_DE_PRUEBA = "Responde exactamente con el objeto JSON {\"ok\": true}."


def _modelo_en_lista(modelo: str, nombres: list) -> bool:
    if modelo in nombres:
        return True
    if ":" not in modelo and f"{modelo}:latest" in nombres:
        return True
    return False


def _peticion(url: str, *, metodo: str = "GET", cuerpo: Optional[dict] = None,
              credencial: Optional[str] = None, tiempo_s: float, urlopen=None) -> tuple:
    """`(codigo, cuerpo_json|None)`. Transporte endurecido: sin redirects."""
    from external_processing.http_safe import read_bounded, safe_urlopen  # noqa: PLC0415

    abrir = urlopen or safe_urlopen
    cabeceras = {"Accept": "application/json"}
    datos = None
    if cuerpo is not None:
        datos = json.dumps(cuerpo).encode("utf-8")
        cabeceras["Content-Type"] = "application/json"
    if credencial:
        cabeceras["Authorization"] = f"Bearer {credencial}"
    req = urllib.request.Request(url, data=datos, headers=cabeceras, method=metodo)
    try:
        with abrir(req, timeout=tiempo_s) as resp:
            crudo = read_bounded(resp, 2 * 1024 * 1024, deadline=time.monotonic() + tiempo_s,
                                 what="respuesta de la prueba")
            codigo = int(getattr(resp, "status", None) or getattr(resp, "code", 200) or 200)
    except urllib.error.HTTPError as exc:
        return int(exc.code), None
    try:
        return codigo, json.loads(crudo.decode("utf-8", errors="replace"))
    except ValueError:
        return codigo, None


def probar_conexion(proveedor: Proveedor, *, modelo: Optional[str] = None,
                    env: Optional[dict] = None, urlopen=None,
                    tiempo_s: float = 15.0) -> ResultadoPrueba:
    """Llamada REAL y minima. Nunca lanza; ningun texto lleva la credencial."""
    modelo = modelo or proveedor.modelo
    inicio = time.monotonic()

    def _ms() -> int:
        return int((time.monotonic() - inicio) * 1000)

    credencial = None
    if proveedor.remoto:
        try:
            credencial = descifrar_credencial(proveedor, env=env)
        except ErrorDeProveedores as exc:
            return ResultadoPrueba(False, None, 0, None, exc.mensaje)
    try:
        if not proveedor.remoto:
            # `/api/tags` LISTA modelos; no carga ninguno (no hay carga en frio).
            codigo, cuerpo = _peticion(proveedor.endpoint.rstrip("/") + "/api/tags",
                                       tiempo_s=tiempo_s, urlopen=urlopen)
            nombres = [str(m.get("name")) for m in (cuerpo or {}).get("models", [])
                       if isinstance(m, dict)] if isinstance(cuerpo, dict) else []
            existe = _modelo_en_lista(modelo, nombres) if codigo == 200 else None
            return ResultadoPrueba(
                ok=codigo == 200 and bool(existe), codigo_http=codigo, latencia_ms=_ms(),
                modelo_existe=existe, modelos_vistos=len(nombres),
                mensaje=_frase(codigo, existe, len(nombres)))
        codigo, cuerpo = _peticion(proveedor.endpoint.rstrip("/") + "/models",
                                   credencial=credencial, tiempo_s=tiempo_s, urlopen=urlopen)
        ids = [str(m.get("id")) for m in (cuerpo or {}).get("data", [])
               if isinstance(m, dict)] if isinstance(cuerpo, dict) else []
        existe = (modelo in ids) if codigo == 200 else None
        codigo_respuesta = None
        if codigo == 200:
            codigo_respuesta, _ = _peticion(
                proveedor.endpoint.rstrip("/") + "/chat/completions", metodo="POST",
                cuerpo={"model": modelo, "max_tokens": 8, "temperature": 0, "stream": False,
                        "messages": [{"role": "user", "content": _TEXTO_DE_PRUEBA}]},
                credencial=credencial, tiempo_s=tiempo_s, urlopen=urlopen)
        ok = codigo == 200 and codigo_respuesta == 200
        mensaje = _frase(codigo, existe, len(ids))
        if codigo == 200:
            mensaje += (" El modelo responde de verdad." if codigo_respuesta == 200 else
                        f" Pero el modelo NO responde (HTTP {codigo_respuesta}): un modelo "
                        "listado no es un modelo disponible para tu cuenta.")
        return ResultadoPrueba(ok=ok, codigo_http=codigo, latencia_ms=_ms(),
                               modelo_existe=existe, modelos_vistos=len(ids),
                               mensaje=mensaje, codigo_respuesta=codigo_respuesta)
    except Exception as exc:  # noqa: BLE001 - la prueba nunca tumba la pantalla
        # Solo el NOMBRE del error: ni cabeceras, ni URL completa, ni credencial.
        return ResultadoPrueba(False, None, _ms(), None,
                               f"Sin respuesta del servidor ({type(exc).__name__}).")


def _frase(codigo: Optional[int], existe: Optional[bool], vistos: int) -> str:
    if codigo is None:
        return "Sin respuesta del servidor."
    if codigo in (401, 403):
        return f"El servidor rechaza la credencial (HTTP {codigo})."
    if codigo != 200:
        return f"El servidor responde con un error (HTTP {codigo})."
    if existe:
        return f"Conexión correcta. El modelo está entre los {vistos} disponibles."
    return f"Conexión correcta, pero el modelo NO está entre los {vistos} disponibles."


__all__ = [
    "AlmacenNoDisponible", "AlmacenProveedores", "Asignacion", "ClaveMaestraAusente",
    "ConfiguracionIA", "DatoInvalido", "ENV_CLAVE_MAESTRA", "ENV_FICHERO_CLAVE",
    "ErrorDeProveedores", "ETIQUETA_TIPO", "ETIQUETA_USO", "ETIQUETA_VISIBILIDAD",
    "FUNCIONES", "OPCIONES_POR_DEFECTO", "Proveedor", "RUTA_CLAVE_POR_DEFECTO",
    "ResultadoPrueba", "TIPOS", "TIPOS_LOCALES", "UMBRALES_POR_DEFECTO", "USOS",
    "VISIBILIDADES", "VISIBILIDADES_PUBLICAS", "VISIBILIDADES_REMOTO_MAX",
    "cifrar", "configuracion_de_entorno", "configuracion_para_el_worker", "descifrar",
    "descifrar_credencial", "enmascarar", "hay_clave_maestra", "probar_conexion",
    "semilla_de_entorno", "validar_endpoint", "validar_opciones", "validar_umbrales",
]
