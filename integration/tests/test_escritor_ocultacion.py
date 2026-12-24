"""Lo que una persona oculta sigue a su texto de una versión del documento a otra: qué ve quien juega y qué se avisa."""
from __future__ import annotations

import json

import pytest

from escritor_fabrica import P1, P2, V, Lote, elemento, ent
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.lectura import estado_para, ver_afirmacion, visible
from test_escritor import _sin_primero, corregir, esc, jugador, leer, nodo, nodos, publicar  # noqa: F401
from test_escritor_ambito import mover

SECRETO = "Dora guarda la llave de plata bajo el altar"
RETOCADO = "Dora guarda la llave de cobre bajo el altar"
CANTA = "Dora canta cada noche en la taberna del puerto"
MAR = "Dora teme al mar desde que era una niña"
NUEVA = "Dora compra pan cada mañana en la plaza vieja"
OTRA = "Dora escribe cartas largas a su hermana mayor"
ULTIMA = "Dora vendió su barca antes del último invierno"
V1 = [[CANTA], [SECRETO], [MAR]]


def version(rev, fragmentos, *, citadas=None):
    """Cada fragmento, una lista de frases; de cada frase, una cita y una afirmación. De la secreta, además, otra nueva."""
    l = Lote(f"v{rev}", ambito=P1, nivel="partida", doc="cuaderno", revision=rev)
    citas = {}
    for frases in fragmentos:
        l.frase(" ".join(frases), citada=False)
        citas |= {f: l.cita(f) for f in frases if citadas is None or f in citadas}
    d = l.entidad("Dora", *citas.values())
    for f, e in citas.items():
        l.afirma(d, "cuenta", f, e, clave=f"{rev}-{f}")
        if rev > 1 and f in (SECRETO, RETOCADO):
            l.afirma(d, "esconde", f, e, clave=f"{rev}-esconde-{f}")
    return l


def a_la_vista(esc, ambito=P1):  # noqa: F811
    """(hechos vigentes, citas) que ve alguien que juega."""
    def mirar(b):
        ctx = jugador(b, ambito, None, 99)
        return ({(r["predicado_codigo"], json.loads(r["contenido"])["object_value"]["original_text"]) for r in b.listar(M.AFIRMACION)
                 if ver_afirmacion(b, r["id"], ctx).visible and estado_para(b, r["id"], ctx) == "vigente"},
                {e["cita"] for e in b.listar(M.EVIDENCIA) if visible(b, M.EVIDENCIA, e["id"], ctx)})
    return leer(esc, mirar)


def hechos(*frases):
    return {("cuenta", f) for f in frases}


def avisados(esc):  # noqa: F811
    return {a["elemento_clave"].split("|")[1] for a in nodos(esc, M.AVISO, clase="nivel", estado="pendiente")
            if a["elemento_clave"].startswith("fragmento|")}


def ocultar(esc, l, pieza):  # noqa: F811
    cita, = nodos(esc, M.EVIDENCIA, cita=SECRETO)
    hecho, = [a["afirmacion_id"] for a in nodos(esc, M.APOYO, evidencia_id=cita["id"])]
    corregir(esc, "cambiar_visibilidad", [{"fragmento": cita["chunk_id"], "cita": cita["id"], "afirmacion": hecho}[pieza]],
             {"nivel": "secreto"})


@pytest.mark.parametrize("pieza", ["fragmento", "cita", "afirmacion"])
@pytest.mark.parametrize("caso, fragmentos, visto, por_decidir", [
    ("editar otro párrafo", [[CANTA], [SECRETO], [NUEVA]], [CANTA, NUEVA], []),
    ("mover el pasaje", [[SECRETO], [CANTA], [MAR]], [CANTA, MAR], []),
    ("cambiar los límites", [[CANTA, SECRETO], [MAR, NUEVA]], [CANTA, MAR, NUEVA], None),
    ("partir el pasaje", [[CANTA], [SECRETO[:23]], [SECRETO[24:]], [MAR]], [CANTA, MAR], None),
    ("retocar una palabra", [[CANTA], [RETOCADO], [MAR]], [CANTA, MAR], [1]),
    ("retocar y editar otro", [[NUEVA], [RETOCADO], [MAR]], [MAR], [0, 1]),
    ("borrar el pasaje", [[CANTA], [MAR]], [CANTA, MAR], []),
    ("borrarlo y añadir otro", [[CANTA], [NUEVA], [MAR]], [CANTA, MAR], [1])])
def test_lo_oculto_sigue_a_su_texto_en_la_version_siguiente(esc, pieza, caso, fragmentos, visto, por_decidir):  # noqa: F811
    publicar(esc, l := version(1, V1))
    assert a_la_vista(esc) == (hechos(CANTA, SECRETO, MAR), {CANTA, SECRETO, MAR})
    ocultar(esc, l, pieza)
    assert a_la_vista(esc)[0] == hechos(CANTA, MAR)
    publicar(esc, l := version(2, fragmentos))
    vistos, citas = a_la_vista(esc)
    assert vistos == hechos(*visto)
    # Ocultar solo la afirmación dejó su cita a la vista: idéntica, sigue como estaba; retocada o partida, no.
    assert {c for c in citas if c in (RETOCADO, SECRETO, SECRETO[:23], SECRETO[24:])} == ({SECRETO} if pieza == "afirmacion" else set())
    if por_decidir is not None:
        assert avisados(esc) == {l.frases[n]["id"] for n in por_decidir}
    d = nodo(esc, M.DOCUMENTO, l.doc)
    assert (d["nivel"], d["revision"], d.get("ultima_version")) == ("partida", 2, None)
    antes = esc.almacen.volcado(V)
    publicar(esc, l)
    assert esc.almacen.volcado(V) == antes


def test_solo_una_persona_vuelve_a_abrir_y_lo_que_abre_sigue_abierto(esc):  # noqa: F811
    def abrir(rev, frase, n):
        citas = [e for e in nodos(esc, M.EVIDENCIA, cita=frase) if nodo(esc, M.FRAGMENTO, e["chunk_id"])["revision_documento"] == rev]
        suyas = {a["afirmacion_id"] for a in nodos(esc, M.APOYO, evidencia_id=citas[0]["id"])}
        corregir(esc, "cambiar_visibilidad", [citas[0]["chunk_id"], citas[0]["id"], *sorted(suyas)], {"nivel": "partida"}, n=n)
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "fragmento")
    publicar(esc, version(2, [[NUEVA], [RETOCADO], [MAR]]))
    abrir(2, NUEVA, "a")
    assert a_la_vista(esc)[0] == hechos(NUEVA, MAR)
    publicar(esc, version(3, [[NUEVA], [RETOCADO], [MAR], [OTRA]]))      # queda algo por decidir: lo nuevo nace restringido
    assert a_la_vista(esc)[0] == hechos(NUEVA, MAR)
    abrir(3, RETOCADO, "b")
    abrir(3, OTRA, "c")
    vistos = hechos(NUEVA, MAR, RETOCADO, OTRA) | {("esconde", RETOCADO)}
    assert a_la_vista(esc)[0] == vistos and not avisados(esc) & {f["id"] for f in version(3, [[NUEVA], [RETOCADO], [MAR], [OTRA]]).frases}
    # Todo decidido: lo nuevo se publica como siempre. Pero lo que se ocultó, si vuelve, sigue oculto.
    publicar(esc, version(4, [[NUEVA], [RETOCADO], [MAR], [OTRA], [ULTIMA]]))
    assert a_la_vista(esc)[0] == vistos | hechos(ULTIMA)
    publicar(esc, version(5, [[SECRETO], [NUEVA], [RETOCADO], [MAR], [OTRA], [ULTIMA]]))
    assert a_la_vista(esc)[0] == vistos | hechos(ULTIMA) and SECRETO not in a_la_vista(esc)[1]


def test_que_el_pasaje_reaparezca_no_abre_lo_que_estaba_por_decidir(esc):  # noqa: F811
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "fragmento")
    publicar(esc, version(2, [[RETOCADO], [MAR]]))
    publicar(esc, version(3, [[RETOCADO, OTRA], [MAR], [SECRETO]]))
    assert a_la_vista(esc)[0] == hechos(MAR) and a_la_vista(esc)[1] == {CANTA, MAR}


def test_ocultar_un_pasaje_lo_oculta_en_todas_las_versiones_publicadas(esc):  # noqa: F811
    publicar(esc, version(1, V1))
    publicar(esc, version(2, [[CANTA, SECRETO], [MAR]]))
    cita, = [e for e in nodos(esc, M.EVIDENCIA, cita=SECRETO) if nodo(esc, M.FRAGMENTO, e["chunk_id"])["revision_documento"] == 2]
    corregir(esc, "cambiar_visibilidad", [cita["id"]], {"nivel": "secreto"})
    assert a_la_vista(esc) == (hechos(CANTA, MAR), {CANTA, MAR})
    corregir(esc, "deshacer", [ent("Dora")], undo_of=nodos(esc, M.CORRECCION)[0]["id"])
    assert SECRETO in a_la_vista(esc)[1]


def test_lo_que_no_se_puede_descartar_en_otra_version_se_oculta_y_se_avisa(esc):  # noqa: F811
    """Del pasaje oculto no hay ninguna cita, solo las huellas de su fragmento, y en la otra versión tiene otros límites."""
    v1 = version(1, [[CANTA, SECRETO, NUEVA, MAR]], citadas=[CANTA, NUEVA, MAR])
    corta = v1.cita("llave de plata")
    v1.afirma(ent("Dora"), "tiene", "llave de plata", corta)
    publicar(esc, v1)
    publicar(esc, v2 := version(2, [[CANTA], [SECRETO], [MAR]], citadas=[CANTA, MAR]))
    assert "llave de plata" in a_la_vista(esc)[1]
    corregir(esc, "cambiar_visibilidad", [v2.frases[1]["id"]], {"nivel": "secreto"})
    assert a_la_vista(esc) == (hechos(CANTA, MAR), {CANTA, MAR, NUEVA})      # la que seguro que no lo dice, a la vista
    aviso, = nodos(esc, M.AVISO, clase="nivel", estado="pendiente")
    assert aviso["elemento_clave"].startswith("evidencia|") and aviso["evidencias"] == [corta]


@pytest.mark.parametrize("pieza", ["fragmento", "cita"])
def test_un_pasaje_muy_corto_y_retocado_en_otra_version_tambien_se_oculta(esc, pieza):  # noqa: F811
    publicar(esc, version(1, [[CANTA], ["Abre con cobre"], [MAR], [NUEVA]]))
    publicar(esc, version(2, [[CANTA], ["Abre con plata"], [MAR]]))
    cita, = nodos(esc, M.EVIDENCIA, cita="Abre con plata")
    corregir(esc, "cambiar_visibilidad", [cita["chunk_id"] if pieza == "fragmento" else cita["id"]], {"nivel": "secreto"})
    assert a_la_vista(esc) == (hechos(CANTA, MAR), {CANTA, MAR, NUEVA})
    aviso, = nodos(esc, M.AVISO, clase="nivel", estado="pendiente")
    assert aviso["evidencias"] == [e["id"] for e in nodos(esc, M.EVIDENCIA, cita="Abre con cobre")]


def test_un_nombre_oculto_no_se_ve_en_las_frases_nuevas_que_lo_dicen(esc):  # noqa: F811
    apodo, frase = "Sombra de Invierno", "Sombra de Invierno paga la cena de todos"
    presenta = f"Dora, llamada {apodo}, canta"

    def con_apodo(rev, *frases):
        l = Lote(f"v{rev}", ambito=P1, nivel="partida", doc="cuaderno", revision=rev)
        citas = [l.frase(f) for f in (presenta, *frases)]
        d = l.entidad("Dora", *citas, alias=[(apodo, [citas[0]])])
        for f, e in zip((presenta, *frases), citas):
            l.afirma(d, "cuenta", f, e, clave=f"{rev}-{f}")
        return l
    publicar(esc, con_apodo(1, MAR))
    corregir(esc, "cambiar_visibilidad", [ent("Dora")], {"nivel": "secreto", "ambito_id": P1.ambito_id, "elementos": [
        elemento("alias", ent("Dora"), apodo).model_dump(mode="json")]})
    publicar(esc, con_apodo(2, MAR, frase, NUEVA))
    vistos, citas = a_la_vista(esc)
    assert vistos == hechos(presenta, MAR, NUEVA) and frase not in citas


@pytest.mark.parametrize("entera", [True, False])
def test_publicado_por_partes_hace_falta_el_texto_de_toda_la_version(esc, entera):  # noqa: F811
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "fragmento")
    l = version(2, [[SECRETO], [NUEVA]], citadas=[NUEVA])
    todos = l.lote(validar=False)[1]
    lote, chunks = _sin_primero(l)
    assert esc.publish(lote, chunks, version=todos if entera else None).state == "publicado"
    assert (("cuenta", NUEVA) in a_la_vista(esc)[0]) == entera
    assert avisados(esc) == (set() if entera else set(chunks))


def test_lo_que_espera_decision_sigue_esperando_si_el_documento_cambia_de_ambito(esc):  # noqa: F811
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "fragmento")
    publicar(esc, l := version(2, [[NUEVA], [RETOCADO], [MAR]]))
    mover(esc, l, P2)
    assert a_la_vista(esc, P2) == (hechos(MAR), {CANTA, MAR}) and a_la_vista(esc) == (set(), set())
    assert {a["ambito_id"] for a in nodos(esc, M.AVISO, estado="pendiente") if a["elemento_clave"].startswith("fragmento|")} == {P2.ambito_id}
