# -*- coding: utf-8 -*-
"""Carril D · `/admin/proveedores-ia`: dónde se procesa y visión.

  1. Con solo Ollama, la pantalla dice que TODO se procesa en local.
  2. Un remoto sólo cuenta si el worker podría usarlo HOY (activo, envío a
     remotos permitido y con credencial): las mismas condiciones que la
     cadena del motor.
  3. Visión: asignable a cualquier tipo de proveedor; «admite imágenes» por
     proveedor; sin asignar, «no configurada; solo OCR»; la regla de
     privacidad (lo reservado nunca a un externo) también se muestra ahí.
  4. La asignación por función, orden y modelo se guarda en el almacén `ia_*`
     que lee el worker (`configuracion_para_el_worker`).
"""
from __future__ import annotations

import html as htmlmod
import re

import pytest
from fastapi.testclient import TestClient

from app.routers import proveedores_ia as router_pia

PASSWORD = "CarrilD_Proveedores_1234567890!"
CLAVE_MAESTRA = "clave-maestra-de-laboratorio-" + "d" * 40


def _pia():
    from app.services import proveedores_ia as puente

    return puente.modulo()


def _prov(pia, pid, tipo, *, activo=True, credencial=None, opciones=None):
    return pia.Proveedor(proveedor_id=pid, nombre=pid, tipo=tipo,
                         endpoint="http://servicio.example.invalid", modelo="m-" + pid,
                         activo=activo, opciones=opciones or {},
                         credencial_cifrada=credencial)


def _cfg(pia, proveedores, asignaciones, externos=False):
    return pia.ConfiguracionIA(
        proveedores=tuple(proveedores),
        asignaciones=tuple(pia.Asignacion(f, pid, i, None)
                           for i, (f, pid) in enumerate(asignaciones)),
        externos_permitidos=externos, origen="almacen")


# --- 1 y 2: alcance -----------------------------------------------------------

def test_solo_ollama_es_todo_local():
    pia = _pia()
    cfg = _cfg(pia, [_prov(pia, "ollama", pia.TIPO_OLLAMA)], [("extraccion", "ollama")])
    alcance = router_pia.alcance_del_procesamiento(pia, cfg)
    assert alcance["estado"] == "local"
    assert alcance["remotos_utilizables"] == []


def test_remoto_sin_permiso_o_sin_credencial_no_saca_nada():
    pia = _pia()
    provs = [_prov(pia, "ollama", pia.TIPO_OLLAMA),
             _prov(pia, "nim", pia.TIPO_NVIDIA, credencial=None)]
    asig = [("extraccion", "ollama"), ("extraccion", "nim")]
    sin_permiso = router_pia.alcance_del_procesamiento(pia, _cfg(pia, provs, asig, False))
    assert sin_permiso["estado"] == "local"
    assert sin_permiso["remotos_sin_uso"] == ["nim"]
    sin_credencial = router_pia.alcance_del_procesamiento(pia, _cfg(pia, provs, asig, True))
    assert sin_credencial["estado"] == "local"


def test_remoto_utilizable_es_mixto():
    pia = _pia()
    provs = [_prov(pia, "ollama", pia.TIPO_OLLAMA),
             _prov(pia, "nim", pia.TIPO_NVIDIA, credencial="v1.cifrado")]
    alcance = router_pia.alcance_del_procesamiento(
        pia, _cfg(pia, provs, [("extraccion", "ollama"), ("extraccion", "nim")], True))
    assert alcance["estado"] == "mixto"
    assert alcance["remotos_utilizables"] == ["nim"]


def test_sin_proveedores_activos():
    pia = _pia()
    alcance = router_pia.alcance_del_procesamiento(pia, pia.ConfiguracionIA())
    assert alcance["estado"] == "sin_proveedores"
    assert alcance["vision_configurada"] is False


# --- 3: visión ------------------------------------------------------------------

@pytest.mark.parametrize("tipo", ["ollama", "openai_compatible", "nvidia_nim"])
def test_vision_admite_cualquier_tipo_y_declara_imagenes(tipo):
    pia = _pia()
    p = _prov(pia, "v", tipo, credencial="v1.x", opciones={"admite_imagenes": True})
    alcance = router_pia.alcance_del_procesamiento(pia, _cfg(pia, [p], [("vision", "v")]))
    assert alcance["vision_configurada"] is True
    v = alcance["vision"][0]
    assert v["admite_imagenes"] is True
    assert v["remoto"] is (tipo != "ollama")
    if v["remoto"]:
        # Tope del código: un externo nunca admite reservado ni secreto.
        assert set(v["visibilidades"]) <= {"player", "reference"}


def test_admite_imagenes_sin_declarar_es_none():
    pia = _pia()
    assert router_pia.admite_imagenes(_prov(pia, "x", pia.TIPO_OLLAMA)) is None
    assert router_pia.admite_imagenes(
        _prov(pia, "x", pia.TIPO_OLLAMA, opciones={"admite_imagenes": "0"})) is False


# --- pantalla real -------------------------------------------------------------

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
    with auth_db.get_conn(db_path) as conn:
        admin = auth_db.create_user(conn, username="jefa", display_name="jefa",
                                    password_hash=hash_password(PASSWORD), role="admin")
    from app.main import app

    yield {"app": app, "db": db_path, "admin": admin}
    app.dependency_overrides.clear()
    get_auth_settings.cache_clear()
    get_settings.cache_clear()


def _cliente(e) -> TestClient:
    from app.auth import db as auth_db
    from app.auth.config import get_auth_settings
    from app.auth.sessions import create_session

    with auth_db.get_conn(e["db"]) as conn:
        token, _ = create_session(conn, e["admin"])
    c = TestClient(e["app"], raise_server_exceptions=False, follow_redirects=False)
    c.cookies.set(get_auth_settings().S9K_SESSION_COOKIE_NAME, token)
    return c


def _csrf(texto: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', texto)
    assert m
    return htmlmod.unescape(m.group(1))


def test_pantalla_con_solo_ollama_dice_local_y_vision_no_configurada(entorno):
    c = _cliente(entorno)
    csrf = _csrf(c.get("/admin/proveedores-ia").text)
    r = c.post("/admin/proveedores-ia/guardar", data={
        "csrf_token": csrf, "nombre": "Ollama local", "tipo": "ollama",
        "endpoint": "http://ollama.example.invalid:11434", "modelo": "qwen2.5:7b", "activo": "1",
        "uso": "siempre", "visibilidades": ["player", "reference", "narrator", "secret"],
    })
    assert r.status_code == 303, r.text[:300]
    pia = _pia()
    pid = pia.AlmacenProveedores().leer().proveedores[0].proveedor_id
    r = c.post("/admin/proveedores-ia/funcion", data={
        "csrf_token": csrf, "funcion": "extraccion", "incluir_" + pid: "1",
        "orden_" + pid: "1", "modelo_" + pid: "qwen2.5:14b"})
    assert r.status_code == 303, r.text[:300]

    # 4. Lo que la web guardó es lo que lee el worker, con el modelo de la función.
    cfg, _alm = pia.configuracion_para_el_worker(env={})
    assert [(p.nombre, m) for p, m in cfg.de_funcion("extraccion")] == [
        ("Ollama local", "qwen2.5:14b")]

    texto = htmlmod.unescape(c.get("/admin/proveedores-ia").text)
    assert 'data-alcance="local"' in texto
    assert "Todo se procesa en local" in texto
    assert ("Interpretación visual: no configurada; las imágenes se procesan solo "
            "con OCR") in texto
    assert "nunca se envía a un servicio" in texto
    assert 'name="admite_imagenes"' in texto


def test_las_carencias_de_vision_tienen_frase_propia():
    """Carril C: las carencias de visión (e `IMAGEN_SIN_TEXTO`, que ya no para
    la corrida) se explican a una persona, no se muestran como código."""
    from app import panel_errors

    for codigo in ("VISION_NO_CONFIGURADA", "VISION_RESERVADO_SIN_PROVEEDOR_LOCAL",
                   "VISION_FALLIDA", "VISION_FORMATO_NO_ADMITIDO",
                   "IMAGEN_SIN_TEXTO"):
        assert codigo in panel_errors.CARENCIAS, codigo
        frase = panel_errors.carencia(codigo)
        assert codigo not in frase, f"carencia sin frase: {codigo}"
    reservado = panel_errors.CARENCIAS["VISION_RESERVADO_SIN_PROVEEDOR_LOCAL"]
    assert "nunca se envia a un proveedor externo" in reservado
