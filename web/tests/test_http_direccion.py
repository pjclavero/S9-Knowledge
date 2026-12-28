"""Dirigir desde la web: mirar como otro, y lo que cada uno alcanza de su partida. Las reglas de cada mirada están en `test_direccion`;
aquí, que las pantallas la anuncian, la conservan y no dejan dar órdenes con ella."""
from __future__ import annotations

import html
import re
from urllib.parse import quote

import pytest

from escritor_fabrica import elemento, revelacion
from http_cliente import Navegador, a_la_vista, campos, montar
from mundo import ANA, BRUNO, EVA, P1_, P2_, R, V, Destinatario, Lote, Mundo, corregir, derive_id
from ocultaciones import dos_nombres, oculto, ocultos_en
from puesto import CASI, CLAVE, Puesto
from s9k_contrato.ids import ambito_raiz, sesion_id
from s9k_integracion.escritor import modelo as M
from s9k_web import textos
from s9k_web.acceso import Seleccion
from s9k_web.errores import RevelacionNoAdmitida, SoloLectura, SoloVistaPrevia, VistaCambiada
from s9k_web.http import Ajustes, Servicios
from s9k_web.http.nucleo import Web
from test_direccion import GRUPO, P1, grupo, membresia
from test_http_lectura import HTTP, NUNCA, dentro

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
    d2 = dentro(app, "directora2")                             # en una sola sesión: la ficha de los formularios es de cada una
    una, otra = (d2.ver(f"{B}{DE_P1}&como={x}") for x in (ANA, "nadie"))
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
    assert a.enviar(cerrar, campos(p.texto, cerrar)).estado == 303
    cerrado = a.ver(f"{B}{DE_P1}&excepcional=si")              # la partida vuelve a ser como si no existiera
    assert cerrado == a.ver(f"{B}?ambito={NUNCA['amb']}&excepcional=si") and cerrado.estado == 404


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


def test_una_boveda_recien_puesta_se_prepara_se_reparte_y_se_ve_leer_sin_nada_publicado(w):
    """El recorrido entero de la primera vez, por las páginas."""
    nueva, app = "boveda-nueva", montar(w)
    w.fichero(f"../{nueva}/uno.md")
    w.fichero(f"../{nueva}/plano.dwg")
    w.pasadas()
    raiz, x, panel = dentro(app, "raíz"), dentro(app, "ajena"), "/administracion/bovedas"
    ruta, amb = f"{panel}/{nueva}/nombre", ambito_raiz(nueva)
    assert raiz.enviar(f"/administracion/accesos/{w['ajena']}", {"csrf": raiz.csrf(), "cambio": "dar", "vault_id": nueva, "motivo": "la dirigirá"}).estado == 303
    for p in (panel, "/administracion/cola", f"/administracion/ambitos/{nueva}/{amb}", f"/administracion/accesos/{w['ajena']}"):
        assert f'href="{ruta}"' in raiz.ver(p).texto, p
    assert x.ver(f"/bovedas/{nueva}").estado == 404 and x.ver(ruta).estado == 403 and raiz.ver(f"{panel}/no-existe/nombre").estado == 404
    datos = {**campos(raiz.ver(ruta).texto, ruta), "nombre": "Las Marismas", "motivo": "primera ingesta"}
    for cambio, estado in (({"nombre": " "}, 400), ({"motivo": " "}, 400), ({"csrf": "0" * 64}, 403)):
        assert raiz.enviar(ruta, {**datos, **cambio}).estado == estado, cambio
    assert x.enviar(ruta, {**datos, "csrf": x.csrf()}).estado == 403 and x.ver(f"/bovedas/{nueva}").estado == 404
    assert raiz.enviar(ruta, datos).cabecera("location") == f"{panel}?aviso=boveda_preparada"
    assert "Las Marismas" in raiz.ver(panel).texto and f'href="{ruta}"' not in raiz.ver("/administracion/cola").texto
    suyo = f"/administracion/accesos/{w['ajena']}/{nueva}/{amb}"
    dar = {"csrf": raiz.csrf(), "que": "permisos", "motivo": "la dirige"}
    assert raiz.enviar(suyo, {**dar, "permiso": "dirigir"}).estado == 303
    p = a_la_vista(x.ver(f"/bovedas/{nueva}/procesamiento").texto)      # dirigir no basta para lo que nadie ha clasificado, y se dice qué falta
    assert "uno.md" not in p and "plano.dwg" not in p and textos.VER_LO_SIN_CLASIFICAR in p
    assert raiz.enviar(suyo, {**dar, "permiso": CASI}).estado == 303
    p = " ".join(a_la_vista(x.ver(f"/bovedas/{nueva}/procesamiento").texto).split())
    assert "uno.md" in p and "Pendiente" in p and "Formato no soportado" in p and "plano.dwg" in p
    assert raiz.enviar(ruta, {**datos, "nombre": "El Delta"}).cabecera("location") == f"{panel}?aviso=boveda_con_otro_nombre"


def test_solo_donde_se_juega_se_habla_de_sesiones_y_personajes(w):
    app = montar(w)
    d, j = dentro(app, "directora"), dentro(app, "jugador")
    assert "/partida" not in j.ver(B).texto and "/partida" not in d.ver(B).texto and "Aquí no se juega" in d.ver(f"{B}/partida").texto
    p = d.ver(f"{B}/partida{DE_P1}").texto
    leido = " ".join(a_la_vista(p).split())
    assert "sin registrar como personaje" not in p.split("Sesiones")[0] and f"/personajes/{EVA}" in p     # Eva está en el grupo y no lo es
    assert f"/partida{DE_P1}" in p and "Ana , jugador" in leido and "Bruno , sin nadie que lo juegue" in leido and "Participan: Ana" in leido
    leido = a_la_vista(j.ver(f"{B}/partida{DE_P1}").texto)     # quien juega ve las sesiones que alcanza, y ni personajes ni grupos ajenos
    assert "Sesiones" in leido and not any(x in leido for x in ("Personajes", "Grupos", "Participan", "todavía no disponible"))


def tope_de(w, sujeto: str) -> int | None:
    with w.base.leer() as c:
        r = c.execute("SELECT orden FROM topes WHERE sujeto_id=? AND ambito_id=?", (sujeto, P1_)).fetchone()
    return r["orden"] if r is not None else None


def test_un_personaje_se_registra_se_da_a_quien_lo_juega_y_se_le_quita(w):
    app = montar(w)
    d, j = dentro(app, "directora"), dentro(app, "jugador")
    ruta = f"/personajes/{EVA}"
    con_eva = f"{B}{DE_P1}&personaje={EVA}"
    csrf = d.csrf()
    pedir = lambda que, **k: d.enviar(B + ruta + DE_P1, {"csrf": csrf, "que": que, "motivo": "m", **k})  # noqa: E731
    assert ruta in d.ver(f"{B}/entidades/{EVA}{DE_P1}").texto and "Registrarlo como personaje" in d.ver(B + ruta + DE_P1).texto
    assert pedir("registrar", motivo=" ").estado == 400 and pedir("otra").estado == 400 and pedir("vincular", persona_id=w["jugador"]).estado == 404
    assert pedir("registrar").estado == 303 and "Nadie todavía" in d.ver(B + ruta + DE_P1).texto
    assert j.ver(con_eva).estado == 404 and pedir("vincular", persona_id=w["jugador"]).estado == 303 and j.ver(con_eva).estado == 200
    p = d.ver(B + ruta + DE_P1).texto
    assert campos(p, ruta, que="tope")["tope"] == "" and '<select id="tope" name="tope" required>' in p     # un clic descuidado no le quita nada
    for malo in ("cuatro", ""):
        assert pedir("tope", tope=malo).estado == 400, malo
    ahora = lambda: re.search("Ahora: (.*?) Desde ahora", " ".join(a_la_vista(d.ver(B + ruta + DE_P1).texto).split()))[1].strip()  # noqa: E731
    assert ahora() == "ninguna"
    assert pedir("tope", tope="4").estado == 303 and tope_de(w, EVA) == 4 and ahora() == "4: Sesión 4"
    assert pedir("tope", tope="").estado == 400 and tope_de(w, EVA) == 4
    assert pedir("tope", tope="ninguna").estado == 303 and tope_de(w, EVA) is None
    assert j.enviar(B + ruta + DE_P1, {"csrf": j.csrf(), "que": "registrar", "motivo": "m"}).estado == 403
    assert pedir("desvincular", persona_id=w["jugador"]).estado == 303 and j.ver(con_eva).estado == 404


def test_una_sesion_se_ensaya_antes_de_guardarla_y_se_cambia_sin_perder_lo_que_tenia(w):
    app = montar(w)
    d, j = dentro(app, "directora"), dentro(app, "jugador")
    ruta = f"{B}/partida/sesion{DE_P1}"
    suya = lambda n: next((s for s in w.abrir("directora", ambito_id=P1_).sesiones() if s.orden == n), None)  # noqa: E731
    p = d.ver(ruta).texto
    assert f'name="participante" value="{ANA}"' in p and f'value="{EVA}"' not in p                # Eva no se juega aquí
    datos = {"csrf": d.csrf(), "numero": "7", "titulo": "La feria", "fecha": "2026-12-01", "participante": ANA, "motivo": "m"}
    for malo in ({"numero": "x"}, {"numero": "2"}, {"titulo": " "}, {"fecha": "2026-02-30"}, {"motivo": ""}, {"participante": EVA}):
        assert d.enviar(ruta, {**datos, **malo}).estado == 400, malo
    assert "Ya hay una sesión 2" in d.enviar(ruta, {**datos, "numero": "2"}).texto
    antes = w.mundo.almacen.escrituras
    p = d.enviar(ruta, datos)
    assert p.estado == 200 and textos.AL_REGISTRAR_SESION in p.texto and w.mundo.almacen.escrituras == antes
    listo = campos(p.texto, "/partida/sesion")
    r = d.enviar(ruta, {**listo, "participante": ANA, "titulo": "Otra"})                        # no es lo que se enseñó: se vuelve a enseñar
    assert r.estado == 409 and "Compruébalo antes de confirmar" in r.texto and w.mundo.almacen.escrituras == antes
    assert d.enviar(ruta, {**listo, "participante": ANA}).estado == 303
    assert (suya(7).titulo, str(suya(7).fecha_juego), suya(7).participantes_ids, suya(7).compartida) == ("La feria", "2026-12-01", [ANA], False)
    p = d.ver(f"{ruta}&numero=7").texto
    marcada = re.search(f'value="{ANA}"( checked)?', p)[1]
    datos = {**campos(p, "/partida/sesion"), "titulo": "La feria de invierno", "motivo": "m"}
    assert marcada and (datos["cambia"], datos["numero"], datos["fecha"]) == ("si", "7", "2026-12-01")
    listo = campos(d.enviar(ruta, {**datos, "participante": ANA, "compartida": "si"}).texto, "/partida/sesion")
    assert d.enviar(ruta, {**listo, "participante": ANA}).estado == 303 and suya(7).titulo == "La feria de invierno" and suya(7).compartida
    assert d.ver(f"{ruta}&numero=70").estado == 404 and j.ver(ruta).estado == 403 and j.enviar(ruta, {**datos, "csrf": j.csrf()}).estado == 403


def test_un_grupo_se_crea_vacio_y_se_dice_desde_cuando_y_hasta_cuando_esta_cada_uno(w):
    app = montar(w)
    d, j = dentro(app, "directora"), dentro(app, "jugador")
    ruta = f"{B}/partida/grupo{DE_P1}"
    crear = {"csrf": d.csrf(), "que": "crear", "nombre": "Los Faroles", "motivo": "m"}
    assert d.enviar(ruta, {**crear, "nombre": " "}).estado == 400
    suyo = d.enviar(ruta, crear).cabecera("location")
    assert "aviso=grupo_registrado" in suyo and "Nadie todavía" in d.ver(suyo).texto
    assert "aviso=grupo_ya_estaba" in d.enviar(ruta, {**crear, "nombre": "los faroles"}).cabecera("location")
    g = campos(d.ver(suyo).texto, "/partida/grupo", que="miembro")["grupo"]
    estan = lambda: [(x.personaje_id, x.desde_sesion_orden, x.hasta_sesion_orden)  # noqa: E731
                     for y in w.abrir("directora", ambito_id=P1_).grupos() if y.grupo_id == g for x in y.miembros]
    entra = {"csrf": crear["csrf"], "que": "miembro", "grupo": g, "personaje": ANA, "desde": "2", "hasta": "sigue", "motivo": "m"}
    for malo in ({"hasta": "2"}, {"hasta": ""}, {"desde": "x"}, {"personaje": EVA}, {"motivo": " "}):
        assert d.enviar(ruta, {**entra, **malo}).estado == 400, malo
    p = d.enviar(ruta, entra)
    assert p.estado == 200 and textos.AL_REGISTRAR_MIEMBRO in p.texto and not estan()
    confirmar = lambda p: d.enviar(ruta, campos(p.texto, "/partida/grupo"))  # noqa: E731
    assert confirmar(p).estado == 303 and estan() == [(ANA, 2, None)]
    suya = lambda i: {**campos(d.ver(suyo).texto, "/partida/grupo", personaje=i), "que": "miembro", "motivo": "m"}  # noqa: E731
    assert d.enviar(ruta, {**entra, "desde": "4"}).estado == 409 and estan() == [(ANA, 2, None)]                  # estaría dos veces
    assert confirmar(d.enviar(ruta, {**suya(ANA), "hasta": "5"})).estado == 303 and estan() == [(ANA, 2, 5)]
    assert "hasta antes de la 5" in " ".join(a_la_vista(d.ver(suyo).texto).split())
    assert d.ver(f"{ruta}&grupo=grp:no").estado == 404 and j.ver(ruta).estado == 403 and j.enviar(ruta, {**entra, "csrf": j.csrf()}).estado == 403


def test_dos_formularios_abiertos_sobre_la_misma_sesion_no_se_pisan(w):
    app = montar(w)
    d, g, ruta = dentro(app, "directora"), dentro(app, "general"), f"{B}/partida/sesion{DE_P1}"
    suya = lambda: next(s for s in w.abrir("directora", ambito_id=P1_).sesiones() if s.orden == 1)  # noqa: E731
    abre = lambda quien, **que: {**campos(quien.ver(f"{ruta}&numero=1").texto, "/partida/sesion"), "participante": ANA, "motivo": "m", **que}  # noqa: E731
    de_d, de_g, vio = abre(d, titulo="La posada"), abre(g, compartida="si"), suya().version
    assert de_d["version"] == de_g["version"] == vio
    listo = {**campos(d.enviar(ruta, de_d).texto, "/partida/sesion"), "participante": ANA}                 # d ya la ha mirado
    p = g.enviar(ruta, de_g)
    assert p.estado == 200 and g.enviar(ruta, {**campos(p.texto, "/partida/sesion"), "participante": ANA}).estado == 303 and suya().compartida
    antes = w.mundo.almacen.escrituras
    for enviado in (de_d, listo, {**de_d, "version": ""}):                                                # al mirar, al confirmar y sin decir cuál vio
        r = d.enviar(ruta, enviado)
        otra = campos(r.texto, "/partida/sesion")
        leido = " ".join(a_la_vista(r.texto).split())
        assert r.estado == 409 and "ha cambiado desde que lo viste" in leido and "Cómo está ahora" in leido and "Compartida Sí" in leido
        assert (otra["titulo"], otra["motivo"], otra["version"]) == ("La posada", "m", suya().version) and "huella" not in otra
    assert vio != suya().version and w.mundo.almacen.escrituras == antes and suya().titulo == "Sesión 1"
    p = d.enviar(ruta, {**otra, "participante": ANA, "compartida": "si"})
    assert p.estado == 200 and d.enviar(ruta, {**campos(p.texto, "/partida/sesion"), "participante": ANA}).estado == 303
    assert (suya().titulo, suya().compartida) == ("La posada", True)


def test_dos_formularios_abiertos_sobre_el_mismo_miembro_no_se_pisan(w):
    app = montar(w)
    d, g = dentro(app, "directora"), dentro(app, "general")
    grupo_ = w.abrir("directora", ambito_id=P1_).grupos()[0].grupo_id
    ruta = f"{B}/partida/grupo{DE_P1}"
    ana = lambda: next(x for x in w.abrir("directora", ambito_id=P1_).grupos()[0].miembros if x.personaje_id == ANA)  # noqa: E731
    pagina = lambda q: q.ver(f"{ruta}&grupo={grupo_}").texto  # noqa: E731
    abre = lambda q, hasta: {**campos(pagina(q), "/partida/grupo", personaje=ANA), "que": "miembro", "hasta": hasta, "motivo": "m"}  # noqa: E731
    confirma = lambda q, p: q.enviar(ruta, campos(p.texto, "/partida/grupo")).estado  # noqa: E731
    de_d, de_g = abre(d, "3"), abre(g, "5")
    nuevo = {**campos(pagina(d), "/partida/grupo", que="miembro"), "personaje": ANA, "desde": "0", "hasta": "4", "motivo": "m"}      # desde «Añadir a alguien»
    assert d.enviar(ruta, nuevo).estado == 200                                                            # la versión que vio, aunque ya esté
    assert confirma(g, g.enviar(ruta, de_g)) == 303 and ana().hasta_sesion_orden == 5
    for enviado, hasta in ((de_d, "3"), (nuevo, "4")):
        r = d.enviar(ruta, enviado)
        otra = campos(r.texto, "/partida/grupo", personaje=ANA)
        assert r.estado == 409 and "ha cambiado desde que lo viste" in r.texto and "hasta antes de la 5" in " ".join(a_la_vista(r.texto).split())
        assert (otra["hasta"], otra["motivo"], otra["version"]) == (hasta, "m", ana().version) and ana().hasta_sesion_orden == 5
    assert confirma(d, d.enviar(ruta, {**otra, "que": "miembro"})) == 303 and ana().hasta_sesion_orden == 4


def test_por_su_origen_no_se_distingue_una_sesion_que_no_se_ve_de_ninguna(tmp_path):
    def paginas(sesion: int | None) -> list[str]:
        m = Mundo()
        l = Lote("suelto", ambito=P1, nivel="partida", sesion=sesion, doc="suelto")
        l.afirma(l.referir(BRUNO), "pierde", "un remo", l.frase("Bruno pierde un remo"), clave="remo")
        m.lote(l)
        (tmp_path / str(sesion)).mkdir()
        w = Puesto(tmp_path / str(sesion), m)
        w.accesos.vincular(w["directora"], V, w["jugador"], BRUNO, P1_, True, "prueba")
        j = dentro(montar(w), "jugador")
        return [re.sub('name="csrf" value="[0-9a-f]+"', "", j.ver(f"{B}{r}/cronologia{DE_P1}&personaje={BRUNO}&dimension=sesion_origen").texto)
                for r in ("", f"/entidades/{BRUNO}")]
    oculta, ninguna = paginas(3), paginas(None)
    assert oculta == ninguna
    for p in oculta:
        assert "un remo" in p.split("<h2>Sin sesión indicada</h2>")[1] and "<h2>Revelado por la dirección" not in p         # la etiqueta de lo que sí se le reveló, sí


def test_revelar_a_un_personaje_y_anularlo(w):
    app = montar(w)
    d, j = dentro(app, "directora"), dentro(app, "jugador")
    ruta, mirando = f"/revelar/afirmacion/{derive_id('clm', V, 'conoce-nadie')}", f"{DE_P1}&personaje={ANA}"
    assert ruta in d.ver(clm("conoce-nadie") + DE_P1).texto and j.ver(clm("conoce-nadie") + mirando).estado == 404
    segunda = re.search('value="([^"]+)">2: ', d.ver(B + ruta + DE_P1).texto)[1]
    p = d.ver(f"{B}{ruta}{DE_P1}&destinatario={ANA}&en={segunda}").texto
    leido = " ".join(a_la_vista(p).split())
    assert "Ana : lo juega jugador" in leido and "la verdad" in leido and "en la sesión « Sesión 2 »" in leido
    datos = {**campos(p, ruta), "motivo": "se lo cuenta Eva"}
    antes = w.mundo.almacen.escrituras
    for cambio in ({"motivo": ""}, {"destinatario": ""}, {"destinatario": "sesion", "en": ""}, {"destinatario": w["jugador"]}, {"en": "otra"}):
        assert d.enviar(B + ruta + DE_P1, {**datos, **cambio}).estado == 400 and w.mundo.almacen.escrituras == antes, cambio
    assert j.enviar(B + ruta + DE_P1, {**datos, "csrf": j.csrf()}).estado == 403
    assert d.enviar(B + ruta + DE_P1, datos).estado == 303 and j.ver(clm("conoce-nadie") + mirando).estado == 200
    assert "la verdad" in j.ver(f"{B}/revelaciones{mirando}").texto and "Anular" not in j.ver(f"{B}/revelaciones{mirando}").texto
    p = d.ver(f"{B}/revelaciones{DE_P1}").texto
    suya = next(x for x in w.abrir("directora", ambito_id=P1_).revelaciones() if x.nota_es == "se lo cuenta Eva")
    anular = f"/revelaciones/{suya.revelacion_id}/anular"
    datos = campos(p, anular)
    assert d.enviar(B + anular + DE_P1, {**datos, "motivo": " "}).estado == 400 and j.ver(clm("conoce-nadie") + mirando).estado == 200
    assert d.enviar(B + anular + DE_P1, {**datos, "motivo": "aún no"}).estado == 303 and j.ver(clm("conoce-nadie") + mirando).estado == 404


def test_revelar_a_un_grupo_dice_a_quien_llega_y_no_vale_si_entra_alguien(w):
    d = dentro(montar(w), "directora")
    ruta = f"/revelar/afirmacion/{derive_id('clm', V, 'conoce-nadie')}"
    g = next(x for x in w.abrir("directora", ambito_id=P1_).grupos())
    segunda = re.search('value="([^"]+)">2: ', d.ver(B + ruta + DE_P1).texto)[1]
    assert d.ver(f"{B}{ruta}{DE_P1}&destinatario={g.grupo_id}").estado == 400                 # sin sesión no llegaría a nadie
    mirar = f"{B}{ruta}{DE_P1}&destinatario={g.grupo_id}&en={segunda}"
    p = d.ver(mirar).texto
    leido = " ".join(a_la_vista(p).split())
    assert "Ana : lo juega jugador" in leido and "Bruno , sin nadie que lo juegue" in leido and "Eva , sin nadie" not in leido
    datos, antes = {**campos(p, ruta), "motivo": "lo leen en voz alta"}, w.mundo.almacen.escrituras
    w.mundo.ok(w.mundo.esc.registrar_membresia(membresia(grupo(P1), EVA, 1, 9)))
    con_eva = w.mundo.almacen.escrituras
    assert d.enviar(B + ruta + DE_P1, {**datos, "huella": ""}).estado == 409
    r = d.enviar(B + ruta + DE_P1, datos)
    assert r.estado == 409 and "Eva , sin nadie" in " ".join(a_la_vista(r.texto).split()) and w.mundo.almacen.escrituras == con_eva > antes
    assert d.enviar(B + ruta + DE_P1, {**campos(r.texto, ruta), "motivo": "lo leen en voz alta"}).estado == 303
    assert "Grupo Compañía" in d.ver(f"{B}/revelaciones{DE_P1}").texto
    leido = " ".join(a_la_vista(d.ver(f"{B}{ruta}{DE_P1}&destinatario=sesion&en={segunda}").texto).split())
    llega = leido.split("A quién llega")[1]                    # lo de antes es el dato, que habla de Bruno
    assert "Participantes de la sesión" in llega and "Ana : lo juega jugador" in llega and "Bruno" not in llega


def test_a_quien_juega_no_se_le_dice_el_numero_de_ninguna_sesion(w):
    """Los huecos dirían cuántas hay que no ve. El título es de quien lo puso: si lleva un número, se deja."""
    app = montar(w)
    d, j = dentro(app, "directora"), dentro(app, "jugador")
    assert "2: Sesión 2" in " ".join(a_la_vista(d.ver(f"{B}/partida{DE_P1}").texto).split())
    con_ana = f"{DE_P1}&personaje={ANA}"
    for ruta in (f"/partida{DE_P1}", f"/partida{con_ana}", f"/revelaciones{con_ana}", f"/entidades/{ANA}{con_ana}", f"/cronologia{con_ana}&dimension=sesion_origen",
                 f"/cronologia{con_ana}&dimension=revelacion"):
        r = j.ver(B + ruta)
        leido = " ".join(a_la_vista(r.texto).split())
        assert r.estado == 200 and not re.search("[0-9]+: Sesión|sesión [0-9]|Sesión [0-9]+ ·", leido), (ruta, leido)
    assert "en la sesión «Sesión 3»" in j.ver(f"{B}/revelaciones{con_ana}").texto             # Ana estuvo
    w.accesos.vincular(w["directora"], V, w["jugador"], BRUNO, P1_, True, "prueba")           # Bruno no estuvo en la 5, donde se le reveló algo
    p = j.ver(f"{B}/revelaciones{DE_P1}&personaje={BRUNO}").texto
    assert "Revelado por la dirección</strong>" in p and "Sesión 5" not in p


def test_la_cronologia_no_dice_cuantas_sesiones_no_se_ven_ni_donde_caen(tmp_path):
    """Bruno ve la 2 y la 4. Lo que se le reveló en las que no ve sale igual si es de una (la 5) que de dos (la 3 y la 5)."""
    def paginas(ocultas: int) -> list[str]:
        m = Mundo()
        for clave, orden in (("ana", 4), ("nadie", 5 if ocultas == 1 else 3)):         # otra, ya en `Mundo`, en la 5
            m.ok(m.esc.apply_revelation(revelacion(P1, [elemento("afirmacion", derive_id("clm", V, f"conoce-{clave}"))],
                                                   Destinatario(tipo="personaje", id=BRUNO), orden)))
        (tmp_path / str(ocultas)).mkdir()
        w = Puesto(tmp_path / str(ocultas), m)
        w.accesos.vincular(w["directora"], V, w["jugador"], BRUNO, P1_, True, "prueba")
        j = dentro(montar(w), "jugador")
        return [re.sub('name="csrf" value="[0-9a-f]+"', "", j.ver(f"{B}{r}/cronologia{DE_P1}&personaje={BRUNO}&dimension=revelacion").texto)
                for r in ("", f"/entidades/{BRUNO}")] + [re.sub('name="csrf" value="[0-9a-f]+"', "", j.ver(f"{B}/revelaciones{DE_P1}&personaje={BRUNO}").texto)]
    una, dos = paginas(1), paginas(2)
    assert una == dos
    *cronologias, lista = una
    donde = [lista.index(x) for x in ("«Sesión 4»", "«Sesión 2»", "Revelado por la dirección</strong>")]
    assert donde == sorted(donde) and "en la sesión" not in lista[donde[2]:].split("</section>")[0]                  # lo que no dice sesión, lo último
    for p in cronologias:
        assert "que no ves" not in p and p.count("<h2>Revelado por la dirección</h2>") == 1
        antes, despues = p.split("<h2>Revelado por la dirección</h2>")
        assert "<h2>Sesión 2</h2>" in antes and "<h2>Sesión 4</h2>" in antes and "<h2>" not in despues and despues.count("<li>") == 2


def test_una_correccion_se_ensena_y_solo_se_confirma_lo_que_se_vio(w):
    d, rumor = dentro(montar(w), "directora"), derive_id("clm", V, "rumor")
    suyo, eva, antes = f"{B}/corregir/afirmacion/{rumor}{DE_P1}", f"{B}/corregir/entidad/{EVA}{DE_P1}", w.mundo.almacen.escrituras
    q = lambda: w.abrir("directora", ambito_id=P1_)  # noqa: E731
    for malo in ("&que=otra&valor=x", "&que=polaridad&valor=x"):
        assert d.ver(suyo + malo).estado == 400, malo
    r = d.ver(f"{B}/corregir/entidad/{ANA}{DE_P1}&que=retirar")            # Ana es de la bóveda, que no dirige
    assert r.estado == 409 and "Lo que cambiaría" not in r.texto
    editar, retirar = (d.ver(f"{suyo}&que={x}").texto for x in ("polaridad&valor=negativa", "retirar"))
    assert "Cambiaría su contenido o sus citas" in editar and "Dejaría de estar publicado" in retirar and "roba" in retirar
    editar, retirar = ({**campos(x, "/corregir/"), "motivo": "se leyó mal"} for x in (editar, retirar))
    for malo, estado in (({"motivo": " "}, 400), ({"huella": ""}, 409), ({"huella": "otra"}, 409), ({"valor": "afirmativa"}, 409)):
        assert d.enviar(suyo, {**editar, **malo}).estado == estado, malo
    assert w.mundo.almacen.escrituras == antes and q().afirmacion(rumor).polarity == "afirmativa"
    r = d.enviar(suyo, editar)
    assert r.estado == 200 and "Cambiada. Consta en" in r.texto and "Cambia su contenido o sus citas" in r.texto and q().afirmacion(rumor).polarity == "negativa"
    antes = w.mundo.almacen.escrituras
    r = d.enviar(suyo, retirar)                                            # lo que se vio al ir a retirarla ya no es lo que hay
    assert r.estado == 409 and "ha cambiado desde que lo viste" in r.texto and w.mundo.almacen.escrituras == antes
    r = d.enviar(suyo, {**campos(r.texto, "/corregir/"), "motivo": "era de otra partida"})
    assert r.estado == 200 and "Retirada. Consta en" in r.texto and "Deja de estar publicado" in r.texto and d.ver(clm("rumor") + DE_P1).estado == 404
    assert d.ver(f"{B}/correcciones{DE_P1}").texto.count("era de otra partida") == 1
    datos = {**campos(d.ver(f"{eva}&que=nombre&valor=Eva%20la%20Roja").texto, "/corregir/"), "motivo": "m"}
    v = w.ordenes.editar_entidad(w["directora"], V, P1_, EVA, "m", nombre="Eva la Parda")
    w.ordenes.editar_entidad(w["directora"], V, P1_, EVA, "m", nombre="Eva la Parda", huella=v.huella)        # otra persona, entretanto
    r = d.enviar(eva, datos)
    assert r.estado == 409 and "Eva la Parda" in r.texto and q().ficha(EVA).preferred_label == "Eva la Parda"
    assert d.enviar(eva, {**campos(r.texto, "/corregir/"), "motivo": "m"}).estado == 200 and q().ficha(EVA).preferred_label == "Eva la Roja"


def test_repetir_una_revelacion_que_no_lo_abrio_todo_dice_solo_lo_del_nucleo(w):
    """Al mirar y al confirmar: el texto tal cual, una vez, y sin a quién llega. A quien no ve el otro registro no se le dice nada."""
    nombre = dos_nombres(w.mundo)
    w.lectura.publicado(V)                                     # sin esperar a que caduque lo ya leído
    app = montar(w)
    d, g, s = dentro(app, "directora"), dentro(app, "general"), sesion_id(V, P1_, 2)
    ruta = f"/revelar/nombre/{nombre.id}"
    orden, mirar = f"{B}{ruta}{DE_P1}&sub={quote(nombre.subclave)}", f"&destinatario={BRUNO}&en={s}"
    p = d.ver(orden + mirar).texto
    assert d.enviar(orden, {**campos(p, ruta), "motivo": "se lo presentan"}).estado == 303
    antes = w.mundo.almacen.escrituras
    for r in (g.ver(orden + mirar), g.enviar(orden, {"csrf": g.csrf(), "destinatario": BRUNO, "en": s, "motivo": "m", "huella": "h"})):
        error = re.search(r'<div class="error" role="alert">(.*?)</div>', r.texto, re.S)[1]
        assert r.estado == 409 and " ".join(a_la_vista(error).split()) == RevelacionNoAdmitida.mensaje_es and "A quién llega" not in r.texto
    otra = d.ver(orden + mirar)
    assert otra.estado == 200 and RevelacionNoAdmitida.mensaje_es not in otra.texto and w.mundo.almacen.escrituras == antes


def test_a_quien_retira_no_se_le_menciona_lo_que_no_ve(w):
    """Una nota de otra persona sobre Eva y un hecho suyo que alguien denegó. Se buscan marcas, y no palabras que pueda decir la página."""
    for doc, nivel, marca in (("nota", "usuario", oculto(417)), ("apunte", "partida", oculto(418))):
        l = Lote(doc, ambito=P1, nivel=nivel, sesion=1, doc=doc)
        l.afirma(l.referir(EVA), "teme_a", marca, l.frase(f"Eva teme a {marca}"), clave=doc)
        w.mundo.lote(l)
    w.lectura.publicado(V)
    d, ruta = dentro(montar(w), "directora"), f"{B}/corregir/entidad/{EVA}{DE_P1}"
    assert {*ocultos_en(d.ver(clm("apunte") + DE_P1).texto)} == {oculto(418)}                              # si no, no se prueba nada
    corregir(w.mundo, "cambiar_visibilidad", [derive_id("clm", V, "apunte")], {"nivel": "denegado"}, f"que no lo lea nadie: {oculto(419)}")
    w.lectura.publicado(V)
    p = d.ver(f"{ruta}&que=retirar").texto
    r = d.enviar(ruta, {**campos(p, "/corregir/"), "motivo": "era de otra partida"})
    suyas = d.ver(f"{B}/correcciones{DE_P1}").texto
    assert r.estado == 200 and "Retirada. Consta en" in r.texto and suyas.count("era de otra partida") == 1
    avisos = [i for (e, _, i), x in w.mundo.almacen.nodos.items() if e == M.AVISO and x["clase"] == "sin_verlo"]
    assert avisos                                              # el escritor ha dejado dicho que tocó algo que ella no ve
    for x in (p, r.texto, suyas, d.ver(f"{B}/avisos{DE_P1}").texto):
        assert (ocultos_en(x), [i for i in avisos if i in x], textos.ORDEN_SIN_VERLO in html.unescape(x)) == ([], [], False)


def test_unir_dos_entidades_solo_se_puede_mirar(w):
    d, eva, antes = dentro(montar(w), "directora"), f"{B}/corregir/entidad/{EVA}{DE_P1}", w.mundo.almacen.escrituras
    assert BRUNO in d.ver(f"{eva}&que=fusion&busca=bru").texto
    p = d.ver(f"{eva}&que=fusion&valor={BRUNO}").texto
    assert "todavía no disponible" in p and not re.search('method="post" action="[^"]*/corregir/', p)
    assert d.enviar(eva, {"csrf": d.csrf(), "que": "fusion", "valor": BRUNO, "motivo": "m", "huella": "x"}).estado == 409
    assert w.mundo.almacen.escrituras == antes


def dos_que_son_una(m) -> tuple[str, str]:
    """Telma y Zenobia, de niveles que no se comparan: al unirlas, lo que se dice de Zenobia quedaría sin clasificar."""
    l = Lote("dos", ambito=P1, nivel="partida", doc="dos")
    zenobia, telma = l.entidad("Zenobia", e := l.frase("Zenobia ríe de noche")), l.entidad("Telma", l.frase("Telma calla"))
    l.afirma(zenobia, "rie", "de noche", e, clave="rie")
    m.lote(l)
    corregir(m, "cambiar_visibilidad", [zenobia], {"nivel": "referencia"}, "no se compara con el de la partida")
    return telma, zenobia


def test_unir_ensena_lo_que_no_se_une_y_revelarlo_es_otra_casilla_que_vuelve_a_mirar(w):
    telma, zenobia = dos_que_son_una(w.mundo)
    w.lectura.publicado(V)                                     # sin esperar a que caduque lo ya leído
    d, antes = dentro(montar(w), "directora"), w.mundo.almacen.escrituras
    ruta = f"{B}/corregir/entidad/{telma}{DE_P1}"
    aparte, revelando = (d.ver(f"{ruta}&que=fusion&valor={zenobia}{x}").texto for x in ("", "&revela=si"))
    leido, otro = (" ".join(a_la_vista(x).split()) for x in (aparte, revelando))
    assert "No se unirían" in leido and "Se revelaría" not in leido and "Quedaría esta" not in leido
    assert re.search("No se unirían (Telma y Zenobia|Zenobia y Telma) Seguirían siendo dos", leido)
    assert "Se revelaría" in otro and "No se unirían" not in otro and "Quedaría esta" in otro
    quedan = otro.split("hasta que alguien lo clasifique o deshaga el cambio")[1]
    assert "Zenobia" in quedan and "de noche" in quedan
    casilla = '<input id="revela" type="checkbox" name="revela" value="si"'
    assert casilla + ">" in aparte and casilla + " checked>" in revelando
    for x in (aparte, revelando):
        assert "Nada de lo publicado cambiaría" not in x and "Es solo una vista previa" in x and not re.search('method="post" action="[^"]*/corregir/', x)
    v = w.ordenes.fusionar(w["directora"], V, P1_, telma, [zenobia], "m", revela_identidad=True)
    datos = {"csrf": d.csrf(), "que": "fusion", "valor": zenobia, "motivo": "m", "huella": v.huella}
    r, sin_marcar = d.enviar(ruta, {**datos, "revela": "si"}), d.enviar(ruta, datos)     # la huella es la de lo marcado, y de nada más
    assert r.estado == 409 and SoloVistaPrevia.mensaje_es in r.texto and "Se revelaría" in r.texto
    assert sin_marcar.estado == 409 and VistaCambiada.mensaje_es in sin_marcar.texto and w.mundo.almacen.escrituras == antes


def con_una_propuesta(m) -> None:
    """El texto dice que quienes estaban en la sesión 2 se enteraron: lo decide la dirección."""
    l = Lote("dos", ambito=P1, nivel="partida", sesion=2, doc="dos")
    e, dicho = l.frase("Bruno esconde el mapa roto", nivel="secreto"), l.frase("Todos lo oyen")
    l.afirma(l.referir(BRUNO), "esconde", "el mapa roto", e, clave="roto")
    l.propone([{"tipo": "afirmacion", "id": derive_id("clm", V, "roto")}], {"tipo": "participantes_sesion", "resolution": "resuelta"}, dicho)
    m.lote(l)


def test_una_propuesta_se_acepta_viendo_antes_a_quien_llega(w):
    con_una_propuesta(w.mundo)
    app = montar(w)
    d, j, lista = dentro(app, "directora"), dentro(app, "jugador"), f"{B}/revelaciones{DE_P1}"
    x, = w.abrir("directora", ambito_id=P1_).propuestas()
    suya, ve = f"{B}/propuestas/{x.propuesta_id}{DE_P1}", lambda: j.ver(f"{clm('roto')}{DE_P1}&personaje={ANA}").estado == 200
    p = d.ver(lista).texto
    assert "en la sesión « Sesión 2 »" in a_la_vista(p) and 'name="aceptar" value="si"' not in p
    p = d.ver(f"{lista}&propuesta={x.propuesta_id}").texto
    assert "Ana : lo juega jugador" in " ".join(a_la_vista(p).split())
    datos, antes = {**campos(p, "/propuestas/", aceptar="si"), "motivo": "lo oyeron"}, w.mundo.almacen.escrituras
    for malo, estado in (({"motivo": ""}, 400), ({"aceptar": "x"}, 400), ({"huella": ""}, 409)):
        assert d.enviar(suya, {**datos, **malo}).estado == estado, malo
    assert w.mundo.almacen.escrituras == antes
    w.accesos.vincular(w["directora"], V, w["general"], ANA, P1_, True, "m")                  # ahora también la juega otra persona
    r = d.enviar(suya, datos)
    leido = " ".join(a_la_vista(r.texto).split())
    assert r.estado == 409 and "ha cambiado desde que lo viste" in leido and "lo juegan" in leido and not ve()
    assert d.enviar(suya, {**campos(r.texto, "/propuestas/", aceptar="si"), "motivo": "lo oyeron"}).estado == 303 and ve()
    assert not w.abrir("directora", ambito_id=P1_).propuestas()


def test_un_documento_se_ensaya_antes_de_pasarlo_a_otro_ambito(w):
    g = dentro(montar(w), "general")
    doc, de_p2 = derive_id("doc", V, "diario2"), f"?ambito={P2_}"
    ruta = f"{B}/documentos/{doc}/ambito{de_p2}"
    suyo = lambda: w.lectura.publicado(V).nodo("S9KDocumento", doc)["ambito_id"]  # noqa: E731
    datos = {**campos(g.ver(ruta).texto, "/ambito"), "destino": R, "motivo": "era de todos"}
    p = g.enviar(ruta, datos)
    huella = re.search('name="huella" value="([^"]+)"', p.texto)[1]
    assert p.estado == 200 and "Deja este ámbito" in p.texto and suyo() == P2_
    assert g.enviar(ruta, {**datos, "huella": "otra"}).estado == 409 and suyo() == P2_
    p = g.enviar(ruta, {**datos, "huella": huella})
    assert p.estado == 200 and "ha pasado a" in p.texto and suyo() == R


def test_crear_una_partida_la_hace_quien_administra_y_despues_se_da_acceso(w):
    app = montar(w)
    a, ruta = dentro(app, "administradora"), f"/administracion/ambitos/{V}/{R}"
    datos = {**campos(a.ver(ruta).texto, ruta), "nombre": "Las Marismas", "motivo": "empieza en enero"}
    assert datos["nivel"] == "campana" and a.enviar(ruta, {**datos, "nombre": " "}).estado == 400
    p = a.enviar(ruta, datos)
    assert p.estado == 200 and "Las Marismas" in p.texto
    nuevo = re.search(f"/administracion/accesos/{w['general']}/{V}/([^\"]+)", p.texto)[1]
    assert a.ver(f"/administracion/accesos/{w['general']}/{V}/{nuevo}").estado == 200
    assert a.enviar(ruta, {**datos, "nombre": "LAS MARISMAS"}).estado == 409
    general = dentro(app, "general")
    assert general.ver(ruta).estado == 403 and general.enviar(ruta, {**datos, "csrf": general.csrf()}).estado == 403
