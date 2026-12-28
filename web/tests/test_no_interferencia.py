"""PROPIEDAD CLAVE (B07, PROPUESTA §5.8 y §6.4): lo oculto no cambia NI UN BYTE de ninguna respuesta."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from consultar import diferencias, en_bytes, ids_de
from escritor_fabrica import decision
from mundo import (ANA, CAMPANA, LECTORES, OBRA, P1, P1_, PARTES, PASAJE, PASAJE_CORTO, R, T, V, Accesos, Destinatario, Lote, Mundo, Seleccion, corregir,
                   derive_id, elemento, revelacion, servicio)
from ocultaciones import COMPRA, cuaderno, espera_a_medias, ocultar_pasaje, reservado_por_una_frase, sin_nombre, vaiven
from podar import podar
from puesto import Puesto
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.quien import DE_CONTROL
from s9k_web import NoEncontrado, ServicioLectura, ServicioOrdenes, SinPermiso, textos
from s9k_web.acceso import resolver
from s9k_web.consultas import a_json
from s9k_web.instantanea import Instantaneas


@pytest.fixture(scope="module")
def completo():
    return Mundo()


@pytest.mark.parametrize("nombre", LECTORES)
def test_lo_que_nunca_se_publico_y_lo_que_no_se_ve_dan_la_misma_respuesta(completo, nombre):
    """El secreto existe o no existió nunca: todo, también los errores, es idéntico."""
    usuario, sel, ocultas = LECTORES[nombre]
    con = servicio(completo.almacen).abrir(V, usuario, sel)
    assert ocultas < set(PARTES)
    pasaje = PASAJE_CORTO if "secreto" in ocultas else PASAJE      # ni lo que dice ni lo LARGO que es el pasaje que va delante
    fuga = diferencias(con, servicio(Mundo(sin=ocultas, pasaje=pasaje).almacen).abrir(V, usuario, sel), completo.almacen)
    assert not fuga, fuga


def con_ocultaciones():
    """Un pasaje ocultado que después se edita, una frase que vuelve, y una persona y un evento a los que se les cierra el nombre."""
    w = Mundo()
    for rev in (1, 2):
        cuaderno(w, rev)
        if rev == 1:
            ocultar_pasaje(w)
    for rev, contenido, objeto in ((1, "uno", "un espejo"), (2, "dos", "un peine"), (3, "uno", "un espejo")):
        vaiven(w, rev, contenido, objeto)
    sin_nombre(w)
    return w


@pytest.fixture(scope="module")
def ocultado():
    return con_ocultaciones()


@pytest.fixture(scope="module")
def a_medias():
    w = Mundo()
    espera_a_medias(w)
    return w


@pytest.fixture(scope="module")
def sin_documento():
    """Citas a la vista de documentos que nadie más ve: la misma frase en dos, otra en otro, y una revelada a Ana cuyo fragmento se cerró antes."""
    w = Mundo()
    for doc, texto in (("abrojo", "Vio Ana el pozo"), ("brezo", "Ana vio el pozo"), ("cardo", "Ana vio el pozo")):
        reservado_por_una_frase(w, doc, texto, "pozo")
    l = Lote("diente", ambito=P1, nivel="partida", sesion=1, doc="diente")
    l.afirma(l.referir(ANA), "teme", "al pozo", cita := l.frase("Ana teme al pozo"), clave="teme-pozo")
    w.lote(l)
    corregir(w, "cambiar_visibilidad", [w.almacen.nodos[(M.EVIDENCIA, V, cita)]["chunk_id"]], {"nivel": "secreto"}, "nadie lee ese pasaje")
    w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("evidencia", cita)], Destinatario(tipo="personaje", id=ANA), 1)))
    assert servicio(w.almacen).abrir(V, *LECTORES["ana"][:2])._p.ve_registro(M.EVIDENCIA, cita)                # si no, no se prueba nada
    return w


@pytest.mark.parametrize("nombre", LECTORES)
@pytest.mark.parametrize("mundo", ["completo", "ocultado", "a_medias", "sin_documento"])
def test_quitar_del_almacen_lo_que_no_ve_no_cambia_nada(request, mundo, nombre):
    completo = request.getfixturevalue(mundo)
    usuario, sel, _ = LECTORES[nombre]
    b = Instantaneas(completo.almacen).de(V)
    podado = podar(completo.almacen, resolver(b, Accesos(), usuario, sel, T).ctx)
    if sel.personaje_id is None:                 # también puede elegir la obra: lo que ve en ella cuenta en `ambitos`
        obra = podar(completo.almacen, resolver(b, Accesos(), usuario, Seleccion(ambito_id=OBRA.ambito_id), T).ctx)
        podado.nodos = {**obra.nodos, **podado.nodos}
    assert len(podado.nodos) < len(completo.almacen.nodos)
    fuga = diferencias(servicio(completo.almacen).abrir(V, usuario, sel), servicio(podado).abrir(V, usuario, sel), completo.almacen)
    assert not fuga, fuga


@pytest.mark.parametrize("nombre", ["directora de P1", "dirección general"])
def test_una_pieza_no_delata_que_espera_otra_que_no_se_ve(a_medias, nombre):
    """Quien clasifica ve «por decidir» lo que consta en un aviso suyo. Si no le sale, ninguna pieza dice que espera."""
    usuario, sel, _ = LECTORES[nombre]
    entero = Mundo()
    cuaderno(entero, 1)
    ocultar_pasaje(entero)
    cuaderno(entero, 2, COMPRA)
    for w, espera in ((entero, True), (a_medias, False)):
        q = servicio(w.almacen).abrir(V, usuario, sel)
        doc, = [d.document_id for d in q._p.fuentes.values() if "cuaderno" in d.ruta]
        v, = [v for v in q._p.fragmentos(doc, P1_) if textos.cita(COMPRA) in {c.texto_es for c in v.citas}]
        assert bool(q.esperas()) is espera and v.fragmento.por_decidir is espera
        assert espera or not any(x.por_decidir for v in q._p.fragmentos(doc, P1_) for x in (v.fragmento, *v.citas, *v.afirmaciones))


@pytest.mark.parametrize("en_la_partida, sel, como", [(True, Seleccion(ambito_id=P1_), "jugador sin personaje"), (False, Seleccion(), "miembro sin partida")])
def test_a_quien_se_le_retira_lo_que_tenia_le_contesta_como_si_nunca_lo_hubiera_tenido(tmp_path, en_la_partida, sel, como):
    """Dirigía la partida, y ya no; o ni siquiera es ya de ella. Lo mismo que a quien nunca la dirigió, y que si lo que leía no existiera."""
    w = Puesto(tmp_path, Mundo())
    d, nueva = w["directora"], w.crear("nueva")
    w.accesos.fijar_acceso(w.raiz, V, nueva, True, "m")
    for x in (CAMPANA.ambito_id, P1_) if en_la_partida else ():
        w.accesos.fijar_pertenencia(w.raiz, V, nueva, x, True, "m")
    w.accesos.fijar_tope(w.raiz, V, nueva, P1_, 6, "m")
    abre = lambda quien, almacen=w.mundo.almacen: ServicioLectura(almacen, w.directorio, w.directorio.ver_como, reloj=lambda: T).abrir(  # noqa: E731
        V, quien, sel)
    assert derive_id("clm", V, "traicion") in w.abrir("directora", ambito_id=P1_)._p.afirmaciones          # si no, no se prueba nada
    w.accesos.fijar_permisos(w.raiz, V, d, P1_, [], "ya no dirige")
    if not en_la_partida:
        for x in (P1_, CAMPANA.ambito_id):
            w.accesos.fijar_pertenencia(w.raiz, V, d, x, False, "ya no juega")
    fuga = diferencias(abre(d), abre(nueva), w.mundo.almacen)
    assert not fuga, fuga
    fuga = diferencias(abre(d), abre(d, Mundo(sin=LECTORES[como][2], pasaje=PASAJE_CORTO).almacen), w.mundo.almacen)
    assert not fuga, fuga
    with pytest.raises((NoEncontrado, SinPermiso)):            # ni mirando como otro
        w.abrir("directora", ambito_id=P1_, ver_como=ANA)
    if not en_la_partida:
        with pytest.raises(NoEncontrado):
            w.abrir("directora", ambito_id=P1_)


def cuenta(doc, nivel, palabras, cuando, por="motor"):
    """Que Ana guarda la ganzúa desde 1302. Cada fuente lo dice a su manera, y es el mismo hecho. `por`: quién lo aceptó."""
    l = Lote(doc, nivel=nivel, doc=doc)
    l.afirma(l.referir(ANA), "guarda", "la ganzúa", l.frase(f"Ana {palabras} la ganzúa {cuando}"), clave="ganzúa", decision=decision(por == "motor", por=por),
             predicate={"code": "guarda", "label_es": palabras}, predicate_original=palabras,
             valid_time={"precision": "exacta", "calendar": "de Puerto", "start": "1302", "original_text": cuando})
    return l


@pytest.mark.parametrize("oculta_primero, corrige", [(True, False), (True, True), (False, False)])
@pytest.mark.parametrize("oculta, suya", [("secreto", "general"), ("campana", "referencia")])
def test_de_una_fuente_que_no_ve_no_sale_ni_una_palabra_aunque_otra_diga_lo_mismo(tmp_path, oculta, suya, oculta_primero, corrige):
    """En ningún sitio, llegue antes o después: contesta lo mismo que si nunca se hubiera publicado. En la raíz «campana» no la ve nadie, y
    es menos cerrado que «referencia»: la pieza se dice con sus palabras y lleva su nivel. `corrige`: alguien cambió además cómo lo dice."""
    w, sin = Puesto(tmp_path, Mundo()), Mundo()
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], R, ["clasificar", "ver_referencia"], "m")
    una, otra = cuenta("crónica", suya, "custodia", "desde la vendimia de 1302"), cuenta("legajo", oculta, "escamotea", "desde la riada de 1302", "humano")
    sin.lote(una)
    for l in (otra, una) if oculta_primero else (una, otra):
        w.mundo.lote(l)
        if corrige and l is otra:
            corregir(w.mundo, "editar", [derive_id("clm", V, "ganzúa")], {"cambios": {"predicate_original": "escamotea a ratos"}}, "así se lee")
    assert bool(w.mundo.almacen.nodos[(M.AFIRMACION, V, derive_id("clm", V, "ganzúa"))]["corregida"]) is corrige
    lo_dicen = [r for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.APOYO and r["afirmacion_id"] == derive_id("clm", V, "ganzúa")]
    assert len(lo_dicen) == 2                                                                             # si no, no se prueba nada

    def abre(m, quien="directora"):
        return ServicioLectura(m.almacen, w.directorio, w.directorio.ver_como, reloj=lambda: T).abrir(V, w[quien], Seleccion(ambito_id=R))
    q, p, ids, hecho = abre(w.mundo), abre(sin), ids_de(w.mundo.almacen), derive_id("clm", V, "ganzúa")
    fuga = diferencias(q, p, w.mundo.almacen)
    assert not fuga, fuga
    dicho = en_bytes(q, ids).decode()
    assert "custodia" in dicho and "vendimia" in dicho and "escamotea" not in dicho and "riada" not in dicho

    def ademas(q):                                # lo que solo se nota preguntando por ello
        cx = SimpleNamespace(p=q._p, b=q._p._b, ambito_id=R)
        return [a_json(q.buscar(x)) for x in ("escamotea", "riada")], q._p.donde_se_lee("escamotea"), q._p.contenido(hecho), \
            ServicioOrdenes._mirar(cx, elemento("afirmacion", hecho))
    assert ademas(q) == ademas(p)
    de_todo = abre(w.mundo, "general")
    assert de_todo.afirmacion(hecho).nivel_visibilidad == suya
    assert ("riada" in en_bytes(de_todo, ids).decode()) is (oculta == "secreto")


@pytest.mark.parametrize("nombre", LECTORES)
def test_lo_que_el_escritor_guarda_para_si_no_sale(ocultado, nombre):
    """La lista es la del escritor: una propiedad de control nueva queda cubierta sin tocar esta prueba."""
    usuario, sel, _ = LECTORES[nombre]
    dicho = en_bytes(servicio(ocultado.almacen).abrir(V, usuario, sel), ids_de(ocultado.almacen)).decode()
    assert not [x for x in DE_CONTROL if f'"{x}"' in dicho or f'\\"{x}\\"' in dicho]


def test_la_prueba_distingue_lo_que_si_se_ve(completo):
    """Control: quitar algo VISIBLE sí cambia la respuesta de ese lector."""
    ids = ids_de(completo.almacen)
    for nombre, parte in (("ana", "rev_ana"), ("bruno", "rev_bruno"), ("anónimo", "versiones"), ("otra partida", "p2"),
                          ("directora de P1", "futuro"), ("dirección general", "secreto"), ("dirección general", "tardio"), ("dirección general", "correccion"), ("dirección general", "cerrado"),
                          ("directora de P1", "rev_bruno"), ("directora de P1", "rev_ana"), ("directora de P1", "sesion9"),
                          ("miembro sin partida", "obra")):
        usuario, sel, _ = LECTORES[nombre]
        sin = Mundo(sin={parte, "correccion"} if parte == "secreto" else {parte})
        assert en_bytes(servicio(completo.almacen).abrir(V, usuario, sel), ids) != \
            en_bytes(servicio(sin.almacen).abrir(V, usuario, sel), ids), (nombre, parte)
