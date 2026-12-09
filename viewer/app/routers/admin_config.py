"""Configuración efectiva del servicio, de solo lectura y solo para administración (P1 · A16).

Un único `GET`. No escribe nada, no ofrece ningún formulario y no muestra ningún
secreto: de la credencial del grafo se dice cómo se declara, nunca su valor, su
longitud ni la ruta de su fichero (ver `app.configuracion_efectiva`).

La guarda es `require_admin`, la misma que el resto de `/admin/*`: con la
autenticación apagada no hay identidad que pueda ser administradora y la
pantalla no se sirve (redirige a la entrada, o 401 por API).
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.auth.dependencies import require_admin
from app.auth.models import User
from app.configuracion_efectiva import configuracion_efectiva

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

router = APIRouter()


# `def` y no `async def`: comprobar el montaje de la biblioteca toca el sistema
# de ficheros (un FUSE colgado puede tardar). Starlette lo ejecuta en un hilo y
# el bucle de eventos sigue atendiendo, igual que `health_admin` (NAV-06).
@router.get("/admin/configuracion", response_class=HTMLResponse, name="admin_config")
def admin_configuracion(request: Request, admin: User = Depends(require_admin)):
    """La configuración que el servicio está usando AHORA. Solo lectura."""
    if isinstance(admin, RedirectResponse):
        return admin
    return templates.TemplateResponse(
        request, "auth/admin/configuracion.html",
        {"config": configuracion_efectiva()},
    )
