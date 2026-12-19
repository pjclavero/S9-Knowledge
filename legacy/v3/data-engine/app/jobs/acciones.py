"""Acciones MANUALES sobre un trabajo: reintentar, cancelar e ignorar (J-1).

UNA SOLA DEFINICION, DOS PUERTAS
--------------------------------
La consola (`cli/jobs.py retry|cancel|ignore`) y la web (la ficha `/jobs/{id}`
y `POST /api/jobs/{id}/retry|cancel|ignore`) llaman a ESTAS funciones. Antes
la consola reencolaba cualquier trabajo en cualquier estado (incluido uno en
curso) y cancelaba sin mirar nada; ahora las dos puertas aplican las mismas
reglas, y la regla de estado se comprueba dentro de la misma transaccion que
escribe (`job_store.transicion_manual`).

LAS REGLAS (EXT §8.2, `ESPECIFICACIONES_PENDIENTES` §7, J-1)
-----------------------------------------------------------
* REINTENTAR: un trabajo FALLIDO (o uno cancelado o ignorado, que vuelve a la
  cola) pasa a `pending` con los intentos a cero y sin el error anterior. Si su
  fallo es PERMANENTE --el handler lo declaro asi: un PDF escaneado, un plazo
  agotado, una credencial que no sirve-- no se reintenta salvo que la persona
  lo pida EXPRESAMENTE (`forzar`): repetirlo dara el mismo fallo, y en una
  maquina compartida con el grafo un trabajo que agota la memoria no se relanza
  por inercia.
* CANCELAR: un trabajo PENDIENTE o EN CURSO pasa a `cancelled`. Si esta en
  curso, el worker lo ve en unos segundos (deja de ser su dueno) y TERMINA el
  proceso hijo del trabajo (`jobs.limites`): no se espera a que acabe.
* IGNORAR: un trabajo pendiente, fallido, omitido o a la espera de datos pasa
  a `ignored`: «visto, no se reintenta». Conserva su error.

LO QUE CANCELAR NO HACE (F4)
----------------------------
No retira las propuestas que el trabajo YA hubiera publicado en la cola de
revision. Una ingesta publica su paquete de propuestas al TERMINAR; un
trabajo cancelado antes de eso no publica nada, y uno que ya lo publico
deja las propuestas donde estaban, con las decisiones que una persona ya
haya tomado sobre ellas (la revision es append-only). Retirarlas es el paquete
J-2 de la especificacion; mientras no exista, la pantalla lo dice.
"""
from __future__ import annotations

from typing import Optional

from jobs import job_store

REINTENTAR = "reintentar"
CANCELAR = "cancelar"
IGNORAR = "ignorar"
ACCIONES = (REINTENTAR, CANCELAR, IGNORAR)

#: Desde que estados se admite cada accion. El resto se rechaza con codigo.
DESDE = {
    REINTENTAR: frozenset({"failed", "cancelled", "ignored"}),
    CANCELAR: frozenset({"pending", "running"}),
    IGNORAR: frozenset({"pending", "failed", "skipped", "needs_metadata"}),
}

#: Codigos de desenlace. Los de exito y los de rechazo, estables.
OK_REINTENTADO = "JOB_RETRIED"
OK_CANCELADO = "JOB_CANCELLED_BY_OPERATOR"
OK_CANCELADO_EN_CURSO = "JOB_CANCEL_STOPPING"
OK_IGNORADO = "JOB_IGNORED"
NO_EXISTE = "JOB_NOT_FOUND"
NO_SE_PUEDE_REINTENTAR = "JOB_RETRY_NOT_ALLOWED"
NO_SE_PUEDE_CANCELAR = "JOB_CANCEL_NOT_ALLOWED"
NO_SE_PUEDE_IGNORAR = "JOB_IGNORE_NOT_ALLOWED"
FALLO_PERMANENTE = "JOB_RETRY_PERMANENT"
ACCION_DESCONOCIDA = "JOB_ACTION_UNKNOWN"

_RECHAZO_POR_ACCION = {
    REINTENTAR: NO_SE_PUEDE_REINTENTAR,
    CANCELAR: NO_SE_PUEDE_CANCELAR,
    IGNORAR: NO_SE_PUEDE_IGNORAR,
}


class AccionRechazada(Exception):
    """La accion no se aplica. Lleva un CODIGO estable y el estado observado."""

    def __init__(self, code: str, estado: Optional[str] = None):
        super().__init__(code)
        self.code = code
        self.estado = estado


def codigos_permanentes(job_type: Optional[str]) -> Optional[frozenset]:
    """Codigos de fallo que el handler de ``job_type`` declara PERMANENTES.

    `None` = no se pudo leer la declaracion (el handler no carga en este
    proceso). Quien llama lo trata como «no consta que se pueda reintentar»:
    falla cerrado y pide la confirmacion expresa.
    """
    if job_type == "ingest_v3":
        try:
            from jobs.handlers.ingest_v3 import PERMANENTES  # noqa: PLC0415
        except Exception:  # noqa: BLE001 - motor ausente en este proceso
            return None
        return frozenset(PERMANENTES)
    # Los demas handlers no declaran fallos permanentes: todo fallo suyo se
    # considera reintentable, que es lo mismo que decide el worker.
    return frozenset()


def es_permanente(job: dict) -> bool:
    """¿El ULTIMO fallo del trabajo es de los que no cambian reintentando?"""
    codigo = (job or {}).get("error_code")
    if not codigo:
        return False
    permanentes = codigos_permanentes((job or {}).get("job_type"))
    if permanentes is None:
        return True
    return codigo in permanentes


def disponibles(job: Optional[dict]) -> dict:
    """Que acciones admite el trabajo AHORA, para pintar los botones.

    No sustituye a la comprobacion de `ejecutar`: la pantalla puede estar
    desfasada, y por eso la regla se vuelve a aplicar al escribir.
    """
    estado = str((job or {}).get("status") or "")
    return {
        REINTENTAR: estado in DESDE[REINTENTAR],
        CANCELAR: estado in DESDE[CANCELAR],
        IGNORAR: estado in DESDE[IGNORAR],
        "permanente": bool(job) and es_permanente(job),
        "en_curso": estado == "running",
    }


def ejecutar(accion: str, job_id: str, *, db_path: str, forzar: bool = False) -> dict:
    """Aplica ``accion`` a ``job_id``. Devuelve el desenlace o levanta `AccionRechazada`.

    Desenlace: ``{"code", "accion", "job_id", "previo"}``.
    """
    if accion not in ACCIONES:
        raise AccionRechazada(ACCION_DESCONOCIDA)
    job = job_store.get_job(job_id, db_path=db_path) if job_id else None
    if job is None:
        raise AccionRechazada(NO_EXISTE)
    estado = job.get("status")
    if estado not in DESDE[accion]:
        raise AccionRechazada(_RECHAZO_POR_ACCION[accion], estado)
    if accion == REINTENTAR and es_permanente(job) and not forzar:
        raise AccionRechazada(FALLO_PERMANENTE, estado)
    hecho = job_store.transicion_manual(job_id, accion, DESDE[accion], db_path=db_path)
    if hecho["previo"] is None:
        raise AccionRechazada(NO_EXISTE)
    if not hecho["ok"]:
        # Cambio de estado entre la lectura y la escritura (el worker lo tomo o
        # lo cerro): la regla se aplica al estado de AHORA, no al leido.
        raise AccionRechazada(_RECHAZO_POR_ACCION[accion], hecho["previo"])
    if accion == REINTENTAR:
        code = OK_REINTENTADO
    elif accion == CANCELAR:
        code = OK_CANCELADO_EN_CURSO if hecho["previo"] == "running" else OK_CANCELADO
    else:
        code = OK_IGNORADO
    return {"code": code, "accion": accion, "job_id": job_id, "previo": hecho["previo"]}


def reintentar(job_id: str, *, db_path: str, forzar: bool = False) -> dict:
    return ejecutar(REINTENTAR, job_id, db_path=db_path, forzar=forzar)


def cancelar(job_id: str, *, db_path: str) -> dict:
    return ejecutar(CANCELAR, job_id, db_path=db_path)


def ignorar(job_id: str, *, db_path: str) -> dict:
    return ejecutar(IGNORAR, job_id, db_path=db_path)


#: Frases para la CONSOLA. La web usa las suyas (`app.panel_errors`), con el
#: mismo codigo: el codigo es la API, la frase es para quien lee.
FRASES_CONSOLA = {
    OK_REINTENTADO: "Trabajo reencolado (pending, intentos a cero).",
    OK_CANCELADO: "Trabajo cancelado.",
    OK_CANCELADO_EN_CURSO: ("Trabajo cancelado; estaba en curso y el worker detiene "
                            "su proceso en unos segundos."),
    OK_IGNORADO: "Trabajo marcado como ignorado; no se reintentara.",
    NO_EXISTE: "No se encontro el trabajo.",
    NO_SE_PUEDE_REINTENTAR: "Solo se reintenta un trabajo fallido, cancelado o ignorado.",
    NO_SE_PUEDE_CANCELAR: "Solo se cancela un trabajo pendiente o en curso.",
    NO_SE_PUEDE_IGNORAR: "Solo se ignora un trabajo pendiente, fallido, omitido o sin datos.",
    FALLO_PERMANENTE: ("El fallo de este trabajo es permanente: reintentarlo dara el "
                       "mismo error. Para reintentarlo igualmente, usa --forzar."),
    ACCION_DESCONOCIDA: "Accion desconocida.",
}


__all__ = [
    "ACCIONES", "AccionRechazada", "CANCELAR", "DESDE", "IGNORAR", "REINTENTAR",
    "cancelar", "codigos_permanentes", "disponibles", "ejecutar", "es_permanente",
    "ignorar", "reintentar",
]
