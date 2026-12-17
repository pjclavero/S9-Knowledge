"""Hueco B del chasis — Operations Dashboard: CONSOLA DE OPERADOR.

EL CONTRATO DE ESTE PANEL HA CAMBIADO, Y SE DICE AQUÍ
-----------------------------------------------------
Hasta el Slice 2 este módulo era SOLO LECTURA y su cabecera lo declaraba como
"frontera dura: aquí no hay ningún método que no sea GET". Ya no es cierto, y
dejar aquella frase habría sido la forma más barata de colar una escritura como
si nada hubiera cambiado. El contrato nuevo, que vive en ``app/chassis.py``
(``WRITE_CAPABILITIES``) y está documentado en ``docs/69-chasis-de-montaje.md``:

    GET                 -> observación
    POST / mutaciones   -> SÓLO capacidades de producto explícitamente
                           declaradas, autenticadas, autorizadas, protegidas
                           con CSRF y AUDITABLES.

Este panel aloja HOY exactamente UNA capacidad de escritura, y está declarada
como dato en el chasis: ``ingesta_de_fuente`` (``POST
/panel/operations/ingestas``). Cualquier otra escritura que aparezca bajo
``/panel/operations`` es un defecto, y lo detecta la enumeración
(``chassis.undeclared_writes``), no una revisión ocular. Los huecos C, F y G no
declaran ninguna capacidad y por eso siguen siendo de solo lectura POR
CONSTRUCCIÓN, con la misma comprobación de antes.

LO QUE SIGUE SIENDO CIERTO: este panel NO aprueba, NO reintenta, NO cancela, NO
reinicia y NO purga nada, y NO aplica nada al grafo. La única mutación que
ofrece es ENCOLAR un trabajo. Tampoco *ejecuta* los healthchecks: lee el ÚLTIMO
INFORME YA GUARDADO (``app.health.storage.load_last``) en vez de tomar el
camino de ``/admin/health``.

LA CAPACIDAD, EN UNA LÍNEA
--------------------------
El operador elige una fuente POR SU NOMBRE (``app.sources_catalog``), el
servidor resuelve fichero, perfil, catálogo y workspace, y se crea un job
``ingest_v3`` en la cola que YA existe (``jobs.job_store.create_job``). El
worker lo recoge y llama al mismo núcleo de ingesta que usa la CLI. Aquí no se
ejecuta ninguna ingesta: este manejador encola y vuelve.

CERO CONOCIMIENTO INTERNO: el formulario no pide ``plan_id``, ni ``workspace``,
ni ``partida_id``, ni rutas, ni mandos de backend. Lo único que viaja es el
identificador opaco de la fuente elegida en el desplegable y, para material de
una partida, la SESIÓN DE REVELACIÓN (A20/H-07): un dato del juego que sólo
puede declarar una persona —desde qué sesión pueden saberlo los personajes— y
que ninguna carpeta puede suministrar (docs/90 §7 ter y §9).

PRECISIÓN, porque la frase importa y la primera versión de este docstring
señalaba al culpable equivocado: ``runner.run_report()`` **no escribe**. Quien
escribe es el MANEJADOR de ``/admin/health``, que tras ejecutar el informe llama
a ``storage.save_report(report)`` dentro del propio GET (ver
``app/routers/health_admin.py``). La conclusión operativa no cambia —ese camino,
tomado entero, ejecuta comprobaciones y deja un fichero nuevo en disco, y un GET
que escribe sigue siendo escritura—, pero el efecto lateral es de la RUTA, no de
la función.

La ausencia de escritura no se promete en prosa: se comprueba por ENUMERACIÓN
de los métodos montados bajo el prefijo del contrato
(``test_ninguna_ruta_del_espacio_del_panel_acepta_escritura``), sobre la app
real y no sobre este módulo.

MONTAJE
-------
Se respeta el contrato publicado del chasis (``app/chassis.py``, docs/69):
prefijo ``/panel/operations``, ruta raíz ``chassis_operations``, rol ``admin``,
plantilla ``chassis/operations.html``. La guarda (``slot_guard``), el
interruptor (``slot_enabled``) y el contexto mínimo de plantilla
(``slot_context``) se importan de ``chassis_slot``: no se reescribe ninguno.
Este módulo declara su propio ``APIRouter`` sólo porque el handler necesita
parámetros de consulta que ``build_slot_router`` no contempla.

DE DÓNDE SALE CADA DATO (no hay ninguna capacidad nueva de backend)
------------------------------------------------------------------
* Disponibilidad de la cola: ``app.jobs_client.jobs_db_status`` (comprueba que
  el fichero exista y sea legible; no lo crea).
* Recuentos por estado: ``app.jobs_client.scoped_counts`` — cuenta SOBRE LO
  VISIBLE, es decir DESPUÉS de la autorización. Nunca se llama a
  ``get_counts_by_status`` directamente: ese recuento es de la base entera y
  publicarlo revelaría por diferencia lo que la política acaba de ocultar
  (misma doctrina que ``app/graph_view.py`` y docs/73).
* Filas de la cola: ``app.jobs_client.scoped_jobs`` — filtra por ámbito y
  RECORTA el detalle operativo de quien no es autoridad plena.
* Salud: ``app.health.storage.load_last`` — el último informe guardado.

AUSENCIA != CERO
----------------
Si la cola no está disponible NO se pinta "0 trabajos": se declara que el dato
no está. Lo mismo con el informe de salud ausente o ilegible. Un cero inventado
es una afirmación falsa sobre producción, y este panel existe justamente para
que alguien mire producción.

ESTADOS DESCONOCIDOS: FALLO CERRADO
-----------------------------------
Un estado de trabajo que no esté en el vocabulario del motor
(``jobs.job_store.VALID_STATUSES``) y un estado de salud que no esté en
``HealthStatus`` se marcan como NO RECONOCIDOS y no se pintan como buenos. Y el
vocabulario es TRI-ESTADO: si no se puede leer (data-engine ausente), no se
reconoce ningún estado — no saber no concede.

AUTORIZACIÓN
------------
Ni una regla nueva. La puerta es ``slot_guard(SLOT)`` —que para un hueco
``admin`` es ``require_admin``, la misma de ``/admin/users``— y el ámbito de
datos es ``get_visibility_scope``, el mismo que usa ``/jobs``. No hay aquí
vocabulario paralelo de permisos ni ninguna comprobación propia de rol.

Con ``S9K_AUTH_ENABLED`` desactivado no hay principal, así que no hay autoridad
(docs/75): ``require_admin`` redirige a ``/login`` y el panel no se sirve. Y si
alguien llegara a entrar sin principal, el contexto sería anónimo de mínimo
privilegio, de modo que la consola saldría VACÍA. Ninguna de las dos cosas es
un defecto que arreglar; ambas se fijan en
``test_sin_auth_no_reaparece_el_comportamiento_permisivo``, que es
bidireccional: también se pone rojo si el panel ocultara de más a quien SÍ está
autorizado.
"""
from __future__ import annotations

from typing import Any, Optional

import json
import logging
import re

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from pathlib import Path

from app import auditoria_operaciones, jobs_client, panel_errors, sources_catalog
from app.auth.config import get_auth_settings
from app.auth.csrf import get_csrf_token_for_session, validate_csrf
from app.auth.models import User
from app.authz.dependencies import get_filtered_provider, get_visibility_scope
from app.authz.scope import VisibilityScope
from app.chassis import FEATURE_SLOTS, capabilities_for_slot, slot_enabled
from app.health import storage as health_storage
from app.health.models import HealthStatus
from app.providers.base import GraphProvider
from app.routers.chassis_slot import slot_context, slot_guard

#: Registro de AUDITORIA de las capacidades de escritura de este panel.
#: Es la mitad "AUDITABLES" del contrato del chasis: quien, que capacidad, sobre
#: que fuente y con que resultado. Va al log del SERVIDOR, nunca a la respuesta.
audit = logging.getLogger("panel.audit")

BASE_DIR = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

SLOT = next(s for s in FEATURE_SLOTS if s.key == "B")

#: Techo de filas. Una pantalla sin techo es una petición que puede materializar
#: la cola entera en memoria.
MAX_ROWS = 100
DEFAULT_ROWS = 50

router = APIRouter(prefix=SLOT.prefix, tags=[f"chassis-{SLOT.key.lower()}"])


# ---------------------------------------------------------------------------
# Costuras de lectura. Existen para que la suite pueda inyectar material sin
# tocar producción; ninguna añade capacidad al backend.
# ---------------------------------------------------------------------------

def _jobs_status() -> dict:
    return jobs_client.jobs_db_status()


def _jobs_rows(scope: VisibilityScope, **kwargs) -> list[dict]:
    return jobs_client.scoped_jobs(scope, **kwargs)


def _jobs_counts(scope: VisibilityScope, workspace: Optional[str]) -> dict:
    return jobs_client.scoped_counts(scope, workspace=workspace)


def _health_report() -> Optional[dict]:
    return health_storage.load_last()


def _health_report_exists() -> bool:
    return health_storage.default_report_path().exists()


# ---------------------------------------------------------------------------
# Vocabularios: se IMPORTAN del sitio donde viven, y son tri-estado
# ---------------------------------------------------------------------------

def known_job_statuses() -> Optional[frozenset]:
    """Vocabulario de estados del motor, o ``None`` si no se puede leer.

    ``None`` no es "conjunto vacío": es "aquí no se sabe". Un estado que no se
    puede contrastar con nada no se declara conocido, así que con data-engine
    ausente NINGÚN estado se pinta como bueno. Se lee de
    ``jobs.job_store.VALID_STATUSES`` en vez de copiarlo: una copia local
    divergiría en silencio el día que el motor añada un estado.
    """
    # `_load_job_store` es de `jobs_client` a propósito: encapsula el ajuste de
    # `sys.path` que hace falta para importar el paquete `jobs` de data-engine
    # sin colisionar con el paquete `app` del visor. Repetirlo aquí sería
    # copiar el único trozo delicado del puente.
    store = jobs_client._load_job_store()
    if store is None:
        return None
    crudo = getattr(store, "VALID_STATUSES", None)
    if not crudo:
        return None
    try:
        return frozenset(str(s) for s in crudo)
    except TypeError:
        return None


def job_status_known(status: Optional[str], vocabulario: Optional[frozenset]) -> bool:
    """¿Reconoce el motor este estado? FALLA CERRADO ante vocabulario ausente."""
    if vocabulario is None or not status:
        return False
    return status in vocabulario


#: Vocabulario de salud: importado de `app.health.models`, no redefinido.
HEALTH_VALUES = frozenset(s.value for s in HealthStatus)


def health_status_known(status: Optional[str]) -> bool:
    """``UNKNOWN`` es un estado RECONOCIDO que significa "no se sabe".

    No se confunde con un estado que este visor no reconoce: aquél se marca
    aparte (`known=False`) y tampoco se pinta como bueno.
    """
    return bool(status) and status in HEALTH_VALUES


# ---------------------------------------------------------------------------
# Presentación
# ---------------------------------------------------------------------------

def _fila(job: dict, vocabulario: Optional[frozenset]) -> dict:
    """Una fila de la cola, ya recortada aguas arriba por `scoped_jobs`.

    Aquí no se filtra nada por visibilidad: filtrar dos veces en dos sitios es
    cómo acaban discrepando. Sólo se elige QUÉ campos se pintan, y ni `db_path`
    ni `error_message` están entre ellos: son rutas y textos del servidor.
    """
    estado = job.get("status") or None
    return {
        "job_id": job.get("job_id") or None,
        "workspace": job.get("workspace") or None,
        "type": job.get("type") or None,
        "status": estado,
        "status_known": job_status_known(estado, vocabulario),
        "created_at": job.get("created_at") or None,
        "updated_at": job.get("updated_at") or None,
        "attempts": job.get("attempts"),
        # B3 · H-02: para un ADMIN `redact_job` no recorta (no hay `has_error`),
        # y la columna «Incidencia» decía «no» sobre un job `failed` (medido en
        # el E2E de B3). La SEÑAL se deriva también de `error_message`; el
        # texto sigue sin pintarse.
        "has_error": bool(job.get("has_error") or job.get("error_code")
                          or job.get("error_message")),
    }


def _conteos(crudos: dict, vocabulario: Optional[frozenset]) -> list[dict]:
    """Recuentos por estado, ya calculados sobre lo VISIBLE."""
    return [
        {"status": estado, "count": numero,
         "status_known": job_status_known(estado, vocabulario)}
        for estado, numero in sorted(crudos.items())
    ]


def _salud() -> dict:
    """Último informe de salud GUARDADO. Nunca ejecuta un healthcheck.

    Tres desenlaces distintos, y se distinguen: no hay informe, hay fichero
    pero no se puede leer, o hay informe. Los dos primeros son AUSENCIA
    declarada; ninguno se pinta como "todo bien".
    """
    informe = _health_report()
    if informe is None:
        return {
            "available": False,
            "reason": "unreadable" if _health_report_exists() else "absent",
            "overall": None, "overall_known": False, "components": [],
        }
    overall = informe.get("overall") or None
    componentes = informe.get("components")
    componentes = componentes if isinstance(componentes, list) else []
    return {
        "available": True,
        "reason": None,
        "overall": overall,
        "overall_known": health_status_known(overall),
        "generated_at": informe.get("generated_at") or None,
        # Ni `message` ni `details`: pueden traer rutas, hosts o comandos del
        # servidor. Lo que este panel publica es QUÉ componente y en qué estado.
        "components": [
            {
                "component": (c.get("component") or None) if isinstance(c, dict) else None,
                "status": (c.get("status") or None) if isinstance(c, dict) else None,
                "status_known": health_status_known(
                    c.get("status") if isinstance(c, dict) else None
                ),
            }
            for c in componentes
        ],
    }


# ---------------------------------------------------------------------------
# CSRF — la misma pieza que usa el resto del visor, no una nueva
# ---------------------------------------------------------------------------

def _csrf(request: Request) -> str:
    cfg = get_auth_settings()
    session = getattr(request.state, "session", None)
    raw = getattr(request.state, "csrf_raw", "")
    return get_csrf_token_for_session(
        session.id if session else 0, raw, secret=cfg.S9K_CSRF_SECRET
    )


def _check_csrf(request: Request, token: str) -> None:
    cfg = get_auth_settings()
    if not cfg.S9K_AUTH_ENABLED:
        # Sin auth no hay sesión con la que ligar el token. No es una excepción
        # a la protección: sin auth la guarda `require_admin` ya ha redirigido a
        # /login y este manejador no llega a ejecutarse (ver el docstring del
        # módulo y `test_sin_auth_no_reaparece_el_comportamiento_permisivo`).
        return
    session = getattr(request.state, "session", None)
    raw = getattr(request.state, "csrf_raw", "")
    if not validate_csrf(token, session.id if session else 0, raw,
                         secret=cfg.S9K_CSRF_SECRET):
        raise HTTPException(status_code=403, detail="CSRF inválido")


# ---------------------------------------------------------------------------
# Catálogo de fuentes elegibles. AUSENCIA != LISTA VACÍA
# ---------------------------------------------------------------------------

def _fuentes() -> dict:
    """Fuentes que el operador puede elegir, o la declaración de que no se sabe.

    Misma doctrina que el resto del panel: si el catálogo no se puede consultar
    NO se pinta un desplegable vacío (que se lee como "no hay fuentes"), se
    dice que el dato no está.
    """
    rechazos: list[dict] = []
    try:
        if sources_catalog.modo_boveda():
            fuentes, rechazos = sources_catalog.listar_fuentes_boveda()
        else:
            fuentes = sources_catalog.listar_fuentes()
    except sources_catalog.CatalogoNoDisponible as exc:
        # Aquí entra también el montaje AUSENTE, VACÍO-porque-no-está-montado,
        # ilegible o roto. Ninguno se degrada a "no hay fuentes": la frontera
        # los declaró y el panel dice que el dato no está.
        panel_errors.registrar("SOURCE_CATALOG_UNAVAILABLE", exc)
        return {"available": False, "lista": [], "rechazos": []}
    # La clave es `lista` y NO `items`: en Jinja `fuentes.items` resuelve al
    # METODO `dict.items` antes que a la clave, asi que `{% for f in
    # fuentes.items %}` iteraba sobre un builtin y reventaba la plantilla.
    # Medido, no supuesto.
    # LO QUE NO ENTRA TAMBIÉN SE VE. Un fichero mal colocado que desaparece en
    # silencio es el defecto original con otra cara: el operador no puede
    # corregir lo que nadie le enseña.
    return {
        "available": True,
        "lista": [f.para_pantalla() for f in fuentes],
        "rechazos": rechazos,
        # Los JUEGOS que «Procesar todo el juego» ofrece: los de las fuentes
        # que el panel ya lista, y ninguno más.
        "juegos": sorted({str(f.ambito.workspace) for f in fuentes
                          if f.ambito.workspace}),
    }


# Estados con DESENLACE. Se declaran una sola vez porque los usan las dos
# funciones que componen la pantalla: la que calla el acuse (`_aviso`) y la que
# explica el final (`_resultado_del_trabajo`). Dos listas separadas volverían a
# permitir el defecto medido —acuse tranquilizador delante de un fallo— en
# cuanto una de las dos añadiese un estado y la otra no.
ESTADOS_OK = frozenset({"complete", "completed"})
ESTADOS_FALLIDOS = frozenset({"failed", "skipped", "cancelled"})
ESTADOS_TERMINALES = ESTADOS_OK | ESTADOS_FALLIDOS

#: DESENLACES QUE TERMINAN BIEN PERO NO SON UN ÉXITO.
#:
#: `data-resultado-estado` y `data-resultado-code` son hermanos y responden a
#: la MISMA pregunta —«¿cómo acabó esto?»—, no a dos distintas: el `estado`
#: sale del `status` del trabajo y el `code`, del desenlace que el handler
#: publicó. Cuando el motor no cosechó nada, el handler publica
#: `INGEST_SIN_EXTRACCION` y una frase inequívoca, pero el `estado` seguía
#: siendo `"ok"`: una afirmación de ÉXITO legible por programa que contradecía
#: a su propio código hermano.
#:
#: Para el operador humano estaba cerrado (está MEDIDO que ninguna hoja de
#: estilo colorea por este atributo, así que no había un verde que
#: contradijera el texto). Lo que quedaba abierto era el consumidor de
#: máquina. Se alinea aquí, con una tabla EXPLÍCITA en vez de una regla
#: implícita: un código que no esté en la tabla no cambia el estado.
#:
#: No se convierte en `"error"`: el trabajo NO falló. `sin_resultado` es el
#: tercer desenlace real —terminó, y no trajo nada—, y nombrarlo así evita el
#: error simétrico de mandar al operador a buscar un fallo que no existe.
ESTADO_POR_CODIGO = {"INGEST_SIN_EXTRACCION": "sin_resultado"}


def _job_terminado(job: Optional[dict]) -> bool:
    """¿Este trabajo ya tiene desenlace? Sólo entonces deja de estar «en la cola»."""
    return bool(job) and (job.get("status") in ESTADOS_TERMINALES)


#: Acuses de ÉXITO de las capacidades de plan. No van en `panel_errors.CATALOGO`
#: a propósito: aquel catálogo es el de lo que salió mal, y meter ahí un éxito
#: haría que «código conocido» dejara de significar «fallo conocido».
#:
#: Ninguno dice cuántas cosas se escribieron: eso se lee del estado del plan,
#: que se recalcula en el GET. Un número en la URL sería un número que el
#: operador puede editar.
ACUSES_DE_EXITO = {
    "PLAN_SEALED": (
        "Lo aprobado de esta ingesta ya está preparado. Revísalo abajo y, si "
        "es lo que quieres, añádelo al conocimiento."
    ),
    # EL SELLADO QUE DEJA RELACIONES FUERA, DICHO EN LA PANTALLA
    # (Slice 2 · Corte 5).
    #
    # `sellar()` devuelve `sin_proyeccion` desde el Corte anterior, y hasta
    # ahora esa lista iba SOLO al log del servidor y a auditoría. El operador
    # recibía un `PLAN_SEALED` limpio y cerraba la pantalla creyendo que lo que
    # aprobó estaba entero.
    #
    # Antes del Corte 5 eso pasaba SIEMPRE --ninguna proyección se emitía
    # nunca-- y ahora pasa A VECES, que es peor de detectar: el operador que ve
    # funcionar el caso normal no tiene motivo para sospechar del que no.
    #
    # No se pinta el motivo interno (`PROJECTION_*`): esos códigos son del
    # motor y no son para una persona. Se dice QUÉ se ha perdido y qué hacer.
    "PLAN_SEALED_SIN_PROYECCION": (
        "Lo aprobado de esta ingesta ya está preparado, PERO alguna de las "
        "relaciones que aprobaste no se va a añadir: no se ha podido "
        "comprobar contra el conocimiento que ya existe a qué apuntan. Lo "
        "demás sí se añadirá. Si esperabas esas relaciones, avisa a quien "
        "administra el servicio antes de continuar; el detalle queda "
        "registrado en el servidor."
    ),
    # RC2-05 (H14). LA CAUSA, cuando TODAS las relaciones que faltan faltan por
    # lo mismo y esa causa tiene remedio en manos de quien revisa: el extremo
    # es una entidad nueva cuya alta no entra en el plan. No se afirma que
    # «falte aprobarla»: puede estar aprobada y el plan dejarla fuera (su
    # motivo sale en la pantalla de entidades nuevas), asi que se dice lo que
    # se sabe y adonde mirar.
    #
    # RC2-05 (#301). La advertencia anterior --«si esa entidad ya entró por
    # otra ingesta, NO la apruebes aquí: todo lo preparado se rechazaría»--
    # dejó de ser cierta: al preparar se COMPRUEBA el conocimiento, y una
    # entidad que ya está no se intenta crear otra vez. Lo que se dice ahora es
    # lo que de verdad pasa en ese caso y la acción real que lo resuelve.
    "PLAN_SEALED_SIN_PROYECCION_ALTA": (
        "Lo aprobado de esta ingesta ya está preparado, PERO alguna de las "
        "relaciones que aprobaste no se va a añadir: enlaza con una entidad "
        "nueva que todavía no has dado de alta. Míralas en la pantalla de "
        "entidades nuevas de esta ingesta y, si procede, dales el visto bueno "
        "y vuelve a preparar. Si al preparar resulta que esa entidad ya está "
        "en el conocimiento (por ejemplo, porque la añadió otra ingesta), no se creará otra "
        "vez: esa misma pantalla te ofrecerá «Usar la entidad que ya existe». Lo demás "
        "sí se añadirá."
    ),
    # RC2-05 (#301). TODO lo que falta es por la MISMA causa, y su remedio es
    # una accion que existe: aprobar el uso de una entidad que ya esta en el
    # conocimiento (puesta por otra ingesta). Aprobar aqui su alta no basta, y
    # se dice por que.
    "PLAN_SEALED_SIN_ENLACE": (
        "Lo aprobado de esta ingesta ya está preparado, PERO alguna relación "
        "no se va a añadir: apunta a una entidad que ya está en el "
        "conocimiento y que no añadió esta ingesta, y en esta ingesta nadie "
        "ha aprobado usar esa entidad existente. No se crea otra vez. En la "
        "pantalla de entidades nuevas pulsa «Usar la entidad que ya existe»; "
        "después vuelve a preparar lo aprobado. Lo demás sí se añadirá."
    ),
    # EL SELLADO QUE DEJA FUERA UNA ENTIDAD QUE EL OPERADOR APROBO.
    #
    # Medido en vivo por el revisor: seis altas aprobadas, dos en el plan, y el
    # acuse decia `PLAN_SEALED_SIN_PROYECCION` sin mencionar las otras cuatro.
    # `sellar()` calculaba la lista y la devolvia; no la consumia nadie. Es
    # exactamente el pecado que este mismo fichero predica dos parrafos mas
    # arriba --«EL ACUSE DICE EL DESENLACE ENTERO, no la mitad buena»--
    # cometido sobre la pieza nueva.
    #
    # PRECEDENCIA DECLARADA, no "el primero que salga": una ENTIDAD que no se
    # crea pesa mas que una relacion que no se proyecta, porque sin la entidad
    # tampoco habra nada a lo que enlazarla despues. Cuando faltan las dos, se
    # dice que falta de todo y se manda a la pantalla que lo detalla.
    "PLAN_SEALED_SIN_ALTAS": (
        "Lo aprobado de esta ingesta ya esta preparado, PERO alguna de las "
        "entidades nuevas a las que diste el visto bueno NO se va a anadir. "
        "El motivo de cada una aparece en la pantalla de entidades nuevas de "
        "esta ingesta. Revisalo antes de continuar."
    ),
    "PLAN_SEALED_INCOMPLETO": (
        "Lo aprobado de esta ingesta ya esta preparado, PERO se queda fuera "
        "parte de lo que aprobaste: alguna entidad nueva y alguna relacion. "
        "El detalle de las entidades esta en la pantalla de entidades nuevas "
        "de esta ingesta; el de las relaciones, registrado en el servidor."
    ),
    "PLAN_APPLIED": (
        "Lo aprobado ya forma parte del conocimiento."
    ),
    # RC2-05 (H7). El APPLY que escribio lo que el plan declaraba, pero el plan
    # NO proyectaba alguna relacion aprobada: no es «aplicado entero».
    "PLAN_APPLIED_SIN_PROYECCION": (
        "Lo aprobado ya forma parte del conocimiento, PERO alguna de las "
        "relaciones que aprobaste no se ha añadido porque no estaba en lo "
        "preparado. En esta pantalla se dice cuáles son y por qué."
    ),
    # RC2-05 (#301). Todas las relaciones entraron, pero alguna entidad nueva
    # que tenia el visto bueno no se creo (p. ej. ya estaba, puesta por otra
    # ingesta). No es «aplicado entero».
    "PLAN_APPLIED_SIN_ALTAS": (
        "Lo aprobado ya forma parte del conocimiento, PERO alguna de las "
        "entidades nuevas a las que diste el visto bueno no se ha creado. El "
        "motivo de cada una está en la pantalla de entidades nuevas de esta "
        "ingesta."
    ),
    # RC2-05 (#301). Faltan LAS DOS cosas: el acuse no puede callar las altas
    # porque tambien falten relaciones (ni al reves).
    "PLAN_APPLIED_INCOMPLETO": (
        "Lo aprobado ya forma parte del conocimiento, PERO alguna de las "
        "entidades nuevas a las que diste el visto bueno no se ha creado y "
        "alguna de las relaciones que aprobaste no se ha añadido. En esta "
        "pantalla se dice qué relaciones y por qué; el motivo de cada entidad, "
        "en la pantalla de entidades nuevas de esta ingesta."
    ),
    # RC2-05 (#301). El enlace con una entidad existente: decision nueva o
    # repeticion, como las del alta.
    "ENLACE_APPROVED": (
        "Has aprobado usar la entidad que ya existe. Vuelve a preparar lo "
        "aprobado de esta ingesta: sus relaciones se añadirán sobre ella."
    ),
    "ENLACE_YA_APROBADO": (
        "Ya habías aprobado usar esa entidad existente. No ha cambiado nada."
    ),
    # LAS DOS DEL ALTA. Son dos frases y no una porque describen dos cosas
    # distintas: una decision NUEVA, que invalida lo que hubiera preparado, y
    # una repeticion, que no cambia nada. Decir «aprobada» en los dos casos
    # haria creer al operador que acaba de mover algo cuando no.
    "ALTA_APPROVED": (
        "Has dado el visto bueno a esa entidad. Si ya habias preparado lo "
        "aprobado de esta ingesta, vuelve a prepararlo: aquello no la incluia."
    ),
    "ALTA_YA_APROBADA": (
        "Esa entidad ya tenia tu visto bueno. No se ha vuelto a dar de alta: "
        "no se duplica nada."
    ),
    # «PROCESAR TODO EL JUEGO» (`ingesta_de_juego`).
    "GAME_INGEST_REQUESTED": (
        "Se han puesto en la cola todos los documentos nuevos del juego. Se "
        "procesan uno tras otro y cada uno va añadiendo al conocimiento lo que "
        "cumple las reglas según avanza; abajo ves su progreso. El material de "
        "una partida no entra así: se ingiere fuente a fuente, con su sesión "
        "de revelación."
    ),
    "GAME_INGEST_NOTHING_NEW": (
        "No había ningún documento nuevo de ese juego: lo que se puede ingerir "
        "sin declarar una sesión ya está en la cola o ya se ingirió con esta "
        "versión del motor (cuando cambie, se podrá volver a procesar). El "
        "material de una partida se ingiere fuente a fuente, con su sesión de "
        "revelación. No se ha encolado nada."
    ),
    "GAME_INGEST_PARTIAL": (
        "Se han puesto en la cola algunos documentos del juego, pero la cola "
        "dejó de admitir trabajos antes de terminar. Lo encolado sigue en la "
        "cola; vuelve a pulsar «Procesar todo el juego» para añadir solo lo "
        "que falta."
    ),
}


#: Los acuses de EXITO PARCIAL: algo aprobado no se anade. Se pintan con el tipo
#: `aviso` (el estilo de advertencia que el producto ya tiene) y no con el `ok`
#: del exito pleno: el operador que ve un acuse verde no sospecha que falta algo.
ACUSES_DE_AVISO = frozenset({
    "PLAN_SEALED_SIN_PROYECCION",
    "PLAN_SEALED_SIN_PROYECCION_ALTA",
    "PLAN_SEALED_SIN_ALTAS",
    "PLAN_SEALED_INCOMPLETO",
    "PLAN_SEALED_SIN_ENLACE",
    "PLAN_APPLIED_SIN_PROYECCION",
    "PLAN_APPLIED_SIN_ALTAS",
    "PLAN_APPLIED_INCOMPLETO",
    "GAME_INGEST_NOTHING_NEW",
    "GAME_INGEST_PARTIAL",
})


def _aviso(codigo: Optional[str], job_id: Optional[str], scope: VisibilityScope) -> Optional[dict]:
    """Acuse que se pinta tras un POST, RECONSTRUIDO desde la cola.

    NO es un mensaje efímero guardado en sesión: se deriva del trabajo que está
    en la base de datos. Por eso sobrevive a un refresco Y a un reinicio del
    servicio, que es condición del corte y no un detalle.

    El código de error, en cambio, sí viaja en la URL; se valida contra el
    catálogo cerrado (`panel_errors.CATALOGO`) para que nadie pueda inyectar
    texto arbitrario en la pantalla poniéndolo en el query string.
    """
    if codigo:
        if codigo in ACUSES_DE_EXITO:
            return {"tipo": "aviso" if codigo in ACUSES_DE_AVISO else "ok",
                    "code": codigo,
                    "message": ACUSES_DE_EXITO[codigo], "trabajo": None}
        if codigo not in panel_errors.CATALOGO:
            return None
        return {"tipo": "error", "code": codigo,
                "message": panel_errors.CATALOGO[codigo], "trabajo": None}
    if not job_id:
        return None
    # Se lee POR EL CAMINO DE PRODUCCIÓN, con ámbito: un job que el espectador
    # no puede ver no se convierte en un acuse por haber puesto su id en la URL.
    job = jobs_client.scoped_job(scope, job_id)
    if job is None:
        return None
    # UNA SOLA PRESENTACIÓN, Y EL ESTADO MANDA.
    #
    # Medido antes del Corte 3: con el trabajo en `failed`, la pantalla decía
    # PRIMERO «Se ha solicitado la ingesta. El trabajo ya está en la cola.» y
    # DESPUÉS `estado failed`. El texto tranquilizador iba delante del fallo, y
    # es el que el operador lee. Un acuse de "encolado" sólo es cierto mientras
    # el trabajo sigue en la cola: en cuanto tiene desenlace, quien habla es
    # `_resultado_del_trabajo`, que da estado Y causa juntos.
    if _job_terminado(job):
        return None
    return {
        "tipo": "ok",
        "code": "INGEST_REQUESTED",
        "message": "Se ha solicitado la ingesta. El trabajo ya está en la cola.",
        "trabajo": {
            "job_id": job.get("job_id"),
            "status": job.get("status"),
            "type": job.get("type"),
        },
    }


def _revision_del_resultado(bruto: Any) -> Optional[dict]:
    """La atribución de la corrida, curada para la plantilla.

    `None` cuando el handler no la publicó (corridas anteriores al Corte 4, o
    una ingesta que no exportó cola). La plantilla no pinta entonces ningún
    enlace: ofrecer uno a la cola entera diciendo que son «sus» propuestas
    sería otra vez presentar una cosa por otra.
    """
    if not isinstance(bruto, dict):
        return None
    job_id = bruto.get("job_id")
    if not job_id:
        return None
    propuestas = bruto.get("propuestas")
    return {
        "job_id": str(job_id),
        "workspace": str(bruto.get("workspace") or ""),
        "propuestas": propuestas if isinstance(propuestas, int) else None,
    }


#: Forma de un codigo estable. Lo que no la tenga no se pinta: el detalle
#: tecnico del motor no cruza esta frontera.
_CODIGO_ESTABLE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")


def _carencias_del_resultado(bruto: Any) -> list[dict]:
    """Lo que la corrida NO pudo hacer, traducido. Por LISTA BLANCA de FORMA.

    Del bloque que publica el handler solo pasan CODIGOS, y solo si tienen
    forma de codigo estable: el `detail` del motor lleva `run.stop_reason` e
    identificadores del grafo, y este repositorio es publico.

    La lista vacia se distingue del bloque ausente en la plantilla, que solo
    pinta el apartado cuando hay algo que decir.
    """
    if not isinstance(bruto, list):
        return []
    vistas: list[dict] = []
    vistos: set[str] = set()
    # Los codigos de la corrida, ya con forma de codigo estable: una carencia
    # puede quedar explicada por otra de la MISMA corrida
    # (`panel_errors.CARENCIAS_EXPLICADAS_POR`).
    corrida = frozenset(
        str(c or "") for c in bruto if _CODIGO_ESTABLE.match(str(c or ""))
    )
    for codigo in bruto:
        texto = str(codigo or "")
        if not _CODIGO_ESTABLE.match(texto) or texto in vistos:
            continue
        vistos.add(texto)
        vistas.append({"code": texto,
                       "message": panel_errors.carencia(texto, corrida - {texto})})
    return vistas


def _resultado_del_trabajo(job: Optional[dict]) -> Optional[dict]:
    """Lo que el operador lee cuando el trabajo TERMINA. Explica el desenlace.

    Se construye SÓLO con material seguro: el `result` que el handler publicó
    (que ya viene curado por lista blanca) o, si falló, el código estable que
    el handler puso en `error_message`. El `error_message` NUNCA se pinta crudo:
    se parte por el separador y se descarta todo lo que no sea un código
    conocido, de modo que si algún día un handler dejara ahí una ruta, la
    pantalla mostraría el mensaje genérico en vez de la ruta.
    """
    if not job:
        return None
    estado = job.get("status")
    if estado in ESTADOS_OK:
        resultado = job.get("result")
        if isinstance(resultado, str):
            try:
                resultado = json.loads(resultado)
            except (TypeError, ValueError):
                resultado = None
        if not isinstance(resultado, dict):
            return {"estado": "ok", "code": "INGEST_OK",
                    "message": "La ingesta ha terminado correctamente.",
                    "resumen": None, "carencias": []}
        codigo_ok = str(resultado.get("code") or "INGEST_OK")
        return {
            "estado": ESTADO_POR_CODIGO.get(codigo_ok, "ok"),
            "code": codigo_ok,
            "message": str(resultado.get("message")
                           or "La ingesta ha terminado correctamente."),
            "resumen": resultado.get("resumen")
            if isinstance(resultado.get("resumen"), dict) else None,
            # ENLACE A SU REVISIÓN. Por LISTA BLANCA, igual que el resumen: de
            # todo el bloque `revision` del handler sólo pasan las tres piezas
            # con las que se arma el enlace. Nada de rutas ni de nombres de
            # paquete: el `job_id` ya lo conoce el operador, el `workspace`
            # también, y el recuento es el que la corrida declaró.
            "revision": _revision_del_resultado(resultado.get("revision")),
            # EL CERO MUDO, CERRADO. El motor declaraba `SIN_GLOSARIO`,
            # `SIN_MENCIONES`, `SIN_CLAIMS`, `CADENA_DETENIDA`... y nada de eso
            # llegaba a la pantalla: el operador leia «no ha dejado nada en
            # revision» sobre menciones 0 y afirmaciones 0, lo entendia como
            # «estaba todo claro» y archivaba la fuente sin que entrara ni una
            # afirmacion. El motivo estaba a un log de distancia.
            "carencias": _carencias_del_resultado(resultado.get("carencias")),
        }
    if estado in ESTADOS_FALLIDOS:
        crudo = job.get("error_message") or ""
        codigo = str(crudo).split(":", 1)[0].strip()
        if codigo not in panel_errors.CATALOGO:
            # Ni el código se reconoce ni se enseña el texto: fallo cerrado.
            codigo = "INGEST_FAILED"
        return {"estado": "error", "code": codigo,
                "message": panel_errors.CATALOGO[codigo], "resumen": None,
                "carencias": []}
    return {"estado": "en_curso", "code": None,
            "message": "El trabajo sigue en la cola.", "resumen": None,
            "carencias": []}


def _plan_de_la_corrida(resultado: Optional[dict], provider: GraphProvider,
                        scope: Optional[VisibilityScope] = None) -> Optional[dict]:
    """El estado de LO APROBADO de esta corrida. Sin conocimiento interno.

    Se deriva de la atribución de corrida que el acuse de la ingesta ya
    publica (`revision`: `job_id` + `workspace`), que es la identidad que el
    Carril A dejó fijada y que el operador ya conoce. No se inventa ninguna
    identidad paralela y no se pide ninguna al operador: `plan_id` es interno y
    no sale de aquí.

    `None` cuando la corrida no atribuyó revisión: sin corrida no hay nada
    sobre lo que sellar, y pintar un botón que no puede funcionar sería fingir
    la acción (requisito 8).
    """
    if not resultado:
        return None
    revision = resultado.get("revision")
    if not isinstance(revision, dict) or not revision.get("job_id"):
        return None
    workspace = str(revision.get("workspace") or "")
    if not workspace:
        return None
    try:
        from app.services.v3_apply import ReviewApplyService  # noqa: PLC0415

        estado = ReviewApplyService().estado(
            workspace=workspace, job_id=str(revision["job_id"]), scope=scope,
        )
    except Exception as exc:  # noqa: BLE001 - la pantalla no se cae por esto
        panel_errors.registrar("REVIEW_STORE_UNAVAILABLE", exc)
        return {"estado": "no_disponible", "avisos": ["REVIEW_STORE_UNAVAILABLE"],
                "sellable": False, "aplicable": False, "aprobadas": 0,
                "pendientes": 0, "en_el_plan": 0, "excluidas": [],
                "afirmaciones_escritas": None, "habilitado": False,
                # `no_procede`, del vocabulario CERRADO de más abajo, y no un
                # código propio: aquí no se sabe si se escribió algo, así que
                # no hay camino que ofrecer ni ausencia que nombrar —de la
                # indisponibilidad ya habla el párrafo `no_disponible`—. Un
                # quinto código que la pantalla no supiera pintar saldría en
                # blanco, y un desenlace mudo se lee como «no hay nada».
                "apply_id": None, "workspace": None, "resultado": "no_procede",
                # Declarada, no omitida: una clave ausente se vuelve `Undefined`
                # en Jinja y la rama del signo se apagaria EN SILENCIO.
                "causa_superseded": None, "causa_superseded_message": None,
                "conflicto": None, "permiso": None,
                "ampliable": False, "pendientes_de_enlace": 0,
                # G-1: sin almacen no se sabe si hay algo que deshacer.
                "apply_id_reversion": None, "reversion": None}
    vista = estado.to_dict()
    # LA CAUSA DEL `superseded`, TRADUCIDA POR EL CATALOGO CERRADO.
    #
    # Se publica el CODIGO y su frase, y la frase sale de `panel_errors.CATALOGO`
    # —la misma que ve quien pulsa «Añadir» y se lleva el error—. Escribir la
    # prosa en la plantilla habria dejado dos textos para la misma causa, y el
    # dia que uno cambiara la pantalla y el error dirian cosas distintas sobre
    # el mismo plan, que es la version fina del defecto que este corte cierra.
    codigo_causa = vista.get("causa_superseded")
    vista["causa_superseded_message"] = (
        panel_errors.CATALOGO.get(codigo_causa) if codigo_causa else None
    )
    # La corrida viaja en el formulario, no en el cuerpo del estado: es la
    # única identidad que el POST necesita y ya es pública para el operador.
    vista["job_id"] = str(revision["job_id"])
    # POR QUE NO SE PUEDE ANADIR, Y PARA QUE JUEGO SI SE PUEDE (A29). Misma
    # lectura que `estado.habilitado`: la causa no puede contradecir al boton.
    vista["permiso"] = _permiso_aplicar(workspace)
    vista.update(_camino_al_resultado(estado, workspace, provider))
    return vista


def _permiso_aplicar(workspace: Optional[str] = None) -> Optional[dict]:
    """El permiso de aplicar, para pintar. `None` si no se puede leer."""
    try:
        from app.services.v3_apply import permiso_de_aplicar  # noqa: PLC0415

        return permiso_de_aplicar(workspace).para_pantalla()
    except Exception as exc:  # noqa: BLE001 - la pantalla no se cae por esto
        panel_errors.registrar("APPLY_PERMISSION_UNREADABLE", exc)
        return None


#: Los CUATRO desenlaces del camino a «lo que realmente se aplicó». Es un
#: vocabulario CERRADO y se pinta por código, nunca por texto libre del motor.
#:
#: `no_procede`   -- no se ha escrito nada todavía: no hay resultado que ver.
#: `disponible`   -- hay identidad durable y la pantalla se sirve: hay camino.
#: `sin_identidad`-- SE ESCRIBIÓ y no consta con qué identidad. AUSENCIA, no
#:                   cero: hay conocimiento nuevo y este producto no sabe
#:                   llevarte hasta él. Se dice, no se calla.
#: `apagado`      -- hay identidad, pero la pantalla de resultado no está
#:                   servida en este despliegue. Tampoco es cero: el dato
#:                   existe y el camino está cerrado por configuración.
CAMINOS_AL_RESULTADO = ("no_procede", "disponible", "sin_identidad", "apagado")

#: RONDA 2 · RESIDUAL 1. `sin_identidad` cubre DOS causas DISTINTAS y la
#: pantalla tiene que decir la que es, no siempre la misma frase. Vocabulario
#: CERRADO, igual que `CAMINOS_AL_RESULTADO`, y NO un quinto código de
#: `resultado`: la propiedad que cierra este corte es "hay o no hay camino",
#: y eso lo sigue diciendo `sin_identidad` solo. `causa_sin_identidad` es la
#: EXPLICACIÓN de por qué no lo hay, y sólo tiene sentido dentro de ese
#: desenlace.
#:
#: `identidad_ausente`  -- la fila `applied`/`partial` NO tiene un `apply_id`
#:                         con forma válida: la columna está a NULL/vacía O
#:                         tiene basura sin forma de identidad durable
#:                         (`es_apply_id` la rechaza). Las dos cosas se tratan
#:                         IGUAL a propósito -RONDA 3 DE REVISIÓN: una versión
#:                         anterior sólo enrutaba aquí lo `falsy`, y un valor
#:                         PRESENTE pero malformado se colaba hasta
#:                         `alcanzable_para`, fallaba en SU guarda de forma y
#:                         salía etiquetado `ambito_no_alcanza` -la MISMA
#:                         frase falsa que el residual 1 vino a eliminar,
#:                         desplazada de sitio: la pantalla habría dicho «la
#:                         identidad está registrada» sobre una columna sin
#:                         identidad legible-. Aquí SÍ es cierto que «no
#:                         consta con qué identidad».
#: `ambito_no_alcanza`   -- el `apply_id` tiene forma VÁLIDA y está registrado
#:                         en las dos autoridades (almacén y grafo): lo que
#:                         falta es que el ámbito del lector lo alcance (sin
#:                         `:Entity`, `provider.workspaces()` no incluye el
#:                         workspace). Decir aquí «no consta con qué
#:                         identidad» sería FALSO -la identidad consta, y de
#:                         sobra- y mandaría al operador a avisar de un dato
#:                         que sí está.
#:
#: ALCANZABILIDAD DEL VALOR "PRESENTE PERO MALFORMADO", DICHA CON HONESTIDAD
#: (RONDA 3). El ÚNICO llamador de `_camino_al_resultado` es
#: `_plan_de_la_corrida`, con un `estado.apply_id` que sale SIEMPRE de
#: `ReviewApplyService().estado()` (`v3_apply.py`), que YA filtra por
#: `es_apply_id` antes de devolverlo (`identidad = bruto if es_apply_id(bruto)
#: else None`): por ese camino, `estado.apply_id` sólo puede ser `None` o una
#: cadena con forma válida, nunca basura truthy. No se ha demostrado -ni se
#: afirma aquí- que el producto pueda escribir basura en esa columna y que
#: llegue viva hasta aquí. La guarda de forma de ESTA función es, hoy,
#: DEFENSA EN PROFUNDIDAD deliberada y no una rama que un corpus del árbol
#: pueda alcanzar: la MISMA doctrina, y la MISMA guarda, que `v3_apply.py`
#: documenta para su propio filtrado («se conserva como defensa en
#: profundidad DELIBERADA, no como código muerto»). `_camino_al_resultado`
#: acepta `estado` por FORMA (duck typing), no por tipo declarado, así que
#: perder esta guarda dejaría a cualquier llamador futuro -o a una regresión
#: en el filtrado de `v3_apply.py`- expuesto otra vez a la frase falsa que el
#: residual 1 vino a eliminar.
CAUSAS_SIN_IDENTIDAD = ("identidad_ausente", "ambito_no_alcanza")


def _camino_al_resultado(estado, workspace: str, provider: GraphProvider) -> dict:
    """¿Se puede llegar desde «aplicado» hasta lo que se aplicó? (Corte 3, S-1).

    EL DEFECTO ORIGINAL (Corte 3), MEDIDO sobre el HTML real que servía
    `/panel/operations` con un plan en `applied`: el bloque del plan no
    contenía NI UN SOLO enlace. La operación terminaba, la pantalla decía «ya
    forma parte del conocimiento» y ahí se acababa el producto.

    NO SE CONSTRUYE NADA NUEVO. La pantalla de resultado y la de evidencia ya
    existían, montadas y con su autorización; el `apply_id` ya estaba en la
    fila del plan. Lo único que faltaba era publicar el camino.

    NI HABILITAR NI FINGIR, la misma regla que los botones de este panel: el
    enlace sólo se ofrece cuando la pantalla de destino se sirve de verdad en
    este despliegue Y cuando ese destino concreto va a RESPONDER. Si no, se
    NOMBRA la situación en vez de ofrecer un enlace que siempre daría 404.

    S-1 CIERRA EL LÍMITE QUE EL CORTE 3 DEJÓ ESCRITO EN VOZ ALTA: aquella
    versión sólo comprobaba que el destino estuviera SERVIDO
    (`esta_encendida()`), nunca que fuera a RESPONDER para ESTA ejecución. Con
    el recorrido revisión->apply que no crea `:Entity` sin alta aprobada, el
    ámbito del lector no incluía el workspace y el destino contestaba 404 a la
    ejecución que acababa de ocurrir: el panel pintaba `disponible` y ofrecía
    un enlace que SIEMPRE fallaba.

    DÓNDE VIVE EL ARREGLO, y dónde NO. Sigue sin tocarse la semántica de
    autorización de altas: el plan de la UI sigue emitiendo sólo
    `CREATE_ASSERTION`/`PROJECT_RELATION` sin alta aprobada, y eso es
    exactamente lo que S-1 tiene prohibido remediar (docs/92). Lo que se
    arregla es la REPRESENTACIÓN del desenlace: antes de ofrecer el enlace se
    pregunta, con la MISMA autoridad que ya decide el 404 en el destino
    (`result_provenance.alcanzable_para`, que reutiliza
    `PolicyFilteredProvider.workspaces()` y `reader.operations_of_apply` — no
    hay una segunda política), si ESE apply concreto va a resolver. Si no va a
    resolver, el desenlace pasa a `sin_identidad`: vocabulario que YA existía
    y que YA describe la propiedad exacta que falta aquí — «se escribió y no
    consta con qué identidad llegar hasta ello» —, así que no hace falta un
    quinto código que la plantilla tuviera que aprender a pintar. Lo que se
    escribió de verdad (`plan.afirmaciones_escritas`) sigue publicándose en
    otro bloque de esta misma pantalla: `sin_identidad` no oculta que hubo
    conocimiento nuevo, sólo retira el enlace que hoy sería un 404.

    QUÉ NO SE COMPRUEBA A PROPÓSITO. Cuando no hay lector de procedencia
    (`reader_for(provider)` es `None` — despliegues sin backend de grafo real,
    incluida esta misma suite fuera de `neo4j_real`) no hay manera de saber si
    el destino resolverá, y no tratarlo como «inalcanzable» de oficio: se
    conserva el desenlace previo (`disponible`) en vez de fabricar un
    `sin_identidad` sin haber preguntado nada. Es la misma doctrina que ya
    aplicaba `esta_encendida()`: lo indeterminado no se disfraza de negativo.
    Cualquier EXCEPCIÓN al preguntar sí se trata como fallo cerrado y degrada
    a `apagado`, igual que la consulta del interruptor.

    FRONTERA DECLARADA (RONDA 2 DE REVISIÓN), Y NO UN HUECO POR DESCUBRIR.
    Con el proveedor de grafo por DEFECTO de fábrica (`S9K_GRAPH_PROVIDER`
    distinto de un backend real — sin `Neo4jGraphProvider`, `reader_for`
    devuelve `None`) esta guarda NO PREGUNTA, por lo de arriba, y el panel
    sigue ofreciendo `disponible` con su enlace. Si ese despliegue tuviera de
    verdad el mismo bloqueo que S-1 cierra (assertion > 0, entity == 0), el
    destino no respondería el 404 `RESULT_NOT_FOUND` de este corte: respondería
    **503** con el código estable `PROVENANCE_READER_UNAVAILABLE`
    (`result_provenance.ProcedenciaNoDisponible`, ver
    `app/routers/resultado.py`), cuyo texto es «este despliegue no puede
    consultar la procedencia» — una frase que NO invita a concluir «no se
    escribió nada», al contrario que el 404 que S-1 sí cierra. Ese caso queda
    FUERA de la propiedad de este corte a propósito: no hay Neo4j real del que
    leer `provider.workspaces()` ni `operations_of_apply`, así que no hay nada
    que esta guarda pudiera preguntarle. Cerrarlo (si algún día hiciera falta)
    exigiría una fuente de verdad distinta para "hay o no hay conocimiento
    escrito" que no dependiera del backend de grafo, y eso es un corte propio,
    no una línea de éste.

    AUTORIZACIÓN: aquí no se concede nada. El destino conserva su guarda de
    rol y su filtrado por política — quien no pueda ver una entidad, una
    relación o una evidencia seguirá sin verla, porque quien filtra es el
    servicio del destino y no este enlace. Lo único que viaja es la identidad
    de la ejecución y el ámbito en el que ocurrió, y la pregunta que se le hace
    al proveedor filtrado es la misma que el destino se haría de todos modos.
    """
    if estado.estado not in ("applied", "partial"):
        return {"resultado": "no_procede", "apply_id": None, "workspace": None,
                "causa_sin_identidad": None}
    from app.services.result_provenance import es_apply_id  # noqa: PLC0415

    if not estado.apply_id or not es_apply_id(estado.apply_id):
        # AQUÍ SÍ es cierto que «no consta con qué identidad»: la columna no
        # tiene un `apply_id` con forma válida -ausente O con basura-. Nada
        # que buscar en el grafo.
        #
        # RONDA 3 DE REVISIÓN: el `or not es_apply_id(...)` es EL ARREGLO. Sin
        # él, un valor PRESENTE pero malformado pasaba de largo esta guarda,
        # llegaba a `alcanzable_para`, fallaba en SU guarda de forma (la
        # primera de las tres) y salía etiquetado `ambito_no_alcanza` -la
        # MISMA frase falsa que el residual 1 vino a eliminar, desplazada de
        # sitio: la pantalla habría dicho «la identidad está registrada»
        # sobre una columna sin identidad legible-.
        return {"resultado": "sin_identidad", "apply_id": None, "workspace": None,
                "causa_sin_identidad": "identidad_ausente"}
    try:
        from app.routers import resultado as pantalla_resultado  # noqa: PLC0415

        servida = pantalla_resultado.esta_encendida()
    except Exception as exc:  # noqa: BLE001 - la pantalla no se cae por esto
        # FRONTERA DEFENSIVA NO EJERCIDA. Si no se puede saber si el destino se
        # sirve, NO se ofrece: fallo cerrado. Un enlace ofrecido a ciegas es un
        # 404 disfrazado de camino.
        #
        # Se nombra así y no «inalcanzable», que es lo que decía antes y era
        # decir de más: no hay corpus que la alcance sin mutilar el módulo, y
        # eso NO es lo mismo que demostrar que no puede ocurrir. Una mutación
        # que rompe el import la ejerce y degrada a `apagado`, o sea que la
        # frontera hace lo que promete; lo que no hay es un testigo del árbol
        # que la recorra.
        panel_errors.registrar("RESULTADO_PANEL_NO_CONSULTABLE", exc)
        servida = False
    if not servida:
        return {"resultado": "apagado", "apply_id": None, "workspace": None,
                "causa_sin_identidad": None}
    # S-1: el destino se SIRVE, pero eso ya no basta. Se pregunta si ESTE
    # apply concreto RESOLVERÁ, con la misma autoridad que usa el destino
    # (`result_provenance.alcanzable_para`). Sin lector de procedencia
    # (despliegues/tests sin backend de grafo real) no se puede preguntar y se
    # conserva el desenlace previo: lo indeterminado no se trata como negativo.
    try:
        from app.providers.provenance_reader import reader_for  # noqa: PLC0415
        from app.services import result_provenance  # noqa: PLC0415

        reader = reader_for(provider)
        if reader is not None:
            alcanzable = result_provenance.alcanzable_para(
                provider, reader, workspace, estado.apply_id,
            )
            if not alcanzable:
                # AUSENCIA, no cero: se escribió (lo dice `afirmaciones_escritas`
                # en otro bloque de esta misma pantalla) y este producto no
                # sabe llevarte hasta ello. Nunca se publica un enlace que hoy
                # respondería 404.
                #
                # RONDA 2 · RESIDUAL 1. La identidad EXISTE -está en el
                # almacén y en el grafo, la misma que un momento antes se negó
                # a enlazar por prudencia- y decir «no consta» sería FALSO:
                # mandaría al operador a avisar a administración por un dato
                # que no falta. La causa real es `ambito_no_alcanza`: sin
                # `:Entity`, `provider.workspaces()` no incluye el workspace
                # donde se escribió.
                return {"resultado": "sin_identidad", "apply_id": None,
                        "workspace": None,
                        "causa_sin_identidad": "ambito_no_alcanza"}
    except Exception as exc:  # noqa: BLE001 - la pantalla no se cae por esto
        panel_errors.registrar("RESULTADO_PANEL_NO_CONSULTABLE", exc)
        return {"resultado": "apagado", "apply_id": None, "workspace": None,
                "causa_sin_identidad": None}
    # `workspace` sale con el enlace porque el DESTINO lo necesita para no
    # enseñar el resultado de otro ámbito: sin él cae al workspace por defecto
    # del despliegue, y eso sería llevar al operador a una ejecución que no es
    # la suya. No es conocimiento interno nuevo: es la misma atribución de
    # corrida (`job_id` + `workspace`) que el acuse de la ingesta ya publica.
    return {"resultado": "disponible", "apply_id": estado.apply_id,
            "workspace": workspace, "causa_sin_identidad": None}


def _authorize(request: Request, user):
    """Puerta + interruptor, EN ESE ORDEN, igual que el hueco vacío.

    El orden no es cosmético: si el interruptor se evaluara antes, un anónimo
    podría enumerar qué paneles están encendidos comparando 404 contra 302.
    """
    if isinstance(user, (RedirectResponse, HTMLResponse)):
        return user
    if not slot_enabled(SLOT):
        raise HTTPException(status_code=404, detail=f"El panel {SLOT.title} está apagado")
    return None


def _context(request, user, **extra) -> dict:
    """Contexto de plantilla: el mínimo del chasis + lo propio del panel.

    Se construye sobre ``slot_context`` para no volver a inventar las claves que
    ``base.html`` espera (``auth_user`` en particular: pasarle otro nombre deja
    la barra superior en blanco sin que falle nada, y ese error ya se cometió en
    este repo).
    """
    ctx = slot_context(SLOT, user, items=extra.pop("items", None), error=extra.pop("error", None))
    # RONDA 2 · D1: el aviso de divergencia de autoridad de workspace entra por
    # AQUI, que es el unico punto por el que pasan todas las pantallas de este
    # panel. Ponerlo en cada `TemplateResponse` garantizaba que la siguiente
    # naciera muda, que es exactamente como nacieron estas.
    from app.authz import autoridad_workspace  # noqa: PLC0415

    ctx["autoridad_workspace"] = autoridad_workspace.aviso_para_pantalla()
    ctx.update(extra)
    return ctx


@router.get("", response_class=HTMLResponse, name=SLOT.route_name)
@router.get("/", response_class=HTMLResponse, name=SLOT.route_name)
def chassis_operations(
    request: Request,
    workspace: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    job_type: Optional[str] = Query(default=None),
    limit: int = Query(default=DEFAULT_ROWS, ge=1, le=MAX_ROWS),
    # Acuse del POST (patrón PRG). `solicitado` es el id del trabajo recién
    # encolado y `aviso` un código de error del catálogo cerrado. Ninguno de
    # los dos lleva texto: lo que se pinta se deriva de la cola y del catálogo.
    solicitado: Optional[str] = Query(default=None),
    aviso: Optional[str] = Query(default=None),
    user=Depends(slot_guard(SLOT)),
    scope: VisibilityScope = Depends(get_visibility_scope),
    provider: GraphProvider = Depends(get_filtered_provider),
):
    denegado = _authorize(request, user)
    if denegado is not None:
        return denegado

    vocabulario = known_job_statuses()
    if status is not None and not job_status_known(status, vocabulario):
        # No se puede contrastar => no se acepta. Pasar un estado sin validar a
        # `job_store.list_jobs` levanta `ValueError` y sale un 500 con traza.
        raise HTTPException(status_code=400, detail="Parámetro `status` no reconocido")

    estado_cola = _jobs_status()
    disponible = bool(estado_cola.get("ok"))
    filas: list[dict] = []
    conteos: Optional[list[dict]] = None
    total_visible: Optional[int] = None
    if disponible:
        try:
            crudos = _jobs_rows(
                scope, workspace=workspace, status=status, job_type=job_type, limit=limit
            )
            recuento = _jobs_counts(scope, workspace)
        except Exception as exc:
            # QUÉ ha pasado y nada más: ni la ruta de la base, ni el mensaje de
            # la excepción (que puede contenerla), ni la traza. Sólo el tipo.
            return templates.TemplateResponse(
                request, SLOT.template,
                _context(
                    request, user,
                    error="No se pudo leer la cola de trabajos.",
                    error_detail=type(exc).__name__,
                    ops={}, filtros={}, salud=None,
                    fuentes={"available": False, "lista": []},
                    csrf_token="", aviso=None, resultado=None, plan=None,
                    permiso_aplicar=None,
                ),
                status_code=503,
            )
        filas = [_fila(j, vocabulario) for j in crudos]
        conteos = _conteos(recuento, vocabulario)
        # Total = suma de lo VISIBLE. `scoped_counts` ya filtró por ámbito, así
        # que este total no revela nada que el espectador no pueda ver.
        total_visible = sum(c["count"] for c in conteos)

    # El DESENLACE del trabajo que el operador acaba de solicitar. Se relee de
    # la cola en cada GET, así que refrescar la pantalla es lo que hace avanzar
    # lo que se ve: pendiente -> en curso -> terminado.
    desenlace = _resultado_del_trabajo(
        jobs_client.scoped_job(scope, solicitado) if solicitado else None
    )
    return templates.TemplateResponse(
        request, SLOT.template,
        _context(
            request, user,
            items=filas,
            ops={
                "jobs_available": disponible,
                "counts": conteos,
                "total_visible": total_visible,
                "shown": len(filas),
                "limit": limit,
                "statuses": sorted(vocabulario) if vocabulario else None,
            },
            filtros={"workspace": workspace, "status": status, "job_type": job_type},
            salud=_salud(),
            # --- capacidad de escritura declarada ---
            fuentes=_fuentes(),
            csrf_token=_csrf(request),
            aviso=_aviso(aviso, solicitado, scope),
            resultado=desenlace,
            # EL ESTADO DE LO APROBADO. Va aquí y no en un panel aparte porque
            # es la continuación del mismo recorrido: el acuse de la ingesta ya
            # enlaza a SU revisión, y aquí se dice qué se puede hacer con lo
            # que se aprobó allí.
            plan=_plan_de_la_corrida(desenlace, provider, scope),
            # LAS ALTAS DE ENTIDAD PENDIENTES. Solo el RECUENTO y el enlace:
            # la evidencia vive en su propia pantalla, que es donde se decide.
            # Ponerla aqui llenaria la consola de fragmentos de fuente que
            # nadie ha pedido ver.
            altas=_altas_de_la_corrida(desenlace, scope),
            # ¿SE PUEDE ANADIR AL CONOCIMIENTO, Y EN QUE JUEGO? (A29) Se dice
            # siempre, haya o no una ingesta en pantalla: es lo primero que
            # pregunta quien llega aqui a aplicar y no ve el boton.
            permiso_aplicar=_permiso_aplicar(),
        ),
    )


# ===========================================================================
# CAPACIDAD DE ESCRITURA DECLARADA: alta de fuente
# ---------------------------------------------------------------------------
# Declarada en `app.chassis.WRITE_CAPABILITIES` como `ingesta_de_fuente`. Si
# esta ruta y aquella declaración dejaran de coincidir, la enumeración del
# chasis lo ve (`undeclared_writes`) y la suite se pone roja: no hay forma de
# que este POST exista sin estar declarado.
#
# NO EJECUTA LA INGESTA. Crea un job y vuelve. El trabajo real lo hace el
# worker, en la cola que ya existía.
#
# PATRÓN PRG (POST -> Redirect -> GET), y es lo que hace que el estado
# sobreviva: la confirmación no es un mensaje en memoria sino un trabajo en
# SQLite, así que recargar no re-envía nada y reiniciar el servicio no pierde
# nada.
# ===========================================================================

#: La capacidad tal y como la declara el chasis. Se lee de allí en vez de
#: repetir la ruta: dos literales acaban divergiendo.
CAPACIDAD_INGESTA = next(
    c for c in capabilities_for_slot(SLOT.key) if c.name == "ingesta_de_fuente"
)

#: Sufijo de la ruta dentro del prefijo del hueco, derivado de la declaración.
_RUTA_INGESTA = CAPACIDAD_INGESTA.path[len(SLOT.prefix):]

#: A20/H-07. Lo que se admite como sesión de revelación: un entero no negativo
#: escrito con cifras ASCII, sin signo ni decimales, y acotado. `str.isdigit`
#: no vale: acepta cifras de otros alfabetos que `int()` convierte en silencio.
_RE_SESION_REVELACION = re.compile(r"[0-9]{1,6}")


def _crear_job(**kwargs) -> str:
    """Costura de escritura en la cola. Una sola, y va a `job_store.create_job`.

    El puente `jobs_client` es de SOLO LECTURA por diseño y así se queda: esta
    es la única escritura del visor hacia la cola, vive aquí, y la suite puede
    sustituirla sin tocar el puente de lectura.
    """
    store = jobs_client._load_job_store()
    if store is None:
        raise panel_errors.de_codigo("QUEUE_UNAVAILABLE")
    db_path = store.resolve_db_path(jobs_client._resolve_db_path())
    store.init_db(db_path)
    return store.create_job(db_path=db_path, **kwargs)


def _version_de_procesado() -> dict:
    """`{"version_de_procesado": ...}` de la cola de juego, o `{}` si no se sabe."""
    try:
        if jobs_client._load_job_store() is None:  # el puente pone el data-engine
            return {}
        from jobs import cola_de_juego  # noqa: PLC0415

        version = cola_de_juego.version_de_procesado()
    except Exception:  # noqa: BLE001 - sin version, el trabajo es «de antes»
        return {}
    return {} if version is None else {cola_de_juego.CLAVE_VERSION: version}


@router.post(_RUTA_INGESTA, name="chassis_operations_ingesta")
def solicitar_ingesta(
    request: Request,
    fuente: str = Form(default=""),
    csrf_token: str = Form(default=""),
    sesion_revelacion: str = Form(default=""),
    user=Depends(slot_guard(SLOT)),
):
    # 1. AUTORIZADA: la misma guarda del panel (`require_admin`) y el mismo
    #    interruptor, en el mismo orden que el GET. Un anónimo no distingue un
    #    panel apagado de uno encendido.
    denegado = _authorize(request, user)
    if denegado is not None:
        return denegado

    # 2. PROTEGIDA CON CSRF. Antes de mirar siquiera qué se pidió.
    _check_csrf(request, csrf_token)

    quien = getattr(user, "username", None) if isinstance(user, User) else None

    def _fallo(codigo: str, exc: Optional[BaseException] = None) -> RedirectResponse:
        """Vuelve al panel con un CÓDIGO. Nunca con una ruta ni una traza."""
        panel_errors.registrar(codigo, exc, fuente=fuente, operador=quien)
        audit.warning(
            "capacidad=%s operador=%s fuente=%s resultado=RECHAZADO codigo=%s",
            CAPACIDAD_INGESTA.name, quien, fuente, codigo,
        )
        return RedirectResponse(
            url=f"{request.app.url_path_for('chassis_operations')}?aviso={codigo}",
            status_code=303,
        )

    # 3. La elección del operador se valida contra el catálogo del SERVIDOR.
    #    `resolver` enumera y compara; no compone ninguna ruta con lo recibido.
    if not fuente.strip():
        return _fallo("SOURCE_NOT_SELECTED")
    try:
        elegida = sources_catalog.resolver(fuente.strip())
    except sources_catalog.CatalogoNoDisponible as exc:
        return _fallo("SOURCE_CATALOG_UNAVAILABLE", exc)
    if elegida is None:
        return _fallo("SOURCE_UNKNOWN")

    # 4. Todo lo interno lo pone el SERVIDOR: perfil, catálogo, workspace Y
    #    ÁMBITO. El operador no los ha escrito. El perfil y el catálogo salen
    #    ahora de la propia fuente —en una bóveda hay uno por juego, no uno en
    #    la raíz— y el `workspace` sale del ÁMBITO, que a su vez lo tomó del
    #    perfil de la bóveda o, en una carpeta de juego SIN perfil, del nombre
    #    de la carpeta (`docs/89` §2: un juego es su carpeta;
    #    `boveda_juegos.workspace_de_carpeta`). Sin perfil, el trabajo viaja
    #    sin `profile_path` y el worker usa el perfil neutro por defecto.
    perfil, catalogo = elegida.perfil, elegida.catalogo
    if perfil is not None and not perfil.is_file():
        return _fallo("SOURCE_PACKAGE_INVALID")
    ambito = elegida.ambito
    workspace = ambito.workspace
    if not workspace:
        # Fuente clasificada pero sin workspace DECLARADO: no se adivina.
        #
        # RONDA 5 · O1. Esto NO es `SOURCE_PACKAGE_INVALID`. Los dos fallos
        # son fail-closed, pero le piden al operador cosas DISTINTAS: uno
        # dice «el paquete esta roto» y este dice «no has declarado donde
        # esta tu boveda», que es la configuracion de fabrica y se arregla
        # declarando la ubicacion, no tocando el paquete. Un codigo que
        # carga las dos causas manda a mirar el fichero equivocado.
        return _fallo("SOURCE_WORKSPACE_UNDECLARED")

    # 4 bis. A20/H-07 · LA SESIÓN DE REVELACIÓN la declara una PERSONA. El
    #    material de una partida no se ingiere sin ella, y se dice AQUÍ, antes
    #    de encolar: un trabajo que el motor va a rechazar seguro no se encola.
    #    Nunca se deduce de la carpeta `sesion-NN`: eso es procedencia, no
    #    revelación (docs/90 §7 ter). Para material de todo el juego no se
    #    pide, y si viene se rechaza en vez de descartarlo en silencio.
    sesion_cruda = (sesion_revelacion or "").strip()
    known_from_session: Optional[int] = None
    if ambito.partida_id:
        if not sesion_cruda:
            return _fallo("PARTIDA_SIN_SESION_DECLARADA")
        if not _RE_SESION_REVELACION.fullmatch(sesion_cruda):
            return _fallo("SESION_DE_REVELACION_INVALIDA")
        known_from_session = int(sesion_cruda)
    elif sesion_cruda:
        return _fallo("SESION_DE_REVELACION_SIN_PARTIDA")

    # P4 · LA VISIBILIDAD QUE DECLARA LA CARPETA, y sólo esa. El catálogo
    #    PLANO no clasifica carpetas: su `secret` es el mismo defecto
    #    fail-closed del estampador (docs/90 §7 bis), no una decisión, así que
    #    viaja como NO DECLARADA y el writer la escribe `secret` dejando
    #    constancia de que fue el defecto.
    visibilidad_declarada = (
        None if ambito.regla == sources_catalog.AMBITO_PLANO.regla
        else ambito.visibility
    )

    # 5. Se encola en la cola QUE YA EXISTE.
    #    La sesión sólo viaja si se declaró (material de partida): el payload
    #    del material de todo el juego queda exactamente como antes.
    declaracion_de_sesion = (
        {} if known_from_session is None
        else {"known_from_session": known_from_session}
    )
    try:
        job_id = _crear_job(
            workspace=str(workspace),
            job_type="ingest_v3",
            payload={
                **declaracion_de_sesion,
                "source_path": str(elegida.ruta),
                "profile_path": str(perfil) if perfil is not None else None,
                "catalog_path": str(catalogo) if catalogo else None,
                "workspace": str(workspace),
                # LA PARTIDA VIAJA EXPLÍCITA HASTA EL ALTA, y desde aquí hasta
                # el motor (que ya la acepta: `run_ingest(partida_id=...)`).
                # NO se codifica dentro de `collection_id`: la colección sigue
                # siendo `collection:{workspace}` y la identidad del asset sigue
                # siendo independiente de la ruta y del renombrado. Partida y
                # ámbito son DIMENSIONES propias, no un `collection_id` reciclado.
                "partida_id": ambito.partida_id,
                # Visibilidad INICIAL propuesta por la carpeta. Propone, no
                # decide: a partir de aquí manda `KnowledgeVisibilityV1`. Y no
                # es `known_by`: no concede conocimiento a nadie. P4: llega
                # hasta el writer; `None` (catálogo plano) = `secret`.
                "visibility": visibilidad_declarada,
                "scope_rule": ambito.regla,
                "source_title": elegida.titulo,
                # ATRIBUCIÓN DURABLE: quién pidió esta ingesta queda en el
                # propio trabajo, no sólo en un log que rota.
                "requested_by": quien,
                # Con qué versión de procesado se pidió: «Procesar todo el
                # juego» vuelve a procesarla cuando la versión cambie.
                **_version_de_procesado(),
            },
        )
    except panel_errors.OperatorError as exc:
        return _fallo(exc.code)
    except Exception as exc:  # noqa: BLE001 - la cola no admitió el trabajo
        return _fallo("INGEST_REQUEST_FAILED", exc)

    # 6. AUDITABLE: queda el rastro de quién ejerció qué capacidad y con qué
    #    resultado. Es la mitad del contrato que no se puede omitir.
    audit.info(
        "capacidad=%s operador=%s fuente=%s resultado=ENCOLADO trabajo=%s "
        "workspace=%s partida=%s visibility=%s regla=%s sesion_revelacion=%s",
        CAPACIDAD_INGESTA.name, quien, elegida.handle, job_id,
        workspace, ambito.partida_id, visibilidad_declarada, ambito.regla,
        known_from_session,
    )
    return RedirectResponse(
        url=f"{request.app.url_path_for('chassis_operations')}?solicitado={job_id}",
        status_code=303,
    )


# ===========================================================================
# CAPACIDAD DE ESCRITURA DECLARADA: sellar lo aprobado de una corrida
# ---------------------------------------------------------------------------
# Declarada como `sellado_del_plan_revisado`. NO escribe en el grafo: deja en
# el almacén de revisión el SNAPSHOT INMUTABLE de lo que el operador aprobó.
# Se declara igualmente porque es una escritura durable de esta capacidad, y la
# enumeración del chasis no distingue «escribe poco».
# ===========================================================================

CAPACIDAD_SELLADO = next(
    c for c in capabilities_for_slot(SLOT.key) if c.name == "sellado_del_plan_revisado"
)
_RUTA_SELLADO = CAPACIDAD_SELLADO.path[len(SLOT.prefix):]

CAPACIDAD_APLICACION = next(
    c for c in capabilities_for_slot(SLOT.key)
    if c.name == "aplicacion_del_plan_revisado"
)
_RUTA_APLICACION = CAPACIDAD_APLICACION.path[len(SLOT.prefix):]


def _corrida_visible(scope: VisibilityScope, job_id: str) -> Optional[dict]:
    """La corrida, LEÍDA POR EL CAMINO DE PRODUCCIÓN y con ámbito.

    Un trabajo que el llamante no puede ver no se convierte en una corrida
    sobre la que sellar o aplicar por haber puesto su id en el formulario. El
    `workspace` sale de AQUÍ, del trabajo, no de lo que se recibió: aceptarlo
    del formulario permitiría dirigir la escritura a otro ámbito.
    """
    if not job_id.strip():
        return None
    return jobs_client.scoped_job(scope, job_id.strip())


def _vuelta(request: Request, destino: str, job_id: str, codigo: str) -> str:
    """La URL del 303. El nombre del parametro de corrida DEPENDE del destino.

    La consola llama `solicitado` a la corrida y la pantalla de altas la llama
    `trabajo`. Componer la vuelta con el nombre equivocado no da un error: da
    una pantalla que abre SIN corrida y dice «no hay corrida que mirar» justo
    despues de una aprobacion correcta, que es el peor desenlace posible --el
    operador no sabe si aprobo o no.
    """
    # H-05: PATH relativo, nunca un origen derivado de `Host`.
    base = request.app.url_path_for(destino)
    clave = "trabajo" if destino == "chassis_operations_altas" else "solicitado"
    return f"{base}?{clave}={job_id}&aviso={codigo}"


def _al_alcance_del_gestor(request: Request, user, workspace: Optional[str]) -> bool:
    """¿Puede quien pulsa actuar sobre una corrida de ESTE juego? (M-2)

    LA MISMA REGLA que `admin._exigir_alcance_del_gestor` aplica a conceder y
    retirar: el administrador alcanza todos los juegos del despliegue; quien
    no lo es, solo los suyos (`authz.juegos`, la unica autoridad que dice a que
    juegos tiene acceso una peticion). Hoy la guarda del hueco solo deja pasar
    al administrador, asi que para el no es nada nuevo; lo que esto impide es
    que el dia que la guarda admita a un gestor (`can_manage_access` es una
    capacidad propia, C3) las acciones del panel --sellar, aplicar, aprobar un
    alta o usar una entidad existente-- le sirvan para escribir en un juego
    que no tiene. Sin juego (`None`: la corrida no existe o no la ve), quien
    no es administrador no alcanza nada.
    """
    if isinstance(user, User) and user.is_admin():
        return True
    if not workspace:
        return False
    from app.authz import juegos  # noqa: PLC0415

    return workspace in juegos.juegos_de_la_peticion(request)


def _accion(
    request: Request,
    user,
    capacidad,
    job_id: str,
    csrf_token: str,
    scope: VisibilityScope,
    ejecutar,
    destino: str = "chassis_operations",
):
    """El esqueleto COMÚN de las dos acciones. Mismo orden, siempre.

    1. autorización (la guarda del hueco: `require_admin`);
    2. CSRF, antes de mirar siquiera qué se pidió;
    3. la corrida, resuelta y ACOTADA por ámbito en el servidor, el alcance
       del gestor sobre su juego (M-2: 403) y la regla N-4 del juego (M-1);
    4. la acción;
    5. auditoría del intento, con su desenlace;
    6. 303 con un código estable, a `destino` (la misma pantalla desde la que
       se actuó, para que el acuse se lea donde se pulsó).

    Los pasos 1 y 2 están SEPARADOS y cada uno tiene su control negativo: en el
    Corte 1, una prueba de rol pasaba aunque se degradara la guarda porque al
    `reviewer` lo paraba el CSRF.
    """
    denegado = _authorize(request, user)
    if denegado is not None:
        return denegado
    _check_csrf(request, csrf_token)

    quien = getattr(user, "username", None) if isinstance(user, User) else None

    def _fallo(codigo: str, exc: Optional[BaseException] = None) -> RedirectResponse:
        panel_errors.registrar(codigo, exc, trabajo=job_id, operador=quien)
        audit.warning(
            "capacidad=%s operador=%s trabajo=%s resultado=RECHAZADO codigo=%s",
            capacidad.name, quien, job_id, codigo,
        )
        return RedirectResponse(
            url=_vuelta(request, destino, job_id, codigo), status_code=303,
        )

    corrida = _corrida_visible(scope, job_id)
    # M-2: EL ALCANCE DEL GESTOR, con la misma regla que
    # `admin._exigir_alcance_del_gestor`. Va antes de decir nada de la corrida:
    # a quien no es administrador, una corrida que no ve y una de un juego que
    # no tiene le dan el MISMO 403, y la accion no hace de oraculo.
    if not _al_alcance_del_gestor(
        request, user, str((corrida or {}).get("workspace") or "") or None
    ):
        audit.warning(
            "capacidad=%s operador=%s trabajo=%s resultado=RECHAZADO "
            "codigo=FUERA_DEL_ALCANCE_DEL_GESTOR",
            capacidad.name, quien, job_id,
        )
        raise HTTPException(
            status_code=403,
            detail="Solo puedes actuar sobre ingestas de los juegos a los que tienes acceso.",
        )
    if corrida is None:
        return _fallo("SOURCE_UNKNOWN")
    workspace = str(corrida.get("workspace") or "")
    if not workspace:
        return _fallo("SOURCE_PACKAGE_INVALID")
    # M-1 / N-4: no se sella ni se aplica en un juego que ya no es del
    # despliegue (borrado, o declarado por dos carpetas a la vez).
    from app.authz import juegos  # noqa: PLC0415

    if not juegos.admite_sellar_y_aplicar(workspace):
        return _fallo("JUEGO_NO_DISPONIBLE")

    from app.services.v3_apply import ApplyError  # noqa: PLC0415

    try:
        hecho = ejecutar(workspace, job_id.strip(), quien)
    except ApplyError as exc:
        return _fallo(exc.code)
    except Exception as exc:  # noqa: BLE001 - nada técnico llega al operador
        return _fallo("APPLY_FAILED", exc)

    # AUDITORÍA DEL ÉXITO, con el desenlace REAL ya confirmado.
    audit.info(
        "capacidad=%s operador=%s trabajo=%s workspace=%s resultado=OK detalle=%s",
        capacidad.name, quien, job_id, workspace, hecho,
    )
    return RedirectResponse(
        url=_vuelta(request, destino, job_id, hecho["aviso"]), status_code=303,
    )


@router.post(_RUTA_SELLADO, name="chassis_operations_sellado")
def sellar_plan(
    request: Request,
    trabajo: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user=Depends(slot_guard(SLOT)),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    def _ejecutar(workspace: str, job_id: str, quien):
        from app.services.v3_apply import (  # noqa: PLC0415
            CODIGOS_DE_ENLACE_PENDIENTE,
            ReviewApplyService,
        )

        salida = ReviewApplyService().sellar(workspace=workspace, job_id=job_id)
        # EL ACUSE DICE EL DESENLACE ENTERO, no la mitad buena.
        #
        # `sin_proyeccion` no es un detalle técnico: es conocimiento que el
        # operador aprobó y que NO va a llegar al grafo. Un `PLAN_SEALED`
        # limpio en ese caso es cierto y engañoso a la vez -- el plan está
        # sellado, sí, y le falta algo que el operador pidió.
        # LOS CUATRO DESENLACES DEL SELLADO, POR PRECEDENCIA DECLARADA.
        # Ver `ACUSES_DE_EXITO`: la entidad que no nace pesa mas que la
        # relacion que no se proyecta.
        faltan_altas = bool(salida.get("altas_omitidas"))
        faltan_aristas = bool(salida.get("sin_proyeccion"))
        # RC2-05 (#301). Si TODO lo que falta se resuelve aprobando el uso de
        # una entidad que ya existe, se dice eso y se manda a esa accion.
        causas = (
            {a.get("code") for a in salida.get("altas_omitidas") or ()}
            | {r.get("code") for r in salida.get("sin_proyeccion") or ()}
        )
        if (faltan_altas or faltan_aristas) and causas <= CODIGOS_DE_ENLACE_PENDIENTE:
            aviso = "PLAN_SEALED_SIN_ENLACE"
        elif faltan_altas and faltan_aristas:
            aviso = "PLAN_SEALED_INCOMPLETO"
        elif faltan_altas:
            aviso = "PLAN_SEALED_SIN_ALTAS"
        elif faltan_aristas:
            codigos = {r.get("code") for r in salida.get("sin_proyeccion") or ()}
            aviso = (
                "PLAN_SEALED_SIN_PROYECCION_ALTA"
                if codigos == {"PROJECTION_ALTA_NOT_IN_PLAN"}
                else "PLAN_SEALED_SIN_PROYECCION"
            )
        else:
            aviso = "PLAN_SEALED"
        return {"aviso": aviso, **salida}

    return _accion(request, user, CAPACIDAD_SELLADO, trabajo, csrf_token, scope,
                   _ejecutar)


@router.post(_RUTA_APLICACION, name="chassis_operations_aplicacion")
def aplicar_plan(
    request: Request,
    trabajo: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user=Depends(slot_guard(SLOT)),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    def _ejecutar(workspace: str, job_id: str, quien):
        from app.services.v3_apply import ReviewApplyService  # noqa: PLC0415

        # `operator_id` es QUIÉN aplica, y el gate del writer lo exige con una
        # forma concreta. Se deriva del usuario autenticado; no se acepta del
        # formulario, o el rastro de auditoría lo escribiría el atacante.
        salida = ReviewApplyService().aplicar(
            workspace=workspace, job_id=job_id,
            operator_id=f"panel:{quien}" if quien else "panel:anonimo",
        )
        # RC2-05 (#301). Las altas que no se crearon se dicen SIEMPRE: si
        # faltan relaciones y altas, el acuse dice las dos cosas.
        faltan_aristas = bool(salida.get("relaciones_no_proyectadas"))
        faltan_altas = bool(salida.get("altas_no_creadas"))
        if faltan_aristas and faltan_altas:
            aviso = "PLAN_APPLIED_INCOMPLETO"
        elif faltan_altas:
            aviso = "PLAN_APPLIED_SIN_ALTAS"
        elif faltan_aristas:
            aviso = "PLAN_APPLIED_SIN_PROYECCION"
        else:
            aviso = "PLAN_APPLIED"
        return {"aviso": aviso, **salida}

    return _accion(request, user, CAPACIDAD_APLICACION, trabajo, csrf_token, scope,
                   _ejecutar)


# ===========================================================================
# LAS ALTAS DE ENTIDAD: la SEGUNDA decision, con su propia pantalla
# ---------------------------------------------------------------------------
# POR QUE ES UNA PANTALLA APARTE Y NO UNA CASILLA MAS EN LA COLA DE REVISION
#
# Porque son dos autoridades distintas y el producto tiene que ensenarlo asi.
# `review_plan.py` lo lleva escrito en su cabecera desde `9f2627c`: «aprobar
# una propuesta de revision NO es aprobar el alta de una entidad, y esa
# frontera la cruza una persona, no este modulo». Una casilla junto a la de
# aprobar la afirmacion invitaria justo a lo contrario -- a marcar las dos de
# un golpe -- y en dos clics la frontera se habria borrado sin que nadie
# tomara la decision de borrarla.
#
# Y NO HAY «APROBAR TODAS». Ni en la pantalla ni en el manejador: el
# formulario manda UN `entity_id` y el servicio aprueba ese. Es la misma
# regla que el CLI ya impone por escrito («no existe "aprobar todas": cada
# alta se aprueba por su id»), llevada a la superficie web en vez de
# relajada al pasar a ella.
# ===========================================================================

CAPACIDAD_ALTA = next(
    c for c in capabilities_for_slot(SLOT.key) if c.name == "alta_de_entidad"
)
_RUTA_ALTA = CAPACIDAD_ALTA.path[len(SLOT.prefix):]


def _altas_de_la_corrida(resultado: Optional[dict], scope: VisibilityScope) -> Optional[dict]:
    """Cuantas altas hay y cuantas estan aprobadas. Sin evidencia y sin ids.

    `None` cuando la corrida no atribuyo revision, por el mismo motivo que
    `_plan_de_la_corrida`: sin corrida no hay nada que contar y pintar un
    enlace muerto seria fingir el camino.

    `declarado=False` significa que la corrida NO publico el bloque de altas
    --es anterior a este corte-- y la pantalla lo dice asi. No es cero altas:
    es que nadie hizo la pregunta.
    """
    if not resultado:
        return None
    revision = resultado.get("revision")
    if not isinstance(revision, dict) or not revision.get("job_id"):
        return None
    workspace = str(revision.get("workspace") or "")
    if not workspace:
        return None
    try:
        from app.services.v3_apply import ReviewApplyService  # noqa: PLC0415

        filas, declarado = ReviewApplyService().altas(
            workspace=workspace, job_id=str(revision["job_id"]), scope=scope,
        )
    except Exception as exc:  # noqa: BLE001 - la pantalla no se cae por esto
        panel_errors.registrar("REVIEW_STORE_UNAVAILABLE", exc)
        return {"declarado": False, "total": None, "aprobadas": None,
                "pendientes": None, "omitidas": None,
                "job_id": str(revision["job_id"])}
    return {
        "declarado": declarado,
        "total": len(filas),
        "aprobadas": sum(1 for a in filas if a.aprobada),
        "pendientes": sum(1 for a in filas if not a.aprobada),
        # APROBADAS QUE EL ULTIMO PLAN DEJO FUERA. No es lo mismo que
        # «pendientes»: estas ya tienen el visto bueno de una persona y aun
        # asi no van a nacer, que es la peor de las dos situaciones y la que
        # el acuse callaba.
        "omitidas": sum(1 for a in filas if a.omitida),
        "job_id": str(revision["job_id"]),
    }


@router.get("/altas", response_class=HTMLResponse, name="chassis_operations_altas")
def pantalla_de_altas(
    request: Request,
    trabajo: str = Query(default=""),
    aviso: Optional[str] = Query(default=None),
    user=Depends(slot_guard(SLOT)),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    """Las altas pendientes de UNA corrida, con evidencia para decidir.

    LA CORRIDA SE RESUELVE CONTRA LA COLA Y CON AMBITO (`_corrida_visible`),
    igual que en el sellado y en el apply. El `workspace` sale de ahi, NUNCA
    del query string: aceptarlo del cliente permitiria pedir las altas de
    cualquier ambito poniendo su nombre en la URL.

    LO QUE NO SE ENVIA NO SE PUEDE ENSENAR. El filtro de ambito se aplica en
    el servicio, sobre las propuestas, antes de componer una sola entrada: si
    la politica oculta una propuesta, su fragmento no llega al navegador. No
    hay aqui ninguna decision de pintado que un cliente pueda saltarse.
    """
    denegado = _authorize(request, user)
    if denegado is not None:
        return denegado
    corrida = _corrida_visible(scope, trabajo)
    contexto = {
        "csrf_token": _csrf(request),
        "trabajo": trabajo.strip(),
        "aviso": _aviso(aviso, None, scope),
        "altas": [],
        "declarado": False,
        "corrida_visible": corrida is not None,
        # RC2-05 (#301). Las entidades que ya estan en el conocimiento, y si
        # se pudo saber. AUSENCIA != CERO: `existentes_disponible=False` se
        # pinta como «no se ha podido consultar», no como «no hay ninguna».
        "existentes": [],
        "existentes_disponible": False,
    }
    if corrida is None:
        # NI 404 NI LISTA VACIA. La pantalla abre y DICE que no hay corrida
        # que mirar: una lista vacia se leeria como «esta ingesta no necesita
        # ningun alta», que es una afirmacion distinta y puede ser falsa.
        return templates.TemplateResponse(
            request, "chassis/operations_altas.html",
            _context(request, user, **contexto), status_code=404,
        )
    workspace = str(corrida.get("workspace") or "")
    try:
        from app.services.v3_apply import ReviewApplyService  # noqa: PLC0415

        filas, declarado = ReviewApplyService().altas(
            workspace=workspace, job_id=trabajo.strip(), scope=scope,
        )
    except Exception as exc:  # noqa: BLE001
        panel_errors.registrar("REVIEW_STORE_UNAVAILABLE", exc)
        contexto["aviso"] = {"tipo": "error", "code": "REVIEW_STORE_UNAVAILABLE",
                             "message": panel_errors.CATALOGO["REVIEW_STORE_UNAVAILABLE"],
                             "trabajo": None}
        return templates.TemplateResponse(
            request, "chassis/operations_altas.html",
            _context(request, user, **contexto), status_code=503,
        )
    contexto["altas"] = [a.to_dict() for a in filas]
    contexto["declarado"] = declarado
    try:
        from app.services.v3_apply import ReviewApplyService  # noqa: PLC0415

        contexto["existentes"] = [
            dict(e) for e in ReviewApplyService().existentes(
                workspace=workspace, job_id=trabajo.strip(), scope=scope,
            )
        ]
        contexto["existentes_disponible"] = True
    except Exception as exc:  # noqa: BLE001 - la lista de altas ya esta pintada
        panel_errors.registrar("REVIEW_STORE_UNAVAILABLE", exc)
    return templates.TemplateResponse(
        request, "chassis/operations_altas.html", _context(request, user, **contexto),
    )


@router.post(_RUTA_ALTA, name="chassis_operations_alta")
def aprobar_alta(
    request: Request,
    trabajo: str = Form(default=""),
    entidad: str = Form(default=""),
    tipo: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user=Depends(slot_guard(SLOT)),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    def _ejecutar(workspace: str, job_id: str, quien):
        from app.services.v3_apply import ReviewApplyService  # noqa: PLC0415

        hecho = ReviewApplyService().aprobar_alta(
            workspace=workspace, job_id=job_id, entity_id=entidad, entity_type=tipo,
            # QUIEN APRUEBA SALE DE LA SESION, no del formulario. Una
            # aprobacion cuya atribucion la escribe el cliente no es una
            # atribucion: es una firma en blanco.
            quien=f"panel:{quien}" if quien else "panel:anonimo",
            scope=scope,
        )
        # DOS ACUSES DISTINTOS PARA DOS COSAS DISTINTAS. Repetir la aprobacion
        # no es un error --no duplica nada-- pero decirle «aprobada» otra vez
        # le haria creer que acaba de cambiar algo.
        aviso = "ALTA_APPROVED" if hecho["nuevo"] else "ALTA_YA_APROBADA"
        return {"aviso": aviso, **hecho}

    return _accion(request, user, CAPACIDAD_ALTA, trabajo, csrf_token, scope,
                   _ejecutar, destino="chassis_operations_altas")


# ===========================================================================
# J-1. REINTENTAR, CANCELAR E IGNORAR UN TRABAJO
# ---------------------------------------------------------------------------
# Las tres son capacidades DECLARADAS del hueco (`app.chassis`), con el mismo
# esqueleto que las demas: guarda de rol, CSRF, accion, auditoria y 303. La
# accion no la decide este modulo: es `jobs.acciones` del motor --la misma que
# usa la consola--, a traves de `app.jobs_acciones`, que le pone el AMBITO.
# El 303 vuelve a la ficha del trabajo (`/jobs/{id}`), que es donde se pulsa.
# ===========================================================================

def _capacidad(nombre: str):
    return next(c for c in capabilities_for_slot(SLOT.key) if c.name == nombre)


CAPACIDAD_REINTENTO = _capacidad("reintento_de_trabajo")
CAPACIDAD_CANCELACION = _capacidad("cancelacion_de_trabajo")
CAPACIDAD_IGNORADO = _capacidad("ignorado_de_trabajo")
CAPACIDAD_REVERSION = _capacidad("reversion_del_plan_aplicado")

_RUTA_REINTENTO = CAPACIDAD_REINTENTO.path[len(SLOT.prefix):]
_RUTA_CANCELACION = CAPACIDAD_CANCELACION.path[len(SLOT.prefix):]
_RUTA_IGNORADO = CAPACIDAD_IGNORADO.path[len(SLOT.prefix):]
_RUTA_REVERSION = CAPACIDAD_REVERSION.path[len(SLOT.prefix):]

#: Lo que se admite como identificador de trabajo en la URL de vuelta. Un id que
#: no tiene esta forma no se mete en un path: se vuelve a la consola.
_RE_ID_DE_TRABAJO = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


def _vuelta_al_trabajo(request: Request, job_id: str, codigo: str) -> str:
    """La URL del 303: la ficha del trabajo, o la consola si no hay trabajo.

    H-05: PATH relativo, nunca un origen derivado de `Host`.
    """
    if codigo != "JOB_NOT_FOUND" and _RE_ID_DE_TRABAJO.fullmatch(job_id or ""):
        base = request.app.url_path_for("job_detail_view", job_id=job_id)
    else:
        base = request.app.url_path_for(SLOT.route_name)
    return f"{base}?aviso={codigo}"


def _guarda_auditada(capacidad):
    """La guarda del hueco (`slot_guard(SLOT)`), con su rechazo AUDITADO.

    `require_admin` levanta 403 dentro de la dependencia, antes de que el
    manejador exista: el rechazo por rol no se podia registrar desde el
    manejador. Esta envoltura llama a la MISMA guarda y, si rechaza, lo deja en
    la auditoria persistente (`app.auditoria_operaciones`) antes de propagarlo.
    """
    from app.auth.dependencies import require_authenticated_user  # noqa: PLC0415

    guarda = slot_guard(SLOT)

    async def _comprobar(request: Request,
                         user=Depends(require_authenticated_user)):
        try:
            return await guarda(request, user)
        except HTTPException as exc:
            if exc.status_code == 403:
                auditoria_operaciones.denegado(
                    auditoria_operaciones.MOTIVO_ROL, capacidad=capacidad.name,
                    user=user, route=capacidad.path)
            raise

    return _comprobar


def _csrf_auditado(request: Request, token: str, capacidad, user) -> None:
    """`_check_csrf`, con el rechazo en la auditoria persistente."""
    try:
        _check_csrf(request, token)
    except HTTPException:
        auditoria_operaciones.denegado(
            auditoria_operaciones.MOTIVO_CSRF, capacidad=capacidad.name,
            user=user, route=capacidad.path)
        raise


def _accion_sobre_trabajo(
    request: Request,
    user,
    capacidad,
    accion: str,
    trabajo: str,
    csrf_token: str,
    scope: VisibilityScope,
    forzar: bool = False,
):
    """Mismo orden que `_accion`: rol, CSRF, accion acotada por ambito, auditoria."""
    denegado = _authorize(request, user)
    if denegado is not None:
        return denegado
    _csrf_auditado(request, csrf_token, capacidad, user)
    from app import jobs_acciones  # noqa: PLC0415
    from app.auth import audit as auth_audit  # noqa: PLC0415

    quien = getattr(user, "username", None) if isinstance(user, User) else None
    job_id = (trabajo or "").strip()
    hecho = jobs_acciones.ejecutar(scope, accion, job_id, forzar=forzar)
    if hecho["ok"]:
        audit.info(
            "capacidad=%s operador=%s trabajo=%s resultado=OK codigo=%s "
            "estado_previo=%s forzado=%s",
            capacidad.name, quien, job_id, hecho["code"], hecho.get("estado"),
            bool(forzar),
        )
    else:
        audit.warning(
            "capacidad=%s operador=%s trabajo=%s resultado=RECHAZADO codigo=%s "
            "estado=%s",
            capacidad.name, quien, job_id, hecho["code"], hecho.get("estado"),
        )
    auditoria_operaciones.registrar(
        auth_audit.JOB_ACTION,
        auditoria_operaciones.RESULTADO_OK if hecho["ok"]
        else auditoria_operaciones.RESULTADO_RECHAZADO,
        capacidad=capacidad.name, user=user, route=capacidad.path,
        metadata={"accion": accion, "trabajo": job_id, "codigo": hecho["code"],
                  "estado": hecho.get("estado"), "forzado": bool(forzar),
                  "via": "panel"},
    )
    return RedirectResponse(
        url=_vuelta_al_trabajo(request, job_id, hecho["code"]), status_code=303,
    )


@router.post(_RUTA_REINTENTO, name="chassis_operations_trabajo_reintentar")
def reintentar_trabajo(
    request: Request,
    trabajo: str = Form(default=""),
    forzar: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user=Depends(_guarda_auditada(CAPACIDAD_REINTENTO)),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    # `forzar` es la confirmacion EXPRESA para un fallo permanente: una casilla
    # con valor `si`. Cualquier otro valor es «no».
    return _accion_sobre_trabajo(request, user, CAPACIDAD_REINTENTO, "reintentar",
                                 trabajo, csrf_token, scope, forzar=(forzar == "si"))


@router.post(_RUTA_CANCELACION, name="chassis_operations_trabajo_cancelar")
def cancelar_trabajo(
    request: Request,
    trabajo: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user=Depends(_guarda_auditada(CAPACIDAD_CANCELACION)),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    return _accion_sobre_trabajo(request, user, CAPACIDAD_CANCELACION, "cancelar",
                                 trabajo, csrf_token, scope)


@router.post(_RUTA_IGNORADO, name="chassis_operations_trabajo_ignorar")
def ignorar_trabajo(
    request: Request,
    trabajo: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user=Depends(_guarda_auditada(CAPACIDAD_IGNORADO)),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    return _accion_sobre_trabajo(request, user, CAPACIDAD_IGNORADO, "ignorar",
                                 trabajo, csrf_token, scope)


# ===========================================================================
# G-1 (H-14). DESHACER LO ANADIDO AL CONOCIMIENTO
# ---------------------------------------------------------------------------
# Dos pantallas, una capacidad:
#
# * `GET  /panel/operations/deshacer?apply=...` CONFIRMACION. Dice QUE se
#   desharia (entidades, hechos y relaciones, por su nombre), si se puede y, si
#   no, por que. No borra nada y no abre conexion con el grafo.
# * `POST /panel/operations/deshacer` la reversion, por la pieza de la consola,
#   con confirmacion EXPRESA (casilla) y comprobacion de dependientes antes de
#   borrar. Vuelve a la confirmacion, que cuenta el desenlace REAL.
#
# `/panel/resultado/{apply_id}` sigue siendo SOLO GET: alli hay un ENLACE a la
# confirmacion, nunca un formulario.
# ===========================================================================

#: El acuse de exito de la reversion. Los fallos salen de `panel_errors`.
ACUSE_REVERSION = {
    "PLAN_ROLLED_BACK": (
        "Deshecho. Lo que esa ingesta habia anadido ya no forma parte del "
        "conocimiento. Si quieres, puedes volver a preparar lo aprobado y "
        "anadirlo de nuevo."
    ),
    # CARRIL E. Deshacer una CORRECCION no borra: RESTAURA los valores
    # anteriores (nombre, tipo, alias, vigencia, visibilidad) y devuelve lo
    # fusionado a como estaba. Decir «ya no forma parte del conocimiento»
    # haria creer al operador que ha perdido la entidad.
    "CORRECTION_ROLLED_BACK": (
        "Deshecha la corrección. Se han restaurado los valores anteriores: "
        "lo corregido vuelve a estar como antes de corregirlo."
    ),
}


def _es_correccion(fila: Optional[dict]) -> bool:
    """¿El apply es una CORRECCION (carril E) y no lo añadido por una ingesta?"""
    return str((fila or {}).get("job_id") or "").startswith("correccion:")


def _aviso_de_reversion(codigo: Optional[str]) -> Optional[dict]:
    """Solo codigos de catalogo CERRADO: nada del query string se refleja."""
    if not codigo:
        return None
    if codigo in ACUSE_REVERSION:
        return {"tipo": "ok", "code": codigo, "message": ACUSE_REVERSION[codigo]}
    if codigo in panel_errors.CATALOGO:
        return {"tipo": "error", "code": codigo, "message": panel_errors.CATALOGO[codigo]}
    return None


def _plan_visible(scope: VisibilityScope, apply_id: str):
    """`(servicio, fila)` del apply si el llamante puede ver SU corrida.

    La fila se busca por `apply_id`, pero la AUTORIDAD es la corrida: su
    trabajo tiene que ser visible para el ambito (`_corrida_visible`) y su
    workspace tiene que coincidir con el de la fila. Un apply ajeno y uno que no
    existe responden igual (`fila is None`). Puede levantar `ApplyError`
    (`REVIEW_STORE_UNAVAILABLE`).
    """
    from app.services.v3_apply import ReviewApplyService  # noqa: PLC0415

    servicio = ReviewApplyService()
    fila = servicio.fila_por_apply_id((apply_id or "").strip())
    if fila is None:
        return servicio, None
    # CARRIL E. Una CORRECCION (`correccion:<hash>`) no es un trabajo de la
    # cola: no hay corrida que leer. Su autoridad es el JUEGO de la fila, que
    # el ambito tiene que admitir (mismo criterio que la ficha desde la que se
    # hizo). Sin esta rama, deshacer una correccion daria siempre «no existe».
    job_id = str(fila.get("job_id") or "")
    if job_id.startswith("correccion:"):
        if scope.allows_workspace(str(fila.get("workspace") or "")):
            return servicio, fila
        return servicio, None
    corrida = _corrida_visible(scope, job_id)
    if corrida is None or str(corrida.get("workspace") or "") != str(fila.get("workspace") or ""):
        return servicio, None
    return servicio, fila


@router.get(_RUTA_REVERSION, response_class=HTMLResponse,
            name="chassis_operations_deshacer_confirmar")
def confirmar_deshacer(
    request: Request,
    apply: str = Query(default=""),
    aviso: Optional[str] = Query(default=None),
    user=Depends(slot_guard(SLOT)),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    denegado = _authorize(request, user)
    if denegado is not None:
        return denegado
    from app.services.v3_apply import ApplyError  # noqa: PLC0415

    contexto = {
        "csrf_token": _csrf(request),
        "apply_id": (apply or "").strip(),
        "aviso": _aviso_de_reversion(aviso),
        "reversion": None,
        "juego_disponible": True,
        "frases": panel_errors.CATALOGO,
        "job_id": None,
        "es_correccion": False,
    }
    try:
        servicio, fila = _plan_visible(scope, apply)
    except ApplyError as exc:
        contexto["aviso"] = _aviso_de_reversion(exc.code)
        return templates.TemplateResponse(
            request, "chassis/operations_deshacer.html",
            _context(request, user, **contexto), status_code=503,
        )
    except Exception as exc:  # noqa: BLE001 - nada tecnico llega a la pantalla
        panel_errors.registrar("REVIEW_STORE_UNAVAILABLE", exc)
        contexto["aviso"] = _aviso_de_reversion("REVIEW_STORE_UNAVAILABLE")
        return templates.TemplateResponse(
            request, "chassis/operations_deshacer.html",
            _context(request, user, **contexto), status_code=503,
        )
    if fila is None:
        contexto["aviso"] = contexto["aviso"] or _aviso_de_reversion("ROLLBACK_UNKNOWN")
        return templates.TemplateResponse(
            request, "chassis/operations_deshacer.html",
            _context(request, user, **contexto), status_code=404,
        )
    from app.authz import juegos  # noqa: PLC0415

    contexto["juego_disponible"] = juegos.admite_sellar_y_aplicar(str(fila.get("workspace") or ""))
    contexto["reversion"] = servicio.reversion(fila)
    contexto["job_id"] = fila.get("job_id")
    # G-1 sobre una CORRECCION: deshacer restaura, no borra (la pantalla lo
    # dice con sus propias frases).
    contexto["es_correccion"] = _es_correccion(fila)
    return templates.TemplateResponse(
        request, "chassis/operations_deshacer.html", _context(request, user, **contexto),
    )


@router.post(_RUTA_REVERSION, name="chassis_operations_deshacer")
def deshacer(
    request: Request,
    apply: str = Form(default=""),
    confirmo: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user=Depends(_guarda_auditada(CAPACIDAD_REVERSION)),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    """Deshace un apply. Mismo orden que las demas: rol, CSRF, ambito, accion."""
    denegado = _authorize(request, user)
    if denegado is not None:
        return denegado
    _csrf_auditado(request, csrf_token, CAPACIDAD_REVERSION, user)
    from urllib.parse import quote  # noqa: PLC0415

    from app.services.v3_apply import ApplyError  # noqa: PLC0415

    quien = getattr(user, "username", None) if isinstance(user, User) else None
    apply_id = (apply or "").strip()

    def _vuelta_a_confirmar(codigo: str) -> RedirectResponse:
        # H-05: PATH relativo.
        base = request.app.url_path_for("chassis_operations_deshacer_confirmar")
        return RedirectResponse(
            url=f"{base}?apply={quote(apply_id, safe=':')}&aviso={codigo}",
            status_code=303,
        )

    from app.auth import audit as auth_audit  # noqa: PLC0415

    def _auditar(resultado: str, codigo: str, **extra) -> None:
        auditoria_operaciones.registrar(
            auth_audit.APPLY_ROLLBACK, resultado, capacidad=CAPACIDAD_REVERSION.name,
            user=user, route=CAPACIDAD_REVERSION.path,
            metadata={"apply": apply_id, "codigo": codigo, **extra},
        )

    def _fallo(codigo: str, exc: Optional[BaseException] = None) -> RedirectResponse:
        panel_errors.registrar(codigo, exc, apply=apply_id, operador=quien)
        audit.warning(
            "capacidad=%s operador=%s apply=%s resultado=RECHAZADO codigo=%s",
            CAPACIDAD_REVERSION.name, quien, apply_id, codigo,
        )
        _auditar(auditoria_operaciones.RESULTADO_RECHAZADO, codigo)
        return _vuelta_a_confirmar(codigo)

    try:
        servicio, fila = _plan_visible(scope, apply_id)
    except ApplyError as exc:
        return _fallo(exc.code)
    except Exception as exc:  # noqa: BLE001
        return _fallo("REVIEW_STORE_UNAVAILABLE", exc)
    if fila is None:
        return _fallo("ROLLBACK_UNKNOWN")
    # LA CONFIRMACION EXPRESA. Sin la casilla no se borra nada: el boton solo
    # no basta para una operacion que BORRA del conocimiento.
    if confirmo != "si":
        return _fallo("ROLLBACK_NOT_CONFIRMED")
    from app.authz import juegos  # noqa: PLC0415

    if not juegos.admite_sellar_y_aplicar(str(fila.get("workspace") or "")):
        return _fallo("JUEGO_NO_DISPONIBLE")
    try:
        hecho = servicio.revertir(
            fila, operator_id=f"panel:{quien}" if quien else "panel:anonimo",
        )
    except ApplyError as exc:
        return _fallo(exc.code)
    except Exception as exc:  # noqa: BLE001 - nada tecnico llega al operador
        return _fallo("ROLLBACK_FAILED", exc)
    audit.info(
        "capacidad=%s operador=%s apply=%s trabajo=%s resultado=OK detalle=%s",
        CAPACIDAD_REVERSION.name, quien, apply_id, fila.get("job_id"),
        hecho.get("hechos"),
    )
    _auditar(auditoria_operaciones.RESULTADO_OK, hecho["aviso"],
             trabajo=fila.get("job_id"), hechos=hecho.get("hechos") or {})
    codigo = hecho["aviso"]
    if codigo == "PLAN_ROLLED_BACK" and _es_correccion(fila):
        codigo = "CORRECTION_ROLLED_BACK"
    return _vuelta_a_confirmar(codigo)


# ===========================================================================
# RC2-05 (#301) · EL ENLACE CON UNA ENTIDAD QUE YA EXISTE: la TERCERA decision
# ---------------------------------------------------------------------------
# Al preparar se lee el grafo. Si una entidad que esta ingesta nombra YA esta
# en el conocimiento porque la puso OTRA ingesta, no se crea otra vez, y sus
# relaciones tampoco se cuelgan de ese nodo ajeno sin que una persona lo
# apruebe AQUI: aprobar el alta de una entidad nueva no es consentir eso. Esta
# es la accion que lo aprueba, una entidad cada vez, por su id, con el mismo
# esqueleto que las demas (`_accion`: rol, CSRF, corrida acotada por ambito,
# auditoria y 303 a la pantalla desde la que se actuo).
# ===========================================================================

CAPACIDAD_ENLACE = next(
    c for c in capabilities_for_slot(SLOT.key)
    if c.name == "enlace_con_entidad_existente"
)
_RUTA_ENLACE = CAPACIDAD_ENLACE.path[len(SLOT.prefix):]


@router.post(_RUTA_ENLACE, name="chassis_operations_enlace")
def aprobar_enlace(
    request: Request,
    trabajo: str = Form(default=""),
    entidad: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user=Depends(slot_guard(SLOT)),
    scope: VisibilityScope = Depends(get_visibility_scope),
):
    def _ejecutar(workspace: str, job_id: str, quien):
        from app.services.v3_apply import ReviewApplyService  # noqa: PLC0415

        hecho = ReviewApplyService().aprobar_enlace(
            workspace=workspace, job_id=job_id, entity_id=entidad,
            # Quien aprueba sale de la SESION, nunca del formulario.
            quien=f"panel:{quien}" if quien else "panel:anonimo",
            scope=scope,
        )
        aviso = "ENLACE_APPROVED" if hecho["nuevo"] else "ENLACE_YA_APROBADO"
        return {"aviso": aviso, **hecho}

    return _accion(request, user, CAPACIDAD_ENLACE, trabajo, csrf_token, scope,
                   _ejecutar, destino="chassis_operations_altas")


# ===========================================================================
# CAPACIDAD DE ESCRITURA DECLARADA: procesar TODO un juego
# ---------------------------------------------------------------------------
# Declarada como `ingesta_de_juego`. Es la ingesta de fuente, repetida para
# cada documento NUEVO del juego elegido, por el MISMO camino: el plan lo hace
# la cola de juego del worker (`jobs.cola_de_juego.planificar`, la misma que la
# orden `jobs encolar-juego`), con el MISMO payload que la ingesta de una
# fuente, y cada trabajo entra por la MISMA costura (`_crear_job`). No ejecuta
# nada: encola y vuelve; el worker los procesa uno tras otro y cada uno escribe
# segun avanza.
#
# Lo que NO hace, a proposito: el material de una PARTIDA necesita su sesion de
# revelacion, que declara una persona fuente a fuente (A20/H-07). Esas fuentes
# no se encolan aqui: quedan como omitidas y se ingieren con el formulario de
# una fuente.
# ===========================================================================

CAPACIDAD_INGESTA_JUEGO = next(
    c for c in capabilities_for_slot(SLOT.key) if c.name == "ingesta_de_juego"
)
_RUTA_INGESTA_JUEGO = CAPACIDAD_INGESTA_JUEGO.path[len(SLOT.prefix):]


def _cola_de_juego():
    """`jobs.cola_de_juego` del data-engine, por el mismo puente que la cola."""
    if jobs_client._load_job_store() is None:
        raise panel_errors.de_codigo("QUEUE_UNAVAILABLE")
    from jobs import cola_de_juego  # noqa: PLC0415

    return cola_de_juego


def _trabajos_de_ingesta(workspace: str) -> list:
    """TODOS los `ingest_v3` del juego (sin tope: decide que es «nuevo»)."""
    store = jobs_client._load_job_store()
    if store is None:
        raise panel_errors.de_codigo("QUEUE_UNAVAILABLE")
    db_path = store.resolve_db_path(jobs_client._resolve_db_path())
    store.init_db(db_path)
    return store.list_jobs(workspace=workspace, job_type="ingest_v3", db_path=db_path)


@router.post(_RUTA_INGESTA_JUEGO, name="chassis_operations_ingesta_juego")
def solicitar_ingesta_de_juego(
    request: Request,
    juego: str = Form(default=""),
    csrf_token: str = Form(default=""),
    user=Depends(_guarda_auditada(CAPACIDAD_INGESTA_JUEGO)),
):
    # 1. AUTORIZADA (la guarda del hueco, con el rechazo auditado) y 2. CSRF.
    denegado = _authorize(request, user)
    if denegado is not None:
        return denegado
    _csrf_auditado(request, csrf_token, CAPACIDAD_INGESTA_JUEGO, user)

    quien = getattr(user, "username", None) if isinstance(user, User) else None
    juego = (juego or "").strip()
    vuelta = request.app.url_path_for("chassis_operations")
    from app.auth import audit as auth_audit  # noqa: PLC0415

    def _auditar(resultado: str, codigo: str, **extra) -> None:
        auditoria_operaciones.registrar(
            auth_audit.GAME_INGEST_REQUESTED, resultado,
            capacidad=CAPACIDAD_INGESTA_JUEGO.name,
            user=user, route=CAPACIDAD_INGESTA_JUEGO.path,
            metadata={"juego": juego, "codigo": codigo, **extra},
        )

    def _fallo(codigo: str, exc: Optional[BaseException] = None) -> RedirectResponse:
        """Vuelve al panel con un CÓDIGO. Nunca con una ruta ni una traza."""
        panel_errors.registrar(codigo, exc, juego=juego, operador=quien)
        audit.warning("capacidad=%s operador=%s juego=%s resultado=RECHAZADO codigo=%s",
                      CAPACIDAD_INGESTA_JUEGO.name, quien, juego, codigo)
        _auditar(auditoria_operaciones.RESULTADO_RECHAZADO, codigo)
        return RedirectResponse(url=f"{vuelta}?aviso={codigo}", status_code=303)

    # 3. El juego se valida contra el catálogo del SERVIDOR: tiene que ser el
    #    de alguna fuente que el panel ofrece. Nada se compone con lo recibido.
    if not juego:
        return _fallo("GAME_NOT_SELECTED")
    try:
        fuentes = sources_catalog.listar_fuentes()
    except sources_catalog.CatalogoNoDisponible as exc:
        return _fallo("SOURCE_CATALOG_UNAVAILABLE", exc)
    if juego not in {str(f.ambito.workspace or "") for f in fuentes}:
        return _fallo("GAME_UNKNOWN")
    if not _al_alcance_del_gestor(request, user, juego):
        return _fallo("GAME_UNKNOWN")

    # 4. EL PLAN DE LA COLA DE JUEGO (carril B): que es nuevo, que no y por que.
    try:
        cola_de_juego = _cola_de_juego()
        plan = cola_de_juego.planificar(
            fuentes, _trabajos_de_ingesta(juego), workspace=juego,
            plano_regla=sources_catalog.AMBITO_PLANO.regla,
            solicitante=quien or "panel:anonimo")
    except panel_errors.OperatorError as exc:
        return _fallo(exc.code)
    except Exception as exc:  # noqa: BLE001 - la cola no se pudo leer
        return _fallo("INGEST_REQUEST_FAILED", exc)

    # 5. Se encola, uno a uno, por la MISMA costura que la ingesta de una fuente.
    encolados: list = []
    for titulo, payload in plan.encolar:
        try:
            encolados.append(_crear_job(workspace=str(payload["workspace"]),
                                        job_type="ingest_v3", payload=payload))
        except panel_errors.OperatorError as exc:
            if not encolados:
                return _fallo(exc.code)
            break
        except Exception as exc:  # noqa: BLE001 - la cola no admitió el trabajo
            if not encolados:
                return _fallo("INGEST_REQUEST_FAILED", exc)
            # LO ENCOLADO QUEDA ENCOLADO y se dice: repetir la orden solo añade
            # lo que falta (lo ya encolado cuenta como «ya ingerido»).
            panel_errors.registrar("INGEST_REQUEST_FAILED", exc, juego=juego,
                                   operador=quien, titulo=titulo)
            break

    codigo = "GAME_INGEST_REQUESTED" if encolados else "GAME_INGEST_NOTHING_NEW"
    if encolados and len(encolados) < len(plan.encolar):
        codigo = "GAME_INGEST_PARTIAL"
    omitidas: dict = {}
    for _titulo, motivo in plan.omitidas:
        omitidas[motivo] = omitidas.get(motivo, 0) + 1
    # 6. AUDITABLE: quién, qué juego, cuántos trabajos y cuáles.
    audit.info(
        "capacidad=%s operador=%s juego=%s resultado=ENCOLADO trabajos=%d omitidas=%s "
        "ids=%s", CAPACIDAD_INGESTA_JUEGO.name, quien, juego, len(encolados),
        omitidas, ",".join(encolados))
    _auditar(auditoria_operaciones.RESULTADO_OK, codigo, encolados=len(encolados),
             trabajos=list(encolados), omitidas=omitidas)
    return RedirectResponse(url=f"{vuelta}?aviso={codigo}", status_code=303)


# ===========================================================================
# CARRIL E · CORREGIR CONOCIMIENTO YA APLICADO (editar, retractar, fusionar,
# visibilidad y aplicar una correccion pendiente). Las rutas viven en su
# propio modulo (`chassis_correcciones`) y se registran sobre ESTE router, que
# es el que el chasis monta para el hueco B: heredan prefijo, guarda e
# interruptor del hueco sin una segunda declaracion de montaje. Se importa al
# FINAL porque ese modulo usa los ayudantes de este.
# ===========================================================================
from app.routers import chassis_correcciones as _correcciones  # noqa: E402,F401
