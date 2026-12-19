# -*- coding: utf-8 -*-
"""Encargo D — la pantalla «Proveedores de IA» (`/admin/proveedores-ia`).

Con la app REAL, autenticación REAL (auth.db temporal, sesiones y CSRF de
verdad) y el almacén declarado que fija la suite (`review.sqlite3` fresco):

  1. sólo administración: un revisor recibe 403 en el GET y en los POST;
  2. CSRF en cada POST: sin token válido no se escribe nada;
  3. alta de un proveedor remoto con credencial: la credencial queda CIFRADA
     y la página sólo enseña su pista, nunca el valor ni el cifrado;
  4. la página habla en conceptos humanos: ningún nombre de variable `S9K_*`;
  5. función, orden y política se guardan y son lo que lee el worker;
  6. un remoto marcado para material reservado no lo guarda (tope del código);
  7. cada cambio queda auditado sin la credencial.
"""
from __future__ import annotations

import html as htmlmod
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

PASSWORD = "EncargoD_Proveedores_1234567890!"
CLAVE_MAESTRA = "clave-maestra-de-laboratorio-" + "k" * 40
CLAVE = "nvapi-LABORATORIO-NO-ES-REAL-0123456789-3f7a"
PISTA = "nvapi-…3f7a"


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    from app.auth import db as auth_db
    from app.auth.config import get_auth_settings
    from app.auth.passwords import hash_password
    from app.config import get_settings

    db_path = tmp_path / "auth.db"
    monkeypatch.setenv("S9K_AUTH_ENABLED", "true")
    monkeypatch.setenv("S9K_AUTH_DB_PATH", str(db_path))
    monkeypatch.setenv("S9K_PROVIDERS_MASTER_KEY", CLAVE_MAESTRA)
    get_auth_settings.cache_clear()
    get_settings.cache_clear()
    auth_db.ensure_migrated(db_path)
    usuarios = {}
    with auth_db.get_conn(db_path) as conn:
        for nombre, rol in (("jefa", "admin"), ("rev", "reviewer")):
            usuarios[nombre] = auth_db.create_user(
                conn, username=nombre, display_name=nombre,
                password_hash=hash_password(PASSWORD), role=rol,
            )
    from app.main import app

    yield {"app": app, "db": db_path, "usuarios": usuarios}

    app.dependency_overrides.clear()
    get_auth_settings.cache_clear()
    get_settings.cache_clear()


def _cliente(e, nombre: str) -> TestClient:
    from app.auth import db as auth_db
    from app.auth.config import get_auth_settings
    from app.auth.sessions import create_session

    with auth_db.get_conn(e["db"]) as conn:
        token, _ = create_session(conn, e["usuarios"][nombre])
    c = TestClient(e["app"], raise_server_exceptions=False, follow_redirects=False)
    c.cookies.set(get_auth_settings().S9K_SESSION_COOKIE_NAME, token)
    return c


def _csrf_de(texto: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', texto)
    assert m, "la página no trae csrf_token"
    return htmlmod.unescape(m.group(1))


def _pia():
    from app.services import proveedores_ia as puente

    return puente.modulo()


def _alta_remota(c, csrf: str, **extra):
    datos = {
        "csrf_token": csrf, "nombre": "NVIDIA de pruebas", "tipo": "nvidia_nim",
        "endpoint": "https://servicio.example.invalid/v1",
        "modelo": "meta/llama-3.3-70b-instruct", "credencial": CLAVE, "activo": "1",
        "uso": "alternativa", "visibilidades": ["player", "reference"],
        "num_ctx": "4096", "keep_alive": "30m", "concurrencia": "1",
        "tiempo_max_s": "180", "reintentos": "1",
    }
    datos.update(extra)
    return c.post("/admin/proveedores-ia/guardar", data=datos)


def _eventos(e) -> list:
    con = sqlite3.connect(str(e["db"]))
    try:
        return con.execute("SELECT event_type, metadata_json FROM audit_events").fetchall()
    finally:
        con.close()


# ===========================================================================
# 1. Sólo administración
# ===========================================================================

def test_solo_administracion_ve_y_escribe(entorno):
    rev = _cliente(entorno, "rev")
    assert rev.get("/admin/proveedores-ia").status_code == 403
    r = rev.post("/admin/proveedores-ia/guardar", data={"csrf_token": "x", "nombre": "x"})
    assert r.status_code == 403
    r = rev.post("/admin/proveedores-ia/politica", data={"csrf_token": "x",
                                                        "externos_permitidos": "1"})
    assert r.status_code == 403
    assert _pia().AlmacenProveedores().leer().proveedores == ()
    assert _pia().AlmacenProveedores().leer().externos_permitidos is False


def test_el_admin_ve_la_pantalla_vacia_y_en_conceptos_humanos(entorno):
    c = _cliente(entorno, "jefa")
    r = c.get("/admin/proveedores-ia")
    assert r.status_code == 200, r.text[:500]
    assert "Proveedores de IA" in r.text
    assert 'data-state="vacio"' in r.text
    assert "S9K_" not in r.text, "la pantalla enseña nombres de variables de entorno"
    assert "no-store" in r.headers.get("cache-control", ""), r.headers


# ===========================================================================
# 2. CSRF
# ===========================================================================

def test_sin_csrf_valido_no_se_escribe(entorno):
    c = _cliente(entorno, "jefa")
    c.get("/admin/proveedores-ia")
    r = _alta_remota(c, "token-falso")
    assert r.status_code == 403, "SIN CSRF SE ESCRIBIO: HTTP %s" % r.status_code
    assert _pia().AlmacenProveedores().leer().proveedores == ()


# ===========================================================================
# 3-4. Alta con credencial: cifrada en reposo, pista en la página
# ===========================================================================

def test_alta_remota_credencial_cifrada_y_solo_la_pista_en_la_pagina(entorno):
    c = _cliente(entorno, "jefa")
    csrf = _csrf_de(c.get("/admin/proveedores-ia").text)
    r = _alta_remota(c, csrf)
    assert r.status_code == 303, r.text[:500]

    cfg = _pia().AlmacenProveedores().leer()
    assert len(cfg.proveedores) == 1
    p = cfg.proveedores[0]
    assert p.remoto and p.pista == PISTA and p.uso == "alternativa"
    assert p.credencial_cifrada and CLAVE not in p.credencial_cifrada

    pagina = c.get("/admin/proveedores-ia").text
    assert CLAVE not in pagina, "LA CREDENCIAL COMPLETA ESTA EN EL HTML"
    assert p.credencial_cifrada not in pagina, "EL CIFRADO DE LA CREDENCIAL ESTA EN EL HTML"
    assert PISTA in pagina
    assert "S9K_" not in pagina
    for tipo, metadata in _eventos(entorno):
        assert CLAVE not in (metadata or ""), "LA CREDENCIAL ESTA EN LA AUDITORIA"
    assert any(t == "AI_PROVIDER_SAVED" for t, _m in _eventos(entorno))


def test_un_remoto_no_guarda_material_reservado_aunque_se_marque(entorno):
    c = _cliente(entorno, "jefa")
    csrf = _csrf_de(c.get("/admin/proveedores-ia").text)
    r = _alta_remota(c, csrf, visibilidades=["player", "narrator", "secret"])
    assert r.status_code == 303, r.text[:500]
    p = _pia().AlmacenProveedores().leer().proveedores[0]
    assert p.visibilidades_admitidas() == frozenset({"player"}), p.opciones


def test_un_dato_invalido_se_rechaza_con_un_mensaje_claro(entorno):
    c = _cliente(entorno, "jefa")
    csrf = _csrf_de(c.get("/admin/proveedores-ia").text)
    r = _alta_remota(c, csrf, endpoint="https://usuario:clave@x.example.invalid/v1")
    assert r.status_code == 400, r.text[:300]
    assert "usuario ni contraseña" in r.text
    assert _pia().AlmacenProveedores().leer().proveedores == ()


# ===========================================================================
# 5. Función, orden, activar y política: lo que guarda la web lo lee el worker
# ===========================================================================

def test_funcion_orden_y_politica_son_lo_que_lee_el_worker(entorno):
    c = _cliente(entorno, "jefa")
    csrf = _csrf_de(c.get("/admin/proveedores-ia").text)
    assert c.post("/admin/proveedores-ia/guardar", data={
        "csrf_token": csrf, "nombre": "Local", "tipo": "ollama",
        "endpoint": "http://ollama.example.invalid:11434", "modelo": "qwen2.5:7b",
        "activo": "1", "num_ctx": "4096", "keep_alive": "30m", "concurrencia": "1",
        "tiempo_max_s": "300", "reintentos": "1", "uso": "siempre",
        "visibilidades": ["player", "reference", "narrator", "secret"],
    }).status_code == 303
    assert _alta_remota(c, csrf).status_code == 303
    cfg = _pia().AlmacenProveedores().leer()
    local = next(p for p in cfg.proveedores if p.nombre == "Local")
    nube = next(p for p in cfg.proveedores if p.remoto)

    r = c.post("/admin/proveedores-ia/funcion", data={
        "csrf_token": csrf, "funcion": "extraccion",
        "incluir_" + nube.proveedor_id: "1", "orden_" + nube.proveedor_id: "1",
        "modelo_" + nube.proveedor_id: "",
        "incluir_" + local.proveedor_id: "1", "orden_" + local.proveedor_id: "2",
        "modelo_" + local.proveedor_id: "llama3.1:8b",
    })
    assert r.status_code == 303, r.text[:300]
    r = c.post("/admin/proveedores-ia/politica", data={
        "csrf_token": csrf, "externos_permitidos": "1", "psi_io_some_avg60": "35",
        "modelo_frio_con_presion": "1",
    })
    assert r.status_code == 303, r.text[:300]

    pia = _pia()
    cfg, _alm = pia.configuracion_para_el_worker({})
    assert cfg.externos_permitidos is True and cfg.umbral("psi_io_some_avg60") == 35.0
    assert [(p.nombre, m) for p, m in cfg.de_funcion("extraccion")] == [
        ("NVIDIA de pruebas", "meta/llama-3.3-70b-instruct"), ("Local", "llama3.1:8b")]

    r = c.post("/admin/proveedores-ia/mover", data={
        "csrf_token": csrf, "funcion": "extraccion", "proveedor_id": local.proveedor_id,
        "sentido": "arriba"})
    assert r.status_code == 303, r.text[:300]
    r = c.post("/admin/proveedores-ia/activar", data={
        "csrf_token": csrf, "proveedor_id": nube.proveedor_id, "activo": "0"})
    assert r.status_code == 303, r.text[:300]
    cfg, _alm = pia.configuracion_para_el_worker({})
    assert [p.nombre for p, _m in cfg.de_funcion("extraccion")] == ["Local", "NVIDIA de pruebas"]
    assert cfg.proveedor(nube.proveedor_id).activo is False
    eventos = [t for t, _m in _eventos(entorno)]
    for esperado in ("AI_FUNCTION_ASSIGNED", "AI_POLICY_UPDATED", "AI_PROVIDER_STATE_CHANGED"):
        assert esperado in eventos, eventos


def test_un_get_no_escribe_en_el_almacen(entorno):
    import os

    ruta = os.environ["S9K_V3_REVIEW_DATABASE_PATH"]
    antes = open(ruta, "rb").read()
    c = _cliente(entorno, "jefa")
    assert c.get("/admin/proveedores-ia").status_code == 200
    assert open(ruta, "rb").read() == antes, "EL GET ESCRIBIO EN EL ALMACEN"
