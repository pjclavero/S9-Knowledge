"""Las órdenes desde la web: primero se enseña lo que cambia y solo se aplica lo que se ha enseñado. Lo que cada orden hace y a quién
se le permite está en `test_ordenes`; aquí, que las pantallas no se lo saltan."""
from __future__ import annotations

import html
import re
from urllib.parse import quote, unquote

import pytest
from escritor_fabrica import decision

from http_cliente import a_la_vista, campos, montar
from mundo import ANA, EVA, P1, P1_, R, V, Destinatario, Lote, Mundo, corregir, derive_id, elemento, ent, revelacion
from ocultaciones import COMPRA, DAMA, RETOCADO, SECRETO, abierta_de_una_nota, confesion, cuaderno, dama, enlaces_iguales, hecho_copiado, identidad_copiada
from ocultaciones import cerrado_siendo_uno, contado, contado_que_espera, ocultar_pasaje, oculto, ocultos_en, siendo_uno
from puesto import CASI, Puesto
from s9k_contrato.comun import subclave_texto
from s9k_integracion.escritor import modelo as M
from s9k_web.proyeccion import Proyeccion
from s9k_web import textos
from test_http_lectura import dentro
from test_ordenes import perder

B = f"/bovedas/{V}"
DE_P1 = f"?ambito={P1_}"


@pytest.fixture
def w(tmp_path):
    return Puesto(tmp_path, Mundo())


def publicado(w) -> int:
    return w.lectura.publicado(V).revision


def test_una_cita_cerrada_cuyo_documento_no_ve_quien_ordena_no_lo_enlaza_ni_lo_nombra(w, monkeypatch):
    hecho, sin_cita = derive_id("clm", V, "rumor"), Proyeccion.sin_cita
    l = Lote("carta reservada", ambito=P1, nivel="partida", doc="carta reservada")
    cita = l.frase("Eva cerró la puerta del molino")
    l.afirma(l.referir(EVA), "cierra", "la puerta", cita, clave="puerta")
    w.mundo.lote(l)
    w.lectura.publicado(V)
    d, ver = dentro(montar(w), "directora"), f"{B}/clasificar/afirmacion/{hecho}{DE_P1}&nivel=partida"
    monkeypatch.setattr(Proyeccion, "sin_cita", lambda p, abiertas, afectados=(), por=None: sin_cita(p, {hecho: [cita]}))
    trozo = lambda: re.search(r"<h3>Quedaría abierto, pero no se vería.*?</ul>", d.ver(ver).texto, re.S)[0]  # noqa: E731
    assert "molino" in (antes := trozo()) and l.doc in antes and "su documento" in antes
    monkeypatch.setattr(Proyeccion, "documento_de", lambda p, i: None)
    assert "molino" in (sin := trozo()) and l.doc not in sin and "documento" not in sin and "href" not in sin


def test_cambiar_la_visibilidad_y_deshacerlo_desde_su_pagina(w):
    app = montar(w)
    d, j = dentro(app, "directora"), dentro(app, "jugador")
    rumor = derive_id("clm", V, "rumor")
    suya, ruta = f"{B}/afirmaciones/{rumor}{DE_P1}", f"/clasificar/afirmacion/{rumor}"
    assert ruta in d.ver(suya).texto and ruta not in j.ver(suya).texto
    p = d.ver(f"{B}{ruta}{DE_P1}&nivel=secreto").texto
    datos = campos(p, ruta)
    assert "Si lo dejas en «Secreto»" in a_la_vista(p) and d.ver(f"{B}{ruta}{DE_P1}&nivel=inventado").estado == 400
    antes = publicado(w)
    r = d.enviar(f"{B}{ruta}{DE_P1}", {**datos, "motivo": " "})
    assert r.estado == 400 and "Escribe el motivo" in r.texto and publicado(w) == antes and j.ver(suya).estado == 200
    assert j.enviar(f"{B}{ruta}{DE_P1}", {**datos, "csrf": j.csrf(), "motivo": "m"}).estado == 403 and publicado(w) == antes
    assert "Hecho" in d.enviar(f"{B}{ruta}{DE_P1}", {**datos, "motivo": "aún no se sabe"}).texto
    assert j.ver(suya).estado == 404                           # ya, sin esperar a que caduque lo leído
    p = d.ver(suya).texto
    assert "aún no se sabe" in p
    deshacer = "/correcciones/" + re.search(r'/correcciones/([^/"?]+)/deshacer', p)[1] + "/deshacer"
    p = d.ver(f"{B}{deshacer}{DE_P1}").texto
    datos = campos(p, deshacer)
    assert "de «Secreto» a «Partida»" in a_la_vista(p)
    r = d.enviar(f"{B}{deshacer}{DE_P1}", {**datos, "huella": "otra", "motivo": "m"})
    assert r.estado == 409 and j.ver(suya).estado == 404
    assert d.enviar(f"{B}{deshacer}{DE_P1}", {**datos, "motivo": "me equivoqué"}).estado == 303 and j.ver(suya).estado == 200


def test_cerrar_un_documento_ensena_lo_que_se_cierra_con_el(w):
    l = Lote("posada", doc="posada")
    l.afirma(l.referir(ANA), "esconde", "un mapa", l.frase("Ana esconde un mapa en la posada"), clave="posada-mapa")
    w.mundo.lote(l)
    w.lectura.publicado(V)                                     # sin esperar a que caduque lo ya leído
    app = montar(w)
    g, j, ruta = dentro(app, "general"), dentro(app, "jugador"), f"/clasificar/documento/{l.doc}"
    mapa = f"{B}/afirmaciones/{derive_id('clm', V, 'posada-mapa')}"
    p = g.ver(f"{B}{ruta}?nivel=general").texto                # el que ya tiene: confirmarlo también es cerrarlo
    assert textos.CONFIRMA_DOCUMENTO in html.unescape(p) and "no queda más reservado" not in p
    assert g.enviar(B + ruta, {**campos(p, ruta), "motivo": "m", "vista": ""}).estado == 409
    p = g.ver(f"{B}{ruta}?nivel=secreto").texto
    datos = {**campos(p, ruta), "motivo": "m"}
    assert "También se cierra" in p and "Ana esconde un mapa en la posada" in p
    for vista in ("", "otra"):
        assert g.enviar(B + ruta, {**datos, "vista": vista}).estado == 409 and j.ver(mapa).estado == 200
    assert g.enviar(B + ruta, datos).estado == 200 and j.ver(mapa).estado == 404


@pytest.mark.parametrize("nivel_suyo, dicho", [("secreto", "Secreto"), ("futuro", "Futuro")])
def test_al_abrir_a_direccion_un_documento_reservado_se_dice_que_lo_publico_sigue_a_la_vista_y_como_cerrarlo_todo(w, nivel_suyo, dicho):
    docs = {}
    for nombre, publica in (("dos", True), ("tres", True), ("sin nada público", False)):
        l = Lote(nombre, doc=nombre)
        l.afirma(l.referir(ANA), "teme", f"lo {nombre}", l.frase(f"Ana teme lo {nombre}", nivel=nivel_suyo))
        if publica:
            l.afirma(ANA, "cuida", f"lo {nombre}", l.frase(f"Ana cuida lo {nombre}"), clave=f"cuida {nombre}")
        w.mundo.lote(l)
        docs[nombre] = f"/clasificar/documento/{l.doc}"
    w.lectura.publicado(V)                                     # sin esperar a que caduque lo ya leído
    app = montar(w)
    g, j = dentro(app, "general"), dentro(app, "jugador")

    def ver(nombre, nivel):
        return g.ver(f"{B}{docs[nombre]}?nivel={nivel}").texto

    def se_lee(nombre):
        return j.ver(f"{B}/afirmaciones/{derive_id('clm', V, f'cuida {nombre}')}").estado == 200
    for nombre in docs:                                        # también si no tiene nada público: que faltara lo diría
        assert [textos.ABRIR_A_DIRECCION.format(dicho) in html.unescape(ver(nombre, n)) for n in ("director", nivel_suyo, "general")] == [
            True, False, False]
    # Y es verdad lo que dice.
    assert se_lee("dos") and se_lee("tres")
    for nombre, nivel, sigue in (("dos", "director", True), ("tres", nivel_suyo, False)):
        assert g.enviar(B + docs[nombre], {**campos(ver(nombre, nivel), docs[nombre]), "motivo": "m"}).estado == 200
        assert se_lee(nombre) == sigue


def test_cerrar_un_nombre_ensena_donde_se_lee(w):
    dama(w.mundo)
    w.lectura.publicado(V)                                     # sin esperar a que caduque lo ya leído
    app = montar(w)
    g, j = dentro(app, "general"), dentro(app, "jugador")
    ruta, sub = f"/clasificar/nombre/{DAMA}", "?sub=" + quote(subclave_texto("la Dama Gris"))
    p = g.ver(f"{B}{ruta}{sub}&nivel=secreto").texto
    datos = {**campos(p, ruta), "motivo": "m"}
    assert "Ana busca a la Dama Gris por los tejados" in p and len([k for k in datos if k.startswith("pieza-")]) >= 2
    assert g.enviar(f"{B}{ruta}{sub}", {**datos, "vista": "otra"}).estado == 409
    assert "Dama Gris" in j.ver(f"{B}/entidades/{ANA}").texto
    assert g.enviar(f"{B}{ruta}{sub}", datos).estado == 200
    assert "Dama Gris" not in j.ver(f"{B}/entidades/{ANA}").texto and "No hay resultados" in j.ver(f"{B}/buscar?q=dama").texto


def test_lo_que_espera_se_decide_por_documento_o_por_fragmento(w):
    cuaderno(w.mundo, 1)
    ocultar_pasaje(w.mundo)
    cuaderno(w.mundo, 2, COMPRA)
    w.lectura.publicado(V)                                     # sin esperar a que caduque lo ya leído
    app = montar(w)
    d, j = dentro(app, "directora"), dentro(app, "jugador")
    visto = lambda: j.ver(f"{B}/entidades/{ent('Nora')}{DE_P1}").texto  # noqa: E731
    p = d.ver(f"{B}/avisos{DE_P1}").texto
    aviso = re.search(r'/avisos/[^/"?]+', p)[0]
    p = d.ver(f"{B}{aviso}{DE_P1}").texto
    datos = {**campos(p, aviso), "nivel": "partida", "motivo": "ya no dice lo mismo"}
    assert COMPRA in p and RETOCADO in p and COMPRA not in visto()
    assert d.enviar(f"{B}{aviso}{DE_P1}", {**datos, "vista": "otra"}).estado == 409 and COMPRA not in visto()
    p = d.enviar(f"{B}{aviso}{DE_P1}", datos).texto
    assert "Sigue oculto" in p and COMPRA in visto() and RETOCADO not in visto()          # eso, mirándolo aparte
    fragmentos = f"/documentos/{derive_id('doc', V, 'cuaderno')}/fragmentos"
    p = d.ver(f"{B}{fragmentos}{DE_P1}&solo=por-decidir").texto
    assert RETOCADO in p and COMPRA not in p
    uno = re.search(re.escape(fragmentos) + r'/[^"?]+', p)[0]
    datos = campos(d.ver(f"{B}{uno}{DE_P1}").texto, uno)
    datos |= {k: "partida" for k in datos if k.startswith("pieza-")} | {"motivo": "tampoco"}
    assert d.enviar(f"{B}{uno}{DE_P1}", {**datos, "pieza-0": "pendiente_clasificacion"}).estado == 400 and RETOCADO not in visto()
    assert d.enviar(f"{B}{uno}{DE_P1}", datos).estado == 200 and RETOCADO in visto() and SECRETO not in visto()
    assert "Documentos con algo en espera" not in d.ver(f"{B}/avisos{DE_P1}").texto


def test_las_pantallas_dicen_que_falta_clasificar_un_documento_y_quien_deja_de_leer_algo(w):
    app, doc = montar(w), derive_id("doc", V, "cartas")
    d = dentro(app, "directora")
    suyo = f"/clasificar/documento/{doc}"
    p = d.ver(f"{B}/avisos{DE_P1}").texto
    assert suyo in p and textos.SIN_CLASIFICAR in p
    for ruta in (suyo, f"/documentos/{doc}"):
        assert textos.SIN_CLASIFICAR in d.ver(f"{B}{ruta}{DE_P1}").texto
    cita, = (r["id"] for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.EVIDENCIA and r["cita"] == "Bruno conoce la verdad")
    p = d.ver(f"{B}/clasificar/evidencia/{cita}{DE_P1}&documento={doc}&nivel=partida").texto
    assert "Seguiría sin leerse" in p and "Falta abrir: documento" in p and textos.LO_QUE_VES in p
    w.mundo.ok(w.mundo.esc.apply_revelation(revelacion(P1, [elemento("entidad", EVA)], Destinatario(tipo="personaje", id=ANA), 2)))
    w.lectura.publicado(V)
    p = d.ver(f"{B}/clasificar/entidad/{EVA}{DE_P1}&nivel=denegado").texto
    assert "Dejaría de leerse lo que se había revelado" in p and "Con ella dejarían de leerse también sus nombres" in p and textos.LO_QUE_VES in p
    # Conste siempre: que solo saliera a veces diría que hay otra cita.
    for nivel in ("partida", "secreto", "denegado"):
        assert textos.LO_QUE_VES in d.ver(f"{B}/clasificar/afirmacion/{derive_id('clm', V, 'traicion')}{DE_P1}&nivel={nivel}").texto


def test_lo_que_se_abre_y_no_se_vera_se_ensena_antes_de_confirmar(w):
    doc, cita, hecho = confesion(w.mundo)
    w.lectura.publicado(V)
    d, ruta, suya = dentro(montar(w), "directora"), f"/clasificar/afirmacion/{hecho}", f"/clasificar/evidencia/{cita}"
    antes, no_se_ve = publicado(w), "Quedaría abierto, pero no se vería"
    p = d.ver(f"{B}{ruta}{DE_P1}&nivel=partida").texto
    enlace = html.unescape(re.search(rf'href="([^"]*{suya}[^"]*)"', p)[1])
    assert no_se_ve in p and "Eva confiesa que apagó el faro" in d.ver(enlace).texto
    fragmentos = html.unescape(re.search(rf'href="([^"]*/documentos/{doc}/fragmentos[^"]*)"', p)[1])       # quizá los cierren ellos
    assert "abre también su fragmento y, si alguien lo cerró, su documento" in p and "Eva confiesa que apagó el faro" in d.ver(fragmentos).texto
    assert no_se_ve not in d.ver(f"{B}{ruta}{DE_P1}&nivel=secreto").texto
    datos = {**campos(p, ruta), "motivo": "m"}
    assert d.enviar(f"{B}{ruta}{DE_P1}", {**datos, "vista": ""}).estado == 409 and publicado(w) == antes
    assert "Queda abierto, pero no se ve" in d.enviar(f"{B}{ruta}{DE_P1}", datos).texto and publicado(w) > antes
    corregir(w.mundo, "cambiar_visibilidad", [hecho], {"nivel": "secreto"}, "otra vez")
    w.lectura.publicado(V)
    trozo = next(v for v in w.ordenes.fragmentos(w["directora"], V, P1_, doc)).fragmento.elemento.id
    uno, antes = f"/documentos/{doc}/fragmentos/{trozo}", publicado(w)
    datos = campos(d.ver(f"{B}{uno}{DE_P1}").texto, uno) | {"pieza-2": "partida", "motivo": "m"}       # el hecho sí; su cita, no
    r = d.enviar(f"{B}{uno}{DE_P1}", datos)
    assert r.estado == 409 and no_se_ve in r.texto and publicado(w) == antes
    otra = campos(r.texto, uno)
    assert otra["pieza-2"] == "partida" and otra["sin_cita"]
    assert d.enviar(f"{B}{uno}{DE_P1}", otra).estado == 200 and publicado(w) > antes


def test_un_aviso_de_nivel_se_resuelve_en_su_ambito(w):
    g = dentro(montar(w), "general")
    a = next(a for a in w.abrir("general").avisos() if a.clase == "nivel" and a.ambito_id == R and a.elemento.tipo == "afirmacion")
    ruta = f"/avisos/{a.aviso_id}"
    assert ruta in g.ver(f"{B}/avisos").texto and g.ver(f"{B}{ruta}{DE_P1}").estado == 404
    datos = campos(g.ver(f"{B}{ruta}?nivel=general").texto, ruta)
    assert g.enviar(B + ruta, {**datos, "motivo": "la primera fuente manda"}).estado == 200
    assert ruta not in g.ver(f"{B}/avisos").texto and g.ver(B + ruta).estado == 404


def test_dos_fuentes_que_no_coinciden_se_ensenan_cada_una_con_su_cita_y_se_da_por_visto(w):
    l, VALLE, CRONICA = Lote("otro lugar", doc="otro lugar"), "La tregua se firmó en el Valle", "Ana y Bruno firmaron la tregua en 1302"
    e = l.frase(VALLE)
    tregua = l.entidad("la tregua", e, is_event=True)
    l.eventos.append({"event_id": tregua, "place_entity_id": l.entidad("el Valle", e), "evidence_ids": [e], "decision": decision()})
    w.mundo.lote(l)
    w.lectura.publicado(V)
    g, j = dentro(montar(w), "general"), dentro(montar(w), "jugador")
    a = next(a for a in w.abrir("general").avisos() if a.clase == "contradiccion")
    ruta, suyo = f"/avisos/{a.aviso_id}", f"/clasificar/evento/{a.lugares[0].piezas[0].elemento.id}"
    p, evento = g.ver(B + ruta).texto, g.ver(f"{B}/eventos/{tregua}").texto
    assert "Una fuente lo sitúa en <bdi>el Valle</bdi>; otra, en <bdi>Puerto</bdi>." in g.ver(f"{B}/avisos").texto and "Los dos datos siguen como están" in p
    for x in (p, evento):
        assert x.count(VALLE) == x.count(CRONICA) == 1 and "las fuentes no coinciden" in x and suyo in x
        assert x.index("el Valle</a>") < x.index(VALLE) < x.index("Puerto</a>") < x.index(CRONICA)           # cada uno, con la suya
    assert "la tregua, lugar: el Valle" in g.ver(f"{B}{suyo}").texto
    de_quien_juega = j.ver(f"{B}/eventos/{tregua}").texto
    assert VALLE in de_quien_juega and suyo not in de_quien_juega
    assert g.enviar(B + ruta, {**campos(p, ruta), "motivo": "no se sabe cuál"}).estado == 303 and g.ver(B + ruta).estado == 404


def orden_a_ciegas(w) -> str:
    """La posta, con una cita más reservada dentro. La directora se queda solo con «clasificar»: puede cerrar el documento, y esa cita no la ve."""
    l = Lote("posta", ambito=P1, nivel="general", doc="posta")
    a, b = l.frase("Nilo lleva cartas a la posta"), l.frase(f"Nilo espía para {oculto()}", nivel="referencia")
    nilo = l.entidad("Nilo", a)
    l.afirma(nilo, "lleva", "cartas", a, clave="cartas")
    l.afirma(nilo, "espia_para", oculto(), b, clave="espia")
    w.mundo.lote(l)
    corregir(w.mundo, "cambiar_visibilidad", [l.doc], {"nivel": "general"}, "lo abre otra persona")
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], P1_, ["clasificar"], "prueba")
    w.lectura.publicado(V)                                     # sin esperar a que caduque lo ya leído
    return l.doc


def test_lo_que_una_orden_cambio_sin_verlo_se_da_por_visto_y_no_se_le_dice_a_quien_la_dio(w):
    doc, app = orden_a_ciegas(w), montar(w)
    d, g, j, ruta = dentro(app, "directora"), dentro(app, "general"), dentro(app, "jugador"), f"/clasificar/documento/{doc}"
    de_quien_juega = a_la_vista(j.ver(f"{B}/correcciones{DE_P1}").texto)
    p = d.ver(f"{B}{ruta}{DE_P1}&nivel=partida").texto
    hecho = d.enviar(f"{B}{ruta}{DE_P1}", {**campos(p, ruta), "motivo": "es de la partida"})
    suyas = d.ver(f"{B}/correcciones{DE_P1}").texto
    # Su orden le consta, aunque cambiara algo que no ve. El motivo, texto libre, solo lo lee quien dirige: tampoco ella, que ya no dirige.
    assert hecho.estado == 200 and "es de la partida" not in suyas
    suya, = (x for x in w.abrir("directora", ambito_id=P1_).correcciones() if x.author == "directora")
    deshacer = f"/correcciones/{suya.correction_id}/deshacer"
    assert (suya.op, suya.motivo_es) == ("cambiar_visibilidad", None) and suyas.count(deshacer) == 1
    assert a_la_vista(j.ver(f"{B}/correcciones{DE_P1}").texto) == de_quien_juega and "/deshacer" not in j.ver(f"{B}/correcciones{DE_P1}").texto
    a = next(a for a in w.abrir("general", ambito_id=P1_).avisos() if a.clase == "sin_verlo")
    aviso = f"/avisos/{a.aviso_id}"
    for x in (p, hecho.texto, suyas, d.ver(f"{B}/avisos{DE_P1}").texto):
        assert (ocultos_en(x), a.aviso_id in x, a.ocultacion_es in html.unescape(x)) == ([], False, False)
    assert d.ver(f"{B}{aviso}{DE_P1}").estado == 404
    lista, p = g.ver(f"{B}/avisos{DE_P1}").texto, g.ver(f"{B}{aviso}{DE_P1}").texto
    assert aviso in lista and "Antes de la orden, «Referencia»; después, «Pendiente de clasificar»" in lista
    assert ocultos_en(p) and a.ocultacion_es in p and "fuente nueva" not in p and 'name="nivel"' not in p
    antes, datos = w.mundo.almacen.escrituras, {**campos(p, aviso), "motivo": "está bien así"}
    assert g.enviar(f"{B}{aviso}{DE_P1}", {**datos, "motivo": " "}).estado == 400 and w.mundo.almacen.escrituras == antes
    assert g.enviar(f"{B}{aviso}{DE_P1}", datos).estado == 303 and g.ver(f"{B}{aviso}{DE_P1}").estado == 404
    p = d.ver(f"{B}{deshacer}{DE_P1}").texto
    assert "de directora," in p and "es de la partida" not in p and not ocultos_en(p)
    nivel = lambda: w.mundo.almacen.nodos[(M.DOCUMENTO, V, doc)]["nivel"]  # noqa: E731
    assert nivel() == "partida"
    assert d.enviar(f"{B}{deshacer}{DE_P1}", {**campos(p, deshacer), "motivo": "me equivoqué"}).estado == 303 and nivel() == "general"
    assert deshacer not in d.ver(f"{B}/correcciones{DE_P1}").texto


def test_por_que_se_abrio_lo_de_una_nota_personal_no_sale_en_correcciones(w):
    abierta_de_una_nota(w.mundo, "descripcion")
    corregir(w.mundo, "cambiar_visibilidad", [derive_id("clm", V, "rumor")], {"nivel": "general"}, "lo abre otra persona")
    p = dentro(montar(w), "directora").ver(f"{B}/correcciones{DE_P1}").texto
    assert "lo abre otra persona" in p and "Pelusa" not in p


@pytest.mark.parametrize("orden, datos", [("retractar", {}), ("cambiar_visibilidad", {"nivel": "secreto"})])
def test_una_identidad_que_sigue_igual_por_lo_que_se_decidio_de_otra_se_avisa_y_se_da_por_vista(w, orden, datos):
    copia, gala = identidad_copiada(w.mundo, orden, datos)
    suyas = lambda: [r for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.EQUIVALENCIA and gala in r["entidades"]]  # noqa: E731
    w.lectura.publicado(V)
    app = montar(w)
    d, j = dentro(app, "directora"), dentro(app, "jugador")
    avisos = lambda: [a for a in w.abrir("directora", ambito_id=P1_).avisos() if a.clase == "cierre_copiado"]  # noqa: E731
    a, = avisos()
    assert [x.elemento.id for x in a.afectados] == [copia] and "Gala" in a.texto_es and "son la misma identidad" in a.texto_es
    aviso, lista = f"/avisos/{a.aviso_id}", d.ver(f"{B}/avisos{DE_P1}").texto
    p = d.ver(f"{B}{aviso}{DE_P1}").texto
    assert aviso in lista and "Cerrado o retirado con una orden que no lo nombraba" in lista and a.texto_es in lista and j.ver(f"{B}{aviso}{DE_P1}").estado != 200
    assert a.texto_es in p and a.ocultacion_es in p and "fuente nueva" not in p and 'name="nivel"' not in p
    abrir = f"/clasificar/equivalencia_identidad/{copia}"                      # retirada no se puede: no se ofrece
    assert (abrir in p, "quedó retirada" in p) == ((False, True) if orden == "retractar" else (True, False))
    assert orden == "retractar" or d.ver(f"{B}{abrir}{DE_P1}").estado == 200
    antes = suyas()
    assert d.enviar(f"{B}{aviso}{DE_P1}", {**campos(p, aviso), "motivo": "está bien así"}).estado == 303
    assert not avisos() and suyas() == antes and d.ver(f"{B}{aviso}{DE_P1}").estado == 404


@pytest.mark.parametrize("que, titulo", [("evento", "Un acontecimiento quedó cerrado con una orden que no lo nombraba"),
                                         ("fecha", "Una fecha quedó cerrada con una orden que no la nombraba"),
                                         ("entidad", "Una entidad quedó cerrada con una orden que no la nombraba"),
                                         ("retirada", "Una entidad quedó retirada con una orden que no la nombraba")])
def test_el_aviso_de_lo_que_se_cerro_siendo_uno_dice_que_es_y_lleva_a_su_orden_y_a_lo_suyo(w, que, titulo):
    copia, _, orden = cerrado_siendo_uno(w.mundo, que)
    w.lectura.publicado(V)
    d = dentro(montar(w), "directora")
    a, = (a for a in w.abrir("directora", ambito_id=P1_).avisos() if a.clase == "cierre_copiado")
    aviso, deshacer = f"/avisos/{a.aviso_id}", f"/correcciones/{orden}/deshacer"
    clasificar = f"/clasificar/{'evento' if que in ('evento', 'fecha') else 'entidad'}/{copia}"
    assert a.texto_es in d.ver(f"{B}/avisos{DE_P1}").texto
    p = d.ver(f"{B}{aviso}{DE_P1}").texto
    leido, enlaces = " ".join(a_la_vista(p).split()), unquote(html.unescape(p))
    assert titulo in leido and a.texto_es in leido and deshacer in enlaces and "copia=" not in enlaces
    assert (clasificar in enlaces) == (que != "retirada")       # retirada no se puede: no se ofrece
    assert d.ver(f"{B}{deshacer}{DE_P1}").estado == 200 and (que == "retirada" or d.ver(f"{B}{clasificar}{DE_P1}").estado == 200)
    assert d.enviar(f"{B}{aviso}{DE_P1}", {**campos(p, aviso), "motivo": "está bien así"}).estado == 303
    assert d.ver(f"{B}{aviso}{DE_P1}").estado == 404


def test_antes_de_cerrar_o_retirar_lo_que_puede_estar_unido_se_dice_que_vale_para_los_dos(w):
    fiesta, _, _ = siendo_uno(w.mundo, True)
    w.lectura.publicado(V)
    d, solo, los_dos = dentro(montar(w), "directora"), "Cambia solo este elemento", textos.SI_ESTA_UNIDO
    leer = lambda r: " ".join(a_la_vista(r.texto).split())  # noqa: E731
    clasificar = f"/clasificar/evento/{fiesta}"
    r = d.ver(f"{B}{clasificar}{DE_P1}&nivel=secreto")
    assert "vale también para su lugar y su fecha" in leer(r)
    assert los_dos in leer(r) and solo not in leer(r) and "También se cerraría" in leer(r) and "En 1204 se habló de la verbena" in leer(r)
    hecho = leer(d.enviar(f"{B}{clasificar}{DE_P1}", {**campos(r.texto, clasificar), "motivo": "m"}))
    assert "También se ha cerrado" in hecho and "En 1204 se habló de la verbena" in hecho
    una = leer(d.ver(f"{B}/clasificar/entidad/{EVA}{DE_P1}&nivel=secreto"))      # sin otra a la que esté unida se dice igual: no se nota
    assert los_dos in una and solo not in una and "También se cerraría" not in una
    rumor = derive_id("clm", V, "rumor")                     # un hecho también puede estar unido a otro
    for x in (f"entidad/{EVA}", f"afirmacion/{rumor}"):
        assert "retirarlo vale para los dos" in leer(d.ver(f"{B}/corregir/{x}{DE_P1}&que=retirar"))
    otro = leer(d.ver(f"{B}/clasificar/afirmacion/{rumor}{DE_P1}&nivel=secreto"))
    assert los_dos in otro and solo not in otro and "su lugar y su fecha" not in otro


@pytest.mark.parametrize("union", ["la ve", "no la ve", "ninguna"])
def test_que_lo_que_se_cierra_puede_estar_unido_a_otra_cosa_se_dice_igual_lo_este_o_no(w, union):
    suya, otra, _ = siendo_uno(w.mundo, False) if union != "ninguna" else (EVA, None, None)
    if union == "no la ve":
        corregir(w.mundo, "cambiar_visibilidad", [derive_id("doc", V, "Olaya")], {"nivel": "denegado"}, "que no se lea")
    w.lectura.publicado(V)
    vale = w.ordenes.que_abre(w["directora"], V, P1_, elemento("entidad", suya), "secreto").vale_tambien
    assert [x.elemento.id for x in vale] == ([otra] if union == "la ve" else [])                          # si no, no se prueba nada
    d = dentro(montar(w), "directora")
    for nivel in ("partida", "secreto", "denegado"):
        assert d.ver(f"{B}/clasificar/entidad/{suya}{DE_P1}&nivel={nivel}").texto.count(textos.SI_ESTA_UNIDO) == 1


@pytest.mark.parametrize("orden, datos", [("retractar", {}), ("cambiar_visibilidad", {"nivel": "secreto"})])
def test_al_deshacer_se_lee_lo_que_sigue_igual_y_se_recupera_desde_su_aviso(w, orden, datos):
    copia, _ = identidad_copiada(w.mundo, orden, datos)
    w.lectura.publicado(V)
    d, deshacer = dentro(montar(w), "directora"), f"/correcciones/{derive_id('cor', V, orden, 'no lo son')}/deshacer"
    a, = (a for a in w.abrir("directora", ambito_id=P1_).avisos() if a.clase == "cierre_copiado")
    de_su_aviso = lambda: next(x for x in map(html.unescape, re.findall(r'href="([^"]*)"', d.ver(f"{B}/avisos/{a.aviso_id}{DE_P1}").texto))  # noqa: E731
                               if deshacer in unquote(x) and f"copia={copia}" in unquote(x))
    assert "Deshacer la orden y recuperarla" in d.ver(f"{B}/avisos/{a.aviso_id}{DE_P1}").texto and de_su_aviso()
    p = d.ver(f"{B}{deshacer}{DE_P1}").texto
    assert "Siguen cerradas o retiradas por esa orden" in p and f'name="copia" value="{copia}"' in html.unescape(p)
    datos = {**campos(p, deshacer), "motivo": "sí lo son"}
    assert "copia" not in datos                                # sin marcarla no va
    r = d.enviar(f"{B}{deshacer}{DE_P1}", datos)
    assert r.estado == 200 and "Siguen como estaban" in r.texto and "Recuperadas" not in r.texto
    assert "Recuperar lo que sigue igual" in d.ver(f"{B}/correcciones{DE_P1}").texto
    otra = d.enviar(f"{B}{deshacer}{DE_P1}", datos)            # repetida: vuelve a decir la que queda
    assert otra.estado == 409 and "Siguen cerradas o retiradas por esa orden" in otra.texto
    datos = {**campos(d.ver(de_su_aviso()).texto, deshacer), "motivo": "ella también"}
    assert datos["copia"] == copia
    r = d.enviar(f"{B}{deshacer}{DE_P1}", datos)
    assert r.estado == 200 and "Recuperadas" in r.texto and "Siguen como estaban" not in r.texto
    assert "Recuperar lo que sigue igual" not in d.ver(f"{B}/correcciones{DE_P1}").texto
    assert d.enviar(f"{B}{deshacer}{DE_P1}", datos).estado == 409


@pytest.mark.parametrize("lo_ve", [True, False])
def test_antes_y_despues_de_retirar_un_enlace_se_llega_a_los_que_dicen_lo_mismo(w, lo_ve):
    de_todos, de_p1 = enlaces_iguales(w.mundo)
    if not lo_ve:
        corregir(w.mundo, "cambiar_visibilidad", [de_todos], {"nivel": "secreto"}, "no lo sabe la mesa")
    w.lectura.publicado(V)
    d = dentro(montar(w), "directora")
    retirar, cerrar = f"/corregir/equivalencia_identidad/{de_p1}", f"/clasificar/equivalencia_identidad/{de_p1}"

    def dice(p, siguen):
        enlaces = [unquote(html.unescape(x)) for x in re.findall(r'href="([^"]*)"', p)]
        assert (siguen in p, any("/entidades/" in x and f"ambito={R}" in x for x in enlaces)) == (lo_ve, lo_ve)
        assert ("No ves ningún otro enlace que diga lo mismo." in p) is not lo_ve and "Si lo hay y no lo puedes ver, aquí no se dice." in p
        assert "En otras partidas puede haber otros iguales; aquí no se miran." in p                           # siempre: no depende de que los haya
    antes, cierre = d.ver(f"{B}{retirar}{DE_P1}&que=retirar").texto, d.ver(f"{B}{cerrar}{DE_P1}&nivel=secreto").texto
    dice(antes, "seguirían como están")
    dice(cierre, "seguirían como están")
    de_la_raiz = dentro(d.app, "general").ver(f"{B}/clasificar/equivalencia_identidad/{de_todos}?ambito={R}&nivel=secreto").texto
    assert "seguirían como están" in de_la_raiz and "aquí no se miran" not in de_la_raiz                      # desde ella se miran todas
    assert d.enviar(f"{B}{cerrar}{DE_P1}", {**campos(cierre, cerrar), "motivo": "m", "vista": ""}).estado == 409
    r = d.enviar(f"{B}{retirar}{DE_P1}", {**campos(antes, retirar), "motivo": "no son la misma"})
    assert r.estado == 200
    dice(r.texto, "siguen como están")


def test_un_hecho_que_sigue_cerrado_por_lo_que_se_decidio_de_otro_se_avisa_con_la_orden_de_la_que_le_viene(w):
    copia, cierre = hecho_copiado(w.mundo, "cambiar_visibilidad", {"nivel": "secreto"})
    w.lectura.publicado(V)
    d = dentro(montar(w), "directora")
    a, = (x for x in w.abrir("directora", ambito_id=P1_).avisos() if x.clase == "cierre_copiado")
    aviso, deshacer = f"/avisos/{a.aviso_id}", f"/correcciones/{cierre}/deshacer"
    p = d.ver(f"{B}{aviso}{DE_P1}").texto
    assert "Un hecho quedó cerrado con una orden que no lo nombraba" in p and a.texto_es in p and f"/clasificar/afirmacion/{copia}" in p
    assert deshacer in p and d.ver(f"{B}{deshacer}{DE_P1}").estado == 200
    assert d.enviar(f"{B}{aviso}{DE_P1}", {**campos(p, aviso), "motivo": "está bien así"}).estado == 303
    assert d.ver(f"{B}{aviso}{DE_P1}").estado == 404


def test_de_varias_descripciones_iguales_la_ficha_ofrece_la_que_cambiaria(w):
    """Dos secretas de Ana en el mismo ámbito se llaman igual: sale una, y su página enseña esa misma."""
    l = Lote("cripta", nivel="secreto", doc="cripta")
    l.entidad("Ana", x := l.frase("Ana baja cada noche a la cripta"), description_es="Guardiana de la cripta", description_evidence_ids=[x])
    w.mundo.lote(l)
    w.lectura.publicado(V)                                     # sin esperar a que caduque lo ya leído
    g = dentro(montar(w), "general")
    suya, = (v for v in w.abrir("general").nombres_y_descripciones(ANA)
             if v.elemento.tipo == "descripcion" and v.elemento.subclave == "secreto" and v.ambito_id == R)      # la pública es otra cosa
    ofrece = [html.unescape(x) for x in re.findall(r'href="([^"]*/clasificar/descripcion/[^"]*)"', g.ver(f"{B}/entidades/{ANA}").texto)]
    de_la_raiz = [x for x in ofrece if "sub=secreto" in x and (f"ambito={R}" in unquote(x) or "ambito=" not in x)]
    assert len(de_la_raiz) == 1 and suya.texto_es in g.ver(de_la_raiz[0]).texto


def otra_descripcion(m, texto: str = "Barquera de Puerto") -> None:
    """Otra de Ana, pública como «Vecina de Puerto»: en el contrato se llaman igual."""
    l = Lote(texto, doc=texto)
    l.entidad("Ana", x := l.frase(f"De Ana se cuenta: {texto}"), description_es=texto, description_evidence_ids=[x])
    m.lote(l)


def test_antes_de_cerrar_una_descripcion_se_ensenan_las_que_van_con_ella(w):
    otra_descripcion(w.mundo)
    w.lectura.publicado(V)                                     # sin esperar a que caduque lo ya leído
    app, las_dos = montar(w), ("Barquera de Puerto", "Vecina de Puerto")
    g, j, ruta = dentro(app, "general"), dentro(app, "jugador"), f"/clasificar/descripcion/{ANA}"
    suya, = (v for v in w.abrir("general").nombres_y_descripciones(ANA) if v.elemento.tipo == "descripcion" and v.elemento.subclave == "general")
    otra, = {*las_dos} - {suya.texto_es}
    ve = lambda: [x for x in las_dos if x in j.ver(f"{B}/entidades/{ANA}").texto]  # noqa: E731
    igual, p = (g.ver(f"{B}{ruta}?sub=general&nivel={n}").texto for n in ("general", "referencia"))
    assert "También cambia" not in igual and otra not in igual and "solo este elemento" not in igual      # ni que las haya ni que no
    assert "También cambia esta otra descripción" in p and otra in p and "solo este elemento" not in p
    datos = {**campos(p, ruta), "motivo": "m"}
    for vista in ("", campos(igual, ruta)["vista"]):
        assert g.enviar(f"{B}{ruta}?sub=general", {**datos, "vista": vista}).estado == 409 and ve()
    assert g.enviar(f"{B}{ruta}?sub=general", datos).estado == 200 and not ve()


def test_la_ficha_ensena_las_citas_de_una_identidad_y_sin_ellas_no_deja_hueco(w):
    l = Lote("dama", ambito=P1, nivel="partida", doc="dama")
    otra = l.entidad("la Dama", l.frase("La Dama canta en la plaza"))
    w.mundo.lote(l)
    corregir(w.mundo, "fusionar", [EVA, otra], {"superviviente": EVA}, "son la misma")       # sin revelarlo: queda dicho, sin citas
    w.lectura.publicado(V)
    app = montar(w)
    d, j = dentro(app, "directora"), dentro(app, "jugador")
    identidad = lambda n: re.search(r"<h2>Es la misma identidad que</h2>\s*<ul>(.*?)</ul>", n.ver(f"{B}/entidades/{EVA}{DE_P1}").texto, re.S)  # noqa: E731
    dicho = identidad(d)[1]
    assert "la Dama" in dicho and "cita" not in dicho and "<details" not in dicho and identidad(j) is None
    for nombre, nivel, frase in (("carta", "partida", "Eva es la Dama"), ("informe", "secreto", "Bajo la capa de la Dama está Eva")):
        l = Lote(nombre, ambito=P1, nivel=nivel, doc=nombre)
        l.opera("equivalencia", [l.referir(EVA), l.referir(otra)], l.frase(frase))
        w.mundo.lote(l)
    w.lectura.publicado(V)
    dicho = identidad(j)[1]
    assert "1 cita<" in dicho and "Eva es la Dama" in dicho and "capa de la Dama" not in dicho and "capa de la Dama" in identidad(d)[1]
    cita = html.unescape(re.search(r'href="([^"]*/cita/[^"]*)"', dicho)[1])
    assert "Eva es la Dama" in j.ver(cita).texto


def test_si_entretanto_se_ofrece_otra_descripcion_se_vuelve_a_ensenar(w):
    """Con ese nivel no se cierra ninguna más, ni antes ni después: lo único que cambia es cuál se clasifica."""
    g, orden = dentro(montar(w), "general"), f"{B}/clasificar/descripcion/{ANA}?sub=general"
    p = g.ver(f"{orden}&nivel=general").texto
    otra_descripcion(w.mundo, "Alfarera de Puerto")
    w.lectura.publicado(V)
    antes, datos = w.mundo.almacen.escrituras, {**campos(p, "/clasificar/"), "motivo": "m"}
    r = g.enviar(orden, datos)
    assert "Cambia la descripción «<bdi>Vecina de Puerto</bdi>»" in p and "Cambia la descripción «<bdi>Alfarera de Puerto</bdi>»" in r.texto
    assert r.estado == 409 and w.mundo.almacen.escrituras == antes
    assert g.enviar(orden, {**campos(r.texto, "/clasificar/"), "motivo": "m"}).estado == 200


def test_a_quien_sigue_revelado_se_ensena_antes_de_cerrar_y_despues_con_el_enlace_para_anularlo(w):
    _, hecho, rev = contado(w.mundo, reservado=False)
    w.lectura.publicado(V)
    d, ruta = dentro(montar(w), "directora"), f"/clasificar/afirmacion/{hecho}"
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], P1_, sorted({*CASI} - {"dirigir"}), "m")
    p = d.ver(f"{B}{ruta}{DE_P1}&nivel=secreto").texto          # sin dirigir, ni a quién ni con qué
    leido = " ".join(a_la_vista(p).split())
    assert "Seguiría revelado a <bdi>alguien</bdi>; esta orden no se lo quita" in p and "revelado a Ana" not in leido and "una=" not in p
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], P1_, CASI, "m")
    p = d.ver(f"{B}{ruta}{DE_P1}&nivel=secreto").texto
    leido = " ".join(a_la_vista(p).split())
    assert "Seguiría revelado a Ana" in leido and textos.SI_ESTA_UNIDO in leido and "Cambia solo" not in leido
    enlace = html.unescape(re.search(r'href="([^"]*una=[^"]*)"', p)[1])
    una = d.ver(enlace).texto
    assert f"/revelaciones/{rev}/anular" in una and una.count("Anularla") == 1
    datos = {**campos(p, ruta), "motivo": "m"}
    assert d.enviar(f"{B}{ruta}{DE_P1}", {**datos, "vista": ""}).estado == 409
    assert "Sigue revelado a Ana" in " ".join(a_la_vista(d.enviar(f"{B}{ruta}{DE_P1}", datos).texto).split())
    # Una que no existe, como una que no ve: la lista entera, sin decir que falta.
    otra = lambda x: d.ver(f"{B}/revelaciones{DE_P1}&una={x}").texto  # noqa: E731
    assert "Verlas todas" in una and "Verlas todas" not in otra(derive_id("rev", V, "no existe")) and otra("x").count("Anularla") > 1


def test_cerrar_de_una_vez_lo_que_espera_se_para_a_ensenar_a_quien_sigue_revelado(w):
    contado_que_espera(w.mundo)
    w.lectura.publicado(V)
    d = dentro(montar(w), "directora")
    espera, = w.abrir("directora", ambito_id=P1_).esperas()
    aviso = f"/avisos/{espera.aviso_id}"
    orden = f"{B}{aviso}{DE_P1}"
    r = d.enviar(orden, {**campos(d.ver(orden).texto, aviso), "nivel": "secreto", "motivo": "que no conste"})
    datos = campos(r.texto, aviso)
    assert r.estado == 409 and "Seguiría revelado a Ana" in " ".join(a_la_vista(r.texto).split()) and datos["nivel"] == "secreto"
    r = d.enviar(orden, {**datos, "motivo": "que no conste"})
    assert r.estado == 200 and "Sigue revelado a Ana" in " ".join(a_la_vista(r.texto).split())
    assert aviso not in d.ver(f"{B}/avisos{DE_P1}").texto


def test_lo_que_sigue_denegado_enlaza_la_orden_que_habria_que_deshacer(w, monkeypatch):
    hecho, sin_cita = derive_id("clm", V, "rumor"), Proyeccion.sin_cita
    orden = corregir(w.mundo, "cambiar_visibilidad", [hecho], {"nivel": "general"}, "la que consta")
    w.lectura.publicado(V)
    d, ver = dentro(montar(w), "directora"), f"{B}/clasificar/afirmacion/{hecho}{DE_P1}&nivel=partida"
    for ordenes in ([orden], []):                            # lo que diría el escritor
        monkeypatch.setattr(Proyeccion, "sin_cita", lambda p, abiertas, afectados=(), por=None: sin_cita(p, {hecho: []}, (), {hecho: ordenes}))
        # Solo en lo que avisa: más abajo, en la lista de correcciones, la orden enlaza siempre.
        p = re.search(r"<h3>Quedaría abierto, pero no se vería.*?(?=<h[23]|<form|</section>)", d.ver(ver).texto, re.S)[0]
        assert (f"/correcciones/{orden}/deshacer" in p) == ("«denegado»: así no lo lee nadie" in p) == bool(ordenes)
        assert ("No se verá hasta abrir su fuente" in p) is not bool(ordenes)


def test_dar_de_baja_un_documento_se_para_a_ensenar_a_quien_sigue_revelado(w):
    doc, _, _ = contado(w.mundo)
    perder(w, w.mundo.almacen.nodos[(M.DOCUMENTO, V, doc)]["ruta"])
    d, ruta = dentro(montar(w), "directora"), f"/procesamiento/documentos/{doc}"

    def baja(p):
        """Con el formulario de decidir: puede haber otro para procesarlo."""
        suyo = next(x for x in re.findall(r'<form method="post".*?</form>', p, re.S) if ruta in x and 'value="baja"' in x)
        return d.enviar(f"{B}{ruta}{DE_P1}", {**campos(suyo, ruta), "que": "baja", "motivo": "se borró"})
    r = baja(d.ver(f"{B}/procesamiento{DE_P1}").texto)
    assert r.estado == 409 and "Seguiría revelado a Ana" in " ".join(a_la_vista(r.texto).split())
    r = baja(r.texto)
    assert r.estado == 200 and "Documento dado de baja" in r.texto and "Sigue revelado a Ana" in " ".join(a_la_vista(r.texto).split())


def test_el_aviso_de_un_hecho_que_quedo_denegado_no_dice_que_es_ni_ofrece_cambiarlo(w):
    copia, _ = hecho_copiado(w.mundo, "cambiar_visibilidad", {"nivel": "denegado"})
    w.lectura.publicado(V)
    d = dentro(montar(w), "directora")
    a, = (x for x in w.abrir("directora", ambito_id=P1_).avisos() if x.clase == "cierre_copiado")
    aviso = f"/avisos/{a.aviso_id}"
    p = d.ver(f"{B}{aviso}{DE_P1}").texto
    assert ocultos_en(w.mundo.almacen.nodos[(M.AFIRMACION, V, copia)]["contenido"])                       # si no, no se prueba nada
    assert "«denegado»" in p and not ocultos_en(p) and f"/clasificar/afirmacion/{copia}" not in p and "/avisos/" in d.ver(f"{B}/avisos{DE_P1}").texto
    assert d.enviar(f"{B}{aviso}{DE_P1}", {**campos(p, aviso), "motivo": "está bien así"}).estado == 303
