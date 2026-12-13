"""J-1. Reintentar, cancelar e ignorar un trabajo DESDE LA WEB.

LA SEGUNDA COSTURA DE ESCRITURA DEL VISOR HACIA LA COLA
-------------------------------------------------------
La primera es `chassis_operations._crear_job` (encolar una ingesta). Esta es la
de las acciones manuales, y tampoco decide nada por su cuenta: llama a
`jobs.acciones` del motor, que es la MISMA funcion que usa la consola
(`data-engine/app/cli/jobs.py retry|cancel|ignore`). Las reglas de estado, la
del fallo permanente y la transaccion que las comprueba al escribir viven
alli, una sola vez.

`app.jobs_client` sigue siendo de SOLO LECTURA: no se le anade escritura.

LO QUE ESTE MODULO SI PONE
--------------------------
* el AMBITO: una persona solo actua sobre un trabajo que puede ver
  (`jobs_client.scoped_job`); uno fuera de su ambito responde igual que uno
  que no existe (`JOB_NOT_FOUND`), sin revelar que existe;
* las FRASES para la pantalla, por codigo. Las de rechazo estan en
  `panel_errors.CATALOGO` (el catalogo de «lo que salio mal»); las de exito,
  aqui (`ACUSES`), por la misma razon que `chassis_operations.ACUSES_DE_EXITO`.
"""
from __future__ import annotations

from typing import Optional

from app import jobs_client, panel_errors

REINTENTAR = "reintentar"
CANCELAR = "cancelar"
IGNORAR = "ignorar"
ACCIONES = (REINTENTAR, CANCELAR, IGNORAR)

#: Rechazos que puede devolver el motor, mas los dos propios del visor.
CODIGOS_DE_RECHAZO = (
    "JOB_NOT_FOUND",
    "JOB_RETRY_NOT_ALLOWED",
    "JOB_CANCEL_NOT_ALLOWED",
    "JOB_IGNORE_NOT_ALLOWED",
    "JOB_RETRY_PERMANENT",
    "JOB_ACTION_UNKNOWN",
    "QUEUE_UNAVAILABLE",
)

#: F4, DICHO EN LA PANTALLA. Cancelar NO retira las propuestas que el trabajo ya
#: hubiera publicado: una ingesta las publica de una vez al terminar, asi que un
#: trabajo cancelado antes no deja ninguna, y uno que ya las publico las deja
#: en la revision. Retirarlas es otro paquete (J-2) y no esta hecho.
AVISO_PROPUESTAS = (
    "Cancelar no retira propuestas que el trabajo ya hubiera dejado para "
    "revisar. Una ingesta las deja todas de una vez al terminar: si la "
    "cancelas antes, no deja ninguna; si ya las habia dejado, siguen en la "
    "revision y se deciden alli."
)

#: Acuses de EXITO. El trabajo se vuelve a leer en el GET: el acuse dice lo que
#: se hizo, y el estado de la ficha dice como esta AHORA.
ACUSES = {
    "JOB_RETRIED": (
        "El trabajo vuelve a la cola desde cero: se procesara de nuevo cuando "
        "le toque."
    ),
    "JOB_CANCELLED_BY_OPERATOR": (
        "Has cancelado el trabajo. No llego a empezar, asi que no ha dejado "
        "nada para revisar."
    ),
    "JOB_CANCEL_STOPPING": (
        "Has cancelado el trabajo. Estaba en marcha: se detiene en unos "
        "segundos y no se guardara su resultado. " + AVISO_PROPUESTAS
    ),
    "JOB_IGNORED": (
        "Has marcado el trabajo como revisado: no se volvera a intentar. Si "
        "cambias de idea, puedes reintentarlo."
    ),
}


def _modulo():
    """`jobs.acciones` del motor, o `None` si el motor no esta en este despliegue."""
    if jobs_client._load_job_store() is None:
        return None
    try:
        from jobs import acciones  # type: ignore  # noqa: PLC0415

        return acciones
    except Exception:  # noqa: BLE001 - sin motor no hay acciones, y se dice
        return None


def disponibles(job: Optional[dict]) -> Optional[dict]:
    """Que botones pintar. `None` si no se puede saber (motor ausente)."""
    modulo = _modulo()
    if modulo is None or not job:
        return None
    return modulo.disponibles(job)


def ejecutar(scope, accion: str, job_id: str, *, forzar: bool = False) -> dict:
    """Aplica la accion. Devuelve ``{"ok", "code", "estado"}``. No levanta.

    ``estado`` es el estado del trabajo que motivo un rechazo, o el previo en un
    exito; sirve para la auditoria, no se pinta.
    """
    job_id = (job_id or "").strip()
    if accion not in ACCIONES:
        return {"ok": False, "code": "JOB_ACTION_UNKNOWN", "estado": None}
    if not job_id or jobs_client.scoped_job(scope, job_id) is None:
        return {"ok": False, "code": "JOB_NOT_FOUND", "estado": None}
    modulo = _modulo()
    db_path = jobs_client._resolve_db_path() if modulo is not None else None
    if modulo is None or not db_path:
        return {"ok": False, "code": "QUEUE_UNAVAILABLE", "estado": None}
    try:
        hecho = modulo.ejecutar(accion, job_id, db_path=db_path, forzar=bool(forzar))
    except modulo.AccionRechazada as exc:
        return {"ok": False, "code": exc.code, "estado": exc.estado}
    except Exception as exc:  # noqa: BLE001 - nada tecnico llega a la pantalla
        panel_errors.registrar("QUEUE_UNAVAILABLE", exc, trabajo=job_id, accion=accion)
        return {"ok": False, "code": "QUEUE_UNAVAILABLE", "estado": None}
    return {"ok": True, "code": hecho["code"], "estado": hecho.get("previo")}


def acuse(codigo: Optional[str]) -> Optional[dict]:
    """El acuse que se pinta tras una accion. Solo codigos de catalogo CERRADO.

    Un codigo inventado en la URL no pinta nada: no se refleja texto arbitrario.
    """
    if not codigo:
        return None
    if codigo in ACUSES:
        tipo = "aviso" if codigo == "JOB_CANCEL_STOPPING" else "ok"
        return {"tipo": tipo, "code": codigo, "message": ACUSES[codigo]}
    if codigo in CODIGOS_DE_RECHAZO and codigo in panel_errors.CATALOGO:
        return {"tipo": "error", "code": codigo, "message": panel_errors.CATALOGO[codigo]}
    return None


__all__ = [
    "ACCIONES", "ACUSES", "AVISO_PROPUESTAS", "CANCELAR", "CODIGOS_DE_RECHAZO",
    "IGNORAR", "REINTENTAR", "acuse", "disponibles", "ejecutar",
]
