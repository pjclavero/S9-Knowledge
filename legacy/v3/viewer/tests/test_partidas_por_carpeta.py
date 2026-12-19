# -*- coding: utf-8 -*-
"""UNA PARTIDA ES SU CARPETA, aunque esté vacía (`docs/89` §2-§3).

QUÉ DEFIENDE
------------
Hasta ahora una partida solo existía si tenía ALGÚN fichero clasificable
dentro: `sources_catalog.partidas_descubiertas_en_boveda` las derivaba de las
fuentes. Una partida recién creada en la bóveda (`<juego>/partidas/<p>/`, sin
material todavía) no salía en el desplegable de `/admin/partidas`, no se
podía conceder (el servidor rechaza lo que la enumeración no conoce) y, por
tanto, nadie la podía elegir en el selector de partida. La pantalla de juegos
tampoco la enseñaba.

  1. `boveda_juegos.partidas_de_juego`: las carpetas de `partidas/`, vacías
     incluidas; ni `_x`, ni `.x`, ni enlaces, ni ficheros.
  2. El catálogo (`partidas_descubiertas_en_boveda`) las reconoce, sin cruzar
     de juego y sin elegir carpeta si dos declaran el mismo juego (N-4).
  3. El admin la ve y la CONCEDE (302), y la jugadora la puede elegir.
  4. La pantalla de juegos lista las partidas de cada juego.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from boveda_seis_a import crear_boveda_minima

WS = "juego:partidas-carpeta"
WS_OTRO = "juego:otro"
VACIA = "mesa-vacia"
CON_MATERIAL = "mesa-con-material"
PASSWORD = "TestPass_1234567890!"


def _env(raiz: Path) -> dict:
    return {"S9K_VAULT_ROOT": str(raiz), "S9K_VAULT_REQUIRE_MOUNT": "0"}


def _boveda(raiz: Path) -> Path:
    """Juego con una partida con material, otra VACÍA y ruido que no es partida."""
    crear_boveda_minima(raiz, WS, CON_MATERIAL, carpeta_juego="juego-a")
    partidas = raiz / "juego-a" / "partidas"
    (partidas / VACIA).mkdir()
    (partidas / "_plantilla-partida").mkdir()
    (partidas / ".oculta").mkdir()
    (partidas / "suelto.md").write_text("no es una partida\n", encoding="utf-8")
    os.symlink(partidas / VACIA, partidas / "enlace", target_is_directory=True)
    # Otro juego con su propia partida vacía: no se cruza.
    crear_boveda_minima(raiz, WS_OTRO, "mesa-ajena", carpeta_juego="juego-b")
    (raiz / "juego-b" / "partidas" / "ajena-vacia").mkdir()
    return raiz


# ===========================================================================
# 1. La regla
# ===========================================================================

def test_partidas_de_juego_cuenta_las_carpetas_vacias_y_nada_mas(tmp_path):
    from app import boveda_juegos

    raiz = _boveda(tmp_path / "bovedas")
    assert boveda_juegos.partidas_de_juego(raiz / "juego-a") == [CON_MATERIAL, VACIA], (
        "PARTIDA VACIA INVISIBLE: %s" % boveda_juegos.partidas_de_juego(raiz / "juego-a"))


def test_sin_carpeta_de_partidas_no_hay_partidas(tmp_path):
    from app import boveda_juegos

    juego = tmp_path / "juego"
    juego.mkdir()
    assert boveda_juegos.partidas_de_juego(juego) == []
    (juego / "partidas").write_text("un fichero, no una carpeta", encoding="utf-8")
    assert boveda_juegos.partidas_de_juego(juego) == []


# ===========================================================================
# 2. El catálogo
# ===========================================================================

def test_el_catalogo_reconoce_la_partida_vacia_sin_cruzar_de_juego(tmp_path):
    from app import sources_catalog

    raiz = _boveda(tmp_path / "bovedas")
    vistas = sources_catalog.partidas_descubiertas_en_boveda(WS, _env(raiz))
    assert vistas == [CON_MATERIAL, VACIA], (
        "PARTIDA VACIA INVISIBLE: el catalogo solo ve partidas con material (%s)" % vistas)
    assert sources_catalog.partidas_descubiertas_en_boveda(WS_OTRO, _env(raiz)) == [
        "ajena-vacia", "mesa-ajena"]


def test_si_dos_carpetas_declaran_el_juego_no_se_elige_ninguna(tmp_path):
    from app import sources_catalog

    raiz = tmp_path / "bovedas"
    raiz.mkdir()
    for carpeta in ("juego-a", "juego-a-copia"):
        (raiz / carpeta / "partidas" / VACIA).mkdir(parents=True)
        (raiz / carpeta / "perfil-operador.json").write_text(
            json.dumps({"workspace": WS}), encoding="utf-8")
    assert sources_catalog.partidas_descubiertas_en_boveda(WS, _env(raiz)) == []


# ===========================================================================
# 3. Conceder y elegir una partida vacía
# ===========================================================================

@pytest.fixture
def entorno(tmp_path, monkeypatch):
    from app.auth import db as auth_db
    from app.auth.config import get_auth_settings
    from app.config import get_settings

    raiz = _boveda(tmp_path / "bovedas")
    db_path = tmp_path / "auth.db"
    for clave, valor in {
        "S9K_AUTH_ENABLED": "true",
        "S9K_AUTH_DB_PATH": str(db_path),
        "S9K_DEFAULT_WORKSPACE": WS,
        "S9K_CSRF_SECRET": "clave-csrf-larga-y-aleatoria-de-test-1234567890",
        "S9K_VAULT_ROOT": str(raiz),
        "S9K_VAULT_REQUIRE_MOUNT": "0",
    }.items():
        monkeypatch.setenv(clave, valor)
    get_auth_settings.cache_clear()
    get_settings.cache_clear()
    auth_db.ensure_migrated(db_path)
    from app.main import app

    yield db_path, auth_db, app
    app.dependency_overrides.clear()
    get_auth_settings.cache_clear()
    get_settings.cache_clear()


def _usuarios(auth_db, db_path):
    from app.auth.passwords import hash_password
    from app.auth.sessions import create_session

    with auth_db.get_conn(db_path) as conn:
        admin = auth_db.create_user(conn, username="gm", display_name="GM",
                                    password_hash=hash_password(PASSWORD), role="admin")
        jugadora = auth_db.create_user(conn, username="ana", display_name="Ana",
                                       password_hash=hash_password(PASSWORD), role="viewer")
        tok, _ = create_session(conn, admin)
    return admin, jugadora, tok


def _cliente(app, token):
    from fastapi.testclient import TestClient

    from app.auth.config import get_auth_settings

    c = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
    c.cookies.set(get_auth_settings().S9K_SESSION_COOKIE_NAME, token)
    return c


def test_el_admin_ve_y_concede_una_partida_vacia(entorno):
    db_path, auth_db, app = entorno
    _admin, jugadora, tok = _usuarios(auth_db, db_path)
    c = _cliente(app, tok)
    r = c.get("/admin/partidas")
    assert r.status_code == 200, r.status_code
    opciones = re.findall(r'<option value="([^"]+)">', r.text)
    assert VACIA in opciones, (
        "PARTIDA VACIA INVISIBLE: el desplegable de conceder no la ofrece (%s)" % opciones)
    csrf = re.search(r'name="csrf_token"\s+value="([^"]+)"', r.text).group(1)
    r = c.post("/admin/partidas/grant", data={
        "user_id": jugadora.id, "workspace": WS, "partida_id": VACIA,
        "csrf_token": csrf, "max_visible_session": "0", "character_id": "",
    })
    assert r.status_code == 302, (
        "PARTIDA VACIA INVISIBLE: el servidor rechaza conceder una partida que "
        "existe como carpeta: %s %s" % (r.status_code, r.text[:300]))

    from app.authz import existencia

    with auth_db.get_conn(db_path) as conn:
        elegibles = [f.partida_id for f in existencia.partidas_seleccionables(conn, jugadora, WS)]
    assert elegibles == [VACIA], elegibles


def test_no_se_concede_una_partida_que_no_es_carpeta(entorno):
    db_path, auth_db, app = entorno
    _admin, jugadora, tok = _usuarios(auth_db, db_path)
    c = _cliente(app, tok)
    r = c.get("/admin/partidas")
    csrf = re.search(r'name="csrf_token"\s+value="([^"]+)"', r.text).group(1)
    for inventada in ("enlace", ".oculta", "_plantilla-partida", "suelto.md", "ajena-vacia"):
        r = c.post("/admin/partidas/grant", data={
            "user_id": jugadora.id, "workspace": WS, "partida_id": inventada,
            "csrf_token": csrf, "max_visible_session": "0", "character_id": "",
        })
        assert r.status_code == 400, (inventada, r.status_code)


# ===========================================================================
# 4. La pantalla de juegos
# ===========================================================================

def test_la_pantalla_de_juegos_lista_las_partidas_de_cada_juego(entorno):
    from app import glosario_juego as gj

    db_path, auth_db, app = entorno
    partidas = {j.carpeta: j.partidas for j in gj.listar_juegos()}
    assert partidas == {"juego-a": (CON_MATERIAL, VACIA),
                        "juego-b": ("ajena-vacia", "mesa-ajena")}, (
        "PARTIDA VACIA INVISIBLE en la pantalla de juegos: %s" % partidas)

    _admin, _jugadora, tok = _usuarios(auth_db, db_path)
    html = _cliente(app, tok).get("/admin/juegos").text
    fila = re.search(r'<tr data-carpeta="juego-a".*?</tr>', html, re.S)
    assert fila, "la pantalla no pinta la fila del juego"
    celda = re.search(r'data-role="partidas" data-partidas-total="(\d+)"(.*?)</td>',
                      fila.group(0), re.S)
    assert celda and celda.group(1) == "2", fila.group(0)
    assert VACIA in celda.group(2), celda.group(2)
