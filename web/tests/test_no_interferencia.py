"""PROPIEDAD CLAVE (B07, PROPUESTA §5.8 y §6.4): lo oculto no cambia NI UN BYTE de ninguna respuesta."""
from __future__ import annotations

import pytest

from consultar import diferencias, en_bytes, ids_de
from mundo import LECTORES, OBRA, P1_, PARTES, PASAJE, PASAJE_CORTO, T, V, Accesos, Mundo, Seleccion, servicio
from ocultaciones import COMPRA, cuaderno, espera_a_medias, ocultar_pasaje, sin_nombre, vaiven
from podar import podar
from s9k_integracion.escritor.alcance import _DE_CONTROL
from s9k_web import textos
from s9k_web.acceso import resolver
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


@pytest.mark.parametrize("nombre", LECTORES)
@pytest.mark.parametrize("mundo", ["completo", "ocultado", "a_medias"])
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


@pytest.mark.parametrize("nombre", LECTORES)
def test_lo_que_el_escritor_guarda_para_si_no_sale(ocultado, nombre):
    """La lista es la del escritor: una propiedad de control nueva queda cubierta sin tocar esta prueba."""
    usuario, sel, _ = LECTORES[nombre]
    dicho = en_bytes(servicio(ocultado.almacen).abrir(V, usuario, sel), ids_de(ocultado.almacen)).decode()
    assert not [x for x in _DE_CONTROL if f'"{x}"' in dicho or f'\\"{x}\\"' in dicho]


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
