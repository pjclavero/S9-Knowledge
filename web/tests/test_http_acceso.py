"""Entrar y salir, CSRF, dirección del cliente y cuentas desde la web."""
from __future__ import annotations

import pytest
from starlette.requests import Request

from http_cliente import ORIGEN, Navegador, a_la_vista, montar
from mundo import V, Mundo
from puesto import CLAVE, Puesto
from s9k_web.base import BaseNoUtilizable
from s9k_web.errores import SesionNoValida
from s9k_web.http import Ajustes
from s9k_web.http.arranque import construir
from s9k_web.http.rutas_acceso import siguiente_valido
from s9k_web.http.sesion import COOKIE, origen_de
from test_http_lectura import con, dentro, foto, rutas

OTRA = "otra clave falsa larga"


@pytest.fixture(scope="module")
def m():
    return Mundo()


@pytest.fixture
def w(tmp_path, m):
    return Puesto(tmp_path, m)


@pytest.fixture
def app(w):
    return montar(w)


def test_entrar_volver_a_donde_se_iba_y_salir(app, w):
    n = Navegador(app)
    destino = f"/bovedas/{V}/buscar?q=ana"
    assert n.ver(destino).cabecera("location").startswith("/entrar?siguiente=%2Fbovedas%2F")
    r = n.entrar("jugador", CLAVE, destino)
    assert r.estado == 303 and r.cabecera("location") == destino
    puesta, = [g for g in r.cookies() if g.startswith(COOKIE + "=")]
    assert {"httponly", "secure", "samesite=lax", "path=/"} <= {x.strip().lower() for x in puesta.split(";")} and "domain" not in puesta.lower()
    assert n.ver(destino).estado == 200
    vieja = n.cookies[COOKIE]
    assert n.enviar("/salir", {"csrf": n.csrf()}).estado == 303 and COOKIE not in n.cookies
    with pytest.raises(SesionNoValida):
        w.cuentas.persona_de(vieja)
    n.cookies[COOKIE] = vieja                                  # la cookie guardada ya no sirve
    assert n.ver("/cuenta").estado == 303


def test_no_se_distingue_un_nombre_que_existe(app):
    n = Navegador(app)
    a, b = n.entrar("jugador", "no es la clave"), n.entrar("nadie con ese nombre", "no es la clave")
    assert a == b and a.estado == 401 and COOKIE not in n.cookies


def test_despues_de_entrar_solo_se_va_a_esta_web():
    for ruta in (f"/bovedas/{V}?ambito=amb:x&q=%22", "/cuenta", "/"):
        assert siguiente_valido(ruta) == ruta
    for ruta in ("//mal.example", "/\\mal.example", "https://mal.example", "/\t/mal.example", "/\n", "javascript:alert(1)", "", "/entrar?siguiente=/"):
        assert siguiente_valido(ruta) == "/", ruta


def test_toda_escritura_exige_un_formulario_nuestro(app, w):
    """Sin token, con el de otra sesión, desde otro sitio o en otro formato: no se escribe nada."""
    raiz, otra = dentro(app, "raíz"), dentro(app, "general")
    bueno, ajeno = raiz.csrf(), otra.csrf()
    antes = foto(w)
    for ruta in (con(r, w) for r in rutas(app, "POST")):
        n = Navegador(app) if ruta == "/entrar" else raiz
        suyo = n.csrf("/entrar") if ruta == "/entrar" else bueno
        datos = {"nombre": "x", "clave": CLAVE, "nueva": OTRA, "repetida": OTRA, "actual": CLAVE, "motivo": "m", "cambio": "desactivar"}
        assert n.enviar(ruta, datos).estado == 403, ruta
        assert n.enviar(ruta, {**datos, "csrf": ajeno}).estado == 403, ruta
        for origen in ("https://mal.example", "null", ORIGEN + ".mal.example"):
            assert n.enviar(ruta, {**datos, "csrf": suyo}, origin=origen).estado == 403, ruta
        assert n.pedir("POST", ruta, b"{}", {"content-type": "application/json"}).estado == 400, ruta
        assert n.enviar(ruta, {**datos, "csrf": suyo, "relleno": "a" * 70_000}).estado == 413, ruta
        assert foto(w) == antes, ruta


def test_la_direccion_del_cliente_es_la_que_anade_el_proxy_y_ninguna_otra():
    proxies = Ajustes.de_textos(ORIGEN, "192.0.2.10/32, 2001:db8::10/128").proxies

    def origen(conexion, *reenviadas):
        return origen_de(Request({"type": "http", "client": (conexion, 1), "headers": [(b"x-forwarded-for", v.encode()) for v in reenviadas]}), proxies)
    assert origen("198.51.100.7", "203.0.113.1") == "198.51.100.7"                  # no viene del proxy: la cabecera no cuenta
    assert origen("192.0.2.10", "203.0.113.1, 198.51.100.7") == "198.51.100.7"      # lo anterior lo escribió el cliente
    assert origen("192.0.2.10", "203.0.113.1", "198.51.100.8") == "198.51.100.8"
    assert origen("::ffff:192.0.2.10", "2001:db8::7") == "2001:db8::7"
    for mala in ((), ("",), ("198.51.100.7, no-es-una-direccion",)):
        assert origen("192.0.2.10", *mala) == "192.0.2.10"
    for malos in ("", "http://web.prueba", "https://web.prueba/", "web.prueba"):
        with pytest.raises(ValueError):
            Ajustes.de_textos(malos)


def test_las_cuentas_se_gestionan_desde_la_web(app, w):
    raiz = dentro(app, "raíz")
    t, base = raiz.csrf(), "/administracion/cuentas"
    nueva = {"csrf": t, "nombre": "nueva", "nueva": CLAVE, "repetida": CLAVE, "motivo": "se incorpora"}
    for cambio, dice in (({"motivo": " "}, "motivo"), ({"repetida": OTRA}, "no coinciden"), ({"nueva": "corta", "repetida": "corta"}, "entre 12"),
                         ({"nombre": "JUGADOR"}, "Ya hay una cuenta")):
        r = raiz.enviar(base, {**nueva, **cambio})
        assert r.estado in (400, 409) and dice in a_la_vista(r.texto) and CLAVE not in r.texto, cambio
    assert raiz.enviar(base, nueva).cabecera("location") == f"{base}?aviso=cuenta_creada"
    persona = next(c["persona_id"] for c in w.cuentas.cuentas(w.raiz) if c["nombre"] == "nueva")
    n = dentro(app, "nueva")
    assert raiz.enviar(f"{base}/{persona}/contrasena", {**nueva, "nueva": OTRA, "repetida": OTRA}).estado == 303
    assert n.ver("/cuenta").estado == 303                       # su sesión se cerró
    assert n.entrar("nueva", OTRA).estado == 303
    assert raiz.enviar(f"{base}/{persona}/estado", {"csrf": t, "cambio": "desactivar", "motivo": "m"}).estado == 303
    assert n.entrar("nueva", OTRA).estado == 401
    r = raiz.enviar(f"{base}/{w.raiz}/estado", {"csrf": t, "cambio": "quitar_administracion", "motivo": "m"})
    assert r.estado == 409 and "al menos una persona" in a_la_vista(r.texto)
    # Quien no administra no ve la pantalla ni consigue nada con sus formularios.
    j = dentro(app, "jugador")
    antes = foto(w)
    assert "/administracion" not in j.ver("/").texto and j.ver(base).estado == 403
    assert j.enviar(base, {**nueva, "csrf": j.csrf(), "nombre": "intrusa"}).estado == 403 and foto(w) == antes


def test_cambiar_la_contrasena_propia(app):
    n = dentro(app, "jugador")
    datos = {"csrf": n.csrf(), "actual": CLAVE, "nueva": OTRA, "repetida": OTRA}
    assert "no es correcta" in n.enviar("/cuenta/contrasena", {**datos, "actual": "no es la mía"}).texto
    assert n.enviar("/cuenta/contrasena", datos).cabecera("location") == "/entrar?aviso=contrasena_cambiada"
    assert n.entrar("jugador", CLAVE).estado == 401 and n.entrar("jugador", OTRA).estado == 303


def test_no_arranca_sin_la_base_de_cuentas(tmp_path):
    with pytest.raises(BaseNoUtilizable):
        construir({"S9K_WEB_CUENTAS": str(tmp_path / "no-existe.db")})
    assert not list(tmp_path.iterdir())
