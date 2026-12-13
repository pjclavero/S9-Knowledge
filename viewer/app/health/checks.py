"""Checks de componentes. Todos son de SOLO LECTURA.

Cada función devuelve un ``ComponentResult``. Ningún check reinicia servicios,
escribe en Neo4j, ni expone secretos. Los fallos degradan el estado en vez de
lanzar excepciones.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.health.models import ComponentResult, HealthStatus

DISK_WARNING_PCT = 80
DISK_CRITICAL_PCT = 90
# Un job 'running' mas antiguo que esto se considera atascado (segundos).
JOB_STUCK_SECONDS = 3600
JOB_MAX_ATTEMPTS = 5

# Backups. El aviso a 26h cubre un backup diario con margen para que un retraso
# normal no pinte DEGRADED; a 48h ya es un fallo operativo real.
BACKUP_WARN_AGE_HOURS = 26
BACKUP_MAX_AGE_HOURS = 48
# Los conjuntos cuelgan directamente de la raiz: 2 niveles bastan y acotan el
# escaneo para que el check no recorra un arbol grande.
BACKUP_MAX_SCAN_DEPTH = 2


class _Timer:
    def __enter__(self):
        self._t0 = time.perf_counter()
        self._t1 = None
        return self

    def __exit__(self, *a):
        self._t1 = time.perf_counter()

    @property
    def ms(self) -> float:
        end = self._t1 if self._t1 is not None else time.perf_counter()
        return round((end - self._t0) * 1000, 2)


def _result(component, status, message="", details=None, latency_ms=None):
    return ComponentResult(component=component, status=status, message=message,
                           details=details or {}, latency_ms=latency_ms)


# ---------------------------------------------------------------------------
# Visor
# ---------------------------------------------------------------------------

def check_viewer(base_url: str = "http://127.0.0.1:8088", timeout: float = 5.0,
                 version: Optional[str] = None) -> ComponentResult:
    try:
        import httpx
    except Exception:  # pragma: no cover
        return _result("viewer", HealthStatus.UNKNOWN, "httpx no disponible")
    with _Timer() as t:
        try:
            r = httpx.get(base_url + "/api/status", timeout=timeout,
                          headers={"accept": "application/json"})
            code = r.status_code
        except Exception as exc:
            return _result("viewer", HealthStatus.UNHEALTHY,
                           "sin respuesta HTTP: %s" % type(exc).__name__, latency_ms=t.ms)
    # 200 (auth off) o 401 (auth on) significan que el proceso responde.
    ok = code in (200, 401)
    return _result("viewer", HealthStatus.HEALTHY if ok else HealthStatus.DEGRADED,
                   "HTTP %d" % code, {"http_status": code, "version": version}, latency_ms=t.ms)


# ---------------------------------------------------------------------------
# Neo4j (solo lectura: RETURN 1 + metricas)
# ---------------------------------------------------------------------------

def check_neo4j(uri: str, user: str, password: Optional[str], timeout: float = 5.0) -> ComponentResult:
    if not password:
        return _result("neo4j", HealthStatus.UNKNOWN, "sin credencial (no verificado)")
    try:
        from neo4j import GraphDatabase
    except Exception:  # pragma: no cover
        return _result("neo4j", HealthStatus.UNKNOWN, "driver neo4j no disponible")
    with _Timer() as t:
        driver = None
        try:
            driver = GraphDatabase.driver(uri, auth=(user, password),
                                          connection_timeout=timeout)
            with driver.session() as s:
                one = s.run("RETURN 1 AS ok").single()["ok"]
                nodes = s.run("MATCH (n) RETURN count(n) AS c").single()["c"]
                rels = s.run("MATCH ()-[r]->() RETURN count(r) AS c").single()["c"]
            status = HealthStatus.HEALTHY if one == 1 else HealthStatus.DEGRADED
            return _result("neo4j", status, "conectado",
                           {"nodes": nodes, "relationships": rels}, latency_ms=t.ms)
        except Exception as exc:
            return _result("neo4j", HealthStatus.UNHEALTHY,
                           "error de conexion: %s" % type(exc).__name__, latency_ms=t.ms)
        finally:
            if driver is not None:
                try:
                    driver.close()
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Ollama (endpoint + modelo presente; sin inferencia pesada)
# ---------------------------------------------------------------------------

def check_ollama(base_url: Optional[str], required_model: Optional[str] = None,
                 timeout: float = 5.0) -> ComponentResult:
    if not base_url:
        return _result("ollama", HealthStatus.UNKNOWN, "no configurado")
    try:
        import httpx
    except Exception:  # pragma: no cover
        return _result("ollama", HealthStatus.UNKNOWN, "httpx no disponible")
    with _Timer() as t:
        try:
            r = httpx.get(base_url.rstrip("/") + "/api/tags", timeout=timeout)
            if r.status_code != 200:
                return _result("ollama", HealthStatus.DEGRADED, "HTTP %d" % r.status_code,
                               latency_ms=t.ms)
            models = [m.get("name", "") for m in r.json().get("models", [])]
        except Exception as exc:
            return _result("ollama", HealthStatus.UNHEALTHY,
                           "sin respuesta: %s" % type(exc).__name__, latency_ms=t.ms)
    if required_model and not any(required_model in m for m in models):
        return _result("ollama", HealthStatus.DEGRADED,
                       "modelo requerido ausente", {"models": len(models)}, latency_ms=t.ms)
    return _result("ollama", HealthStatus.HEALTHY, "endpoint accesible",
                   {"models": len(models)}, latency_ms=t.ms)


# ---------------------------------------------------------------------------
# Nextcloud / rclone mount (no crea ni borra ficheros)
# ---------------------------------------------------------------------------

def check_nextcloud_rclone(mountpoint: Optional[str], timeout: float = 5.0) -> ComponentResult:
    if not mountpoint:
        return _result("nextcloud_rclone", HealthStatus.UNKNOWN, "no configurado")
    p = Path(mountpoint)
    if not p.exists():
        return _result("nextcloud_rclone", HealthStatus.UNHEALTHY, "mountpoint no existe")
    with _Timer() as t:
        try:
            is_mount = os.path.ismount(str(p))
            listing = os.listdir(str(p))
        except Exception as exc:
            return _result("nextcloud_rclone", HealthStatus.UNHEALTHY,
                           "no legible: %s" % type(exc).__name__, latency_ms=t.ms)
    if not is_mount:
        return _result("nextcloud_rclone", HealthStatus.DEGRADED,
                       "la ruta existe pero NO es un montaje", latency_ms=t.ms)
    if not listing:
        return _result("nextcloud_rclone", HealthStatus.DEGRADED,
                       "montaje vacio o desconectado", latency_ms=t.ms)
    return _result("nextcloud_rclone", HealthStatus.HEALTHY, "montaje legible",
                   {"entries": len(listing)}, latency_ms=t.ms)


# ---------------------------------------------------------------------------
# Job store (SQLite): accesible, jobs atascados, reintentos excesivos
# ---------------------------------------------------------------------------

def check_job_store(db_path: Optional[str], stuck_seconds: int = JOB_STUCK_SECONDS,
                    max_attempts: int = JOB_MAX_ATTEMPTS) -> ComponentResult:
    if not db_path:
        return _result("job_store", HealthStatus.UNKNOWN, "no configurado")
    if not Path(db_path).exists():
        return _result("job_store", HealthStatus.UNKNOWN, "jobs.db no existe")
    with _Timer() as t:
        try:
            con = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True, timeout=3)
            cols = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
            total = con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
            running = con.execute(
                "SELECT COUNT(*) FROM jobs WHERE status='running'").fetchone()[0]
            attempts_col = "attempts" if "attempts" in cols else (
                "attempt" if "attempt" in cols else None)
            excessive = 0
            if attempts_col:
                excessive = con.execute(
                    "SELECT COUNT(*) FROM jobs WHERE %s > ?" % attempts_col,
                    (max_attempts,)).fetchone()[0]
            con.close()
        except Exception as exc:
            return _result("job_store", HealthStatus.UNHEALTHY,
                           "SQLite no accesible: %s" % type(exc).__name__, latency_ms=t.ms)
    status = HealthStatus.HEALTHY
    msgs = []
    if excessive:
        status = HealthStatus.DEGRADED
        msgs.append("%d jobs con reintentos excesivos" % excessive)
    return _result("job_store", status, "; ".join(msgs) or "accesible",
                   {"total": total, "running": running, "excessive_retries": excessive},
                   latency_ms=t.ms)


# ---------------------------------------------------------------------------
# Auth DB: accesible, esquema, al menos un admin activo, sesiones expiradas
# ---------------------------------------------------------------------------

def check_auth_db(db_path: Optional[str], enabled: bool = True) -> ComponentResult:
    if not enabled:
        return _result("auth_db", HealthStatus.UNKNOWN, "auth desactivada")
    if not db_path or not Path(db_path).exists():
        return _result("auth_db", HealthStatus.UNHEALTHY, "auth.db no existe con auth activa")
    with _Timer() as t:
        try:
            con = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True, timeout=3)
            tables = {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            required = {"users", "sessions", "audit_events"}
            if not required.issubset(tables):
                con.close()
                return _result("auth_db", HealthStatus.UNHEALTHY,
                               "esquema incompleto", latency_ms=t.ms)
            admins = con.execute(
                "SELECT COUNT(*) FROM users WHERE role='admin' AND is_active=1").fetchone()[0]
            expired = con.execute(
                "SELECT COUNT(*) FROM sessions WHERE revoked_at IS NULL "
                "AND expires_at < datetime('now')").fetchone()[0]
            con.close()
        except Exception as exc:
            return _result("auth_db", HealthStatus.UNHEALTHY,
                           "no accesible: %s" % type(exc).__name__, latency_ms=t.ms)
    if admins == 0:
        return _result("auth_db", HealthStatus.UNHEALTHY, "sin admin activo",
                       {"active_admins": 0}, latency_ms=t.ms)
    status = HealthStatus.DEGRADED if expired > 50 else HealthStatus.HEALTHY
    return _result("auth_db", status, "ok",
                   {"active_admins": admins, "expired_sessions": expired}, latency_ms=t.ms)


# ---------------------------------------------------------------------------
# External AI / Burst: desactivados por defecto
# ---------------------------------------------------------------------------

def check_external_ai(enabled: bool = False) -> ComponentResult:
    return _result("external_ai",
                   HealthStatus.HEALTHY if not enabled else HealthStatus.DEGRADED,
                   "desactivado (modo sombra)" if not enabled else "activado",
                   {"enabled": enabled})


def check_burst(enabled: bool = False) -> ComponentResult:
    return _result("burst",
                   HealthStatus.HEALTHY if not enabled else HealthStatus.DEGRADED,
                   "desactivado; mock disponible" if not enabled else "activado",
                   {"enabled": enabled, "mock_available": True})


# ---------------------------------------------------------------------------
# Filesystem (disco)
# ---------------------------------------------------------------------------

def check_filesystem(path: str = "/", warning_pct: int = DISK_WARNING_PCT,
                     critical_pct: int = DISK_CRITICAL_PCT) -> ComponentResult:
    with _Timer() as t:
        try:
            usage = shutil.disk_usage(path)
        except Exception as exc:
            return _result("filesystem", HealthStatus.UNKNOWN,
                           "no medible: %s" % type(exc).__name__, latency_ms=t.ms)
    pct = round(usage.used / usage.total * 100, 1)
    if pct >= critical_pct:
        status = HealthStatus.UNHEALTHY
    elif pct >= warning_pct:
        status = HealthStatus.DEGRADED
    else:
        status = HealthStatus.HEALTHY
    return _result("filesystem", status, "uso %.1f%%" % pct,
                   {"used_pct": pct, "free_gb": round(usage.free / 1e9, 1)}, latency_ms=t.ms)


# ---------------------------------------------------------------------------
# Backups: ultimo backup, antiguedad
# ---------------------------------------------------------------------------

def _is_backup_set(d: Path) -> bool:
    """Un conjunto de backup es un directorio con al menos una base .db dentro."""
    try:
        return any(p.is_file() and p.suffix == ".db" for p in d.iterdir())
    except OSError:
        return False


def _find_backup_sets(root: Path, max_depth: int) -> List[Path]:
    """Busca conjuntos de backup hasta `max_depth` niveles.

    El layout real los guarda como DIRECTORIOS (pre-deploy-<ts>/auth.db, ...),
    no como ficheros sueltos en la raiz: mirar solo el primer nivel con
    `is_file()` daba siempre 'sin backups' y un UNHEALTHY falso.
    """
    found: List[Path] = []
    if _is_backup_set(root):
        found.append(root)

    def walk(d: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            entries = sorted(d.iterdir())
        except OSError:
            return
        for p in entries:
            if p.is_symlink() or not p.is_dir():
                continue
            if _is_backup_set(p):
                found.append(p)
            else:
                walk(p, depth + 1)

    walk(root, 1)
    return found


def _set_mtime(d: Path) -> float:
    """Edad del conjunto medida por sus FICHEROS, no por el directorio.

    El mtime del directorio cambia en cuanto alguien crea un fichero dentro
    (p.ej. un -shm de SQLite), y eso rejuvenece un backup rancio: justo el error
    que debe detectar. Los ficheros conservan la fecha real de la copia.
    """
    try:
        mtimes = [p.stat().st_mtime for p in d.iterdir() if p.is_file()]
    except OSError:
        mtimes = []
    if not mtimes:
        try:
            return d.stat().st_mtime
        except OSError:
            return 0.0
    return max(mtimes)


def _pending_wal(d: Path) -> List[str]:
    """Un -wal con datos significa que la copia no se cerro limpiamente."""
    problems = []
    for p in d.iterdir():
        if p.is_file() and p.name.endswith("-wal"):
            try:
                if p.stat().st_size > 0:
                    problems.append(f"{p.name} con datos sin consolidar")
            except OSError:
                continue
    return problems


def _sqlite_integrity_ro(path: Path) -> Optional[str]:
    """integrity_check sin escribir NADA. None = ok; str = motivo del fallo.

    `mode=ro` NO basta: ante una base en modo WAL, SQLite crea los ficheros
    -shm/-wal aunque solo vaya a leer, y eso ensucia el conjunto y altera el
    mtime del directorio. `immutable=1` promete que el fichero no cambia, con lo
    que SQLite se salta el WAL y no crea nada.

    A cambio, immutable ignora un -wal pendiente. Es correcto aqui porque un
    backup es estatico y se genera con la API .backup (que no deja WAL); si
    apareciera un -wal con datos, se reporta aparte en _pending_wal().
    """
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True, timeout=5)
    except sqlite3.Error as e:
        return f"no se pudo abrir: {e}"
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        return None if row and row[0] == "ok" else f"integrity_check: {row[0] if row else 'sin salida'}"
    except sqlite3.Error as e:
        return f"integrity_check fallo: {e}"
    finally:
        conn.close()


def _verify_checksums(d: Path) -> tuple[Optional[bool], str]:
    """Verifica el fichero de sumas del conjunto, si lo hay.

    Devuelve (None, motivo) si no hay ninguno; (True/False, detalle) si lo hay.
    Los nombres varian segun quien creo el backup (SHA256SUMS, checksums.sha256).
    """
    sums = None
    for name in ("SHA256SUMS", "checksums.sha256", "sha256sums.txt"):
        if (d / name).is_file():
            sums = d / name
            break
    if sums is None:
        return None, "sin fichero de sumas"
    try:
        lines = sums.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as e:
        return False, f"sumas ilegibles: {e}"

    checked = 0
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        expected, name = parts[0], parts[1].lstrip("*").strip()
        target = d / name
        if not target.is_file():
            continue  # el fichero pudo no formar parte de este conjunto
        h = hashlib.sha256()
        try:
            with target.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    h.update(chunk)
        except OSError as e:
            return False, f"no se pudo leer {name}: {e}"
        if h.hexdigest() != expected:
            return False, f"checksum incorrecto en {name}"
        checked += 1
    if checked == 0:
        return None, "fichero de sumas sin entradas aplicables"
    return True, f"{checked} checksums verificados"


def _is_sensitive(name: str) -> bool:
    """Miembros que portan datos o secretos y exigen 0600."""
    low = name.lower()
    return low.endswith(".db") or ".env" in low or "secret" in low or "password" in low


def _insecure_members(d: Path) -> List[str]:
    """Permisos y symlinks del conjunto.

    El control que de verdad protege es el del DIRECTORIO: si es 0700, nadie
    salvo root entra. Dentro solo se exige 0600 a lo sensible (bases, .env):
    exigirselo a todo marcaba como inseguras copias de unidades systemd y
    manifiestos .md, que no son secretos -> otro falso UNHEALTHY.
    """
    problems: List[str] = []
    try:
        st = d.stat()
    except OSError as e:
        return [f"{d.name}: {e}"]
    if st.st_mode & 0o077:
        problems.append(f"el directorio {d.name}/ es accesible a terceros "
                        f"({oct(st.st_mode & 0o777)})")
    try:
        entries = list(d.iterdir())
    except OSError as e:
        return problems + [f"{d.name}: {e}"]
    for p in entries:
        if p.is_symlink():
            problems.append(f"symlink inesperado: {p.name}")
            continue
        try:
            pst = p.stat()
        except OSError:
            continue
        if p.is_file() and _is_sensitive(p.name) and pst.st_mode & 0o077:
            problems.append(f"{p.name} con permisos {oct(pst.st_mode & 0o777)}")
    return problems


def check_backups(backup_root: Optional[str] = None,
                  warn_age_hours: int = BACKUP_WARN_AGE_HOURS,
                  max_age_hours: int = BACKUP_MAX_AGE_HOURS,
                  max_scan_depth: int = BACKUP_MAX_SCAN_DEPTH,
                  backup_dir: Optional[str] = None) -> ComponentResult:
    """Valida el backup mas reciente. SOLO LECTURA: no crea, borra ni modifica nada.

    Encontrar un directorio no basta para declarar HEALTHY: se valida contenido,
    integridad SQLite, sumas, edad y permisos.
    """
    root_str = backup_root or backup_dir  # backup_dir: nombre antiguo, se acepta
    if not root_str:
        return _result("backups", HealthStatus.UNKNOWN, "no configurado")
    root = Path(root_str)
    if not root.exists():
        return _result("backups", HealthStatus.UNHEALTHY, "la raiz de backups no existe",
                       {"root": str(root)})
    if not os.access(root, os.R_OK | os.X_OK):
        return _result("backups", HealthStatus.UNKNOWN, "raiz de backups inaccesible",
                       {"root": str(root)})

    with _Timer() as t:
        sets = _find_backup_sets(root, max_scan_depth)
    if not sets:
        return _result("backups", HealthStatus.UNHEALTHY, "sin conjuntos de backup",
                       {"root": str(root), "scan_depth": max_scan_depth}, latency_ms=t.ms)

    latest = max(sets, key=_set_mtime)
    age_h = round((time.time() - _set_mtime(latest)) / 3600, 1)
    meta: Dict[str, Any] = {"root": str(root), "sets": len(sets), "latest": latest.name,
                            "age_hours": age_h}

    problems: List[str] = []

    # Manifiesto, si el conjunto lo trae.
    manifest = latest / "manifest.json"
    if manifest.is_file():
        try:
            meta["manifest"] = bool(json.loads(manifest.read_text(encoding="utf-8")))
        except (ValueError, OSError) as e:
            problems.append(f"manifiesto invalido: {e}")

    # Bases SQLite: deben existir, no estar vacias y pasar integrity_check.
    dbs = sorted(p for p in latest.iterdir() if p.is_file() and p.suffix == ".db")
    meta["dbs"] = [p.name for p in dbs]
    if not dbs:
        problems.append("el conjunto no contiene ninguna base")
    for db in dbs:
        if db.stat().st_size == 0:
            problems.append(f"{db.name} vacia (0 bytes)")
            continue
        err = _sqlite_integrity_ro(db)
        if err:
            problems.append(f"{db.name}: {err}")

    ok_sums, sums_detail = _verify_checksums(latest)
    meta["checksums"] = sums_detail
    if ok_sums is False:
        problems.append(sums_detail)

    problems.extend(_pending_wal(latest))

    insecure = _insecure_members(latest)
    if insecure:
        problems.extend(insecure)

    if problems:
        return _result("backups", HealthStatus.UNHEALTHY,
                       "backup mas reciente no valido: " + "; ".join(problems[:3]),
                       {**meta, "problems": problems}, latency_ms=t.ms)

    if age_h > max_age_hours:
        return _result("backups", HealthStatus.UNHEALTHY,
                       "backup valido pero rancio: hace %.1fh (max %dh)" % (age_h, max_age_hours),
                       meta, latency_ms=t.ms)
    if age_h > warn_age_hours:
        return _result("backups", HealthStatus.DEGRADED,
                       "backup valido pero antiguo: hace %.1fh (aviso %dh)" % (age_h, warn_age_hours),
                       meta, latency_ms=t.ms)
    return _result("backups", HealthStatus.HEALTHY,
                   "backup validado hace %.1fh" % age_h, meta, latency_ms=t.ms)


# ---------------------------------------------------------------------------
# systemd: servicios activos (no reinicia)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# STATE_RUNTIME (contrato del operador B-1): lo OBSERVADO en ejecucion, no la validacion
# ---------------------------------------------------------------------------

def check_state_runtime() -> ComponentResult:
    """STATE_RUNTIME: inspeccion REAL del state root en ejecucion. SOLO LECTURA.

    Distinta de ``state_validation`` (que solo dice si la validacion de arranque esta activa).
    Usa la MISMA inspeccion que el arranque (``inspect_state`` + ``inspect_effective_access``
    de la autoridad: existencia, tipo, dueño, modo, ACL y acceso efectivo de lo declarado)
    sobre el state root y las rutas EFECTIVAS del entorno de este proceso. Solo es medible
    como el usuario de servicio (el dueño esperado y el acceso efectivo son los suyos): con
    otra identidad, o si algo no se puede leer, es UNKNOWN (no medido), nunca OK por defecto.
    Hallazgos reales -> UNHEALTHY (el servicio no volveria a arrancar).
    """
    from app import service_identity  # noqa: PLC0415

    ss = service_identity.service_state()
    with _Timer() as t:
        try:
            uid, gid = ss.expected_ids()
            if uid is None or os.geteuid() != uid:
                return _result("state_runtime", HealthStatus.UNKNOWN,
                               "STATE_RUNTIME UNKNOWN: no medido: este proceso no corre como %s "
                               "(el dueño y el acceso efectivo que se miden son los suyos)"
                               % ss.SERVICE_USER, {"state_runtime": "UNKNOWN"}, latency_ms=t.ms)
            raiz = ss.effective_state_root(os.environ)
            rutas, faltan = ss.effective_paths(os.environ, role="viewer")
            viol = list(faltan) + list(ss.inspect_state(raiz, uid=uid, gid=gid, declared=rutas))
            viol += list(ss.inspect_effective_access(raiz, rutas))
        except Exception as exc:  # noqa: BLE001 - no medido, nunca OK
            return _result("state_runtime", HealthStatus.UNKNOWN,
                           "STATE_RUNTIME UNKNOWN: no medido (%s)" % type(exc).__name__,
                           {"state_runtime": "UNKNOWN"}, latency_ms=t.ms)
    if viol:
        textos = [v.message() for v in viol]
        return _result("state_runtime", HealthStatus.UNHEALTHY,
                       "STATE_RUNTIME FAIL: %d hallazgo(s) en el state root: %s"
                       % (len(textos), "; ".join(textos[:5])),
                       {"state_runtime": "FAIL", "hallazgos": textos}, latency_ms=t.ms)
    return _result("state_runtime", HealthStatus.HEALTHY,
                   "STATE_RUNTIME OK: state root inspeccionado como %s (tipo, dueño, modo, ACL y "
                   "acceso efectivo de %d ruta(s) declarada(s))" % (ss.SERVICE_USER, len(rutas)),
                   {"state_runtime": "OK", "rutas": len(rutas)}, latency_ms=t.ms)


# ---------------------------------------------------------------------------
# Boveda externa (H-06/H-08, criterio 7 del operador): EXTERNAL OPERATOR CONTENT
# ---------------------------------------------------------------------------
#: Estados de la boveda. Es una dependencia OPCIONAL: READ_ONLY y UNAVAILABLE se
#: informan (DEGRADED como mucho) y NUNCA ponen UNHEALTHY la salud global ni
#: bloquean el arranque (la comprobacion de arranque solo mira el STATE ROOT).
VAULT_AVAILABLE = "AVAILABLE"
VAULT_READ_ONLY = "READ_ONLY"
VAULT_UNAVAILABLE = "UNAVAILABLE"
_VAULT_ORDEN = {VAULT_AVAILABLE: 0, VAULT_READ_ONLY: 1, VAULT_UNAVAILABLE: 2}
#: B-1 (revision acotada n.º 3): el proceso que mide NO ve la boveda como el visor. La unidad
#: del healthcheck periodico corre con `ProtectSystem=strict` + `ReadWritePaths` solo del state
#: + `ProtectHome=true`: dentro de ese sandbox toda boveda fuera del state es de solo lectura o
#: invisible AUNQUE el visor la escriba, y `os.access` diria READ_ONLY/UNAVAILABLE en falso.
#: La unidad lo DECLARA con esta variable (un gate la ata a la presencia del sandbox en la
#: unidad canonica; no va en viewer.env, asi que el visor no la hereda): el check no mide, lo
#: dice (UNMEASURABLE) y no degrada. El estado real lo da el visor (/admin/health), sin sandbox.
#: Contrato del operador (B-1): VAULT_HEALTH = AVAILABLE | READ_ONLY | UNAVAILABLE | UNMEASURABLE.
VAULT_UNMEASURABLE = "UNMEASURABLE"
VAULT_MEDICION_ENV = "S9K_HEALTH_VAULT_MEDICION"
VAULT_MEDICION_SANDBOX = "no-medible-sandbox"


def _acceso(p: Path, modo: int) -> bool:
    """Permiso EFECTIVO por `os.access` (sin abrir ni crear nada en la boveda)."""
    try:
        if os.access in os.supports_effective_ids:
            return os.access(str(p), modo, effective_ids=True)
        return os.access(str(p), modo)
    except OSError:
        return False


def _estado_carpeta_de_juego(carpeta: Path, nombre_perfil: str) -> tuple:
    """(estado, motivo) de UNA carpeta de juego: el perfil si existe; si no, la carpeta.

    Escribir el perfil exige la carpeta escribible (reemplazo atomico del perfil propio o
    respaldo del ajeno) Y el perfil escribible si ya existe: es la misma precondicion que
    `vault_writer` comprueba antes de escribir.
    """
    perfil = carpeta / nombre_perfil
    if os.path.islink(str(perfil)):
        return VAULT_READ_ONLY, "el perfil es un enlace simbolico (el escritor lo rechaza)"
    hay_perfil = os.path.lexists(str(perfil))
    if not _acceso(carpeta, os.R_OK | os.X_OK) or (hay_perfil and not _acceso(perfil, os.R_OK)):
        return VAULT_UNAVAILABLE, "ilegible por el usuario del proceso"
    if not _acceso(carpeta, os.W_OK | os.X_OK):
        return VAULT_READ_ONLY, "la carpeta no es escribible por el usuario del proceso"
    if hay_perfil and not _acceso(perfil, os.W_OK):
        return VAULT_READ_ONLY, "%s no es escribible por el usuario del proceso" % nombre_perfil
    return VAULT_AVAILABLE, "escribible segun permisos" if hay_perfil else "sin perfil aun; carpeta escribible segun permisos"


def _sondear_boveda(raiz_txt: str, require_mount: Optional[str]) -> tuple:
    """Sondeo de SOLO LECTURA (puede bloquearse en un montaje de red caido): (estado, motivo,
    carpetas, configurada). Lo llama `_sondear_con_limite`, nunca el hilo del visor directamente."""
    from app import sources_catalog, vault_mount  # noqa: PLC0415

    nombre_perfil = sources_catalog.NOMBRE_PERFIL
    if not raiz_txt:
        estado, motivo, carpetas, configurada = (
            VAULT_UNAVAILABLE, "no configurada (%s sin declarar): dependencia opcional"
            % sources_catalog.ENV_RAIZ_BOVEDAS, {}, False)
    else:
        configurada = True
        carpetas: Dict[str, str] = {}
        crudo = str(require_mount if require_mount is not None else "1").strip().lower()
        exigir = crudo not in {"0", "false", "no", ""}
        raiz = Path(raiz_txt)
        montaje = vault_mount.inspeccionar(raiz, exigir_montaje=exigir)
        if not montaje.utilizable:
            estado, motivo = VAULT_UNAVAILABLE, "%s: %s" % (montaje.estado.value, montaje.detalle)
        else:
            # QUE carpeta es un juego: la regla unica (`boveda_juegos`, N-4 en
            # `docs/v3/66`). `_plantilla/`, `_copia/`, ocultas y enlaces no son
            # juegos y su escritura no se diagnostica como tal.
            juegos = [c.name for c in sources_catalog.boveda_juegos.carpetas_de_juego(raiz)]
            if not juegos:
                if _acceso(raiz, os.W_OK | os.X_OK):
                    estado, motivo = VAULT_AVAILABLE, "sin carpetas de juego; raiz escribible segun permisos (os.access); no se ha probado una escritura real"
                else:
                    estado, motivo = VAULT_READ_ONLY, "sin carpetas de juego; la raiz no es escribible"
            else:
                estado, motivo = VAULT_AVAILABLE, "todos los perfiles escribibles segun permisos (os.access); no se ha probado una escritura real"
                peores = []
                for nombre in juegos:
                    e, m = _estado_carpeta_de_juego(raiz / nombre, nombre_perfil)
                    carpetas[nombre] = "%s (%s)" % (e, m)
                    if _VAULT_ORDEN[e] > _VAULT_ORDEN[estado]:
                        estado, peores = e, []
                    if e == estado and e != VAULT_AVAILABLE:
                        peores.append("%s: %s" % (nombre, m))
                if peores:
                    motivo = "; ".join(peores)
    return estado, motivo, carpetas, configurada


#: D-4(a): tiempo maximo del sondeo de la boveda. `os.access`/`stat`/`listdir` sobre un NFS caido
#: pueden bloquearse (D-state) hasta el timeout del montaje; el diagnostico NO puede colgar el
#: health ni una peticion del panel. Pasado el limite se informa UNAVAILABLE con el motivo.
VAULT_PROBE_TIMEOUT_S = 5.0
_vault_sondeo_vivo: Optional[threading.Thread] = None
_vault_sondeo_lock = threading.Lock()


def _sondear_con_limite(raiz_txt: str, require_mount: Optional[str], timeout: float) -> tuple:
    """Ejecuta `_sondear_boveda` en un hilo daemon con tiempo maximo `timeout`.

    Un hilo atascado en una syscall no se puede cancelar: se queda hasta que el montaje responda.
    Para que las peticiones repetidas no acumulen hilos, solo se admite UN sondeo en vuelo: mientras
    el anterior siga atascado se responde de inmediato «sin respuesta» sin lanzar otro.
    """
    global _vault_sondeo_vivo
    if not raiz_txt:  # sin ruta no hay nada que tocar: no se lanza hilo ni se espera a otro
        return _sondear_boveda(raiz_txt, require_mount)
    with _vault_sondeo_lock:
        previo = _vault_sondeo_vivo
        if previo is not None and previo.is_alive():
            return (VAULT_UNAVAILABLE, "sin respuesta: un sondeo anterior de la boveda sigue "
                    "bloqueado (montaje sin responder); no se lanza otro", {}, True)
        caja: list = []

        def _trabajo():
            try:
                caja.append(("ok", _sondear_boveda(raiz_txt, require_mount)))
            except BaseException as exc:  # noqa: BLE001 - se re-informa abajo
                caja.append(("error", exc))

        hilo = threading.Thread(target=_trabajo, name="s9k-vault-probe", daemon=True)
        _vault_sondeo_vivo = hilo
        hilo.start()
    hilo.join(timeout)
    if hilo.is_alive():
        return (VAULT_UNAVAILABLE, "sin respuesta en %g s: el sondeo de la boveda no termino "
                "(montaje de red caido o bloqueado)" % timeout, {}, True)
    tipo, valor = caja[0]
    if tipo == "error":
        raise valor
    return valor


def check_vault(vault_root: Optional[str] = None,
                require_mount: Optional[str] = None,
                timeout: Optional[float] = None) -> ComponentResult:
    """VAULT AVAILABLE / READ_ONLY / UNAVAILABLE (criterio 7). SOLO LECTURA.

    - AVAILABLE: configurada, existe y cada perfil (o su carpeta si aun no hay perfil) es
      escribible por permiso EFECTIVO. -> HEALTHY.
    - READ_ONLY: existe y es legible, pero algun perfil/carpeta no es escribible. -> DEGRADED.
    - UNAVAILABLE: no configurada, inexistente, sin montaje exigido o ilegible (con el
      motivo). Sin configurar -> HEALTHY informativo (la boveda es opcional); el resto ->
      DEGRADED. Nunca UNHEALTHY: la boveda no participa en la salud del servicio.

    No crea ficheros de sonda en la boveda (solo `stat`/`os.access`/`listdir` a traves de
    `vault_mount.inspeccionar`, la misma frontera que usa el catalogo) y no repara nada:
    S9-Knowledge NUNCA cambia permisos de la boveda; prepararlos es del administrador.
    """
    raiz_txt = (vault_root or "").strip()
    if os.environ.get(VAULT_MEDICION_ENV) == VAULT_MEDICION_SANDBOX:
        # Declarado por la unidad del healthcheck: desde su sandbox el permiso efectivo NO es
        # el del visor. No se mide (ni se toca la boveda) y no se degrada.
        motivo = ("no medible desde el sandbox del healthcheck periodico (ProtectSystem/"
                  "ProtectHome): el permiso que ve no es el del visor; consulte el panel "
                  "admin (/admin/health), que mide desde el visor")
        return _result("vault", HealthStatus.HEALTHY, "VAULT %s: %s" % (VAULT_UNMEASURABLE, motivo),
                       {"vault": VAULT_UNMEASURABLE, "motivo": motivo, "configurada": bool(raiz_txt),
                        "opcional": True, "carpetas": {}})
    with _Timer() as t:
        estado, motivo, carpetas, configurada = _sondear_con_limite(
            raiz_txt, require_mount, VAULT_PROBE_TIMEOUT_S if timeout is None else timeout)
    if estado == VAULT_AVAILABLE or not configurada:
        status = HealthStatus.HEALTHY
    else:
        status = HealthStatus.DEGRADED
    return _result("vault", status, "VAULT %s: %s" % (estado, motivo),
                   {"vault": estado, "motivo": motivo, "configurada": configurada,
                    "opcional": True, "carpetas": carpetas}, latency_ms=t.ms)


# ---------------------------------------------------------------------------
# OCR local (F-1/F-3): Tesseract + idioma, y pdftoppm para los PDF escaneados
# ---------------------------------------------------------------------------

def _configuracion_ocr():
    """`knowledge_v3.ocr_config`: la MISMA resolucion de configuracion que el worker.

    Modulo de solo biblioteca estandar; se importa del arbol de data-engine
    como `jobs_client`. `None` si no se puede importar.
    """
    raiz = Path(__file__).resolve().parents[3] / "data-engine" / "app"
    import sys  # noqa: PLC0415

    if raiz.is_dir() and str(raiz) not in sys.path:
        sys.path.insert(0, str(raiz))
    try:
        from knowledge_v3 import ocr_config  # noqa: PLC0415
    except Exception:  # noqa: BLE001 - un check nunca lanza
        return None
    return ocr_config


#: Las UNICAS variables del worker que la salud del OCR necesita. Todo lo demas
#: del entorno del worker (la contrasena de Neo4j si alguien la puso ahi, una
#: clave de proveedor...) no entra NUNCA en la memoria del visor.
VARIABLES_DEL_OCR = frozenset({"PATH", "S9K_TESSERACT_CMD", "S9K_PDFTOPPM_CMD"})
PREFIJOS_DEL_OCR = (b"S9K_OCR_", b"S9K_PDF_")
#: Un nombre de variable mas largo no es de las nuestras.
_NOMBRE_MAXIMO = 128
#: Ni un valor permitido se acepta sin techo (el PATH mas largo razonable).
_VALOR_MAXIMO = 8192
_BLOQUE = 4096


def _nombre_permitido(nombre: bytes) -> bool:
    return (nombre.decode("ascii", "replace") in VARIABLES_DEL_OCR
            or nombre.startswith(PREFIJOS_DEL_OCR))


def _leer_environ(ruta: Path) -> Optional[Dict[str, str]]:
    """`/proc/<pid>/environ` FILTRADO MIENTRAS SE LEE.

    Se lee por bloques y se recorre byte a byte con dos estados (nombre /
    valor): el valor de una variable que no esta en la lista no se acumula
    nunca; se salta hasta el siguiente `\\0`. Ni el fichero entero ni ningun
    valor ajeno llegan a existir como objeto del visor.
    """
    entorno: Dict[str, str] = {}
    nombre = bytearray()
    valor = bytearray()
    en_valor = False
    guardar = False
    descartar_nombre = False
    try:
        with open(ruta, "rb") as fichero:
            while True:
                bloque = fichero.read(_BLOQUE)
                if not bloque:
                    break
                for byte in bloque:
                    if byte == 0:
                        if en_valor and guardar:
                            entorno[nombre.decode("ascii", "replace")] = valor.decode(
                                "utf-8", "replace")
                        nombre.clear()
                        valor.clear()
                        en_valor = guardar = descartar_nombre = False
                    elif en_valor:
                        if guardar and len(valor) < _VALOR_MAXIMO:
                            valor.append(byte)
                    elif byte == 0x3D:  # '='
                        en_valor = True
                        guardar = not descartar_nombre and _nombre_permitido(bytes(nombre))
                        if not guardar:
                            nombre.clear()
                    elif not descartar_nombre:
                        if len(nombre) >= _NOMBRE_MAXIMO:
                            descartar_nombre = True
                            nombre.clear()
                        else:
                            nombre.append(byte)
                del bloque
        if en_valor and guardar:
            entorno[nombre.decode("ascii", "replace")] = valor.decode("utf-8", "replace")
    except OSError:
        return None
    return entorno


def _entorno_de_unidad(unidad: str, timeout: float = 5.0,
                       proc: Path = Path("/proc")) -> Optional[Dict[str, str]]:
    """El entorno VIVO del worker, SOLO las variables del OCR, o `None`.

    Solo lectura y sin privilegios, como `check_state_validation`:
    `systemctl show -p MainPID` y `/proc/<pid>/environ` (legible por el mismo
    usuario de servicio), filtrado DURANTE la lectura (`_leer_environ`): solo
    `PATH`, `S9K_TESSERACT_CMD`, `S9K_PDFTOPPM_CMD`, `S9K_OCR_*` y `S9K_PDF_*`.
    """
    if not shutil.which("systemctl"):
        return None
    try:
        pid = subprocess.run(["systemctl", "show", "-p", "MainPID", "--value", unidad],
                             capture_output=True, text=True, timeout=timeout).stdout.strip()
    except Exception:  # noqa: BLE001 - un check nunca lanza
        return None
    if not pid.isdigit() or pid == "0":
        return None
    return _leer_environ(proc / pid / "environ")


def _temporal_disponible(directorio: Optional[str]) -> bool:
    """¿El `S9K_OCR_TMPDIR` declarado existe, es un directorio y se puede escribir?"""
    if not directorio:
        return True  # sin declarar: el temporal del sistema
    try:
        ruta = Path(directorio)
        return ruta.is_dir() and os.access(ruta, os.W_OK | os.X_OK)
    except OSError:
        return False


def check_ocr(unidad: str = "s9-knowledge-worker.service",
              entorno_worker: Optional[Dict[str, str]] = None,
              timeout: float = 5.0) -> ComponentResult:
    """¿Puede el WORKER leer imagenes y PDF escaneados? Solo lectura.

    Lo que importa es lo que ve el worker, no el visor: por eso se lee el
    entorno VIVO del worker (`_entorno_de_unidad`) y se resuelve con la MISMA
    funcion que usa el worker (`ConfiguracionOcr.desde_entorno`): binarios
    declarados o del PATH del worker, idiomas con `es`->`spa`. Si ese entorno
    no se puede leer, el resultado es UNKNOWN «no verificable», no un verde ni
    una suposicion hecha con el entorno del visor. Sin OCR el servicio funciona
    para texto y PDF con texto, pero una imagen o un PDF escaneado terminan en
    OCR_NO_DISPONIBLE: por eso es DEGRADED, no UNHEALTHY. Nunca instala nada.
    """
    with _Timer() as t:
        modulo = _configuracion_ocr()
        entorno = entorno_worker if entorno_worker is not None else _entorno_de_unidad(
            unidad, timeout)
    if modulo is None or entorno is None:
        motivo = ("no se puede cargar la configuracion del OCR" if modulo is None
                  else "no se puede leer el entorno del worker (%s)" % unidad)
        return _result("ocr", HealthStatus.UNKNOWN,
                       "OCR local no verificable: %s; el visor no ve lo que ve el worker"
                       % motivo, {"ocr": "NO_VERIFICABLE", "unidad": unidad},
                       latency_ms=t.ms)
    config = modulo.ConfiguracionOcr.desde_entorno(entorno)
    idiomas = list(config.idiomas)
    faltan: List[str] = []
    instalados: List[str] = []
    with _Timer() as t2:
        tesseract = config.ruta_tesseract()
        pdftoppm = config.ruta_pdftoppm()
        if tesseract is None:
            faltan.append("tesseract (paquete tesseract-ocr)")
        else:
            try:
                r = subprocess.run([tesseract, "--list-langs"], capture_output=True,
                                   text=True, timeout=timeout)
                instalados = sorted(modulo.idiomas_instalados(
                    "%s\n%s" % (r.stdout or "", r.stderr or "")))
            except Exception:  # noqa: BLE001 - un check nunca lanza
                instalados = []
            for i in idiomas:
                if i not in instalados:
                    faltan.append("idioma %s de tesseract (paquete tesseract-ocr-%s)" % (i, i))
        if pdftoppm is None:
            faltan.append("pdftoppm (paquete poppler-utils)")
        temporal = _temporal_disponible(config.directorio_temporal)
    detalles = {"unidad": unidad, "tesseract": tesseract is not None,
                "pdftoppm": pdftoppm is not None,
                "idiomas_pedidos": idiomas, "idiomas_instalados": instalados,
                "max_paginas_ocr": config.max_paginas,
                "temporal": "OK" if temporal else "OCR_TEMPORAL_NO_DISPONIBLE",
                "avisos": list(config.avisos), "faltan": faltan}
    if not temporal:
        # Un directorio declarado que no existe no es «falta tesseract»: tiene
        # su propio codigo, el MISMO que da la ingesta.
        return _result("ocr", HealthStatus.DEGRADED,
                       "OCR local no disponible para el worker: S9K_OCR_TMPDIR no existe o "
                       "no se puede escribir; las imagenes y los PDF escaneados terminaran "
                       "en OCR_TEMPORAL_NO_DISPONIBLE%s"
                       % ("; ademas falta %s" % ", ".join(faltan) if faltan else ""),
                       detalles, latency_ms=t.ms + t2.ms)
    if faltan:
        return _result("ocr", HealthStatus.DEGRADED,
                       "OCR local no disponible para el worker: falta %s; las imagenes y "
                       "los PDF escaneados terminaran en OCR_NO_DISPONIBLE" % ", ".join(faltan),
                       detalles, latency_ms=t.ms + t2.ms)
    return _result("ocr", HealthStatus.HEALTHY,
                   "OCR local disponible para el worker (%s)" % config.idioma, detalles,
                   latency_ms=t.ms + t2.ms)


def check_systemd(units: Optional[List[str]] = None) -> ComponentResult:
    units = units or ["s9-knowledge-viewer.service"]
    if not shutil.which("systemctl"):
        return _result("systemd", HealthStatus.UNKNOWN, "systemctl no disponible")
    states: Dict[str, str] = {}
    with _Timer() as t:
        for u in units:
            try:
                r = subprocess.run(["systemctl", "is-active", u],
                                   capture_output=True, text=True, timeout=5)
                states[u] = r.stdout.strip() or "unknown"
            except Exception:
                states[u] = "error"
    inactive = [u for u, s in states.items() if s != "active"]
    status = HealthStatus.HEALTHY if not inactive else HealthStatus.UNHEALTHY
    return _result("systemd", status,
                   "todas activas" if not inactive else "inactivas: %s" % ",".join(inactive),
                   {"units": states}, latency_ms=t.ms)


# ---------------------------------------------------------------------------
# C-6 (H-06/H-08 ronda 2): la excepcion de tests NO esta en el entorno EFECTIVO
# ---------------------------------------------------------------------------

def _variables_de_excepcion() -> tuple:
    """Los nombres los da la AUTORIDAD (service_state): aqui no se repiten."""
    from app import service_identity  # noqa: PLC0415

    ss = service_identity.service_state()
    return (ss.VALIDATION_EXCEPTION_ENV, ss.ENFORCE_ENV)


def check_state_validation(units: Optional[List[str]] = None) -> ComponentResult:
    """§12 «sin fail-open silencioso»: ni el propio healthcheck ni los procesos VIVOS del
    visor/worker llevan la excepcion de tests (``S9K_STATE_VALIDATION``) o el interruptor
    retirado (``S9K_STATE_ENFORCE``) en su entorno EFECTIVO. Solo lectura y sin
    privilegios: el entorno propio, ``systemctl show -p Environment`` y
    ``/proc/<MainPID>/environ`` (legible por el mismo usuario de servicio). Si aparece:
    UNHEALTHY. Si no se puede leer el entorno de un proceso: UNKNOWN (no es un verde)."""
    units = units or ["s9-knowledge-viewer.service", "s9-knowledge-worker.service"]
    variables = _variables_de_excepcion()
    hallazgos: List[str] = []
    no_medido: List[str] = []
    with _Timer() as t:
        for v in variables:
            if os.environ.get(v):
                hallazgos.append("el propio healthcheck tiene %s en su entorno" % v)
        hay_systemctl = bool(shutil.which("systemctl"))
        for u in units:
            if not hay_systemctl:
                no_medido.append(u)
                continue
            try:
                env = subprocess.run(["systemctl", "show", "-p", "Environment", "--value", u],
                                     capture_output=True, text=True, timeout=5).stdout
                pid = subprocess.run(["systemctl", "show", "-p", "MainPID", "--value", u],
                                     capture_output=True, text=True, timeout=5).stdout.strip()
            except Exception:
                no_medido.append(u)
                continue
            for v in variables:
                if (v + "=") in env:
                    hallazgos.append("%s declara %s (Environment efectivo)" % (u, v))
            if pid and pid != "0":
                try:
                    vivas = Path("/proc/%s/environ" % pid).read_bytes().split(b"\0")
                except OSError:
                    no_medido.append(u)
                    continue
                for v in variables:
                    if any(x.startswith(v.encode() + b"=") for x in vivas):
                        hallazgos.append("%s: el proceso vivo %s tiene %s" % (u, pid, v))
    if hallazgos:
        return _result("state_validation", HealthStatus.UNHEALTHY,
                       "STATE_VALIDATION FAIL: la validacion de arranque del state root esta "
                       "DESACTIVADA en el entorno efectivo: %s" % "; ".join(hallazgos),
                       {"state_validation": "FAIL", "hallazgos": hallazgos}, latency_ms=t.ms)
    if no_medido:
        return _result("state_validation", HealthStatus.UNKNOWN,
                       "STATE_VALIDATION UNKNOWN: no se pudo leer el entorno efectivo de: %s"
                       % ", ".join(no_medido),
                       {"state_validation": "UNKNOWN", "no_medido": no_medido}, latency_ms=t.ms)
    return _result("state_validation", HealthStatus.HEALTHY,
                   "STATE_VALIDATION OK: la validacion de arranque del state root esta activa "
                   "(sin excepcion de tests en el entorno efectivo); NO es una inspeccion del "
                   "estado: eso es STATE_RUNTIME",
                   {"state_validation": "OK", "units": units}, latency_ms=t.ms)
