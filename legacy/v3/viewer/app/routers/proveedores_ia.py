# -*- coding: utf-8 -*-
"""Proveedores de IA desde la web — Encargo D (P10, «proveedores por conceptos humanos»).

Pantallas (todas de ADMINISTRACIÓN; CSRF en cada POST; auditadas):

    GET  /admin/proveedores-ia            proveedores, funciones, condiciones, carga y decisiones
    POST /admin/proveedores-ia/guardar    dar de alta o editar un proveedor (credencial cifrada)
    POST /admin/proveedores-ia/activar    activarlo o desactivarlo
    POST /admin/proveedores-ia/saturado   marcar a mano «servidor local saturado»
    POST /admin/proveedores-ia/borrar     quitarlo
    POST /admin/proveedores-ia/funcion    proveedores, orden y modelo de una función
    POST /admin/proveedores-ia/mover      subir o bajar uno en el orden de una función
    POST /admin/proveedores-ia/politica   externos permitidos y umbrales de carga
    POST /admin/proveedores-ia/probar     prueba de conexión REAL (código, latencia, modelo)

Lo que se guarda aquí es lo que el worker usa en el SIGUIENTE trabajo: lo lee
del mismo almacén (`knowledge_v3.proveedores_ia`), sin reiniciar nada y sin
editar ningún fichero de entorno. La pantalla no muestra nombres de variables
de entorno ni ninguna credencial: de una clave sólo se ve su pista
(`nvapi-…3f7a`). El GET no escribe nada.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.auth import audit, db as auth_db
from app.auth.dependencies import require_admin
from app.auth.models import User
from app.routers import admin as admin_router
from app.services import proveedores_ia as puente

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

router = APIRouter(prefix="/admin/proveedores-ia")

_VOLVER = "/admin/proveedores-ia"

#: Avisos tras un POST: código estable -> frase. El código viaja en la URL de
#: vuelta; la frase NUNCA (nada de texto libre reflejado desde la petición).
AVISOS = {
    "guardado": "Proveedor guardado. El siguiente trabajo ya lo usa.",
    "activado": "Proveedor activado.",
    "desactivado": "Proveedor desactivado: no se usará en ningún trabajo.",
    "saturado": "Marcado como saturado: el contenido no reservado irá al siguiente "
                "proveedor permitido; el reservado esperará.",
    "no_saturado": "Ya no está marcado como saturado.",
    "borrado": "Proveedor quitado.",
    "funcion": "Proveedores de la función guardados.",
    "movido": "Orden cambiado.",
    "politica": "Política y umbrales guardados.",
}


def _pia():
    return puente.modulo()


def _csrf(request: Request) -> str:
    session = getattr(request.state, "session", None)
    return admin_router._get_csrf(request, session.id if session else 0)


def _csrf_valido(request: Request, token: str) -> bool:
    session = getattr(request.state, "session", None)
    return admin_router._check_csrf(request, token, session.id if session else 0)


def _auditar(admin: User, evento: str, metadata: dict[str, Any]) -> None:
    with auth_db.get_conn(admin_router._get_db_path()) as conn:
        audit.log(conn, evento, "success", user_id=admin.id,
                  username_snapshot=admin.username, metadata=metadata)


def _error(request: Request, admin: User, estado: int, mensaje: str,
           codigo: str = "IA_PROVEEDORES_ERROR") -> HTMLResponse:
    return templates.TemplateResponse(
        request, "auth/admin/juego_error.html",
        {"auth_user": admin, "codigo": codigo, "mensaje": mensaje, "volver": _VOLVER},
        status_code=estado,
    )


def _volver(aviso: str) -> RedirectResponse:
    return RedirectResponse(url=_VOLVER + "?" + urlencode({"aviso": aviso}), status_code=303)


def _vista(pia, configuracion) -> dict:
    """Lo que pinta la plantilla. Ni credenciales ni cifrados: sólo la pista."""
    proveedores = []
    for p in configuracion.proveedores:
        proveedores.append({
            "id": p.proveedor_id, "nombre": p.nombre, "tipo": p.tipo,
            "tipo_etiqueta": pia.ETIQUETA_TIPO.get(p.tipo, p.tipo),
            "endpoint": p.endpoint, "modelo": p.modelo, "activo": p.activo,
            "saturado": p.saturado, "remoto": p.remoto,
            "tiene_credencial": p.tiene_credencial, "pista": p.pista,
            "uso": p.uso, "uso_etiqueta": pia.ETIQUETA_USO.get(p.uso, p.uso),
            "visibilidades": sorted(p.visibilidades_admitidas()),
            "num_ctx": p.opcion("num_ctx"), "num_thread": p.opcion("num_thread"),
            "keep_alive": p.opcion("keep_alive"), "concurrencia": p.opcion("concurrencia"),
            "tiempo_max_s": p.opcion("tiempo_max_s"), "reintentos": p.opcion("reintentos"),
            "max_kb": p.opcion("max_kb"),
            "admite_imagenes": admite_imagenes(p),
        })
    funciones = []
    for clave, datos in pia.FUNCIONES.items():
        elegidos = configuracion.de_funcion(clave)
        ids = [p.proveedor_id for p, _m in elegidos]
        funciones.append({
            "clave": clave, "etiqueta": datos["etiqueta"], "en_uso": datos["en_uso"],
            "elegidos": [{"id": p.proveedor_id, "nombre": p.nombre, "modelo": m,
                          "remoto": p.remoto, "activo": p.activo,
                          "uso_etiqueta": pia.ETIQUETA_USO.get(p.uso, p.uso)}
                         for p, m in elegidos],
            "modelos": {p.proveedor_id: (m if m != p.modelo else "") for p, m in elegidos},
            "ids": ids,
        })
    return {"proveedores": proveedores, "funciones": funciones,
            "alcance": alcance_del_procesamiento(pia, configuracion)}


#: Clave (en `opciones_json` del proveedor) con la que se DECLARA que el
#: proveedor/modelo admite imágenes. Mismo almacén y misma forma que el resto
#: de opciones (`uso`, `visibilidades`, `max_kb`). Hasta que el motor la acepte
#: en `validar_opciones`, la pantalla la muestra como «sin declarar».
OPCION_ADMITE_IMAGENES = "admite_imagenes"


def admite_imagenes(proveedor) -> Optional[bool]:
    """`True`/`False` si está declarado; `None` si nadie lo ha declarado."""
    valor = proveedor.opciones.get(OPCION_ADMITE_IMAGENES) if isinstance(
        getattr(proveedor, "opciones", None), dict) else None
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, str) and valor in ("1", "0", "true", "false"):
        return valor in ("1", "true")
    return None


def _remoto_utilizable(pia, configuracion, proveedor) -> bool:
    """¿Podría el worker mandarle algo HOY? Las mismas condiciones que la
    cadena del motor (`knowledge_v3.providers.cadena`): activo, permitido el
    envío a remotos y con credencial. Lo reservado nunca, aunque lo sea."""
    return bool(proveedor.remoto and proveedor.activo and configuracion.externos_permitidos
                and proveedor.tiene_credencial)


def alcance_del_procesamiento(pia, configuracion) -> dict:
    """Dónde se procesa el material, dicho por funciones EN USO y por visión.

    `estado`:
      * `sin_proveedores`: ninguna función en uso tiene un servicio activo;
      * `local`: todo lo que se procesa se queda en tu infraestructura;
      * `mixto`: material de jugadores/referencia PUEDE ir a un remoto.
    Lo reservado y lo secreto nunca salen: es un tope del código, no un ajuste.
    """
    activos_en_uso, remotos = [], []
    for clave, datos in pia.FUNCIONES.items():
        if not datos.get("en_uso"):
            continue
        for p, _modelo in configuracion.de_funcion(clave):
            if not p.activo:
                continue
            activos_en_uso.append(p.nombre)
            if _remoto_utilizable(pia, configuracion, p) and p.nombre not in remotos:
                remotos.append(p.nombre)
    remotos_dados_de_alta = [p.nombre for p in configuracion.proveedores if p.remoto]
    if not activos_en_uso:
        estado = "sin_proveedores"
    elif remotos:
        estado = "mixto"
    else:
        estado = "local"
    vision = []
    for p, modelo in configuracion.de_funcion("vision"):
        vision.append({
            "nombre": p.nombre, "modelo": modelo, "remoto": p.remoto, "activo": p.activo,
            "admite_imagenes": admite_imagenes(p),
            "utilizable_remoto": _remoto_utilizable(pia, configuracion, p),
            "visibilidades": sorted(p.visibilidades_admitidas()),
        })
    return {
        "estado": estado,
        "remotos_utilizables": remotos,
        "remotos_sin_uso": [n for n in remotos_dados_de_alta if n not in remotos],
        "vision": vision,
        "vision_configurada": any(v["activo"] for v in vision),
    }


# ---------------------------------------------------------------------------
# GET
# ---------------------------------------------------------------------------

@router.get("", response_class=HTMLResponse, name="admin_proveedores_ia")
def admin_proveedores_ia(request: Request, aviso: str = "",
                         admin: User = Depends(require_admin)):
    if isinstance(admin, RedirectResponse):
        return admin
    return _pagina(request, admin, aviso=AVISOS.get(aviso))


def _pagina(request: Request, admin: User, *, aviso: Optional[str] = None,
            prueba: Optional[dict] = None, estado: int = 200) -> HTMLResponse:
    pia = _pia()
    no_disponible = None
    configuracion = pia.ConfiguracionIA()
    decisiones: list = []
    try:
        almacen = pia.AlmacenProveedores()
        configuracion = almacen.leer()
        decisiones = almacen.decisiones(30)
    except pia.ErrorDeProveedores as exc:
        no_disponible = exc.mensaje
    vista = _vista(pia, configuracion)
    return templates.TemplateResponse(
        request, "auth/admin/proveedores_ia.html",
        {
            "auth_user": admin,
            "csrf_token": _csrf(request),
            "aviso": aviso,
            "prueba": prueba,
            "no_disponible": no_disponible,
            "proveedores": vista["proveedores"],
            "funciones": vista["funciones"],
            "alcance": vista["alcance"],
            "externos_permitidos": configuracion.externos_permitidos,
            "umbrales": configuracion.umbrales,
            "umbrales_defecto": pia.UMBRALES_POR_DEFECTO,
            "estado_carga": configuracion.estado_carga,
            "decisiones": decisiones,
            "sembrado": configuracion.origen,
            "clave_maestra": pia.hay_clave_maestra(),
            "TIPOS": [(t, pia.ETIQUETA_TIPO[t]) for t in pia.TIPOS],
            "USOS": [(u, pia.ETIQUETA_USO[u]) for u in pia.USOS],
            "VISIBILIDADES": [(v, pia.ETIQUETA_VISIBILIDAD[v]) for v in pia.VISIBILIDADES],
            "VISIBILIDADES_REMOTO": sorted(pia.VISIBILIDADES_REMOTO_MAX),
            "defectos": pia.OPCIONES_POR_DEFECTO,
        },
        status_code=estado,
    )


# ---------------------------------------------------------------------------
# POST
# ---------------------------------------------------------------------------

def _con_almacen(request: Request, admin: User, csrf_token: str, accion):
    """CSRF, almacén y errores de producto en UN sitio para todos los POST."""
    if not _csrf_valido(request, csrf_token):
        return _error(request, admin, 403, "El formulario ha caducado. Vuelve a cargar "
                      "la página y repite la acción.", "CSRF")
    pia = _pia()
    try:
        return accion(pia, pia.AlmacenProveedores())
    except pia.ErrorDeProveedores as exc:
        return _error(request, admin, 400 if isinstance(exc, pia.DatoInvalido) else 409,
                      exc.mensaje, exc.codigo)


@router.post("/guardar")
async def guardar(request: Request, admin: User = Depends(require_admin)):
    if isinstance(admin, RedirectResponse):
        return admin
    formulario = await request.form()
    # Un campo AUSENTE toma su defecto; uno presente y vacío se valida tal cual.
    datos = {k: formulario.get(k) for k in (
        "nombre", "tipo", "endpoint", "modelo", "num_ctx", "num_thread", "keep_alive",
        "concurrencia", "tiempo_max_s", "reintentos", "max_kb", "uso")
        if formulario.get(k) is not None}
    datos["activo"] = "1" if formulario.get("activo") else "0"
    # Visión: la declaración «admite imágenes» viaja con las demás opciones.
    # La valida y la guarda el motor (`validar_opciones`); el visor no decide.
    datos[OPCION_ADMITE_IMAGENES] = "1" if formulario.get(OPCION_ADMITE_IMAGENES) else "0"
    datos["visibilidades"] = formulario.getlist("visibilidades")
    proveedor_id = str(formulario.get("proveedor_id") or "").strip() or None
    credencial = str(formulario.get("credencial") or "")
    borrar = bool(formulario.get("borrar_credencial"))

    def _hacer(pia, almacen):
        pid = almacen.guardar_proveedor(datos, credencial=credencial or None,
                                        borrar_credencial=borrar, proveedor_id=proveedor_id)
        _auditar(admin, audit.AI_PROVIDER_SAVED, {
            "proveedor_id": pid, "nombre": str(datos.get("nombre") or "").strip(),
            "tipo": datos.get("tipo"), "alta": proveedor_id is None,
            # Nunca el valor: solo si cambió.
            "credencial": "cambiada" if credencial.strip() else
                          ("borrada" if borrar else "sin cambios"),
        })
        return _volver("guardado")

    return _con_almacen(request, admin, str(formulario.get("csrf_token") or ""), _hacer)


@router.post("/activar")
def activar(request: Request, proveedor_id: str = Form(...), activo: str = Form(...),
            csrf_token: str = Form(...), admin: User = Depends(require_admin)):
    if isinstance(admin, RedirectResponse):
        return admin

    def _hacer(pia, almacen):
        encender = activo == "1"
        almacen.activar(proveedor_id, encender)
        _auditar(admin, audit.AI_PROVIDER_STATE_CHANGED,
                 {"proveedor_id": proveedor_id, "activo": encender})
        return _volver("activado" if encender else "desactivado")

    return _con_almacen(request, admin, csrf_token, _hacer)


@router.post("/saturado")
def saturado(request: Request, proveedor_id: str = Form(...), saturado: str = Form(...),
             csrf_token: str = Form(...), admin: User = Depends(require_admin)):
    if isinstance(admin, RedirectResponse):
        return admin

    def _hacer(pia, almacen):
        marca = saturado == "1"
        almacen.marcar_saturado(proveedor_id, marca)
        _auditar(admin, audit.AI_PROVIDER_STATE_CHANGED,
                 {"proveedor_id": proveedor_id, "saturado": marca})
        return _volver("saturado" if marca else "no_saturado")

    return _con_almacen(request, admin, csrf_token, _hacer)


@router.post("/borrar")
def borrar(request: Request, proveedor_id: str = Form(...), csrf_token: str = Form(...),
           admin: User = Depends(require_admin)):
    if isinstance(admin, RedirectResponse):
        return admin

    def _hacer(pia, almacen):
        almacen.borrar_proveedor(proveedor_id)
        _auditar(admin, audit.AI_PROVIDER_DELETED, {"proveedor_id": proveedor_id})
        return _volver("borrado")

    return _con_almacen(request, admin, csrf_token, _hacer)


@router.post("/funcion")
async def funcion(request: Request, admin: User = Depends(require_admin)):
    if isinstance(admin, RedirectResponse):
        return admin
    formulario = await request.form()
    clave = str(formulario.get("funcion") or "")

    def _hacer(pia, almacen):
        filas = []
        for p in almacen.leer().proveedores:
            if not formulario.get("incluir_" + p.proveedor_id):
                continue
            try:
                orden = int(str(formulario.get("orden_" + p.proveedor_id) or "0"))
            except ValueError:
                raise pia.DatoInvalido("El orden tiene que ser un número.")
            filas.append((orden, p.nombre, p.proveedor_id,
                          str(formulario.get("modelo_" + p.proveedor_id) or "")))
        filas.sort()
        almacen.asignar_funcion(clave, [(pid, modelo) for _o, _n, pid, modelo in filas])
        _auditar(admin, audit.AI_FUNCTION_ASSIGNED,
                 {"funcion": clave, "proveedores": [pid for _o, _n, pid, _m in filas]})
        return _volver("funcion")

    return _con_almacen(request, admin, str(formulario.get("csrf_token") or ""), _hacer)


@router.post("/mover")
def mover(request: Request, funcion: str = Form(...), proveedor_id: str = Form(...),
          sentido: str = Form(...), csrf_token: str = Form(...),
          admin: User = Depends(require_admin)):
    if isinstance(admin, RedirectResponse):
        return admin

    def _hacer(pia, almacen):
        almacen.mover(funcion, proveedor_id, 1 if sentido == "abajo" else -1)
        _auditar(admin, audit.AI_FUNCTION_ASSIGNED,
                 {"funcion": funcion, "movido": proveedor_id, "sentido": sentido})
        return _volver("movido")

    return _con_almacen(request, admin, csrf_token, _hacer)


@router.post("/politica")
async def politica(request: Request, admin: User = Depends(require_admin)):
    if isinstance(admin, RedirectResponse):
        return admin
    formulario = await request.form()

    def _hacer(pia, almacen):
        datos = {k: formulario.get(k) for k in pia.UMBRALES_POR_DEFECTO
                 if formulario.get(k) is not None}
        datos["modelo_frio_con_presion"] = "1" if formulario.get("modelo_frio_con_presion") else "0"
        umbrales = pia.validar_umbrales(datos)
        externos = bool(formulario.get("externos_permitidos"))
        almacen.fijar_politica(externos, umbrales)
        _auditar(admin, audit.AI_POLICY_UPDATED,
                 {"externos_permitidos": externos, "umbrales": umbrales})
        return _volver("politica")

    return _con_almacen(request, admin, str(formulario.get("csrf_token") or ""), _hacer)


@router.post("/probar", response_class=HTMLResponse)
def probar(request: Request, proveedor_id: str = Form(...), csrf_token: str = Form(...),
           admin: User = Depends(require_admin)):
    if isinstance(admin, RedirectResponse):
        return admin

    def _hacer(pia, almacen):
        proveedor = almacen.leer().proveedor(proveedor_id)
        if proveedor is None:
            raise pia.DatoInvalido("Ese proveedor ya no existe.")
        resultado = pia.probar_conexion(proveedor)
        _auditar(admin, audit.AI_PROVIDER_TESTED, {
            "proveedor_id": proveedor_id, "ok": resultado.ok,
            "codigo_http": resultado.codigo_http, "latencia_ms": resultado.latencia_ms,
        })
        return _pagina(request, admin, prueba={
            "proveedor": proveedor.nombre, "ok": resultado.ok,
            "codigo_http": resultado.codigo_http, "latencia_ms": resultado.latencia_ms,
            "modelo_existe": resultado.modelo_existe, "mensaje": resultado.mensaje,
            "codigo_respuesta": resultado.codigo_respuesta,
        })

    return _con_almacen(request, admin, csrf_token, _hacer)
