# -*- coding: utf-8 -*-
"""P1 · habilitar desde la configuración (A15, A29/P6, A16/P8).

Tres cosas que hasta ahora exigían consola:

* **A15** — los paneles venían apagados de fábrica y la plantilla de despliegue
  no declaraba sus interruptores. Ahora `deploy/config/viewer.env.example` los
  declara ENCENDIDOS, se pueden apagar por configuración y encenderlos no da
  acceso a quien no tiene el rol.
* **A29 / P6** — el permiso de APLICAR se leía de `os.environ` a pelo, así que
  escribirlo en el `.env` del servicio no lo habilitaba. Ahora se lee por la
  misma autoridad que el resto (`effective_env_value`), el gate recibe esos
  mismos valores y la pantalla dice si está habilitado, para qué juego y qué
  hacer si no.
* **A16 / P8** — una pantalla de administración, de solo lectura, con la
  configuración efectiva y SIN secretos.

Cada prueba falla sobre `origin/main` anterior a este cambio (plantilla sin
paneles, permiso ciego a `.env`, ruta inexistente) y pasa con él.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient

REPO = Path(__file__).resolve().parents[2]
PLANTILLA_DESPLIEGUE = REPO / "deploy" / "config" / "viewer.env.example"
PASSWORD = "P1Configuracion_1234567890!"

ALLOW = "S9K_ALLOW_REAL_INGEST"
WS = "S9K_WRITER_WORKSPACE"
RESULTADO = "S9K_PANEL_RESULTADO_ENABLED"


# ---------------------------------------------------------------------------
# Arnés
# ---------------------------------------------------------------------------

@pytest.fixture
def real_app():
    from app.main import app
    return app


@pytest.fixture(autouse=True)
def _aislado(tmp_path, monkeypatch):
    """Ni permiso de aplicar ni interruptores heredados de otro test, y un
    directorio de trabajo SIN `.env`: lo que se mide es lo que fija cada test."""
    for clave in (ALLOW, WS, RESULTADO):
        monkeypatch.delenv(clave, raising=False)
    from app.chassis import FEATURE_SLOTS, slot_flag_env
    for slot in FEATURE_SLOTS:
        monkeypatch.delenv(slot_flag_env(slot), raising=False)
    trabajo = tmp_path / "cwd"
    trabajo.mkdir()
    monkeypatch.chdir(trabajo)
    monkeypatch.setenv("S9K_HEALTH_REPORT_PATH", str(tmp_path / "health" / "last.json"))
    from app.auth.config import get_auth_settings
    get_auth_settings.cache_clear()
    yield trabajo
    get_auth_settings.cache_clear()


@pytest.fixture
def auth_on(tmp_path, monkeypatch):
    db_path = tmp_path / "auth.db"
    monkeypatch.setenv("S9K_AUTH_ENABLED", "true")
    monkeypatch.setenv("S9K_AUTH_DB_PATH", str(db_path))
    from app.auth.config import get_auth_settings
    get_auth_settings.cache_clear()
    from app.auth import db as auth_db_mod
    auth_db_mod.ensure_migrated(db_path)
    return db_path


def _usuario(db_path: Path, username: str, role: str):
    from app.auth import db as auth_db_mod
    from app.auth.passwords import hash_password

    with auth_db_mod.get_conn(db_path) as conn:
        user = auth_db_mod.create_user(
            conn, username=username, display_name=username.title(),
            password_hash=hash_password(PASSWORD), role=role,
        )
        auth_db_mod.update_user(conn, user.id, must_change_password=False)
        return auth_db_mod.get_user_by_id(conn, user.id)


def _cliente(app, db_path: Path | None = None, username: str | None = None,
             role: str | None = None):
    """Cliente sin redirecciones. Con `role`, autenticado de verdad."""
    c = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
    user = None
    if role is not None:
        from app.auth import db as auth_db_mod
        from app.auth.config import get_auth_settings
        from app.auth.sessions import create_session

        user = _usuario(db_path, username or f"p1_{role}", role)
        with auth_db_mod.get_conn(db_path) as conn:
            token, _ = create_session(conn, user)
        c.cookies.set(get_auth_settings().S9K_SESSION_COOKIE_NAME, token)
    return c, user


def _interruptores_de_la_plantilla() -> dict:
    """Los `S9K_PANEL_*` que declara la plantilla de despliegue, tal cual."""
    valores = dotenv_values(PLANTILLA_DESPLIEGUE)
    return {k: v for k, v in valores.items() if k.upper().startswith("S9K_PANEL_")}


def _instalar_plantilla(monkeypatch) -> dict:
    """Aplica SOLO los interruptores de la plantilla de despliegue al proceso.

    No se copia la plantilla entera a `.env`: traería rutas de producción
    (`/var/lib/...`) que otros módulos cachean y contaminarían la sesión.
    """
    interruptores = _interruptores_de_la_plantilla()
    for clave, valor in interruptores.items():
        monkeypatch.setenv(clave, valor or "")
    return interruptores


def _html(c, ruta: str):
    return c.get(ruta, headers={"accept": "text/html"})


# ===========================================================================
# A15 · paneles encendidos de serie, apagables, sin dar acceso a nadie más
# ===========================================================================

def test_a15_la_plantilla_de_despliegue_enciende_los_cinco_paneles():
    """La instalación normal copia esta plantilla TAL CUAL: tiene que traer los
    cuatro huecos y la pantalla de resultado encendidos, con un valor que el
    interruptor (fallo cerrado) reconoce como encendido."""
    from app.chassis import FEATURE_SLOTS, FLAG_ON_VALUES, slot_flag_env

    valores = dotenv_values(PLANTILLA_DESPLIEGUE)
    claves = [slot_flag_env(s) for s in FEATURE_SLOTS] + [RESULTADO]
    apagados = [c for c in claves
                if (valores.get(c) or "").strip().lower() not in FLAG_ON_VALUES]
    assert not apagados, (
        "la plantilla de despliegue no enciende %s: una instalación normal los "
        "dejaría apagados y solo se podrían encender por consola" % apagados)


def test_a15_con_la_plantilla_un_rol_sin_permiso_no_ve_ni_entra_en_los_paneles(
    real_app, auth_on, monkeypatch
):
    """NEGATIVO. Encender los paneles por la plantilla no da acceso a nadie:
    un lector no los ve en el menú ni entra (403), un revisor no entra en
    Operaciones y un anónimo va a la entrada. CONTROL POSITIVO en la misma
    prueba: el panel de Entidades (rol lectura) SÍ aparece, o lo que se
    estaría midiendo es un panel apagado, no una guarda."""
    from app.chassis import FEATURE_SLOTS, nav_for, slot_enabled, slot_flag_env

    interruptores = _instalar_plantilla(monkeypatch)
    for slot in FEATURE_SLOTS:
        assert slot_flag_env(slot) in interruptores, slot.key
        assert slot_enabled(slot), f"la plantilla no enciende el hueco {slot.key}"

    por_clave = {s.key: s for s in FEATURE_SLOTS}
    lector, lector_user = _cliente(real_app, auth_on, "p1_lector", "viewer")
    for clave in ("B", "C", "F"):
        r = _html(lector, por_clave[clave].prefix)
        assert r.status_code == 403, (
            f"un lector entra en el panel {clave} encendido: {r.status_code}")
    assert _html(lector, "/panel/resultado/no-existe-p1").status_code == 403

    menu = {i["route_name"] for i in nav_for(real_app, lector_user)}
    for clave in ("B", "C", "F"):
        assert por_clave[clave].route_name not in menu, (
            f"el menú del lector enlaza el panel {clave}, que no puede usar")
    assert por_clave["G"].route_name in menu, "control positivo: G debía verse"
    assert "admin_config" not in menu

    revisor, revisor_user = _cliente(real_app, auth_on, "p1_revisor", "reviewer")
    assert _html(revisor, por_clave["B"].prefix).status_code == 403
    assert por_clave["B"].route_name not in {
        i["route_name"] for i in nav_for(real_app, revisor_user)}

    anonimo, _ = _cliente(real_app)
    for slot in FEATURE_SLOTS:
        assert _html(anonimo, slot.prefix).status_code in (302, 401), slot.key


def test_a15_un_panel_se_apaga_por_configuracion_y_los_demas_siguen(
    real_app, auth_on, monkeypatch
):
    """Encendidos de serie, pero APAGABLES: `false` en la configuración apaga
    ese panel (404 y fuera del menú) aunque la plantilla lo traiga encendido,
    y los demás siguen encendidos."""
    from app.chassis import FEATURE_SLOTS, nav_for, slot_enabled, slot_flag_env

    _instalar_plantilla(monkeypatch)
    operaciones = next(s for s in FEATURE_SLOTS if s.key == "B")
    monkeypatch.setenv(slot_flag_env(operaciones), "false")

    admin, admin_user = _cliente(real_app, auth_on, "p1_admin_apaga", "admin")
    assert _html(admin, operaciones.prefix).status_code == 404
    menu = {i["route_name"] for i in nav_for(real_app, admin_user)}
    assert operaciones.route_name not in menu
    for slot in FEATURE_SLOTS:
        if slot is not operaciones:
            assert slot_enabled(slot), f"apagar B apagó también {slot.key}"
            assert slot.route_name in menu, slot.key


# ===========================================================================
# A29 / P6 · el permiso de aplicar sale de la configuración del producto
# ===========================================================================

def test_a29_el_permiso_escrito_en_el_env_del_servicio_habilita_aplicar(_aislado):
    """El defecto: `S9K_ALLOW_REAL_INGEST=1` y `S9K_WRITER_WORKSPACE` en el
    `.env` del visor NO habilitaban nada, porque se leía `os.environ`. Ahora
    lo habilitan, y el gate del writer recibe EXACTAMENTE esos valores (si no,
    la pantalla ofrecería un botón que el gate siempre rechaza)."""
    (_aislado / ".env").write_text(f"{ALLOW}=1\n{WS}=ws-p1\n", encoding="utf-8")
    assert ALLOW not in os.environ and WS not in os.environ

    from app.services import v3_apply

    servicio = v3_apply.ReviewApplyService.__new__(v3_apply.ReviewApplyService)
    assert servicio._habilitado("ws-p1") is True
    permiso = v3_apply.permiso_de_aplicar("ws-p1")
    assert permiso.habilitado and permiso.juego == "ws-p1"
    entorno = v3_apply.entorno_del_gate()
    assert entorno.get(ALLOW) == "1" and entorno.get(WS) == "ws-p1"
    # Y para otro juego, no.
    assert servicio._habilitado("ws-otro") is False


def test_a29_el_entorno_del_proceso_sigue_mandando_sobre_el_env(_aislado, monkeypatch):
    """Misma precedencia que el resto de ajustes: lo que fija el servicio
    (systemd) gana a `.env`. Un `.env` no puede reabrir lo que el entorno
    cierra, y el gate recibe el valor del entorno."""
    (_aislado / ".env").write_text(f"{ALLOW}=1\n{WS}=ws-p1\n", encoding="utf-8")
    monkeypatch.setenv(ALLOW, "0")

    from app.services import v3_apply

    permiso = v3_apply.permiso_de_aplicar("ws-p1")
    assert permiso.causa == v3_apply.PERMISO_DESACTIVADO
    assert v3_apply.entorno_del_gate().get(ALLOW) == "0"


def test_a29_aplicar_sin_habilitar_dice_la_causa_y_que_hacer(_aislado, monkeypatch):
    """NEGATIVO. Cada causa por la que no se puede aplicar se dice con su
    frase, el juego en cuestión y qué hacer; ninguna es «avisa a alguien»."""
    from app.services import v3_apply

    sin_permiso = v3_apply.permiso_de_aplicar("ws-p1")
    assert sin_permiso.causa == v3_apply.PERMISO_DESACTIVADO
    assert "desactivado" in sin_permiso.mensaje
    assert "«ws-p1»" in sin_permiso.que_hacer and "reiniciar" in sin_permiso.que_hacer

    monkeypatch.setenv(ALLOW, "1")
    sin_juego = v3_apply.permiso_de_aplicar("ws-p1")
    assert sin_juego.causa == v3_apply.PERMISO_SIN_JUEGO
    assert "en qué juego" in sin_juego.mensaje
    assert "«ws-p1»" in sin_juego.que_hacer

    monkeypatch.setenv(WS, "ws-otro")
    otro = v3_apply.permiso_de_aplicar("ws-p1")
    assert otro.causa == v3_apply.PERMISO_OTRO_JUEGO
    assert "«ws-otro»" in otro.mensaje and "«ws-p1»" in otro.mensaje
    assert "«ws-p1»" in otro.que_hacer

    bien = v3_apply.permiso_de_aplicar("ws-otro")
    assert bien.habilitado and bien.que_hacer is None
    assert "«ws-otro»" in bien.mensaje

    for p in (sin_permiso, sin_juego, otro):
        assert ALLOW not in p.mensaje + p.que_hacer, "jerga en el mensaje"


def test_a29_la_consola_dice_la_causa_tras_un_aplicar_rechazado(
    real_app, auth_on, monkeypatch
):
    """Tras `APPLY_NOT_ENABLED`, la consola de operaciones (a la que vuelve el
    POST) dice el acuse Y la causa concreta, con qué hacer. Y cuando está
    habilitado, dice para qué juego."""
    from app import jobs_client
    from app.authz.context import build_viewer_context
    from app.authz.dependencies import get_visibility_scope
    from app.authz.scope import VisibilityScope
    from app.panel_errors import CATALOGO

    monkeypatch.setattr(jobs_client, "jobs_db_status",
                        lambda: {"ok": False, "error": "jobs_db_not_found"})
    real_app.dependency_overrides[get_visibility_scope] = lambda: VisibilityScope(
        build_viewer_context(role="viewer", auth_enabled=True,
                             default_workspace="ws-p1"))
    try:
        _instalar_plantilla(monkeypatch)
        admin, _ = _cliente(real_app, auth_on, "p1_admin_consola", "admin")

        r = _html(admin, "/panel/operations?aviso=APPLY_NOT_ENABLED")
        assert r.status_code == 200, r.status_code
        assert 'data-aviso-code="APPLY_NOT_ENABLED"' in r.text
        assert "configuración" in CATALOGO["APPLY_NOT_ENABLED"]
        bloque = re.search(r'<section[^>]*data-role="permiso-aplicar".*?</section>',
                           r.text, re.S)
        assert bloque, "la consola no dice por qué no se puede añadir"
        assert 'data-permiso-causa="desactivado"' in bloque.group(0)
        assert 'data-role="permiso-que-hacer"' in bloque.group(0)
        assert "reiniciar el servicio" in bloque.group(0)
        assert "solo sirve en desarrollo" in bloque.group(0)

        monkeypatch.setenv(ALLOW, "1")
        monkeypatch.setenv(WS, "ws-p1")
        r = _html(admin, "/panel/operations")
        bloque = re.search(r'<section[^>]*data-role="permiso-aplicar".*?</section>',
                           r.text, re.S)
        assert bloque and 'data-permiso-causa="habilitado"' in bloque.group(0)
        assert "habilitado para el juego «ws-p1»" in bloque.group(0)
    finally:
        real_app.dependency_overrides.pop(get_visibility_scope, None)


class _AlmacenDeEnsayo:
    """Lo mínimo del almacén de decisiones para que `aplicar()` llegue al gate:
    un plan sellado, que se deja tomar, y un registro de desenlace que no hace
    nada. No es un almacén: es la frontera del ensayo."""

    def __init__(self, plan_hash: str):
        self.desenlaces = []
        self._plan = {
            "plan_id": "plan-p1",
            "plan_hash": plan_hash,
            "plan_json": '{"mutation_operations": [{"op": "ensayo"}], '
                         '"snapshot_id": "snap-p1"}',
            "provenance_json": None,
        }

    def sealed_plan(self, *, workspace, job_id):
        return {"plan_id": self._plan["plan_id"]}

    def claim_for_apply(self, *, plan_id, now):
        return {"claimed": True, "plan": dict(self._plan)}

    def record_apply_result(self, **kwargs):
        self.desenlaces.append(kwargs)


def _aplicar_hasta_el_gate(monkeypatch):
    """Ejecuta `ReviewApplyService.aplicar()` de verdad hasta el gate REAL del
    writer (`knowledge_v3.writer.gate.evaluate`) y devuelve su veredicto.

    Solo se sustituye lo que escribiría: `apply_v3` evalúa el gate con el
    `OperatorRequest` que construyó `aplicar()` —su `env` incluido— y se
    detiene sin escribir; `GraphWriter` no abre nada."""
    from types import SimpleNamespace

    from app.services import v3_apply

    real = v3_apply._motor()
    from knowledge_v3.writer import gate  # el puente ya está en sys.path

    plan_hash = "a" * 64
    visto: dict = {}

    def apply_v3_de_ensayo(documento, peticion, *, writer, provenance):
        vista = SimpleNamespace(plan_hash_value=plan_hash,
                                mutation_operations=documento["mutation_operations"])
        visto["gate"] = gate.evaluate(vista, peticion, audit_available=True)
        raise RuntimeError("fin del ensayo: no se escribe nada")

    monkeypatch.setattr(v3_apply, "_motor", lambda: v3_apply._Motor(
        review_plan=real.review_plan, apply_v3=apply_v3_de_ensayo,
        ProvenanceBundle=real.ProvenanceBundle, verify_effects=real.verify_effects,
        OperatorRequest=real.OperatorRequest, GraphWriter=lambda **kw: object(),
        MODE_APPLY=real.MODE_APPLY,
    ))
    servicio = v3_apply.ReviewApplyService(
        review=SimpleNamespace(store=_AlmacenDeEnsayo(plan_hash)))
    with pytest.raises(v3_apply.ApplyError) as exc:
        servicio.aplicar(workspace="ws-p1", job_id="job-p1", operator_id="panel:p1")
    return exc.value.code, visto.get("gate")


def test_a29_aplicar_con_el_permiso_solo_en_el_env_llega_al_gate_y_el_gate_lo_admite(
    _aislado, monkeypatch
):
    """P2 de la revisión: `aplicar()` tiene que entregar al gate los valores
    que leyó de la configuración (`entorno_del_gate`). Con el permiso SOLO en
    `.env` y el entorno del proceso limpio, el gate REAL no puede rechazar por
    entorno. Si `aplicar()` volviera a pasar `env=dict(os.environ)`, el gate
    diría `GATE_ENV_NOT_ALLOWED` y esto se pondría rojo."""
    (_aislado / ".env").write_text(f"{ALLOW}=1\n{WS}=ws-p1\n", encoding="utf-8")
    assert ALLOW not in os.environ and WS not in os.environ

    codigo, veredicto = _aplicar_hasta_el_gate(monkeypatch)
    assert veredicto is not None, (
        f"aplicar() no llegó al gate (código {codigo}): con el permiso en .env "
        "la escritura tiene que estar habilitada")
    assert veredicto.allowed, (
        "el gate del writer RECHAZA lo que la pantalla da por habilitado: "
        f"{veredicto.codes}. aplicar() no le entrega lo que leyó de .env")
    assert codigo == "APPLY_FAILED"  # el ensayo se detiene sin escribir


def test_a29_el_permiso_en_minusculas_no_habilita_escribir(_aislado, monkeypatch):
    """NEGATIVO. El gate siempre exigió los nombres exactos. Una lectura que
    pliega mayúsculas no puede abrir la escritura: `s9k_allow_real_ingest=1`
    en `.env` o en el entorno no habilita nada y `aplicar()` no llega al gate."""
    from app.services import v3_apply

    (_aislado / ".env").write_text(
        f"{ALLOW.lower()}=1\n{WS.lower()}=ws-p1\n", encoding="utf-8")
    assert v3_apply.permiso_de_aplicar("ws-p1").causa == v3_apply.PERMISO_DESACTIVADO
    assert ALLOW not in v3_apply.entorno_del_gate()
    codigo, veredicto = _aplicar_hasta_el_gate(monkeypatch)
    assert codigo == "APPLY_NOT_ENABLED" and veredicto is None

    monkeypatch.setenv(ALLOW.lower(), "1")
    monkeypatch.setenv(WS.lower(), "ws-p1")
    assert v3_apply.permiso_de_aplicar("ws-p1").causa == v3_apply.PERMISO_DESACTIVADO


# ===========================================================================
# A16 / P8 · configuración efectiva, solo lectura, solo administración
# ===========================================================================

def test_a16_con_la_autenticacion_desactivada_la_configuracion_sigue_cerrada(real_app):
    """NEGATIVO. Sin autenticación no hay identidad que pueda ser
    administradora: el navegador va a la entrada y la API recibe 401. Nunca
    se sirve la pantalla."""
    from app.auth.config import get_auth_settings

    assert get_auth_settings().S9K_AUTH_ENABLED is False  # ancla del conftest
    anonimo, _ = _cliente(real_app)
    html = _html(anonimo, "/admin/configuracion")
    assert html.status_code == 302, html.status_code
    assert html.headers["location"].startswith("/login")
    api = anonimo.get("/admin/configuracion", headers={"accept": "application/json"})
    assert api.status_code == 401, api.status_code
    for r in (html, api):
        assert 'data-config="' not in r.text


def test_a16_la_configuracion_solo_la_ve_administracion(real_app, auth_on):
    """NEGATIVO y positivo: anónimo a la entrada, lector y revisor 403,
    administrador 200 con todos los bloques."""
    anonimo, _ = _cliente(real_app)
    assert _html(anonimo, "/admin/configuracion").status_code == 302
    for rol in ("viewer", "reviewer"):
        c, _ = _cliente(real_app, auth_on, f"p1_cfg_{rol}", rol)
        assert _html(c, "/admin/configuracion").status_code == 403, rol

    admin, _ = _cliente(real_app, auth_on, "p1_cfg_admin", "admin")
    r = _html(admin, "/admin/configuracion")
    assert r.status_code == 200, r.status_code
    for bloque in ("biblioteca", "grafo", "paneles", "aplicar", "estado"):
        assert f'data-config="{bloque}"' in r.text, bloque
    assert "<form" not in r.text.split('data-role="configuracion-efectiva"', 1)[1], (
        "la pantalla de configuración es de solo lectura")


def test_a16_la_configuracion_no_muestra_ningun_secreto(
    real_app, auth_on, monkeypatch, tmp_path
):
    """NEGATIVO. Ni la contraseña (directa o en fichero), ni su longitud, ni
    la ruta del fichero, ni una contraseña incrustada en la dirección."""
    from app.config import get_settings

    directorio = tmp_path / "secretos-marca-dir"
    directorio.mkdir()
    fichero = directorio / "clave-marca-fichero"
    fichero.write_text("contenido-marca-secreta-del-fichero", encoding="utf-8")
    monkeypatch.setenv("S9K_NEO4J_PASSWORD_FILE", str(fichero))
    monkeypatch.setenv("S9K_NEO4J_PASSWORD", "valor-marca-secreta-directa")
    monkeypatch.setenv("S9K_NEO4J_URI", "bolt://usuario-g:marca-en-la-uri@localhost:7687")
    get_settings.cache_clear()
    try:
        admin, _ = _cliente(real_app, auth_on, "p1_cfg_secretos", "admin")
        r = _html(admin, "/admin/configuracion")
        assert r.status_code == 200, r.status_code
        for prohibido in ("contenido-marca-secreta-del-fichero",
                          "valor-marca-secreta-directa", "marca-en-la-uri",
                          "secretos-marca-dir", "clave-marca-fichero",
                          str(len("contenido-marca-secreta-del-fichero")) + " caracteres",
                          "longitud"):
            assert prohibido not in r.text, f"la pantalla publica {prohibido!r}"
        assert "se lee del fichero declarado" in r.text
        assert "bolt://localhost:7687" in r.text

        # El fichero declarado NO existe: el producto usa en silencio la
        # escrita (`Settings.neo4j_password`), y la pantalla tiene que decirlo.
        monkeypatch.setenv("S9K_NEO4J_PASSWORD_FILE", str(directorio / "no-existe"))
        get_settings.cache_clear()
        r = _html(admin, "/admin/configuracion")
        assert ("el fichero declarado no existe; se está usando la contraseña "
                "escrita en la configuración") in r.text
        assert "valor-marca-secreta-directa" not in r.text

        monkeypatch.delenv("S9K_NEO4J_PASSWORD_FILE")
        get_settings.cache_clear()
        r = _html(admin, "/admin/configuracion")
        assert "escrita directamente en la configuración" in r.text
        assert "valor-marca-secreta-directa" not in r.text
    finally:
        get_settings.cache_clear()


def test_a16_direccion_mostrable_quita_credenciales_ruta_y_parametros():
    """La dirección del grafo la decide la autoridad única de URL del visor
    (`public_endpoint.direccion_mostrable`), no la pantalla: solo
    `esquema://máquina[:puerto]`, sin usuario, contraseña, ruta ni parámetros."""
    from app.public_endpoint import direccion_mostrable

    casos = {
        "bolt://usuario:clave-secreta@localhost:7687": "bolt://localhost:7687",
        "bolt://127.0.0.1:7687": "bolt://127.0.0.1:7687",
        "neo4j+s://Grafo.Example:7687/db?password=clave-secreta#f":
            "neo4j+s://grafo.example:7687",
        "bolt+ssc://u%40dominio:clave-secreta@db.example:7687":
            "bolt+ssc://db.example:7687",
        "bolt://u:clave@secreta@db.example": "bolt://db.example",
        "bolt://u:clave@[::1]:7687": "bolt://[::1]:7687",
        "neo4j://grafo.example": "neo4j://grafo.example",
    }
    for entrada, esperado in casos.items():
        obtenido = direccion_mostrable(entrada)
        assert obtenido == esperado, (entrada, obtenido)
        assert "secreta" not in obtenido and "clave" not in obtenido


def test_a16_direccion_mostrable_falla_cerrado_ante_lo_que_no_entiende():
    """NEGATIVO. Lo que no se interpreta con seguridad NO se devuelve
    recortado (podría llevar el secreto): se devuelve el marcador fijo."""
    from app.public_endpoint import DIRECCION_NO_MOSTRABLE, direccion_mostrable

    for entrada in (None, "", "   ", "usuario:clave-secreta@grafo:7687",
                    "neo4j://h1:7687,usuario:clave-secreta@h2:7687",
                    "bolt://usuario@clave/secreta@grafo:7687",
                    "bolt://usuario:clave-secreta@grafo:99999",
                    "bolt://usuario:clave-secreta@:7687",
                    "bolt://gra fo:7687", "bolt://grafoñ.example:7687",
                    "bolt://grafo.example:7687\nclave-secreta"):
        assert direccion_mostrable(entrada) == DIRECCION_NO_MOSTRABLE, entrada


def test_a16_dice_paneles_permiso_y_juego_en_lenguaje_de_producto(
    real_app, auth_on, monkeypatch
):
    """Lo que el operador viene a mirar: qué paneles están encendidos, si se
    puede añadir al conocimiento y para qué juego. Mismo valor que usa el
    producto: un panel apagado por configuración sale apagado."""
    from app.chassis import FEATURE_SLOTS, slot_flag_env

    _instalar_plantilla(monkeypatch)
    fuentes = next(s for s in FEATURE_SLOTS if s.key == "F")
    monkeypatch.setenv(slot_flag_env(fuentes), "false")
    monkeypatch.setenv(ALLOW, "1")
    monkeypatch.setenv(WS, "ws-p1")

    admin, _ = _cliente(real_app, auth_on, "p1_cfg_paneles", "admin")
    r = _html(admin, "/admin/configuracion")
    assert r.status_code == 200, r.status_code
    tabla = re.search(r'<table[^>]*data-config="paneles".*?</table>', r.text, re.S)
    assert tabla, "no hay tabla de paneles"
    filas = dict(
        (que.strip(), valor.strip())
        for que, valor in re.findall(
            r"<tr[^>]*>\s*<td>(.*?)</td>\s*<td>\s*<strong>(.*?)</strong>",
            tabla.group(0), re.S)
    )
    assert filas.get("Operaciones") == "encendido", filas
    assert filas.get("Revisión") == "encendido", filas
    assert "Review" not in filas, "el panel sale con su nombre interno"
    assert filas.get("Fuentes") == "apagado", filas
    assert filas.get("Resultado y procedencia") == "encendido", filas
    aplicar = re.search(r'<section[^>]*data-config="aplicar".*?</section>', r.text, re.S)
    assert aplicar and 'data-permiso-causa="habilitado"' in aplicar.group(0)
    assert "habilitado para el juego «ws-p1»" in aplicar.group(0)

    monkeypatch.delenv(ALLOW)
    r = _html(admin, "/admin/configuracion")
    aplicar = re.search(r'<section[^>]*data-config="aplicar".*?</section>', r.text, re.S)
    assert 'data-permiso-causa="desactivado"' in aplicar.group(0)
    assert "reiniciar el servicio" in aplicar.group(0)


def test_a16_enlazada_desde_el_menu_de_administracion(real_app, auth_on):
    """El menú del administrador la enlaza y la portada de administración
    también; el menú de un revisor no."""
    from app.chassis import nav_for

    admin, admin_user = _cliente(real_app, auth_on, "p1_cfg_menu", "admin")
    menu = {i["route_name"]: i["url"] for i in nav_for(real_app, admin_user)}
    assert menu.get("admin_config") == "/admin/configuracion", menu
    r = _html(admin, "/admin/users")
    assert r.status_code == 200
    assert 'href="/admin/configuracion"' in r.text

    _, revisor_user = _cliente(real_app, auth_on, "p1_cfg_menu_rev", "reviewer")
    assert "admin_config" not in {i["route_name"] for i in nav_for(real_app, revisor_user)}


def _fila_de(html: str, que: str):
    """(valor, ajuste) de la fila `que` de la pantalla de configuración."""
    m = re.search(r"<td>" + re.escape(que) + r"</td>\s*<td>\s*<strong>(.*?)</strong>"
                  r".*?</td>\s*<td>(?:<code>(.*?)</code>|[^<]*)</td>", html, re.S)
    assert m, f"no hay fila {que!r}"
    return m.group(1).strip(), m.group(2)


def test_a16_las_copias_salen_de_la_regla_del_control_de_salud(
    real_app, auth_on, monkeypatch, tmp_path
):
    """La raíz de copias es la que usa el control de salud
    (`runner.raiz_de_copias`): `S9K_BACKUP_ROOT` antes que el nombre antiguo
    `S9K_BACKUP_DIR`, y la columna nombra la variable que DE VERDAD la dio."""
    from app.health import runner

    nueva, antigua = str(tmp_path / "copias-nuevas"), str(tmp_path / "copias-antiguas")
    monkeypatch.setenv("S9K_BACKUP_ROOT", nueva)
    monkeypatch.setenv("S9K_BACKUP_DIR", antigua)
    assert runner.build_default_config()["backups"]["backup_root"] == nueva
    admin, _ = _cliente(real_app, auth_on, "p1_cfg_copias", "admin")
    assert _fila_de(_html(admin, "/admin/configuracion").text,
                    "Copias de seguridad") == (nueva, "S9K_BACKUP_ROOT")

    monkeypatch.delenv("S9K_BACKUP_ROOT")
    assert runner.build_default_config()["backups"]["backup_root"] == antigua
    assert _fila_de(_html(admin, "/admin/configuracion").text,
                    "Copias de seguridad") == (antigua, "S9K_BACKUP_DIR")


def test_a16_un_fallo_de_lectura_se_dice_sin_nombres_de_excepcion(
    real_app, auth_on, monkeypatch
):
    """NEGATIVO. Un dato que no se puede leer se dice en lenguaje de producto;
    ni el nombre de la excepción ni su mensaje llegan a la pantalla."""
    from app.configuracion_efectiva import NO_SE_PUEDE_LEER
    from app.health import runner

    def rota(env=None):
        raise KeyError("marca-del-mensaje-interno")

    # Se rompe un lector que SOLO consultan esta pantalla y el control de
    # salud. Romper uno compartido con la autorización (p. ej.
    # `sources_catalog.raiz_de_bovedas`, que lee `autoridad_workspace`)
    # tumbaría la petición antes de llegar aquí y no mediría la pantalla.
    monkeypatch.setattr(runner, "raiz_de_copias", rota)
    admin, _ = _cliente(real_app, auth_on, "p1_cfg_fallo", "admin")
    r = _html(admin, "/admin/configuracion")
    assert r.status_code == 200, r.status_code
    assert _fila_de(r.text, "Copias de seguridad")[0] == NO_SE_PUEDE_LEER
    assert "KeyError" not in r.text and "marca-del-mensaje-interno" not in r.text


def test_a16_una_cadena_vacia_es_sin_declarar_y_solo_espacios_se_dice(
    real_app, auth_on, monkeypatch
):
    """Vacía y solo espacios NO son lo mismo para el producto, y la pantalla
    no los confunde: la cadena vacía se dice «sin declarar»; un valor de solo
    espacios se enseña tal cual, marcado. Nunca ««» (solo espacios)»."""
    from app.config import get_settings
    from app.configuracion_efectiva import _texto

    assert _texto("") == "sin declarar"
    assert _texto(None) == "sin declarar"
    assert _texto("   ") == "«   » (solo espacios)"
    assert _texto("neo4j") == "neo4j"

    monkeypatch.setenv("S9K_NEO4J_USER", "")
    get_settings.cache_clear()
    try:
        admin, _ = _cliente(real_app, auth_on, "p1_cfg_vacia", "admin")
        r = _html(admin, "/admin/configuracion")
        assert r.status_code == 200, r.status_code
        assert _fila_de(r.text, "Usuario del grafo")[0] == "sin declarar"
        assert "«» (solo espacios)" not in r.text
    finally:
        get_settings.cache_clear()
