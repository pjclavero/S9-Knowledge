"""Cuándo se ve una cita según su fragmento y su documento (`escritor.citas`)."""
from __future__ import annotations

import pytest

from escritor_fabrica import P1, V, Lote, elemento, ent, revelacion
from s9k_contrato.ids import derive_id
from s9k_contrato.motor import AlcanceConsulta
from s9k_contrato.publicacion import Destinatario
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.alcance import A_ALGUIEN
from s9k_integracion.escritor.candidatas import CandidatasPublicadas
from s9k_integracion.escritor.lectura import documento_de_la_cita, ver_afirmacion, visible
from test_escritor import corregir, jugador, leer, nodo, publicar
from test_escritor_ambito import _escritor_en_memoria
from test_escritor_candidatas import Vectores
from test_escritor_orden import DORA, LECTORES, tres
from test_escritor_quien import orden, quien_dirige_sin_secretos


def lee(w, cita, personaje=None, lectores=None):
    """(si ve la cita, de qué documento se le dice que es)."""
    def mirar(b):
        ctx = lectores[0] if lectores else jugador(b, P1, personaje, 99)
        return visible(b, M.EVIDENCIA, cita, ctx), (documento_de_la_cita(b, cita, ctx) or {}).get("id")
    return leer(w, mirar)


def revelar(tipo, ident, a, n="1"):
    rev = revelacion(P1, [elemento(tipo, ident)], Destinatario(tipo="personaje" if a.startswith("ent:") else "usuario", id=a), 3, concedida_por="p")
    return orden("revelar", [ident], {"revelacion": rev.model_dump(mode="json")}, n=n)


def da(w, o):
    r = w.apply_correction(o)
    assert r.state == "publicado", r.rejected
    return r


def con_una_cita(w):
    l = Lote("uno", ambito=P1, nivel="partida", doc="uno")
    cita = l.frase("Dora guarda la llave")
    hecho = l.afirma(l.referir(DORA), "guarda", "la llave", cita)
    publicar(w, l)
    return l, cita, hecho


def test_lo_que_dice_una_parte_publica_se_lee_sin_decir_de_que_documento_es_salvo_que_alguien_lo_cierre():
    w = _escritor_en_memoria()
    tres(w)
    l = Lote("uno", ambito=P1, nivel="secreto", doc="uno")
    oculta, publica = l.frase("Dora esconde el anillo"), l.frase("Dora guarda la llave", nivel="partida")
    l.afirma(l.referir(DORA), "esconde", "el anillo", oculta)
    hecho = l.afirma(DORA, "guarda", "la llave", publica)
    publicar(w, l)
    secretos = quien_dirige_sin_secretos(w, *LECTORES["secretos"])
    assert nodo(w, M.DOCUMENTO, l.doc)["nivel"] == "secreto"
    assert (lee(w, publica), lee(w, oculta), lee(w, publica, lectores=secretos)) == ((True, None), (False, None), (True, l.doc))
    # Su fuente ya decía que era secreto, pero que alguien lo cierre nombrándolo es otra cosa: vale para todo él.
    cierra = orden("cambiar_visibilidad", [l.doc], {"nivel": "secreto"})
    da(w, cierra)
    assert lee(w, publica) == (False, None) and lee(w, publica, lectores=secretos) == (True, l.doc)
    assert nodo(w, M.EVIDENCIA, publica)["nivel"] == "secreto"
    assert not leer(w, lambda b: ver_afirmacion(b, hecho, jugador(b, P1, None, 99))).visible
    abre = orden("cambiar_visibilidad", [l.frases[1]["id"], publica], {"nivel": "partida"}, n="abre")      # sin abrir el documento, no basta
    da(w, abre)
    assert nodo(w, M.EVIDENCIA, publica)["nivel"] == "partida" and lee(w, publica) == (False, None)
    da(w, orden("deshacer", [publica], undo_of=abre.correction_id, n="1"))
    da(w, orden("deshacer", [l.doc], undo_of=cierra.correction_id, n="2"))
    assert lee(w, publica) == (True, None)


def test_abrir_una_cita_no_basta_si_alguien_cerro_su_documento():
    """Ni para quien juega, ni para quien dirige sin ver secretos, ni para el motor."""
    w = _escritor_en_memoria()
    tres(w)
    l = Lote("uno", ambito=P1, nivel="partida", doc="uno")
    zoe = l.entidad("Zoe", cita := l.frase("Zoe guarda la llave"))
    publicar(w, l)
    corregir(w, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="cierra")
    corregir(w, "cambiar_visibilidad", [zoe, l.frases[0]["id"], cita], {"nivel": "partida"}, n="abre")
    corregir(w, "cambiar_visibilidad", [zoe], {"nivel": "partida", "ambito_id": P1.ambito_id, "elementos": [
        elemento("nombre", zoe, "Zoe").model_dump(mode="json")]}, n="nombre")
    dirige = quien_dirige_sin_secretos(w)
    assert nodo(w, M.EVIDENCIA, cita)["nivel"] == "partida"

    def lo_que_ven():
        fichas = CandidatasPublicadas(w.almacen, Vectores()).get(V, [zoe], alcance=AlcanceConsulta.de_ambito(P1, "partida"))
        toca = w.alcance_de(orden("cambiar_visibilidad", [cita], {"nivel": "director"}, n="consulta"), lectores=dirige)
        return lee(w, cita)[0], cita in {e.id for e in toca.elementos}, [e.quote for f in fichas for e in f.evidences]
    assert lo_que_ven() == (False, False, [])
    corregir(w, "cambiar_visibilidad", [l.doc], {"nivel": "partida"}, n="el documento")
    assert lo_que_ven() == (True, True, ["Zoe guarda la llave"])


def test_entre_revelar_la_cita_y_cerrar_su_documento_manda_lo_ultimo():
    w = _escritor_en_memoria()
    bruno, dirige = tres(w), quien_dirige_sin_secretos(w)
    ana = ent("Ana")
    l, cita, _ = con_una_cita(w)
    da(w, revelar("evidencia", cita, bruno))
    cierra = orden("cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="una")
    dicen = {quien: w.alcance_de(cierra, lectores=quien_dirige_sin_secretos(w, *LECTORES[quien])).dejan_de_leer for quien in ("dirige", "nadie")}
    assert dicen == {"dirige": {cita: [bruno]}, "nadie": {cita: [A_ALGUIEN]}}
    r = w.apply_correction(cierra, lectores=dirige)
    assert (r.state, r.dejan_de_leer) == ("publicado", {cita: [bruno]}) and lee(w, cita, bruno) == (False, None)
    # Revelarla después se la abre a esa persona, y solo a ella; del documento no se le dice nada.
    r = da(w, revelar("evidencia", cita, ana, n="2"))
    assert r.revelada_aunque_cerrado == {cita: [l.doc]}
    assert [lee(w, cita, x) for x in (ana, bruno, None)] == [(True, None), (False, None), (False, None)]
    # Volver a cerrarlo se la vuelve a cerrar; y deshacer ese cierre es como si no se hubiera dado.
    otra = orden("cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="otra")
    assert da(w, otra).dejan_de_leer == {cita: [ana]} and lee(w, cita, ana) == (False, None)
    da(w, orden("deshacer", [l.doc], undo_of=otra.correction_id))
    assert [lee(w, cita, x)[0] for x in (ana, bruno)] == [True, False]


@pytest.mark.parametrize("ve_el_fragmento", [False, True])
def test_a_quien_no_ve_el_fragmento_no_se_le_dice_que_esta_cerrado(ve_el_fragmento):
    """Dirige, y le revelaron la cita y el hecho después de cerrar su fragmento: los lee, y no sabe por qué."""
    w = _escritor_en_memoria()
    tres(w)
    l, cita, hecho = con_una_cita(w)
    corregir(w, "cambiar_visibilidad", [l.frases[0]["id"]], {"nivel": "secreto"}, n="cierra")
    for tipo, ident in (("evidencia", cita), ("afirmacion", hecho)):
        da(w, revelar(tipo, ident, derive_id("usr", V, "p"), n=tipo))
    lectores = quien_dirige_sin_secretos(w, *LECTORES["secretos" if ve_el_fragmento else "dirige"])
    corregir(w, "cambiar_visibilidad", [cita], {"nivel": "partida"}, n="abre")
    abre = orden("cambiar_visibilidad", [hecho], {"nivel": "partida"}, n="el hecho")
    assert w.alcance_de(abre, lectores=lectores).abiertas_sin_cita == ({hecho: [cita]} if ve_el_fragmento else {})
