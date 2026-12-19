"""CORTE 1 — la existencia de una partida es el par `(workspace, partida_id)`.

El defecto medido: `/admin/partidas` aceptaba los tres campos de ámbito como
texto libre. Conceder `workspace=juego:inventado-no-existe` devolvía 302 y una
fila viva en «Asignaciones existentes». Y no era cosmético: `partida_exists`
hacía `SELECT 1 FROM partida_access WHERE partida_id = ?` SIN filtrar por
workspace, de modo que esa concesión fantasma convertía su `partida_id` en
«partida existente» para todo el despliegue, EL WORKSPACE REAL INCLUIDO.

Sus dos lectores son `routers/partida.py` (activar partida) y
`authz/dependencies.py` (re-verificación por petición del acceso de un admin).
El remate: el docstring de `partida_exists` declaraba existir «para que un admin
no pueda activar una partida inventada por error tipográfico», y el formulario
de texto libre desarmaba esa única guarda antierratas.

Estas pruebas recorren la matriz caso a caso, sobre los TRES consumidores.
"""
from __future__ import annotations

import os
import re

import pytest

from boveda_seis_a import crear_boveda_minima

WS = "juego:real"
WS_AJENO = "juego:otro"
WS_FANTASMA = "juego:inventado-no-existe"
PARTIDA = "partida:mesa1"
PARTIDA_FANTASMA = "partida:tampoco-existe"


@pytest.fixture
def entorno(tmp_path):
    from app.auth.config import get_auth_settings
    from app.config import get_settings

    os.environ["S9K_AUTH_ENABLED"] = "true"
    os.environ["S9K_AUTH_DB_PATH"] = str(tmp_path / "auth.db")
    os.environ["S9K_DEFAULT_WORKSPACE"] = WS
    os.environ["S9K_CSRF_SECRET"] = "clave-csrf-larga-y-aleatoria-de-test-1234567890"
    # CORTE 6A: `PARTIDA` en `WS` tiene que ser DESCUBRIBLE de verdad en la
    # bóveda, o `/admin/partidas/grant` la rechaza -- esa es la propiedad que
    # este corte cierra. Sin perfil de bóveda, `workspace_canonico()` cae al
    # entorno (`S9K_DEFAULT_WORKSPACE`), así que el workspace del perfil debe
    # ser el MISMO `WS` para que la autoridad no diverja.
    boveda = crear_boveda_minima(tmp_path / "bovedas", WS, PARTIDA)
    os.environ["S9K_VAULT_ROOT"] = str(boveda)
    os.environ["S9K_VAULT_REQUIRE_MOUNT"] = "0"
    get_auth_settings.cache_clear()
    get_settings.cache_clear()

    from app.auth import db as auth_db

    db_path = tmp_path / "auth.db"
    auth_db.ensure_migrated(db_path)
    from app.main import app

    yield db_path, auth_db, app

    for k in ("S9K_AUTH_ENABLED", "S9K_AUTH_DB_PATH", "S9K_DEFAULT_WORKSPACE",
              "S9K_CSRF_SECRET", "S9K_VAULT_ROOT", "S9K_VAULT_REQUIRE_MOUNT"):
        os.environ.pop(k, None)
    get_auth_settings.cache_clear()
    get_settings.cache_clear()


def _usuarios(auth_db, db_path):
    from app.auth.passwords import hash_password
    from app.auth.sessions import create_session

    with auth_db.get_conn(db_path) as conn:
        admin = auth_db.create_user(
            conn, username="gm", display_name="GM",
            password_hash=hash_password("TestPass_1234567890!"), role="admin",
        )
        jugadora = auth_db.create_user(
            conn, username="ana", display_name="Ana",
            password_hash=hash_password("TestPass_1234567890!"), role="viewer",
        )
        tok_admin, _ = create_session(conn, admin)
    return admin, jugadora, tok_admin


def _cliente(app, token):
    from fastapi.testclient import TestClient

    c = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
    c.cookies.set("s9k_session", token)
    return c


def _csrf(cliente):
    r = cliente.get("/admin/partidas")
    assert r.status_code == 200, r.status_code
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', r.text)
    assert m, "el formulario no trae csrf_token"
    return m.group(1), r.text


def _conceder(cliente, user_id, workspace, partida_id):
    tok, _ = _csrf(cliente)
    return cliente.post("/admin/partidas/grant", data={
        "user_id": user_id, "workspace": workspace, "partida_id": partida_id,
        "csrf_token": tok, "max_visible_session": "5", "character_id": "pc:ana",
    })


#: Ruta canónica del formulario de CONCEDER ACCESO. Es la misma que usa
#: `_conceder`: el testigo y el cliente miran la MISMA estructura.
RUTA_GRANT = "/admin/partidas/grant"
#: Nombre del campo que ese formulario envía como partida.
CAMPO_GRANT_PARTIDA = "partida_id"


def oferta_del_grant(html: str) -> str:
    """Devuelve SOLO el interior del `<select name="partida_id">` que vive
    DENTRO del formulario de «Conceder acceso».

    D1 (revisión independiente de PR #259): el Corte 6B-2(b) añadió un
    SEGUNDO `<select>` sobre la misma enumeración (`partidas_descubribles`,
    el selector «qué partida nombrar», con DOCE espacios de indentación,
    ANTES en el fichero que el bucle del grant de OCHO espacios), y este
    testigo miraba la página ENTERA. El defecto medido no era que "la otra
    sección producía la misma evidencia": el mutador de calibración usaba
    `str.replace(texto, ..., 1)` anclado a los OCHO espacios, y esa cadena es
    SUBCADENA literal de la línea de DOCE espacios del selector nuevo -- así
    que `replace` mutaba el selector nuevo (que aparece antes) y dejaba el
    `<select>` del grant intacto. Con este testigo YA acotado a la sección
    del grant, esa mutación vieja sigue en verde (PYTEST_RC=0, medido): la
    pantalla ofrece las partidas que la bóveda declara, y sólo ésas, PARA
    CONCEDER -- pero acotar el testigo por sí solo NO basta para exigirlo.
    Lo que cierra el agujero es el mutador ESTRUCTURAL del arnés de
    calibración (localiza por la ruta canónica `/admin/partidas/grant`, no
    por texto ni posición); este `oferta_del_grant` usa la misma localización
    para que el testigo y el mutador miren exactamente la misma estructura.

    Localiza por ESTRUCTURA (formulario de la ruta canónica de grant + campo
    `partida_id`), no por indentación ni por posición en el fichero: mover el
    bloque, reindentarlo o añadir otra vista de la misma enumeración no
    cambia qué se está mirando.
    """
    m = re.search(
        r'<form\b[^>]*\baction="' + re.escape(RUTA_GRANT) + r'"[^>]*>', html
    )
    assert m is not None, (
        "la pantalla ya no tiene el formulario de conceder acceso a la ruta "
        f"canónica {RUTA_GRANT}"
    )
    fin_form = html.find("</form>", m.end())
    assert fin_form != -1, "el formulario de conceder acceso no se cierra"
    dentro = html[m.end():fin_form]

    for s in re.finditer(r'<select\b[^>]*>', dentro):
        if re.search(r'\bname="' + CAMPO_GRANT_PARTIDA + r'"', s.group(0)):
            fin_sel = dentro.find("</select>", s.end())
            assert fin_sel != -1, "el desplegable de partida del grant no se cierra"
            return dentro[s.end():fin_sel]
    raise AssertionError(
        "el formulario de conceder acceso ya no ofrece ningún desplegable "
        f'name="{CAMPO_GRANT_PARTIDA}": no hay ninguna partida que elegir'
    )


def _sembrar_fantasma(auth_db, db_path, user_id, workspace, partida_id):
    """La concesión fantasma, escrita DIRECTAMENTE en la tabla.

    Salta el panel a propósito: el negativo sensible tiene que demostrar que el
    agujero está cerrado POR DEBAJO, no sólo que el formulario ya no lo fabrica.
    Es exactamente la fila que el panel de texto libre producía.
    """
    with auth_db.get_conn(db_path) as conn:
        auth_db.grant_partida_access(
            conn, user_id, workspace, partida_id, granted_by="fantasma",
            max_visible_session=5, character_id=None,
        )


# ---------------------------------------------------------------------------
# LA UNIDAD DE CONTROL, en la función que la decide
# ---------------------------------------------------------------------------

def test_workspace_A_partida_X_existente_VALIDA_en_A(entorno):
    db_path, auth_db, app = entorno
    _, jugadora, _ = _usuarios(auth_db, db_path)
    _sembrar_fantasma(auth_db, db_path, jugadora.id, WS, PARTIDA)

    from app.authz import existencia

    with auth_db.get_conn(db_path) as conn:
        assert existencia.partida_existe(conn, WS, PARTIDA) is True


def test_EL_CRUCE_workspace_B_partida_X_inexistente_NO_valida_en_B(entorno):
    """El caso que hoy pasa: X concedida en A hacía «existir» X en B."""
    db_path, auth_db, app = entorno
    _, jugadora, _ = _usuarios(auth_db, db_path)
    _sembrar_fantasma(auth_db, db_path, jugadora.id, WS_AJENO, PARTIDA)

    from app.authz import existencia

    with auth_db.get_conn(db_path) as conn:
        assert existencia.partida_existe(conn, WS, PARTIDA) is False, (
            "una concesión en otro workspace sigue tiñendo de existente ese "
            "partida_id en el workspace canónico: el cruce no está cerrado"
        )


def test_un_workspace_inventado_no_contiene_partidas_ni_las_suyas(entorno):
    db_path, auth_db, app = entorno
    _, jugadora, _ = _usuarios(auth_db, db_path)
    _sembrar_fantasma(auth_db, db_path, jugadora.id, WS_FANTASMA, PARTIDA)

    from app.authz import existencia

    with auth_db.get_conn(db_path) as conn:
        assert existencia.partida_existe(conn, WS_FANTASMA, PARTIDA) is False, (
            "un workspace inventado se comporta como un ámbito real: contiene "
            "las partidas que se le concedan"
        )


# ---------------------------------------------------------------------------
# CONSUMIDOR 1 — conceder
# ---------------------------------------------------------------------------

def test_conceder_con_workspace_inventado_NO_crea_existencia(entorno):
    db_path, auth_db, app = entorno
    _, jugadora, tok = _usuarios(auth_db, db_path)
    c = _cliente(app, tok)

    r = _conceder(c, jugadora.id, WS_FANTASMA, PARTIDA_FANTASMA)
    assert r.status_code == 400, (
        f"el panel devolvió {r.status_code}: la concesión en un workspace "
        f"inventado se guardó igual que antes"
    )
    with auth_db.get_conn(db_path) as conn:
        assert auth_db.list_partida_access(conn) == [], (
            "quedó una fila viva en «Asignaciones existentes», con fecha y "
            "botón de revocar, para un workspace que no existe"
        )


def test_conceder_a_un_workspace_que_no_es_juego_del_despliegue_sigue_rechazado(
    entorno, monkeypatch
):
    """RONDA 2 DE REVISIÓN sobre PR #253 (Corte 6A), H1: aísla la guarda del
    WORKSPACE de la guarda de `partida_id` que añadió el Corte 6A.

    Un `partida_id` puramente INVENTADO ya no sirve para calibrar «el panel
    deja de validar el workspace»: desde el Corte 6A,
    `partidas_descubiertas_en_boveda` también lo rechaza, así que esa mutación
    queda ENSOMBRECIDA por la guarda nueva y el testigo ya no la ve.

    M-1 (varios juegos). La versión anterior de este testigo usaba un segundo
    juego REAL de la bóveda como «workspace real pero no canónico». Desde M-1
    ese segundo juego ES un juego del despliegue y conceder en él es lo
    correcto (`test_conceder_en_un_segundo_juego_del_despliegue_funciona`).
    En modo bóveda la enumeración de partidas y la de juegos leen los mismos
    perfiles, así que no queda un caso de bóveda real donde la guarda de
    workspace sea la única que para el ataque. Para seguir aislándola se hace
    que la enumeración de partidas ADMITA la partida en un workspace que no es
    juego del despliegue: si la guarda de workspace desaparece, el grant pasa.
    """
    db_path, auth_db, app = entorno
    _, jugadora, tok = _usuarios(auth_db, db_path)
    c = _cliente(app, tok)

    from app import sources_catalog
    from app.authz import existencia

    assert not existencia.es_juego_del_despliegue(WS_FANTASMA)
    monkeypatch.setattr(
        sources_catalog, "partidas_descubiertas_en_boveda",
        lambda workspace, env=None: [PARTIDA_FANTASMA],
    )

    r = _conceder(c, jugadora.id, WS_FANTASMA, PARTIDA_FANTASMA)
    assert r.status_code == 400, (
        f"se concedió acceso a un workspace que NO es un juego del despliegue: "
        f"{r.status_code}. La guarda de `workspace` es la que tiene que "
        "pararlo -- la de `partida_id` no basta, porque aquí la enumeración "
        "SÍ la admite"
    )
    with auth_db.get_conn(db_path) as conn:
        assert auth_db.list_partida_access(conn) == []


def test_conceder_en_un_segundo_juego_del_despliegue_funciona(entorno):
    """M-1: con DOS juegos en la bóveda los dos son del despliegue, y conceder
    una partida del segundo funciona (antes de M-1, con dos perfiles, todo el
    producto fallaba cerrado). Conceder la partida da también acceso a su
    juego, por escrito, y el juego que ya tenía se conserva por escrito."""
    db_path, auth_db, app = entorno
    _, jugadora, tok = _usuarios(auth_db, db_path)
    c = _cliente(app, tok)

    from boveda_seis_a import crear_boveda_minima

    raiz = _Path_temporal("s9k-m1-dos-juegos-")
    WS2 = "juego:segundo-real"
    PARTIDA2 = "partida:segunda-real"
    crear_boveda_minima(raiz, WS, PARTIDA, carpeta_juego="primero")
    crear_boveda_minima(raiz, WS2, PARTIDA2, carpeta_juego="segundo")

    viejo_raiz = os.environ.get("S9K_VAULT_ROOT")
    os.environ["S9K_VAULT_ROOT"] = str(raiz)
    try:
        from app.authz import existencia
        assert existencia.juegos_del_despliegue() == tuple(sorted((WS, WS2)))
        r = _conceder(c, jugadora.id, WS2, PARTIDA2)
        assert r.status_code == 302, r.text[:300]
        with auth_db.get_conn(db_path) as conn:
            assert existencia.partida_existe(conn, WS2, PARTIDA2) is True
            assert existencia.partida_existe(conn, WS, PARTIDA2) is False
            juegos = {f.workspace: f.enabled
                      for f in auth_db.list_workspace_access(conn, user_id=jugadora.id)}
        # WS2, por la partida concedida; WS, porque la jugadora ya trabajaba
        # con el juego de la instalación cuando pasó a haber dos: su acceso
        # se deja ESCRITO (acceso heredado, M-2) en vez de perderse.
        assert juegos == {WS: True, WS2: True}
    finally:
        if viejo_raiz is None:
            os.environ.pop("S9K_VAULT_ROOT", None)
        else:
            os.environ["S9K_VAULT_ROOT"] = viejo_raiz


def _Path_temporal(prefijo):
    import tempfile
    from pathlib import Path as _Path

    return _Path(tempfile.mkdtemp(prefix=prefijo))


def test_conceder_en_el_workspace_canonico_sigue_funcionando(entorno):
    """Control positivo: la guarda no cierra el caso legítimo."""
    db_path, auth_db, app = entorno
    _, jugadora, tok = _usuarios(auth_db, db_path)
    c = _cliente(app, tok)

    r = _conceder(c, jugadora.id, WS, PARTIDA)
    assert r.status_code == 302, r.text[:400]
    from app.authz import existencia

    with auth_db.get_conn(db_path) as conn:
        assert existencia.partida_existe(conn, WS, PARTIDA) is True


# ---------------------------------------------------------------------------
# CONSUMIDOR 2 — activar
# ---------------------------------------------------------------------------

def test_activar_X_en_workspace_incorrecto_es_RECHAZADO(entorno):
    """La concesión vive en otro workspace; el admin activa en el canónico."""
    db_path, auth_db, app = entorno
    _, jugadora, tok = _usuarios(auth_db, db_path)
    _sembrar_fantasma(auth_db, db_path, jugadora.id, WS_AJENO, PARTIDA)
    c = _cliente(app, tok)
    tok_csrf, _ = _csrf(c)

    r = c.post("/partida/select", data={"partida_id": PARTIDA, "next": "/",
                                        "csrf_token": tok_csrf})
    assert r.status_code == 400, (
        f"el admin activó {PARTIDA}, que sólo existe en {WS_AJENO}: "
        f"status {r.status_code}"
    )


def test_activar_una_partida_fantasma_es_RECHAZADO(entorno):
    db_path, auth_db, app = entorno
    _, _, tok = _usuarios(auth_db, db_path)
    c = _cliente(app, tok)
    tok_csrf, _ = _csrf(c)

    r = c.post("/partida/select", data={"partida_id": PARTIDA_FANTASMA,
                                        "next": "/", "csrf_token": tok_csrf})
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# CONSUMIDOR 3 — re-verificación por petición
# ---------------------------------------------------------------------------

def test_reverificar_una_concesion_CRUZADA_es_RECHAZADO(entorno):
    """`_still_has_access` admitía cualquier partida de la tabla para un admin.

    Se fija la partida activa a mano en la sesión (como si se hubiera activado
    antes del arreglo) y se comprueba que la re-verificación de la SIGUIENTE
    petición la degrada a capa juego.
    """
    db_path, auth_db, app = entorno
    admin, jugadora, tok = _usuarios(auth_db, db_path)
    _sembrar_fantasma(auth_db, db_path, jugadora.id, WS_AJENO, PARTIDA)

    with auth_db.get_conn(db_path) as conn:
        sid = conn.execute(
            "SELECT id FROM sessions ORDER BY id DESC LIMIT 1"
        ).fetchone()["id"]
        auth_db.set_session_active_partida(conn, sid, PARTIDA)
        assert auth_db.get_session_by_id(conn, sid).active_partida == PARTIDA

    c = _cliente(app, tok)
    # Una peticion que SI construye el ViewerContext: ahi vive la
    # re-verificacion. `GET /` no depende de `get_visibility_context`.
    r = c.get("/api/entities?limit=1", headers={"accept": "application/json"})
    assert r.status_code == 200, r.text[:300]

    with auth_db.get_conn(db_path) as conn:
        activa = auth_db.get_session_by_id(conn, sid).active_partida
    assert activa is None, (
        f"la re-verificación aceptó una partida de {WS_AJENO} como válida en "
        f"{WS} y dejó {activa!r} activa"
    )


# ---------------------------------------------------------------------------
# EL NEGATIVO SENSIBLE
# ---------------------------------------------------------------------------

def test_la_concesion_FANTASMA_no_altera_la_existencia_de_ninguna_canonica(entorno):
    """El testigo del corte.

    Se crea deliberadamente la concesión fantasma que hoy hace pasar la guarda
    —`juego:inventado-no-existe` / `partida:tampoco-existe`— y se comprueba que,
    después del arreglo, NO cambia la existencia de nada canónico: ni inventa la
    partida en el workspace real, ni afecta a la partida real que sí existe.
    """
    db_path, auth_db, app = entorno
    _, jugadora, tok = _usuarios(auth_db, db_path)
    from app.authz import existencia

    # Estado canónico de partida: una real, una inexistente.
    _sembrar_fantasma(auth_db, db_path, jugadora.id, WS, PARTIDA)
    with auth_db.get_conn(db_path) as conn:
        antes = {
            (WS, PARTIDA): existencia.partida_existe(conn, WS, PARTIDA),
            (WS, PARTIDA_FANTASMA): existencia.partida_existe(conn, WS, PARTIDA_FANTASMA),
        }
    assert antes == {(WS, PARTIDA): True, (WS, PARTIDA_FANTASMA): False}

    # La concesión fantasma, escrita por debajo del panel.
    _sembrar_fantasma(auth_db, db_path, jugadora.id, WS_FANTASMA, PARTIDA_FANTASMA)

    with auth_db.get_conn(db_path) as conn:
        despues = {
            (WS, PARTIDA): existencia.partida_existe(conn, WS, PARTIDA),
            (WS, PARTIDA_FANTASMA): existencia.partida_existe(conn, WS, PARTIDA_FANTASMA),
        }
    assert despues == antes, (
        f"la concesión fantasma alteró la existencia canónica: {antes} -> {despues}"
    )

    # Y tampoco es activable por el admin.
    c = _cliente(app, tok)
    tok_csrf, _ = _csrf(c)
    r = c.post("/partida/select", data={"partida_id": PARTIDA_FANTASMA,
                                        "next": "/", "csrf_token": tok_csrf})
    assert r.status_code == 400, (
        "la concesión fantasma sigue haciendo activable una partida inventada"
    )


# ---------------------------------------------------------------------------
# UN SOLO SITIO QUE DECIDE
# ---------------------------------------------------------------------------

def test_los_tres_consumidores_entran_por_app_authz_existencia():
    """Garantía estructural, por AST y no por grep de texto.

    Si mañana un cuarto sitio vuelve a preguntar «¿existe esta partida?» por su
    cuenta llamando a `auth_db.partida_exists`, esta prueba se pone roja. El
    techo declarado: ve llamadas escritas como `<algo>.partida_exists(...)` o
    `partida_exists(...)`; NO vería un `getattr(auth_db, "partida_" + "exists")`
    ni una importación renombrada con `as`.
    """
    import ast
    import pathlib

    raiz = pathlib.Path(__file__).resolve().parent.parent / "app"
    permitidos = {"auth/db.py", "authz/existencia.py"}
    culpables = []
    for fichero in raiz.rglob("*.py"):
        rel = fichero.relative_to(raiz).as_posix()
        if rel in permitidos:
            continue
        arbol = ast.parse(fichero.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.Call):
                continue
            f = nodo.func
            nombre = f.attr if isinstance(f, ast.Attribute) else (
                f.id if isinstance(f, ast.Name) else None)
            if nombre == "partida_exists":
                culpables.append(f"{rel}:{nodo.lineno}")

    assert culpables == [], (
        "hay consumidores que preguntan por la existencia de una partida sin "
        f"pasar por app.authz.existencia: {culpables}"
    )


def test_partida_exists_exige_el_workspace_y_no_lo_hace_opcional():
    """La firma es la barrera: un llamante viejo tiene que ROMPER, no colar.

    Si `workspace` fuese opcional o fuese el segundo parámetro, el código
    anterior seguiría compilando y devolvería `False` en silencio —un
    fail-closed mudo indistinguible de la guarda funcionando.
    """
    import inspect

    from app.auth.db import partida_exists

    params = list(inspect.signature(partida_exists).parameters.values())
    nombres = [p.name for p in params]
    assert nombres == ["conn", "workspace", "partida_id"], nombres
    assert all(p.default is inspect.Parameter.empty for p in params), (
        "algún parámetro de ámbito tiene default: un llamante puede omitirlo"
    )


# ---------------------------------------------------------------------------
# LA PANTALLA — la garantía es visible, así que el testigo la PIDE
# ---------------------------------------------------------------------------

def test_el_formulario_ya_no_pide_el_workspace_de_memoria(entorno):
    db_path, auth_db, app = entorno
    _, _, tok = _usuarios(auth_db, db_path)
    c = _cliente(app, tok)
    _, html = _csrf(c)

    m = re.search(r'<input[^>]*\bid="workspace"[^>]*>', html)
    assert m, "el campo workspace desapareció de la pantalla"
    campo = m.group(0)
    assert "readonly" in campo, f"el workspace sigue siendo texto libre: {campo}"
    assert f'value="{WS}"' in campo, (
        f"el campo no muestra el workspace canónico {WS}: {campo}"
    )


def test_la_pantalla_ofrece_las_partidas_de_la_boveda_real_no_un_eco_de_concesiones(entorno):
    """CORTE 6A: la lista ya NO sale de `partida_access` (eco de concesiones,
    y por tanto circular: para conceder la primera había que teclearla). Sale
    de la bóveda real. Una fila fantasma sembrada directamente en la tabla, SIN
    pasar por el árbol, no debe aparecer -- lo contrario del contrato viejo.
    """
    db_path, auth_db, app = entorno
    _, jugadora, tok = _usuarios(auth_db, db_path)
    # Fantasma: una concesión existente que NO corresponde a nada en el árbol,
    # en el workspace canónico Y en otro. Ninguna de las dos debe colarse.
    _sembrar_fantasma(auth_db, db_path, jugadora.id, WS, "partida:solo-en-la-tabla")
    _sembrar_fantasma(auth_db, db_path, jugadora.id, WS_AJENO, "partida:ajena")
    c = _cliente(app, tok)
    _, html = _csrf(c)
    # D1: la evidencia se pide DENTRO del formulario de conceder, no en
    # cualquier parte de la página. Otra sección que enumere lo mismo no
    # puede suplir la oferta del grant.
    oferta = oferta_del_grant(html)

    assert f'<option value="{PARTIDA}">' in oferta, (
        "la pantalla no ofrece la partida que SÍ existe en la bóveda de este "
        "workspace"
    )
    assert '<option value="partida:solo-en-la-tabla">' not in oferta, (
        "la pantalla ofrece una partida que sólo existe como fila de "
        "`partida_access`, no en el árbol: eso es el eco circular que este "
        "corte cierra"
    )
    assert '<option value="partida:ajena">' not in oferta, (
        "la pantalla ofrece una partida que sólo existe como fila de "
        "`partida_access` de OTRO workspace, no en el árbol de éste"
    )
    assert "recorrido del árbol" in html and "eco de" in html and "concesiones" in html, (
        "la pantalla ya no dice de dónde sale la lista, o volvió a fingir "
        "que es la misma lectura de siempre"
    )
