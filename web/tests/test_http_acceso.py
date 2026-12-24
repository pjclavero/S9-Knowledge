"""Entrar y salir, CSRF, dirección del cliente y cuentas desde la web."""
from __future__ import annotations

import re

import pytest
from starlette.requests import Request

from http_cliente import ORIGEN, Navegador, a_la_vista, montar
from mundo import P1_, SOMBRA, V, Mundo, derive_id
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
        fuera = ruta in ("/entrar", "/codigo")
        n = Navegador(app) if fuera else raiz
        suyo = n.csrf(ruta) if fuera else bueno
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


def codigo_de(r, w) -> str:
    """Sale en la respuesta de la orden, y ni en una dirección ni en el registro."""
    assert r.estado == 200 and r.cabecera("cache-control") == "no-store" and r.cabecera("location") is None
    codigo = re.search('<p class="codigo">([^<]+)</p>', r.texto)[1]
    assert codigo not in repr(w.registro())
    return codigo


def canjear(app, nombre: str, codigo: str, clave: str):
    n = Navegador(app)
    return n.enviar("/codigo", {"csrf": n.csrf("/codigo"), "nombre": nombre, "codigo": codigo, "nueva": clave, "repetida": clave})


def test_las_cuentas_se_gestionan_desde_la_web(app, w):
    raiz = dentro(app, "raíz")
    t, base = raiz.csrf(), "/administracion/cuentas"
    nueva = {"csrf": t, "nombre": "nueva", "motivo": "se incorpora"}
    for cambio, dice in (({"motivo": " "}, "motivo"), ({"nombre": "JUGADOR"}, "Ya hay una cuenta")):
        r = raiz.enviar(base, {**nueva, **cambio})
        assert r.estado in (400, 409) and dice in a_la_vista(r.texto), cambio
    primero = codigo_de(raiz.enviar(base, nueva), w)
    persona = next(c["persona_id"] for c in w.cuentas.cuentas(w.raiz) if c["nombre"] == "nueva")
    assert primero not in raiz.ver(base).texto + raiz.ver(f"{base}/{persona}").texto
    assert canjear(app, "nueva", primero, CLAVE).cabecera("location") == "/entrar?aviso=contrasena_puesta"
    n = dentro(app, "nueva")
    assert "Se creó tu cuenta" in n.ver("/").texto
    segundo = codigo_de(raiz.enviar(f"{base}/{persona}/contrasena", nueva), w)
    assert n.ver("/cuenta").estado == 303 and n.entrar("nueva", CLAVE).estado == 401       # ni la sesión ni la contraseña de antes valen
    malos = [canjear(app, *x, OTRA) for x in (("nueva", primero), ("nueva", "otro"), ("nadie con ese nombre", segundo), ("", segundo))]
    assert {r.estado for r in malos} == {401} and len({re.sub("[0-9a-f]{64}", "", r.texto) for r in malos}) == 1
    assert all(segundo not in r.texto and COOKIE not in " ".join(r.cookies()) for r in malos)
    assert canjear(app, "nueva", segundo, OTRA).estado == 303 and n.entrar("nueva", OTRA).estado == 303
    assert raiz.enviar(f"{base}/{w.raiz}/contrasena", nueva).estado == 409                 # la propia se cambia sabiéndola
    assert raiz.enviar(f"{base}/{persona}/estado", {"csrf": t, "cambio": "desactivar", "motivo": "m"}).estado == 303
    assert n.entrar("nueva", OTRA).estado == 401
    r = raiz.enviar(f"{base}/{w.raiz}/estado", {"csrf": t, "cambio": "quitar_administracion", "motivo": "m"})
    assert r.estado == 409 and "al menos una persona" in a_la_vista(r.texto)
    # Quien no administra no ve la pantalla ni consigue nada con sus formularios.
    j = dentro(app, "jugador")
    antes = foto(w)
    assert "/administracion" not in j.ver("/").texto and j.ver(base).estado == 403
    assert j.enviar(base, {**nueva, "csrf": j.csrf(), "nombre": "intrusa"}).estado == 403 and foto(w) == antes


def test_una_cuenta_nueva_recibe_acceso_y_permisos_desde_la_web(app, w):
    raiz, p = dentro(app, "raíz"), w["ajena"]
    n, suyos = dentro(app, "ajena"), f"/administracion/accesos/{p}"
    t = raiz.csrf()

    def manda(ruta, **datos):
        return raiz.enviar(ruta, {"csrf": t, "motivo": "se incorpora", **datos})
    entra = lambda q="": n.ver(f"/bovedas/{V}{q}").estado  # noqa: E731
    assert V in raiz.ver(suyos).texto and "No tiene acceso a ninguna" in raiz.ver(suyos).texto and entra() == 404
    assert manda(suyos, cambio="dar", vault_id="boveda-que-no-existe").estado == 404
    assert manda(suyos, cambio="dar", vault_id=V, motivo=" ").estado == 400 and entra() == 404
    assert manda(suyos, cambio="dar", vault_id=V).estado == 303 and entra() == 200 and entra(f"?ambito={P1_}") == 404
    en = f"{suyos}/{V}/{P1_}"
    assert en in raiz.ver(suyos).texto and "Quien dirige ve todo lo de ese ámbito" in raiz.ver(en).texto      # antes de concederlo
    assert manda(en, que="pertenencia", pertenece="si").estado == 303 and entra(f"?ambito={P1_}") == 200
    assert manda(en, que="tope", tope="cuatro").estado == 400 and manda(en, que="tope", tope="4").estado == 303
    assert n.ver(f"/bovedas/{V}/avisos?ambito={P1_}").estado == 403
    assert manda(en, que="permisos", permiso="inventado").estado == 400
    assert manda(en, que="permisos", permiso="dirigir").estado == 303
    x = next(m for m in w.accesos.miembros(w.raiz, V, P1_) if m["persona_id"] == p)
    assert (x["pertenece"], x["tope"], x["permisos"]) == (True, 4, ["dirigir"])
    assert "ajena" in n.ver(f"/bovedas/{V}/personas?ambito={P1_}").texto                   # quien dirige ve quién está en su partida
    r = manda(f"/administracion/accesos/{w.raiz}", cambio="dar", vault_id=V)               # a uno mismo, no
    assert r.estado == 409 and "acceso excepcional" in a_la_vista(r.texto).replace("  ", " ")
    assert manda(suyos, cambio="quitar", vault_id=V).estado == 303 and entra() == 404


def test_el_acceso_excepcional_se_anuncia_no_escribe_y_se_cierra_de_un_clic(app, w):
    n = dentro(app, "administradora")
    t, ruta, sombra = n.csrf(), f"/administracion/excepcional/{V}/{P1_}", f"/bovedas/{V}/entidades/{SOMBRA}"
    q = f"?ambito={P1_}&excepcional=si"
    datos = {"csrf": t, "motivo": "se ha roto una ficha", "duracion": "1800", "clave": CLAVE}
    assert n.ver(f"/bovedas/{V}{q}").estado == 404
    r = n.enviar(ruta, {**datos, "clave": "no es la mía"})
    assert r.estado == 400 and "contraseña no es correcta" in r.texto and n.ver(f"/bovedas/{V}{q}").estado == 404
    assert n.enviar(ruta, {**datos, "duracion": "999999"}).estado == 400
    assert n.enviar(ruta, datos).cabecera("location") == f"/bovedas/{V}{q}"
    p = n.ver(f"/bovedas/{V}{q}").texto
    assert 'class="banda"' in p and "acceso excepcional" in p and "Vale hasta el" in p and "excepcional=si" in p and "/avisos" not in p
    assert 'class="banda"' not in n.ver(f"/bovedas/{V}").texto and n.ver(sombra).estado == 404
    # Aunque además tuviera el permiso, mientras lee así no da órdenes.
    w.accesos.fijar_permisos(w.raiz, V, w["administradora"], P1_, ["clasificar"], "m")
    rumor = f"/bovedas/{V}/clasificar/afirmacion/{derive_id('clm', V, 'rumor')}"
    assert n.enviar(rumor + q, {"csrf": t, "nivel": "secreto", "motivo": "m"}).estado == 403
    cual = re.search('name="excepcional_id" value="([^"]+)"', p)[1]
    assert n.enviar(ruta + "/cerrar", {"csrf": t, "excepcional_id": cual, "motivo": "ya está"}).cabecera("location") == f"{ruta}?aviso=excepcional_cerrado"
    assert n.ver(f"/bovedas/{V}{q}").estado == 404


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
