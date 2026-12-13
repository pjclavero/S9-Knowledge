# -*- coding: utf-8 -*-
"""Juegos y glosario desde la web — paquete P3 (A12 y A47).

Pantallas (todas de ADMINISTRACIÓN; sólo un administrador escribe):

    GET  /admin/juegos                          juegos de la bóveda y alta
    POST /admin/juegos/nuevo                    dar de alta un juego en una carpeta que ya existe
    GET  /admin/juegos/glosario?juego=<carpeta> perfil y catálogo de un juego
    POST /admin/juegos/glosario/perfil          nombre y títulos del juego
    POST /admin/juegos/glosario/entidad         crear o editar una entrada del catálogo
    POST /admin/juegos/glosario/entidad/borrar  quitar una entrada del catálogo
    GET  /admin/juegos/candidato                decidir sobre un candidato de la revisión
    POST /admin/juegos/candidato/incorporar     incorporarlo al catálogo (alias o entrada nueva)
    POST /admin/juegos/candidato/descartar      descartarlo

El juego se identifica por su CARPETA, que sólo se acepta si coincide con una
de las que enumera la bóveda (`glosario_juego.juego_por_carpeta`). El juego al
que va un candidato NO lo elige el navegador: sale del workspace del propio
candidato (`glosario_juego.juego_de_workspace`), y si el formulario dice otro,
se rechaza. Todo lo que se escribe pasa por `vault_writer` (huella; en el sitio
con respaldo si el fichero es del operador, temporal + rename si es del
servicio o nuevo; copias del original y de la versión anterior) y queda en la
auditoría con quién, qué y los sha256 de antes y después.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app import deps
from app import glosario_juego as gj
from app import vault_writer
from app.auth import audit, db as auth_db
from app.auth.dependencies import require_admin
from app.auth.models import User
from app.authz import autoridad_workspace
from app.authz.dependencies import get_visibility_scope
from app.authz.scope import VisibilityScope
from app.routers import admin as admin_router
from app.routers import v3_review as v3_router
from app.services.v3_review import ProposalStoreUnavailable, store_unavailable_view
from app.services import v3_review_store

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

router = APIRouter(prefix="/admin/juegos")

_VOLVER_JUEGOS = "/admin/juegos"
_MENSAJE_CONFLICTO = (
    "Alguien ha cambiado este documento del juego mientras lo editabas. Vuelve a "
    "cargar la página: no se ha guardado nada, para no pisar su cambio."
)
_MENSAJE_NO_ESCRIBIBLE = (
    "La carpeta del juego en la bóveda no admite que S9 Knowledge escriba en ella "
    "de forma segura. La bóveda es contenido del operador: la aplicación no cambia "
    "sus permisos ni guarda el glosario en otro sitio. No se ha cambiado nada."
)


class _Fallo(Exception):
    """Respuesta de error ya decidida: código y mensaje de producto."""

    def __init__(self, estado: int, mensaje: str, volver: str = _VOLVER_JUEGOS):
        super().__init__(mensaje)
        self.estado = estado
        self.mensaje = mensaje
        self.volver = volver


def _ahora() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _url_glosario(carpeta: str) -> str:
    return "/admin/juegos/glosario?" + urlencode({"juego": carpeta})


def _url_candidatos(workspace: str) -> str:
    return "/v3/review/glossary-candidates?" + urlencode({"workspace": workspace})


def _csrf(request: Request) -> str:
    session = getattr(request.state, "session", None)
    return admin_router._get_csrf(request, session.id if session else 0)


def _exigir_csrf(request: Request, token: str, volver: str) -> None:
    session = getattr(request.state, "session", None)
    if not admin_router._check_csrf(request, token, session.id if session else 0):
        raise _Fallo(403, "El formulario ha caducado. Vuelve a cargar la página y repite la acción.", volver)


def _huella(texto: str, volver: str) -> vault_writer.Huella:
    try:
        return vault_writer.Huella.desde_texto(texto)
    except ValueError:
        raise _Fallo(400, "El formulario no es válido. Vuelve a cargar la página.", volver)


def _pagina_error(request: Request, admin: User, fallo: _Fallo) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "auth/admin/juego_error.html",
        {"auth_user": admin, "codigo": fallo.estado, "mensaje": fallo.mensaje,
         "volver": fallo.volver},
        status_code=fallo.estado,
    )


def _auditar(admin: User, evento: str, metadata: dict[str, Any]) -> None:
    with auth_db.get_conn(admin_router._get_db_path()) as conn:
        audit.log(conn, evento, "success", user_id=admin.id,
                  username_snapshot=admin.username, metadata=metadata)


def _resumen_escritura(resultados) -> list[dict[str, Any]]:
    return [
        {"documento": r.documento, "sha_antes": r.sha_antes, "sha_despues": r.sha_despues,
         "copia_anterior": r.copia_anterior, "copia_original": r.copia_original,
         "sin_cambios": r.sin_cambios}
        for r in resultados
    ]


_MENSAJE_RESPALDO_PENDIENTE = (
    "Una escritura anterior de este documento se interrumpió y dejó un respaldo "
    "que no se puede resolver solo (el documento ha cambiado desde entonces). No "
    "se ha tocado nada: quien administre la bóveda tiene que revisar el documento "
    "y su respaldo antes de volver a editarlo desde aquí."
)


def _escribir(volver: str, escritura: Callable[[], Any]):
    """Traduce los errores de la autoridad de escritura a mensajes de producto."""
    try:
        return escritura()
    except gj.ErrorDeGlosario as exc:
        raise _Fallo(exc.estado_http, exc.mensaje, volver)
    except vault_writer.EntradaInvalidaError as exc:
        raise _Fallo(400, str(exc), volver)
    except vault_writer.RespaldoPendienteError:
        # Antes de `ConflictoEscrituraError`, que es su clase madre: no es que
        # otra persona haya editado, es una escritura interrumpida.
        raise _Fallo(409, _MENSAJE_RESPALDO_PENDIENTE, volver)
    except vault_writer.ConflictoEscrituraError:
        raise _Fallo(409, _MENSAJE_CONFLICTO, volver)
    except vault_writer.RutaNoSeguraError:
        raise _Fallo(400, "La carpeta del juego no es una carpeta normal de la bóveda "
                          "(enlace simbólico o fuera de la bóveda): no se toca.", volver)
    except (vault_writer.DestinoNoSeguroError, OSError):
        raise _Fallo(409, _MENSAJE_NO_ESCRIBIBLE, volver)


def _con_fallos(request: Request, admin: User, accion: Callable[[], Any]):
    try:
        return accion()
    except _Fallo as fallo:
        return _pagina_error(request, admin, fallo)
    except gj.ErrorDeGlosario as exc:
        return _pagina_error(request, admin, _Fallo(exc.estado_http, exc.mensaje))


# ---------------------------------------------------------------------------
# A12 — juegos de la bóveda y alta
# ---------------------------------------------------------------------------

@router.get("", response_class=HTMLResponse, name="admin_juegos")
def admin_juegos(request: Request, admin: User = Depends(require_admin)):
    if isinstance(admin, RedirectResponse):
        return admin
    juegos: list[gj.Juego] = []
    boveda_no_disponible: Optional[str] = None
    declarados: dict = {}
    ilegibles: list = []
    try:
        juegos = gj.listar_juegos()
        declarados, ilegibles = gj.declaraciones_en_la_boveda()
    except gj.BovedaNoDisponible as exc:
        boveda_no_disponible = exc.mensaje
    # M-5: el alta de un segundo juego (y siguientes) YA NO está cerrada. Lo
    # que se sigue impidiendo es repetir el identificador de un juego que otra
    # carpeta ya declara (N-4); el formulario lo dice, y `dar_de_alta` lo
    # comprueba de nuevo dentro de su cerrojo global. Mientras alguna carpeta
    # tenga un perfil ilegible no se puede comprobar eso, y la pantalla no
    # ofrece el alta (la MISMA comprobación que hace `dar_de_alta`).
    alta_cerrada = bool(ilegibles)
    del_despliegue = autoridad_workspace.declaracion_de_entorno()
    identificadores = {
        j.carpeta: gj.identificador_para_alta(
            j.carpeta, del_despliegue,
            gj.dados_de_alta(j.ruta.parent,
                             {ws: c for ws, c in declarados.items() if c != j.carpeta}))
        for j in juegos if j.estado == gj.SIN_ALTA
    }
    repetidos = [j for j in juegos if j.estado == gj.JUEGO_REPETIDO]
    return templates.TemplateResponse(
        request, "auth/admin/juegos.html",
        {
            "auth_user": admin,
            "juegos": juegos,
            "repetidos": repetidos,
            # Juegos DADOS DE ALTA (con perfil): una carpeta sin perfil ya es un
            # juego para leer e ingerir, pero el alta sigue como estaba.
            "hay_juegos": bool(juegos) and bool(
                gj.dados_de_alta(juegos[0].ruta.parent, declarados)),
            "alta_cerrada": alta_cerrada,
            "ilegibles": ilegibles,
            "aviso_juego_por_defecto": admin_router._aviso_acceso_heredado(),
            "boveda_no_disponible": boveda_no_disponible,
            "identificadores": identificadores,
            "csrf_token": _csrf(request),
            "SIN_ALTA": gj.SIN_ALTA,
            "DADO_DE_ALTA": gj.DADO_DE_ALTA,
            "JUEGO_REPETIDO": gj.JUEGO_REPETIDO,
        },
    )


@router.post("/nuevo")
def admin_juegos_alta(
    request: Request,
    carpeta: str = Form(...),
    nombre: str = Form(""),
    identificador: str = Form(""),
    confirmar_identificador: str = Form(""),
    csrf_token: str = Form(...),
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin

    def _alta():
        _exigir_csrf(request, csrf_token, _VOLVER_JUEGOS)
        alta = _escribir(_VOLVER_JUEGOS, lambda: gj.dar_de_alta(
            carpeta.strip(), nombre, identificador,
            declarado_por_despliegue=autoridad_workspace.declaracion_de_entorno(),
            confirmar_nuevo=confirmar_identificador == "si",
        ))
        # Se audita SIEMPRE que algo se escribió, también si el alta quedó a
        # medias (perfil sí, glosario vacío no): `resultado` lo dice.
        _auditar(admin, audit.GAME_REGISTERED, {
            "carpeta": alta.juego.carpeta, "workspace": alta.juego.workspace,
            "nombre": alta.juego.nombre,
            "resultado": "parcial" if alta.aviso else "completo",
            "aviso": alta.aviso,
            "documentos": _resumen_escritura(alta.resultados),
        })
        return RedirectResponse(url=_url_glosario(alta.juego.carpeta), status_code=303)

    return _con_fallos(request, admin, _alta)


# ---------------------------------------------------------------------------
# A12 — el glosario de un juego (perfil + catálogo)
# ---------------------------------------------------------------------------

def _proveedor():
    """El proveedor de grafo del visor, o ``None`` si no se puede construir (por
    ejemplo, Neo4j sin configurar). Se llama aquí, no como dependencia de la
    ruta: un proveedor que no se construye no puede tumbar la pantalla."""
    try:
        return deps.get_provider()
    except Exception:  # noqa: BLE001
        return None


def _ya_en_el_conocimiento(workspace: Optional[str], ids: list[str]) -> Optional[set[str]]:
    """Qué entradas del glosario están YA en el conocimiento (el grafo), o
    ``None`` si no se ha podido comprobar.

    Importa porque HOY la ingesta del producto (que siempre lee el grafo) usa el
    glosario sólo para lo que todavía NO está en el conocimiento: para una
    entidad que ya existe, reconoce por lo que el grafo tiene, y un cambio de
    nombre, tipo o alias hecho aquí no cambia ese reconocimiento
    (`ingest_cli.merge_catalogo`). La pantalla tiene que decirlo, entrada a
    entrada. Llevar el glosario también a esas entidades es otro trabajo (P3b).
    """
    if not workspace or not ids:
        return set() if workspace else None
    proveedor = _proveedor()
    if proveedor is None:
        return None
    try:
        if not proveedor.is_connected():
            return None
        acotado = frozenset({workspace})
        return {i for i in ids if proveedor.entity(i, workspaces=acotado) is not None}
    except Exception:  # noqa: BLE001 — no poder mirar no es «no está»
        return None


def _vista_entidades(datos: Any, en_conocimiento: Optional[set[str]] = None) -> list[dict[str, Any]]:
    filas = []
    for entidad in gj.entidades(datos):
        alias = [a for a in (entidad.get("aliases") or []) if isinstance(a, str)]
        entity_id = str(entidad.get("entity_id"))
        filas.append({
            "entity_id": entity_id,
            "nombre": str(entidad.get("name")),
            "tipo": entidad.get("type"),
            "tipo_nombre": gj.NOMBRE_TIPO.get(entidad.get("type"), str(entidad.get("type"))),
            "alias": alias,
            "alias_texto": "\n".join(alias),
            "pendiente_de_crear": bool(entidad.get("provisional")),
            # True: ya en el conocimiento; False: todavía no; None: no se sabe.
            "en_conocimiento": (None if en_conocimiento is None
                                else entity_id in en_conocimiento),
        })
    return sorted(filas, key=lambda f: (f["tipo_nombre"], gj.clave(f["nombre"])))


@router.get("/glosario", response_class=HTMLResponse, name="admin_juego_glosario")
def admin_juego_glosario(
    request: Request,
    juego: str = Query(""),
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin

    def _ver_glosario():
        registrado = gj.juego_registrado(juego)
        perfil = gj.leer_perfil(registrado)
        catalogo = gj.leer_catalogo(registrado)
        datos_perfil = perfil.datos if isinstance(perfil.datos, dict) else {}
        entradas: list[dict[str, Any]] = []
        conocimiento_comprobado = True
        if catalogo.error is None:
            ids = [str(e.get("entity_id")) for e in gj.entidades(catalogo.datos)]
            en_conocimiento = _ya_en_el_conocimiento(registrado.workspace, ids)
            conocimiento_comprobado = en_conocimiento is not None
            entradas = _vista_entidades(catalogo.datos, en_conocimiento)
        return templates.TemplateResponse(
            request, "auth/admin/juego_glosario.html",
            {
                "auth_user": admin,
                "juego": registrado,
                "perfil": perfil,
                "catalogo": catalogo,
                "titulos_texto": "\n".join(
                    t for t in (datos_perfil.get("titles") or []) if isinstance(t, str)),
                "entradas": entradas,
                "conocimiento_comprobado": conocimiento_comprobado,
                "tipos": [(t, gj.NOMBRE_TIPO[t]) for t in gj.tipos_permitidos(perfil)],
                "tipos_valores": gj.tipos_permitidos(perfil),
                "url_candidatos": _url_candidatos(registrado.workspace or ""),
                "csrf_token": _csrf(request),
            },
        )

    return _con_fallos(request, admin, _ver_glosario)


@router.post("/glosario/perfil")
def admin_juego_perfil(
    request: Request,
    juego: str = Form(...),
    nombre: str = Form(""),
    titulos: str = Form(""),
    huella: str = Form(...),
    csrf_token: str = Form(...),
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin

    def _guardar():
        volver = _url_glosario(juego)
        _exigir_csrf(request, csrf_token, volver)
        huella_cliente = _huella(huella, volver)
        registrado = _escribir(volver, lambda: gj.juego_registrado(juego))
        perfil = gj.leer_perfil(registrado)
        _escribir(volver, lambda: gj.exigir_editable(perfil, "El perfil"))
        if not perfil.huella.coincide_contenido(huella_cliente):
            raise _Fallo(409, _MENSAJE_CONFLICTO, volver)
        nuevo = _escribir(volver, lambda: gj.perfil_editado(
            perfil.datos, registrado.workspace, nombre, titulos))
        resultado = _escribir(volver, lambda: gj.guardar_perfil(registrado, nuevo, huella_cliente))
        _auditar(admin, audit.GAME_PROFILE_UPDATED, {
            "carpeta": registrado.carpeta, "workspace": registrado.workspace,
            "nombre_antes": vault_writer._label_declarado(perfil.datos),
            "nombre_despues": vault_writer._label_declarado(nuevo),
            "titulos_antes": list(perfil.datos.get("titles") or []),
            "titulos_despues": list(nuevo.get("titles") or []),
            "documentos": _resumen_escritura([resultado]),
        })
        return RedirectResponse(url=volver, status_code=303)

    return _con_fallos(request, admin, _guardar)


def _cambiar_catalogo(request: Request, admin: User, carpeta: str, huella: str,
                      csrf_token: str, cambio: Callable[[gj.Juego, gj.Documento, gj.Documento], tuple]):
    """El recorrido común de toda escritura del catálogo desde esta pantalla."""
    volver = _url_glosario(carpeta)
    _exigir_csrf(request, csrf_token, volver)
    huella_cliente = _huella(huella, volver)
    registrado = _escribir(volver, lambda: gj.juego_registrado(carpeta))
    perfil = gj.leer_perfil(registrado)
    _escribir(volver, lambda: gj.exigir_editable(perfil, "El perfil"))
    catalogo = gj.leer_catalogo(registrado)
    _escribir(volver, lambda: gj.exigir_editable(catalogo, "El glosario"))
    if not catalogo.huella.coincide_contenido(huella_cliente):
        raise _Fallo(409, _MENSAJE_CONFLICTO, volver)
    nuevo, detalle = _escribir(volver, lambda: cambio(registrado, perfil, catalogo))
    resultado = _escribir(volver, lambda: gj.guardar_catalogo(registrado, nuevo, huella_cliente))
    _auditar(admin, audit.GLOSSARY_UPDATED, {
        "carpeta": registrado.carpeta, "workspace": registrado.workspace,
        "cambio": detalle, "documentos": _resumen_escritura([resultado]),
    })
    return RedirectResponse(url=volver, status_code=303)


@router.post("/glosario/entidad")
def admin_juego_entidad(
    request: Request,
    juego: str = Form(...),
    entidad: str = Form(""),
    nombre: str = Form(""),
    tipo: str = Form(""),
    alias: str = Form(""),
    huella: str = Form(...),
    csrf_token: str = Form(...),
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin

    def _cambio_entidad(registrado, perfil, catalogo):
        permitidos = gj.tipos_permitidos(perfil)
        if entidad.strip():
            nuevo = gj.con_entidad_editada(catalogo.datos, entidad.strip(), nombre, tipo, alias, permitidos)
            return nuevo, {"accion": "editar", "entity_id": entidad.strip()}
        nuevo, identificador = gj.con_entidad_nueva(
            catalogo.datos, registrado.workspace, nombre, tipo, alias, permitidos)
        return nuevo, {"accion": "crear", "entity_id": identificador}

    return _con_fallos(request, admin, lambda: _cambiar_catalogo(
        request, admin, juego, huella, csrf_token, _cambio_entidad))


@router.post("/glosario/entidad/borrar")
def admin_juego_entidad_borrar(
    request: Request,
    juego: str = Form(...),
    entidad: str = Form(...),
    huella: str = Form(...),
    csrf_token: str = Form(...),
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin

    def _cambio_borrar(registrado, perfil, catalogo):
        nuevo, quitada = gj.sin_entidad(catalogo.datos, entidad.strip())
        return nuevo, {"accion": "borrar", "entity_id": entidad.strip(),
                       "nombre": quitada.get("name")}

    return _con_fallos(request, admin, lambda: _cambiar_catalogo(
        request, admin, juego, huella, csrf_token, _cambio_borrar))


# ---------------------------------------------------------------------------
# A47 — candidatos de glosario surgidos de la revisión
# ---------------------------------------------------------------------------

def _candidato_visible(workspace: str, candidato: str, scope: VisibilityScope,
                       volver: str):
    """``(servicio, candidato)`` por la MISMA función de ámbito que la pantalla
    de candidatos (`ReviewService.glossary_candidates`): lo que no se ve allí
    no se decide aquí."""
    if not workspace.strip() or not candidato.strip():
        # Sin juego o sin candidato no hay nada que consultar: ni se abre el
        # almacén de revisión.
        raise _Fallo(404, "Ese candidato no existe en este juego.", volver)
    servicio = v3_router._service()
    try:
        items = servicio.glossary_candidates(workspace, scope=scope)
    except ProposalStoreUnavailable as exc:
        raise _Fallo(503, _revision_no_disponible(exc), volver)
    for item in items:
        if item.get("candidate_id") == candidato:
            return servicio, item
    raise _Fallo(404, "Ese candidato no existe en este juego.", volver)


def _resolver_candidato(servicio, workspace: str, item: dict, *, estado: str,
                        hash_esperado: str, admin: User, detalle: dict, volver: str,
                        glosario_ya_escrito: bool = False):
    """Marca el candidato. Si falla y el glosario YA se había escrito, el mensaje
    lo dice tal cual: «no se ha cambiado nada» sería falso."""
    try:
        return servicio.store.resolve_glossary_candidate(
            workspace, item["candidate_id"], status=estado, expected_hash=hash_esperado,
            actor=admin.username, now=_ahora(), detail=detalle,
        )
    except v3_review_store.GlossaryCandidateAlreadyResolved:
        motivo, codigo = "otra persona ya había decidido sobre este candidato", 409
    except v3_review_store.GlossaryCandidateChanged:
        motivo, codigo = ("el candidato cambió mientras tanto (una nueva corrección "
                          "lo ha ampliado)"), 409
    except v3_review_store.GlossaryCandidateNotFound:
        motivo, codigo = "el candidato ya no existe", 404
    except ProposalStoreUnavailable as exc:
        if not glosario_ya_escrito:
            raise _Fallo(503, _revision_no_disponible(exc), volver)
        vista = store_unavailable_view(exc)
        motivo, codigo = f"la revisión no está disponible (código {vista['code']})", 503
    if glosario_ya_escrito:
        raise _Fallo(codigo, (
            "El glosario SÍ se ha actualizado con la propuesta (queda registrado en "
            "la auditoría), pero no se ha podido marcar el candidato como "
            f"incorporado: {motivo}. Revisa el candidato en la lista y descártalo o "
            "déjalo como está; el glosario no se ha deshecho."), volver)
    raise _Fallo(codigo, motivo[:1].upper() + motivo[1:] + ". No se ha cambiado nada.", volver)


def _revision_no_disponible(exc: ProposalStoreUnavailable) -> str:
    """Mensaje de producto con el CÓDIGO estable del almacén (nunca su ruta):
    «el dato no está» no se pinta como «no hay candidatos»."""
    vista = store_unavailable_view(exc)
    return (f"La revisión no está disponible ahora mismo, así que no se puede decidir "
            f"sobre el candidato. No se ha cambiado nada. {vista['message']} "
            f"(código {vista['code']})")


def _exigir_pendiente(item: dict, hash_esperado: str, volver: str) -> None:
    if item.get("status", "PROPOSED") != "PROPOSED":
        raise _Fallo(409, "Este candidato ya está decidido ("
                     + gj.NOMBRE_ESTADO_CANDIDATO.get(item.get("status"), str(item.get("status")))
                     + ").", volver)
    if item.get("candidate_hash") != hash_esperado:
        raise _Fallo(409, "El candidato ha cambiado desde que lo abriste (una nueva "
                          "corrección lo ha ampliado). Vuelve a cargar la página.", volver)


@router.get("/candidato", response_class=HTMLResponse, name="admin_juego_candidato")
def admin_juego_candidato(
    request: Request,
    workspace: str = Query(""),
    candidato: str = Query(""),
    scope: VisibilityScope = Depends(get_visibility_scope),
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin

    def _ver_candidato():
        volver = _url_candidatos(workspace)
        _servicio, item = _candidato_visible(workspace, candidato, scope, volver)
        juego = None
        aviso_juego = None
        perfil = catalogo = None
        entradas: list[dict[str, Any]] = []
        sugerida = None
        conocimiento_comprobado = True
        try:
            juego = gj.juego_de_workspace(workspace)
            perfil = gj.leer_perfil(juego)
            catalogo = gj.leer_catalogo(juego)
            if perfil.error is not None:
                aviso_juego = f"El perfil de este juego no se puede usar: {perfil.error}."
            elif catalogo.error is not None:
                aviso_juego = f"El glosario de este juego no se puede editar: {catalogo.error}."
            else:
                ids = [str(e.get("entity_id")) for e in gj.entidades(catalogo.datos)]
                en_conocimiento = _ya_en_el_conocimiento(juego.workspace, ids)
                conocimiento_comprobado = en_conocimiento is not None
                entradas = _vista_entidades(catalogo.datos, en_conocimiento)
                sugerida = gj.entidad_sugerida(gj.entidades(catalogo.datos), item)
        except gj.ErrorDeGlosario as exc:
            aviso_juego = exc.mensaje
        # ¿El alias iría a una entrada que YA está en el conocimiento? Entonces
        # se guarda en el glosario pero la ingesta todavía no lo usa: se avisa
        # ANTES de confirmar, no después.
        sugerida_en_conocimiento = next(
            (e for e in entradas if e["entity_id"] == sugerida and e["en_conocimiento"]), None)
        tipo_sugerido = item.get("entity_type") if item.get("entity_type") in gj.NOMBRE_TIPO else None
        valor, canonico = item.get("candidate_value") or "", item.get("canonical_value") or ""
        if item.get("candidate_type") == "CANONICAL_TERM_CANDIDATE":
            nombre_sugerido, alias_sugerido = valor, (canonico if gj.clave(canonico) != gj.clave(valor) else "")
        else:
            nombre_sugerido, alias_sugerido = canonico, (valor if gj.clave(canonico) != gj.clave(valor) else "")
        return templates.TemplateResponse(
            request, "auth/admin/juego_candidato.html",
            {
                "auth_user": admin,
                "item": item,
                "workspace": workspace,
                "tipo_candidato": gj.NOMBRE_CANDIDATO.get(item.get("candidate_type"), "Propuesta"),
                "estado_candidato": gj.NOMBRE_ESTADO_CANDIDATO.get(item.get("status", "PROPOSED"), "Pendiente"),
                "pendiente": item.get("status", "PROPOSED") == "PROPOSED",
                "incorporable": item.get("candidate_type") in gj.CANDIDATOS_INCORPORABLES,
                "juego": juego if aviso_juego is None else None,
                "aviso_juego": aviso_juego,
                "entradas": entradas,
                "sugerida": sugerida,
                "sugerida_en_conocimiento": sugerida_en_conocimiento,
                "conocimiento_comprobado": conocimiento_comprobado,
                "tipos": [(t, gj.NOMBRE_TIPO[t]) for t in gj.tipos_permitidos(perfil)] if perfil else [],
                "tipo_sugerido": tipo_sugerido,
                "nombre_sugerido": nombre_sugerido,
                "alias_sugerido": alias_sugerido,
                "huella_catalogo": catalogo.huella_texto if catalogo is not None else "",
                "volver": volver,
                "csrf_token": _csrf(request),
            },
        )

    return _con_fallos(request, admin, _ver_candidato)


@router.post("/candidato/incorporar")
def admin_juego_candidato_incorporar(
    request: Request,
    workspace: str = Form(...),
    candidato: str = Form(...),
    candidato_hash: str = Form(...),
    juego: str = Form(...),
    accion: str = Form(...),
    entidad: str = Form(""),
    nombre: str = Form(""),
    tipo: str = Form(""),
    alias: str = Form(""),
    huella: str = Form(...),
    csrf_token: str = Form(...),
    scope: VisibilityScope = Depends(get_visibility_scope),
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin

    def _incorporar():
        volver = _url_candidatos(workspace)
        _exigir_csrf(request, csrf_token, volver)
        huella_cliente = _huella(huella, volver)
        servicio, item = _candidato_visible(workspace, candidato, scope, volver)
        _exigir_pendiente(item, candidato_hash, volver)
        if item.get("candidate_type") not in gj.CANDIDATOS_INCORPORABLES:
            raise _Fallo(400, "Este tipo de propuesta no se puede incorporar al glosario; "
                              "sólo se puede descartar.", volver)
        destino = _escribir(volver, lambda: gj.juego_de_workspace(workspace))
        if juego.strip() != destino.carpeta:
            raise _Fallo(400, f"Este candidato es del juego «{destino.nombre_visible}»: no se "
                              "puede incorporar al glosario de otro juego.", volver)
        perfil = gj.leer_perfil(destino)
        _escribir(volver, lambda: gj.exigir_editable(perfil, "El perfil"))
        catalogo = gj.leer_catalogo(destino)
        _escribir(volver, lambda: gj.exigir_editable(catalogo, "El glosario"))
        if not catalogo.huella.coincide_contenido(huella_cliente):
            raise _Fallo(409, _MENSAJE_CONFLICTO, volver)
        if accion == "alias":
            if not entidad.strip():
                raise _Fallo(400, "Elige la entrada del glosario a la que añadir el alias.", volver)
            nuevo, _cambia = _escribir(volver, lambda: gj.con_alias(
                catalogo.datos if catalogo.existe else gj.catalogo_nuevo(workspace),
                entidad.strip(), item.get("candidate_value")))
            entity_id = entidad.strip()
        elif accion == "nueva":
            nuevo, entity_id = _escribir(volver, lambda: gj.con_entidad_nueva(
                catalogo.datos, workspace, nombre, tipo, alias, gj.tipos_permitidos(perfil)))
            # La entrada nueva tiene que CONTENER lo propuesto (como nombre o
            # alias): si no, marcar el candidato como incorporado sería mentir.
            creada = next(e for e in gj.entidades(nuevo) if e.get("entity_id") == entity_id)
            if gj.clave(item.get("candidate_value") or "") not in gj.superficies(creada):
                raise _Fallo(400, f"La entrada nueva tiene que incluir «{item.get('candidate_value')}» "
                                  "como nombre o como alias: es lo que se propuso. No se ha "
                                  "cambiado nada.", volver)
        else:
            raise _Fallo(400, "Elige si se añade como alias o como entrada nueva.", volver)
        # ORDEN: el candidato ya se validó (pendiente y con la huella que se vio);
        # se escribe el glosario; la escritura se AUDITA en el acto, pase lo que
        # pase después; y sólo entonces se marca el candidato.
        resultado = _escribir(volver, lambda: gj.guardar_catalogo(destino, nuevo, huella_cliente))
        escrito = not resultado.sin_cambios
        if escrito:
            # Sólo si de verdad se escribió: un glosario que ya contenía la
            # propuesta no se ha actualizado y no se audita como si lo hubiera.
            _auditar(admin, audit.GLOSSARY_UPDATED, {
                "carpeta": destino.carpeta, "workspace": workspace,
                "cambio": {"accion": "incorporar_candidato", "modo": accion,
                           "entity_id": entity_id, "candidate_id": item["candidate_id"]},
                "documentos": _resumen_escritura([resultado]),
            })
        resuelto = _resolver_candidato(
            servicio, workspace, item, estado="PROMOTED", hash_esperado=candidato_hash,
            admin=admin, volver=volver, glosario_ya_escrito=escrito,
            detalle={"action": accion, "entity_id": entity_id, "game_folder": destino.carpeta},
        )
        _auditar(admin, audit.GLOSSARY_CANDIDATE_PROMOTED, {
            "carpeta": destino.carpeta, "workspace": workspace,
            "candidate_id": item["candidate_id"], "candidate_type": item.get("candidate_type"),
            "valor": item.get("candidate_value"), "accion": accion, "entity_id": entity_id,
            "candidate_hash_antes": candidato_hash,
            "candidate_hash_despues": resuelto.get("candidate_hash"),
            "documentos": _resumen_escritura([resultado]),
        })
        return RedirectResponse(url=volver, status_code=303)

    return _con_fallos(request, admin, _incorporar)


@router.post("/candidato/descartar")
def admin_juego_candidato_descartar(
    request: Request,
    workspace: str = Form(...),
    candidato: str = Form(...),
    candidato_hash: str = Form(...),
    motivo: str = Form(""),
    csrf_token: str = Form(...),
    scope: VisibilityScope = Depends(get_visibility_scope),
    admin: User = Depends(require_admin),
):
    if isinstance(admin, RedirectResponse):
        return admin

    def _descartar():
        volver = _url_candidatos(workspace)
        _exigir_csrf(request, csrf_token, volver)
        servicio, item = _candidato_visible(workspace, candidato, scope, volver)
        _exigir_pendiente(item, candidato_hash, volver)
        razon = " ".join(motivo.split())[:500]
        resuelto = _resolver_candidato(
            servicio, workspace, item, estado="DISCARDED", hash_esperado=candidato_hash,
            admin=admin, volver=volver, detalle={"reason": razon},
        )
        _auditar(admin, audit.GLOSSARY_CANDIDATE_DISCARDED, {
            "workspace": workspace, "candidate_id": item["candidate_id"],
            "candidate_type": item.get("candidate_type"), "valor": item.get("candidate_value"),
            "motivo": razon, "candidate_hash_antes": candidato_hash,
            "candidate_hash_despues": resuelto.get("candidate_hash"),
        })
        return RedirectResponse(url=volver, status_code=303)

    return _con_fallos(request, admin, _descartar)
