"""Puente de solo lectura hacia job_store (data-engine) para el panel /jobs.

Añade data-engine/app/ (no data-engine/) a sys.path e importa el paquete
top-level `jobs.job_store` — la misma convención que usan
data-engine/app/cli/jobs.py y data-engine/app/jobs/worker.py. Importante:
NO se usa el patrón "data-engine/ + app.jobs.job_store" (como app/labels.py),
porque el propio visor ya tiene un paquete `app` (viewer/app/); una vez que
`sys.modules['app']` queda ligado al `app` del visor, `from app.jobs import
job_store` fallaría silenciosamente (ModuleNotFoundError camuflado por el
except). Importar el paquete top-level `jobs` evita esa colisión de nombres.

Si data-engine no está disponible, todas las funciones degradan a una
respuesta "jobs_db_not_found" / lista vacía, sin romper el resto del visor
(el panel /jobs es opcional, /graph no depende de esto).

Es un puente de SOLO LECTURA: nunca crea, cancela, reintenta ni borra jobs
desde el visor. Esas acciones quedan para la CLI (data-engine/app/cli/jobs.py).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from app import panel_errors
from app.config import get_settings


def serialize_job(job: dict) -> dict[str, Any]:
    """Decodifica payload_json/result_json a dict y expone `type` unificado
    (job_type de la cola genérica, o source_kind del modo de ingesta histórico)."""
    job = dict(job)
    for key in ("payload_json", "result_json"):
        raw = job.get(key)
        if raw:
            try:
                job[key.replace("_json", "")] = json.loads(raw)
            except (TypeError, ValueError):
                job[key.replace("_json", "")] = None
        else:
            job[key.replace("_json", "")] = None
    job["type"] = job.get("job_type") or job.get("source_kind") or ""
    return job


def _load_job_store():
    """Import perezoso de data-engine/app/jobs/job_store.py. Devuelve el módulo o None."""
    data_engine_app_dir = Path(__file__).resolve().parents[2] / "data-engine" / "app"
    if str(data_engine_app_dir) not in sys.path:
        sys.path.insert(0, str(data_engine_app_dir))
    try:
        from jobs import job_store  # type: ignore

        return job_store
    except Exception:
        return None


def _resolve_db_path() -> str | None:
    settings = get_settings()
    job_store = _load_job_store()
    if job_store is None:
        return None
    configured = settings.S9K_JOBS_DB or None
    return job_store.resolve_db_path(configured)


def jobs_db_status() -> dict[str, Any]:
    """Comprueba si la DB de jobs existe y es legible, sin lanzar excepción."""
    job_store = _load_job_store()
    if job_store is None:
        return {"ok": False, "error": "jobs_db_not_found", "reason": "job_store no disponible"}

    db_path = _resolve_db_path()
    if not db_path or not Path(db_path).is_file():
        return {"ok": False, "error": "jobs_db_not_found", "db_path": db_path}

    return {"ok": True, "db_path": db_path}


def list_jobs(workspace: str | None = None, status: str | None = None,
             job_type: str | None = None, limit: int = 100) -> list[dict]:
    status_info = jobs_db_status()
    if not status_info["ok"]:
        return []
    job_store = _load_job_store()
    return job_store.list_jobs(
        status=status, workspace=workspace, job_type=job_type,
        limit=limit, db_path=status_info["db_path"],
    )


def get_job(job_id: str) -> dict | None:
    status_info = jobs_db_status()
    if not status_info["ok"]:
        return None
    job_store = _load_job_store()
    return job_store.get_job(job_id, db_path=status_info["db_path"])


def get_counts_by_status(workspace: str | None = None) -> dict[str, int]:
    status_info = jobs_db_status()
    if not status_info["ok"]:
        return {}
    job_store = _load_job_store()
    return job_store.get_counts_by_status(workspace=workspace, db_path=status_info["db_path"])


# ---------------------------------------------------------------------------
# Ámbito visible (M5a): la cola de jobs es material de partida
# ---------------------------------------------------------------------------
# Un job declara su `workspace` y, si lo trae, su `partida_id` dentro del
# payload. Estas lecturas pasan por el MISMO ámbito que el resto del visor
# (app.authz.scope): un usuario solo ve los jobs de los ámbitos que tiene
# concedidos, y el detalle operativo (rutas, payload, errores crudos) queda
# reservado a admin mediante la lista blanca de campos de abajo.

#: Campos que un no-admin puede ver de un job: qué hay en cola y cómo va, sin
#: rutas del servidor, payloads ni mensajes de error crudos.
_PUBLIC_JOB_FIELDS = (
    "job_id", "workspace", "type", "job_type", "source_kind", "status",
    "created_at", "updated_at", "started_at", "finished_at",
    "attempts", "max_attempts", "priority", "progress",
    "session_number", "session_title", "session_date", "campaign_arc",
    "neo4j_nodes_created", "neo4j_relationships_created",
    "manual_review_required_count", "error_code",
    # Carril D: el progreso CURADO (`app.jobs_progreso`), nunca el `result`
    # crudo. Sólo números, nombres de modelo con forma de nombre y códigos.
    "progreso",
)

_SCOPE_LIMIT = 100_000  # ventana amplia: filtrar ANTES de paginar/contar


#: Forma de un código de error estable (`fullmatch`). Lo que no case NO se
#: muestra a un no-admin: por defecto, redactado (D6). Así un código futuro mal
#: formado, o uno que arrastre una ruta, no se cuela por la lista blanca.
_FORMA_CODIGO = re.compile(r"[A-Z][A-Z0-9_]{2,63}")

#: Códigos públicos propios de este módulo, uno por situación que el sistema
#: SÍ sabe. La frase depende del ESTADO del job: la pantalla no afirma lo que el
#: sistema no sabe (un job `pending` no «ha fallado»).
CODIGO_GENERICO = "JOB_FAILED"
CODIGO_REINTENTO = "JOB_RETRYING"
CODIGO_OMITIDO = "JOB_SKIPPED"
CODIGO_CANCELADO = "JOB_CANCELLED"
CODIGO_EN_CURSO = "JOB_IN_PROGRESS"
CODIGO_ESPERA_PERSONA = "JOB_WAITING_PERSON"

_FRASES = {
    CODIGO_GENERICO: (
        "El trabajo ha fallado. El detalle técnico no se muestra en esta pantalla y "
        "queda registrado en el servidor. Avisa a quien administra el servicio e "
        "indícale este código."
    ),
    CODIGO_REINTENTO: (
        "El trabajo no ha terminado y se volverá a intentar. Si no avanza, avisa "
        "a quien administra el servicio. El detalle queda registrado en el servidor."
    ),
    # `skipped` NO se califica: el worker omite tanto un tipo de trabajo sin
    # handler como una carga rota, y el panel de operaciones lo trata como
    # terminal fallido. La pantalla dice lo que el estado garantiza.
    CODIGO_OMITIDO: (
        "El trabajo se ha omitido: no se ha procesado. Si esperabas que se "
        "procesara, avisa a quien administra el servicio."
    ),
    CODIGO_EN_CURSO: (
        "El trabajo sigue en curso; arrastra un aviso de un intento anterior. "
        "Si no avanza, avisa a quien administra el servicio."
    ),
    CODIGO_ESPERA_PERSONA: (
        "El trabajo espera a que una persona complete algo antes de seguir. "
        "Si no sabes qué falta, avisa a quien administra el servicio."
    ),
    CODIGO_CANCELADO: "El trabajo se ha cancelado y no se ha completado.",
}
#: Frase para un código estable sin entrada propia en el catálogo.
_FRASE_CODIGO_SIN_CATALOGO = _FRASES[CODIGO_GENERICO]

_ESTADOS_FALLO = frozenset({"failed"})
#: En la cola: volverá a intentarse (reintento tras un fallo o liberado por stale).
_ESTADOS_EN_REINTENTO = frozenset({"pending", "ready"})
#: Ejecutándose con un aviso de un intento anterior.
_ESTADOS_EN_CURSO = frozenset({"running", "processing", "transcribing", "extracting"})


def _codigo_estable(job: dict) -> str | None:
    """El código estable del fallo, o `None` si no hay uno que se pueda publicar.

    * `error_code` (columna): sólo con la FORMA de un código (`fullmatch`).
    * prefijo de `error_message` (texto libre): sólo si es un código CONOCIDO
      del catálogo. Un prefijo con forma de código pero desconocido podría ser
      cualquier cosa que un handler futuro escriba antes de los dos puntos.
    """
    codigo = job.get("error_code")
    if isinstance(codigo, str) and _FORMA_CODIGO.fullmatch(codigo):
        return codigo
    prefijo = str(job.get("error_message") or "").split(":", 1)[0].strip()
    if prefijo in panel_errors.CATALOGO:
        return prefijo
    return None


def _error_publico(job: dict) -> dict[str, str] | None:
    """Código estable + explicación comprensible, SIN detalle técnico.

    La frase sale SIEMPRE de `panel_errors.CATALOGO` o de `_FRASES`, nunca del
    texto del job: ahí puede ir la ruta del fichero de credencial y el motivo.
    Y depende del ESTADO: sólo un job `failed` «ha fallado»; uno que vuelve a
    la cola está en reintento, uno `skipped` se dice omitido sin calificarlo.
    """
    if not (job.get("error_message") or job.get("error_code")):
        return None
    estado = str(job.get("status") or "")
    if estado in _ESTADOS_FALLO:
        codigo = _codigo_estable(job) or CODIGO_GENERICO
        return {"code": codigo,
                "message": panel_errors.CATALOGO.get(codigo, _FRASE_CODIGO_SIN_CATALOGO)}
    if estado == "skipped":
        return {"code": CODIGO_OMITIDO, "message": _FRASES[CODIGO_OMITIDO]}
    if estado == "cancelled":
        return {"code": CODIGO_CANCELADO, "message": _FRASES[CODIGO_CANCELADO]}
    if estado in _ESTADOS_EN_REINTENTO:
        return {"code": CODIGO_REINTENTO, "message": _FRASES[CODIGO_REINTENTO]}
    if estado in _ESTADOS_EN_CURSO:
        return {"code": CODIGO_EN_CURSO, "message": _FRASES[CODIGO_EN_CURSO]}
    if estado == "needs_metadata":
        return {"code": CODIGO_ESPERA_PERSONA, "message": _FRASES[CODIGO_ESPERA_PERSONA]}
    # complete / completed / ignored / estado desconocido: no hay fallo que contar.
    return None


def redact_job(job: dict, scope) -> dict[str, Any]:
    """Recorta el detalle operativo del job si el ámbito no es de admin.

    D6: el detalle técnico (`error_message`: ruta del fichero de credencial y
    motivo) sólo lo ve quien `sees_operational_detail` (admin). Todos los roles
    reciben `error_public` (código + explicación + a quién avisar). La decisión
    es de ROL, nunca del nombre de usuario. POR DEFECTO REDACTADO: `scope=None`
    (nadie dijo quién pregunta) se trata como no-admin; quien necesite todo debe
    pasar `UNRESTRICTED` de forma explícita.
    """
    publico = _error_publico(job)
    # Carril D: el progreso curado se calcula sobre el trabajo ENTERO (lee
    # `result`, que a un no-admin no le llega) y viaja a todos los roles.
    from app.jobs_progreso import progreso_del_trabajo  # noqa: PLC0415

    job = {**job, "progreso": progreso_del_trabajo(job)}
    if scope is not None and scope.sees_operational_detail:
        if publico is None:
            return job
        return {**job, "error_public": publico}
    out = {k: job[k] for k in _PUBLIC_JOB_FIELDS if k in job}
    # Se conserva la SEÑAL de error (útil para el revisor) sin el texto, que
    # puede contener rutas, comandos o credenciales del servidor.
    out["has_error"] = bool(job.get("error_message") or job.get("error_code"))
    # `error_code` público: sólo un código con forma de código; nunca la columna cruda.
    out["error_code"] = _codigo_estable({"error_code": job.get("error_code")})
    if publico is not None:
        if str(job.get("status") or "") in _ESTADOS_FALLO:
            out["error_code"] = publico["code"]
        out["error_public"] = publico
    return out


def scoped_jobs(scope, *, workspace: str | None = None, status: str | None = None,
                job_type: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """Jobs visibles en el ámbito, serializados y recortados. Filtra antes de recortar."""
    if scope is None:  # nadie dijo quién pregunta: no se entrega nada (D6)
        return []
    raw = list_jobs(workspace=workspace, status=status, job_type=job_type, limit=_SCOPE_LIMIT)
    visible = []
    for job in raw:
        item = serialize_job(job)
        if not scope.allows(item):
            continue
        visible.append(redact_job(item, scope))
        if len(visible) >= limit:
            break
    return visible


def scoped_job(scope, job_id: str) -> dict[str, Any] | None:
    """Detalle de un job; None si no existe O no es visible (=> 404 indistinguible)."""
    if scope is None:  # nadie dijo quién pregunta: no se entrega nada (D6)
        return None
    job = get_job(job_id)
    if job is None:
        return None
    item = serialize_job(job)
    if not scope.allows(item):
        return None
    return redact_job(item, scope)


def scoped_counts(scope, workspace: str | None = None) -> dict[str, int]:
    """Conteos por estado sobre lo VISIBLE: un job ajeno tampoco se cuenta."""
    if scope is None:  # nadie dijo quién pregunta: no se cuenta nada (D6)
        return {}
    if scope.ctx.admin_full:
        return get_counts_by_status(workspace=workspace)
    counts: dict[str, int] = {}
    for job in list_jobs(workspace=workspace, limit=_SCOPE_LIMIT):
        item = serialize_job(job)
        if not scope.allows(item):
            continue
        key = str(item.get("status") or "")
        counts[key] = counts.get(key, 0) + 1
    return counts
