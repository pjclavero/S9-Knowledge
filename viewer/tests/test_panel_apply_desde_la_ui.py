# -*- coding: utf-8 -*-
"""Slice 2 · APPLY DESDE LA UI — de aprobar a conocimiento materializado.

EL DEFECTO QUE ESTE MÓDULO FIJA
-------------------------------
Medido sobre `main` antes de este corte:

    apply_v3(...)            completa, con `compute_apply_id` dentro
    llamadores desde viewer/ 0

Una función completa sin llamador en el recorrido real del operador es
capacidad NO USABLE. Desde el producto, el operador aprobaba una propuesta, la
pantalla se lo confirmaba, y el grafo no cambiaba nunca. Y no había ningún
artefacto que aplicar: el plan de la corrida vive en memoria y muere con el
job.

POR QUÉ ESTAS PRUEBAS NO SE PUEDEN PONER VERDES POR BASURA ANTERIOR
--------------------------------------------------------------------
Todo el estado es de `tmp_path` y se comprueba VACÍO antes de empezar: el
almacén de propuestas, el de decisiones, la cola de trabajos y la base de auth.
Lo que se afirma después no son recuentos --«hay algo escrito» se pondría verde
con restos-- sino IDENTIDADES DURABLES: el `assertion_id` que aparece en Neo4j
es exactamente el que el plan sellado declaró, comparado por `assertion_id` y
nunca por `elementId`, que se regenera al restaurar un dump.

Y el recorrido se ejerce DESDE EL PANEL: formulario real, CSRF real, cola real,
worker real y writer real. Una prueba de apply que llamara al núcleo
directamente no diría nada sobre si la UI lo hace.

QUÉ NECESITA PARA CORRER DE VERDAD
----------------------------------
Los casos marcados `neo4j_real` se SALTAN sin `S9K_WRITER_NEO4J_REAL=1`. Un
`skipped` no es un verde: mientras no se declare la variable, la afirmación
«el conocimiento queda materializado» NO se ha comprobado, y el nombre del caso
lo dice. Los demás casos --frontera, autorización, CSRF, idempotencia de
estado, supersesión-- corren siempre y sin grafo, porque ninguno de ellos
necesita escribir para ser cierto.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shutil
import sqlite3
import subprocess
import uuid
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape

from app import jobs_client
from app.chassis import FEATURE_SLOTS

SLOT_B = next(s for s in FEATURE_SLOTS if s.key == "B")
FLAG_B = "S9K_PANEL_B_ENABLED"
FLAG_C = "S9K_PANEL_C_ENABLED"
PASSWORD = "Contrasena-De-Prueba-1"

REPO = Path(__file__).resolve().parents[2]
EJEMPLOS = REPO / "examples" / "ingesta-v3"

#: Prefijo PROPIO de los contenedores de este módulo. Se limpian de uno en uno
#: por nombre: un `prune` global se llevaría por delante material de otro
#: carril que esté corriendo a la vez.
PREFIJO_CONTENEDOR = "s9k-carrilb-apply"

WRITER_REAL = os.environ.get("S9K_WRITER_NEO4J_REAL") == "1"
neo4j_real = pytest.mark.skipif(
    not WRITER_REAL,
    reason="sin S9K_WRITER_NEO4J_REAL=1 no hay grafo: el apply no se comprueba",
)


# ---------------------------------------------------------------------------
# Arnés: app real, auth real, cola real, almacenes reales y VACÍOS
# ---------------------------------------------------------------------------

@pytest.fixture
def real_app():
    from app.main import app
    return app


@pytest.fixture(autouse=True)
def _entorno_limpio():
    from app.auth.config import get_auth_settings
    from app.config import get_settings
    get_auth_settings.cache_clear()
    get_settings.cache_clear()
    yield
    for var in ("S9K_AUTH_ENABLED", "S9K_AUTH_DB_PATH", "S9K_JOBS_DB",
                "S9K_INGEST_SOURCES_DIR", "S9K_ALLOW_REAL_INGEST",
                "S9K_WRITER_WORKSPACE", "S9K_NEO4J_URI", "S9K_NEO4J_USER",
                "S9K_NEO4J_PASSWORD", FLAG_B, FLAG_C):
        os.environ.pop(var, None)
    # S9K_GRAPH_PROVIDER NO se hace pop: este módulo nunca lo fija, y
    # quitarlo del entorno (en vez de restaurarlo) dejaba la variable
    # AUSENTE para el resto de la sesión de pytest -- el `setdefault` de
    # `conftest.py` sólo corre una vez, al coleccionar. Antes de PR-2
    # (USABLE-V1) eso era inofensivo (cualquier ausencia degradaba a "mock"
    # en silencio); desde PR-2 construye, a propósito, el proveedor
    # NOT_CONFIGURED, y lo deja fijo para el resto de la sesión. Se
    # restaura al mismo "mock" que trae `conftest.py`.
    os.environ["S9K_GRAPH_PROVIDER"] = "mock"
    get_auth_settings.cache_clear()
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _salud_aislada(tmp_path, monkeypatch):
    monkeypatch.setenv("S9K_HEALTH_REPORT_PATH", str(tmp_path / "health" / "last.json"))


# GRAFO DE MENTIRA PARA LOS CASOS QUE NO TRAEN GRAFO.
#
# Desde el Corte 5 la ingesta del panel abre una conexión de sólo lectura y
# falla cerrado sin ella. Los casos de frontera, autorización, CSRF y estado de
# este módulo no vienen a medir eso y corren sin Docker.
#
# CEDE EL PASO: en cuanto la fixture `grafo` declara una credencial, el doble
# se aparta y el abridor REAL toma el control. La decisión se toma cuando el
# manejador llama, no cuando pytest monta las fixtures, así que el orden entre
# esta fixture y `grafo` no puede cambiarla en silencio.
@pytest.fixture(autouse=True)
def _grafo_de_mentira(monkeypatch):
    import grafo_doble

    return grafo_doble.instalar(monkeypatch)


@pytest.fixture
def almacenes(tmp_path, monkeypatch, almacen_fresh) -> dict:
    """Propuestas y decisiones, aislados y VACÍOS. El mismo resolvedor único."""
    propuestas = tmp_path / "reviews-v3" / "proposals"
    base = tmp_path / "reviews-v3" / "review.sqlite3"
    monkeypatch.setenv("S9K_V3_REVIEW_PROPOSALS_DIR", str(propuestas))
    monkeypatch.setenv("S9K_V3_REVIEW_DECISIONS_PATH",
                       str(tmp_path / "reviews-v3" / "decisions.jsonl"))
    monkeypatch.setenv("S9K_V3_REVIEW_DATABASE_PATH", str(base))
    # C1: el almacen de decisiones lo CREA EL DESPLIEGUE (fresh), no el runtime.
    almacen_fresh(base)
    assert not propuestas.exists(), "el almacén tiene que empezar vacío"
    return {"propuestas": propuestas, "base": base}


@pytest.fixture
def paneles_on():
    os.environ[FLAG_B] = "true"
    os.environ[FLAG_C] = "true"
    yield
    os.environ.pop(FLAG_B, None)
    os.environ.pop(FLAG_C, None)


@pytest.fixture
def cola(tmp_path):
    from app.config import get_settings

    db = tmp_path / "jobs.db"
    os.environ["S9K_JOBS_DB"] = str(db)
    get_settings.cache_clear()
    store = jobs_client._load_job_store()
    assert store is not None, "sin job_store no hay nada que probar"
    store.init_db(str(db))
    yield db
    get_settings.cache_clear()


@pytest.fixture
def auth_on(tmp_path):
    from app.auth.config import get_auth_settings
    from app.auth import db as auth_db_mod

    db_path = tmp_path / "auth.db"
    os.environ["S9K_AUTH_ENABLED"] = "true"
    os.environ["S9K_AUTH_DB_PATH"] = str(db_path)
    get_auth_settings.cache_clear()
    auth_db_mod.ensure_migrated(db_path)
    return db_path


def _cookie(db_path: Path, username: str, role: str) -> str:
    from app.auth import db as auth_db_mod
    from app.auth.passwords import hash_password
    from app.auth.sessions import create_session

    with auth_db_mod.get_conn(db_path) as conn:
        user = auth_db_mod.create_user(
            conn, username=username, display_name=username.title(),
            password_hash=hash_password(PASSWORD), role=role,
        )
        auth_db_mod.update_user(conn, user.id, must_change_password=False)
        user = auth_db_mod.get_user_by_id(conn, user.id)
        token, _ = create_session(conn, user)
    return token


def _cliente(app, cookie: str) -> TestClient:
    from app.auth.config import get_auth_settings
    c = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
    c.cookies.set(get_auth_settings().S9K_SESSION_COOKIE_NAME, cookie)
    c.headers.update({"accept": "text/html"})
    return c


@pytest.fixture
def operador(real_app, auth_on):
    """Un ADMIN autenticado de verdad: la única puerta de este hueco."""
    return _cliente(real_app, _cookie(auth_on, "apply_operador", "admin"))


@pytest.fixture
def revisor(real_app, auth_on):
    """Un REVIEWER autenticado. Puede revisar; NO puede aplicar."""
    return _cliente(real_app, _cookie(auth_on, "apply_revisor", "reviewer"))


def _csrf(cliente: TestClient) -> str:
    """Un token CSRF VÁLIDO para la sesión, sacado de `base.html`."""
    r = cliente.get("/")
    assert r.status_code == 200, r.status_code
    m = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', r.text)
    assert m, "base.html no publicó ningún token CSRF"
    return m.group(1)


_VACIAS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
                     "meta", "param", "source", "track", "wbr"})


class _Elementos(HTMLParser):
    """Los elementos de una pagina con sus atributos y su texto, PARSEADOS.

    Una prueba que busca `'data-role="x"' in pagina` pasa tambien si esa
    cadena aparece dentro de un comentario, de un texto escapado o de otro
    atributo; aqui un elemento es un elemento."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elementos: list[dict] = []
        self._abiertos: list[dict] = []

    def handle_starttag(self, tag, attrs):
        elemento = {"etiqueta": tag, "atributos": {k: v or "" for k, v in attrs},
                    "texto": []}
        self.elementos.append(elemento)
        if tag not in _VACIAS:
            self._abiertos.append(elemento)

    def handle_startendtag(self, tag, attrs):
        self.elementos.append({"etiqueta": tag, "atributos": {k: v or "" for k, v in attrs},
                               "texto": []})

    def handle_endtag(self, tag):
        for i in range(len(self._abiertos) - 1, -1, -1):
            if self._abiertos[i]["etiqueta"] == tag:
                del self._abiertos[i:]
                return

    def handle_data(self, data):
        for elemento in self._abiertos:
            elemento["texto"].append(data)


def _elementos(html: str, atributo: str, valor: str | None = None, *,
               etiqueta: str | None = None) -> list[dict]:
    """Los elementos de `html` que llevan `atributo` (con `valor`, si se da).

    Cada uno: `{"etiqueta", "atributos", "texto"}`; `texto` es su contenido
    visible, con los espacios normalizados."""
    lector = _Elementos()
    lector.feed(html)
    lector.close()
    return [
        {**e, "texto": " ".join("".join(e["texto"]).split())}
        for e in lector.elementos
        if atributo in e["atributos"]
        and (valor is None or e["atributos"][atributo] == valor)
        and (etiqueta is None or e["etiqueta"] == etiqueta)
    ]


def _opciones(html: str) -> list:
    bloque = re.search(r'data-role="selector-fuente".*?</select>', html, re.S)
    assert bloque, "no hay selector de fuente en la pantalla"
    return re.findall(r'<option value="([^"]+)"', bloque.group(0))


# ---------------------------------------------------------------------------
# El recorrido del operador, por partes
# ---------------------------------------------------------------------------

def _ingerir(operador, cola, monkeypatch) -> str:
    """Formulario real -> cola real -> worker real. Devuelve el `job_id`."""
    monkeypatch.setenv("S9K_INGEST_SOURCES_DIR", str(EJEMPLOS))
    pantalla = operador.get(SLOT_B.prefix)
    assert pantalla.status_code == 200, pantalla.status_code
    opciones = _opciones(pantalla.text)
    assert opciones, "no se ofrece ninguna fuente que elegir"
    envio = operador.post(
        "/panel/operations/ingestas",
        data={"fuente": opciones[0], "csrf_token": _csrf(operador)},
    )
    assert envio.status_code == 303, envio.text[:300]
    store = jobs_client._load_job_store()
    pendientes = store.list_jobs(status="pending", db_path=str(cola))
    assert len(pendientes) == 1, pendientes
    job_id = pendientes[0]["job_id"]

    from jobs import worker
    assert worker.run("worker-apply", once=True, limit=1, db_path=str(cola)) == 1
    final = store.get_job(job_id, db_path=str(cola))
    assert final["status"] == "complete", final.get("error_message")
    return job_id


def _propuestas(directorio: Path) -> list:
    """Las propuestas del almacén, leídas por el camino del producto."""
    from app.services.v3_review import load_proposals
    return load_proposals(directorio)


def _aplicable(propuestas: list, job_id: str):
    """La primera propuesta de la corrida que SÍ produce una operación.

    No vale cualquiera: el corpus de ejemplo deja dos `ABSTAIN` sin predicado,
    y aprobar una de ésas es legítimo y no escribe nada. Se elige por la misma
    condición que el sellado aplica, para que la prueba insignia mida el camino
    feliz y no un camino de exclusión disfrazado.
    """
    for propuesta in propuestas:
        if job_id not in (propuesta.get("package_runs") or ()):
            continue
        cuerpo = propuesta.get("proposal") or {}
        resolucion = propuesta.get("resolution") or {}
        if (
            cuerpo.get("predicate") not in (None, "", "UNKNOWN")
            and cuerpo.get("direction") not in (None, "", "UNKNOWN")
            and resolucion.get("subject") not in (None, "", "not_available")
            and resolucion.get("object") not in (None, "", "not_available")
        ):
            return propuesta
    return None


def _decidir(propuesta: dict, veredicto: str, *, reviewer: str = "apply_operador") -> str:
    """Una decisión humana por la MISMA autoridad que usa `/panel/review`."""
    from app.services.v3_review import ReviewService

    registro = ReviewService().record(
        proposal_id=propuesta["proposal_id"],
        workspace=propuesta["workspace"],
        reviewer=reviewer,
        human_decision=veredicto,
        request_id=f"req-{uuid.uuid4().hex[:12]}",
        rationale="prueba de apply desde la UI",
    )
    return registro["decision_id"] if isinstance(registro, dict) else ""


def _panel(operador, job_id: str, aviso: str | None = None):
    consulta = f"?solicitado={job_id}" + (f"&aviso={aviso}" if aviso else "")
    r = operador.get(f"{SLOT_B.prefix}{consulta}")
    assert r.status_code == 200, r.status_code
    return r.text


def _bloque_plan(html: str) -> dict:
    """Lo que el PRODUCTO pinta del plan, enumerado. No hay navegador aquí.

    El contrato de navegador no corre en esta máquina (sin Chromium), así que
    la afirmación «la pantalla ofrece/no ofrece la acción» se hace enumerando
    el marcado que el producto genera. Es una comprobación distinta de la del
    navegador y se declara como tal; lo que no es, es un `skipped` que se lee
    como verde.
    """
    seccion = re.search(r'<section[^>]*data-role="plan-revisado".*?</section>', html, re.S)
    if not seccion:
        return {}
    texto = seccion.group(0)
    atributos = dict(re.findall(r'data-plan-([a-z-]+)="([^"]*)"', texto))
    return {
        "atributos": atributos,
        "form_sellado": 'data-role="form-sellado"' in texto,
        "form_aplicacion": 'data-role="form-aplicacion"' in texto,
        "desenlace": re.findall(r'data-plan-desenlace="([^"]*)"', texto),
        "bloqueado": re.findall(r'data-plan-bloqueado="([^"]*)"', texto),
        "texto": texto,
    }


#: EL ACUSE QUE PRODUCE EL CORPUS DE ESTE ARNES, medido y determinista.
#:
#: Los casos que usan esta constante no vienen a medir la proyeccion --miden
#: supersesion, cadena de auditoria, CSRF, permisos o procedencia-- pero eso no
#: es motivo para aflojar su asercion: todos aprueban una propuesta del corpus
#: de ejemplo que NO puede proyectar (o es un hecho negado, o su sujeto es un
#: `entity:new:` que el grafo no tiene), asi que el sellado deja siempre alguna
#: relacion fuera y el acuse es siempre el mismo.
#:
#: MEDIDO sobre los 21 sitios de llamada, CON grafo real: los 21 dan
#: `PLAN_SEALED_SIN_PROYECCION` y ninguno da otra cosa. Por eso se afirma el
#: valor EXACTO en vez de "uno de los dos acuses de exito": una comprobacion
#: laxa aqui seria regalar cobertura, y el dia que uno de estos escenarios
#: empezara a sellar limpio nadie se enteraria.
#:
#: OJO AL MEDIRLO: sin `S9K_WRITER_NEO4J_REAL=1` solo fallan 11 de los 21,
#: porque los otros 9 son `neo4j_real` y se OMITEN. Medirlo sin la variable
#: puesta da 11 y hace pensar que sobran 10 sitios. No sobran.
SELLADO_DEL_ARNES = "PLAN_SEALED_SIN_PROYECCION"

#: RC2-05 (N5). EL ACUSE EXACTO DE CADA CASO, DERIVADO DE LOS DATOS Y NO DEL
#: SELLADO. Cada caso del arnes aprueba la misma propuesta de un corpus fijo,
#: asi que su acuse es determinista; en vez de aceptar «uno de los dos»
#: (relajamiento que dejaba pasar un acuse equivocado) se calcula el esperado
#: leyendo la PROPUESTA aprobada y las altas del sobre, sin llamar al codigo de
#: sellado. Reglas (las del producto, enunciadas aparte):
#:   * hecho negado: el grafo no aprende lo que el texto niega; no es una
#:     relacion perdida -> sin omision;
#:   * un extremo es «nuevo» si es un alta declarada Y aprobada; el resto
#:     necesita ancla observada;
#:   * sin ancla y declarada como alta -> `PROJECTION_ALTA_NOT_IN_PLAN`; sin
#:     ancla y no declarada -> `PROJECTION_NO_ANCHOR`; ancla pendiente ->
#:     `PROJECTION_ENTITY_NOT_IN_GRAPH`; ancla no observada ->
#:     `PROJECTION_ANCHOR_NOT_OBSERVED`.
_PROPUESTA_DEL_ARNES: dict = {}


def _omisiones_esperadas(propuesta: dict, job_id: str, altas_aprobadas=()) -> list:
    cuerpo = propuesta.get("proposal") or {}
    if cuerpo.get("negated"):
        return []
    resolucion = propuesta.get("resolution") or {}
    bloque = (propuesta.get("plan_context_by_run") or {}).get(job_id) or {}
    declaradas = bloque.get("entity_altas") or {}
    anclas = bloque.get("entity_anchors") or {}
    extremos = [resolucion.get("subject") or cuerpo.get("subject"),
                resolucion.get("object") or cuerpo.get("object")]
    nuevos = [e for e in extremos if e in altas_aprobadas and e in declaradas]
    existentes = [e for e in extremos if e not in nuevos]
    sin_ancla = [e for e in existentes if anclas.get(e) is None]
    if sin_ancla:
        return ["PROJECTION_ALTA_NOT_IN_PLAN"
                if any(e in declaradas for e in sin_ancla) else "PROJECTION_NO_ANCHOR"]
    if any(anclas[e].get("pending_creation") for e in existentes):
        return ["PROJECTION_ENTITY_NOT_IN_GRAPH"]
    if not all(anclas[e].get("observed") for e in existentes):
        return ["PROJECTION_ANCHOR_NOT_OBSERVED"]
    return []


def _sellado_esperado(propuesta: dict, job_id: str, altas_aprobadas=()) -> str:
    codigos = _omisiones_esperadas(propuesta, job_id, altas_aprobadas)
    if not codigos:
        return "PLAN_SEALED"
    if set(codigos) == {"PROJECTION_ALTA_NOT_IN_PLAN"}:
        return "PLAN_SEALED_SIN_PROYECCION_ALTA"
    return SELLADO_DEL_ARNES


def _aplicado_esperado(propuesta: dict, job_id: str, altas_aprobadas=()) -> str:
    if _omisiones_esperadas(propuesta, job_id, altas_aprobadas):
        return "PLAN_APPLIED_SIN_PROYECCION"
    return "PLAN_APPLIED"


def _sellado_del_arnes(job_id: str) -> str:
    return _sellado_esperado(_PROPUESTA_DEL_ARNES[job_id], job_id)


def _aplicado_del_arnes(job_id: str) -> str:
    return _aplicado_esperado(_PROPUESTA_DEL_ARNES[job_id], job_id)


def _sellar(operador, job_id: str):
    return operador.post(
        "/panel/operations/planes",
        data={"trabajo": job_id, "csrf_token": _csrf(operador)},
    )


def _aplicar(operador, job_id: str):
    return operador.post(
        "/panel/operations/aplicaciones",
        data={"trabajo": job_id, "csrf_token": _csrf(operador)},
    )


def _aviso_de(respuesta) -> str:
    assert respuesta.status_code == 303, respuesta.text[:300]
    destino = respuesta.headers["location"]
    m = re.search(r"aviso=([A-Z_]+)", destino)
    return m.group(1) if m else ""


def _filas_de_plan(base: Path) -> list:
    """El almacén POR DENTRO. Se mira para afirmar ausencia de escritura."""
    if not base.exists():
        return []
    conexion = sqlite3.connect(f"file:{base}?mode=ro", uri=True)
    conexion.row_factory = sqlite3.Row
    try:
        filas = conexion.execute(
            "SELECT * FROM sealed_plans ORDER BY revision"
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conexion.close()
    return [dict(f) for f in filas]


def _aprobar_una(operador, cola, almacenes, monkeypatch):
    job_id = _ingerir(operador, cola, monkeypatch)
    propuesta = _aplicable(_propuestas(almacenes["propuestas"]), job_id)
    assert propuesta is not None, (
        "el corpus del arnés ya no produce ninguna propuesta aplicable"
    )
    _decidir(propuesta, "APPROVE")
    _PROPUESTA_DEL_ARNES[job_id] = propuesta
    return job_id, propuesta


# ===========================================================================
# 0. La frontera que NO se mueve: `/panel/review` sigue siendo solo lectura
# ===========================================================================

def test_panel_review_sigue_sin_una_sola_escritura(real_app):
    """El apply vive en Operaciones, y por eso el hueco C no cambia.

    `chassis_review.py` declara una FRONTERA DURA («aquí no hay ningún método
    que no sea GET») y se verifica por enumeración. Colgar allí el POST del
    apply habría sido cambiar el contrato de un fichero que ya es de `main`.
    Se comprueba que NO se ha hecho, en vez de prometerlo en prosa.
    """
    from app.chassis import capabilities_for_slot, undeclared_writes

    for clave in ("C", "F", "G"):
        slot = next(x for x in FEATURE_SLOTS if x.key == clave)
        assert capabilities_for_slot(clave) == ()
        assert undeclared_writes(real_app, slot) == []


def test_el_apply_esta_declarado_y_montado_bajo_operaciones(real_app):
    """Lo declarado está montado, y lo montado está declarado. Los dos lados."""
    from app.chassis import (
        capabilities_for_slot, iter_mounted_routes, route_in_prefix,
        route_path, write_methods,
    )

    declaradas = {
        (c.path, tuple(sorted(c.methods))) for c in capabilities_for_slot("B")
    }
    # Se recorre LA APP con el censo aplanado, no `app.routes` a pelo: las
    # rutas del chasis cuelgan de routers montados y una enumeración plana no
    # las ve (medido: `app.routes` devolvía el conjunto vacío y la prueba se
    # habría puesto verde por no encontrar nada).
    montadas = {
        (route_path(r), tuple(sorted(write_methods(r))))
        for r in iter_mounted_routes(real_app)
        if write_methods(r) and route_in_prefix(r, SLOT_B.prefix)
    }
    assert montadas == declaradas
    assert ("/panel/operations/planes", ("POST",)) in declaradas
    assert ("/panel/operations/aplicaciones", ("POST",)) in declaradas


# ===========================================================================
# 1. SIN APROBAR: la acción no se habilita, no se finge y NO ESCRIBE NADA
# ===========================================================================

def test_sin_aprobar_no_hay_accion_y_cero_escritura(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """Requisito 8, medido en los TRES sitios donde podría incumplirse."""
    job_id = _ingerir(operador, cola, monkeypatch)
    propuestas = _propuestas(almacenes["propuestas"])
    assert propuestas, "la fuente del arnés ya no produce propuestas revisables"

    bloque = _bloque_plan(_panel(operador, job_id))
    assert bloque, "la pantalla no dice nada de lo aprobado"
    assert bloque["atributos"]["estado"] == "sin_plan"
    assert bloque["atributos"]["aprobadas"] == "0"
    # 1. La pantalla NO ofrece ninguno de los dos botones.
    assert not bloque["form_sellado"], "se ofrece preparar sin nada aprobado"
    assert not bloque["form_aplicacion"]

    # 2. El POST directo tampoco funciona: la pantalla no es la guarda.
    assert _aviso_de(_sellar(operador, job_id)) == "NO_APPROVED_PROPOSALS"
    assert _aviso_de(_aplicar(operador, job_id)) == "PLAN_NOT_SEALED"

    # 3. CERO ESCRITURA: no hay ni una fila de plan.
    assert _filas_de_plan(almacenes["base"]) == []


def test_rechazar_no_habilita_la_accion(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """Rechazar es decidir. Decidir no es aprobar, y no abre ninguna puerta."""
    job_id = _ingerir(operador, cola, monkeypatch)
    propuesta = _aplicable(_propuestas(almacenes["propuestas"]), job_id)
    assert propuesta is not None
    _decidir(propuesta, "REJECT")

    bloque = _bloque_plan(_panel(operador, job_id))
    assert bloque["atributos"]["aprobadas"] == "0"
    assert not bloque["form_sellado"]
    assert _aviso_de(_sellar(operador, job_id)) == "NO_APPROVED_PROPOSALS"
    assert _filas_de_plan(almacenes["base"]) == []


# ===========================================================================
# 2. AUTORIZACIÓN y CSRF: por separado, y cada uno cae SOLO
# ===========================================================================
#
# En el Corte 1 una prueba de rol pasaba aunque se degradara la guarda PORQUE
# al `reviewer` lo paraba el CSRF. Por eso el caso de rol lleva un token CSRF
# VÁLIDO y el de CSRF lo lanza un ADMIN legítimo: cada uno sólo puede ponerse
# verde por su propia razón.

@pytest.fixture
def corrida_visible_para_todos(monkeypatch):
    """El workspace de la corrida ES el ámbito por defecto del despliegue.

    SIN ESTO, EL CONTROL DE ROL NO PUEDE MORDER, y está medido: el ámbito por
    defecto es `leyenda` y la corrida del arnés es de `ws-cofradia`, así que a
    un revisor lo tapaba `scoped_job` —NO el rol— y el handler contestaba
    `SOURCE_UNKNOWN` antes de llegar a ninguna guarda. La aserción de efecto
    («no se selló nada») era entonces incapaz de ponerse roja con la guarda
    degradada: verde por la razón equivocada.

    Alineando el ámbito, lo ÚNICO que puede parar al revisor es su rol.
    """
    from app.config import get_settings

    monkeypatch.setenv("S9K_DEFAULT_WORKSPACE", "ws-cofradia")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_el_revisor_ve_la_corrida_pero_no_puede_sellarla(
    real_app, paneles_on, cola, operador, revisor, almacenes,
    corrida_visible_para_todos, monkeypatch
):
    """ROJO POR AUTORIZACIÓN, y por nada más.

    EL CASO ESTÁ MONTADO PARA QUE PUEDA FALLAR. Tres cosas, las tres medidas:

    * el revisor manda un CSRF **válido para su sesión**, así que lo que le
      pare no puede ser el CSRF. En el Corte 1 una prueba de rol pasaba aunque
      se degradara la guarda precisamente porque al `reviewer` lo paraba el
      CSRF;
    * hay algo REAL que sellar: una propuesta ya aprobada por el admin;
    * y el revisor VE la corrida — se comprueba aquí mismo, antes de nada. Sin
      esa comprobación el caso quedaba verde porque `scoped_job` lo tapaba
      antes de llegar al rol.
    """
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _filas_de_plan(almacenes["base"]) == []

    # CALIBRACIÓN DEL PROPIO CASO: la corrida es visible para el revisor. Si no
    # lo fuera, lo que sigue no probaría nada sobre el rol.
    from app import jobs_client
    from app.authz.context import build_viewer_context
    from app.authz.scope import VisibilityScope
    ambito = VisibilityScope(build_viewer_context(
        role="reviewer", auth_enabled=True, default_workspace="ws-cofradia"))
    assert jobs_client.scoped_job(ambito, job_id) is not None, (
        "la corrida no es visible para un revisor: lo que lo pare no sería el rol"
    )

    token = _csrf(revisor)
    assert token, "el revisor no tiene sesión: el caso no probaría el rol"
    respuesta = revisor.post("/panel/operations/planes",
                             data={"trabajo": job_id, "csrf_token": token})

    # EL EFECTO PRIMERO, porque es la afirmación que importa y la que tiene que
    # poder ponerse roja. Con la guarda degradada el revisor SELLA de verdad:
    # medido, la fila aparece y esta línea cae antes que ninguna otra.
    assert _filas_de_plan(almacenes["base"]) == [], "un revisor selló un plan"
    assert respuesta.status_code in (302, 303, 403, 404), respuesta.status_code
    destino = respuesta.headers.get("location", "")
    assert "aviso=" not in destino, (
        f"la acción se ATENDIÓ para un revisor ({destino}): la guarda de rol no mordió"
    )


def test_el_revisor_ve_la_corrida_pero_no_puede_aplicarla(
    real_app, paneles_on, cola, operador, revisor, almacenes,
    corrida_visible_para_todos, monkeypatch
):
    """El mismo control sobre la acción que SÍ escribe en el grafo.

    La escritura se declara HABILITADA a propósito (y el grafo se deja fuera de
    alcance). Sin habilitarla, al revisor lo paraba `APPLY_NOT_ENABLED` --otra
    vez algo que no es el rol-- y la aserción de efecto no podía ponerse roja.
    Con ella habilitada, un revisor que pasara la guarda MOVERÍA el plan: el
    apply se intenta, no alcanza el grafo y la fila queda invalidada. Eso es lo
    que aquí se comprueba que NO ocurre.
    """
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    # LA PRECONDICIÓN DEL CASO, ASEVERADA. Sin esto el gatillo volvería a ser
    # implícito: bastaría que el arnés empezara a aprobar un alta para que el
    # caso midiera otra cosa creyendo medir ésta.
    assert _altas_aprobadas_en(almacenes["base"]) == [], (
        "este caso mide el recorrido SIN alta aprobada y el arnés ha aprobado "
        "alguna: lo que sigue ya no mide lo que el docstring dice"
    )
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    assert _filas_de_plan(almacenes["base"])[0]["state"] == "sealed"

    from app.config import get_settings
    monkeypatch.setenv("S9K_ALLOW_REAL_INGEST", "1")
    monkeypatch.setenv("S9K_WRITER_WORKSPACE", "ws-cofradia")
    monkeypatch.setenv("S9K_NEO4J_URI", "bolt://127.0.0.1:1")
    monkeypatch.setenv("S9K_NEO4J_PASSWORD", "no-importa")
    get_settings.cache_clear()

    token = _csrf(revisor)
    respuesta = revisor.post("/panel/operations/aplicaciones",
                             data={"trabajo": job_id, "csrf_token": token})

    # EL EFECTO PRIMERO, por la misma razón.
    assert _filas_de_plan(almacenes["base"])[0]["state"] == "sealed", (
        "un revisor movió el estado del plan"
    )
    assert respuesta.status_code in (302, 303, 403, 404), respuesta.status_code
    assert "aviso=" not in respuesta.headers.get("location", "")


def test_un_csrf_invalido_para_el_sellado_aunque_el_rol_sea_admin(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """ROJO POR CSRF, y por nada más: quien lo manda es un admin legítimo.

    Y hay algo real que sellar, para que quitar la comprobación de CSRF
    produzca un efecto observable en vez de un `SOURCE_UNKNOWN` inocuo.
    """
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    respuesta = operador.post("/panel/operations/planes",
                              data={"trabajo": job_id,
                                    "csrf_token": "token-falsificado"})
    assert respuesta.status_code == 403, respuesta.status_code
    assert _filas_de_plan(almacenes["base"]) == [], "se selló sin CSRF válido"


def test_un_csrf_invalido_para_la_aplicacion_aunque_el_rol_sea_admin(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """El mismo control sobre la acción que escribe en el grafo."""
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    respuesta = operador.post("/panel/operations/aplicaciones",
                              data={"trabajo": job_id,
                                    "csrf_token": "token-falsificado"})
    assert respuesta.status_code == 403, respuesta.status_code
    assert _filas_de_plan(almacenes["base"])[0]["state"] == "sealed", (
        "se aplicó sin CSRF válido"
    )


def test_una_corrida_de_otro_no_se_puede_sellar(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """El `workspace` sale del TRABAJO, no del formulario.

    Aceptarlo de la petición permitiría dirigir la escritura a otro ámbito
    escribiendo un id en un campo oculto.
    """
    _ingerir(operador, cola, monkeypatch)
    assert _aviso_de(_sellar(operador, "job-que-no-existe")) == "SOURCE_UNKNOWN"
    assert _filas_de_plan(almacenes["base"]) == []


# ===========================================================================
# 3. SELLADO: el snapshot existe, es inmutable y no lo genera el pipeline
# ===========================================================================

def test_sellar_deja_un_snapshot_vigente_y_la_pantalla_lo_dice(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """El artefacto que faltaba, ahora persistido y ligado a la corrida."""
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)

    bloque = _bloque_plan(_panel(operador, job_id))
    assert bloque["atributos"]["aprobadas"] == "1"
    assert bloque["form_sellado"], "con algo aprobado hay que ofrecer prepararlo"
    assert not bloque["form_aplicacion"], "no se ofrece aplicar sin plan sellado"

    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)

    filas = _filas_de_plan(almacenes["base"])
    assert len(filas) == 1, filas
    fila = filas[0]
    assert fila["state"] == "sealed"
    assert fila["job_id"] == job_id
    assert fila["revision"] == 1
    documento = json.loads(fila["plan_json"])
    assert documento["mutation_operations"], "un plan sellado sin operaciones"
    assert all(op["operation_type"] == "CREATE_ASSERTION"
               for op in documento["mutation_operations"])
    assert documento["local_approval"]["approved"] is True
    # El hash guardado ES el del documento guardado. Si no, el gate del writer
    # confirmaría un plan y se aplicaría otro.
    assert fila["plan_hash"] == documento["plan_hash"]["value"]


def test_el_sellado_no_reejecuta_el_pipeline(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """Sellar es leer lo persistido. Si corriera el pipeline, esto se ve.

    Se vigila el ÚNICO núcleo de ingesta del producto (`run_ingest`, el mismo
    símbolo que usan el CLI y el handler de la cola): si sellar lo invocara,
    el contador subiría. Es una observación del efecto, no una lectura del
    código.
    """
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)

    from knowledge_v3.pipeline import ingest_cli

    llamadas = []
    original = ingest_cli.run_ingest
    monkeypatch.setattr(
        ingest_cli, "run_ingest",
        lambda *a, **k: (llamadas.append(1), original(*a, **k))[1],
    )
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    assert llamadas == [], "sellar reejecutó el pipeline"


def test_sellar_dos_veces_no_deja_dos_planes_vigentes(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """El invariante lo impone la BASE, no una comprobación en Python.

    `idx_sealed_plan_vigente` es un índice ÚNICO PARCIAL sobre
    (workspace, job_id) WHERE state='sealed'.
    """
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)

    filas = _filas_de_plan(almacenes["base"])
    assert len(filas) == 2, filas
    vigentes = [f for f in filas if f["state"] == "sealed"]
    assert len(vigentes) == 1, vigentes
    assert vigentes[0]["revision"] == 2
    assert filas[0]["state"] == "superseded"


# ===========================================================================
# 4. SUPERSESIÓN: cambiar una decisión invalida el plan, NO lo modifica
# ===========================================================================

def test_cambiar_una_decision_tras_sellar_supersede_el_plan_v1(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """La propiedad central del contrato del operador, medida.

    Dos afirmaciones, no una: el plan pasa a `superseded` Y su contenido
    canónico sigue siendo BYTE A BYTE el mismo. Un plan que se «actualizara»
    al cambiar una decisión dejaría de ser el snapshot de nada.
    """
    job_id, propuesta = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    antes = _filas_de_plan(almacenes["base"])[0]
    assert antes["state"] == "sealed"

    # El operador se lo repiensa: deshace su decisión.
    from app.services.v3_review import ReviewService
    ReviewService().undo_last(
        workspace=propuesta["workspace"],
        reviewer="apply_operador",
        request_id=f"req-undo-{uuid.uuid4().hex[:8]}",
    )

    despues = _filas_de_plan(almacenes["base"])[0]
    assert despues["state"] == "superseded", "el plan v1 siguió vigente"
    assert despues["plan_json"] == antes["plan_json"], (
        "el plan sellado se MODIFICÓ; sólo puede invalidarse"
    )
    assert despues["plan_hash"] == antes["plan_hash"]

    # Y aplicar ya no es posible: exige una revisión nueva.
    assert _aviso_de(_aplicar(operador, job_id)) == "PLAN_SUPERSEDED"
    bloque = _bloque_plan(_panel(operador, job_id))
    assert bloque["atributos"]["estado"] == "superseded"
    assert not bloque["form_aplicacion"]


# ===========================================================================
# 5. Sin escritura habilitada: se dice, y no es culpa del operador
# ===========================================================================

def test_sin_declaracion_de_escritura_no_se_ofrece_ni_se_aplica(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """503 conceptual: la dependencia no está y se dice con su código."""
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)

    monkeypatch.delenv("S9K_ALLOW_REAL_INGEST", raising=False)
    bloque = _bloque_plan(_panel(operador, job_id))
    assert bloque["atributos"]["habilitado"] == "false"
    assert not bloque["form_aplicacion"], "se ofrece un botón que no puede funcionar"
    assert bloque["bloqueado"] == ["no-habilitado"]

    assert _aviso_de(_aplicar(operador, job_id)) == "APPLY_NOT_ENABLED"
    # El plan NO se toca: no se ha intentado nada.
    assert _filas_de_plan(almacenes["base"])[0]["state"] == "sealed"


# ===========================================================================
# 6. Nada técnico llega al operador
# ===========================================================================

def test_la_pantalla_no_publica_conocimiento_interno(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """Requisito 10, comprobado sobre el HTML REAL que se sirve.

    Se buscan las cadenas concretas que el servidor conoce y el operador no:
    la identidad interna del plan, el ancla de estado, el `workspace` del
    writer y la ruta del almacén. Repositorio público: una ruta en pantalla es
    una ruta publicada.
    """
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)

    fila = _filas_de_plan(almacenes["base"])[0]
    documento = json.loads(fila["plan_json"])
    html = _panel(operador, job_id)

    prohibidas = {
        "plan_id": fila["plan_id"],
        "plan_hash": fila["plan_hash"],
        "snapshot_id": documento["snapshot_id"],
        "source_asset_id": documento["source_asset_id"],
        "ruta del almacén": str(almacenes["propuestas"]),
        "ruta de la base": str(almacenes["base"]),
    }
    filtradas = {k: v for k, v in prohibidas.items() if v and v in html}
    assert not filtradas, f"la pantalla publica material interno: {filtradas}"
    for palabra in ("Traceback", "sqlite3", "neo4j://", "bolt://"):
        assert palabra not in html, f"la pantalla publica «{palabra}»"


# ===========================================================================
# 7. EL GRAFO DE VERDAD. Contenedor propio, prefijo propio, limpieza una a una
# ===========================================================================

def _docker(*args, **kwargs):
    return subprocess.run(["docker", *args], capture_output=True, text=True, **kwargs)


def _puerto_libre() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def grafo_real():
    """Un Neo4j EFÍMERO Y PROPIO. Se borra por NOMBRE, nunca con `prune`.

    Un `docker prune` global se llevaría por delante material de otro carril
    que esté corriendo a la vez en esta misma máquina. Aquí se arranca un
    contenedor con prefijo propio y se retira ese, uno.
    """
    if not WRITER_REAL:
        # ESTE `skip` SI SE QUEDA, y es el unico. No es un fallo tapado: es la
        # declaracion explicita de que este despliegue no ha pedido grafo. Los
        # dos de abajo eran otra cosa --infraestructura que falla-- y ya no lo
        # son.
        pytest.skip("sin S9K_WRITER_NEO4J_REAL=1")
    import time

    import neo4j

    imagen = os.environ.get("S9K_WRITER_NEO4J_IMAGE", "neo4j:5.26-community")
    nombre = f"{PREFIJO_CONTENEDOR}-{uuid.uuid4().hex[:10]}"
    puerto = _puerto_libre()
    clave = "s9k-apply-ui-" + uuid.uuid4().hex[:12]
    arranque = _docker(
        "run", "--rm", "--detach", "--name", nombre,
        "--publish", f"127.0.0.1:{puerto}:7687",
        "--env", f"NEO4J_AUTH=neo4j/{clave}",
        "--env", "NEO4J_server_memory_heap_max__size=512m",
        imagen,
    )
    if arranque.returncode != 0:
        # ASSERT, NO SKIP. Un `skip` aqui convierte "Docker no arranco" en
        # verde, y lo unico que hoy lo impide es el guarda anti-skip del paso
        # de CI --una defensa que vive fuera de este fichero y que no protege a
        # quien corra esto a mano--. El modulo de la credencial de solo lectura
        # ya usa este patron; aqui se unifica.
        raise AssertionError(
            "no se pudo arrancar Neo4j y sin el la materializacion NO se "
            f"comprueba; eso no puede pasar como verde: {arranque.stderr[:200]}"
        )
    uri = f"bolt://127.0.0.1:{puerto}"
    driver = None
    try:
        limite = time.time() + 180
        ultimo = None
        while time.time() < limite:
            try:
                driver = neo4j.GraphDatabase.driver(uri, auth=("neo4j", clave))
                driver.verify_connectivity()
                break
            except Exception as exc:  # noqa: BLE001
                ultimo = exc
                if driver is not None:
                    driver.close()
                    driver = None
                time.sleep(2)
        if driver is None:
            raise AssertionError(
                f"Neo4j no llego a estar listo: {ultimo}. Un `skip` aqui seria "
                "un verde sin haber escrito ni leido nada."
            )
        import sys
        raiz = str(REPO / "data-engine" / "app")
        if raiz not in sys.path:
            sys.path.insert(0, raiz)
        from knowledge_v3.writer.schema import bootstrap_writer_schema
        bootstrap_writer_schema(driver)
        yield {"driver": driver, "uri": uri, "user": "neo4j", "password": clave}
    finally:
        if driver is not None:
            driver.close()
        _docker("rm", "-f", nombre)


@pytest.fixture
def grafo(grafo_real, monkeypatch, tmp_path):
    """Grafo LIMPIO por caso, y el visor apuntando a él con permiso declarado."""
    from app.config import get_settings

    with grafo_real["driver"].session() as sesion:
        sesion.run("MATCH (n) DETACH DELETE n")
    monkeypatch.setenv("S9K_NEO4J_URI", grafo_real["uri"])
    monkeypatch.setenv("S9K_NEO4J_USER", grafo_real["user"])
    monkeypatch.setenv("S9K_NEO4J_PASSWORD", grafo_real["password"])
    # LA CREDENCIAL DEL WORKER, POR SU CAMINO DE PRODUCCIÓN (Corte 5).
    #
    # El visor admite la contraseña en una variable; `knowledge_v3.driver_neo4j`
    # --el único módulo del motor que abre conexiones-- NO: exige el camino de
    # un fichero privado. Escribirlo aquí no es un apaño de la prueba: es lo
    # que hace que el worker de estos casos se conecte por el mismo sitio y con
    # las mismas reglas que en el despliegue, permisos `0600` incluidos. Si se
    # relajaran, el handler fallaría con `GRAPH_CREDENTIAL_UNUSABLE` y este
    # módulo se enteraría.
    fichero = tmp_path / "neo4j-password"
    fichero.write_text(grafo_real["password"], encoding="utf-8")
    fichero.chmod(0o600)
    monkeypatch.setenv("S9K_NEO4J_PASSWORD_FILE", str(fichero))
    monkeypatch.setenv("S9K_ALLOW_REAL_INGEST", "1")
    monkeypatch.setenv("S9K_WRITER_WORKSPACE", "ws-cofradia")
    get_settings.cache_clear()
    yield grafo_real["driver"]
    with grafo_real["driver"].session() as sesion:
        sesion.run("MATCH (n) DETACH DELETE n")
    get_settings.cache_clear()


def _afirmaciones(driver, workspace: str) -> list:
    """Las afirmaciones del grafo, por IDENTIDAD DURABLE.

    Una consulta por cosa contada y comparación por `assertion_id`, nunca por
    `elementId`: el `elementId` se regenera al restaurar un dump y no
    identifica nada durable.
    """
    with driver.session() as sesion:
        filas = sesion.run(
            "MATCH (a:V3Assertion {workspace: $ws}) "
            "RETURN a.assertion_id AS id, a.predicate AS predicate, "
            "       a.subject_entity_id AS sujeto, a.object_entity_id AS objeto "
            "ORDER BY a.assertion_id",
            ws=workspace,
        ).data()
    return filas


# ---------------------------------------------------------------------------
# LA PRUEBA INSIGNIA
# ---------------------------------------------------------------------------

@neo4j_real
def test_de_la_fuente_al_conocimiento_materializado_desde_la_ui(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """fuente -> ingest -> REVIEW -> aprobar -> botón -> apply REAL -> grafo.

    Todo el recorrido por el panel. Lo que se afirma al final no es «hay algo
    escrito» sino que el `assertion_id` que está en Neo4j es EXACTAMENTE el que
    el plan sellado declaró: identidad durable contra identidad durable.
    """
    workspace = "ws-cofradia"
    assert _afirmaciones(grafo, workspace) == [], "el grafo tiene que empezar vacío"

    job_id, propuesta = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)

    fila = _filas_de_plan(almacenes["base"])[0]
    documento = json.loads(fila["plan_json"])
    esperadas = sorted(op["assertion_id"] for op in documento["mutation_operations"])
    assert esperadas, "el plan sellado no declara ninguna afirmación"

    # La pantalla OFRECE la acción, y es la pantalla la que la ejerce.
    bloque = _bloque_plan(_panel(operador, job_id))
    assert bloque["atributos"]["habilitado"] == "true"
    assert bloque["form_aplicacion"], "no se ofrece el botón de aplicar"

    assert _aviso_de(_aplicar(operador, job_id)) == _aplicado_del_arnes(job_id)

    # MATERIALIZADO, y comprobado por identidad durable.
    escritas = _afirmaciones(grafo, workspace)
    assert sorted(f["id"] for f in escritas) == esperadas, escritas
    for f in escritas:
        assert f["predicate"], "una afirmación sin predicado no es conocimiento"
        assert f["sujeto"] and f["objeto"]

    # Y el estado durable lo dice: aplicado, con su `apply_id`.
    despues = _filas_de_plan(almacenes["base"])[0]
    assert despues["state"] == "applied"
    assert despues["apply_id"], "un apply sin identidad durable no es auditable"
    assert despues["plan_json"] == fila["plan_json"], (
        "el plan aplicado se modificó: tiene que quedar inmutable"
    )

    # La pantalla cuenta el desenlace y ya no ofrece repetirlo.
    final = _bloque_plan(_panel(operador, job_id))
    assert final["atributos"]["estado"] == "applied"
    assert not final["form_aplicacion"]
    assert "applied" in final["desenlace"]


@neo4j_real
def test_aplicar_dos_veces_no_duplica_conocimiento(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """Doble clic: CERO duplicación semántica, y comportamiento EXPLÍCITO.

    No basta con que el segundo intento «no rompa»: tiene que decir qué pasó.
    """
    workspace = "ws-cofradia"
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    assert _aviso_de(_aplicar(operador, job_id)) == _aplicado_del_arnes(job_id)

    primera = _afirmaciones(grafo, workspace)
    assert primera, "el primer apply no escribió nada: el caso no mide nada"

    # Segundo clic, exactamente igual que el primero.
    assert _aviso_de(_aplicar(operador, job_id)) == "PLAN_ALREADY_APPLIED"

    segunda = _afirmaciones(grafo, workspace)
    assert segunda == primera, "el segundo apply duplicó conocimiento"
    assert len(_filas_de_plan(almacenes["base"])) == 1


def _censo_del_grafo(driver) -> list:
    """Todo el grafo por CONTENIDO (etiquetas + propiedades), sin `elementId`."""
    with driver.session() as sesion:
        nodos = sesion.run(
            "MATCH (n) RETURN labels(n) AS l, properties(n) AS p").data()
        aristas = sesion.run(
            "MATCH (a)-[r]->(b) RETURN type(r) AS t, properties(r) AS p, "
            "properties(a) AS pa, properties(b) AS pb").data()
    return sorted(json.dumps(x, sort_keys=True, default=str) for x in nodos + aristas)


@neo4j_real
def test_deshacer_desde_la_web_devuelve_el_grafo_a_antes_del_apply(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """G-1 (H-14) de punta a punta: aplicar por la web, DESHACER por la web.

    El grafo vuelve EXACTAMENTE al censo de antes del apply (contenido, no
    recuentos); el plan queda `rolled_back`; la cadena de auditoria tiene la
    toma, las dos lineas del writer (intento y desenlace) y el cierre, y sigue
    verificando. Y lo deshecho se puede volver a preparar y anadir.
    """
    workspace = "ws-cofradia"
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    antes = _censo_del_grafo(grafo)
    assert _aviso_de(_aplicar(operador, job_id)) == _aplicado_del_arnes(job_id)
    escritas = _afirmaciones(grafo, workspace)
    assert escritas, "el apply no escribio nada: el caso no mide nada"
    fila = _fila_de_plan(almacenes["base"])
    assert fila["state"] == "applied" and fila["apply_id"]
    assert json.loads(fila["rollback_json"]), "el apply no guardo como deshacerlo"

    # LA CONFIRMACION dice que se quitaria, y no toca nada.
    confirmacion = operador.get(f"/panel/operations/deshacer?apply={fila['apply_id']}")
    assert confirmacion.status_code == 200, confirmacion.text[:300]
    m = re.search(r"data-total-hechos>(\d+)<", confirmacion.text)
    assert m and int(m.group(1)) == len(escritas), confirmacion.text[-2000:]
    assert _elementos(confirmacion.text, "data-role", "form-deshacer", etiqueta="form")
    assert _afirmaciones(grafo, workspace) == escritas

    r = operador.post("/panel/operations/deshacer", data={
        "apply": fila["apply_id"], "confirmo": "si", "csrf_token": _csrf(operador)})
    assert _aviso_de(r) == "PLAN_ROLLED_BACK", r.headers.get("location")

    assert _afirmaciones(grafo, workspace) == [], "quedan afirmaciones tras deshacer"
    despues = _censo_del_grafo(grafo)
    assert despues == antes, {
        "de_mas": [x for x in despues if x not in antes][:5],
        "de_menos": [x for x in antes if x not in despues][:5],
    }
    final = _fila_de_plan(almacenes["base"])
    assert final["state"] == "rolled_back"
    acta = json.loads(final["rollback_outcome_json"])
    assert acta["outcome"] == "ROLLED_BACK" and acta["hechos"]["deleted_nodes"] > 0

    # LA AUDITORIA COMPLETA, en la cadena del almacen, y la cadena verifica.
    conexion = sqlite3.connect(f"file:{almacenes['base']}?mode=ro", uri=True)
    try:
        eventos = [(t, json.loads(e)) for t, e in conexion.execute(
            "SELECT event_type, event_json FROM decision_audit ORDER BY audit_seq")]
    finally:
        conexion.close()
    tipos = [t for t, _ in eventos]
    cola_de_eventos = tipos[tipos.index("REVIEW_PLAN_ROLLBACK_CLAIMED"):]
    assert cola_de_eventos == [
        "REVIEW_PLAN_ROLLBACK_CLAIMED", "WRITER_ROLLBACK", "WRITER_ROLLBACK",
        "REVIEW_PLAN_ROLLED_BACK",
    ], tipos
    writer = [e for t, e in eventos if t == "WRITER_ROLLBACK"]
    assert [e["outcome"] for e in writer] == ["ATTEMPTED", "ROLLED_BACK"]
    assert all(e["operator_id"] == "panel:apply_operador" for e in writer)
    from app.services.v3_review import ReviewService
    store = ReviewService().store
    with store.connection() as c:
        store.verify_audit_chain(c, workspace)

    # La pantalla cuenta lo que paso y no ofrece repetirlo.
    pagina = operador.get(r.headers["location"]).text
    assert _elementos(pagina, "data-deshacer-estado", "rolled_back")
    assert not _elementos(pagina, "data-role", "form-deshacer")

    # LO DESHECHO SE PUEDE VOLVER A ANADIR: la reversion retiro las marcas.
    bloque = _bloque_plan(_panel(operador, job_id))
    assert bloque["atributos"]["estado"] == "rolled_back"
    assert bloque["form_sellado"], "tras deshacer no se ofrece volver a preparar"
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    assert _aviso_de(_aplicar(operador, job_id)) == _aplicado_del_arnes(job_id)
    assert sorted(f["id"] for f in _afirmaciones(grafo, workspace)) == sorted(
        f["id"] for f in escritas)


@neo4j_real
def test_apply_consume_el_snapshot_y_no_lo_que_el_pipeline_diria_ahora(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """EL CONTROL MÁS IMPORTANTE DEL CARRIL, ejercido de verdad.

    Se sella el plan y DESPUÉS se cambia el almacén de propuestas para que una
    derivación nueva produjera un plan DISTINTO: se reescribe el paquete
    cambiando el predicado, lo que cambia el `assertion_id` derivado.

    La afirmación es que lo que acaba en el grafo sigue siendo lo del SNAPSHOT
    --el `assertion_id` sellado-- y no lo que saldría de derivar otra vez. La
    mutación del producto que sustituye la carga del snapshot por una
    regeneración pone esto rojo: el grafo traería el `assertion_id` del
    predicado nuevo, que aquí se comprueba que NO está.
    """
    workspace = "ws-cofradia"
    job_id, propuesta = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)

    documento = json.loads(_filas_de_plan(almacenes["base"])[0]["plan_json"])
    sellado = sorted(op["assertion_id"] for op in documento["mutation_operations"])
    predicado_sellado = documento["mutation_operations"][0]["payload"]["predicate"]

    # --- se cambia el material del que se derivaría un plan nuevo -----------
    predicado_nuevo = "ALLIED_WITH" if predicado_sellado != "ALLIED_WITH" else "LEADS"
    tocados = 0
    for fichero in sorted(almacenes["propuestas"].glob("*.json")):
        paquete = json.loads(fichero.read_text(encoding="utf-8"))
        for item in paquete.get("items", []):
            if item.get("proposal_id") == propuesta["proposal_id"]:
                item["proposal"]["predicate"] = predicado_nuevo
                tocados += 1
        contexto = paquete.get("plan_context") or {}
        decision = (contexto.get("decisions") or {}).get(propuesta["proposal_id"])
        if decision:
            decision["predicate"] = predicado_nuevo
        fichero.write_text(json.dumps(paquete, ensure_ascii=False, sort_keys=True),
                           encoding="utf-8")
    assert tocados == 1, "el cambio no llegó a la propuesta: el control no mide nada"

    # CALIBRACIÓN: el cambio produce de verdad OTRA identidad. Sin esto, el
    # caso podría estar verde porque la derivación nueva coincide con la vieja.
    import sys
    raiz = str(REPO / "data-engine" / "app")
    if raiz not in sys.path:
        sys.path.insert(0, raiz)
    from knowledge_v3.engine.planner import assertion_identity
    otra = assertion_identity(
        workspace=workspace,
        collection_id=documento["collection_id"],
        subject_entity_id=documento["mutation_operations"][0]["payload"]["subject_entity_id"],
        object_entity_id=documento["mutation_operations"][0]["payload"]["object_entity_id"],
        predicate=predicado_nuevo,
        direction=documento["mutation_operations"][0]["payload"]["direction"],
        negated=documento["mutation_operations"][0]["payload"]["negated"],
    )
    assert otra not in sellado, (
        "la derivación nueva daría el MISMO id: el control no distinguiría nada"
    )

    assert _aviso_de(_aplicar(operador, job_id)) == _aplicado_del_arnes(job_id)

    escritas = sorted(f["id"] for f in _afirmaciones(grafo, workspace))
    assert escritas == sellado, (
        "el apply NO consumió el snapshot sellado"
    )
    assert otra not in escritas, (
        "en el grafo está la afirmación que saldría de RECALCULAR el plan: "
        "el apply regeneró en vez de consumir lo que el operador revisó"
    )


# ===========================================================================
# 8. La RESERVA del apply, calibrada. Sin esto, `claim_for_apply` es adorno
# ===========================================================================

def test_dos_llamantes_simultaneos_solo_uno_toma_el_plan(tmp_path):
    """La carrera REAL: dos hilos tomando el mismo plan a la vez.

    POR QUÉ ESTE CASO EXISTE, MEDIDO. Se mutó `claim_for_apply` para que
    siempre dijera «lo tomo yo» y la suite entera siguió VERDE: la guarda de
    estado de `aplicar` atrapa el segundo clic secuencial antes de llegar
    aquí, así que la reserva atómica no tenía ninguna prueba capaz de ponerse
    roja. Una garantía sin prueba calibrada no es una garantía.

    Lo que aquí se ejerce es lo que aquella guarda NO puede cubrir: dos
    peticiones que leen el estado a la vez. `UPDATE ... WHERE state='sealed'`
    en SQLite sólo puede tener un ganador; una comprobación en Python, no.
    """
    import threading

    from app.services.v3_review_store import SQLiteReviewStore

    store = SQLiteReviewStore(tmp_path / "review.sqlite3")
    store.seal_plan(
        workspace="ws", job_id="job-1", plan_id="plan:carrera",
        plan_json='{"mutation_operations": []}', plan_hash="a" * 64,
        decision_ids=[], proposal_ids=[], sealed_at="2026-01-01T00:00:00Z",
        expected_decision_ids=[],
    )

    listos = threading.Barrier(8)
    ganados: list = []
    cerrojo = threading.Lock()

    def intentar():
        listos.wait()
        salida = store.claim_for_apply(plan_id="plan:carrera",
                                       now="2026-01-01T00:00:01Z")
        if salida["claimed"]:
            with cerrojo:
                ganados.append(1)

    hilos = [threading.Thread(target=intentar) for _ in range(8)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()

    assert len(ganados) == 1, (
        f"{len(ganados)} llamantes creyeron tomar el plan: se aplicaría varias veces"
    )
    # Y el plan queda EN VUELO, no aplicado: quien lo tomó todavía no ha dicho
    # qué pasó. `applied` sólo lo pone `record_apply_result` con el desenlace
    # real del writer delante.
    assert store.last_plan(workspace="ws", job_id="job-1")["state"] == "applying"


# ===========================================================================
# 9. B1 · LA VENTANA. Una decisión que cambia MIENTRAS se compone el plan
# ===========================================================================

def test_una_decision_que_cambia_mientras_se_sella_no_puede_colarse(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """LA GARANTÍA CENTRAL, ejercida donde estaba el agujero.

    EL DEFECTO, MEDIDO POR EL CAMINO DEL PRODUCTO. El sellado construía el plan
    con las decisiones leídas en t1 y pasaba como esperadas una SEGUNDA lectura
    en t2, en otra conexión. La guarda comparaba t2 contra t3 y nunca t1 contra
    t3: un `REJECT` registrado entre t1 y t2 era INVISIBLE, el panel contestaba
    `PLAN_SEALED`, y la fila quedaba `sealed` con una afirmación cuya decisión
    efectiva era RECHAZO. Pulsar Aplicar la habría escrito en el grafo.

    No hace falta nada exótico para caer en esa ventana: un admin sellando
    mientras cualquier revisor decide en `/panel/review` es el uso normal del
    producto. Aquí se reproduce insertando la decisión ajena en el instante en
    que el plan acaba de componerse — que es exactamente la ventana.
    """
    job_id, propuesta = _aprobar_una(operador, cola, almacenes, monkeypatch)

    import sys
    raiz = str(REPO / "data-engine" / "app")
    if raiz not in sys.path:
        sys.path.insert(0, raiz)
    from knowledge_v3 import review_plan as review_plan_mod

    original = review_plan_mod.seal_review_plan
    carreras: list = []

    def con_carrera(*args, **kwargs):
        construido = original(*args, **kwargs)
        # OTRA PERSONA DECIDE AHORA, por la autoridad real de decisiones.
        if not carreras:
            carreras.append(_decidir(propuesta, "REJECT", reviewer="otra_persona"))
        return construido

    monkeypatch.setattr(review_plan_mod, "seal_review_plan", con_carrera)

    assert _aviso_de(_sellar(operador, job_id)) == "SEAL_CONFLICT", (
        "se selló un plan cuyas decisiones habían cambiado mientras se componía"
    )
    assert carreras, "la carrera no llegó a ocurrir: el caso no mide nada"
    # CERO ESCRITURA: ni una fila. Y menos aún una con la afirmación rechazada.
    assert _filas_de_plan(almacenes["base"]) == []


def test_tras_el_conflicto_la_decision_efectiva_manda(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """Y al reintentar, lo que sale es lo que la persona decidió DE VERDAD."""
    job_id, propuesta = _aprobar_una(operador, cola, almacenes, monkeypatch)
    _decidir(propuesta, "REJECT", reviewer="otra_persona")

    assert _aviso_de(_sellar(operador, job_id)) == "NO_APPROVED_PROPOSALS"
    assert _filas_de_plan(almacenes["base"]) == []


# ===========================================================================
# 10. B2 · EL PROCESO MUERE ENTRE LA RESERVA Y LA ESCRITURA
# ===========================================================================

def test_si_el_proceso_muere_tras_reservar_no_se_afirma_conocimiento(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """NADIE puede leer «aplicado» de algo que no consta que se escribiera.

    EL DEFECTO, MEDIDO. `claim_for_apply` marcaba `applied` ANTES de escribir.
    Si el proceso moría ahí, `record_apply_result` no corría nunca y no había
    barrendero: la fila quedaba `applied` con `apply_id` NULO, la pantalla
    decía «ya forma parte del conocimiento: 1 afirmación añadida», el grafo
    estaba VACÍO y el botón de aplicar desaparecía. El marcador de «en vuelo»
    existía y NADIE LO MIRABA.

    La muerte se simula con una `BaseException` que NO es `Exception`: escapa
    del `except` del servicio igual que escaparía un `SIGKILL` del proceso, así
    que `record_apply_result` no llega a correr. Es la reproducción fiel del
    modo de fallo, no una excepción de conveniencia.
    """
    monkeypatch.setenv("S9K_ALLOW_REAL_INGEST", "1")
    monkeypatch.setenv("S9K_WRITER_WORKSPACE", "ws-cofradia")
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)

    from app.services import v3_apply as servicio

    motor_real = servicio._motor
    # Testigo de que la muerte simulada OCURRIÓ de verdad dentro de `apply_v3`.
    # Sin él, aceptar `CancelledError` (ver abajo) dejaría verde una mutación
    # que no llegara a alcanzar `apply_v3`: cualquier cancelación del arnés
    # pasaría por la muerte que se quiere simular.
    murio = []

    def apply_v3_que_muere(*a, **k):
        murio.append(True)
        raise KeyboardInterrupt("el proceso muere aquí")

    def motor_que_muere():
        # Se sustituye LA PIEZA POR SU NOMBRE (`apply_v3`), no por su posición.
        # Cuando el puente devolvía una tupla, esto era `piezas[1] = ...`: un
        # índice que seguía siendo válido después de que el puente cambiara de
        # forma, así que la mutación habría dejado de matar nada sin decirlo.
        piezas = motor_real()
        piezas.apply_v3 = apply_v3_que_muere
        return piezas

    monkeypatch.setattr(servicio, "_motor", motor_que_muere)
    token = _csrf(operador)
    try:
        operador.post("/panel/operations/aplicaciones",
                      data={"trabajo": job_id, "csrf_token": token})
    except BaseException as exc:  # noqa: BLE001 - la muerte puede propagarse
        # Cómo llega la muerte al hilo del test es un detalle del ARNÉS, no del
        # producto. Hasta starlette 1.8.0 el `TestClient` propagaba la
        # `KeyboardInterrupt` tal cual; desde 1.9.0 (TestClient en streaming)
        # anyio cancela la tarea hermana y aquí llega
        # `concurrent.futures.CancelledError`. Las dos son la misma muerte; la
        # garantía real son las aserciones de estado de abajo.
        assert isinstance(
            exc, (KeyboardInterrupt, concurrent.futures.CancelledError)
        ), exc
    assert murio, "la muerte simulada no llegó a ejecutarse"
    # Se restaura SÓLO el motor. `monkeypatch.undo()` revertiría también los
    # `setenv` de las fixtures —medido: dejaba el servicio apuntando al almacén
    # por defecto y la pantalla decía «sin_plan»—, y entonces lo que se estaría
    # midiendo sería el arnés, no el producto.
    monkeypatch.setattr(servicio, "_motor", motor_real)

    fila = _filas_de_plan(almacenes["base"])[0]
    assert fila["state"] == "applying", "la fila quedó legible como un éxito"
    assert fila["apply_id"] is None
    assert fila["applied_operations"] is None, (
        "se contabilizaron afirmaciones que nadie confirmó haber escrito"
    )

    # LA PANTALLA NO AFIRMA CONOCIMIENTO.
    bloque = _bloque_plan(_panel(operador, job_id))
    assert bloque["atributos"]["estado"] == "applying"
    assert "applying" in bloque["desenlace"]
    assert "applied" not in bloque["desenlace"]
    assert "forma parte del conocimiento" not in bloque["texto"], (
        "la pantalla afirma conocimiento que no consta escrito"
    )
    assert not bloque["form_aplicacion"]

    # Y no se reintenta a ciegas: se dice qué pasa, con su código.
    assert _aviso_de(_aplicar(operador, job_id)) == "PLAN_APPLY_IN_FLIGHT"


def test_un_apply_que_no_escribe_invalida_el_plan_en_vez_de_resucitarlo(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """Un plan que no llegó a escribir NO vuelve a estar vigente.

    Devolverlo a `sealed` resucitaba un plan cuyas decisiones pudieron cambiar
    durante el apply, sin guarda de estado y sin revalidar nada. Se invalida:
    preparar de nuevo cuesta un clic y vuelve a leer las decisiones.
    """
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)

    monkeypatch.setenv("S9K_ALLOW_REAL_INGEST", "1")
    monkeypatch.setenv("S9K_WRITER_WORKSPACE", "ws-cofradia")
    # Sin Neo4j alcanzable el writer no aplica: desenlace real, no simulado.
    monkeypatch.setenv("S9K_NEO4J_URI", "bolt://127.0.0.1:1")
    monkeypatch.setenv("S9K_NEO4J_PASSWORD", "no-importa")
    from app.config import get_settings
    get_settings.cache_clear()

    codigo = _aviso_de(_aplicar(operador, job_id))
    # CORTE 2. El rechazo del writer ya no se aplana en un `APPLY_REJECTED`
    # mudo: `EXEC_SCHEMA_CONSTRAINTS_MISSING` --que es lo que emite un grafo
    # que ni siquiera se puede consultar-- llega al operador con frase propia.
    assert codigo in (
        "APPLY_REJECTED", "APPLY_REJECTED_ESQUEMA", "APPLY_REJECTED_GRAFO",
        "APPLY_FAILED",
    ), codigo

    fila = _filas_de_plan(almacenes["base"])[0]
    assert fila["state"] == "superseded", (
        "un plan que no escribió volvió a estar vigente"
    )
    assert fila["apply_id"] is None
    get_settings.cache_clear()


def test_tras_un_apply_fallido_la_pantalla_no_culpa_a_una_decision(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """CORTE 2. El tercer camino a `superseded`, DICHO POR LO QUE FUE.

    El plan queda `superseded` porque LA ESCRITURA FALLÓ, y el operador que
    vuelve a intentarlo recibía «Una decisión cambió después de preparar lo
    aprobado»: una causa que el código no comprueba y que además OCULTA que lo
    que falló fue el apply. Aquí se recorre el caso entero por la UI —sellar,
    aplicar contra un grafo inalcanzable, volver a aplicar— y se exige que el
    segundo desenlace nombre el apply fallido.
    """
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)

    monkeypatch.setenv("S9K_ALLOW_REAL_INGEST", "1")
    monkeypatch.setenv("S9K_WRITER_WORKSPACE", "ws-cofradia")
    monkeypatch.setenv("S9K_NEO4J_URI", "bolt://127.0.0.1:1")
    monkeypatch.setenv("S9K_NEO4J_PASSWORD", "no-importa")
    from app.config import get_settings
    get_settings.cache_clear()

    primero = _aviso_de(_aplicar(operador, job_id))
    assert primero != "PLAN_SUPERSEDED", primero
    fila = _filas_de_plan(almacenes["base"])[0]
    assert fila["state"] == "superseded", fila["state"]
    # EL DATO QUE DISTINGUE EL CAMINO. Lo escribe únicamente `finish_apply`.
    assert fila["apply_notes_json"], (
        "sin notas de apply no hay forma de saber que este `superseded` vino "
        "de una escritura fallida"
    )

    segundo = _aviso_de(_aplicar(operador, job_id))
    assert segundo == "PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO", segundo

    # Y LA PANTALLA lo dice: el testigo pide el HTML, no el código.
    from app import panel_errors
    html = _panel(operador, job_id, aviso=segundo)
    assert "Una decision cambio" not in html, (
        "la pantalla sigue achacando a una decisión lo que fue un apply fallido"
    )
    assert panel_errors.CATALOGO[segundo] in html, html[:400]
    get_settings.cache_clear()


# ===========================================================================
# 11. La cadena de auditoría DEJA DE SER DE SÓLO ESCRITURA
# ===========================================================================

def test_el_sellado_queda_en_la_cadena_y_la_cadena_se_lee(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """Reusar `decision_audit` sólo vale si alguien la LEE."""
    from app.services.v3_review_store import SQLiteReviewStore

    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)

    eventos = SQLiteReviewStore(almacenes["base"]).audit_events("ws-cofradia")
    tipos = [e["event_type"] for e in eventos]
    assert "HUMAN_DECISION_RECORDED" in tipos
    assert "REVIEW_PLAN_SEALED" in tipos, tipos
    sellado = next(e for e in eventos if e["event_type"] == "REVIEW_PLAN_SEALED")
    assert sellado["job_id"] == job_id
    assert sellado["plan_hash"] == _filas_de_plan(almacenes["base"])[0]["plan_hash"]


def test_con_la_cadena_rota_no_se_sella_nada(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """La verificación es una PRECONDICIÓN del sellado, no un adorno.

    Se altera un `record_hash` del registro encadenado; a partir de ahí lo que
    se escribiera encima no sería auditable, y el producto se niega.
    """
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)

    conexion = sqlite3.connect(almacenes["base"])
    try:
        conexion.execute(
            "UPDATE decision_audit SET record_hash=? WHERE audit_seq=("
            "  SELECT MIN(audit_seq) FROM decision_audit)",
            ("0" * 64,),
        )
        conexion.commit()
    finally:
        conexion.close()

    assert _aviso_de(_sellar(operador, job_id)) == "AUDIT_CHAIN_BROKEN"
    assert _filas_de_plan(almacenes["base"]) == []


# ===========================================================================
# 12. B3 · LO QUE EL NÚCLEO DICE, LLEGA AL OPERADOR
# ===========================================================================

@neo4j_real
def test_la_pantalla_dice_que_lo_escrito_no_queda_navegable(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """FALSA COMPLETITUD, cerrada.

    `apply_v3` devuelve `APPLY_PROVENANCE_NOT_PERSISTED` y ENUMERA las
    referencias de evidencia que quedan colgando. Ese código llegaba al
    servicio y moría allí: el router sólo usaba el aviso del 303, y la pantalla
    decía «Lo aprobado ya forma parte del conocimiento» a secas. Quien luego
    mirase la afirmación no encontraría la evidencia que cita, y nadie se lo
    habría dicho.

    CÓMO SE ALCANZA AHORA LA CONDICIÓN (B2). El camino feliz ya NO deja la
    procedencia sin persistir: el sobre publica el paquete y el sellado lo fija
    con el plan. La propiedad que este caso protege sigue siendo necesaria
    —cuando el núcleo emita esa nota, la pantalla tiene que decirlo— así que se
    llega a ella MUTANDO EL PRODUCTO para que el paquete no se publique, en vez
    de esperarla del camino normal. La guarda del propio caso fue la que avisó
    de que ya no se alcanzaba: sin ella, esto habría seguido verde midiendo
    otra cosa.
    """
    from app.services import v3_apply as servicio

    monkeypatch.setattr(
        servicio.ReviewApplyService, "_procedencia",
        lambda self, mod, aprobadas, job_id: None,
    )
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    # El desenlace ya no es `PLAN_APPLIED`: sin procedencia alcanzable, un
    # apply no puede anunciarse como éxito completo.
    assert _aviso_de(_aplicar(operador, job_id)) == "APPLY_INCOMPLETE"

    fila = _filas_de_plan(almacenes["base"])[0]
    notas = json.loads(fila["apply_notes_json"] or "[]")
    assert "APPLY_PROVENANCE_NOT_PERSISTED" in notas, (
        f"el núcleo ya no emite esa nota; el caso mediría otra cosa: {notas}"
    )
    # El recuento sale de lo que el WRITER dijo, no de len(operaciones).
    assert fila["applied_operations"] is not None and fila["applied_operations"] >= 1

    bloque = _bloque_plan(_panel(operador, job_id))
    assert "APPLY_PROVENANCE_NOT_PERSISTED" in bloque["atributos"].get("aviso", "") \
        or 'data-plan-aviso="APPLY_PROVENANCE_NOT_PERSISTED"' in bloque["texto"], (
        "la pantalla no dice que lo escrito no queda navegable hasta su evidencia"
    )
    assert "no queda navegable" in bloque["texto"]


# ===========================================================================
# 10. SLICE 2 · B2 — PROCEDENCIA PERSISTIDA Y EFECTO OBSERVADO
#
# Lo que este bloque cierra, medido sobre la base de este carril: aplicar desde
# la UI escribía la afirmación, dejaba `APPLY_PROVENANCE_NOT_PERSISTED` y la
# pantalla decía «ya forma parte del conocimiento». Desde el operador eso es
# FALSO ÉXITO: la afirmación citaba fragmentos que no existían y no había forma
# de llegar desde lo escrito hasta el texto que lo sostiene.
#
# La regla que se comprueba aquí no es «siempre tiene que haber arista» —no
# toda afirmación produce una— sino: TODA OPERACIÓN PRODUCE EL EFECTO QUE
# DECLARA SU TIPO, Y ESE EFECTO ES TRAZABLE. Y se comprueba MIRANDO EL GRAFO,
# porque lo que el writer dijo haber hecho no contesta a si está hecho.
# ===========================================================================

def _altas_aprobadas_en(base: Path) -> list:
    """Las altas de entidad APROBADAS que hay en el almacén. Para precondiciones.

    Un almacén anterior al Corte de altas no tiene la tabla: eso es lista
    vacía, que es lo cierto —no hay ninguna aprobada— y no un error del arnés.
    """
    if not base.exists():
        return []
    conexion = sqlite3.connect(f"file:{base}?mode=ro", uri=True)
    try:
        filas = conexion.execute(
            "SELECT entity_id FROM entity_altas ORDER BY entity_id").fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conexion.close()
    return [f[0] for f in filas]


def _fila_de_plan(base: Path) -> dict:
    filas = _filas_de_plan(base)
    assert filas, "no hay ningún plan sellado: el caso no mide nada"
    return filas[-1]


def _notas_de(base: Path) -> list:
    crudo = _fila_de_plan(base)["apply_notes_json"]
    try:
        return list(json.loads(crudo or "[]"))
    except (TypeError, ValueError):  # pragma: no cover - fila corrupta
        return []


def _motor_en_ruta():
    import sys
    raiz = str(REPO / "data-engine" / "app")
    if raiz not in sys.path:
        sys.path.insert(0, raiz)


def _recorrido(driver, workspace: str, assertion_id: str) -> list:
    """La procedencia POR EL CAMINO, con la consulta del propio producto.

    Se usa `provenance.trace_query`, que encadena
    afirmación -> evidencia -> episodio -> fuente en UN patrón sobre la misma
    fila. Escribir aquí dos `MATCH` sueltos daría el producto cartesiano y
    cero filas, que se leería como «no hay procedencia» tanto si la hay como
    si no.
    """
    _motor_en_ruta()
    from knowledge_v3.writer.provenance import trace_query

    consulta = trace_query(workspace, assertion_id)
    with driver.session() as sesion:
        return [dict(f) for f in sesion.run(consulta.cypher, **consulta.params)]


def _cuenta(driver, cypher: str, **params) -> int:
    """UNA consulta por UNA cosa contada. Nunca dos `MATCH` sueltos."""
    with driver.session() as sesion:
        return sesion.run(cypher, **params).single()["c"]


# ---------------------------------------------------------------------------
# LA PRUEBA INSIGNIA DE B2
# ---------------------------------------------------------------------------

@neo4j_real
def test_desde_el_resultado_se_llega_a_la_evidencia_CORRECTA(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """fuente -> ingest -> REVIEW -> aprobar -> sellar -> APPLY DESDE LA UI
    -> grafo real -> seguir la procedencia -> llegar a la evidencia CORRECTA.

    Lo que se afirma al final NO es «hay procedencia» —un recorrido que
    llegase a cualquier fragmento pondría eso verde— sino que el literal al
    que se llega es EXACTAMENTE el que la propuesta que el operador aprobó
    citaba. Identidad durable contra identidad durable, y además el texto.
    """
    workspace = "ws-cofradia"
    job_id, propuesta = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)

    documento = json.loads(_fila_de_plan(almacenes["base"])["plan_json"])
    operaciones = documento["mutation_operations"]
    afirmacion = operaciones[0]["assertion_id"]
    citados = sorted(operaciones[0]["evidence_fragment_ids"])
    assert citados, "la operación no cita evidencia: el caso no mide procedencia"

    assert _aviso_de(_aplicar(operador, job_id)) == _aplicado_del_arnes(job_id)

    # 1. El estado durable dice APLICADO, no PARCIAL, y lo dice porque se MIRÓ.
    fila = _fila_de_plan(almacenes["base"])
    assert fila["state"] == "applied", fila["state"]
    assert fila["apply_id"], "un apply sin identidad durable no es auditable"
    assert "APPLY_PROVENANCE_PERSISTED" in _notas_de(almacenes["base"])

    # 2. El recorrido llega, y llega A LO QUE SE CITÓ.
    recorrido = _recorrido(grafo, workspace, afirmacion)
    assert recorrido, (
        "no se llega desde la afirmación a ninguna evidencia: lo escrito no es "
        "navegable"
    )
    alcanzados = sorted({f["fragment_id"] for f in recorrido})
    assert alcanzados == citados, (recorrido, citados)

    # 3. Y el literal es el de la propuesta que se aprobó, no otro cualquiera.
    esperado = (propuesta.get("evidence") or {}).get("literal_text")
    assert esperado, "la propuesta del arnés ya no trae literal: no se puede medir"
    literales = {f["literal"] for f in recorrido}
    assert esperado in literales, (esperado, literales)

    # 4. La cadena completa está: evidencia, episodio y fuente, no sólo el
    #    primer tramo. Un `SUPPORTED_BY` suelto diría que hay procedencia con
    #    el recorrido roto más arriba.
    for tramo in recorrido:
        assert tramo["episode_id"], tramo
        assert tramo["source_asset_id"], tramo

    # 5. LA CADENA ENTERA, recorrida hop a hop desde el `apply_id`.
    #
    #    apply_id -> V3AppliedOperation -> idempotency_key -> V3Assertion
    #             -> SUPPORTED_BY -> V3Evidence -> episodio -> fuente
    #
    #    MEDIDO, y hay que decirlo: el primer tramo NO es una arista.
    #    `V3AppliedOperation` se escribe como un `MERGE` de nodo suelto
    #    (`cypher.claim_applied_operation`) y no tiene ninguna relación hacia
    #    lo que escribió: la unión es POR VALOR, por la `idempotency_key` que
    #    el writer estampa en todo lo que crea (`executor._provenance`). La
    #    cadena EXISTE y se puede recorrer —esto lo demuestra—, pero se
    #    recorre por valor y no por camino. Está en el informe como deuda; no
    #    se arregla aquí porque el writer y el esquema son contrato congelado.
    #
    #    UNA CONSULTA POR TRAMO, a propósito: encadenar dos `MATCH` sueltos
    #    daría el producto cartesiano y cero filas, que se leería igual que
    #    «la cadena está rota» tanto si lo está como si no.
    with grafo.session() as sesion:
        claves = [
            f["clave"] for f in sesion.run(
                "MATCH (o:V3AppliedOperation {workspace: $ws, apply_id: $aid}) "
                "RETURN o.idempotency_key AS clave ORDER BY clave",
                ws=workspace, aid=fila["apply_id"],
            )
        ]
    assert claves, "el apply no dejó ninguna operación marcada con su apply_id"
    assert sorted(claves) == sorted(
        op["idempotency_key"] for op in operaciones
    ), (claves, operaciones)

    for clave in claves:
        with grafo.session() as sesion:
            alcanzadas = [
                f["id"] for f in sesion.run(
                    "MATCH (a:V3Assertion {workspace: $ws, idempotency_key: $k}) "
                    "RETURN a.assertion_id AS id",
                    ws=workspace, k=clave,
                )
            ]
        assert alcanzadas == [afirmacion], (clave, alcanzadas)
        # Y desde ahí, el recorrido de procedencia ya comprobado arriba.
        assert _recorrido(grafo, workspace, alcanzadas[0]), clave


# ---------------------------------------------------------------------------
# CONTROL 2 — la afirmación se escribe y la PROCEDENCIA no: NO es éxito
# ---------------------------------------------------------------------------

@neo4j_real
def test_sin_paquete_de_procedencia_el_apply_NO_termina_como_exito(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """MUTACIÓN EN EL PRODUCTO: el sellado deja de publicar el paquete.

    Es exactamente el estado en el que estaba la base: L2 escrito, evidencia
    colgando. Antes de este carril eso salía `PLAN_APPLIED` y la pantalla
    decía «ya forma parte del conocimiento». Ahora tiene que salir ROJO, y el
    rojo tiene que ser POR ESTA CAUSA.
    """
    workspace = "ws-cofradia"
    from app.services import v3_apply as servicio

    monkeypatch.setattr(
        servicio.ReviewApplyService, "_procedencia",
        lambda self, mod, aprobadas, job_id: None,
    )
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)

    # CALIBRACIÓN DE LA MUTACIÓN: si el paquete siguiera publicándose, este
    # caso mediría otra cosa y saldría verde por el motivo equivocado.
    assert _fila_de_plan(almacenes["base"])["provenance_json"] is None, (
        "la mutación no llegó al sellado: el control no mide nada"
    )

    assert _aviso_de(_aplicar(operador, job_id)) == "APPLY_INCOMPLETE"

    # L2 SÍ se escribió: decir «no se ha escrito nada» también sería falso.
    documento = json.loads(_fila_de_plan(almacenes["base"])["plan_json"])
    afirmacion = documento["mutation_operations"][0]["assertion_id"]
    assert _afirmaciones(grafo, workspace), "el control no llegó a escribir L2"

    # Y el estado es PARCIAL, con nombre, y con la causa EXACTA.
    fila = _fila_de_plan(almacenes["base"])
    assert fila["state"] == "partial", fila["state"]
    notas = _notas_de(almacenes["base"])
    assert "APPLY_PROVENANCE_NOT_PERSISTED" in notas, notas
    assert "PROVENANCE_UNREACHABLE" in notas, notas
    assert _recorrido(grafo, workspace, afirmacion) == [], (
        "hay recorrido de procedencia sin paquete: el control no distingue nada"
    )

    # LA PANTALLA LO DICE. No basta con que la fila lo sepa.
    bloque = _bloque_plan(_panel(operador, job_id))
    assert bloque["atributos"]["estado"] == "partial"
    assert "partial" in bloque["desenlace"]
    assert "PROVENANCE_UNREACHABLE" in bloque["texto"]
    assert "ya forma parte del conocimiento" not in bloque["texto"]


# ---------------------------------------------------------------------------
# CONTROL 3 — la procedencia apunta a OTRA cosa: rojo por ATRIBUCIÓN
# ---------------------------------------------------------------------------

@neo4j_real
def test_procedencia_de_otro_material_no_pone_verde_esta_afirmacion(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """Se persiste evidencia REAL, pero de OTROS fragmentos.

    El grafo acaba con nodos `V3Evidence` de verdad colgando de la fuente. Lo
    único que falla es que no es LA de esta afirmación. Un verificador que
    contase nodos de evidencia saldría verde aquí; el rojo tiene que decir
    `PROVENANCE_UNREACHABLE` y el fragmento citado NO puede estar.
    """
    workspace = "ws-cofradia"
    from app.services import v3_apply as servicio

    original = servicio.ReviewApplyService._procedencia

    def ajena(self, mod, aprobadas, job_id):
        paquete = original(self, mod, aprobadas, job_id)
        assert paquete, "sin paquete original el control no mide atribución"
        # Mismo material, OTRAS identidades durables.
        for fragmento in paquete["fragments"]:
            fragmento["fragment_id"] = "ef-de-otra-corrida-" + fragmento["fragment_id"][-8:]
        return paquete

    monkeypatch.setattr(servicio.ReviewApplyService, "_procedencia", ajena)
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    assert _aviso_de(_aplicar(operador, job_id)) == "APPLY_INCOMPLETE"

    documento = json.loads(_fila_de_plan(almacenes["base"])["plan_json"])
    operacion = documento["mutation_operations"][0]
    citados = sorted(operacion["evidence_fragment_ids"])

    # HAY evidencia en el grafo, y de verdad: el rojo NO es por un grafo vacío.
    assert _cuenta(grafo, "MATCH (e:V3Evidence {workspace: $ws}) RETURN count(e) AS c",
                   ws=workspace) > 0
    # Pero ninguna es la que esta afirmación cita.
    assert _recorrido(grafo, workspace, operacion["assertion_id"]) == []
    assert _fila_de_plan(almacenes["base"])["state"] == "partial"
    notas = _notas_de(almacenes["base"])
    assert "PROVENANCE_UNREACHABLE" in notas, notas
    for fragmento in citados:
        assert _cuenta(
            grafo,
            "MATCH (e:V3Evidence {workspace: $ws, fragment_id: $fid}) RETURN count(e) AS c",
            ws=workspace, fid=fragmento,
        ) == 0, "el fragmento citado SÍ está: la mutación no cambió la identidad"


# ---------------------------------------------------------------------------
# CONTROL 4 — repetir el apply no duplica NI conocimiento NI procedencia
# ---------------------------------------------------------------------------

@neo4j_real
def test_repetir_el_apply_no_duplica_la_procedencia(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """La idempotencia se mide también en el volcado, no sólo en el plan."""
    workspace = "ws-cofradia"
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    assert _aviso_de(_aplicar(operador, job_id)) == _aplicado_del_arnes(job_id)

    def foto() -> tuple:
        return (
            _cuenta(grafo, "MATCH (e:V3Evidence {workspace: $ws}) RETURN count(e) AS c", ws=workspace),
            _cuenta(grafo, "MATCH (e:V3Episode {workspace: $ws}) RETURN count(e) AS c", ws=workspace),
            _cuenta(grafo, "MATCH (s:V3Source {workspace: $ws}) RETURN count(s) AS c", ws=workspace),
            _cuenta(grafo, "MATCH ()-[r:SUPPORTED_BY]->() RETURN count(r) AS c"),
        )

    primera = foto()
    assert primera[0] > 0 and primera[3] > 0, (
        "el primer apply no dejó procedencia: el control no mide nada"
    )

    assert _aviso_de(_aplicar(operador, job_id)) == "PLAN_ALREADY_APPLIED"
    assert foto() == primera, "el segundo apply duplicó procedencia"
    assert len(_filas_de_plan(almacenes["base"])) == 1


# ---------------------------------------------------------------------------
# CONTROL 5 — EL DECISIVO: se mata el volcado con L2 ya escrito
# ---------------------------------------------------------------------------

@neo4j_real
def test_matar_el_volcado_deja_estado_PARCIAL_dicho_y_reconciliable(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """Aquí se ve si hay ATOMICIDAD FINGIDA.

    El plan se ejecuta en su transacción y la procedencia en OTRA, después. No
    hay ACID entre las dos. Se mata la segunda con L2 ya escrito y se exige:

      1. que NO se anuncie éxito;
      2. que el estado tenga NOMBRE (`partial`) y no se disfrace de `applied`
         ni de `superseded` —volver a `sealed` diría que el grafo está
         intacto, y no lo está—;
      3. que la pantalla lo diga;
      4. y que la RECONCILIACIÓN lo termine: el mismo plan, reaplicado, sin
         duplicar nada.
    """
    workspace = "ws-cofradia"
    _motor_en_ruta()
    from knowledge_v3.writer import apply as apply_mod

    original = apply_mod.persist_provenance
    estado = {"matar": True, "llamadas": 0}

    def volcado(*args, **kwargs):
        estado["llamadas"] += 1
        if estado["matar"]:
            raise RuntimeError("volcado de procedencia interrumpido (control 5)")
        return original(*args, **kwargs)

    # LA MUTACIÓN SE LEVANTA CON UN INTERRUPTOR, NO CON `monkeypatch.undo()`.
    # MEDIDO: `undo()` revierte TODO lo que este `monkeypatch` hizo en el caso
    # —incluidos los `setenv` de las fixtures que apuntan el servicio al
    # almacén de `tmp_path`—, y la reconciliación acababa buscando el plan en
    # el almacén por defecto y contestando `PLAN_NOT_SEALED`. El rojo existía,
    # pero por la causa equivocada: habría dado por bueno que la
    # reconciliación no funciona cuando lo que fallaba era el arnés.
    monkeypatch.setattr(apply_mod, "persist_provenance", volcado)

    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    # CALIBRACIÓN: el paquete SÍ se selló. Lo que se mata es el volcado, no el
    # material; si no, este control sería el 2 otra vez.
    assert _fila_de_plan(almacenes["base"])["provenance_json"], (
        "el paquete no se selló: este control mediría la ausencia de material"
    )

    assert _aviso_de(_aplicar(operador, job_id)) == "APPLY_INCOMPLETE"
    assert estado["llamadas"] == 1, "el volcado no llegó a intentarse"

    # 1+2. L2 ESCRITO y estado PARCIAL con nombre.
    documento = json.loads(_fila_de_plan(almacenes["base"])["plan_json"])
    afirmacion = documento["mutation_operations"][0]["assertion_id"]
    assert [f["id"] for f in _afirmaciones(grafo, workspace)] == [afirmacion]
    fila = _fila_de_plan(almacenes["base"])
    assert fila["state"] == "partial", fila["state"]
    notas = _notas_de(almacenes["base"])
    assert "APPLY_PROVENANCE_FAILED" in notas, notas
    assert "PROVENANCE_UNREACHABLE" in notas, notas
    assert _cuenta(grafo, "MATCH (e:V3Evidence) RETURN count(e) AS c") == 0

    # 3. LA PANTALLA LO DICE, y sigue ofreciendo terminarlo.
    bloque = _bloque_plan(_panel(operador, job_id))
    assert "partial" in bloque["desenlace"]
    assert bloque["form_aplicacion"], (
        "sin botón, la única salida sería volver a sellar y abandonar lo escrito"
    )

    # 4. RECONCILIACIÓN: se levanta la mutación y se reaplica EL MISMO plan.
    estado["matar"] = False
    assert _aviso_de(_aplicar(operador, job_id)) == _aplicado_del_arnes(job_id)
    assert estado["llamadas"] == 2, "la reconciliación no volvió a volcar"

    final = _fila_de_plan(almacenes["base"])
    assert final["state"] == "applied", final["state"]
    assert final["plan_json"] == fila["plan_json"], (
        "la reconciliación cambió el plan: tenía que reaplicar EL MISMO"
    )
    # Sin duplicar el conocimiento que ya estaba...
    assert [f["id"] for f in _afirmaciones(grafo, workspace)] == [afirmacion]
    # ...y con la procedencia ya alcanzable.
    recorrido = _recorrido(grafo, workspace, afirmacion)
    assert recorrido, "la reconciliación no completó la procedencia"
    assert sorted({f["fragment_id"] for f in recorrido}) == sorted(
        documento["mutation_operations"][0]["evidence_fragment_ids"]
    )


# ===========================================================================
# SLICE 2 · CORTE 5 — LA PROYECCIÓN, DESDE LA UI Y CONTRA EL GRAFO DE VERDAD
# ===========================================================================
#
# EL DEFECTO QUE ESTA SECCIÓN FIJA. Medido antes del corte, de punta a punta:
# el manejador de ingesta del panel llamaba a `run_ingest` con `driver=None`
# LITERAL, y `observed=True` se pone en UN SOLO SITIO de todo el motor
# (`graph_catalog.snapshot_entities`), alcanzable sólo con driver. Resultado:
# las cuatro anclas del sobre que produce ese camino salían con
# `observed: false` y el sellado omitía TODA proyección con
# `PROJECTION_ANCHOR_NOT_OBSERVED`. La capacidad de proyectar existía, era
# correcta, y el producto no la alcanzaba.
#
# POR QUÉ ESTOS CASOS NO SE PUEDEN PONER VERDES SIN LEER EL GRAFO. El plan
# sellado se compara contra la `version` y el `state_hash` REALES del nodo, y
# los dos se siembran con valores que ningún catálogo en fichero produce: la
# versión no es el `0` por defecto de `bridge.entities_from_catalog`, y el hash
# es el que el propio writer computa sobre las propiedades del nodo, no el
# derivado de `{entity_id, entity_type, version}`.

VERSION_SEMBRADA = 7


def _sembrar_entidades(driver, workspace: str, entidades: list) -> dict:
    """Mete entidades REALES en el grafo y devuelve su ancla observable.

    El `state_hash` no se inventa: se crea el nodo, se leen sus propiedades tal
    y como quedaron, y se computa con la MISMA función que usa el writer
    (`writer/state.state_hash_value`). Un hash inventado aquí produciría un
    plan que aborta en el executor con `EXEC_HASH_MISMATCH`, es decir, un rojo
    por la causa equivocada.
    """
    from knowledge_v3.writer.state import state_hash_value

    anclas = {}
    with driver.session() as sesion:
        for entidad in entidades:
            props = {
                "entity_id": entidad["entity_id"],
                "entity_type": entidad["type"],
                "name": entidad["name"],
                "aliases": list(entidad.get("aliases") or ()),
                "workspace": workspace,
                "version": VERSION_SEMBRADA,
                "status": "ACTIVE",
            }
            fila = sesion.run(
                "CREATE (n:V3Entity) SET n = $props RETURN properties(n) AS p",
                props=props,
            ).single()
            digest = state_hash_value(fila["p"])
            sesion.run(
                "MATCH (n:V3Entity {entity_id: $id, workspace: $ws}) "
                "SET n.state_hash = $h",
                id=entidad["entity_id"], ws=workspace, h=digest,
            )
            anclas[entidad["entity_id"]] = {
                "version": VERSION_SEMBRADA, "state_hash": digest,
            }
    return anclas


def _catalogo_del_ejemplo() -> list:
    """Las entidades NO provisionales del catálogo del ejemplo."""
    documento = json.loads(
        (EJEMPLOS / "catalogo-workspace.json").read_text(encoding="utf-8")
    )
    return [e for e in documento["entities"] if not e.get("provisional")]


def _operaciones_del_plan(base: Path) -> list:
    fila = _filas_de_plan(base)[0]
    return json.loads(fila["plan_json"])["mutation_operations"]


def _proyecciones(operaciones: list) -> list:
    return [o for o in operaciones if o.get("operation_type") == "PROJECT_RELATION"]


#: NOTA PROPIA DE ESTOS DOS CASOS, y por que no vale la del arnes.
#:
#: MEDIDO sobre `examples/ingesta-v3/`: de las cuatro propuestas que esa fuente
#: deja en la cola de revision, NINGUNA puede proyectar.
#:
#:   * dos traen `predicate: UNKNOWN`, que el sellado excluye;
#:   * una es un hecho NEGADO --el grafo no aprende una relacion que el texto
#:     niega-- y sale con `PROJECTION_NEGATED_FACT`;
#:   * y la cuarta tiene por sujeto un `entity:new:...` que el grafo no tiene,
#:     asi que sale con `PROJECTION_NO_ANCHOR`.
#:
#: Los dos ultimos codigos se leen igual de rojos que el que este carril mide, y
#: usando esa fuente el control negativo enrojecia por ellos. Por eso estos dos
#: casos traen su propia nota: una relacion AFIRMATIVA, con predicado conocido y
#: entre dos entidades que SI estan sembradas en el grafo. Es el unico montaje en
#: el que "no hay proyeccion" solo puede significar "no se observo el ancla".
NOTA_PROYECTABLE = """# Nota de sesion — relacion proyectable

Sela Marrec se rumorea que pertenece al Consejo de Umbra.

Parece que la Cofradia de Ambar es aliada del Consejo de Umbra.

Quiza Sela Marrec vive en Vado Alto.

La Casa del Ciervo podria ser aliada del Consejo de Umbra.

Se dice que Sela Marrec lidera la Casa del Ciervo.
"""


@pytest.fixture
def fuente_proyectable(tmp_path) -> Path:
    """Un directorio de fuentes propio, con el MISMO perfil y catalogo.

    Se copian los del ejemplo en vez de escribir otros: el workspace, el perfil
    y el catalogo tienen que seguir siendo los que el resto del arnes usa, o
    las entidades sembradas no serian las que la corrida resuelve.
    """
    directorio = tmp_path / "fuentes-proyeccion"
    directorio.mkdir()
    for nombre in ("perfil-operador.json", "catalogo-workspace.json"):
        shutil.copy(EJEMPLOS / nombre, directorio / nombre)
    (directorio / "nota-relacion-proyectable.md").write_text(
        NOTA_PROYECTABLE, encoding="utf-8"
    )
    return directorio


def _ingerir_desde(operador, cola, monkeypatch, directorio: Path) -> str:
    """Como `_ingerir`, pero sobre el catalogo de fuentes que se le diga."""
    monkeypatch.setenv("S9K_INGEST_SOURCES_DIR", str(directorio))
    pantalla = operador.get(SLOT_B.prefix)
    assert pantalla.status_code == 200, pantalla.status_code
    opciones = _opciones(pantalla.text)
    assert opciones, "no se ofrece ninguna fuente que elegir"
    envio = operador.post(
        "/panel/operations/ingestas",
        data={"fuente": opciones[0], "csrf_token": _csrf(operador)},
    )
    assert envio.status_code == 303, envio.text[:300]
    store = jobs_client._load_job_store()
    pendientes = store.list_jobs(status="pending", db_path=str(cola))
    assert len(pendientes) == 1, pendientes
    job_id = pendientes[0]["job_id"]

    from jobs import worker
    assert worker.run("worker-proyeccion", once=True, limit=1, db_path=str(cola)) == 1
    final = store.get_job(job_id, db_path=str(cola))
    assert final["status"] == "complete", final.get("error_message")
    return job_id


def _proyectable(propuestas: list, job_id: str, existentes: set):
    """La propuesta de la corrida que PUEDE llegar a proyectar. Tres filtros.

    Los tres corresponden a los tres motivos de omision que NO son el de este
    carril, y estan aqui para que ninguno de ellos pueda explicar un rojo:

      * predicado y direccion conocidos --si no, el sellado la excluye antes;
      * hecho NO negado --`PROJECTION_NEGATED_FACT`--;
      * y sujeto y objeto que EXISTEN en el grafo --`PROJECTION_NO_ANCHOR` y
        `PROJECTION_ENTITY_NOT_IN_GRAPH`--.

    Lo que queda despues de los tres solo puede caerse por no haber observado.
    """
    for propuesta in propuestas:
        if job_id not in (propuesta.get("package_runs") or ()):
            continue
        cuerpo = propuesta.get("proposal") or {}
        resolucion = propuesta.get("resolution") or {}
        if cuerpo.get("negated"):
            continue
        if cuerpo.get("predicate") in (None, "", "UNKNOWN"):
            continue
        if cuerpo.get("direction") in (None, "", "UNKNOWN"):
            continue
        if resolucion.get("subject") not in existentes:
            continue
        if resolucion.get("object") not in existentes:
            continue
        return propuesta
    return None


def _aprobar_proyectable(operador, cola, almacenes, monkeypatch, directorio,
                         existentes):
    job_id = _ingerir_desde(operador, cola, monkeypatch, directorio)
    propuesta = _proyectable(_propuestas(almacenes["propuestas"]), job_id, existentes)
    assert propuesta is not None, (
        "la nota de estos casos ya no produce ninguna propuesta que pueda "
        "proyectar (sin negar, con predicado y direccion, y entre entidades "
        "sembradas). Sin una, ni la insignia ni su control negativo miden nada."
    )
    _decidir(propuesta, "APPROVE")
    return job_id, propuesta


@neo4j_real
def test_insignia_la_ui_proyecta_una_relacion_anclada_en_lo_OBSERVADO(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch,
    fuente_proyectable
):
    """/panel -> apply -> worker REAL -> Neo4j -> observación -> proyección.

    LA RELACIÓN QUE SÓLO PUEDE PROYECTARSE SI SE LEYÓ EL GRAFO. El ancla de la
    operación `PROJECT_RELATION` lleva `expected_version = 7` y un
    `expected_hash` computado sobre las propiedades REALES del nodo sembrado.
    Ninguna de las dos cosas es derivable de un fichero:

      * `bridge.entities_from_catalog` pone `version = 0`, no 7;
      * y su `state_hash` sale de `sha256({entity_id, entity_type, version})`,
        que es reconstruible sin haber mirado el grafo -- plausible y falso.

    Por eso la comparación final no es «hay una proyección» (eso se pondría
    verde con un ancla inventada) sino que el ancla del plan es IGUAL a la del
    nodo que está en Neo4j.
    """
    workspace = "ws-cofradia"
    anclas = _sembrar_entidades(grafo, workspace, _catalogo_del_ejemplo())
    assert anclas, "sin entidades sembradas este caso no mide nada"

    job_id, _ = _aprobar_proyectable(
        operador, cola, almacenes, monkeypatch, fuente_proyectable, set(anclas)
    )
    # SELLADO LIMPIO, y desde el Corte 5 eso AFIRMA algo: el acuse sólo es
    # `PLAN_SEALED` a secas cuando NINGUNA relación aprobada se quedó sin
    # proyectar. Si se hubiera quedado alguna, el panel diría
    # `PLAN_SEALED_SIN_PROYECCION` y este caso lo vería.
    assert _aviso_de(_sellar(operador, job_id)) == "PLAN_SEALED"

    operaciones = _operaciones_del_plan(almacenes["base"])
    proyecciones = _proyecciones(operaciones)
    assert proyecciones, (
        "el plan sellado desde la UI no trae ni una `PROJECT_RELATION` pese a "
        "haber leído el grafo. Operaciones: "
        f"{sorted({o.get('operation_type') for o in operaciones})}"
    )

    # EL ANCLA ES LA DEL NODO OBSERVADO, no una plausible.
    for operacion in proyecciones:
        objetivo = operacion["target_entity_id"]
        assert objetivo in anclas, (
            f"la proyección se ancló en {objetivo}, que no está sembrada en el "
            "grafo: el ancla no puede venir de una observación"
        )
        esperada = anclas[objetivo]
        assert operacion["expected_version"] == esperada["version"], operacion
        assert operacion["expected_hash"]["value"] == esperada["state_hash"], (
            "el `expected_hash` del plan no es el del nodo real: el ancla se "
            "derivó en vez de observarse"
        )

    # Y LA RELACIÓN QUEDA NAVEGABLE EN EL GRAFO, con procedencia.
    assert _aviso_de(_aplicar(operador, job_id)) == "PLAN_APPLIED"
    esperadas = {
        (o["payload"]["subject_entity_id"], o["payload"]["object_entity_id"])
        for o in proyecciones
    }
    with grafo.session() as sesion:
        aristas = sesion.run(
            "MATCH (a:V3Entity {workspace: $ws})-[r]->(b:V3Entity {workspace: $ws}) "
            "RETURN a.entity_id AS sujeto, b.entity_id AS objeto, type(r) AS tipo "
            "ORDER BY a.entity_id, b.entity_id",
            ws=workspace,
        ).data()
    assert aristas, "el apply no dejó ninguna arista entre entidades"
    observadas = {(f["sujeto"], f["objeto"]) for f in aristas}
    assert esperadas <= observadas, (
        f"lo proyectado por el plan no está en el grafo: plan={sorted(esperadas)} "
        f"grafo={sorted(observadas)}"
    )

    # LA PROCEDENCIA SIGUE INTACTA: el apply se completó entero, no a medias.
    fila = _filas_de_plan(almacenes["base"])[0]
    assert fila["state"] == "applied", fila["state"]
    assert fila["apply_id"], "un apply sin identidad durable no es auditable"


@neo4j_real
def test_control_con_driver_None_la_relacion_se_cae_POR_NO_OBSERVAR(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch, caplog,
    fuente_proyectable
):
    """EL CONTROL QUE DECIDE EL CARRIL: el rojo, y POR QUÉ es rojo.

    Mismo montaje exacto que la insignia --mismas entidades sembradas, misma
    fuente, mismo operador, mismo grafo-- y UNA sola mutación: la llamada al
    núcleo vuelve a recibir `driver=None`, que es literalmente el estado del
    producto antes de este corte.

    Lo que se comprueba no es «se puso rojo». Un rojo por credenciales, por el
    gate, por `PLAN_NOT_SEALED` o por una excepción se leería igual y no
    probaría nada. Se comprueba que:

      1. TODO LO DEMÁS SIGUE FUNCIONANDO: la ingesta termina `complete`, la
         propuesta aparece, la aprobación se registra y el sellado responde
         `PLAN_SEALED`. No hay ningún otro fallo que pudiera explicar la
         ausencia.
      2. Lo ÚNICO que desaparece del plan es la `PROJECT_RELATION`.
      3. Y el motivo que el producto declara es EXACTAMENTE
         `PROJECTION_ANCHOR_NOT_OBSERVED`, sin ningún otro código mezclado.
    """
    workspace = "ws-cofradia"
    anclas = _sembrar_entidades(grafo, workspace, _catalogo_del_ejemplo())

    # LA MUTACIÓN. Se envuelve la llamada al núcleo en vez de devolver `None`
    # desde el abridor: así el resto del manejador --incluido el `close()` del
    # bloque `finally`-- se ejerce igual, y lo único que cambia es el argumento
    # bajo estudio. Devolver `None` del abridor rompería el cierre y el caso se
    # pondría rojo por un `AttributeError`, que es el rojo equivocado.
    from jobs.handlers import ingest_v3 as handler_mod

    nucleo = handler_mod.run_ingest

    def sin_observar(*args, **kwargs):
        kwargs["driver"] = None
        return nucleo(*args, **kwargs)

    monkeypatch.setattr(handler_mod, "run_ingest", sin_observar)

    with caplog.at_level("WARNING", logger="panel.v3_apply"):
        job_id, _ = _aprobar_proyectable(
            operador, cola, almacenes, monkeypatch, fuente_proyectable,
            set(anclas),
        )
        # (1) NADA MÁS SE HA ROTO, **Y EL OPERADOR SE ENTERA**.
        #
        # Las dos mitades importan. Que el sellado termine bien descarta que
        # este rojo venga de otro sitio; y que el acuse sea
        # `PLAN_SEALED_SIN_PROYECCION` --y no `PLAN_SEALED` a secas-- es lo que
        # convierte la omisión en algo que una persona ve. Antes del Corte 5
        # esto era un `PLAN_SEALED` limpio con cero proyecciones: cierto y
        # engañoso a la vez.
        assert _aviso_de(_sellar(operador, job_id)) == "PLAN_SEALED_SIN_PROYECCION"

    operaciones = _operaciones_del_plan(almacenes["base"])
    assert operaciones, (
        "el plan sellado salió vacío: entonces la ausencia de proyección no se "
        "distingue de «no había nada que planificar» y el control no mide nada"
    )

    # (2) LO ÚNICO QUE FALTA ES LA PROYECCIÓN.
    assert _proyecciones(operaciones) == [], (
        "con `driver=None` el plan trae una proyección: entonces el ancla se "
        "está dando por observada sin haber mirado el grafo, que es justo lo "
        "que la integridad del apply prohíbe"
    )

    # (3) Y EL MOTIVO ES EL QUE TIENE QUE SER, no otro.
    avisos = [r.getMessage() for r in caplog.records
              if "sin proyeccion" in r.getMessage()]
    assert avisos, (
        "el producto omitió la proyección SIN DECIRLO. Una omisión en silencio "
        f"es el defecto original. Avisos: {[r.getMessage() for r in caplog.records]}"
    )
    codigos = set()
    for aviso in avisos:
        for codigo in ("PROJECTION_ANCHOR_NOT_OBSERVED", "PROJECTION_NO_ANCHOR",
                       "PROJECTION_NEGATED_FACT", "PROJECTION_ENTITY_NOT_IN_GRAPH"):
            if codigo in aviso:
                codigos.add(codigo)
    assert codigos == {"PROJECTION_ANCHOR_NOT_OBSERVED"}, (
        f"el rojo llegó por otro motivo: {sorted(codigos)}. Con las entidades "
        "sembradas en el grafo y el hecho sin negar, el ÚNICO motivo legítimo "
        "de omisión es no haber observado el ancla. Si aparece otro código, "
        "este control no está midiendo lo que dice."
    )


@neo4j_real
def test_el_worker_observa_pero_NO_escribe_durante_la_ingesta(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """LA FRONTERA NUEVA, MEDIDA POR EFECTO: la ingesta lee y no toca nada.

    El worker gana capacidad de LEER el grafo. Que no gane la de escribir no se
    afirma leyendo un comentario ni contando apariciones de `apply=False`: se
    mide comparando el grafo ANTES y DESPUÉS de la ingesta, por identidad
    durable y con una consulta por cosa contada.

    CALIBRACIÓN. El testigo sabe ponerse rojo: sembrar una entidad más entre
    las dos fotos cambia el conjunto y la comparación falla. Por eso la
    afirmación es de igualdad de conjuntos y no «no hubo excepciones».
    """
    workspace = "ws-cofradia"
    _sembrar_entidades(grafo, workspace, _catalogo_del_ejemplo())

    def foto() -> dict:
        with grafo.session() as sesion:
            entidades = sesion.run(
                "MATCH (n:V3Entity {workspace: $ws}) "
                "RETURN n.entity_id AS id, n.version AS v, n.state_hash AS h "
                "ORDER BY n.entity_id", ws=workspace,
            ).data()
            afirmaciones = sesion.run(
                "MATCH (a:V3Assertion {workspace: $ws}) "
                "RETURN a.assertion_id AS id ORDER BY a.assertion_id", ws=workspace,
            ).data()
            aristas = sesion.run(
                "MATCH (:V3Entity {workspace: $ws})-[r]->(:V3Entity {workspace: $ws}) "
                "RETURN count(r) AS n", ws=workspace,
            ).single()["n"]
        return {"entidades": entidades, "afirmaciones": afirmaciones, "aristas": aristas}

    antes = foto()
    assert antes["entidades"], "sin entidades sembradas la foto no compara nada"

    job_id = _ingerir(operador, cola, monkeypatch)
    assert job_id, "la ingesta no llegó a correr"

    despues = foto()
    assert despues == antes, (
        "la ingesta modificó el grafo. La conexión que el Corte 5 abre es de "
        f"SOLO LECTURA. antes={antes} despues={despues}"
    )


# ===========================================================================
# SLICE 2 · CORTE 5 — FALLO CERRADO: SIN GRAFO NO HAY INGESTA
# ===========================================================================
#
# LA REGLA. Desde el Corte 5 la ingesta del panel necesita OBSERVAR el grafo:
# sin driver, el ancla del plan sale con `observed: false` y el sellado omite
# toda proyección. Si el grafo no se puede mirar, el job no se completa en
# silencio con una corrida que parece buena: falla, y dice por qué.
#
# LO QUE ESTOS CASOS IMPIDEN QUE VUELVA. Una «ruta de repuesto» que degradase a
# `driver=None` produciría exactamente el defecto original —una ingesta que
# termina `complete` y cuyo plan no puede proyectar nada— sin un solo error por
# el camino. Aquí se comprueba que no existe.

def _sin_doble(monkeypatch, doble):
    """Devuelve el abridor DE VERDAD a su sitio.

    El módulo instala un grafo de mentira para todos sus casos; estos tres
    vienen precisamente a medir qué pasa cuando no hay grafo, así que con el
    doble puesto no medirían nada.
    """
    from jobs.handlers import ingest_v3 as handler_mod

    monkeypatch.setattr(handler_mod, "_driver_de_observacion", doble.real)


def _ingesta_fallida(operador, cola, monkeypatch) -> dict:
    """Encola desde el panel, corre el worker, y devuelve el job resultante."""
    monkeypatch.setenv("S9K_INGEST_SOURCES_DIR", str(EJEMPLOS))
    pantalla = operador.get(SLOT_B.prefix)
    assert pantalla.status_code == 200, pantalla.status_code
    opciones = _opciones(pantalla.text)
    assert opciones, "no se ofrece ninguna fuente que elegir"
    envio = operador.post(
        "/panel/operations/ingestas",
        data={"fuente": opciones[0], "csrf_token": _csrf(operador)},
    )
    assert envio.status_code == 303, envio.text[:300]
    store = jobs_client._load_job_store()
    job_id = store.list_jobs(status="pending", db_path=str(cola))[0]["job_id"]

    from jobs import worker
    worker.run("worker-fallo-cerrado", once=True, limit=1, db_path=str(cola))
    return store.get_job(job_id, db_path=str(cola))


def test_sin_conexion_declarada_la_ingesta_NO_se_completa(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, _grafo_de_mentira
):
    """No hay grafo declarado -> ERROR con código estable, y NADA ingerido.

    Lo que se mide no es sólo que falle: que el desenlace sea PERMANENTE (el
    worker no lo devuelve a la cola, porque nadie va a declarar la conexión
    entre el primer intento y el tercero) y que el almacén de propuestas se
    quede VACÍO. Una ingesta a medias que dejara propuestas sin observar sería
    el defecto original con otro nombre.
    """
    _sin_doble(monkeypatch, _grafo_de_mentira)
    for variable in ("S9K_NEO4J_URI", "S9K_NEO4J_USER", "S9K_NEO4J_PASSWORD_FILE"):
        monkeypatch.delenv(variable, raising=False)

    job = _ingesta_fallida(operador, cola, monkeypatch)

    assert job["status"] == "failed", job
    assert job["error_message"].startswith("GRAPH_OBSERVATION_UNCONFIGURED:"), (
        f"el operador lee otro motivo: {job['error_message']!r}"
    )
    # NI UNA RUTA NI UN DETALLE TÉCNICO EN LO QUE EL PANEL ENSEÑA.
    assert "/" not in job["error_message"], job["error_message"]
    # NI UNA PROPUESTA. `tmp_path` siempre existe, así que «no hay fichero» se
    # comprueba enumerando el directorio, no preguntando si está.
    escritas = (
        sorted(almacenes["propuestas"].glob("*.json"))
        if almacenes["propuestas"].exists() else []
    )
    assert escritas == [], (
        f"la ingesta falló y aun así dejó propuestas sin observar: {escritas}"
    )


def test_el_codigo_de_grafo_ausente_NO_se_reintenta(monkeypatch):
    """PERMANENTE, y declarado por el handler, no adivinado por el worker.

    `worker.process_one` decide si devuelve el job a la cola consultando
    `exc.retryable`. Aquí se comprueba la declaración de los dos códigos, que
    es lo único que el worker no puede saber por su cuenta: una conexión que
    nadie ha declarado no aparece entre dos intentos; un grafo que no responde
    ahora sí puede responder luego.
    """
    from jobs.handlers.ingest_v3 import IngestV3Error

    assert IngestV3Error("GRAPH_OBSERVATION_UNCONFIGURED").retryable is False
    assert IngestV3Error("GRAPH_OBSERVATION_UNAVAILABLE").retryable is True
    assert IngestV3Error("GRAPH_CREDENTIAL_UNUSABLE").retryable is False


def test_una_credencial_legible_por_todos_no_se_usa(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, tmp_path,
    _grafo_de_mentira
):
    """Un secreto legible por la máquina entera no es un secreto.

    `knowledge_v3.driver_neo4j` rechaza el fichero antes de leerlo, y el
    handler lo trata como defecto de DECLARACIÓN (permanente), no como
    indisponibilidad: unos permisos flojos no se arreglan reintentando.
    """
    _sin_doble(monkeypatch, _grafo_de_mentira)
    fichero = tmp_path / "clave-abierta"
    fichero.write_text("lo-que-sea", encoding="utf-8")
    fichero.chmod(0o644)
    monkeypatch.setenv("S9K_NEO4J_URI", "bolt://127.0.0.1:7687")
    monkeypatch.setenv("S9K_NEO4J_USER", "neo4j")
    monkeypatch.setenv("S9K_NEO4J_PASSWORD_FILE", str(fichero))

    job = _ingesta_fallida(operador, cola, monkeypatch)

    assert job["status"] == "failed", job
    # RC1-G02: la conexión SÍ está declarada; lo inutilizable es la credencial.
    assert job["error_message"].startswith("GRAPH_CREDENTIAL_UNUSABLE:"), (
        f"un fichero de credencial abierto se está tratando como otra cosa: "
        f"{job['error_message']!r}"
    )
    assert job["error_code"] == "GRAPH_CREDENTIAL_UNUSABLE", job


def test_un_grafo_que_no_responde_se_distingue_de_uno_no_declarado(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, tmp_path,
    _grafo_de_mentira
):
    """DECLARADO pero CAÍDO: otro código, y reintentable.

    Los dos desenlaces acaban en ERROR y para el operador no son lo mismo: uno
    lo arregla quien administra el despliegue y el otro se pasa solo. Un único
    código para los dos convertiría «vuelve a intentarlo» en un consejo falso
    la mitad de las veces.

    La conexión apunta a un puerto libre de loopback: se rechaza de inmediato,
    sin esperas ni red externa.
    """
    _sin_doble(monkeypatch, _grafo_de_mentira)
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        puerto = s.getsockname()[1]

    fichero = tmp_path / "clave-cerrada"
    fichero.write_text("lo-que-sea", encoding="utf-8")
    fichero.chmod(0o600)
    monkeypatch.setenv("S9K_NEO4J_URI", f"bolt://127.0.0.1:{puerto}")
    monkeypatch.setenv("S9K_NEO4J_USER", "neo4j")
    monkeypatch.setenv("S9K_NEO4J_PASSWORD_FILE", str(fichero))

    job = _ingesta_fallida(operador, cola, monkeypatch)

    assert job["error_message"].startswith("GRAPH_OBSERVATION_UNAVAILABLE:"), (
        f"un grafo declarado y caído no se distingue de uno sin declarar: "
        f"{job['error_message']!r}"
    )


def test_los_codigos_nuevos_los_sabe_pintar_el_panel():
    """Un código que el panel no sabe pintar es un mensaje mudo.

    Misma comprobación cruzada que ya existía para el resto del vocabulario del
    handler, extendida a los dos códigos del Corte 5.
    """
    from app import panel_errors
    from jobs.handlers.ingest_v3 import CODIGOS

    for codigo in ("GRAPH_OBSERVATION_UNCONFIGURED", "GRAPH_OBSERVATION_UNAVAILABLE",
                   "GRAPH_CREDENTIAL_UNUSABLE"):
        assert codigo in CODIGOS, codigo
        assert codigo in panel_errors.CATALOGO, (
            f"{codigo} sale del worker y el panel no tiene frase para él"
        )


def test_una_URI_con_esquema_no_soportado_es_PERMANENTE(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch, tmp_path,
    _grafo_de_mentira
):
    """Un defecto de DECLARACIÓN no se puede disfrazar de indisponibilidad.

    `http://` no es un esquema que el controlador soporte, y nadie lo va a
    corregir entre el primer intento y el tercero. Antes salía
    `GRAPH_OBSERVATION_UNAVAILABLE`, que es REINTENTABLE y cuya frase dice
    «puedes volver a intentarlo cuando el grafo responda»: un consejo falso que
    además gasta los tres intentos del worker mientras la pantalla sigue
    diciendo que el trabajo está en la cola.
    """
    _sin_doble(monkeypatch, _grafo_de_mentira)
    fichero = tmp_path / "clave-esquema"
    fichero.write_text("lo-que-sea", encoding="utf-8")
    fichero.chmod(0o600)
    monkeypatch.setenv("S9K_NEO4J_URI", "http://127.0.0.1:7687")
    monkeypatch.setenv("S9K_NEO4J_USER", "neo4j")
    monkeypatch.setenv("S9K_NEO4J_PASSWORD_FILE", str(fichero))

    job = _ingesta_fallida(operador, cola, monkeypatch)

    assert job["error_message"].startswith("GRAPH_OBSERVATION_UNCONFIGURED:"), (
        f"una URI con esquema no soportado sigue clasificándose mal: "
        f"{job['error_message']!r}"
    )


def test_una_credencial_rechazada_por_el_servidor_es_PERMANENTE(monkeypatch):
    """Usuario o contraseña que el servidor rechaza: el grafo responde BIEN.

    Lo que está mal es lo declarado, así que reintentar no lo arregla. Se mide
    sobre el clasificador y por CLASE de excepción --no por el texto del
    mensaje, que cambia entre versiones del controlador-- que es exactamente
    como lo decide el producto.
    """
    from neo4j.exceptions import AuthError, ConfigurationError, ServiceUnavailable

    from jobs.handlers import ingest_v3

    assert ingest_v3._clasificar(AuthError("credencial rechazada")) == \
        "GRAPH_OBSERVATION_UNCONFIGURED"
    assert ingest_v3._clasificar(ConfigurationError("esquema raro")) == \
        "GRAPH_OBSERVATION_UNCONFIGURED"
    # EL CONTROL POSITIVO: lo que SÍ es transitorio se queda reintentable.
    # Sin esto, clasificarlo TODO como permanente pasaría igual de verde.
    assert ingest_v3._clasificar(ServiceUnavailable("el grafo no responde")) == \
        "GRAPH_OBSERVATION_UNAVAILABLE"
    assert ingest_v3._clasificar(RuntimeError("cualquier otra cosa")) == \
        "GRAPH_OBSERVATION_UNAVAILABLE"


# ===========================================================================
# EL AVISO DE LA OMISIÓN, PINTADO — la mitad de (d) que mira al operador
# ===========================================================================
#
# POR QUÉ ESTE BLOQUE EXISTE, Y POR QUÉ ES EL MISMO ERROR DOS VECES.
#
# El Corte 5 hace que el sellado con relaciones omitidas responda
# `PLAN_SEALED_SIN_PROYECCION` en vez de `PLAN_SEALED`. Todos los casos de
# arriba comprueban ese código **en el parámetro de la redirección**, y ni uno
# pide la página. Medido: retirando `PLAN_SEALED_SIN_PROYECCION` de
# `ACUSES_DE_EXITO`, `_aviso()` devuelve `None` --el código deja de estar en el
# catálogo de éxitos y tampoco está en `panel_errors.CATALOGO`--, **el bloque
# del aviso desaparece entero de la pantalla**, el operador vuelve al éxito
# mudo exacto que este corte viene a cerrar, y la suite del visor seguía en
# VERDE e idéntica al baseline.
#
# Es la misma forma de falso verde que ya se cerró en la pantalla de resultado
# (`test_resultado_procedencia.py`): afirmar la PROPIEDAD y no el HTML. Aquí se
# cierra en la superficie que de verdad avisa al operador.

def _pantalla_operaciones(operador, job_id: str, aviso: str) -> str:
    """La pantalla de Operaciones tal y como la deja el 303 del sellado.

    Se pide el MISMO GET al que el POST redirige --mismo `solicitado`, mismo
    `aviso`-- en vez de seguir la redirección, porque el cliente del arnés no
    la sigue. Lo que se mira es el HTML servido, no el destino del `Location`.
    """
    r = operador.get(f"{SLOT_B.prefix}?solicitado={job_id}&aviso={aviso}")
    assert r.status_code == 200, r.status_code
    return r.text


def _bloque_aviso(html: str) -> str:
    """El bloque del acuse, o cadena vacía si la pantalla no pinta ninguno."""
    hallazgo = re.search(r'<section[^>]*data-role="aviso".*?</section>', html, re.S)
    return hallazgo.group(0) if hallazgo else ""


def test_la_pantalla_AVISA_de_que_alguna_relacion_no_se_anadira(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch,
    _grafo_de_mentira
):
    """EL TESTIGO QUE FALTABA. El aviso tiene que estar en el HTML.

    Recorrido real: se ingiere desde el panel, se aprueba una propuesta que no
    puede proyectar, se sella con el formulario real, y **se pide la pantalla**
    con el acuse que el sellado dejó en la URL.

    Lo que se afirma no es el código en el `Location` --eso ya lo miden los
    casos de arriba-- sino que el operador **lee una advertencia**: el bloque
    del acuse existe, lleva ese código, y su texto dice que algo aprobado no se
    va a añadir.
    """
    # Una propuesta CON UN ALTA SIN APROBAR: la omision es segura y su acuse el
    # de la causa (RC2-05 H14). No depende de lo que el corpus haga con la
    # primera propuesta aplicable.
    job_id = _ingerir(operador, cola, monkeypatch)
    propuesta, _altas = _propuesta_con_altas(_propuestas(almacenes["propuestas"]), job_id)
    assert propuesta is not None, "RC2-05 SIN CORPUS: no hay propuesta con extremo alta"
    _decidir(propuesta, "APPROVE")
    respuesta = _sellar(operador, job_id)
    aviso = _aviso_de(respuesta)
    assert aviso == "PLAN_SEALED_SIN_PROYECCION_ALTA", aviso

    bloque = _bloque_aviso(_pantalla_operaciones(operador, job_id, aviso))

    assert bloque, (
        "la pantalla no pinta NINGÚN bloque de acuse para "
        f"{aviso}. El operador recibe un éxito mudo: sellado, cero "
        "relaciones añadidas y ni una palabra. Es EL defecto que este corte "
        "cierra."
    )
    assert f'data-aviso-code="{aviso}"' in bloque, bloque[:300]
    # Y DICE LO QUE HA PASADO, no sólo que algo pasó. Se comprueba el fondo del
    # mensaje --que algo aprobado NO se va a añadir-- y no la frase literal,
    # que se puede reescribir sin que el defecto vuelva.
    assert "no se va a añadir" in bloque, bloque[:400]
    assert "relaciones" in bloque, bloque[:400]


def test_el_sellado_limpio_NO_asusta_al_operador(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch,
    _grafo_de_mentira
):
    """CONTROL POSITIVO del anterior: la pantalla sabe decir las dos cosas.

    Sin éste, pintar SIEMPRE la advertencia --incluso cuando no falta nada--
    pasaría igual de verde, y el aviso se volvería ruido que el operador
    aprende a ignorar. Que es otra forma de no avisar.

    `PLAN_SEALED` se pide directamente: es un acuse del catálogo cerrado y la
    pantalla lo valida contra él, así que no hace falta fabricar una corrida
    que selle limpio para comprobar qué pinta con ese código.
    """
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    _sellar(operador, job_id)

    bloque = _bloque_aviso(_pantalla_operaciones(operador, job_id, "PLAN_SEALED"))

    assert bloque, "la pantalla tampoco pinta el acuse limpio"
    assert 'data-aviso-code="PLAN_SEALED"' in bloque, bloque[:300]
    assert "no se va a añadir" not in bloque, (
        "el sellado LIMPIO está avisando de relaciones que no se añaden: un "
        "aviso que sale siempre es un aviso que nadie lee"
    )


# ===========================================================================
# SLICE 2 · CORTE 3 — DE «APLICADO» A LO QUE REALMENTE SE APLICÓ
#
# EL DEFECTO, MEDIDO sobre el HTML real que servía `/panel/operations` con un
# plan en `applied`, antes de este corte:
#
#     data-plan-desenlace  ['applied']
#     <a href=...>         []          <-- CERO enlaces en todo el bloque
#
# La operación terminaba, la pantalla decía «ya forma parte del conocimiento»
# y ahí se acababa el producto. Para ver QUÉ se escribió, de dónde venía y con
# qué evidencia había que salir a la línea de comandos o a Neo4j Browser.
#
# LO QUE NO SE CONSTRUYE AQUÍ. La pantalla de resultado (`/panel/resultado`) y
# la de evidencia ya existían, montadas y con su autorización; el `apply_id`
# ya estaba en la fila de `sealed_plans`. El corte PUBLICA EL CAMINO; no
# inventa una consulta al grafo, no toca el writer y no añade ninguna ACL.
#
# EN QUÉ CAPA MIDE CADA CASO, dicho y no presupuesto:
#
#   * capa «usable desde el producto» — los casos de esta sección sin marca
#     corren siempre: piden el HTML real, enumeran lo que el bloque ofrece y
#     comprueban que la identidad enlazada es EXACTAMENTE la que el almacén
#     registró. No necesitan grafo para ser ciertos, y no lo fingen.
#   * capa «ejercida contra infra real» — el caso `neo4j_real` recorre el
#     camino entero: aplica de verdad, SIGUE el enlace y comprueba que la
#     pantalla de destino responde y enseña lo que esa ejecución escribió.
#     Sin `S9K_WRITER_NEO4J_REAL=1` se OMITE, y omitido no es verde.
# ===========================================================================

#: La forma que el producto exige a un `apply_id` (`writer/apply_identity.py`).
#: Se escribe aquí con un dígito distinto en cada caso para que dos ejecuciones
#: del arnés NO compartan identidad: si las compartieran, un enlace cruzado
#: —el defecto de atribución que este corte tiene que impedir— se vería igual
#: de bien que uno correcto.
def _identidad_de_apply(semilla: str) -> str:
    return "apply:" + (semilla * 32)[:32]


#: La pantalla de destino está APAGADA por defecto (`S9K_PANEL_RESULTADO_ENABLED`).
FLAG_RESULTADO = "S9K_PANEL_RESULTADO_ENABLED"


@pytest.fixture
def resultado_on(monkeypatch):
    """La pantalla de destino, SERVIDA. Se enciende explícitamente.

    No se mete en `paneles_on`: que el destino esté apagado es un estado
    legítimo del despliegue y hay un caso que lo mide. Si estuviera siempre
    encendido, ese caso no podría existir.
    """
    monkeypatch.setenv(FLAG_RESULTADO, "true")


def _aplicar_en_el_almacen(almacenes, *, apply_id, complete=True, notes=None):
    """Lleva el plan a `applied`/`partial` POR EL CAMINO DEL PRODUCTO.

    `claim_for_apply` + `record_apply_result` son los dos únicos sitios del
    producto que mueven ese estado; el apply real los llama a ellos. Escribir
    el `UPDATE` a mano aquí mediría una fila que el producto no sabe producir.

    Esto NO sustituye al caso con grafo: deja el ALMACÉN como lo dejaría un
    apply, que es lo que la pantalla lee, y por eso sirve para medir la
    pantalla. Lo que no mide —y no dice medir— es que el conocimiento esté
    materializado; de eso se ocupa el caso `neo4j_real` de más abajo.
    """
    from app.services.v3_review import ReviewService

    fila = _fila_de_plan(almacenes["base"])
    store = ReviewService().store
    reserva = store.claim_for_apply(plan_id=fila["plan_id"], now="2026-01-01T00:00:00Z")
    assert reserva["claimed"], (
        "el plan no se dejó reservar: el caso no llega a medir ningún desenlace"
    )
    store.record_apply_result(
        plan_id=fila["plan_id"], apply_id=apply_id, ok=True,
        now="2026-01-01T00:00:01Z", applied_operations=1,
        notes=list(notes or ["APPLY_PROVENANCE_PERSISTED"]), complete=complete,
    )
    return _fila_de_plan(almacenes["base"])


def _camino(bloque: dict) -> dict:
    """Lo que el bloque ofrece COMO CAMINO. Enumerado del marcado real.

    Devuelve el código del desenlace del camino y los `href` que el bloque
    contiene. Los `href` se leen de TODO el bloque, no sólo del párrafo
    esperado: así un enlace que apareciera donde no debe también se ve.
    """
    texto = bloque.get("texto", "")
    codigos = re.findall(r'data-plan-resultado="([^"]*)"', texto)
    enlaces = re.findall(r'<a [^>]*href="([^"]*)"', texto)
    return {"codigos": codigos, "enlaces": enlaces, "texto": texto}


def _primer_enlace(camino: dict) -> str:
    """El enlace del camino, o un ROJO QUE DICE SU CAUSA.

    Sin esto, un bloque sin enlaces se cae con un `IndexError` pelado, y un
    rojo que no dice por qué se lee igual que una avería del arnés. La
    calibración de este corte exige lo contrario: cada rojo nombra el defecto
    que lo produce.
    """
    assert camino["enlaces"], (
        "el bloque del plan no publica NINGÚN enlace, así que desde «aplicado» "
        "no se puede llegar a lo que se aplicó; desenlace del camino "
        f"pintado: {camino['codigos']}"
    )
    return camino["enlaces"][0]


def _vista_aplicada(operador, cola, almacenes, monkeypatch, *, apply_id,
                    complete=True):
    """Aprobar -> sellar -> dejar el almacén aplicado -> PEDIR LA PANTALLA."""
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    fila = _aplicar_en_el_almacen(almacenes, apply_id=apply_id, complete=complete)
    bloque = _bloque_plan(_panel(operador, job_id))
    assert bloque, "la pantalla no pinta el bloque del plan: no se mide nada"
    return job_id, fila, bloque


# ---------------------------------------------------------------------------
# EL CASO QUE FIJA EL DEFECTO: desde «aplicado» HAY camino, y es EL SUYO
# ---------------------------------------------------------------------------

def test_desde_aplicado_la_pantalla_OFRECE_el_camino_a_lo_aplicado(
    real_app, paneles_on, resultado_on, cola, operador, almacenes, monkeypatch
):
    """El acuse de «aplicado» deja de ser un callejón sin salida.

    Se pide el HTML REAL y se enumera el bloque. Lo que se afirma no es «hay
    un enlace» —cualquier enlace pondría eso verde— sino que el enlace apunta
    a la pantalla de resultado CON LA IDENTIDAD DURABLE QUE EL ALMACÉN
    REGISTRÓ. Identidad contra identidad: un `apply_id` plausible pero distinto
    llevaría al operador al resultado de otra ejecución, y eso es fabricar
    procedencia.
    """
    identidad = _identidad_de_apply("b")
    _, fila, bloque = _vista_aplicada(
        operador, cola, almacenes, monkeypatch, apply_id=identidad)

    assert bloque["atributos"]["estado"] == "applied", bloque["atributos"]
    camino = _camino(bloque)
    assert camino["codigos"] == ["disponible"], (
        "desde «aplicado» la pantalla no ofrece camino a lo aplicado: el "
        f"desenlace del camino es {camino['codigos']}"
    )
    assert camino["enlaces"], (
        "el bloque dice que hay camino y no publica ningún enlace: el operador "
        "sigue sin poder llegar a lo que se escribió"
    )
    destino = _primer_enlace(camino)

    # LA IDENTIDAD, contra la del almacén. No contra una cadena escrita aquí.
    assert fila["apply_id"] == identidad, fila["apply_id"]
    assert identidad in destino, (
        f"el enlace no lleva la identidad de ESTA ejecución: destino={destino} "
        f"identidad registrada={fila['apply_id']}"
    )
    # Y el ÁMBITO, sin el cual el destino caería al workspace por defecto y
    # enseñaría —o negaría— una ejecución que no es ésta.
    assert f"workspace={fila['workspace']}" in destino, (
        "el enlace no lleva el ámbito de la ejecución, así que el destino caerá "
        "al workspace por defecto del despliegue y enseñará —o negará— una "
        f"ejecución que no es ésta: destino={destino}")
    assert 'data-role="ver-lo-aplicado"' in camino["texto"]


def test_el_enlace_resuelve_a_la_pantalla_de_resultado_y_esta_responde(
    real_app, paneles_on, resultado_on, cola, operador, almacenes, monkeypatch
):
    """El enlace se SIGUE, y el destino es la pantalla de resultado.

    QUÉ MIDE Y QUÉ NO. Mide que el `href` publicado es una ruta REAL de esta
    app —resuelve al endpoint `resultado_de_ejecucion` con ESTE `apply_id`— y
    que al pedirla NO se responde con el 404 del interruptor apagado ni con un
    error del servidor. NO mide que la pantalla enseñe conocimiento: sin grafo
    no hay nada que enseñar, y afirmar lo contrario sería el falso verde que
    este programa persigue. Eso lo mide el caso `neo4j_real`.
    """
    identidad = _identidad_de_apply("c")
    _, _, bloque = _vista_aplicada(
        operador, cola, almacenes, monkeypatch, apply_id=identidad)
    destino = _primer_enlace(_camino(bloque))

    # RESUELVE, y resuelve a ESE endpoint. `route_index` da el patrón; aquí se
    # comprueba que la ruta pedida es la de esa pantalla y no otra parecida.
    from urllib.parse import urlsplit

    from app.routers.resultado import PREFIJO, RUTA_RESULTADO
    esperado = real_app.url_path_for(RUTA_RESULTADO, apply_id=identidad)
    camino_del_enlace = urlsplit(destino).path
    assert camino_del_enlace == esperado, (
        "el enlace del acuse no es la ruta de la pantalla de resultado para "
        f"ESTA ejecución: publicado={camino_del_enlace} esperado={esperado}")
    assert camino_del_enlace.startswith(PREFIJO), (
        f"el enlace sale del espacio de la pantalla de resultado: {destino}")

    respuesta = operador.get(destino)
    assert respuesta.status_code != 500, respuesta.text[:300]
    assert respuesta.status_code != 302, (
        "el enlace lleva a un login: el rol que puede aplicar no puede ver lo "
        "que aplicó"
    )
    # EL `in (200, 404, 503)` QUE HABÍA AQUÍ ERA DECORATIVO: los tres son los
    # únicos desenlaces que esta ruta puede dar una vez descartados el 500 y el
    # 302, así que no había nada que pudiera ponerlo rojo. Un testigo vacío.
    #
    # Se sustituye por lo que sí es portante sin grafo: que la negación, si la
    # hay, NO venga del INTERRUPTOR. Encendido y apagado dan los dos 404 y se
    # ven igual; lo que los distingue es el cuerpo, y `RESULT_NOT_FOUND` sólo
    # lo emite el camino que ya pasó la puerta del interruptor.
    if respuesta.status_code == 404:
        assert "RESULT_NOT_FOUND" in respuesta.text, (
            "el destino responde 404 por algo que NO es «no hay resultado»: si "
            "es el interruptor, el panel está publicando un enlace hacia una "
            f"pantalla que no se sirve. Cuerpo: {respuesta.text[:200]}")


# ---------------------------------------------------------------------------
# CONTROLES NEGATIVOS EN LAS DOS DIRECCIONES
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("estado_esperado", ["sealed"])
def test_sin_haber_escrito_NO_se_ofrece_camino_a_lo_aplicado(
    real_app, paneles_on, resultado_on, cola, operador, almacenes, monkeypatch,
    estado_esperado,
):
    """LA OTRA DIRECCIÓN. Un plan sellado no ha escrito nada todavía.

    El arreglo podía derivar a ofrecer el camino siempre que hubiera plan. Un
    enlace a «lo que se aplicó» sobre algo que no se ha aplicado afirma una
    escritura que no ocurrió — la misma clase de falso éxito que este módulo
    lleva cerrando desde B2.
    """
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    bloque = _bloque_plan(_panel(operador, job_id))
    assert bloque["atributos"]["estado"] == estado_esperado, bloque["atributos"]

    camino = _camino(bloque)
    assert camino["codigos"] == [], (
        "la pantalla ofrece un camino a «lo aplicado» sobre un plan que NO se "
        f"ha aplicado: {camino['codigos']}"
    )
    assert "ver-lo-aplicado" not in camino["texto"], (
        "hay un enlace a lo aplicado sin que se haya aplicado nada"
    )


def test_en_vuelo_NO_se_ofrece_camino_porque_NO_SE_SABE_como_termino(
    real_app, paneles_on, resultado_on, cola, operador, almacenes, monkeypatch
):
    """`applying`: apply RESERVADO y SIN desenlace conocido.

    Ofrecer aquí el camino a «lo que se aplicó» contradiría, en la misma
    pantalla, al párrafo de arriba que dice que no consta cómo terminó.

    QUÉ CUBRE ESTE CASO, DICHO CON PRECISIÓN. Éste es el camino
    `sealed -> applying`, y se MIDIÓ que por ahí la columna `apply_id` llega a
    NULL, así que el camino se cierra por AUSENCIA DE IDENTIDAD. Con las dos
    guardas de estado fuera, este caso sigue dando `sin_identidad` y NUNCA
    `disponible`: no distingue una cosa de la otra.

    La celda que sí produce la contradicción —`disponible` sobre un apply del
    que no consta cómo terminó— la cubre el caso hermano, el de la re-reserva
    de un `partial`, donde la columna llega estampada. Allí está la tabla de
    ablación completa.

    Se dice así porque una versión anterior de este docstring afirmaba que la
    guarda de estado era redundante «porque la columna está a NULL», y ese
    razonamiento era falso: sólo vale por ESTE camino, no por el otro.
    """
    from app.services.v3_review import ReviewService

    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    fila = _fila_de_plan(almacenes["base"])
    ReviewService().store.claim_for_apply(
        plan_id=fila["plan_id"], now="2026-01-01T00:00:00Z")

    bloque = _bloque_plan(_panel(operador, job_id))
    assert bloque["atributos"]["estado"] == "applying", bloque["atributos"]
    assert "applying" in bloque["desenlace"], bloque["desenlace"]
    camino = _camino(bloque)
    assert camino["codigos"] == [], (
        "con el apply EN VUELO la pantalla ofrece camino a lo aplicado: eso "
        f"afirma un desenlace que ella misma dice no conocer ({camino['codigos']})"
    )


def test_en_vuelo_TRAS_REINTENTAR_UN_PARCIAL_tampoco_ofrece_camino(
    real_app, paneles_on, resultado_on, cola, operador, almacenes, monkeypatch
):
    """DONDE LA GUARDA DE ESTADO ACTÚA DE VERDAD. La rama que faltaba.

    EL HUECO QUE ESTE CASO CIERRA, y por qué existía. Se había afirmado que la
    guarda `estado in ('applied','partial')` era redundante «porque
    `claim_for_apply` no estampa la identidad». Medido contra el almacén real,
    es falso — y el error fue mirar UN SOLO camino hacia `applying`:

        tras apply PARCIAL        state='partial'   apply_id='apply:bbbb…'
        re-reserva                claimed=True
        EN VUELO tras re-reserva  state='applying'  apply_id='apply:bbbb…'

    `claim_for_apply` toma desde `sealed` Y desde `partial` —la reconciliación
    de un apply incompleto— y su UPDATE no toca `apply_id`; pero en `partial`
    la columna YA la estampó `record_apply_result`. Así que por ESTE camino el
    `applying` llega CON identidad bien formada, y lo único que impide que la
    pantalla ofrezca el camino a «lo que se aplicó» —contradiciendo su propio
    párrafo de «no consta cómo terminó»— es la guarda de estado.

    QUÉ APORTA ESTE CASO Y QUÉ NO, medido por ablación sobre el HTML —porque
    la regla de estado vive en DOS sitios y decir «la guarda» en singular sería
    tan inexacto como lo que vino a corregir:

        guardas RETIRADAS    sealed->applying   partial->re-reserva
        -----------------    ----------------   -------------------
        ninguna              []                 []
        sólo la del motor    []                 []
        sólo la del router   sin_identidad      sin_identidad
        LAS DOS              sin_identidad      DISPONIBLE   <- aquí

    LEER EL ENCABEZADO DESPACIO: cada fila dice qué se QUITA, no qué se pone;
    la primera es el código tal como está hoy. Va rotulado así porque el
    encabezado escueto («guardas fuera») ya se leyó del revés una vez, y
    entonces la última fila parece una contradicción.

    QUÉ SE SIGUE DE LA TABLA, con la media línea que falta:

      * Las dos bastan por separado PARA IMPEDIR `disponible`, y sólo para
        eso. Ninguna es por sí sola «la que impide» esa contradicción.
      * Pero NO son intercambiables. Retirar la del ROUTER sí es observable:
        `[]` -> `sin_identidad`, o sea la pantalla afirmaría «se escribió y no
        consta con qué identidad» sobre un plan EN VUELO. Es falso para el
        operador, aunque no sea la contradicción gorda.
      * La del MOTOR es la única cuya retirada es plenamente inobservable hoy.

    Lo que este caso cubre en exclusiva es la celda de abajo a la derecha: el
    ÚNICO escenario del módulo donde la pantalla llega a pintar `disponible`
    sobre un apply del que no consta cómo terminó. En los demás el camino se
    cierra por AUSENCIA DE IDENTIDAD, que es otra cosa y se ve igual de verde.

    Sin este caso esa celda no la alcanzaba ningún testigo, que es la forma en
    que una rama se queda fuera de toda puerta sin que nadie se entere.
    """
    from app.services.v3_review import ReviewService

    identidad = _identidad_de_apply("b")
    job_id, fila, _ = _vista_aplicada(
        operador, cola, almacenes, monkeypatch, apply_id=identidad,
        complete=False)
    assert fila["state"] == "partial", fila["state"]

    reserva = ReviewService().store.claim_for_apply(
        plan_id=fila["plan_id"], now="2026-01-02T00:00:00Z")
    assert reserva["claimed"], (
        "un `partial` no se dejó re-reservar: este caso no llega a la rama que "
        "viene a cubrir")

    en_vuelo = _fila_de_plan(almacenes["base"])
    assert en_vuelo["state"] == "applying", en_vuelo["state"]
    # LA PRECONDICIÓN QUE HACE ÚTIL A ESTE CASO. Si la columna llegara vacía,
    # el camino se cerraría por ausencia de identidad y esta prueba volvería a
    # no ejercer la guarda de estado — verde sin cubrir nada.
    assert en_vuelo["apply_id"] == identidad, (
        "la re-reserva de un `partial` ya no conserva la identidad "
        f"({en_vuelo['apply_id']!r}): esta prueba ha dejado de ejercer la "
        "guarda de estado y hay que rehacerla, no darla por buena")

    bloque = _bloque_plan(_panel(operador, job_id))
    assert bloque["atributos"]["estado"] == "applying", bloque["atributos"]
    camino = _camino(bloque)
    assert camino["codigos"] == [], (
        "con identidad estampada y el apply EN VUELO la pantalla ofrece camino "
        "a lo aplicado: afirma un desenlace que ella misma dice no conocer "
        f"({camino['codigos']})")


def test_escrito_y_sin_identidad_durable_se_dice_AUSENTE_y_no_se_calla(
    real_app, paneles_on, resultado_on, cola, operador, almacenes, monkeypatch
):
    """AUSENCIA != CERO, y tampoco silencio.

    Una fila `applied` cuya columna de identidad no tiene forma de `apply_id`
    es un apply del que SÍ hay conocimiento escrito y al que este producto no
    sabe llevar. Las dos salidas fáciles son falsas: enlazar igualmente (a un
    identificador que no existe) y no decir nada (que se lee como «no hay nada
    que ver»). La pantalla lo NOMBRA.

    RONDA 3 · ARREGLO 2: es el TESTIGO RENDERIZADO de la rama
    `identidad_ausente` (la que imprime la frase «no consta con qué
    identidad»). Hasta ahora sólo se comprobaba a nivel de diccionario
    (`test_camino_sin_identidad_causa_identidad_ausente_cuando_falta_el_apply_id`,
    en `test_s1_camino_sin_enlace_muerto.py`); aquí se pide el HTML real y se
    exige la frase exacta que el operador lee, y que NO aparezca la frase de
    la otra causa (`ambito_no_alcanza`) ni su atributo.

    NOTA DE ALCANZABILIDAD: `_vista_aplicada(..., apply_id="no-es-un-apply-id")`
    escribe esa cadena en el ALMACÉN, pero `ReviewApplyService().estado()` la
    filtra por `es_apply_id` ANTES de construir `EstadoDelPlan`
    (`v3_apply.py`), así que lo que `_camino_al_resultado` recibe es
    `estado.apply_id = None` -el caso «ausente», no el «malformado pero
    presente»-. El control positivo de ESE otro caso (que
    `_camino_al_resultado` etiquete `identidad_ausente` y no
    `ambito_no_alcanza` cuando el valor SÍ llega malformado) vive a nivel de
    función en `test_camino_apply_id_malformado_es_identidad_ausente_y_no_pregunta`,
    porque el único llamador real de esta función ya filtra antes de
    invocarla y no hay corpus HTTP que deje pasar basura viva hasta aquí.
    """
    _, fila, bloque = _vista_aplicada(
        operador, cola, almacenes, monkeypatch, apply_id="no-es-un-apply-id")

    assert fila["state"] == "applied", fila["state"]
    assert fila["apply_id"] == "no-es-un-apply-id", fila["apply_id"]
    camino = _camino(bloque)
    assert camino["codigos"] == ["sin_identidad"], (
        "un apply escrito sin identidad durable no se está nombrando como "
        f"ausencia: {camino['codigos']}"
    )
    assert not camino["enlaces"], (
        "se publica un enlace construido sobre una identidad que no tiene "
        f"forma de apply_id: {camino['enlaces']}"
    )
    # Y la cadena inválida NO se publica: sería material del almacén en la UI.
    assert "no-es-un-apply-id" not in bloque["texto"]

    # EL TEXTO EXACTO de la causa `identidad_ausente`, renderizado de verdad.
    assert 'data-sin-identidad-causa="identidad_ausente"' in camino["texto"], (
        f"el panel no marca la causa como identidad ausente: {camino['texto'][:400]}"
    )
    assert "no consta con qué identidad" in camino["texto"], (
        "aquí SÍ debería aparecer esta frase -es cierta para este caso- y no "
        f"aparece: {camino['texto'][:400]}"
    )
    # Y la frase/atributo de la OTRA causa no se cuela aquí.
    assert 'data-sin-identidad-causa="ambito_no_alcanza"' not in camino["texto"], (
        "el panel etiqueta como ámbito una fila que en realidad no tiene "
        f"identidad: {camino['texto'][:400]}"
    )
    assert "el ámbito del lector no llega" not in camino["texto"], (
        "se cuela la frase de la otra causa sobre un apply sin identidad "
        f"durable: {camino['texto'][:400]}"
    )


def test_con_la_pantalla_de_destino_APAGADA_se_dice_y_no_se_ofrece_un_404(
    real_app, paneles_on, cola, operador, almacenes, monkeypatch
):
    """NI HABILITAR NI FINGIR, la regla de los botones de este panel.

    Sin `resultado_on` la pantalla de destino no se sirve. Ofrecer el enlace
    igualmente daría un 404 con la pinta de un camino que existe; callarse
    diría que no hay nada. Se nombra la situación.
    """
    monkeypatch.delenv(FLAG_RESULTADO, raising=False)
    _, fila, bloque = _vista_aplicada(
        operador, cola, almacenes, monkeypatch,
        apply_id=_identidad_de_apply("d"))

    assert fila["state"] == "applied", fila["state"]
    camino = _camino(bloque)
    assert camino["codigos"] == ["apagado"], (
        "con la pantalla de resultado apagada el panel no lo dice: "
        f"{camino['codigos']}"
    )
    assert not camino["enlaces"], (
        "se ofrece un enlace a una pantalla que este despliegue no sirve"
    )
    # Y la identidad TAMPOCO se publica: no hay a dónde ir con ella.
    assert fila["apply_id"] not in bloque["texto"], (
        "se publica la identidad de la ejecución sin ofrecer camino: material "
        "del almacén en pantalla sin ninguna razón"
    )


def test_el_desenlace_PARCIAL_tambien_ofrece_el_camino(
    real_app, paneles_on, resultado_on, cola, operador, almacenes, monkeypatch
):
    """`partial` ES escritura: hay conocimiento nuevo al que llegar.

    Región que el corpus no alcanzaría sola, cubierta a propósito. Dejar
    `partial` sin camino sería precisamente el peor caso: un apply incompleto
    es cuando MÁS falta hace poder mirar qué quedó escrito.
    """
    identidad = _identidad_de_apply("e")
    _, fila, bloque = _vista_aplicada(
        operador, cola, almacenes, monkeypatch, apply_id=identidad,
        complete=False)

    assert fila["state"] == "partial", fila["state"]
    assert "partial" in bloque["desenlace"], bloque["desenlace"]
    camino = _camino(bloque)
    assert camino["codigos"] == ["disponible"], (
        "un apply PARCIAL no ofrece camino a lo que si quedo escrito: "
        f"{camino['codigos']}")
    enlace = _primer_enlace(camino)
    assert identidad in enlace, (
        "el camino del desenlace PARCIAL no lleva la identidad de esta "
        f"ejecución: {camino['enlaces']}")
    # EL ÁMBITO, TAMBIÉN AQUÍ. Sólo un testigo lo cautelaba, y una pérdida del
    # `workspace` que ocurriera únicamente en esta rama habría pasado entera:
    # el destino caería al workspace por defecto y enseñaría —o negaría— una
    # ejecución que no es ésta.
    assert f"workspace={fila['workspace']}" in enlace, (
        "el camino del desenlace PARCIAL no lleva el ámbito de la ejecución: "
        f"destino={enlace}")


def test_los_CUATRO_desenlaces_del_camino_estan_declarados_y_pintados():
    """Un vocabulario cerrado que la pantalla sepa pintar ENTERO.

    Se enumera contra la plantilla, no contra el código: un código nuevo que
    el visor no supiera traducir saldría en blanco, y un desenlace mudo se lee
    como «no hay nada». `no_procede` es el único que NO se pinta a propósito
    —no hay escritura de la que hablar— y se afirma que no se pinta.
    """
    from app.routers.chassis_operations import CAMINOS_AL_RESULTADO

    ruta = (Path(__file__).resolve().parents[1] / "app" / "templates" /
            "chassis" / "operations.html")
    marcado = re.sub(r"\{#.*?#\}", "", ruta.read_text(encoding="utf-8"), flags=re.S)
    pintados = set(re.findall(r"plan\.resultado == '([a-z_]+)'", marcado))

    assert set(CAMINOS_AL_RESULTADO) == {"no_procede", "disponible",
                                         "sin_identidad", "apagado"}
    assert pintados == set(CAMINOS_AL_RESULTADO) - {"no_procede"}, (
        f"hay desenlaces del camino que la pantalla no sabe pintar: "
        f"{set(CAMINOS_AL_RESULTADO) - {'no_procede'} - pintados}"
    )


def test_ningun_desenlace_del_camino_escapa_al_vocabulario_declarado():
    """Por AST, no contando texto: ningún código sale del vocabulario cerrado.

    Este control existe porque el defecto ya se cometió en este mismo corte:
    la rama de «almacén no consultable» devolvía un QUINTO código propio
    (`sin_escritura`) que la plantilla no sabía pintar. La consecuencia no es
    una excepción —Jinja no falla— sino un párrafo que no sale: el desenlace
    se queda MUDO, y un desenlace mudo se lee como «no hay nada que ver».

    Se PARSEA el módulo y se leen los valores literales asignados a la clave
    `resultado` en los diccionarios que el router construye. Contar
    apariciones de las cadenas daría un falso negativo en cuanto alguien
    escribiera el código en una variable; esto ve la estructura.

    EL TECHO DE ESTA RED, DECLARADO — porque una red que no dice qué no ve se
    lee como completa. Sólo alcanza `ast.Dict` cuya clave sea la constante
    `"resultado"` y cuyo valor sea también constante. Queda FUERA de su vista:

      * la asignación posterior a un diccionario ya construido
        (`vista["resultado"] = x`),
      * un valor calculado (`"resultado": f(...)` o una variable),
      * un desenlace que llegara a la vista desde otro módulo.

    Ninguna de las tres existe hoy: `_camino_al_resultado` es el único
    productor y devuelve literales. Se dice igualmente, porque el aliasing no
    se cierra añadiendo patrones y la alternativa honesta a un techo declarado
    es una falsa sensación de cobertura total.
    """
    import ast

    from app.routers import chassis_operations as panel_ops

    ruta = Path(panel_ops.__file__)
    arbol = ast.parse(ruta.read_text(encoding="utf-8"))
    emitidos = set()
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, ast.Dict):
            continue
        for clave, valor in zip(nodo.keys, nodo.values):
            if (isinstance(clave, ast.Constant) and clave.value == "resultado"
                    and isinstance(valor, ast.Constant)):
                emitidos.add(valor.value)

    assert emitidos, (
        "el análisis no encontró NINGÚN desenlace del camino en el router: el "
        "instrumento ha dejado de ver lo que dice mirar, y un verde así no "
        "cubre nada"
    )
    fuera = emitidos - set(panel_ops.CAMINOS_AL_RESULTADO)
    assert not fuera, (
        "el router emite desenlaces del camino que NO están en el vocabulario "
        f"declarado, así que la pantalla no sabrá pintarlos: {sorted(fuera)}"
    )


def test_el_camino_no_publica_conocimiento_interno_nuevo(
    real_app, paneles_on, resultado_on, cola, operador, almacenes, monkeypatch
):
    """Repositorio PÚBLICO. El enlace no puede ser una rendija.

    Mismo censo que el caso de la sección 6, aplicado al HTML que ahora lleva
    un enlace nuevo: el `plan_id`, el `plan_hash`, el `snapshot_id`, el
    `source_asset_id` y las rutas del servidor siguen sin aparecer.
    """
    _, fila, bloque = _vista_aplicada(
        operador, cola, almacenes, monkeypatch,
        apply_id=_identidad_de_apply("f"))
    documento = json.loads(fila["plan_json"])
    html = bloque["texto"]

    prohibidas = {
        "plan_id": fila["plan_id"],
        "plan_hash": fila["plan_hash"],
        "snapshot_id": documento["snapshot_id"],
        "source_asset_id": documento["source_asset_id"],
        "ruta del almacén": str(almacenes["propuestas"]),
        "ruta de la base": str(almacenes["base"]),
    }
    filtradas = {k: v for k, v in prohibidas.items() if v and v in html}
    assert not filtradas, f"el camino publica material interno: {filtradas}"
    for palabra in ("Traceback", "sqlite3", "neo4j://", "bolt://"):
        assert palabra not in html, f"el camino publica «{palabra}»"


def test_el_enlace_no_concede_nada_a_quien_no_puede_ver_el_resultado(
    real_app, auth_on, paneles_on, resultado_on, cola, operador, almacenes,
    monkeypatch
):
    """PERMISOS EN EL BACKEND, no en el marcado.

    Se construye el enlace desde el panel del ADMIN y se SIGUE con un cliente
    que no tiene rol para la pantalla de destino. Si la autorización viviera
    en el frontend —en no pintar el enlace— esta petición devolvería
    contenido. La guarda del destino es la misma que ya existía; aquí se
    comprueba que este corte no la ha esquivado.
    """
    _, _, bloque = _vista_aplicada(
        operador, cola, almacenes, monkeypatch,
        apply_id=_identidad_de_apply("a"))
    destino = _primer_enlace(_camino(bloque))

    miron = _cliente(real_app, _cookie(auth_on, "apply_miron", "viewer"))
    respuesta = miron.get(destino)
    assert respuesta.status_code in (302, 403), (
        "el backend NO deniega a un rol insuficiente que sigue el enlace del "
        f"panel: respondió {respuesta.status_code}. CALIBRADO: relajar la "
        "guarda del destino produce aquí un 404 —el rol pasa y sólo lo para la "
        "ausencia de contenido—, y un 404 no es una autorización: el día que "
        "hubiera contenido, ese mismo camino lo entregaría"
    )
    anonimo = TestClient(real_app, raise_server_exceptions=False,
                         follow_redirects=False)
    anonimo.headers.update({"accept": "text/html"})
    assert anonimo.get(destino).status_code == 302, (
        "un anónimo entra en la pantalla de resultado por el enlace del panel"
    )


# ---------------------------------------------------------------------------
# CAPA 3 — EJERCIDO CONTRA INFRA REAL
#
# Aquí se intentó cerrar la propiedad de punta a punta y NO se pudo. Lo que
# sigue son las dos mitades honestas de esa medición: lo que SÍ quedó
# comprobado contra un grafo de verdad, y el BLOQUEO que lo impide, fijado por
# su CAUSA para que no se pueda olvidar ni leer como si no existiera.
# ---------------------------------------------------------------------------

@pytest.fixture
def visor_sobre_el_grafo(real_app, grafo_real):
    """El VISOR leyendo el MISMO grafo en el que se acaba de aplicar.

    El resto de este módulo no lo necesita —mide la cola, el almacén y lo que
    el writer dejó, y comprueba el grafo con Cypher propio—, así que la app
    servía el proveedor por defecto y la pantalla de resultado no tenía de
    dónde leer. Sin esto, cualquier medición del destino habría sido un rojo
    del arnés disfrazado de defecto del producto.

    Se sustituye el proveedor BASE y no el filtrado, así que la cadena entera
    de autorización (`get_filtered_provider` -> `PolicyFilteredProvider` ->
    `VisibilityPolicy`) se atraviesa en cada petición: este arnés no relaja ni
    una regla, sólo conecta el visor a la fuente.
    """
    import app.deps as deps
    from app.providers.neo4j_provider import Neo4jGraphProvider

    proveedor = Neo4jGraphProvider(
        grafo_real["uri"], grafo_real["user"], grafo_real["password"])
    real_app.dependency_overrides[deps.get_provider] = lambda: proveedor
    yield proveedor
    real_app.dependency_overrides.pop(deps.get_provider, None)
    proveedor._driver.close()


@neo4j_real
def test_S1_sin_alta_aprobada_el_panel_YA_NO_OFRECE_un_enlace_muerto(
    real_app, paneles_on, resultado_on, cola, operador, almacenes, grafo,
    visor_sobre_el_grafo, monkeypatch
):
    """LA PROPIEDAD DE S-1, EJERCIDA CONTRA UN GRAFO DE VERDAD.

    ESTE CASO CAMBIÓ DE VEREDICTO, Y SE DICE AQUÍ PARA QUE NO SE LEA AL REVÉS.
    Su versión anterior se llamaba «...OFRECE EL CAMINO CON SU IDENTIDAD» y
    afirmaba `codigos == ["disponible"]` sobre EXACTAMENTE este recorrido —
    aprobar una propuesta, sellar, aplicar, SIN aprobar ningún alta—. Eso era
    el defecto que S-1 cierra, no una propiedad que hubiera que conservar: el
    recorrido revisión->apply sin alta aprobada no crea `:Entity`, el ámbito
    del lector no incluye el workspace, y el enlace que aquel test celebraba
    como «el camino» respondía SIEMPRE 404 (ver el caso hermano,
    `test_SIN_ALTA_APROBADA_el_destino_niega_el_apply_que_acaba_de_ocurrir`,
    que fija esa causa con Cypher propio).

    LO QUE ESTE CASO AFIRMA AHORA: fuente -> ingesta -> revisión -> aprobar ->
    sellar -> APLICAR DE VERDAD (sin alta) -> el acuse de «aplicado» dice
    `sin_identidad` y NO publica ningún enlace. AUSENCIA, no silencio: se
    escribió conocimiento nuevo (el bloque del plan ya dice cuántas
    afirmaciones se escribieron, en otro párrafo de esta misma pantalla) y el
    producto no sabe llevar al operador hasta él — que es justo el vocabulario
    que `sin_identidad` ya tenía reservado para esto.

    ROJA ASÍ: `AssertionError: ... codigos == ['disponible']` (el enlace
    muerto ha vuelto) o `AssertionError: ... el bloque publica un enlace`.
    """
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    assert _aviso_de(_aplicar(operador, job_id)) == _aplicado_del_arnes(job_id)

    fila = _fila_de_plan(almacenes["base"])
    assert fila["state"] == "applied", fila["state"]
    assert fila["apply_id"], "sin identidad durable no hay nada que medir"

    # SE ESCRIBIÓ DE VERDAD: control positivo de que este caso no mide un
    # apply vacío. Sin esto, un `sin_identidad` sería tan barato de conseguir
    # como no escribir nada.
    with grafo.session() as sesion:
        censo = {f["l"]: f["c"] for f in sesion.run(
            "MATCH (n) UNWIND labels(n) AS l RETURN l, count(*) AS c")}
    assert censo.get("V3Assertion"), (
        "el apply no dejó ninguna afirmación: sin conocimiento escrito este "
        f"caso mediría un apply vacío, no el defecto de S-1 ({censo})")
    assert censo.get("Entity", 0) == 0, (
        "YA HAY nodos `:Entity` tras el recorrido sin alta aprobada "
        f"({censo}): el gatillo de este caso ha cambiado, reléelo entero")

    bloque = _bloque_plan(_panel(operador, job_id))
    camino = _camino(bloque)
    assert camino["codigos"] == ["sin_identidad"], (
        "tras un apply REAL sin alta aprobada el panel sigue ofreciendo un "
        f"desenlace distinto de la ausencia: {camino['codigos']}")
    assert not camino["enlaces"], (
        "el panel publica un enlace hacia un resultado que el ámbito del "
        f"lector no alcanza: {camino['enlaces']}")
    assert 'data-role="ver-lo-aplicado"' not in camino["texto"], (
        "S-1: el panel sigue ofreciendo el enlace muerto"
    )

    # RONDA 2 · RESIDUAL 1. `sin_identidad` cubre dos causas y ÉSTA no es
    # «no consta con qué identidad» -la identidad SÍ consta, en el almacén y
    # más abajo se comprueba que también en el grafo-. Decir esa frase aquí
    # sería FALSO y mandaría al operador a avisar a administración por un
    # dato que no falta: la causa real es que el ÁMBITO no alcanza el
    # destino, y la pantalla tiene que decirlo.
    assert 'data-sin-identidad-causa="ambito_no_alcanza"' in camino["texto"], (
        "el panel no distingue esta causa (ámbito) de la de identidad "
        f"ausente: {camino['texto'][:400]}")
    assert "no consta con qué identidad" not in camino["texto"], (
        "el panel afirma que no consta la identidad sobre un apply cuya "
        "identidad SÍ está registrada: es la frase falsa que el residual 1 "
        "de la ronda 2 exige eliminar de este caso"
    )
    assert "el ámbito del lector no llega" in camino["texto"], (
        "el panel no explica la causa REAL (el ámbito, no la identidad) al "
        f"operador: {camino['texto'][:400]}"
    )

    # Y la identidad de ESTE apply, aunque no se enlace, es la que el GRAFO
    # tiene marcada: la ausencia de camino no es una ausencia de escritura.
    with grafo.session() as sesion:
        marcadas = [f["aid"] for f in sesion.run(
            "MATCH (o:V3AppliedOperation {workspace: $ws}) "
            "RETURN DISTINCT o.apply_id AS aid", ws="ws-cofradia")]
    assert marcadas == [fila["apply_id"]], (
        "la identidad del apply que no se pudo enlazar no es la que el grafo "
        f"tiene marcada: registrada={fila['apply_id']} en el grafo={marcadas}")


@neo4j_real
def test_SIN_ALTA_APROBADA_el_destino_niega_el_apply_que_acaba_de_ocurrir(
    real_app, paneles_on, resultado_on, cola, operador, almacenes, grafo,
    visor_sobre_el_grafo, monkeypatch
):
    """EL RECORRIDO **SIN APROBAR NINGÚN ALTA**, MEDIDO Y FIJADO POR SU CAUSA.

    EL GATILLO DE ESTE CASO CAMBIÓ, Y ESTE PÁRRAFO EXISTE PARA QUE NO SE LEA
    AL REVÉS. Su versión anterior se llamaba «BLOQUEO» y prometía por escrito
    que «esto se pone ROJO el día que el bloqueo se levante». **No era
    cierto**: el bloqueo se levantó —el Corte de altas de entidad añadió la
    superficie de decisión que faltaba— y este caso siguió verde, porque el
    recorrido que ejerce (`_aprobar_una`) no aprueba NINGÚN alta de entidad y
    sin alta aprobada el plan sigue sin emitir `CREATE_ENTITY`. Un testigo que
    promete avisar de un cambio y no se entera de él se lee para siempre como
    que nada ha cambiado.

    Lo que este caso fija AHORA, con su gatillo correcto: **sin alta aprobada**
    el recorrido revisión->apply escribe conocimiento y aun así el destino lo
    niega. Eso ya no es un bloqueo del producto: es la consecuencia
    DOCUMENTADA de no cruzar la segunda frontera, y la mitad negativa de la
    propiedad cuya mitad positiva mide
    `test_E2E_aprobar_el_alta_hace_que_el_destino_deje_de_dar_404`
    (`test_corte_altas_de_entidad.py`), que con el alta aprobada llega a 200.

    Este caso NO celebra un comportamiento: lo DENUNCIA. Se aplica de verdad y
    la pantalla de destino, pedida con la identidad y el ámbito correctos de
    ESTA ejecución, responde **404 RESULT_NOT_FOUND**.

    S-1 CIERRA LA MITAD DE ESTE DEFECTO, Y SE DICE AQUÍ CUÁL. El panel YA NO
    publica un enlace hacia este destino —eso lo fija
    `test_S1_sin_alta_aprobada_el_panel_YA_NO_OFRECE_un_enlace_muerto`, el
    caso hermano de arriba—, así que aquí el destino ya no se alcanza
    SIGUIENDO el enlace del panel: se construye a mano, con la MISMA identidad
    y el MISMO ámbito que el panel habría publicado antes del arreglo. Este
    caso demuestra que ocultar el enlace fue lo correcto y no una
    coincidencia: el destino sigue negando de verdad la ejecución, así que un
    panel que hubiera seguido ofreciéndolo habría seguido mintiendo.

    LA CAUSA, MEDIDA y no supuesta:

        etiquetas en el grafo tras el apply REAL
            V3AppliedOperation 1 · V3Assertion 1 · V3Episode 4
            V3Evidence 4 · V3Source 1 · **Entity 0**

        reader.operations_of_apply(ws, apply_id)   -> 1 fila (el apply ESTÁ)
        provider.workspaces()                      -> []   (el ámbito NO)

    `resultado_de_apply` comprueba el ÁMBITO antes que nada, y
    `Neo4jGraphProvider.workspaces()` deriva la lista de nodos `:Entity` con
    `entity_id`. El writer V3 de este recorrido no escribe ni un `:Entity`, así
    que el workspace donde SÍ hay conocimiento nuevo no aparece en la lista y
    la pantalla lo niega. La ausencia de entidades se convierte en ausencia de
    ámbito, y la ausencia de ámbito en «no existe».

    DÓNDE VIVE EL ARREGLO — RECTIFICACIÓN MEDIDA. Una versión anterior de este
    docstring elevaba el bloqueo diciendo que arreglarlo exigía tocar la
    SEMÁNTICA DE AUTORIZACIÓN, contrato congelado. **Era falso, y mandaba al
    operador contra un muro que no hacía falta tocar.** Medido por
    INTERVENCIÓN: inyectando UN solo `:Entity` con `entity_id`, sin tocar el
    apply, ni el plan, ni una sola regla de autorización:

        ámbito   ANTES=[]    DESPUÉS=['ws-cofradia']
        destino  ANTES=404   DESPUÉS=200

    La causa raíz está UNA CAPA ANTES: el plan de la UI emite exactamente DOS
    `operation_type` —`CREATE_ASSERTION` y `PROJECT_RELATION`— y nunca
    `CREATE_ENTITY`, así que un workspace construido por el camino
    revisión->apply tiene SIEMPRE `Entity = 0`. `workspaces()`,
    `_workspace_autorizado`, las políticas, `known_by` y los grants NO se
    tocan.

    Y NO ES UN OLVIDO DE PLOMERÍA, QUE ES EL SEGUNDO ESCALÓN. Toda la cadena
    de `CREATE_ENTITY` ya existe —el Cypher estampa `:Entity:V3Entity` con
    `entity_id`, el executor la ejecuta, el contrato la declara y el pipeline
    calcula los candidatos—, pero `review_plan` se NIEGA a emitirla, y lo dice
    por escrito en su propia cabecera: «un extremo `pending_creation` exige un
    `CREATE_ENTITY`, y eso sólo lo autoriza un alta aprobada
    (`pipeline/entity_decisions.py`): aprobar una propuesta de revisión NO es
    aprobar el alta de una entidad, y esa frontera la cruza una persona». Lo
    que falta, por tanto, no es una línea: es la SUPERFICIE DE DECISIÓN
    —aprobar el alta de una entidad— que el recorrido de la UI no ofrece.

    YA SE ARREGLÓ, Y NO AQUÍ. La superficie de decisión existe desde el Corte
    de altas de entidad (`/panel/operations/altas`). Lo que este caso conserva
    es la medición de qué pasa cuando NO se usa.

    POR QUÉ ES UNA PRUEBA Y NO UN COMENTARIO. Un párrafo en un informe no se
    entera de nada. Esto se pone ROJO el día que **un recorrido sin alta
    aprobada** deje de comportarse así —porque alguien emita `CREATE_ENTITY`
    sin aprobación, que es justo lo que la frontera prohíbe— y obliga a
    releerlo entero. Un `skip` aquí sería un verde sin haber mirado.
    """
    from app.providers.provenance_reader import reader_for
    from app.routers.resultado import RUTA_RESULTADO

    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
    assert _aviso_de(_aplicar(operador, job_id)) == _aplicado_del_arnes(job_id)
    fila = _fila_de_plan(almacenes["base"])
    assert fila["apply_id"], "sin identidad durable no hay destino que construir"
    # CONSTRUIDO A MANO, NO SEGUIDO DEL PANEL. Desde S-1 el panel ya NO
    # publica este enlace (ver el caso hermano de arriba); este caso mide el
    # destino en sí, con la MISMA identidad y el MISMO ámbito que el panel
    # habría publicado antes del arreglo.
    ruta = real_app.url_path_for(RUTA_RESULTADO, apply_id=fila["apply_id"])
    destino = f"{ruta}?workspace=ws-cofradia"

    # 1. EL APPLY ESTÁ, y el lector de procedencia lo alcanza sin problemas.
    lector = reader_for(visor_sobre_el_grafo)
    assert lector is not None, (
        "no hay lector de procedencia: el arnés no está conectado al grafo y "
        "este caso no mediría el bloqueo sino su propio cableado")
    operaciones = lector.operations_of_apply("ws-cofradia", fila["apply_id"])
    assert operaciones, (
        "el apply no dejó marca alcanzable: entonces el 404 de abajo sería "
        "legítimo y este caso estaría midiendo otra cosa")

    # 2. LA CAUSA, ASEVERADA Y NO SÓLO CONTADA EN LA PROSA.
    #
    #    Sin esto, el caso seguiría «verde-como-bloqueado» si la causa cambiara
    #    a otra —`:Entity` presentes pero sin `entity_id`, o una política que
    #    vacíe `workspaces()`— mientras su docstring seguiría afirmando ésta.
    #    Un testigo cuya causa declarada puede volverse falsa sin que él se
    #    entere no fija nada.
    with grafo.session() as sesion:
        censo = {f["l"]: f["c"] for f in sesion.run(
            "MATCH (n) UNWIND labels(n) AS l RETURN l, count(*) AS c")}
    assert censo.get("V3Assertion"), (
        "el apply no dejó ninguna afirmación: sin conocimiento escrito este "
        f"caso no mide el bloqueo sino un apply vacío ({censo})")
    assert censo.get("Entity", 0) == 0, (
        "YA HAY nodos `:Entity` tras el apply del recorrido de la UI "
        f"({censo}): la causa medida de este bloqueo ha cambiado. Reléelo "
        "entero antes de tocar nada — puede que el camino ya llegue al final")

    # 3. Y AUN ASÍ EL ÁMBITO NO EXISTE PARA EL LECTOR.
    ambitos = list(visor_sobre_el_grafo.workspaces() or ())
    assert "ws-cofradia" not in ambitos, (
        "EL BLOQUEO SE HA LEVANTADO: el workspace del apply ya aparece en el "
        f"ámbito del lector ({ambitos}). Relee este caso: el camino de este "
        "corte probablemente ya llegue hasta el final, y el caso de arriba "
        "debe promoverse a la propiedad completa")

    # 4. Y el destino niega la ejecución que acaba de ocurrir.
    pantalla = operador.get(destino)
    assert pantalla.status_code == 404, (
        "el destino ya no responde 404 al apply recién hecho "
        f"({pantalla.status_code}): el bloqueo ha cambiado y hay que remedirlo")
    assert "RESULT_NOT_FOUND" in pantalla.text, (
        "el destino niega por una causa DISTINTA de la medida; un rojo por la "
        f"razón equivocada se lee igual que éste: {pantalla.text[:200]}")

    # 5. S-1: Y EL PANEL YA NO OFRECE ESTE DESTINO COMO SI FUERA UN CAMINO.
    #    Sin esto, el 404 de arriba seguiría siendo legítimo el día que
    #    alguien reintrodujera el enlace muerto: el destino seguiría negando
    #    lo mismo y este caso seguiría verde sin haberlo visto.
    camino = _camino(_bloque_plan(_panel(operador, job_id)))
    assert camino["codigos"] == ["sin_identidad"], (
        "el panel ofrece un desenlace distinto de la ausencia sobre un apply "
        f"que el paso 4 demuestra que el destino niega: {camino['codigos']}")
    assert not camino["enlaces"], (
        "S-1: el panel vuelve a publicar el enlace muerto que el paso 4 "
        f"demuestra que da 404: {camino['enlaces']}")


# ===========================================================================
# RC2-05 · LA PRIMERA INGESTA PROYECTA LAS RELACIONES, POR EL FLUJO DEL PANEL
# ===========================================================================
# Revision humana -> aprobar las altas -> preparar el plan -> APLICAR, todo por
# HTTP y por `ReviewApplyService`, y el resultado mirado en el grafo real.

def _propuesta_con_altas(propuestas: list, job_id: str, *, ambos_extremos: bool = False):
    """`(propuesta, [altas declaradas que son sus extremos])` o `(None, [])`.

    Una propuesta de la corrida con predicado y direccion aplicables, no
    negada, cuyos extremos estan RESUELTOS (alta declarada por la corrida o
    ancla observada) y de los que al menos uno es un alta. Con
    `ambos_extremos`, los DOS extremos son altas: la primera ingesta pura.
    """
    for propuesta in propuestas:
        if job_id not in (propuesta.get("package_runs") or ()):
            continue
        cuerpo = propuesta.get("proposal") or {}
        resolucion = propuesta.get("resolution") or {}
        if cuerpo.get("negated") or cuerpo.get("predicate") in (None, "", "UNKNOWN"):
            continue
        if cuerpo.get("direction") in (None, "", "UNKNOWN"):
            continue
        bloque = (propuesta.get("plan_context_by_run") or {}).get(job_id) or {}
        declaradas = bloque.get("entity_altas") or {}
        anclas = bloque.get("entity_anchors") or {}
        extremos = (resolucion.get("subject"), resolucion.get("object"))
        if not all(extremos) or "not_available" in extremos:
            continue

        def resuelto(e):
            if e in declaradas:
                return True
            a = anclas.get(e)
            return bool(a and a.get("observed") and not a.get("pending_creation"))

        if not all(resuelto(e) for e in extremos):
            continue
        altas = [e for e in extremos if e in declaradas]
        if not altas or (ambos_extremos and len(set(altas)) != 2):
            continue
        return propuesta, altas
    return None, []


def _aprobar_alta_panel(operador, job_id: str, entity_id: str, tipo: str = "") -> str:
    r = operador.post(
        "/panel/operations/altas",
        data={"trabajo": job_id, "entidad": entity_id, "tipo": tipo,
              "csrf_token": _csrf(operador)},
    )
    return _aviso_de(r)


def _aristas_entre_entidades(driver, workspace: str) -> list:
    with driver.session() as sesion:
        return sesion.run(
            "MATCH (a:V3Entity {workspace: $ws})-[r]->(b:V3Entity {workspace: $ws}) "
            "RETURN type(r) AS tipo, a.entity_id AS desde, b.entity_id AS hasta, "
            "       r.idempotency_key AS clave, r.decision_id AS decision, "
            "       r.evidence_fragment_ids AS evidencia, "
            "       r.written_by_plan_hash AS plan_hash "
            "ORDER BY tipo, desde, hasta",
            ws=workspace,
        ).data()


def _entidades_del_grafo(driver, workspace: str) -> list:
    with driver.session() as sesion:
        return [f["id"] for f in sesion.run(
            "MATCH (e:V3Entity {workspace: $ws}) RETURN e.entity_id AS id ORDER BY id",
            ws=workspace,
        ).data()]


@neo4j_real
def test_rc2_05_C2_del_panel_al_grafo_con_altas_y_relacion(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """C2. Revision -> altas -> sellado -> APPLY, por el flujo real del panel.

    Acaba con la arista ESCRITA en un Neo4j real, con la clave de idempotencia,
    la decision y la evidencia del plan; con el plan `applied` (el APPLY lo
    mira con `verify_effects`, asi que `applied` y no `partial` significa
    «aplicado entero»); y con el reintento sin duplicar nada.

    ROJA ASI: `RC2-05 SIN PROYECCION: ...` o `RC2-05 PLAN NO ENTERO: ...`.
    """
    workspace = "ws-cofradia"
    job_id = _ingerir(operador, cola, monkeypatch)
    propuesta, altas = _propuesta_con_altas(
        _propuestas(almacenes["propuestas"]), job_id, ambos_extremos=True
    )
    if propuesta is None:
        propuesta, altas = _propuesta_con_altas(_propuestas(almacenes["propuestas"]), job_id)
    assert propuesta is not None, (
        "RC2-05 SIN CORPUS: ninguna propuesta del corpus tiene extremos resueltos "
        "con al menos un alta: el caso no puede medir el flujo"
    )
    declaradas = (propuesta["plan_context_by_run"][job_id]).get("entity_altas") or {}
    _decidir(propuesta, "APPROVE")
    for entity_id in altas:
        tipo = (declaradas[entity_id] or {}).get("entity_type") or "Character"
        assert _aprobar_alta_panel(operador, job_id, entity_id, tipo) == "ALTA_APPROVED"
    assert _aviso_de(_sellar(operador, job_id)) == "PLAN_SEALED", (
        "RC2-05 SIN PROYECCION: el plan se sello con relaciones fuera"
    )
    fila = _filas_de_plan(almacenes["base"])[0]
    documento = json.loads(fila["plan_json"])
    proyecciones = [o for o in documento["mutation_operations"]
                    if o["operation_type"] == "PROJECT_RELATION"]
    assert len(proyecciones) == 1, "RC2-05 SIN PROYECCION: el plan no trae la relacion"
    esperada = proyecciones[0]

    antes = _aristas_entre_entidades(grafo, workspace)
    assert antes == [] and _entidades_del_grafo(grafo, workspace) == []

    assert _aviso_de(_aplicar(operador, job_id)) == "PLAN_APPLIED", (
        "RC2-05 PLAN NO ENTERO: el APPLY anuncio algo distinto de aplicado entero"
    )

    # POR EFECTO, EN EL GRAFO REAL.
    aristas = _aristas_entre_entidades(grafo, workspace)
    assert len(aristas) == 1, f"RC2-05 SIN PROYECCION: aristas en el grafo = {aristas}"
    arista = aristas[0]
    payload = esperada["payload"]
    assert (arista["tipo"], arista["desde"], arista["hasta"]) == (
        payload["predicate"], payload["subject_entity_id"], payload["object_entity_id"]
    ), f"RC2-05 SIN PROYECCION: la arista no es la aprobada: {arista}"
    assert arista["clave"] == esperada["idempotency_key"]
    assert arista["decision"] == esperada["decision_id"]
    assert sorted(arista["evidencia"] or []) == sorted(esperada["evidence_fragment_ids"])
    assert arista["plan_hash"] == fila["plan_hash"]
    creadas = sorted(o["target_entity_id"] for o in documento["mutation_operations"]
                     if o["operation_type"] == "CREATE_ENTITY")
    assert _entidades_del_grafo(grafo, workspace) == creadas

    despues = _filas_de_plan(almacenes["base"])[0]
    assert despues["state"] == "applied", (
        f"RC2-05 PLAN NO ENTERO: el plan quedo {despues['state']!r} (notas: "
        f"{despues['apply_notes_json']})"
    )
    assert despues["applied_operations"] == len(documento["mutation_operations"])
    assert "APPLY_RELATIONS_NOT_PROJECTED" not in (despues["apply_notes_json"] or "")
    assert despues["plan_json"] == fila["plan_json"]

    # REINTENTO: explicito y sin duplicar.
    assert _aviso_de(_aplicar(operador, job_id)) == "PLAN_ALREADY_APPLIED"
    assert _aristas_entre_entidades(grafo, workspace) == aristas
    assert _entidades_del_grafo(grafo, workspace) == creadas


@neo4j_real
def test_rc2_05_H7_un_apply_con_una_relacion_aprobada_fuera_del_plan_NO_es_aplicado_entero(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """H7. Se aprueba la propuesta pero NO sus altas: el plan escribe la
    afirmacion y no proyecta la relacion. El APPLY lo dice, con su causa, en
    el acuse, en el estado persistido y en la pantalla.

    ROJA ASI: `RC2-05 EXITO FALSO: ...`.
    """
    workspace = "ws-cofradia"
    job_id = _ingerir(operador, cola, monkeypatch)
    propuesta, altas = _propuesta_con_altas(_propuestas(almacenes["propuestas"]), job_id)
    assert propuesta is not None, "RC2-05 SIN CORPUS: no hay propuesta con extremo alta"
    _decidir(propuesta, "APPROVE")
    assert _aviso_de(_sellar(operador, job_id)) == "PLAN_SEALED_SIN_PROYECCION_ALTA"
    fila = _filas_de_plan(almacenes["base"])[0]
    assert "PROJECTION_ALTA_NOT_IN_PLAN" in (fila["projections_omitted_json"] or ""), (
        "RC2-05 EXITO FALSO: la omision no se persistio con el plan"
    )

    aviso = _aviso_de(_aplicar(operador, job_id))
    assert aviso == "PLAN_APPLIED_SIN_PROYECCION", (
        f"RC2-05 EXITO FALSO: el APPLY anuncio {aviso!r} con una relacion aprobada fuera"
    )
    despues = _filas_de_plan(almacenes["base"])[0]
    assert despues["state"] == "applied"
    assert "APPLY_RELATIONS_NOT_PROJECTED" in (despues["apply_notes_json"] or "")
    assert _aristas_entre_entidades(grafo, workspace) == []
    marcado = _bloque_plan(_panel(operador, job_id))["texto"]
    assert 'data-plan-aviso="RELACIONES_NO_PROYECTADAS"' in marcado, (
        "RC2-05 EXITO FALSO: la pantalla del plan aplicado no dice que falta una relacion"
    )
    assert 'data-relacion-omitida="PROJECTION_ALTA_NOT_IN_PLAN"' in marcado


# ---------------------------------------------------------------------------
# RC2-05 (N10) · UN ABORTO REAL POR «LO QUE IBA A CREAR YA EXISTE», POR EL PANEL
# ---------------------------------------------------------------------------
# Dos choques, los dos alcanzables: la ingesta NO filtra lo que el grafo ya
# tiene (`ingest_cli` arma un snapshot de entidades y un libro mayor en
# memoria), asi que otra ingesta puede haber anadido ANTES la misma entidad o
# la misma afirmacion. Se siembra ese estado previo en un Neo4j real y se pasa
# por revision -> altas -> sellado -> APPLY, y se mira el acuse, la pantalla y
# si hay boton de «preparar» antes y despues de cambiar una decision.
#
# El tercer choque (`EXEC_ANCHOR_NOT_CREATED_HERE`) NO se provoca por el panel:
# desde #301 el sellado lee el grafo y ancla en lo que esta corrida ya creo, asi
# que solo un plan sellado ANTES de ese corte puede producirlo. Lo mide el doble
# transaccional del motor (`test_rc2_05_relaciones_primera_ingesta.py`, H3) y su
# frase, el catalogo.

def _hasta_el_sellado(operador, cola, almacenes, monkeypatch):
    """Aprueba una propuesta con altas y las altas, y sella. `(job, propuesta, altas, plan)`."""
    job_id = _ingerir(operador, cola, monkeypatch)
    propuesta, altas = _propuesta_con_altas(
        _propuestas(almacenes["propuestas"]), job_id, ambos_extremos=True
    )
    if propuesta is None:
        propuesta, altas = _propuesta_con_altas(_propuestas(almacenes["propuestas"]), job_id)
    assert propuesta is not None, "RC2-05 SIN CORPUS: no hay propuesta con extremos resueltos"
    declaradas = (propuesta["plan_context_by_run"][job_id]).get("entity_altas") or {}
    _decidir(propuesta, "APPROVE")
    for entity_id in altas:
        tipo = (declaradas[entity_id] or {}).get("entity_type") or "Character"
        assert _aprobar_alta_panel(operador, job_id, entity_id, tipo) == "ALTA_APPROVED"
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_esperado(
        propuesta, job_id, altas), "RC2-05 N10 SELLADO: el plan no se sello como se esperaba"
    plan = json.loads(_filas_de_plan(almacenes["base"])[0]["plan_json"])
    return job_id, propuesta, altas, plan


def _cambiar_la_decision(propuesta: dict) -> None:
    """Deshace la decision y la vuelve a tomar: una decision NUEVA para la misma propuesta."""
    from app.services.v3_review import ReviewService

    ReviewService().undo_last(
        workspace=propuesta["workspace"], reviewer="apply_operador",
        request_id=f"req-undo-{uuid.uuid4().hex[:8]}",
    )
    _decidir(propuesta, "APPROVE")


def _sembrar_como_otra_ingesta(grafo, workspace: str, entity_id: str, tipo: str) -> dict:
    """Un nodo que puso OTRA ingesta: con `state_hash` real y sin plan de esta.

    El hash se computa con la MISMA funcion que el writer sobre las propiedades
    que quedan escritas (ver `_sembrar_entidades`): un hash inventado haria
    abortar el apply por la causa equivocada.
    """
    from knowledge_v3.writer.state import state_hash_value

    with grafo.session() as sesion:
        fila = sesion.run(
            "CREATE (n:V3Entity) SET n = $props RETURN properties(n) AS p",
            props={"entity_id": entity_id, "entity_type": tipo, "name": "previa",
                   "aliases": [], "workspace": workspace, "version": 1,
                   "status": "ACTIVE", "written_by_plan_hash": "f" * 64},
        ).single()
        digest = state_hash_value(fila["p"])
        sesion.run(
            "MATCH (n:V3Entity {entity_id: $id, workspace: $ws}) SET n.state_hash = $h",
            id=entity_id, ws=workspace, h=digest,
        )
    return {"version": 1, "state_hash": digest}


def _enlazar_todo_lo_que_se_ofrece(operador, job_id: str) -> list:
    """Pulsa «Usar la entidad que ya existe» en CADA formulario que la pantalla ofrece."""
    html = operador.get(f"{SLOT_B.prefix}/altas?trabajo={job_id}").text
    formularios = re.findall(r'<form[^>]*data-role="form-enlace".*?</form>', html, re.S)
    enlazadas = []
    for formulario in formularios:
        entidad = re.search(r'name="entidad"[^>]*value="([^"]*)"', formulario).group(1)
        r = operador.post("/panel/operations/enlaces",
                          data={"trabajo": job_id, "entidad": entidad,
                                "csrf_token": _csrf(operador)})
        assert _aviso_de(r) == "ENLACE_APPROVED", r.headers.get("location")
        enlazadas.append(entidad)
    return enlazadas


@neo4j_real
def test_rc2_05_N10_un_alta_que_entra_entre_preparar_y_anadir_aborta_y_preparar_de_nuevo_lo_resuelve(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """#301, puntos 1, 3, 4 y 5 contra Neo4j real, por el panel.

    Otra ingesta pone la entidad DESPUES de preparar y ANTES de anadir (el grafo
    cambia entre el sellado y el APPLY): el APPLY aborta sin escribir y lo dice.
    Preparar de nuevo SI se ofrece --ya no repite el choque, porque el sellado
    lee el grafo--: la entidad no se vuelve a crear; sin enlace aprobado la
    relacion no entra (y se dice); con «Usar la entidad que ya existe» y otro
    preparar, la relacion se anade sobre el nodo de la otra ingesta, que no se
    toca.

    ROJA ASI: `RC2-05 N10 ...:`, `RC2-05 N8 ...:` o `RC2-05B ...:`.
    """
    workspace = "ws-cofradia"
    job_id, propuesta, altas, plan = _hasta_el_sellado(operador, cola, almacenes, monkeypatch)
    alta = next(o for o in plan["mutation_operations"] if o["operation_type"] == "CREATE_ENTITY")
    existente = alta["target_entity_id"]
    previa = _sembrar_como_otra_ingesta(
        grafo, workspace, existente,
        (alta.get("payload") or {}).get("entity_type") or "Character")

    aviso = _aviso_de(_aplicar(operador, job_id))
    assert aviso == "APPLY_REJECTED_YA_EXISTE", (
        f"RC2-05 N10 ACUSE: un alta que ya existe se anuncia como {aviso!r}"
    )
    acuse = _bloque_aviso(_pantalla_operaciones(operador, job_id, aviso))
    assert "Vuelve a preparar" in acuse and "administra" not in acuse.lower(), (
        "RC2-05 N8 TEXTO: el acuse no manda a preparar de nuevo, o manda a administracion"
    )
    assert _entidades_del_grafo(grafo, workspace) == [existente], (
        "RC2-05 N10 PARCIAL: el aborto dejo escrito algo mas que lo sembrado"
    )
    assert _aristas_entre_entidades(grafo, workspace) == []
    fila = _filas_de_plan(almacenes["base"])[0]
    assert fila["state"] == "superseded"
    assert "APPLY_ENTITY_CONFLICT" in (fila["apply_notes_json"] or "")

    pantalla = _bloque_plan(_panel(operador, job_id))
    assert pantalla["atributos"].get("causa") == "PLAN_SUPERSEDED_YA_EXISTE"
    predicado = str(escape(propuesta["proposal"]["predicate"]))
    assert f"<span data-conflicto-predicado>{predicado}</span>" in pantalla["texto"], (
        "RC2-05 N8 CULPABLE: la pantalla no dice cual propuesta nombra el alta que ya existia"
    )
    assert pantalla["form_sellado"], (
        "RC2-05 N8 BLOQUEO: tras un alta que ya existia no se ofrece preparar de nuevo"
    )

    # PREPARAR DE NUEVO: no se vuelve a crear; sin enlace, la relacion no entra.
    aviso = _aviso_de(_sellar(operador, job_id))
    assert aviso == "PLAN_SEALED_SIN_ENLACE", (
        f"RC2-05B ALTA EXISTENTE: al resellar contra el grafo real el acuse es {aviso!r}"
    )
    resellado = json.loads(_filas_de_plan(almacenes["base"])[-1]["plan_json"])
    assert existente not in {o["target_entity_id"] for o in resellado["mutation_operations"]
                             if o["operation_type"] == "CREATE_ENTITY"}, (
        "RC2-05B ALTA EXISTENTE: el resellado vuelve a crear la entidad que ya esta"
    )
    assert _aviso_de(_aplicar(operador, job_id)) == "PLAN_APPLIED_INCOMPLETO", (
        "RC2-05B PARCIAL: el APPLY sin la relacion y sin el alta no dice las dos cosas"
    )
    tras_parcial = _filas_de_plan(almacenes["base"])[-1]
    assert tras_parcial["state"] == "applied"
    assert "APPLY_RELATIONS_NOT_PROJECTED" in (tras_parcial["apply_notes_json"] or "")
    assert "APPLY_ALTAS_NOT_CREATED" in (tras_parcial["apply_notes_json"] or "")
    assert not any(existente in (a["desde"], a["hasta"])
                   for a in _aristas_entre_entidades(grafo, workspace))

    # USAR LA QUE YA EXISTE, y preparar lo nuevo.
    assert _enlazar_todo_lo_que_se_ofrece(operador, job_id) == [existente], (
        "RC2-05B ENLACE: la pantalla no ofrece usar exactamente la entidad que ya existe"
    )
    tras_enlace = _bloque_plan(_panel(operador, job_id))
    assert tras_enlace["form_sellado"] and 'data-plan-ampliable="1"' in tras_enlace["texto"], (
        "RC2-05B AMPLIABLE: tras aprobar el enlace no se ofrece preparar lo nuevo"
    )
    assert _aviso_de(_sellar(operador, job_id)) == "PLAN_SEALED"
    final = json.loads(_filas_de_plan(almacenes["base"])[-1]["plan_json"])
    for o in final["mutation_operations"]:
        if o["operation_type"] == "PROJECT_RELATION" and o["target_entity_id"] == existente:
            assert (o["expected_version"], o["expected_hash"]["value"]) == (
                previa["version"], previa["state_hash"]), (
                f"RC2-05B VERSION AL SELLAR: el ancla no es la del nodo real: {o}")
    assert _aviso_de(_aplicar(operador, job_id)) == "PLAN_APPLIED", (
        "RC2-05B ENLACE: con el enlace aprobado no se anade la relacion"
    )
    payload = propuesta["proposal"]
    aristas = _aristas_entre_entidades(grafo, workspace)
    assert any(existente in (a["desde"], a["hasta"]) and a["tipo"] == payload["predicate"]
               for a in aristas), f"RC2-05B ENLACE: la relacion no esta en el grafo: {aristas}"
    with grafo.session() as sesion:
        nodo = sesion.run(
            "MATCH (n:V3Entity {entity_id: $id, workspace: $ws}) "
            "RETURN count(n) AS n, collect(n.name)[0] AS nombre, collect(n.version)[0] AS v",
            id=existente, ws=workspace).single()
    assert (nodo["n"], nodo["nombre"], nodo["v"]) == (1, "previa", 1), (
        f"RC2-05B ENLACE: el nodo de la otra ingesta se duplico o se toco: {dict(nodo)}"
    )


@neo4j_real
def test_rc2_05_N10_una_afirmacion_repetida_aborta_dice_cual_y_deja_preparar(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """Afirmacion repetida (la anadio otra ingesta): el aborto dice CUAL
    relacion, el remedio es del revisor, y el boton de preparar SI se ofrece.

    ROJA ASI: `RC2-05 N10 ...:` o `RC2-05 N8 ...:`.
    """
    workspace = "ws-cofradia"
    job_id, propuesta, altas, plan = _hasta_el_sellado(operador, cola, almacenes, monkeypatch)
    afirmacion = next(o for o in plan["mutation_operations"]
                      if o["operation_type"] == "CREATE_ASSERTION")
    with grafo.session() as sesion:
        sesion.run(
            "CREATE (:V3Assertion {assertion_id: $id, workspace: $ws, version: 1, "
            "status: 'ACTIVE', predicate: $pred, subject_entity_id: $suj, "
            "object_entity_id: $obj})",
            id=afirmacion["assertion_id"], ws=workspace,
            pred=(afirmacion.get("payload") or {}).get("predicate") or "",
            suj=(afirmacion.get("payload") or {}).get("subject_entity_id") or "",
            obj=(afirmacion.get("payload") or {}).get("object_entity_id") or "",
        )

    aviso = _aviso_de(_aplicar(operador, job_id))
    assert aviso == "APPLY_REJECTED_AFIRMACION_YA_EXISTE", (
        f"RC2-05 N10 ACUSE: una afirmacion repetida se anuncia como {aviso!r}"
    )
    acuse = _bloque_aviso(_pantalla_operaciones(operador, job_id, aviso))
    assert "Rechaza esa propuesta" in acuse and "administra" not in acuse.lower(), (
        "RC2-05 N8 TEXTO: el acuse no dice el remedio del revisor, o manda a administracion"
    )
    # Nada escrito: ni las altas del plan (el aborto es de todo el plan).
    assert _entidades_del_grafo(grafo, workspace) == []
    assert _aristas_entre_entidades(grafo, workspace) == []
    fila = _filas_de_plan(almacenes["base"])[0]
    assert fila["state"] == "superseded"
    assert "APPLY_ASSERTION_CONFLICT" in (fila["apply_notes_json"] or "")

    pantalla = _bloque_plan(_panel(operador, job_id))
    assert pantalla["atributos"].get("causa") == "PLAN_SUPERSEDED_AFIRMACION_YA_EXISTE"
    assert pantalla["form_sellado"], (
        "RC2-05 N8 BLOQUEO: una afirmacion repetida deja la corrida sin boton de preparar"
    )
    # Dice CUAL relacion choco: el predicado de la propuesta aprobada.
    predicado = str(escape(propuesta["proposal"]["predicate"]))
    assert f"<span data-conflicto-predicado>{predicado}</span>" in pantalla["texto"], (
        "RC2-05 N8 CULPABLE: la pantalla no dice cual propuesta choco con lo que ya existia"
    )


@neo4j_real
def test_deshacer_desde_la_web_se_para_ante_un_dependiente_real(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """G-1, revision del PR #310 (M14 semantico): EL PANEL, contra Neo4j real.

    Aplicar por la web un plan que CREA una entidad (alta aprobada); despues,
    otro apply cuelga una relacion de esa entidad. Deshacer por la web NO borra
    nada, dice que es lo que se apoya y el plan sigue `applied`. Si el panel
    dejara de pedir la comprobacion de dependientes (o el nucleo de hacerla),
    el `DETACH DELETE` se llevaria la relacion ajena: esto se pone rojo.
    """
    from test_corte_altas_de_entidad import (
        _altas_del_sobre, _aprobar as _aprobar_alta, _propuesta_que_menciona,
    )

    workspace = "ws-cofradia"
    job_id = _ingerir(operador, cola, monkeypatch)
    propuestas = _propuestas(almacenes["propuestas"])
    entity_id, propuesta = None, None
    for candidato in sorted(_altas_del_sobre(propuestas, job_id)):
        elegida = _propuesta_que_menciona(propuestas, job_id, candidato)
        if elegida is not None:
            entity_id, propuesta = candidato, elegida
            break
    assert propuesta is not None, "el arnes no da un alta con propuesta: no se mide nada"
    _decidir(propuesta, "APPROVE")
    assert _aviso_de(_aprobar_alta(operador, job_id, entity_id)) == "ALTA_APPROVED"
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_esperado(
        propuesta, job_id, [entity_id])
    assert _aviso_de(_aplicar(operador, job_id)) == _aplicado_esperado(
        propuesta, job_id, [entity_id])
    fila = _fila_de_plan(almacenes["base"])
    assert fila["state"] == "applied" and fila["apply_id"]

    # OTRO apply, despues, cuelga una relacion de la entidad que este creo. Se
    # escribe por Cypher y se dice: la prueba con DOS applies por el writer esta
    # en `data-engine/app/tests/test_g1_deshacer_neo4j_real.py`; aqui se mide
    # que EL PANEL pide la comprobacion y respeta su desenlace.
    with grafo.session() as sesion:
        creadas = sesion.run(
            "MATCH (n {entity_id:$id, workspace:$ws}) "
            "CREATE (n)-[:ALIADO_DE {workspace:$ws, "
            "idempotency_key:'clave-de-otro-apply'}]->"
            "(:V3Entity {entity_id:'entity:ajena-g1', workspace:$ws}) "
            "RETURN count(n) AS c",
            id=entity_id, ws=workspace).single()["c"]
    assert creadas == 1, "no se encontro la entidad del apply en el grafo"
    antes = _censo_del_grafo(grafo)

    r = operador.post("/panel/operations/deshacer", data={
        "apply": fila["apply_id"], "confirmo": "si", "csrf_token": _csrf(operador)})
    assert _aviso_de(r) == "ROLLBACK_BLOCKED_DEPENDENTS", (
        "G1-M14: el panel deshizo sin parar ante lo que otro apply colgo de su "
        f"entidad: {r.headers.get('location')}")
    assert _censo_del_grafo(grafo) == antes, (
        "G1-M14: el deshacer bloqueado borro algo del grafo")
    assert _fila_de_plan(almacenes["base"])["state"] == "applied"
    pagina = operador.get(r.headers["location"]).text
    assert "ALIADO_DE" in pagina, "la pantalla no dice que se apoya en lo que se quitaria"


# ===========================================================================
# #301 · PRIMERA CARGA CON VARIAS FUENTES, POR EL PANEL Y CONTRA NEO4J REAL
# ===========================================================================
# Dos fuentes DISTINTAS del mismo workspace que nombran a las mismas entidades;
# una misma ingesta que, tras aplicar, anade una relacion nueva; dos APPLY a la
# vez; y lo que esta en otro ambito. Todo por el formulario real y mirado en el
# grafo real. Prefijo de cada fallo: `RC2-05B <CAUSA>:`.

#: La forma de frase que el corpus del ejemplo YA demuestra que produce una
#: propuesta aplicable con los dos extremos como altas en un grafo vacio (la
#: de `test_rc2_05_C2_...`): «X lidera la Y desde ...». Las dos fuentes nombran
#: la MISMA entidad (la Cofradia de Ambar) en relaciones distintas.
NOTA_FUENTE_A = """# Nota de sesion — primera fuente

Bren Halloway lidera la Cofradia de Ambar desde la tercera luna de la Era del Ciervo.
"""

NOTA_FUENTE_B = """# Nota de sesion — segunda fuente

Sela Marrec lidera la Cofradia de Ambar desde la tercera luna de la Era del Ciervo.
"""

#: Una sola fuente con DOS relaciones sobre una misma entidad nueva (N1).
NOTA_DOS_RELACIONES = NOTA_FUENTE_A + "\n" + NOTA_FUENTE_B.split("\n", 2)[2]


def _resumen_del_corpus(propuestas: list, job_id: str) -> list:
    """Diagnostico para el mensaje de SIN CORPUS: que dejo la corrida, y por que no vale."""
    salida = []
    for p in propuestas:
        if job_id not in (p.get("package_runs") or ()):
            continue
        cuerpo, resolucion = p.get("proposal") or {}, p.get("resolution") or {}
        bloque = (p.get("plan_context_by_run") or {}).get(job_id) or {}
        salida.append((cuerpo.get("predicate"), cuerpo.get("direction"), cuerpo.get("negated"),
                       resolucion.get("subject"), resolucion.get("object"),
                       sorted(bloque.get("entity_altas") or {}),
                       sorted(bloque.get("entity_anchors") or {})))
    return salida


def _directorio_de_fuente(base: Path, nombre: str, texto: str) -> Path:
    """Un catalogo de fuentes con UNA nota, y el perfil y el catalogo del ejemplo."""
    directorio = base / nombre
    directorio.mkdir()
    for fichero in ("perfil-operador.json", "catalogo-workspace.json"):
        shutil.copy(EJEMPLOS / fichero, directorio / fichero)
    (directorio / f"{nombre}.md").write_text(texto, encoding="utf-8")
    return directorio


@pytest.fixture
def dos_fuentes(tmp_path) -> tuple:
    return (_directorio_de_fuente(tmp_path, "fuente-a", NOTA_FUENTE_A),
            _directorio_de_fuente(tmp_path, "fuente-b", NOTA_FUENTE_B))


def _con_altas_de(propuestas: list, job_id: str) -> list:
    """`[(propuesta, altas, extremos)]` aplicables de la corrida con algun extremo alta."""
    salida = []
    for propuesta in propuestas:
        if job_id not in (propuesta.get("package_runs") or ()):
            continue
        encontrada, altas = _propuesta_con_altas([propuesta], job_id)
        if encontrada is None:
            continue
        resolucion = propuesta["resolution"]
        salida.append((propuesta, altas, (resolucion["subject"], resolucion["object"])))
    return salida


def _terna(propuesta: dict) -> tuple:
    return (propuesta["proposal"]["predicate"], propuesta["resolution"]["subject"],
            propuesta["resolution"]["object"])


def _par_con_entidad_compartida(propuestas: list, job_a: str, job_b: str):
    """Una propuesta de cada corrida que nombran una MISMA entidad (alta en las dos)."""
    for pa, altas_a, extremos_a in _con_altas_de(propuestas, job_a):
        for pb, altas_b, extremos_b in _con_altas_de(propuestas, job_b):
            compartidas = set(extremos_a) & set(extremos_b) & set(altas_a) & set(altas_b)
            if compartidas and _terna(pa) != _terna(pb):
                return pa, altas_a, pb, altas_b, compartidas
    raise AssertionError(
        "RC2-05B SIN CORPUS: las dos fuentes no producen propuestas aplicables que "
        "nombren una misma entidad nueva; el caso no puede medir la primera carga. "
        f"A={_resumen_del_corpus(propuestas, job_a)} B={_resumen_del_corpus(propuestas, job_b)}"
    )


def _aprobar_con_sus_altas(operador, job_id: str, propuesta: dict, altas) -> None:
    _decidir(propuesta, "APPROVE")
    declaradas = (propuesta["plan_context_by_run"][job_id]).get("entity_altas") or {}
    for entity_id in altas:
        tipo = (declaradas.get(entity_id) or {}).get("entity_type") or "Character"
        assert _aprobar_alta_panel(operador, job_id, entity_id, tipo) in (
            "ALTA_APPROVED", "ALTA_YA_APROBADA")


def _dos_corridas_preparadas(operador, cola, almacenes, monkeypatch, dos_fuentes):
    job_a = _ingerir_desde(operador, cola, monkeypatch, dos_fuentes[0])
    job_b = _ingerir_desde(operador, cola, monkeypatch, dos_fuentes[1])
    pa, altas_a, pb, altas_b, compartidas = _par_con_entidad_compartida(
        _propuestas(almacenes["propuestas"]), job_a, job_b)
    _aprobar_con_sus_altas(operador, job_a, pa, altas_a)
    _aprobar_con_sus_altas(operador, job_b, pb, altas_b)
    # LAS DOS SE PREPARAN ANTES DE ANADIR NADA: el grafo esta vacio para las dos.
    assert _aviso_de(_sellar(operador, job_a)) == _sellado_esperado(pa, job_a, altas_a)
    assert _aviso_de(_sellar(operador, job_b)) == _sellado_esperado(pb, job_b, altas_b)
    return job_a, pa, altas_a, job_b, pb, altas_b, compartidas


def _cuantas(driver, workspace: str, entity_id: str) -> int:
    with driver.session() as sesion:
        return sesion.run(
            "MATCH (e:V3Entity {entity_id: $id, workspace: $ws}) RETURN count(e) AS n",
            id=entity_id, ws=workspace).single()["n"]


def _ternas_del_grafo(driver, workspace: str) -> set:
    return {(a["tipo"], a["desde"], a["hasta"]) for a in _aristas_entre_entidades(driver, workspace)}


def _ultima_fila(base: Path, job_id: str) -> dict:
    return [f for f in _filas_de_plan(base) if f["job_id"] == job_id][-1]


@neo4j_real
def test_rc2_05b_dos_fuentes_con_la_misma_entidad_por_el_panel(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch, dos_fuentes
):
    """Puntos 1 a 5, de punta a punta. Dos ingestas de fuentes distintas
    proponen la misma entidad; las dos se preparan con el grafo vacio. Se anade
    A. Al anadir B, la entidad ya existe (el grafo cambio entre preparar y
    anadir): aborta sin escribir. Preparar B de nuevo NO la vuelve a crear; sin
    enlace aprobado la relacion de B no entra y el acuse, el plan, la auditoria
    y la pantalla lo dicen. Con «Usar la entidad que ya existe», B se amplia y
    su relacion se anade sobre el nodo de A, que existe UNA vez.
    """
    workspace = "ws-cofradia"
    job_a, pa, altas_a, job_b, pb, altas_b, compartidas = _dos_corridas_preparadas(
        operador, cola, almacenes, monkeypatch, dos_fuentes)

    assert _aviso_de(_aplicar(operador, job_a)) == _aplicado_esperado(pa, job_a, altas_a)
    antes_de_b = (_entidades_del_grafo(grafo, workspace), _ternas_del_grafo(grafo, workspace))
    aviso = _aviso_de(_aplicar(operador, job_b))
    assert aviso == "APPLY_REJECTED_YA_EXISTE", (
        f"RC2-05B ALTA EXISTENTE: el APPLY de B sobre la entidad de A acaba en {aviso!r}"
    )
    assert (_entidades_del_grafo(grafo, workspace), _ternas_del_grafo(grafo, workspace)) == antes_de_b, (
        "RC2-05B PARCIAL: el APPLY abortado de B dejo algo escrito"
    )
    assert _bloque_plan(_panel(operador, job_b))["form_sellado"], (
        "RC2-05B ALTA EXISTENTE: tras el aborto no se ofrece preparar B de nuevo"
    )

    aviso = _aviso_de(_sellar(operador, job_b))
    assert aviso == "PLAN_SEALED_SIN_ENLACE", (
        f"RC2-05B CONSENTIMIENTO: al preparar B de nuevo el acuse es {aviso!r}"
    )
    plan_b = json.loads(_ultima_fila(almacenes["base"], job_b)["plan_json"])
    assert not compartidas & {o["target_entity_id"] for o in plan_b["mutation_operations"]
                              if o["operation_type"] == "CREATE_ENTITY"}, (
        "RC2-05B ALTA EXISTENTE: B vuelve a crear la entidad que puso A"
    )
    assert _aviso_de(_aplicar(operador, job_b)) == "PLAN_APPLIED_INCOMPLETO", (
        "RC2-05B PARCIAL: el APPLY de B sin su relacion ni su alta no dice las dos cosas"
    )
    fila_b = _ultima_fila(almacenes["base"], job_b)
    assert fila_b["state"] == "applied"
    notas = json.loads(fila_b["apply_notes_json"] or "[]")
    assert {"APPLY_RELATIONS_NOT_PROJECTED", "APPLY_ALTAS_NOT_CREATED"} <= set(notas), (
        f"RC2-05B PARCIAL: el plan aplicado no guarda que entro y que no: {notas}"
    )
    from app.services.v3_review_store import SQLiteReviewStore
    evento = [e for e in SQLiteReviewStore(almacenes["base"]).audit_events(workspace)
              if e["event_type"] == "REVIEW_PLAN_APPLIED"
              and e["plan_id"] == fila_b["plan_id"]][-1]
    assert evento.get("projections_omitted_codes") == ["PROJECTION_EXISTING_NOT_CONFIRMED"], (
        f"RC2-05B PARCIAL: la auditoria no dice que relacion falto y por que: {evento}"
    )
    assert {a.split(":ALTA_")[0] for a in evento.get("altas_omitted") or ()} == compartidas
    marcado = _bloque_plan(_panel(operador, job_b))["texto"]
    assert 'data-relacion-omitida="PROJECTION_EXISTING_NOT_CONFIRMED"' in marcado
    assert 'data-plan-aviso="ENLACES_PENDIENTES"' in marcado
    assert _terna(pb) not in _ternas_del_grafo(grafo, workspace)

    assert set(_enlazar_todo_lo_que_se_ofrece(operador, job_b)) == compartidas, (
        "RC2-05B ENLACE: la pantalla no ofrece usar exactamente las entidades de A"
    )
    assert _aviso_de(_sellar(operador, job_b)) == "PLAN_SEALED"
    assert _aviso_de(_aplicar(operador, job_b)) == "PLAN_APPLIED", (
        "RC2-05B ENLACE: con el enlace aprobado la relacion de B no se anade"
    )
    for entity_id in compartidas:
        assert _cuantas(grafo, workspace, entity_id) == 1, (
            f"RC2-05B ALTA EXISTENTE: {entity_id} esta mas de una vez en el grafo"
        )
    ternas = _ternas_del_grafo(grafo, workspace)
    assert {_terna(pa), _terna(pb)} <= ternas, (
        f"RC2-05B ENLACE: faltan relaciones aprobadas en el grafo: {ternas}"
    )
    assert _ultima_fila(almacenes["base"], job_b)["state"] == "applied"


@neo4j_real
def test_rc2_05b_N1_tras_aplicar_la_misma_ingesta_anade_una_relacion_sobre_lo_que_creo(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch, tmp_path
):
    """N1 por el panel: se aplica una relacion; despues se aprueba OTRA de la
    misma ingesta que nombra una entidad que ese APPLY creo. La pantalla ofrece
    preparar lo nuevo; el plan no vuelve a crear nada de lo creado, ancla en el
    nodo real y se aplica entero."""
    workspace = "ws-cofradia"
    fuente = _directorio_de_fuente(tmp_path, "fuente-n1", NOTA_DOS_RELACIONES)
    job_id = _ingerir_desde(operador, cola, monkeypatch, fuente)
    todas = _propuestas(almacenes["propuestas"])
    candidatas = _con_altas_de(todas, job_id)
    par = next(
        ((p1, a1, p2, a2) for p1, a1, e1 in candidatas for p2, a2, e2 in candidatas
         if set(e1) & set(e2) & set(a1) and _terna(p1) != _terna(p2)),
        None,
    )
    assert par is not None, (
        "RC2-05B SIN CORPUS: la nota no produce dos relaciones aplicables sobre una "
        f"misma entidad nueva: {_resumen_del_corpus(todas, job_id)}"
    )
    p1, altas_1, p2, altas_2 = par
    _aprobar_con_sus_altas(operador, job_id, p1, altas_1)
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_esperado(p1, job_id, altas_1)
    assert _aviso_de(_aplicar(operador, job_id)) == _aplicado_esperado(p1, job_id, altas_1)
    creadas = set(_entidades_del_grafo(grafo, workspace))
    assert not _bloque_plan(_panel(operador, job_id))["form_sellado"]

    _aprobar_con_sus_altas(operador, job_id, p2, altas_2)
    bloque = _bloque_plan(_panel(operador, job_id))
    assert bloque["form_sellado"] and 'data-plan-ampliable="1"' in bloque["texto"], (
        "RC2-05B N1: tras aplicar, la misma ingesta no puede preparar una relacion nueva"
    )
    assert _aviso_de(_sellar(operador, job_id)) == "PLAN_SEALED", (
        "RC2-05B N1: la relacion nueva sobre lo creado no entra en lo preparado"
    )
    plan = json.loads(_ultima_fila(almacenes["base"], job_id)["plan_json"])
    recreadas = creadas & {o["target_entity_id"] for o in plan["mutation_operations"]
                           if o["operation_type"] == "CREATE_ENTITY"}
    assert not recreadas, f"RC2-05B N1: el plan vuelve a crear lo ya creado: {recreadas}"
    assert _aviso_de(_aplicar(operador, job_id)) == "PLAN_APPLIED", (
        "RC2-05B N1: el APPLY de la relacion nueva no termina entero"
    )
    assert {_terna(p1), _terna(p2)} <= _ternas_del_grafo(grafo, workspace)
    for entity_id in creadas:
        assert _cuantas(grafo, workspace, entity_id) == 1


@neo4j_real
def test_rc2_05b_dos_apply_a_la_vez_con_la_misma_alta(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch, dos_fuentes
):
    """Punto 4. Dos ingestas preparadas sobre el grafo vacio, con la MISMA alta,
    y anadidas A LA VEZ por el servicio que usa el panel: una entra, la otra
    aborta diciendo «ya existe» sin dejar nada, y la entidad existe una vez."""
    import threading

    from app.services.v3_apply import ApplyError, ReviewApplyService

    workspace = "ws-cofradia"
    job_a, pa, altas_a, job_b, pb, altas_b, compartidas = _dos_corridas_preparadas(
        operador, cola, almacenes, monkeypatch, dos_fuentes)
    salida: dict = {}
    listos = threading.Barrier(2)

    def anadir(job_id):
        listos.wait()
        try:
            ReviewApplyService().aplicar(workspace=workspace, job_id=job_id,
                                         operator_id="panel:apply_operador")
            salida[job_id] = "OK"
        except ApplyError as exc:
            salida[job_id] = exc.code

    hilos = [threading.Thread(target=anadir, args=(j,)) for j in (job_a, job_b)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    assert sorted(salida.values()) == ["APPLY_REJECTED_YA_EXISTE", "OK"], (
        f"RC2-05B CARRERA: dos APPLY a la vez con la misma alta acaban asi: {salida}"
    )
    for entity_id in compartidas:
        assert _cuantas(grafo, workspace, entity_id) == 1
    perdedor, (propuesta, altas) = next(
        (j, d) for j, d in ((job_a, (pa, altas_a)), (job_b, (pb, altas_b)))
        if salida[j] != "OK")
    assert _terna(propuesta) not in _ternas_del_grafo(grafo, workspace)
    for entity_id in set(altas) - compartidas:
        assert _cuantas(grafo, workspace, entity_id) == 0, (
            "RC2-05B CARRERA: el APPLY que perdio dejo escrita otra de sus altas"
        )
    assert _ultima_fila(almacenes["base"], perdedor)["state"] == "superseded"
    assert _bloque_plan(_panel(operador, perdedor))["form_sellado"]


@neo4j_real
def test_rc2_05b_lo_que_esta_en_otro_ambito_no_se_revela_al_preparar(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """Negativo, contra el grafo real: la MISMA entidad en OTRO WORKSPACE.
    Preparar sale exactamente igual que con el grafo vacio, se anade, y el nodo
    del otro workspace no se toca. (Otra partida del MISMO workspace es el caso
    del bucle, abajo, con su propio test y sin borrar nada.)"""
    workspace = "ws-cofradia"
    job_id = _ingerir(operador, cola, monkeypatch)
    propuesta, altas = _propuesta_con_altas(_propuestas(almacenes["propuestas"]), job_id)
    assert propuesta is not None
    _aprobar_con_sus_altas(operador, job_id, propuesta, altas)
    with grafo.session() as sesion:
        for entity_id in altas:
            sesion.run(
                "CREATE (:V3Entity {entity_id: $id, workspace: 'ws-ajeno', version: 5, "
                "state_hash: 'ab', name: 'ajena'})",
                id=entity_id)
    aviso = _aviso_de(_sellar(operador, job_id))
    assert aviso == _sellado_esperado(propuesta, job_id, altas), (
        f"RC2-05B ORACULO: una entidad de otro ambito cambia lo preparado: {aviso!r}"
    )
    fila = _ultima_fila(almacenes["base"], job_id)
    assert json.loads(fila["existing_entities_json"] or "[]") == [], (
        "RC2-05B ORACULO: lo preparado declara que existe algo de otro ambito"
    )
    assert set(altas) <= {o["target_entity_id"] for o in json.loads(fila["plan_json"])
                          ["mutation_operations"] if o["operation_type"] == "CREATE_ENTITY"}
    assert _aviso_de(_aplicar(operador, job_id)) == _aplicado_esperado(propuesta, job_id, altas)
    with grafo.session() as sesion:
        ajenas = sesion.run(
            "MATCH (n:V3Entity {workspace: 'ws-ajeno'}) "
            "RETURN n.entity_id AS id, n.version AS v, n.name AS nombre ORDER BY id").data()
    assert ajenas == [{"id": e, "v": 5, "nombre": "ajena"} for e in sorted(altas)]


@neo4j_real
def test_rc2_05b_un_alta_que_choca_con_otra_partida_no_entra_en_bucle(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch
):
    """El BUCLE que la revision encontro, contra el grafo real y SIN borrar nada.

    La entidad del alta existe con el mismo `entity_id` en OTRA partida del
    mismo workspace. Preparar no la ve (y no la revela: sale igual que con el
    grafo vacio), pero el writer exige identidad unica en todo el workspace y el
    APPLY aborta. «Vuelve a preparar» seria falso: daria el mismo aborto. Se dice
    otra causa con el remedio real, la pantalla NO ofrece preparar, el servidor
    tampoco sella aunque se le pida, y seguir el remedio (rechazar la propuesta
    que nombra la entidad) levanta el bloqueo.

    ROJA ASI: `RC2-05B BUCLE: ...`.
    """
    workspace = "ws-cofradia"
    job_id = _ingerir(operador, cola, monkeypatch)
    propuesta, altas = _propuesta_con_altas(_propuestas(almacenes["propuestas"]), job_id)
    assert propuesta is not None
    _aprobar_con_sus_altas(operador, job_id, propuesta, altas)
    with grafo.session() as sesion:
        for entity_id in altas:
            sesion.run(
                "CREATE (:V3Entity {entity_id: $id, workspace: $ws, partida_id: 'partida:ajena', "
                "version: 6, state_hash: 'cd', name: 'de otra partida'})",
                id=entity_id, ws=workspace)
    antes = sorted(_entidades_del_grafo(grafo, workspace))

    aviso = _aviso_de(_sellar(operador, job_id))
    assert aviso == _sellado_esperado(propuesta, job_id, altas), (
        f"RC2-05B ORACULO: una entidad de otra partida cambia lo preparado: {aviso!r}"
    )
    assert json.loads(_ultima_fila(almacenes["base"], job_id)["existing_entities_json"]
                      or "[]") == []

    aviso = _aviso_de(_aplicar(operador, job_id))
    assert aviso == "APPLY_REJECTED_YA_EXISTE_FUERA_DE_ALCANCE", (
        f"RC2-05B BUCLE: el aborto por una entidad que preparar no ve se anuncia como {aviso!r}"
    )
    acuse = _bloque_aviso(_pantalla_operaciones(operador, job_id, aviso))
    assert "rechaza en la revision" in acuse.lower() and "vuelve a preparar lo aprobado:" not in acuse.lower(), (
        "RC2-05B BUCLE: el acuse promete que preparar de nuevo lo resuelve"
    )
    assert sorted(_entidades_del_grafo(grafo, workspace)) == antes
    assert _aristas_entre_entidades(grafo, workspace) == []

    bloque = _bloque_plan(_panel(operador, job_id))
    assert bloque["atributos"].get("causa") == "PLAN_SUPERSEDED_YA_EXISTE_FUERA_DE_ALCANCE"
    assert not bloque["form_sellado"], (
        "RC2-05B BUCLE: la pantalla ofrece preparar de nuevo lo que aborta igual"
    )
    filas = len(_filas_de_plan(almacenes["base"]))
    assert _aviso_de(_sellar(operador, job_id)) == "PLAN_SUPERSEDED_YA_EXISTE_FUERA_DE_ALCANCE", (
        "RC2-05B BUCLE: el servidor sella otra vez el plan que aborta igual"
    )
    assert len(_filas_de_plan(almacenes["base"])) == filas

    # EL REMEDIO DICHO: rechazar la propuesta que nombra la entidad.
    _decidir(propuesta, "REJECT")
    tras = _bloque_plan(_panel(operador, job_id))
    assert tras["atributos"].get("causa") == "PLAN_SUPERSEDED_TRAS_APPLY_FALLIDO", (
        "RC2-05B BUCLE: seguir el remedio no levanta el bloqueo"
    )
    assert _aviso_de(_sellar(operador, job_id)) == "NO_APPROVED_PROPOSALS"
    assert sorted(_entidades_del_grafo(grafo, workspace)) == antes


# ===========================================================================
# #301 CON VARIOS JUEGOS (M-1) -- dos juegos en el MISMO Neo4j
# ---------------------------------------------------------------------------
# Un despliegue, una boveda con DOS carpetas de juego y un Neo4j: el caso de
# la primera demostracion (dos libros de juegos distintos que nombran
# entidades con el mismo identificador). El juego de cada lectura, enlace y
# escritura es el de la CORRIDA. Prefijo de cada fallo: `RC2-05B VARIOS
# JUEGOS:`.
# ===========================================================================

#: El juego del ejemplo y un segundo juego del mismo despliegue.
JUEGO_A = "ws-cofradia"
JUEGO_B = "ws-otro-juego"


def _directorio_de_fuente_en(base: Path, nombre: str, texto: str, juego: str) -> Path:
    """Como `_directorio_de_fuente`, pero la fuente es del juego `juego`."""
    directorio = _directorio_de_fuente(base, nombre, texto)
    for fichero in ("perfil-operador.json", "catalogo-workspace.json"):
        ruta = directorio / fichero
        datos = json.loads(ruta.read_text(encoding="utf-8"))
        datos["workspace"] = juego
        if "source_asset_id" in datos:
            datos["source_asset_id"] = f"profile:{juego}"
        ruta.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
    return directorio


def _boveda_de_dos_juegos(tmp_path: Path, monkeypatch) -> Path:
    """La boveda del despliegue con DOS carpetas de juego (M-1, N-4).

    Se pone DESPUES de ingerir (como `test_m1_sellado_juego_no_disponible`):
    a partir de aqui los dos juegos son del despliegue, y sellar, aplicar,
    aprobar un alta o usar una entidad existente pasan por la regla N-4. La
    escritura queda habilitada para los dos juegos con la LISTA de M-6, y el
    juego por defecto no es ninguno de los dos (nadie hereda acceso).
    """
    from app.config import get_settings

    raiz = tmp_path / "bovedas-301"
    for carpeta, juego in (("cofradia", JUEGO_A), ("otro-juego", JUEGO_B)):
        (raiz / carpeta).mkdir(parents=True)
        (raiz / carpeta / "perfil-operador.json").write_text(
            json.dumps({"workspace": juego}), encoding="utf-8")
    monkeypatch.setenv("S9K_VAULT_ROOT", str(raiz))
    monkeypatch.setenv("S9K_VAULT_REQUIRE_MOUNT", "0")
    monkeypatch.setenv("S9K_DEFAULT_WORKSPACE", "leyenda")
    monkeypatch.setenv("S9K_WRITER_WORKSPACE", f"{JUEGO_A},{JUEGO_B}")
    get_settings.cache_clear()
    return raiz


def _gestor_de(real_app, auth_on, username: str, juegos: tuple):
    """Un NO administrador que gestiona accesos y solo tiene `juegos`.

    `(cliente, usuario)`. La guarda del hueco (`require_admin`) lo pararia en
    la puerta; quien lo use la sustituye por este usuario para medir la
    SEGUNDA puerta: el alcance del gestor dentro de la accion.
    """
    import dataclasses

    from app.auth import db as auth_db_mod

    cookie = _cookie(auth_on, username, "reviewer")
    with auth_db_mod.get_conn(auth_on) as conn:
        usuario = auth_db_mod.get_user_by_username(conn, username)
        for juego in juegos:
            auth_db_mod.set_workspace_access(conn, usuario.id, juego, enabled=True)
    gestor = dataclasses.replace(usuario, capability_overrides={"can_manage_access": True})
    return _cliente(real_app, cookie), gestor


def _conceder_y_elegir(cliente, auth_on, usuario, juego: str) -> None:
    from app.auth import db as auth_db_mod

    with auth_db_mod.get_conn(auth_on) as conn:
        auth_db_mod.set_workspace_access(conn, usuario.id, juego, enabled=True)
    r = cliente.post("/juego/select", data={"workspace": juego, "next": "/",
                                            "csrf_token": _csrf(cliente)})
    assert r.status_code == 302, f"no se pudo elegir el juego {juego}: HTTP {r.status_code}"


def _nodo(driver, workspace: str, entity_id: str) -> dict:
    with driver.session() as sesion:
        fila = sesion.run(
            "MATCH (e:V3Entity {entity_id: $id, workspace: $ws}) "
            "RETURN e.version AS version, e.state_hash AS hash, e.name AS nombre",
            id=entity_id, ws=workspace).single()
    return dict(fila) if fila else {}


def _dos_juegos_ingeridos(operador, cola, almacenes, monkeypatch, tmp_path):
    """La MISMA nota ingerida en el juego A y en el B, y la boveda de dos juegos.

    `(job_a, pa, altas_a, job_b, pb, altas_b, compartidas)`: una propuesta
    aplicable de cada juego y las altas que nombran las dos (mismo
    `entity_id`). Las dos ingestas van ANTES de escribir nada: ninguna ve lo
    de la otra al ingerir.
    """
    job_a = _ingerir_desde(operador, cola, monkeypatch, _directorio_de_fuente_en(
        tmp_path, "fuente-juego-a", NOTA_FUENTE_A, JUEGO_A))
    job_b = _ingerir_desde(operador, cola, monkeypatch, _directorio_de_fuente_en(
        tmp_path, "fuente-juego-b", NOTA_FUENTE_A, JUEGO_B))
    _boveda_de_dos_juegos(tmp_path, monkeypatch)
    propuestas = _propuestas(almacenes["propuestas"])
    pa, altas_a = _propuesta_con_altas(propuestas, job_a)
    pb, altas_b = _propuesta_con_altas(propuestas, job_b)
    assert pa is not None and pb is not None, (
        "RC2-05B SIN CORPUS: la nota no produce una propuesta aplicable con altas en "
        f"los dos juegos: A={_resumen_del_corpus(propuestas, job_a)} "
        f"B={_resumen_del_corpus(propuestas, job_b)}"
    )
    assert (pa["workspace"], pb["workspace"]) == (JUEGO_A, JUEGO_B), (
        "RC2-05B SIN CORPUS: las ingestas no quedaron cada una en su juego"
    )
    compartidas = set(altas_a) & set(altas_b)
    assert compartidas, (
        "RC2-05B SIN CORPUS: los dos juegos no nombran ninguna alta con el mismo "
        f"identificador: A={altas_a} B={altas_b}"
    )
    return job_a, pa, altas_a, job_b, pb, altas_b, compartidas


@neo4j_real
def test_rc2_05b_varios_juegos_lo_que_existe_en_otro_juego_no_se_ofrece_ni_se_enlaza(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch, tmp_path
):
    """La entidad YA existe en el juego B --la escribio el APPLY de una ingesta
    de B, por el panel-- y una ingesta del juego A nombra el mismo
    `entity_id`. Al preparar A no se ve (el plan la crea en A, como con el
    grafo vacio), la pantalla de entidades nuevas de A no ofrece «Usar la
    entidad que ya existe» y la accion, pedida a mano, la rechaza sin guardar
    nada. Al anadir A, la entidad existe una vez en cada juego y la de B no se
    toca."""
    from app.services.v3_review_store import SQLiteReviewStore

    job_a, pa, altas_a, job_b, pb, altas_b, compartidas = _dos_juegos_ingeridos(
        operador, cola, almacenes, monkeypatch, tmp_path)

    _aprobar_con_sus_altas(operador, job_b, pb, altas_b)
    assert _aviso_de(_sellar(operador, job_b)) == _sellado_esperado(pb, job_b, altas_b)
    assert _aviso_de(_aplicar(operador, job_b)) == _aplicado_esperado(pb, job_b, altas_b), (
        "RC2-05B VARIOS JUEGOS: el APPLY del juego B (escritura habilitada por la lista) "
        "no termina"
    )
    en_b = {e: _nodo(grafo, JUEGO_B, e) for e in compartidas}
    assert all(en_b.values()), f"RC2-05B SIN CORPUS: el juego B no tiene las altas: {en_b}"

    _aprobar_con_sus_altas(operador, job_a, pa, altas_a)
    aviso = _aviso_de(_sellar(operador, job_a))
    assert aviso == _sellado_esperado(pa, job_a, altas_a), (
        f"RC2-05B VARIOS JUEGOS: lo que hay en el juego B cambia lo preparado en A: {aviso!r}"
    )
    fila = _ultima_fila(almacenes["base"], job_a)
    assert json.loads(fila["existing_entities_json"] or "[]") == [], (
        "RC2-05B VARIOS JUEGOS: lo preparado en A da por existente una entidad del juego B"
    )
    assert set(altas_a) <= {o["target_entity_id"] for o in json.loads(fila["plan_json"])
                            ["mutation_operations"] if o["operation_type"] == "CREATE_ENTITY"}

    pantalla = operador.get(f"{SLOT_B.prefix}/altas?trabajo={job_a}")
    assert pantalla.status_code == 200
    assert 'data-role="form-enlace"' not in pantalla.text, (
        "RC2-05B VARIOS JUEGOS: la pantalla de A ofrece usar una entidad del juego B"
    )
    for entity_id in compartidas:
        r = operador.post("/panel/operations/enlaces",
                          data={"trabajo": job_a, "entidad": entity_id,
                                "csrf_token": _csrf(operador)})
        assert _aviso_de(r) == "ENLACE_DESCONOCIDO", (
            f"RC2-05B VARIOS JUEGOS: se aprueba usar desde A la entidad {entity_id} del juego B"
        )
    assert SQLiteReviewStore(almacenes["base"]).entity_enlaces_aprobados(
        workspace=JUEGO_A, job_id=job_a) == []

    assert _aviso_de(_aplicar(operador, job_a)) == _aplicado_esperado(pa, job_a, altas_a)
    for entity_id in compartidas:
        assert _cuantas(grafo, JUEGO_A, entity_id) == 1 and _cuantas(grafo, JUEGO_B, entity_id) == 1, (
            f"RC2-05B VARIOS JUEGOS: {entity_id} no esta exactamente una vez en cada juego"
        )
        assert _nodo(grafo, JUEGO_B, entity_id) == en_b[entity_id], (
            f"RC2-05B VARIOS JUEGOS: el APPLY de A toco el nodo {entity_id} del juego B"
        )


@neo4j_real
def test_rc2_05b_varios_juegos_el_sellado_de_B_no_lee_el_grafo_de_A(
    real_app, paneles_on, cola, operador, almacenes, grafo, monkeypatch, tmp_path
):
    """El simetrico, mirando la LECTURA: con la entidad ya escrita en el juego
    A, preparar B lee el grafo SOLO con el juego B (cada consulta del sellado
    lleva `ws = B`), no ve lo de A, y el plan de B la crea en B. Lo de A no se
    toca."""
    from app.services import v3_apply as va

    job_a, pa, altas_a, job_b, pb, altas_b, compartidas = _dos_juegos_ingeridos(
        operador, cola, almacenes, monkeypatch, tmp_path)
    _aprobar_con_sus_altas(operador, job_a, pa, altas_a)
    assert _aviso_de(_sellar(operador, job_a)) == _sellado_esperado(pa, job_a, altas_a)
    assert _aviso_de(_aplicar(operador, job_a)) == _aplicado_esperado(pa, job_a, altas_a)
    en_a = {e: _nodo(grafo, JUEGO_A, e) for e in compartidas}
    assert all(en_a.values()), f"RC2-05B SIN CORPUS: el juego A no tiene las altas: {en_a}"

    lecturas: list = []
    abridor = va._driver_de_lectura

    class _SesionEspia:
        def __init__(self, sesion):
            self._sesion = sesion

        def __enter__(self):
            self._sesion.__enter__()
            return self

        def __exit__(self, *exc):
            return self._sesion.__exit__(*exc)

        def run(self, consulta, params=None, **kwargs):
            lecturas.append(dict(params or {}))
            return self._sesion.run(consulta, params, **kwargs)

    class _DriverEspia:
        def __init__(self, driver):
            self._driver = driver

        def session(self, **kwargs):
            return _SesionEspia(self._driver.session(**kwargs))

        def close(self):
            self._driver.close()

    monkeypatch.setattr(va, "_driver_de_lectura", lambda: _DriverEspia(abridor()))

    _aprobar_con_sus_altas(operador, job_b, pb, altas_b)
    aviso = _aviso_de(_sellar(operador, job_b))
    assert lecturas and {p.get("ws") for p in lecturas} == {JUEGO_B}, (
        f"RC2-05B VARIOS JUEGOS: el sellado de B leyo el grafo con otro juego: {lecturas}"
    )
    assert aviso == _sellado_esperado(pb, job_b, altas_b), (
        f"RC2-05B VARIOS JUEGOS: lo que hay en el juego A cambia lo preparado en B: {aviso!r}"
    )
    fila = _ultima_fila(almacenes["base"], job_b)
    assert json.loads(fila["existing_entities_json"] or "[]") == [], (
        "RC2-05B VARIOS JUEGOS: lo preparado en B da por existente una entidad del juego A"
    )
    assert set(altas_b) <= {o["target_entity_id"] for o in json.loads(fila["plan_json"])
                            ["mutation_operations"] if o["operation_type"] == "CREATE_ENTITY"}
    assert _aviso_de(_aplicar(operador, job_b)) == _aplicado_esperado(pb, job_b, altas_b)
    for entity_id in compartidas:
        assert _cuantas(grafo, JUEGO_A, entity_id) == 1 and _cuantas(grafo, JUEGO_B, entity_id) == 1
        assert _nodo(grafo, JUEGO_A, entity_id) == en_a[entity_id], (
            f"RC2-05B VARIOS JUEGOS: el APPLY de B toco el nodo {entity_id} del juego A"
        )


@neo4j_real
def test_rc2_05b_varios_juegos_un_gestor_no_enlaza_fuera_de_su_juego(
    real_app, paneles_on, cola, operador, almacenes, grafo, auth_on, monkeypatch, tmp_path
):
    """«Usar la entidad que ya existe» respeta el ALCANCE DEL GESTOR (la regla de
    `admin._exigir_alcance_del_gestor`): quien no es administrador y no tiene
    el juego de la ingesta recibe 403 y no queda nada aprobado, aunque la
    entidad sea enlazable de verdad (el administrador la enlaza y se anade). El
    control: con ese juego concedido y elegido, deja de ser 403."""
    from app.auth.dependencies import require_admin
    from app.services.v3_review_store import SQLiteReviewStore

    job_b = _ingerir_desde(operador, cola, monkeypatch, _directorio_de_fuente_en(
        tmp_path, "fuente-juego-b", NOTA_FUENTE_A, JUEGO_B))
    _boveda_de_dos_juegos(tmp_path, monkeypatch)
    pb, altas_b = _propuesta_con_altas(_propuestas(almacenes["propuestas"]), job_b)
    assert pb is not None and altas_b, "RC2-05B SIN CORPUS: el juego B no tiene propuesta con altas"
    declaradas = (pb["plan_context_by_run"][job_b]).get("entity_altas") or {}
    for entity_id in altas_b:
        _sembrar_como_otra_ingesta(grafo, JUEGO_B, entity_id,
                                   (declaradas.get(entity_id) or {}).get("entity_type") or "Character")
    _aprobar_con_sus_altas(operador, job_b, pb, altas_b)
    assert _aviso_de(_sellar(operador, job_b)) == "PLAN_SEALED_SIN_ENLACE"

    cliente, gestor = _gestor_de(real_app, auth_on, "gestor_juego_a", (JUEGO_A,))
    real_app.dependency_overrides[require_admin] = lambda: gestor
    try:
        fuera = cliente.post("/panel/operations/enlaces",
                             data={"trabajo": job_b, "entidad": altas_b[0],
                                   "csrf_token": _csrf(cliente)})
        assert fuera.status_code == 403, (
            "RC2-05B VARIOS JUEGOS: un gestor sin el juego de la ingesta usa una entidad "
            f"existente de ese juego: HTTP {fuera.status_code} {fuera.headers.get('location')}"
        )
        assert SQLiteReviewStore(almacenes["base"]).entity_enlaces_aprobados(
            workspace=JUEGO_B, job_id=job_b) == [], (
            "RC2-05B VARIOS JUEGOS: el 403 dejo un enlace aprobado"
        )
        _conceder_y_elegir(cliente, auth_on, gestor, JUEGO_B)
        dentro = cliente.post("/panel/operations/enlaces",
                              data={"trabajo": job_b, "entidad": altas_b[0],
                                    "csrf_token": _csrf(cliente)})
        assert dentro.status_code == 303, (
            "RC2-05B VARIOS JUEGOS: con el juego concedido y elegido el gestor sigue "
            f"recibiendo HTTP {dentro.status_code}: el 403 no era por el juego"
        )
    finally:
        real_app.dependency_overrides.pop(require_admin, None)

    enlazadas = {f["entity_id"] for f in SQLiteReviewStore(almacenes["base"])
                 .entity_enlaces_aprobados(workspace=JUEGO_B, job_id=job_b)}
    enlazadas |= set(_enlazar_todo_lo_que_se_ofrece(operador, job_b))
    assert enlazadas == set(altas_b)
    assert _aviso_de(_sellar(operador, job_b)) == "PLAN_SEALED"
    assert _aviso_de(_aplicar(operador, job_b)) == "PLAN_APPLIED"
    for entity_id in altas_b:
        assert _cuantas(grafo, JUEGO_B, entity_id) == 1
        assert _cuantas(grafo, JUEGO_A, entity_id) == 0


# ===========================================================================
# ACEPTACION AUTOMATICA contra Neo4j REAL: ingesta -> politica -> grafo -> atras
# ===========================================================================
#
# La orden del operador: lo que cumple los criterios de aceptacion se
# incorpora SOLO; a revision van unicamente las excepciones. Aqui se mide el
# recorrido entero con el grafo de verdad: la ingesta REAL de la nota del
# ejemplo (con visibilidad `player`, la de `compartido/`), la politica
# (`app.services.v3_aceptacion`), el sellado y el APPLY por la ruta canonica
# del producto, lo que queda en Neo4j, y la vuelta atras con la poliza que el
# propio APPLY emitio. El control negativo es la misma corrida sin visibilidad
# declarada: no se escribe nada.
#
# Las afirmaciones llevan el prefijo `ACEPTACION <CAUSA>:` que busca el
# calibrador `scripts/calibracion/mutaciones_aceptacion_automatica.py`.

AHORA_ACEPTACION = "2026-12-01T10:00:00Z"


def _ingesta_directa(driver, propuestas: Path, visibilidad) -> str:
    """La ingesta REAL, en seco, observando el grafo (solo lectura)."""
    _motor_en_ruta()
    from knowledge_v3.pipeline import ingest_cli

    job_id = f"job-acept-{uuid.uuid4().hex[:10]}"
    ingest_cli.run_ingest(
        EJEMPLOS / "nota-cofradia-de-ambar.md",
        profile_path=EJEMPLOS / "perfil-operador.json",
        catalog_path=EJEMPLOS / "catalogo-workspace.json",
        workspace="ws-cofradia", now=AHORA_ACEPTACION, ingested_at=AHORA_ACEPTACION,
        driver=driver, visibility=visibilidad,
        review_proposals_dir=propuestas, job_id=job_id,
    )
    return job_id


def _capturar_polizas(monkeypatch) -> list:
    """Las polizas de rollback que emite el APPLY del producto, tal cual."""
    _motor_en_ruta()
    from knowledge_v3.writer import apply as apply_mod

    polizas: list = []
    original = apply_mod.apply_v3

    def con_poliza(*args, **kwargs):
        salida = original(*args, **kwargs)
        polizas.append(salida.rollback)
        return salida

    monkeypatch.setattr(apply_mod, "apply_v3", con_poliza)
    return polizas


@neo4j_real
def test_aceptacion_automatica_incorpora_sola_lo_que_cumple_y_se_deshace(
    almacenes, grafo, monkeypatch
):
    _motor_en_ruta()
    from knowledge_v3 import aceptacion
    from knowledge_v3.writer.rollback_provenance import execute_rollback

    from app.services.v3_aceptacion import AceptacionAutomatica
    from app.services.v3_review import ReviewService, load_proposals

    workspace = "ws-cofradia"
    sembradas = _sembrar_entidades(grafo, workspace, _catalogo_del_ejemplo())
    assert sembradas and _afirmaciones(grafo, workspace) == []

    job_id = _ingesta_directa(grafo, almacenes["propuestas"], "player")
    clasificacion = aceptacion.clasificar_corrida(
        load_proposals(almacenes["propuestas"], incluir_aceptadas=True), job_id,
        visibilidad_de_la_ruta="player")
    aceptadas = {c.proposal_id for c in clasificacion.por_veredicto(aceptacion.ACEPTAR_AUTO)}
    a_revision = {c.proposal_id for c in clasificacion.por_veredicto(aceptacion.REVISAR)}
    assert aceptadas, (
        "ACEPTACION SIN CORPUS: la nota del ejemplo, con sus entidades en el grafo y "
        "visibilidad `player`, no deja nada que la politica acepte: "
        f"{[c.to_dict() for c in clasificacion.clasificaciones]}")

    polizas = _capturar_polizas(monkeypatch)
    # El registro del trabajo como lo deja `ingest_v3`: lo declarado, la tabla de
    # la ruta (`compartido/` -> `player`) y lo aplicado coinciden.
    verificada = {"result": {"visibilidad": {
        "declarada": "player", "ruta": "player", "aplicada": "player"}}}
    acta = AceptacionAutomatica().procesar_corrida(
        workspace=workspace, job_id=job_id, trabajo=verificada)
    assert acta["estado"] == "aplicada", f"ACEPTACION APPLY: {acta}"

    # LAS DECISIONES SON DEL SISTEMA, con su identidad, y solo las aceptadas.
    decisiones = {d["proposal_id"]: d for d in ReviewService().store.decisions()}
    for pid in aceptadas:
        assert decisiones[pid]["reviewer"] == aceptacion.SISTEMA, decisiones[pid]
        assert decisiones[pid]["human_decision"] == "APPROVE"
    for pid in a_revision:
        assert pid not in decisiones, (
            f"ACEPTACION EXCEPCION: una excepcion recibio decision sin persona: {pid}")

    # EL PLAN LO DICE: eslabon de la politica, motivo de la politica.
    fila = _filas_de_plan(almacenes["base"])[-1]
    assert fila["state"] == "applied", fila["state"]
    documento = json.loads(fila["plan_json"])
    cadena = [v["validator"] for v in documento["local_approval"]["validator_chain"]]
    assert "acceptance_policy" in cadena, (
        f"ACEPTACION AUDITORIA: el plan aplicado no dice que lo aprobo la politica: {cadena}")
    assert "human_review" not in cadena, cadena
    for decision in documento["decisions"]:
        assert "POLICY_AUTO_APPROVED" in decision["reason_codes"], decision

    # LO QUE ESTA EN NEO4J ES EXACTAMENTE LO QUE EL PLAN DECLARO.
    esperadas = sorted(op["assertion_id"] for op in documento["mutation_operations"]
                       if op["operation_type"] == "CREATE_ASSERTION")
    escritas = _afirmaciones(grafo, workspace)
    assert esperadas and sorted(f["id"] for f in escritas) == esperadas, (
        f"ACEPTACION APPLY: plan={esperadas} grafo={escritas}")
    with grafo.session() as sesion:
        visibilidades = {f["v"] for f in sesion.run(
            "MATCH (a:V3Assertion {workspace: $ws}) RETURN a.visibility AS v",
            ws=workspace).data()}
    assert visibilidades == {"player"}, (
        f"ACEPTACION RESERVADO: la politica escribio con otra visibilidad: {visibilidades}")
    # Con procedencia: cada afirmacion llega a su fuente.
    for f in escritas:
        assert _recorrido(grafo, workspace, f["id"]), (
            f"ACEPTACION PROCEDENCIA: {f['id']} no llega a su evidencia")
    # Sin duplicar entidades: las sembradas siguen siendo una por id.
    for entity_id in sembradas:
        assert _cuenta(grafo, "MATCH (n:V3Entity {workspace: $ws, entity_id: $id}) "
                       "RETURN count(n) AS c", ws=workspace, id=entity_id) == 1

    # LA COLA SOLO TIENE EXCEPCIONES.
    en_cola = {i["proposal_id"] for i in ReviewService().queue(workspace).items}
    assert not (en_cola & aceptadas), "lo aceptado sigue en la cola de revision"

    # Y SE DESHACE con la poliza que emitio el APPLY.
    assert polizas and polizas[-1] is not None, "el APPLY no emitio poliza de rollback"
    with grafo.session() as sesion:
        execute_rollback(sesion, polizas[-1])
    assert _afirmaciones(grafo, workspace) == [], (
        "ACEPTACION DESHACER: la vuelta atras dejo afirmaciones de la politica")
    for entity_id in sembradas:
        assert _cuenta(grafo, "MATCH (n:V3Entity {workspace: $ws, entity_id: $id}) "
                       "RETURN count(n) AS c", ws=workspace, id=entity_id) == 1, (
            "la vuelta atras se llevo una entidad que no era de este plan")


@neo4j_real
def test_aceptacion_automatica_sin_visibilidad_declarada_no_escribe(
    almacenes, grafo, monkeypatch
):
    from app.services.v3_aceptacion import AceptacionAutomatica

    workspace = "ws-cofradia"
    _sembrar_entidades(grafo, workspace, _catalogo_del_ejemplo())
    job_id = _ingesta_directa(grafo, almacenes["propuestas"], None)
    acta = AceptacionAutomatica().procesar_corrida(workspace=workspace, job_id=job_id)
    assert acta["estado"] == "sin_aceptadas", (
        f"ACEPTACION RESERVADO: sin visibilidad declarada la politica llego a aplicar: {acta}")
    assert _afirmaciones(grafo, workspace) == [], (
        "ACEPTACION RESERVADO: material sin visibilidad declarada acabo en el grafo")
    assert _filas_de_plan(almacenes["base"]) == []


@neo4j_real
def test_aceptacion_automatica_lo_que_ya_escribio_otra_ingesta_no_se_repite(
    almacenes, grafo
):
    """Dos ingestas leen el grafo ANTES de que ninguna se aplique --lo normal con
    los fragmentos de un documento--. El plan es CREATE-only: un hecho repetido
    abortaba el de la segunda entero."""
    from app.services.v3_aceptacion import AceptacionAutomatica

    workspace = "ws-cofradia"
    _sembrar_entidades(grafo, workspace, _catalogo_del_ejemplo())
    trabajos = [_ingesta_directa(grafo, almacenes["propuestas"], "player") for _ in range(2)]
    verificada = {"result": {"visibilidad": {
        "declarada": "player", "ruta": "player", "aplicada": "player"}}}
    primera, segunda = (AceptacionAutomatica().procesar_corrida(
        workspace=workspace, job_id=j, trabajo=verificada) for j in trabajos)
    assert primera["estado"] == "aplicada", f"ACEPTACION APPLY: {primera}"
    assert segunda["estado"] == "sin_aceptadas" and segunda["descartadas"] >= 1, (
        f"ACEPTACION REPETIDA: lo ya escrito no se descarto: {segunda}")
    escritas = [f["id"] for f in _afirmaciones(grafo, workspace)]
    assert len(escritas) == len(set(escritas)) == primera["afirmaciones_escritas"], escritas
