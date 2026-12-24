"""PROPIEDAD CLAVE (B07, PROPUESTA §5.8 y §6.4): lo oculto no cambia NI UN BYTE de ninguna respuesta."""
from __future__ import annotations

import pytest

from consultar import en_bytes, ids_de
from mundo import LECTORES, OBRA, PARTES, PASAJE, PASAJE_CORTO, T, V, Accesos, Mundo, Seleccion, servicio
from ocultaciones import cuaderno, ocultar_pasaje, sin_nombre, vaiven
from podar import podar
from s9k_web.acceso import resolver
from s9k_web.instantanea import Instantaneas


@pytest.fixture(scope="module")
def completo():
    return Mundo()


@pytest.mark.parametrize("nombre", LECTORES)
def test_lo_que_nunca_se_publico_y_lo_que_no_se_ve_dan_la_misma_respuesta(completo, nombre):
    """El secreto existe o no existió nunca: todo, también los errores, es idéntico."""
    usuario, sel, ocultas = LECTORES[nombre]
    ids = ids_de(completo.almacen)
    con = en_bytes(servicio(completo.almacen).abrir(V, usuario, sel), ids)
    assert ocultas < set(PARTES)
    pasaje = PASAJE_CORTO if "secreto" in ocultas else PASAJE      # ni lo que dice ni lo LARGO que es el pasaje que va delante
    assert con == en_bytes(servicio(Mundo(sin=ocultas, pasaje=pasaje).almacen).abrir(V, usuario, sel), ids)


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


@pytest.mark.parametrize("nombre", LECTORES)
@pytest.mark.parametrize("mundo", ["completo", "ocultado"])
def test_quitar_del_almacen_lo_que_no_ve_no_cambia_nada(request, mundo, nombre):
    completo = request.getfixturevalue(mundo)
    usuario, sel, _ = LECTORES[nombre]
    b = Instantaneas(completo.almacen).de(V)
    podado = podar(completo.almacen, resolver(b, Accesos(), usuario, sel, T).ctx)
    if sel.personaje_id is None:                 # también puede elegir la obra: lo que ve en ella cuenta en `ambitos`
        obra = podar(completo.almacen, resolver(b, Accesos(), usuario, Seleccion(ambito_id=OBRA.ambito_id), T).ctx)
        podado.nodos = {**obra.nodos, **podado.nodos}
    assert len(podado.nodos) < len(completo.almacen.nodos)
    ids = ids_de(completo.almacen)
    assert en_bytes(servicio(completo.almacen).abrir(V, usuario, sel), ids) == \
        en_bytes(servicio(podado).abrir(V, usuario, sel), ids)


def test_la_prueba_distingue_lo_que_si_se_ve(completo):
    """Control: quitar algo VISIBLE sí cambia la respuesta de ese lector."""
    ids = ids_de(completo.almacen)
    for nombre, parte in (("ana", "rev_ana"), ("bruno", "rev_bruno"), ("anónimo", "versiones"), ("otra partida", "p2"),
                          ("directora de P1", "futuro"), ("dirección general", "secreto"), ("dirección general", "tardio"), ("dirección general", "correccion"), ("dirección general", "cerrado"),
                          ("directora de P1", "rev_bruno"),
                          ("miembro sin partida", "obra")):
        usuario, sel, _ = LECTORES[nombre]
        sin = Mundo(sin={parte, "correccion"} if parte == "secreto" else {parte})
        assert en_bytes(servicio(completo.almacen).abrir(V, usuario, sel), ids) != \
            en_bytes(servicio(sin.almacen).abrir(V, usuario, sel), ids), (nombre, parte)
