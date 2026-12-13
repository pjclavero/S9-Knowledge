"""J-1. Reintentar, cancelar e ignorar un trabajo DESDE LA WEB.

LA SEGUNDA COSTURA DE ESCRITURA DEL VISOR HACIA LA COLA
-------------------------------------------------------
La primera es `chassis_operations._crear_job` (encolar una ingesta). Esta es la
de las acciones manuales, y tampoco decide nada por su cuenta: llama a
`jobs.acciones` del motor, que es la MISMA funcion que usa la consola
(`data-engine/app/cli/jobs.py retry|cancel|ignore`). Las reglas de estado, la
del fallo permanente y la transaccion que las comprueba al escribir viven
alli, una sola vez.

Y TAMBIEN SUS NOMBRES. Las acciones (`REINTENTAR`, `CANCELAR`, `IGNORAR`) y los
codigos de desenlace se importan de `jobs.acciones`; aqui no se redeclaran
(revision del PR #310). Lo unico propio del visor es el codigo
`QUEUE_UNAVAILABLE` (sin cola no hay motor al que preguntar).

`app.jobs_client` sigue siendo de SOLO LECTURA: no se le anade escritura.

LO QUE ESTE MODULO SI PONE
--------------------------
* el AMBITO: una persona solo actua sobre un trabajo que puede ver
  (`jobs_client.scoped_job`); uno fuera de su ambito responde igual que uno
  que no existe (`JOB_NOT_FOUND`), sin revelar que existe;
* el ACUSE para la pantalla. Las frases de la web, de exito y de rechazo,
  estan en UN catalogo: `app.panel_errors` (`ACUSES_DE_TRABAJO` y `CATALOGO`).
  Las de la consola estan en `jobs.acciones.FRASES_CONSOLA`, con los mismos
  codigos: el codigo es la API, la frase es para quien lee.
"""
from __future__ import annotations

from typing import Optional

from app import jobs_client, panel_errors


def _modulo():
    """`jobs.acciones` del motor, o `None` si el motor no esta en este despliegue."""
    if jobs_client._load_job_store() is None:
        return None
    try:
        from jobs import acciones  # type: ignore  # noqa: PLC0415

        return acciones
    except Exception:  # noqa: BLE001 - sin motor no hay acciones, y se dice
        return None


_MOTOR = _modulo()

#: Lo propio del visor: no hay cola (o no hay motor) a la que preguntar.
COLA_NO_DISPONIBLE = "QUEUE_UNAVAILABLE"

if _MOTOR is not None:
    REINTENTAR = _MOTOR.REINTENTAR
    CANCELAR = _MOTOR.CANCELAR
    IGNORAR = _MOTOR.IGNORAR
    ACCIONES = tuple(_MOTOR.ACCIONES)
    OK_CANCELADO = _MOTOR.OK_CANCELADO
    OK_CANCELADO_EN_CURSO = _MOTOR.OK_CANCELADO_EN_CURSO
    #: Rechazos que puede devolver el motor, mas el propio del visor.
    CODIGOS_DE_RECHAZO = (
        _MOTOR.NO_EXISTE, _MOTOR.NO_SE_PUEDE_REINTENTAR, _MOTOR.NO_SE_PUEDE_CANCELAR,
        _MOTOR.NO_SE_PUEDE_IGNORAR, _MOTOR.FALLO_PERMANENTE, _MOTOR.ACCION_DESCONOCIDA,
        COLA_NO_DISPONIBLE,
    )
    NO_EXISTE = _MOTOR.NO_EXISTE
    ACCION_DESCONOCIDA = _MOTOR.ACCION_DESCONOCIDA
else:  # pragma: no cover - despliegue sin motor: ninguna accion es posible
    REINTENTAR = CANCELAR = IGNORAR = None
    ACCIONES = ()
    OK_CANCELADO = OK_CANCELADO_EN_CURSO = None
    CODIGOS_DE_RECHAZO = (COLA_NO_DISPONIBLE,)
    NO_EXISTE = ACCION_DESCONOCIDA = None

#: El catalogo de exitos, por referencia (no una copia): `app.panel_errors`.
ACUSES = panel_errors.ACUSES_DE_TRABAJO
AVISO_PROPUESTAS = panel_errors.AVISO_PROPUESTAS_DE_TRABAJO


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
    modulo = _modulo()
    if modulo is None:
        return {"ok": False, "code": COLA_NO_DISPONIBLE, "estado": None}
    if accion not in modulo.ACCIONES:
        return {"ok": False, "code": modulo.ACCION_DESCONOCIDA, "estado": None}
    if not job_id or jobs_client.scoped_job(scope, job_id) is None:
        return {"ok": False, "code": modulo.NO_EXISTE, "estado": None}
    db_path = jobs_client._resolve_db_path()
    if not db_path:
        return {"ok": False, "code": COLA_NO_DISPONIBLE, "estado": None}
    try:
        hecho = modulo.ejecutar(accion, job_id, db_path=db_path, forzar=bool(forzar))
    except modulo.AccionRechazada as exc:
        return {"ok": False, "code": exc.code, "estado": exc.estado}
    except Exception as exc:  # noqa: BLE001 - nada tecnico llega a la pantalla
        panel_errors.registrar(COLA_NO_DISPONIBLE, exc, trabajo=job_id, accion=accion)
        return {"ok": False, "code": COLA_NO_DISPONIBLE, "estado": None}
    return {"ok": True, "code": hecho["code"], "estado": hecho.get("previo")}


def dejo_propuestas(job_id: Optional[str]) -> Optional[bool]:
    """¿Alguna corrida de ``job_id`` dejo propuestas para revisar?

    Se mira el almacen de propuestas por la atribucion que cada paquete declara
    (`package_runs`, el bloque `run` del sobre). `None` = no se pudo saber
    (almacen ausente o ilegible): quien lo pinta no puede afirmar ni que si ni
    que no.

    Existe por la revision del PR #310: cancelar un trabajo PENDIENTE decia «no
    ha dejado nada para revisar», y un pendiente puede ser el reintento de uno
    que YA publico (una corrida anterior que fallo o se cancelo despues de
    dejar su paquete).
    """
    if not job_id:
        return None
    try:
        from app.services.v3_review import ReviewService, load_proposals  # noqa: PLC0415

        propuestas = load_proposals(ReviewService().proposals_dir)
    except Exception:  # noqa: BLE001 - no se sabe, y se dice
        return None
    return any(job_id in (p.get("package_runs") or ()) for p in propuestas)


def acuse(codigo: Optional[str], *, job_id: Optional[str] = None) -> Optional[dict]:
    """El acuse que se pinta tras una accion. Solo codigos de catalogo CERRADO.

    Un codigo inventado en la URL no pinta nada: no se refleja texto arbitrario.

    Cancelar un trabajo que NO estaba en marcha (`JOB_CANCELLED_BY_OPERATOR`)
    se dice segun lo que consta del trabajo: si una corrida anterior ya dejo
    propuestas, siguen en la revision; si no consta ninguna, no dejo nada; y si
    no se puede saber, se dice eso.
    """
    if not codigo:
        return None
    if codigo in ACUSES:
        tipo = "aviso" if codigo == OK_CANCELADO_EN_CURSO else "ok"
        mensaje = ACUSES[codigo]
        if codigo == OK_CANCELADO:
            publico = dejo_propuestas(job_id)
            if publico is True:
                mensaje = panel_errors.ACUSE_CANCELADO_CON_PROPUESTAS_PREVIAS
                tipo = "aviso"
            elif publico is None:
                mensaje = panel_errors.ACUSE_CANCELADO_SIN_SABER_SI_PUBLICO
                tipo = "aviso"
        return {"tipo": tipo, "code": codigo, "message": mensaje}
    if codigo in CODIGOS_DE_RECHAZO and codigo in panel_errors.CATALOGO:
        return {"tipo": "error", "code": codigo, "message": panel_errors.CATALOGO[codigo]}
    return None


__all__ = [
    "ACCIONES", "ACUSES", "AVISO_PROPUESTAS", "CANCELAR", "CODIGOS_DE_RECHAZO",
    "COLA_NO_DISPONIBLE", "IGNORAR", "REINTENTAR", "acuse", "dejo_propuestas",
    "disponibles", "ejecutar",
]
