"""Agregador de checks: construye la configuración y ejecuta los componentes."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from app import config
from app.auth.config import DEFAULT_AUTH_DB_PATH as _AUTH_DB_PATH_DEFAULT
from app.health import checks
from app.health.models import ComponentResult, HealthReport, HealthStatus


def _gob(name: str, default: Optional[str] = None) -> Optional[str]:
    """Lectura GOBERNADA para las claves de esta familia que la plantilla
    (`viewer/.env.example`) ofrece como configurables por `.env`
    (S9K_NEO4J_*, S9K_AUTH_ENABLED, S9K_AUTH_DB_PATH, S9K_JOBS_DB): pasa por
    `config.effective_env_value`, la MISMA autoridad que ya usa el resto de
    la app, en vez de leer `os.environ` a pelo. Sin esto, un operador que
    declara estas claves sólo en `.env` (sin exportarlas) obtiene un
    healthcheck que audita Neo4j/auth/jobs equivocados frente a los que la
    aplicación usa de verdad — la MISMA firma del defecto de este corte,
    aquí en el healthcheck en vez del catálogo de fuentes.

    Las demás claves de `build_default_config` (S9K_OLLAMA_*,
    S9K_RCLONE_MOUNT, S9K_EXTERNAL_*, S9K_HEALTH_*, S9K_BACKUP_*) NO están en
    la plantilla y siguen leyendo `os.environ` directamente a proposito: son
    parametros operativos de esta unidad systemd, declarados sólo por
    entorno (`EnvironmentFile=`), no ofrecidos como configurables de `.env`.
    """
    valor = config.effective_env_value(name)
    return valor if valor is not None else default


def _gob_ruta(name: str, default: Optional[str]) -> Optional[str]:
    """Como `_gob`, pero para una RUTA cuya propia plantilla la trae en
    blanco (`S9K_AUTH_DB_PATH=`, línea activa de `viewer/.env.example`).

    PRESENTE PERO VACÍA NO ES UN VALOR: `AuthSettings._resolver_ruta_por_
    defecto` trata esa cadena vacía como AUSENCIA y cae a
    `DEFAULT_AUTH_DB_PATH`. `_gob` a secas (`valor is not None`) no lo hace:
    con la plantilla literal devolvería `''`, y el healthcheck auditaría una
    base de datos distinta de la que `AuthSettings` resuelve de verdad — la
    MISMA firma del defecto que `_gob` existe para eliminar, aquí por una
    clave PRESENTE en vez de ausente.
    """
    valor = config.effective_env_value(name)
    if valor is not None and valor.strip():
        return valor
    return default


def _env_int(name: str, default: int) -> int:
    """Entero de entorno tolerante: un valor mal escrito no tumba el healthcheck."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _read_password_file(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    try:
        return Path(path).read_text(encoding="utf-8").strip() or None
    except Exception:
        return None


#: Variables de la raiz de copias, por precedencia: `S9K_BACKUP_ROOT` manda;
#: `S9K_BACKUP_DIR` es el nombre antiguo y se sigue aceptando.
VARIABLES_DE_COPIAS = ("S9K_BACKUP_ROOT", "S9K_BACKUP_DIR")


def raiz_de_copias(env: Optional[Dict[str, str]] = None) -> tuple:
    """`(valor, variable)` de la raiz de copias que usa el control de salud.

    UNA sola regla, la que usa `build_default_config`, para que quien tenga
    que ENSEÑARLA (la pantalla de configuracion) diga el valor y el nombre de
    la variable que de verdad lo dio. Se lee del ENTORNO del proceso: es un
    parametro operativo de la unidad, declarado por `EnvironmentFile=`, no
    un ajuste de `.env` (ver `_gob`). `(None, None)` si no hay ninguna.
    """
    entorno = os.environ if env is None else env
    for variable in VARIABLES_DE_COPIAS:
        valor = entorno.get(variable)
        if valor:
            return valor, variable
    return None, None


def build_default_config() -> Dict[str, Any]:
    """Config de checks a partir del entorno (sin exponer secretos aguas abajo)."""
    neo4j_pw = _gob("S9K_NEO4J_PASSWORD") or _read_password_file(
        _gob("S9K_NEO4J_PASSWORD_FILE"))
    auth_enabled = (_gob("S9K_AUTH_ENABLED", "false") or "false").lower() == "true"
    return {
        "viewer": {"base_url": os.environ.get("S9K_HEALTH_VIEWER_URL", "http://127.0.0.1:8088")},
        "neo4j": {
            "uri": _gob("S9K_NEO4J_URI", "bolt://127.0.0.1:7687"),
            "user": _gob("S9K_NEO4J_USER", "neo4j"),
            "password": neo4j_pw,
        },
        "ollama": {"base_url": os.environ.get("S9K_OLLAMA_URL"),
                   "required_model": os.environ.get("S9K_OLLAMA_MODEL")},
        "nextcloud_rclone": {"mountpoint": os.environ.get("S9K_RCLONE_MOUNT")},
        "job_store": {"db_path": _gob("S9K_JOBS_DB")},
        "auth_db": {
            "db_path": _gob_ruta("S9K_AUTH_DB_PATH", _AUTH_DB_PATH_DEFAULT),
            "enabled": auth_enabled,
        },
        "external_ai": {"enabled": os.environ.get("S9K_EXTERNAL_AI_ENABLED", "false").lower() == "true"},
        "burst": {"enabled": os.environ.get("S9K_EXTERNAL_PROCESSING_ENABLED", "false").lower() == "true"},
        "filesystem": {"path": os.environ.get("S9K_HEALTH_DISK_PATH", "/")},
        "backups": {
            # S9K_BACKUP_DIR es el nombre antiguo; se sigue aceptando.
            "backup_root": raiz_de_copias()[0],
            "warn_age_hours": _env_int("S9K_BACKUP_WARN_AGE_HOURS", checks.BACKUP_WARN_AGE_HOURS),
            "max_age_hours": _env_int("S9K_BACKUP_MAX_AGE_HOURS", checks.BACKUP_MAX_AGE_HOURS),
            "max_scan_depth": _env_int("S9K_BACKUP_MAX_SCAN_DEPTH", checks.BACKUP_MAX_SCAN_DEPTH),
        },
        "systemd": {"units": [u for u in os.environ.get(
            "S9K_HEALTH_UNITS", "s9-knowledge-viewer.service").split(",") if u]},
        "state_validation": {"units": [u for u in os.environ.get(
            "S9K_HEALTH_STATE_UNITS",
            "s9-knowledge-viewer.service,s9-knowledge-worker.service").split(",") if u]},
        # Criterio 7 (H-06/H-08): la boveda externa, por la MISMA lectura gobernada que el
        # catalogo de fuentes (entorno > .env). Opcional: nunca UNHEALTHY.
        "vault": {"vault_root": _gob("S9K_VAULT_ROOT"),
                  "require_mount": _gob("S9K_VAULT_REQUIRE_MOUNT")},
        # F-1/F-3: el OCR local del WORKER. No se leen aqui las variables del
        # visor: `check_ocr` lee el entorno vivo de la unidad del worker y lo
        # resuelve con la misma funcion que el worker (o dice «no verificable»).
        "ocr": {"unidad": os.environ.get("S9K_HEALTH_WORKER_UNIT",
                                         "s9-knowledge-worker.service")},
    }


# Registro nombre-de-componente -> callable(config_section) -> ComponentResult
_REGISTRY: Dict[str, Callable[[Dict[str, Any]], ComponentResult]] = {
    "viewer": lambda c: checks.check_viewer(**c),
    "neo4j": lambda c: checks.check_neo4j(**c),
    "ollama": lambda c: checks.check_ollama(**c),
    "nextcloud_rclone": lambda c: checks.check_nextcloud_rclone(**c),
    "job_store": lambda c: checks.check_job_store(**c),
    "auth_db": lambda c: checks.check_auth_db(**c),
    "external_ai": lambda c: checks.check_external_ai(**c),
    "burst": lambda c: checks.check_burst(**c),
    "filesystem": lambda c: checks.check_filesystem(**c),
    "backups": lambda c: checks.check_backups(**c),
    "systemd": lambda c: checks.check_systemd(**c),
    # C-6 (H-06/H-08 ronda 2): la excepcion de tests no entra en el entorno efectivo.
    "state_validation": lambda c: checks.check_state_validation(**c),
    # Contrato B-1: STATE_RUNTIME = lo observado del state root en ejecucion (UNKNOWN si no medible).
    "state_runtime": lambda c: checks.check_state_runtime(**c),
    # Criterio 7 (H-06/H-08): VAULT AVAILABLE / READ_ONLY / UNAVAILABLE / UNMEASURABLE (opcional).
    "vault": lambda c: checks.check_vault(**c),
    # F-1/F-3: OCR local (Tesseract + idioma + pdftoppm). DEGRADED si falta.
    "ocr": lambda c: checks.check_ocr(**c),
}

COMPONENT_NAMES: List[str] = list(_REGISTRY.keys())


def run_component(name: str, config: Optional[Dict[str, Any]] = None) -> ComponentResult:
    if name not in _REGISTRY:
        raise KeyError(name)
    config = config or build_default_config()
    try:
        return _REGISTRY[name](config.get(name, {}))
    except Exception as exc:  # un check nunca debe tumbar el agregador
        return ComponentResult(name, HealthStatus.UNKNOWN,
                               message="check fallido: %s" % type(exc).__name__)


def run_report(config: Optional[Dict[str, Any]] = None,
               only: Optional[List[str]] = None) -> HealthReport:
    config = config or build_default_config()
    names = only or COMPONENT_NAMES
    return HealthReport(components=[run_component(n, config) for n in names])
