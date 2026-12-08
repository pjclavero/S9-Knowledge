# -*- coding: utf-8 -*-
"""Soporte de la batería de navegador contra una INSTALACIÓN REAL.

Esta batería no arranca el producto ni importa nada de él: habla con una
instalación ya desplegada (nginx + TLS + CA propia + visor + worker) a través
de un Chromium real en modo headless. Todo lo que necesita saber de esa
instalación entra por variables de entorno ``S9K_RC_NAV_*``; ninguna
credencial vive en el repositorio ni viaja por la línea de comandos.

Qué hay aquí
------------
* ``Config`` / ``cargar_config``: lectura y validación de la parametrización.
* ``Redactor``: retira cookies, contraseñas y testigos CSRF de todo lo que se
  guarda (HTML, registros y trazas de Playwright), y comprueba después que no
  quedó ninguno.
* ``Evidencia``: captura de pantalla + HTML redactado + registro por paso.
* Utilidades TLS: verificación ESTRICTA de la cadena con la CA declarada y
  cálculo de la huella SPKI que se le da a Chromium para que acepte esa
  cadena y sólo esa.
* Utilidades de navegación: inicio de sesión como una persona (formulario y
  botón) y ``fetch`` ejecutado dentro de la página.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import socket
import ssl
import stat
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import quote, quote_plus, urlparse

PREFIJO = "S9K_RC_NAV_"

#: Raíz del repositorio (este fichero vive en tests/rc_navegador/).
REPO = Path(__file__).resolve().parents[2]

#: Capacidades que la instalación puede declarar. Una prueba que necesita una
#: capacidad no declarada NO se ejecuta y NO cuenta como verde: queda PENDING
#: (si lo que falta es el grafo) o BLOCKED (si es configuración del ensayo).
CAPACIDADES = {
    "grafo": "Neo4j arrancado y el visor configurado con S9K_GRAPH_PROVIDER=neo4j",
    "panel_b": "S9K_PANEL_B_ENABLED=true (Panel · Operaciones)",
    "panel_c": "S9K_PANEL_C_ENABLED=true (Panel · Review)",
    "panel_f": "S9K_PANEL_F_ENABLED=true (Panel · Fuentes)",
    "panel_g": "S9K_PANEL_G_ENABLED=true (Panel · Entidades)",
    "resultado": "S9K_PANEL_RESULTADO_ENABLED=true (resultado y procedencia)",
    "boveda": "S9K_VAULT_ROOT declarado, con perfil y partidas",
    "boveda_solo_lectura": "la bóveda declarada NO es escribible por el servicio",
    "boveda_inexistente": "S9K_VAULT_ROOT declarado pero la carpeta del juego no existe",
    "ingesta": "S9K_INGEST_SOURCES_DIR poblado y worker activo",
    "apply": "S9K_ALLOW_REAL_INGEST=1 y S9K_WRITER_WORKSPACE = workspace del ensayo",
    "aislamiento": "S9K_WRITER_WORKSPACE apunta a OTRO workspace (negativo 8.M9)",
    "job_credencial": "existe un job fallido por credencial inutilizable (S9K_RC_NAV_JOB_CREDENCIAL)",
    "setup_abierto": "instalación SIN primer administrador (FIRST_ADMIN_PENDING)",
    "setup_roto": "instalación sin administrador servida de modo que la cookie no vuelve (N5 por HTTP plano, N8 por proxy)",
    "montaje_colgado": "la bóveda declarada está en un montaje que no responde",
    "elementos_esperados": "S9K_RC_NAV_ELEMENTOS apunta a la lista de textos que deben verse por pantalla",
    "partidas": "hay dos partidas y los lectores acotados tienen concedida una cada uno",
}

#: Roles lógicos de la batería -> rol del producto. Cada cuenta tiene UN uso,
#: porque el producto revoca las sesiones anteriores de un usuario en cada
#: inicio de sesión (rotación): dos pruebas que entren con la misma cuenta se
#: tumbarían la sesión la una a la otra.
CUENTAS = {
    "admin": "admin",        # sesión compartida de administrador
    "revisor": "reviewer",   # sesión compartida de revisor
    "lector": "viewer",      # sesión compartida de lector
    "lector_b": "viewer",    # segundo lector, acotado a OTRO ámbito
    "sesion": "viewer",      # pruebas de inicio/cierre de sesión y rotación
    "bloqueo": "viewer",     # bloqueo por intentos fallidos
    "cambio": "viewer",      # obligado a cambiar la contraseña al entrar
    "inactivo": "viewer",    # cuenta desactivada
    "inact_a": "viewer",     # caducidad por inactividad: la que se deja quieta
    "inact_b": "viewer",     # caducidad por inactividad: el control con actividad
    "persistencia": "viewer",  # sesión que se deja abierta a través de un reinicio
}

MARCA = "REDACTADO"

# ---------------------------------------------------------------------------
# Códigos de salida de una tanda y clasificación de lo no ejecutado
# ---------------------------------------------------------------------------
# Una tanda SÓLO sale con 0 si todo lo seleccionado se ejecutó y pasó. Que
# pytest diga «0» no basta: aquí una prueba que no se ejecutó no es verde.
RC_PASS = 0             # todo lo seleccionado, ejecutado y en verde
RC_FAIL = 1             # alguna prueba ejecutada falló
RC_SIN_MEDIR = 75       # nada falló, pero algo quedó PENDING o BLOCKED
RC_SALTO_NO_DECLARADO = 76  # una prueba se saltó sin motivo PENDING[…]/BLOCKED[…]
RC_FUGA = 77            # la evidencia contenía un secreto conocido
RC_INCOMPLETA = 78      # lo juzgado no coincide con lo seleccionado (tanda cortada)

#: Únicos motivos admitidos para no ejecutar una prueba. Cualquier otro texto
#: —incluido uno que sólo EMPIECE por «BLOCKED[»— es un salto no declarado.
_RE_SALTO = re.compile(r"^(PENDING)\[D1\]: \S|^(BLOCKED)\[(?:config|fase|estado|corrida|medida|infra)\]: \S")


def estado_de_salto(motivo: str) -> str:
    """PENDING, BLOCKED o SALTO_NO_DECLARADO, según el motivo del salto."""
    m = _RE_SALTO.match(motivo or "")
    if not m:
        return "SALTO_NO_DECLARADO"
    return m.group(1) or m.group(2)


def rc_de_la_tanda(estados: Iterable[str], fugas: int = 0) -> int:
    """Código de salida de una tanda a partir del estado de cada prueba."""
    estados = list(estados)
    if fugas:
        return RC_FUGA
    if any(e not in ("PASS", "FAIL", "PENDING", "BLOCKED") for e in estados):
        return RC_SALTO_NO_DECLARADO
    if "FAIL" in estados:
        return RC_FAIL
    if any(e in ("PENDING", "BLOCKED") for e in estados):
        return RC_SIN_MEDIR
    return RC_PASS


class InfraestructuraNoDisponible(Exception):
    """No se pudo llegar a medir (navegador, red, TLS): no es un fallo del producto."""


class CertificadoNoVerifica(InfraestructuraNoDisponible):
    """El certificado que sirve la instalación NO verifica con la CA declarada
    (cadena o nombre). Para las pruebas que miden precisamente eso (marcador
    ``mide_tls``) es el defecto a detectar: FAIL. Para las demás sigue siendo
    «no se pudo llegar a medir»: BLOCKED[infra]."""


class ConfiguracionInvalida(Exception):
    """La parametrización no permite ejecutar: se dice la causa y se para."""


def excepcion_de_tls(exc: BaseException) -> InfraestructuraNoDisponible:
    """La excepción con la que la batería declara un fallo del handshake estricto.

    Sólo ``ssl.SSLCertVerificationError`` (cadena que no verifica, certificado
    caducado, nombre que no casa) es «el certificado no vale». Lo demás —no hay
    conexión, plazo agotado, la CA declarada no se puede cargar— es que no se
    pudo llegar a medir.
    """
    detalle = f"{type(exc).__name__}: {' '.join(str(exc).split())[:300]}"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return CertificadoNoVerifica(
            "el certificado que sirve la instalación no verifica con la CA declarada "
            f"(cadena o nombre): {detalle}")
    return InfraestructuraNoDisponible(
        f"no se pudo verificar la cadena TLS de la instalación con la CA declarada ({detalle})")


def clasificar_excepcion(excepcion: Optional[BaseException], mide_tls: bool) -> Optional[tuple[str, str]]:
    """(estado, motivo) de una prueba que terminó con una excepción PROPIA de
    la batería, o None si es un fallo corriente (un aserto: FAIL del producto).

    ``mide_tls``: la prueba lleva el marcador ``mide_tls`` (comprueba que la
    instalación se sirve por HTTPS con un certificado que verifica con su CA).
    """
    recortado = " ".join(str(excepcion).split())[:500]
    if isinstance(excepcion, CertificadoNoVerifica) and mide_tls:
        return "FAIL", f"TLS: {recortado}"
    if isinstance(excepcion, InfraestructuraNoDisponible):
        return "BLOCKED", f"BLOCKED[infra]: {recortado}"
    if isinstance(excepcion, ConfiguracionInvalida):
        return "BLOCKED", f"BLOCKED[config]: {recortado}"
    return None


# ---------------------------------------------------------------------------
# HEAD de la batería: sin invocar git
# ---------------------------------------------------------------------------
# El despliegue previsto es un checkout de root ejecutado por otra cuenta y con
# el entorno limpio: ahí `git rev-parse` falla (propiedad dudosa, o no hay
# `git` en PATH). Se lee `.git` directamente, que esa cuenta sí puede leer.

_RE_SHA = re.compile(r"[0-9a-f]{40}")
_RE_REF = re.compile(r"refs/[A-Za-z0-9._/-]+")


def sha_del_checkout(raiz: Path) -> str:
    """SHA del HEAD del checkout ``raiz`` leyendo ``.git``; "" si no se puede."""
    try:
        punto_git = raiz / ".git"
        if punto_git.is_file():            # worktree: «gitdir: <ruta>»
            texto = punto_git.read_text(encoding="utf-8").strip()
            if not texto.startswith("gitdir:"):
                return ""
            gitdir = Path(texto[len("gitdir:"):].strip())
            if not gitdir.is_absolute():
                gitdir = raiz / gitdir
        elif punto_git.is_dir():
            gitdir = punto_git
        else:
            return ""
        cabeza = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
        if _RE_SHA.fullmatch(cabeza):      # HEAD separado
            return cabeza
        if not cabeza.startswith("ref:"):
            return ""
        ref = cabeza[len("ref:"):].strip()
        if not _RE_REF.fullmatch(ref) or ".." in ref:
            return ""
        comun = gitdir
        if (gitdir / "commondir").is_file():
            apunta = Path((gitdir / "commondir").read_text(encoding="utf-8").strip())
            comun = apunta if apunta.is_absolute() else gitdir / apunta
        for base in (gitdir, comun):
            if (base / ref).is_file():
                valor = (base / ref).read_text(encoding="utf-8").strip()
                return valor if _RE_SHA.fullmatch(valor) else ""
        if (comun / "packed-refs").is_file():
            for linea in (comun / "packed-refs").read_text(encoding="utf-8").splitlines():
                partes = linea.split()
                if len(partes) == 2 and partes[1] == ref and _RE_SHA.fullmatch(partes[0]):
                    return partes[0]
        return ""
    except (OSError, UnicodeDecodeError, ValueError):
        return ""


def head_de_la_bateria(env=None, raiz: Optional[Path] = None) -> tuple[str, str]:
    """(sha, cómo se estableció), o ("", por qué no se pudo establecer).

    Dos fuentes: lo que se LEE del ``.git`` del checkout y lo que DECLARA quien
    lanza (``RC_NAV_SHA``, o ``S9K_RC_NAV_SHA``). Si están las dos tienen que
    coincidir. Si no hay ninguna, no se sabe qué batería midió: quien llama lo
    trata como BLOCKED.
    """
    env = os.environ if env is None else env
    raiz = Path(__file__).resolve().parents[2] if raiz is None else raiz
    declarado = (env.get("RC_NAV_SHA") or env.get(PREFIJO + "SHA") or "").strip()
    if declarado and not _RE_SHA.fullmatch(declarado):
        return "", "RC_NAV_SHA no es un SHA completo (40 hexadecimales en minúsculas)"
    leido = sha_del_checkout(raiz)
    if leido and declarado and leido != declarado:
        return "", f"el checkout de la batería está en {leido} y RC_NAV_SHA declara {declarado}"
    if leido:
        return leido, "leído del .git del checkout" + (" y coincide con RC_NAV_SHA" if declarado else "")
    if declarado:
        return declarado, "declarado en RC_NAV_SHA (el .git del checkout no se pudo leer)"
    return "", "no se pudo leer el HEAD en el .git del checkout y RC_NAV_SHA no viene declarado"


# ---------------------------------------------------------------------------
# Configuración
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Config:
    base_url: str
    ca_file: Path
    credenciales: dict = field(repr=False)   # nunca en un volcado ni en una traza
    salida: Path = Path(".")
    capacidades: frozenset = frozenset()
    idle_minutos: Optional[int] = None
    max_intentos: int = 5
    fase_inactividad: str = ""
    estado_dir: Path = Path(".")
    workspace: str = ""
    otro_workspace: str = ""
    fuente: str = ""
    termino: str = ""
    espera_worker_s: int = 300
    job_credencial: str = ""
    job_sellado: str = ""
    partida_a: str = ""
    partida_b: str = ""
    flujo_desde: str = "ingesta"
    flujo_hasta: str = "busqueda"
    perfil_boveda: str = ""
    fase_persistencia: str = ""
    url_setup_roto: str = ""
    elementos: str = ""
    corrida: str = ""
    estado_ttl_s: int = 21600
    reinicio_utc: str = ""

    @property
    def host(self) -> str:
        return urlparse(self.base_url).hostname or ""

    @property
    def puerto(self) -> int:
        return urlparse(self.base_url).port or 443

    def url(self, ruta: str) -> str:
        return self.base_url + ruta

    def cuenta(self, clave: str) -> dict:
        try:
            return self.credenciales[clave]
        except KeyError:
            raise ConfiguracionInvalida(
                f"el fichero de credenciales no trae la cuenta «{clave}»: "
                "créala con herramientas/usuarios_de_prueba.py crear"
            ) from None


def _dentro_del_repo(ruta: Path) -> bool:
    try:
        ruta.resolve().relative_to(REPO)
    except ValueError:
        return False
    return True


def leer_credenciales(ruta: Path) -> dict:
    """Lee el fichero de credenciales, exigiendo que sea privado y externo."""
    if _dentro_del_repo(ruta):
        raise ConfiguracionInvalida(
            "el fichero de credenciales está DENTRO del repositorio: muévelo fuera"
        )
    try:
        st = ruta.stat()
    except OSError as exc:
        raise ConfiguracionInvalida(f"no se puede leer el fichero de credenciales: {exc}") from None
    if not stat.S_ISREG(st.st_mode):
        raise ConfiguracionInvalida("el fichero de credenciales no es un fichero regular")
    if st.st_mode & 0o077:
        raise ConfiguracionInvalida(
            f"el fichero de credenciales tiene modo {stat.S_IMODE(st.st_mode):04o}: "
            "tiene que ser 0600 (sin acceso de grupo ni de otros)"
        )
    try:
        datos = json.loads(ruta.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfiguracionInvalida(
            f"el fichero de credenciales no es JSON legible ({type(exc).__name__})"
        ) from None
    return validar_cuentas(datos)


def validar_cuentas(datos) -> dict:
    cuentas = datos.get("cuentas") if isinstance(datos, dict) else None
    if not isinstance(cuentas, dict) or not cuentas:
        raise ConfiguracionInvalida("las credenciales no traen «cuentas»")
    for clave, c in cuentas.items():
        if not isinstance(c, dict) or not c.get("username") or not c.get("password"):
            raise ConfiguracionInvalida(f"la cuenta «{clave}» no trae username/password")
    return cuentas


def _cuentas_por_descriptor(numero: str) -> dict:
    """Credenciales entregadas por un descriptor heredado (tubería): no pasan
    por ningún fichero, así que no pueden quedarse en disco si el proceso muere."""
    try:
        with os.fdopen(int(numero), "r", encoding="utf-8") as f:
            return validar_cuentas(json.loads(f.read()))
    except (OSError, ValueError) as exc:
        raise ConfiguracionInvalida(
            f"no se pudieron leer las credenciales del descriptor heredado ({type(exc).__name__})"
        ) from None


def cargar_config(env: Optional[dict] = None) -> Config:
    env = os.environ if env is None else env

    def v(nombre: str, defecto: str = "") -> str:
        return (env.get(PREFIJO + nombre) or defecto).strip()

    faltan = [PREFIJO + n for n in ("BASE_URL", "CA_FILE", "CREDENCIALES", "SALIDA") if not v(n)]
    if faltan:
        raise ConfiguracionInvalida(
            "faltan variables de entorno obligatorias: " + ", ".join(faltan)
            + ". Esta batería sólo corre contra una instalación real; ver README.md"
        )
    base = v("BASE_URL").rstrip("/")
    u = urlparse(base)
    if u.scheme != "https" or not u.hostname:
        raise ConfiguracionInvalida(
            f"{PREFIJO}BASE_URL tiene que ser https://<nombre público>: el producto "
            "emite la cookie de sesión con Secure y un navegador no la devuelve por http"
        )
    ca = Path(v("CA_FILE"))
    if not ca.is_file():
        raise ConfiguracionInvalida(f"{PREFIJO}CA_FILE no es un fichero legible")
    salida = Path(v("SALIDA"))
    if _dentro_del_repo(salida):
        raise ConfiguracionInvalida(f"{PREFIJO}SALIDA está dentro del repositorio: la evidencia va fuera")
    cred_path = Path(v("CREDENCIALES"))
    if v("CREDENCIALES_FD"):
        if _dentro_del_repo(cred_path):
            raise ConfiguracionInvalida("el fichero de credenciales está DENTRO del repositorio")
        credenciales = _cuentas_por_descriptor(v("CREDENCIALES_FD"))
    else:
        credenciales = leer_credenciales(cred_path)

    caps = frozenset(c.strip() for c in v("CAPACIDADES").split(",") if c.strip())
    desconocidas = sorted(caps - set(CAPACIDADES))
    if desconocidas:
        raise ConfiguracionInvalida(
            f"{PREFIJO}CAPACIDADES declara capacidades desconocidas: {desconocidas}; "
            f"conocidas: {sorted(CAPACIDADES)}"
        )
    idle = v("IDLE_MINUTOS")
    fase = v("FASE_INACTIVIDAD")
    if fase not in ("", "sembrar", "tocar", "comprobar"):
        raise ConfiguracionInvalida(f"{PREFIJO}FASE_INACTIVIDAD: «{fase}» no es sembrar|tocar|comprobar")
    estado_dir = Path(v("ESTADO_DIR") or str(cred_path.parent))
    if _dentro_del_repo(estado_dir):
        raise ConfiguracionInvalida(f"{PREFIJO}ESTADO_DIR está dentro del repositorio")
    corrida = v("CORRIDA")
    if corrida and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", corrida):
        raise ConfiguracionInvalida(f"{PREFIJO}CORRIDA sólo admite letras, cifras, punto, guion y subrayado")

    def entero(nombre: str, defecto: str) -> int:
        try:
            return int(v(nombre, defecto))
        except ValueError:
            raise ConfiguracionInvalida(f"{PREFIJO}{nombre} tiene que ser un número entero") from None
    return Config(
        base_url=base,
        ca_file=ca,
        credenciales=credenciales,
        salida=salida,
        capacidades=caps,
        idle_minutos=entero("IDLE_MINUTOS", "0") if idle else None,
        max_intentos=entero("MAX_INTENTOS", "5"),
        fase_inactividad=fase,
        estado_dir=estado_dir,
        workspace=v("WORKSPACE"),
        otro_workspace=v("OTRO_WORKSPACE"),
        fuente=v("FUENTE"),
        termino=v("TERMINO"),
        espera_worker_s=entero("ESPERA_WORKER_S", "300"),
        job_credencial=v("JOB_CREDENCIAL"),
        job_sellado=v("JOB_SELLADO"),
        partida_a=v("PARTIDA_A"),
        partida_b=v("PARTIDA_B"),
        flujo_desde=v("FLUJO_DESDE", "ingesta"),
        flujo_hasta=v("FLUJO_HASTA", "busqueda"),
        perfil_boveda=v("PERFIL_BOVEDA"),
        fase_persistencia=v("FASE_PERSISTENCIA"),
        url_setup_roto=v("URL_SETUP_ROTO").rstrip("/"),
        elementos=v("ELEMENTOS"),
        corrida=corrida,
        estado_ttl_s=entero("ESTADO_TTL_S", "21600"),
        reinicio_utc=v("REINICIO_UTC"),
    )


# ---------------------------------------------------------------------------
# Estado entre tandas: ligado a una corrida, a una instalación y a un plazo
# ---------------------------------------------------------------------------

class EstadoNoValido(Exception):
    """El estado guardado no sirve para ESTA corrida: el paso que lo necesita
    no puede ejecutarse (BLOCKED), y desde luego no puede pasar."""


def identidad_de_instalacion(host: str, spki_de_la_hoja: str, alta_mas_antigua: str) -> str:
    """Identificador de la instalación, hecho con lo que ELLA enseña: su nombre,
    la clave del certificado que sirve y el alta de su cuenta más antigua (que
    nace con la base de autenticación: una reinstalación la cambia)."""
    material = "\n".join((host, spki_de_la_hoja, alta_mas_antigua)).encode("utf-8")
    return hashlib.sha256(material).hexdigest()[:20]


@dataclass
class Estado:
    """Lo que un paso deja para el siguiente, con fecha de caducidad.

    Un fichero de estado sólo vale si lo creó ESTA corrida, contra ESTA
    instalación, y no ha caducado. Cada paso que pasa se anota; quien depende
    de un paso que no consta, no se ejecuta.
    """

    fichero: Path
    corrida: str
    instalacion: str
    ttl_s: int

    def _exigir_corrida(self) -> None:
        if not self.corrida:
            raise EstadoNoValido(
                f"la tanda no declara corrida ({PREFIJO}CORRIDA): sin ella no se puede saber "
                "si el estado guardado es de esta corrida o de una anterior"
            )

    def iniciar(self, **datos) -> dict:
        """Crea el estado VACÍO. Se llama al EMPEZAR el primer paso, no al
        terminarlo: si ese paso falla, lo que queda es un estado sin pasos."""
        self._exigir_corrida()
        ahora = time.time()
        estado = {
            "corrida": self.corrida,
            "instalacion": self.instalacion,
            "creado_en": ahora,
            "caduca_en": ahora + self.ttl_s,
            "pasos": {},
            "datos": dict(datos),
        }
        self._escribir(estado)
        return estado

    def leer(self) -> dict:
        self._exigir_corrida()
        if not self.fichero.is_file():
            raise EstadoNoValido("no hay estado guardado: el paso que lo crea no se ha ejecutado en esta corrida")
        try:
            estado = json.loads(self.fichero.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise EstadoNoValido("el estado guardado no se puede leer") from None
        if not isinstance(estado, dict) or not isinstance(estado.get("pasos"), dict) \
                or not isinstance(estado.get("datos"), dict):
            raise EstadoNoValido("el estado guardado no tiene la forma esperada (¿de una versión anterior?)")
        if estado.get("corrida") != self.corrida:
            raise EstadoNoValido(
                f"el estado guardado es de otra corrida ({estado.get('corrida')!r}), no de ésta ({self.corrida!r})"
            )
        if estado.get("instalacion") != self.instalacion:
            raise EstadoNoValido("el estado guardado es de otra instalación")
        ahora = time.time()
        if not isinstance(estado.get("caduca_en"), (int, float)) or ahora > estado["caduca_en"]:
            raise EstadoNoValido("el estado guardado ha caducado")
        if not isinstance(estado.get("creado_en"), (int, float)) or estado["creado_en"] > ahora + 60:
            raise EstadoNoValido("el estado guardado dice haberse creado en el futuro")
        return estado

    def exigir(self, *pasos: str) -> dict:
        """El estado, si constan como pasados en ESTA corrida todos esos pasos."""
        estado = self.leer()
        faltan = [p for p in pasos if p not in estado["pasos"]]
        if faltan:
            raise EstadoNoValido(
                "no consta que haya pasado en esta corrida: " + ", ".join(f"«{p}»" for p in faltan)
            )
        return estado

    def registrar(self, paso: str, **datos) -> dict:
        """Anota que ``paso`` pasó y lo que deja para los siguientes."""
        estado = self.leer()
        estado["pasos"][paso] = time.time()
        estado["datos"].update(datos)
        self._escribir(estado)
        return estado

    def borrar(self) -> None:
        self.fichero.unlink(missing_ok=True)

    def _escribir(self, estado: dict) -> None:
        descriptor = os.open(self.fichero, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as f:
            json.dump(estado, f, ensure_ascii=False, indent=2)
        os.chmod(self.fichero, 0o600)


# ---------------------------------------------------------------------------
# TLS: la cadena se verifica de verdad, con la CA declarada
# ---------------------------------------------------------------------------

def _tlv(der: bytes, pos: int) -> tuple[int, int, int]:
    """Lee un TLV DER en ``pos``: (etiqueta, inicio del valor, fin del valor)."""
    etiqueta = der[pos]
    largo = der[pos + 1]
    inicio = pos + 2
    if largo & 0x80:
        n = largo & 0x7F
        largo = int.from_bytes(der[inicio:inicio + n], "big")
        inicio += n
    return etiqueta, inicio, inicio + largo


def spki_sha256_b64(cert_der: bytes) -> str:
    """Huella SHA-256 (base64) del SubjectPublicKeyInfo de un certificado X.509.

    Es el formato que entiende ``--ignore-certificate-errors-spki-list``. Se
    recorre el DER a mano para no depender de ninguna biblioteca criptográfica:
    Certificate -> tbsCertificate -> [version] serial, firma, emisor, validez,
    sujeto, **subjectPublicKeyInfo**.
    """
    _, c_ini, _ = _tlv(cert_der, 0)                 # Certificate
    _, pos, _ = _tlv(cert_der, c_ini)               # tbsCertificate
    etiqueta, _, fin = _tlv(cert_der, pos)
    if etiqueta == 0xA0:                            # [0] version, opcional
        pos = fin
    for _ in range(5):                              # serial, firma, emisor, validez, sujeto
        _, _, pos = _tlv(cert_der, pos)
    _, _, fin = _tlv(cert_der, pos)                 # subjectPublicKeyInfo
    return base64.b64encode(hashlib.sha256(cert_der[pos:fin]).digest()).decode("ascii")


def certificados_del_pem(ruta: Path) -> list[bytes]:
    texto = ruta.read_text(encoding="ascii", errors="replace")
    bloques = re.findall(
        r"-----BEGIN CERTIFICATE-----(.+?)-----END CERTIFICATE-----", texto, flags=re.S
    )
    return [base64.b64decode("".join(b.split())) for b in bloques]


def verificar_tls(cfg: Config) -> dict:
    """Handshake ESTRICTO contra la instalación con la CA declarada.

    Verifica cadena y nombre (``check_hostname``). Devuelve los datos públicos
    del certificado servido y las huellas SPKI de la hoja y de la CA.
    """
    ctx = ssl.create_default_context(cafile=str(cfg.ca_file))
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    with socket.create_connection((cfg.host, cfg.puerto), timeout=15) as crudo:
        with ctx.wrap_socket(crudo, server_hostname=cfg.host) as tls:
            hoja_der = tls.getpeercert(binary_form=True)
            hoja = tls.getpeercert()
            protocolo = tls.version()
    huellas = [spki_sha256_b64(hoja_der)] + [spki_sha256_b64(c) for c in certificados_del_pem(cfg.ca_file)]
    return {
        "host": cfg.host,
        "protocolo": protocolo,
        "sujeto": hoja.get("subject"),
        "emisor": hoja.get("issuer"),
        "caduca": hoja.get("notAfter"),
        "nombres_alternativos": hoja.get("subjectAltName"),
        "spki_sha256": list(dict.fromkeys(huellas)),
    }


# ---------------------------------------------------------------------------
# Redacción
# ---------------------------------------------------------------------------

_PATRONES_TEXTO = (
    # <input type="hidden" name="csrf_token" value="...">
    (re.compile(r'(name="csrf_token"\s+value=")[^"]*'), r"\1" + MARCA),
    # cuerpos de formulario y query strings
    (re.compile(r"(csrf_token=)[^&\"'\\\s<]+"), r"\1" + MARCA),
    # cabeceras Cookie / Set-Cookie volcadas como texto
    (re.compile(r"((?:_?s9k_[a-z_]+)=)[^;\"'\\\s,]+"), r"\1" + MARCA),
)

_PATRONES_BYTES = (
    (re.compile(rb'(name=\\?"csrf_token\\?"\s+value=\\?")[^"\\]*'), rb"\1" + MARCA.encode()),
    (re.compile(rb'("name":"csrf_token","value":")[^"]*'), rb"\1" + MARCA.encode()),
    (re.compile(rb'("csrf_token",")[^"]*'), rb"\1" + MARCA.encode()),
    (re.compile(rb"(csrf_token=)[^&\"'\\\s<]+"), rb"\1" + MARCA.encode()),
    # cookies como objetos JSON (HAR de la traza, parámetros de addCookies)
    (re.compile(rb'("name":"_?s9k_[a-z_]+","value":")[^"]*'), rb"\1" + MARCA.encode()),
    (re.compile(rb"((?:_?s9k_[a-z_]+)=)[^;\"'\\\s,]+"), rb"\1" + MARCA.encode()),
)


_RE_CSRF_EN_HTML = re.compile(r'name="csrf_token"\s+value="([^"]+)"')


def _formas(valor: str) -> set[str]:
    """Todas las formas en que un secreto puede acabar escrito: literal,
    codificado en una URL o en un formulario, escapado en JSON o en HTML."""
    formas = {
        valor,
        quote(valor, safe=""),
        quote_plus(valor, safe=""),
        json.dumps(valor, ensure_ascii=False)[1:-1],
        json.dumps(valor, ensure_ascii=True)[1:-1],
        html.escape(valor, quote=True),
    }
    return {f for f in formas if f}


class Redactor:
    """Quita secretos de lo que se guarda y comprueba que no quedó ninguno.

    Los valores CONOCIDOS (contraseñas, cookies vistas en el navegador,
    testigos CSRF leídos de las páginas) se sustituyen en todas sus formas
    —literal, URL-codificada, escapada en JSON o HTML—; unos patrones cubren
    además lo que no se llegó a ver. El buscador de fugas usa las mismas formas.
    """

    def __init__(self) -> None:
        self._secretos: set[str] = set()

    def __repr__(self) -> str:   # nunca los valores, ni en una traza de pytest
        return f"<Redactor con {len(self._secretos)} secretos>"

    def registrar(self, valor: Optional[str]) -> None:
        if valor and len(valor) >= 8:
            self._secretos.add(valor)

    def registrar_cookies(self, cookies: Iterable[dict]) -> None:
        for c in cookies:
            self.registrar(c.get("value"))

    def registrar_set_cookie(self, cabecera: Optional[str]) -> None:
        for linea in (cabecera or "").split("\n"):
            par = linea.split(";", 1)[0]
            if "=" in par:
                self.registrar(par.split("=", 1)[1].strip().strip('"'))

    def registrar_csrf_de(self, documento: str) -> None:
        """Los testigos CSRF de un HTML pasan a ser secretos conocidos: así el
        buscador de fugas también los ve, no sólo los patrones."""
        for testigo in _RE_CSRF_EN_HTML.findall(documento or ""):
            self.registrar(html.unescape(testigo))

    def _agujas(self) -> list[str]:
        todas: set[str] = set()
        for secreto in self._secretos:
            todas |= _formas(secreto)
        return sorted(todas, key=len, reverse=True)

    def texto(self, s: str) -> str:
        for aguja in self._agujas():
            s = s.replace(aguja, MARCA)
        for patron, sustituto in _PATRONES_TEXTO:
            s = patron.sub(sustituto, s)
        return s

    def objeto(self, valor):
        """Redacta las cadenas de una estructura ANTES de serializarla."""
        if isinstance(valor, str):
            return self.texto(valor)
        if isinstance(valor, dict):
            return {self.objeto(k) if isinstance(k, str) else k: self.objeto(v) for k, v in valor.items()}
        if isinstance(valor, (list, tuple, set, frozenset)):
            return [self.objeto(v) for v in valor]
        return valor

    def _literal(self, b: bytes) -> bytes:
        for aguja in self._agujas():
            b = b.replace(aguja.encode("utf-8"), MARCA.encode())
        return b

    def binario(self, b: bytes) -> bytes:
        b = self._literal(b)
        for patron, sustituto in _PATRONES_BYTES:
            b = patron.sub(sustituto, b)
        return b

    def zip(self, origen: Path, destino: Path) -> None:
        """Reescribe una traza de Playwright sin secretos."""
        with zipfile.ZipFile(origen) as zin, zipfile.ZipFile(
            destino, "w", compression=zipfile.ZIP_DEFLATED
        ) as zout:
            for info in zin.infolist():
                zout.writestr(info.filename, self.binario(zin.read(info.filename)))

    def repasar(self, raiz: Path) -> None:
        """Vuelve a redactar TODO lo guardado con los secretos conocidos al final.

        Un valor de cookie puede conocerse después de haber escrito una traza
        (lo ve otro contexto de la misma prueba, o una prueba posterior). Este
        repaso final es el que garantiza que ningún secreto conocido sobrevive.
        """
        for ruta in sorted(raiz.rglob("*")):
            if not ruta.is_file():
                continue
            if ruta.suffix == ".zip":
                temporal = ruta.with_suffix(".zip.repaso")
                try:
                    self.zip(ruta, temporal)
                    temporal.replace(ruta)
                except zipfile.BadZipFile:
                    temporal.unlink(missing_ok=True)
            elif ruta.suffix in (".html", ".json", ".md", ".txt"):
                original = ruta.read_bytes()
                limpio = self._literal(original)
                if limpio != original:
                    ruta.write_bytes(limpio)

    def fugas(self, raiz: Path) -> list[str]:
        """Rutas (y miembros de zip) donde aparece algún secreto conocido, en
        cualquiera de sus formas. Las capturas PNG no son comprobables así."""
        halladas: list[str] = []
        agujas = [a.encode("utf-8") for a in self._agujas()]

        def contiene(datos: bytes) -> bool:
            return any(a in datos for a in agujas)

        for ruta in sorted(raiz.rglob("*")):
            if not ruta.is_file():
                continue
            if ruta.suffix == ".zip":
                try:
                    with zipfile.ZipFile(ruta) as z:
                        for nombre in z.namelist():
                            if contiene(z.read(nombre)):
                                halladas.append(f"{ruta}!{nombre}")
                except zipfile.BadZipFile:
                    halladas.append(f"{ruta} (zip ilegible: no se pudo comprobar)")
            elif contiene(ruta.read_bytes()):
                halladas.append(str(ruta))
        return halladas


# ---------------------------------------------------------------------------
# Evidencia por paso
# ---------------------------------------------------------------------------

def _slug(texto: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", texto.lower()).strip("-")[:60] or "paso"


@dataclass
class Evidencia:
    """Captura, HTML y registro de cada paso de UNA prueba."""

    directorio: Path
    redactor: Redactor
    pasos: list = field(default_factory=list)
    _n: int = 0

    def __post_init__(self) -> None:
        self.directorio.mkdir(parents=True, exist_ok=True)

    def paso(self, page, nombre: str, *, estado: Optional[int] = None, nota: str = "") -> None:
        """Guarda captura + HTML de la página tal como está ahora."""
        self._n += 1
        base = f"{self._n:02d}-{_slug(nombre)}"
        registro = {
            "n": self._n,
            "paso": nombre,
            "url": self.redactor.texto(page.url),
            "estado_http": estado,
            "nota": nota,
            "hora_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        try:
            page.screenshot(path=str(self.directorio / f"{base}.png"), full_page=True)
            registro["captura"] = f"{base}.png"
        except Exception as exc:  # la captura no puede tumbar la prueba
            registro["captura_error"] = type(exc).__name__
        try:
            documento = page.content()
            self.redactor.registrar_csrf_de(documento)
            (self.directorio / f"{base}.html").write_text(self.redactor.texto(documento), encoding="utf-8")
            registro["html"] = f"{base}.html"
            registro["titulo"] = page.title()
        except Exception as exc:
            registro["html_error"] = type(exc).__name__
        self.pasos.append(registro)
        self._volcar()

    def dato(self, nombre: str, valor) -> None:
        """Anota un dato medido (no una pantalla)."""
        self._n += 1
        self.pasos.append({
            "n": self._n, "dato": nombre,
            "valor": self.redactor.objeto(json.loads(json.dumps(valor, ensure_ascii=False, default=str))),
            "hora_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        })
        self._volcar()

    def _volcar(self) -> None:
        (self.directorio / "pasos.json").write_text(
            json.dumps(self.pasos, ensure_ascii=False, indent=2), encoding="utf-8"
        )


# ---------------------------------------------------------------------------
# Navegación
# ---------------------------------------------------------------------------

def ir(page, cfg: Config, ruta: str):
    """Navega y devuelve la respuesta FINAL (tras las redirecciones)."""
    return page.goto(cfg.url(ruta), wait_until="domcontentloaded")


def cadena_de_redirecciones(respuesta) -> list[tuple[int, str]]:
    """[(estado, ruta)] desde la primera petición hasta la respuesta final."""
    cadena = []
    peticion = respuesta.request
    previas = []
    while peticion.redirected_from is not None:
        peticion = peticion.redirected_from
        previas.append(peticion)
    for p in reversed(previas):
        r = p.response()
        u = urlparse(p.url)
        cadena.append((r.status if r else -1, u.path + (f"?{u.query}" if u.query else "")))
    u = urlparse(respuesta.url)
    cadena.append((respuesta.status, u.path + (f"?{u.query}" if u.query else "")))
    return cadena


def ruta_de(page) -> str:
    u = urlparse(page.url)
    return u.path


def rellenar_login(page, cfg: Config, usuario: str, clave: str, *, siguiente: str = "/") -> None:
    """Abre /login y escribe usuario y contraseña, sin enviar."""
    page.goto(cfg.url(f"/login?next={siguiente}"), wait_until="domcontentloaded")
    page.fill("#username", usuario)
    page.fill("#password", clave)


def enviar_login(page):
    """Pulsa el botón visible y devuelve la respuesta del POST /login."""
    with page.expect_response(
        lambda r: r.request.method == "POST" and urlparse(r.url).path == "/login"
    ) as info:
        page.click("#login-submit")
    respuesta = info.value
    page.wait_for_load_state("domcontentloaded")
    return respuesta


def iniciar_sesion(page, cfg: Config, cuenta: dict, *, siguiente: str = "/"):
    """Inicia sesión como lo haría una persona. Devuelve la respuesta del POST."""
    rellenar_login(page, cfg, cuenta["username"], cuenta["password"], siguiente=siguiente)
    return enviar_login(page)


def fetch_en_pagina(page, metodo: str, ruta: str, *, formulario: Optional[dict] = None) -> dict:
    """``fetch`` ejecutado DENTRO de la página: usa la pila de red, las cookies
    y la política de mismo origen del navegador, no un cliente HTTP aparte."""
    return page.evaluate(
        """async ([metodo, ruta, formulario]) => {
            const opciones = {method: metodo, credentials: 'same-origin', redirect: 'follow'};
            if (formulario) {
                opciones.headers = {'Content-Type': 'application/x-www-form-urlencoded'};
                opciones.body = new URLSearchParams(formulario).toString();
            }
            const r = await fetch(ruta, opciones);
            const texto = await r.text();
            return {estado: r.status, url: r.url, redirigida: r.redirected,
                    tipo: r.headers.get('content-type') || '', texto: texto.slice(0, 4000)};
        }""",
        [metodo, ruta, formulario],
    )


def enlaces_de_navegacion(page) -> list[str]:
    """Nombres de ruta (``data-nav``) que la barra superior ofrece ahora."""
    return page.eval_on_selector_all("header.topbar nav a[data-nav]", "els => els.map(e => e.dataset.nav)")


def texto_visible(page, selector: str = "body") -> str:
    return " ".join(page.inner_text(selector).split())
