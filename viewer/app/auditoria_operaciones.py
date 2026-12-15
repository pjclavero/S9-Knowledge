"""Auditoria PERSISTENTE de las acciones de operaciones (J-1 y G-1).

Las acciones sobre un trabajo (reintentar, cancelar, ignorar) y deshacer un
apply dejaban rastro solo en el log del proceso, que rota y no se consulta
desde la web. Aqui van a la MISMA tabla de auditoria append-only que ya usan
la gestion de juegos y de partidas (M-1/R-2): `audit_events` de la base de
autenticacion, visible en `/admin/audit`.

Se registra el desenlace de la accion Y los rechazos previos a ella: rol
insuficiente (`ACCESS_DENIED`, motivo `ROL`) y CSRF invalido (`ACCESS_DENIED`,
motivo `CSRF`). Un rastro que solo guarda los exitos no es auditoria.

Deshacer tiene ademas su propia cadena en el almacen de revision (la del
writer: `ATTEMPTED` y el desenlace, `v3_apply._AuditoriaDelAlmacen`); esto no la
sustituye, la acompana con el quien y el resultado visto desde la web.

FALLO DE LA AUDITORIA: si la base no se puede escribir, se dice en el log con
`exception` y NO se tapa el desenlace de la accion: la accion ya ocurrio (o ya
se rechazo) y mentir sobre ella por no poder apuntarla seria peor. Los
rechazos no cambian nada, y las acciones que cambian algo tienen su propio
registro en el almacen correspondiente (la cola guarda la transicion; el
almacen de revision, la cadena del writer).
"""
from __future__ import annotations

import logging
from typing import Any, Optional

log = logging.getLogger("s9k.audit")

#: Resultados de un evento.
RESULTADO_OK = "success"
RESULTADO_RECHAZADO = "rejected"
RESULTADO_DENEGADO = "denied"

#: Motivos de un `ACCESS_DENIED` en estas rutas.
MOTIVO_ROL = "ROL"
MOTIVO_CSRF = "CSRF"


def _usuario(user: Any) -> tuple[Optional[int], Optional[str]]:
    ident = getattr(user, "id", None)
    nombre = getattr(user, "username", None)
    return (ident if isinstance(ident, int) else None,
            nombre if isinstance(nombre, str) else None)


def registrar(
    evento: str,
    resultado: str,
    *,
    capacidad: str,
    user: Any = None,
    route: Optional[str] = None,
    method: Optional[str] = "POST",
    metadata: Optional[dict] = None,
) -> bool:
    """Escribe UN evento en `audit_events`. Devuelve si quedo escrito."""
    from app.auth import audit as auth_audit  # noqa: PLC0415
    from app.auth import db as auth_db  # noqa: PLC0415
    from app.routers import admin as admin_router  # noqa: PLC0415

    user_id, nombre = _usuario(user)
    datos = {"capacidad": capacidad, **(metadata or {})}
    try:
        with auth_db.get_conn(admin_router._get_db_path()) as conn:
            auth_audit.log(conn, evento, resultado, user_id=user_id,
                           username_snapshot=nombre, route=route, method=method,
                           metadata=datos)
        return True
    except Exception:  # noqa: BLE001 - ver «FALLO DE LA AUDITORIA» arriba
        log.exception("no se pudo persistir la auditoria %s/%s de %s",
                      evento, resultado, capacidad)
        return False


def denegado(motivo: str, *, capacidad: str, user: Any = None,
             route: Optional[str] = None, metadata: Optional[dict] = None) -> bool:
    """Un rechazo ANTES de la accion (rol o CSRF).

    CON LA AUTENTICACION APAGADA NO SE PERSISTE (decision de la revision de
    #310). Entonces la API de administracion rechaza a TODO el mundo por
    construccion (`require_api_admin`: 403 sin identidad) y no hay usuario que
    atribuir: cada peticion seria una fila anonima mas en `audit_events`, y un
    bucle de peticiones llenaria la tabla. El rechazo se queda en el log del
    proceso (`log.warning`), que es donde se ve un despliegue mal configurado.
    """
    from app.auth import audit as auth_audit  # noqa: PLC0415
    from app.auth.config import get_auth_settings  # noqa: PLC0415

    if not get_auth_settings().S9K_AUTH_ENABLED:
        log.warning("capacidad=%s resultado=DENEGADO motivo=%s (autenticacion apagada: "
                    "no se persiste)", capacidad, motivo)
        return False
    log.warning("capacidad=%s resultado=DENEGADO motivo=%s operador=%s",
                capacidad, motivo, _usuario(user)[1])
    return registrar(auth_audit.ACCESS_DENIED, RESULTADO_DENEGADO, capacidad=capacidad,
                     user=user, route=route,
                     metadata={"motivo": motivo, **(metadata or {})})
