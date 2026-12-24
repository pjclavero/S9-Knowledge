"""Dirigir desde la web: mirar como otro, y lo que cada uno alcanza de su partida. Las reglas de cada mirada están en `test_direccion`;
aquí, que las pantallas la anuncian, la conservan y no dejan dar órdenes con ella."""
from __future__ import annotations

import re

import pytest

from http_cliente import Navegador, a_la_vista, campos, montar
from mundo import ANA, BRUNO, P1_, V, Mundo, derive_id
from puesto import CLAVE, Puesto
from s9k_web import textos
from s9k_web.acceso import Seleccion
from s9k_web.errores import SoloLectura
from s9k_web.http import Ajustes, Servicios
from s9k_web.http.nucleo import Web
from test_direccion import GRUPO
from test_http_lectura import HTTP, dentro

B = f"/bovedas/{V}"
DE_P1 = f"?ambito={P1_}"


@pytest.fixture
def w(tmp_path):
    return Puesto(tmp_path, Mundo())


def clm(clave: str) -> str:
    return f"{B}/afirmaciones/{derive_id('clm', V, clave)}"


def test_ver_como_se_anuncia_se_conserva_y_no_da_ordenes(w):
    app = montar(w)
    d, j = dentro(app, "directora"), dentro(app, "jugador")
    elegir = d.ver(f"{B}/ver-como{DE_P1}").texto
    assert all(f'value="{x}"' in elegir for x in (ANA, BRUNO, GRUPO, w["jugador"])) and f'value="{w["directora"]}"' not in elegir
    assert "/ver-como" in d.ver(B + DE_P1).texto and "/ver-como" not in j.ver(B + DE_P1).texto
    como = f"{DE_P1}&como={ANA}&sesion=2"
    antes = len(w.registro())
    for ruta in ("", f"/entidades/{ANA}", "/documentos", "/correcciones", "/buscar?q=ana", "/grafo", f"/entidades/{ANA}/grafo", "/cronologia"):
        r = d.ver(B + ruta + (como.replace("?", "&") if "?" in ruta else como))
        leido = " ".join(a_la_vista(r.texto).split())
        assert r.estado == 200 and "Miras como Ana (personaje)" in leido and "en la sesión 2" in leido and textos.VER_COMO in leido, ruta
        assert f'<a href="{B}{DE_P1}">Volver a mi vista</a>' in r.texto, ruta
        propios = [x for x in re.findall(f'href="({B}[^"]*)"', r.texto) if x not in (B + DE_P1, f"{B}/ver-como{DE_P1}")]
        assert propios and all(f"como={ANA}&amp;sesion=2" in x for x in propios), (ruta, propios)
        assert not re.search("/clasificar/|/deshacer|/avisos|/personas|/fragmentos", r.texto), ruta
    assert [x["accion"] for x in w.registro()[antes:]] == ["ver_como"] * 8       # cada página que se abre así consta
    # Lo que Ana supo en la sesión 3 no está en la 2; y con esa mirada no se da ninguna orden.
    assert d.ver(clm("conoce-ana") + como).estado == 404 and d.ver(clm("conoce-ana") + f"{DE_P1}&como={ANA}").estado == 200
    rumor = f"/clasificar/afirmacion/{derive_id('clm', V, 'rumor')}"
    datos = {**campos(d.ver(f"{B}{rumor}{DE_P1}&nivel=secreto").texto, rumor), "motivo": "m"}
    antes = w.mundo.almacen.escrituras
    for x in (como, f"{DE_P1}&como={GRUPO}", f"{DE_P1}&como={w['jugador']}"):
        assert d.enviar(B + rumor + x, datos).estado == 403 and w.mundo.almacen.escrituras == antes
        for ruta in ("/personas", "/avisos", "/ver-como"):
            assert d.ver(B + ruta + x).estado == 403, ruta
    for malo in (f"?como={ANA}", f"{DE_P1}&sesion=2", f"{como}x", f"{como}&excepcional=si", f"{como}&personaje={ANA}"):
        assert d.ver(B + malo).estado == 400, malo
    # Quien no dirige no lo consigue, exista o no; y quien dirige otra partida no averigua quién hay en esta.
    assert j.ver(f"{B}/ver-como{DE_P1}").estado == 403
    una, otra = (j.ver(f"{B}{DE_P1}&como={x}") for x in (w["general"], "nadie"))
    assert una == otra and una.estado == 403
    una, otra = (dentro(app, "directora2").ver(f"{B}{DE_P1}&como={x}") for x in (ANA, "nadie"))
    assert una == otra and una.estado == 404


def test_toda_orden_lleva_la_vista_desde_la_que_se_da(w):
    """Ninguna ruta se salta el punto único, y el servicio de órdenes, tal como sale del arranque, lo recibe de él."""
    for p in HTTP.glob("*.py"):
        t = p.read_text(encoding="utf-8")
        assert not re.search(r"s\.(ordenes|accesos)\b", t) or p.name == "nucleo.py", p.name
    w.ordenes._vista = w.accesos._vista = None
    d = dentro(montar(w), "directora")
    rumor = f"/clasificar/afirmacion/{derive_id('clm', V, 'rumor')}"
    datos = {**campos(d.ver(f"{B}{rumor}{DE_P1}&nivel=secreto").texto, rumor), "motivo": "m"}
    assert d.enviar(B + rumor + DE_P1, datos).estado == 200 and d.ver(f"{B}/personas{DE_P1}").estado == 200


def test_los_accesos_no_se_tocan_con_la_vista_de_otro(w):
    """Con cada mirada que no es la propia. El acceso excepcional propio sí se puede cerrar: va por el panel, sin mirada."""
    web = Web(Servicios(cuentas=w.cuentas, lectura=w.lectura, ordenes=w.ordenes, accesos=w.accesos, bovedas_de=w.directorio.bovedas_de,
                        bovedas=list, personajes_de=lambda *_: []), Ajustes.de_textos("https://web.prueba"))
    assert web.accesos().miembros(w["directora"], V, P1_)
    for x in ({"ver_como": ANA}, {"personaje_id": ANA}, {"excepcional": True}):
        with pytest.raises(SoloLectura):
            web.accesos(Seleccion(ambito_id=P1_, **x)).miembros(w["directora"], V, P1_)
    a, ruta = dentro(montar(w), "administradora"), f"/administracion/excepcional/{V}/{P1_}"
    assert a.enviar(ruta, {**campos(a.ver(ruta).texto, ruta), "motivo": "m", "clave": CLAVE}).estado == 303
    p = a.ver(f"{B}{DE_P1}&excepcional=si")
    assert p.estado == 200 and a.ver(f"{B}/personas{DE_P1}&excepcional=si").estado == 403
    cerrar = f"{ruta}/cerrar"
    assert a.enviar(cerrar, campos(p.texto, cerrar)).estado == 303 and a.ver(f"{B}{DE_P1}&excepcional=si").estado == 403


def test_cada_uno_mira_con_sus_personajes(w):
    """Lo que se revela a un personaje solo lo ve quien lo encarna, mirando con él."""
    j = dentro(montar(w), "jugador")
    con_ana = f"{DE_P1}&personaje={ANA}"
    p = j.ver(B).texto
    assert f'<a href="{B}{con_ana.replace("&", "&amp;")}">Mirar con' in p and BRUNO not in re.findall("personaje=([^\"&]+)", p)
    assert j.ver(clm("conoce-ana") + DE_P1).estado == 404
    p = j.ver(clm("conoce-ana") + con_ana)
    assert p.estado == 200 and "Miras con Ana" in " ".join(a_la_vista(p.texto).split()) and "Volver a mi vista" in p.texto
    assert j.ver(f"{B}{DE_P1}&personaje={BRUNO}").estado == 404              # no es suyo


def test_publicar_una_boveda_y_dejar_de_publicarla(w):
    app = montar(w)
    raiz, ruta = dentro(app, "raíz"), f"/administracion/bovedas/{V}/publica"
    abierta = lambda: Navegador(app).ver(B).estado == 200  # noqa: E731
    p = raiz.ver(ruta).texto
    assert textos.PUBLICAR_BOVEDA in p and not abierta()
    datos = {**campos(p, ruta), "motivo": "es para todos", "clave": CLAVE}
    for cambio, estado in (({"clave": "no es la mía"}, 400), ({"motivo": " "}, 400), ({"publica": "quizá"}, 400), ({"csrf": "0" * 64}, 403)):
        assert raiz.enviar(ruta, {**datos, **cambio}).estado == estado and not abierta(), cambio
    d = dentro(app, "directora")
    assert d.ver(ruta).estado == 403 and d.enviar(ruta, {**datos, "csrf": d.csrf()}).estado == 403 and not abierta()
    assert raiz.enviar(ruta, datos).cabecera("location") == "/administracion/bovedas?aviso=boveda_publicada" and abierta()
    p = d.ver("/").texto                                       # quien dirige algo en ella se entera, y de cuál
    assert textos.AVISOS_DE_BOVEDA["publicar_boveda"] in p and f'Es <a href="{B}"' in p
    datos = {**campos(raiz.ver(ruta).texto, ruta), "motivo": "fue un error"}
    assert "clave" not in datos and raiz.enviar(ruta, datos).estado == 303 and not abierta()
    assert raiz.ver("/administracion/bovedas/no-existe/publica").estado == 404
