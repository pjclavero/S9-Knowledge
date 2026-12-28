"""Lo que una persona oculta sigue a su texto de una versión del documento a otra: qué ve quien juega y qué se avisa."""
from __future__ import annotations

import json

import pytest

from escritor_fabrica import P1, P2, V, Lote, elemento, ent
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Correction
from s9k_integracion.escritor import modelo as M, ocultacion
from s9k_integracion.escritor.contexto import ETIQUETA_DE, NoAplicable
from s9k_integracion.escritor.estado import Borrador
from s9k_integracion.escritor.lectura import estado_para, evidencias_para, ver_afirmacion, visible
from test_escritor import T0, _sin_primero, codigos, corregir, esc, jugador, leer, nodo, nodos, publicar  # noqa: F401
from test_escritor_ambito import _escritor_en_memoria, mover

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
    """Los fragmentos que esperan decisión: todos en un solo aviso, el de su documento."""
    avisos = nodos(esc, M.AVISO, clase="por_decidir", estado="pendiente")
    assert len(avisos) <= 1 and all(a["elemento_clave"].startswith("documento|") for a in avisos)
    return {i for a in avisos for i in a["elementos"]}


def cita_de(esc, rev, frase):  # noqa: F811
    e, = [e for e in nodos(esc, M.EVIDENCIA, cita=frase) if nodo(esc, M.FRAGMENTO, e["chunk_id"])["revision_documento"] == rev]
    return e


def decidir(esc, rev, frase, n, nivel="partida"):  # noqa: F811
    """Una persona clasifica el fragmento, la cita y lo que se afirma con ella."""
    e = cita_de(esc, rev, frase)
    suyas = {a["afirmacion_id"] for a in nodos(esc, M.APOYO, evidencia_id=e["id"])}
    corregir(esc, "cambiar_visibilidad", [e["chunk_id"], e["id"], *sorted(suyas)], {"nivel": nivel}, n=n)


def ocultar(esc, l, pieza):  # noqa: F811
    cita, = nodos(esc, M.EVIDENCIA, cita=SECRETO)
    hecho, = [a["afirmacion_id"] for a in nodos(esc, M.APOYO, evidencia_id=cita["id"])]
    corregir(esc, "cambiar_visibilidad", [{"fragmento": cita["chunk_id"], "cita": cita["id"], "afirmacion": hecho}[pieza]],
             {"nivel": "secreto"})


@pytest.mark.parametrize("pieza", ["fragmento", "cita", "afirmacion"])
@pytest.mark.parametrize("caso, fragmentos, visto, por_decidir", [
    ("editar otro párrafo", [[CANTA], [SECRETO], [NUEVA]], [CANTA, NUEVA], []),
    ("mover el pasaje", [[SECRETO], [CANTA], [MAR]], [CANTA, MAR], []),
    ("cambiar los límites", [[CANTA, SECRETO], [MAR, NUEVA]], [MAR, NUEVA], None),
    ("partir el pasaje", [[CANTA], [SECRETO[:23]], [SECRETO[24:]], [MAR]], [CANTA, MAR], None),
    ("retocar una palabra", [[CANTA], [RETOCADO], [MAR]], [CANTA, MAR], [1]),
    ("retocar y editar otro", [[NUEVA], [RETOCADO], [MAR]], [MAR], [0, 1]),
    ("borrar el pasaje", [[CANTA], [MAR]], [CANTA, MAR], []),
    ("borrarlo y añadir otro", [[CANTA], [NUEVA], [MAR]], [CANTA, MAR], [1]),
    ("borrarlo y añadir en su sitio y fuera", [[CANTA], [NUEVA], [MAR], [OTRA]], [CANTA, MAR], [1, 3])])
def test_lo_oculto_sigue_a_su_texto_en_la_version_siguiente(esc, pieza, caso, fragmentos, visto, por_decidir):  # noqa: F811
    publicar(esc, l := version(1, V1))
    assert a_la_vista(esc) == (hechos(CANTA, SECRETO, MAR), {CANTA, SECRETO, MAR})
    ocultar(esc, l, pieza)
    assert a_la_vista(esc)[0] == hechos(CANTA, MAR)
    publicar(esc, l := version(2, fragmentos))
    vistos, citas = a_la_vista(esc)
    assert vistos == hechos(*visto)
    # «CANTA» llega en el mismo fragmento que lo ocultado: está cerrado entero, así que solo consta en la versión anterior.
    assert CANTA in citas
    # Ocultar solo la afirmación dejó su cita a la vista: idéntica, sigue como estaba; retocada o partida, no.
    assert {c for c in citas if c in (RETOCADO, SECRETO, SECRETO[:23], SECRETO[24:])} == ({SECRETO} if pieza == "afirmacion" else set())
    if por_decidir is not None:
        assert avisados(esc) == {l.frases[n]["id"] for n in por_decidir}
    d = nodo(esc, M.DOCUMENTO, l.doc)
    assert (d["nivel"], d["revision"], d.get("ultima_version")) == ("partida", 2, None)
    antes = esc.almacen.volcado(V)
    publicar(esc, l)
    assert esc.almacen.volcado(V) == antes


@pytest.mark.parametrize("dibujo", [True, False])
@pytest.mark.parametrize("falta", [True, False])
def test_el_mismo_parrafo_con_un_dibujo_que_no_estaba_espera_si_falta_algo_de_lo_oculto(esc, falta, dibujo):  # noqa: F811
    """El dibujo puede ser lo que falta: espera con su párrafo, y sus citas con él, avisado. Al abrirlo se lee la que ya se leía; la del
    dibujo, que es nueva, hay que abrirla también."""
    publicar(esc, l := version(1, V1))
    if falta:
        ocultar(esc, l, "fragmento")
    l = version(2, [[CANTA], [RETOCADO], [MAR]])
    citas = {cita: MAR for cita in list(l.evs)[-1:]}
    if dibujo:
        citas[plano := l.region("Plano de una bodega tapiada", None)] = "el dibujo"
        l.afirma(ent("Dora"), "dibuja", "la bodega", plano)  # una cita que nadie usa no se publica
    publicar(esc, l)

    def se_ven():
        return leer(esc, lambda b: {que for i, que in citas.items() if visible(b, M.EVIDENCIA, i, jugador(b, P1, None, 99))})
    parrafo, espera = l.frases[-1]["id"], falta and dibujo
    assert se_ven() == (set() if espera else set(citas.values())) and (parrafo in avisados(esc)) == espera
    corregir(esc, "cambiar_visibilidad", [parrafo], {"nivel": "partida"}, n="mirado")
    assert se_ven() == ({MAR} if espera else set(citas.values())) and parrafo not in avisados(esc)
    corregir(esc, "cambiar_visibilidad", list(citas), {"nivel": "partida"}, n="sus citas")
    assert se_ven() == set(citas.values())


def test_solo_una_persona_vuelve_a_abrir_y_lo_que_abre_sigue_abierto(esc):  # noqa: F811
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "fragmento")
    publicar(esc, version(2, [[NUEVA], [RETOCADO], [MAR]]))
    assert a_la_vista(esc)[0] == hechos(MAR)
    publicar(esc, l := version(3, [[NUEVA], [RETOCADO], [MAR], [OTRA]]))   # sin decidir qué es ahora, todo lo nuevo espera
    assert a_la_vista(esc)[0] == hechos(MAR)
    decidir(esc, 3, RETOCADO, "b")
    assert a_la_vista(esc)[0] == hechos(MAR, RETOCADO) | {("esconde", RETOCADO)}
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "partida", "por_decidir": True}, n="todo")
    vistos = hechos(NUEVA, MAR, RETOCADO, OTRA) | {("esconde", RETOCADO)}
    assert a_la_vista(esc)[0] == vistos and avisados(esc) == {cita_de(esc, 2, RETOCADO)["chunk_id"]}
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
    aviso, = nodos(esc, M.AVISO, estado="pendiente")          # uno por documento, con todas las citas dudosas
    assert (aviso["elemento_clave"], aviso["evidencias"], aviso["elementos"]) == (f"documento|{v2.doc}|", [corta], [])
    corregir(esc, "cambiar_visibilidad", [v2.doc], {"nivel": "partida", "por_decidir": True}, n="de-una-vez", estado="rechazado")
    corregir(esc, "cambiar_visibilidad", [corta], {"nivel": "partida"}, n="mirada")
    assert "llave de plata" in a_la_vista(esc)[1] and not nodos(esc, M.AVISO, estado="pendiente")


def test_una_cita_que_ya_se_veia_no_se_lee_si_una_persona_tiene_cerrado_su_fragmento(esc):  # noqa: F811
    """Se cerrara por lo que heredó o de una vez, sin nombrarlo. La cita conserva su nivel: se lee al abrirlo."""
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "fragmento")
    publicar(esc, l := version(2, [[CANTA], [NUEVA, MAR]]))
    mar, junto = cita_de(esc, 2, MAR)["id"], l.frases[1]["id"]

    def se_lee():
        return nodo(esc, M.EVIDENCIA, mar)["nivel"], leer(esc, lambda b: visible(b, M.EVIDENCIA, mar, jugador(b, P1, None, 99)))
    assert nodo(esc, M.FRAGMENTO, junto)["cautela_de"] and se_lee() == ("partida", False)
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "secreto", "por_decidir": True}, n="cierra")
    assert nodo(esc, M.FRAGMENTO, junto)["en_bloque"] and se_lee() == ("partida", False)
    deshacer(esc, l, "cierra", "d")
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "partida", "por_decidir": True}, n="abre")
    assert se_lee() == ("partida", True)


@pytest.mark.parametrize("pieza", ["fragmento", "cita"])
def test_un_pasaje_muy_corto_y_retocado_en_otra_version_tambien_se_oculta(esc, pieza):  # noqa: F811
    publicar(esc, version(1, [[CANTA], ["Entra con cobre"], [MAR], [NUEVA]]))
    publicar(esc, version(2, [[CANTA], ["Abre con plata"], [MAR]]))
    cita, = nodos(esc, M.EVIDENCIA, cita="Abre con plata")
    corregir(esc, "cambiar_visibilidad", [cita["chunk_id"] if pieza == "fragmento" else cita["id"]], {"nivel": "secreto"})
    assert a_la_vista(esc) == (hechos(CANTA, MAR), {CANTA, MAR, NUEVA})
    aviso, = nodos(esc, M.AVISO, estado="pendiente")
    assert aviso["evidencias"] == [e["id"] for e in nodos(esc, M.EVIDENCIA, cita="Entra con cobre")]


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
    assert avisados(esc) == {cita_de(esc, 2, f)["chunk_id"] for f in (NUEVA, RETOCADO)}
    assert {a["ambito_id"] for a in nodos(esc, M.AVISO, clase="por_decidir", estado="pendiente")} == {P2.ambito_id}


def test_lo_cerrado_de_un_documento_del_que_no_se_afirma_nada_tambien_viaja_con_el(esc):  # noqa: F811
    """Solo nombra a Dora: ni un hecho. Lo cerrado por su nombre, lo que lo heredó y lo que espera siguen igual en el destino."""
    def solo_la_nombra(rev, *frases):
        l = Lote(f"v{rev}", ambito=P1, nivel="partida", doc="cuaderno", revision=rev)
        l.entidad("Dora", *map(l.frase, frases))
        return l
    publicar(esc, l1 := solo_la_nombra(1, CANTA, SECRETO, MAR))
    corregir(esc, "cambiar_visibilidad", [l1.frases[1]["id"]], {"nivel": "secreto"}, n="cierra")
    publicar(esc, l2 := solo_la_nombra(2, CANTA, NUEVA))
    esperan = {l2.frases[1]["id"]}
    assert avisados(esc) == esperan and a_la_vista(esc) == (set(), {CANTA, MAR})
    mover(esc, l2, P2)
    assert avisados(esc) == esperan and a_la_vista(esc, P2) == (set(), {CANTA, MAR}) and a_la_vista(esc) == (set(), set())

    def se_ve(i):
        return leer(esc, lambda b: visible(b, M.FRAGMENTO, i, jugador(b, P2, None, 99)))
    assert [se_ve(i) for i in (l1.frases[0]["id"], l1.frases[1]["id"], *esperan)] == [True, False, False]


@pytest.mark.parametrize("v1", [V1, [[CANTA, SECRETO], [CANTA], [MAR]]], ids=["se juntan", "llega literal"])
def test_se_avisa_si_un_fragmento_cerrado_tapa_lo_que_se_leia(esc, v1):  # noqa: F811
    publicar(esc, l := version(1, v1))
    ocultar(esc, l, "fragmento")
    assert a_la_vista(esc)[0] == hechos(CANTA, MAR) and avisados(esc) == set()
    publicar(esc, l2 := version(2, [[CANTA, SECRETO], [MAR]]))
    esperan = {l2.frases[0]["id"]}
    assert a_la_vista(esc)[0] == hechos(MAR) and avisados(esc) == esperan
    publicar(esc, l3 := version(3, [[MAR], [CANTA, SECRETO]]))                # nadie ha contestado: la siguiente también espera
    esperan |= {l3.frases[1]["id"]}
    assert avisados(esc) == esperan
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "partida", "por_decidir": True}, n="de una vez", estado="rechazado")
    corregir(esc, "cambiar_visibilidad", [l3.frases[1]["id"]], {"nivel": "partida"}, n="abre")
    assert a_la_vista(esc)[0] == hechos(CANTA, MAR) and SECRETO not in a_la_vista(esc)[1]
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "secreto", "por_decidir": True}, n="cierra")
    assert avisados(esc) == set()


def test_no_se_avisa_de_lo_que_se_sigue_leyendo_en_otro_fragmento_ni_de_lo_que_ya_se_decidio(esc):  # noqa: F811
    def repetida(rev):
        """«CANTA» se cita dos veces: junto a lo oculto y aparte."""
        l = Lote(f"v{rev}", ambito=P1, nivel="partida", doc="cuaderno", revision=rev)
        l.frase(f"{CANTA} {SECRETO}", citada=False)
        citas = [l.cita(CANTA), l.cita(SECRETO)]
        l.entidad("Dora", *citas, l.frase(CANTA), l.frase(MAR))
        return l
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "fragmento")
    publicar(esc, repetida(2))
    assert CANTA in a_la_vista(esc)[1] and avisados(esc) == set()
    publicar(esc, l := version(3, [[CANTA, SECRETO], [MAR]]))
    assert avisados(esc) == {l.frases[0]["id"]}
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "secreto", "por_decidir": True}, n="cierra")
    publicar(esc, version(4, [[CANTA, SECRETO], [MAR]]))
    assert avisados(esc) == set()


@pytest.mark.parametrize("nivel", ["partida", "secreto"])
def test_decidir_sobre_una_parte_no_suelta_el_resto(esc, nivel):  # noqa: F811
    """Oculto «A + S»; llega solo A y alguien decide sobre A (la abre o la confirma); vuelve S con A retocada."""
    publicar(esc, l := version(1, [[CANTA], [NUEVA, SECRETO], [MAR]]))
    ocultar(esc, l, "fragmento")
    publicar(esc, version(2, [[CANTA], [NUEVA], [MAR]]))
    assert a_la_vista(esc)[0] == hechos(CANTA, MAR)
    decidir(esc, 2, NUEVA, "a", nivel)
    assert a_la_vista(esc)[0] == hechos(CANTA, MAR, *([NUEVA] if nivel == "partida" else []))
    publicar(esc, l := version(3, [[CANTA], [NUEVA.replace("vieja", "nueva")], [SECRETO], [MAR]]))
    vistos, citas = a_la_vista(esc)
    assert vistos == hechos(CANTA, MAR) and SECRETO not in citas
    assert l.frases[2]["id"] in avisados(esc)


@pytest.mark.parametrize("otra_version", [False, True])
def test_manda_la_ultima_decision_y_la_respuesta_dice_cual_sustituye(esc, otra_version):  # noqa: F811
    publicar(esc, version(1, V1))
    if otra_version:
        publicar(esc, version(2, [[SECRETO], [CANTA], [MAR]]))
    abierta = cita_de(esc, 1, SECRETO)
    corregir(esc, "cambiar_visibilidad", [abierta["id"]], {"nivel": "partida"}, n="abre")
    antes = a_la_vista(esc)
    r = corregir(esc, "cambiar_visibilidad", [cita_de(esc, 2 if otra_version else 1, SECRETO)["chunk_id"]], {"nivel": "secreto"}, n="oculta")
    assert r.decisiones_sustituidas == [f"{M.EVIDENCIA} {abierta['id']}"]
    assert a_la_vista(esc) == (hechos(CANTA, MAR), {CANTA, MAR})
    corregir(esc, "deshacer", [ent("Dora")], undo_of=derive_id("cor", V, "cambiar_visibilidad", "oculta"))
    assert a_la_vista(esc) == antes and SECRETO in antes[1]


def test_lo_que_no_se_puede_acotar_se_resuelve_con_una_sola_decision(esc):  # noqa: F811
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "fragmento")
    publicar(esc, l := version(2, [[CANTA], [NUEVA], [OTRA], [MAR]]))
    esperan, cerrado = {l.frases[1]["id"], l.frases[2]["id"]}, a_la_vista(esc)
    assert cerrado[0] == hechos(CANTA, MAR) and avisados(esc) == esperan
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "partida", "por_decidir": True}, n="todo")
    assert a_la_vista(esc) == (hechos(CANTA, NUEVA, OTRA, MAR), {CANTA, NUEVA, OTRA, MAR}) and avisados(esc) == set()
    corregir(esc, "deshacer", [l.doc], undo_of=derive_id("cor", V, "cambiar_visibilidad", "todo"))
    assert a_la_vista(esc) == cerrado and avisados(esc) == esperan


def test_una_sola_decision_no_abre_el_nombre_que_se_dice_en_secreto(esc):  # noqa: F811
    """La dirección ya la llamaba así. El pasaje que se decide también, pero según el motor eso es un secreto, aunque su cita se abra."""
    apodo = "Dora presume del título de Dama entre los marineros"
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "fragmento")
    aparte = Lote("aparte", ambito=P1, nivel="director", doc="aparte")
    aparte.entidad("Dora", e := aparte.frase("A Dora la llaman Dama"), alias=[("Dama", [e])])
    publicar(esc, aparte)
    l = version(2, [[CANTA], [apodo], [MAR]])
    l.ents[ent("Dora")]["aliases"] = [{"text": "Dama", "kind": "alias", "evidence_ids": [i for i, n in l.evs.items() if n == 1],
                                       "restriccion_propuesta": {**MOTOR, "nivel": "secreto"}}]
    publicar(esc, l)
    assert apodo not in a_la_vista(esc)[1] and [n["nivel"] for n in nodos(esc, M.NOMBRE, texto="Dama")] == ["director"]
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "partida", "por_decidir": True}, n="todo")
    assert apodo in a_la_vista(esc)[1] and [n["nivel"] for n in nodos(esc, M.NOMBRE, texto="Dama")] == ["director"]


def test_una_sola_decision_no_abre_lo_que_dice_algo_de_lo_ocultado(esc):  # noqa: F811
    """Ocultado «A + S»: vuelven A retocada y S literal, cada una en su fragmento, y además un texto nuevo."""
    publicar(esc, l := version(1, [[CANTA], [NUEVA, SECRETO], [MAR]]))
    ocultar(esc, l, "fragmento")
    publicar(esc, l := version(2, [[CANTA], [NUEVA.replace("vieja", "nueva")], [SECRETO], [MAR], [OTRA]]))
    suyos = {l.frases[1]["id"], l.frases[2]["id"]}
    assert a_la_vista(esc)[0] == hechos(CANTA, MAR) and avisados(esc) == suyos | {l.frases[4]["id"]}
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "partida", "por_decidir": True}, n="abre")
    assert a_la_vista(esc) == (vistos := (hechos(CANTA, MAR, OTRA), {CANTA, MAR, OTRA})) and avisados(esc) == suyos
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "partida", "por_decidir": True}, n="otra", estado="rechazado")
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "secreto", "por_decidir": True}, n="cierra")
    assert a_la_vista(esc) == vistos and avisados(esc) == set()


def test_lo_ocultado_en_una_cita_no_se_suelta_al_abrir_su_fragmento(esc):  # noqa: F811
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "cita")
    publicar(esc, l := version(2, [[SECRETO, CANTA], [MAR]]))
    corregir(esc, "cambiar_visibilidad", [l.frases[0]["id"]], {"nivel": "partida"}, n="abre")
    publicar(esc, l := version(3, [[CANTA], [SECRETO, MAR]]))
    # «MAR» llega en el fragmento que se cierra: solo se lee en las versiones anteriores.
    assert a_la_vista(esc) == (hechos(CANTA), {CANTA, MAR}) and avisados(esc) == {l.frases[1]["id"]}


@pytest.mark.parametrize("pieza", ["fragmento", "cita"])
def test_cerrar_y_abrir_el_documento_no_abre_lo_que_se_oculto_aparte(esc, pieza):  # noqa: F811
    publicar(esc, l := version(1, V1))
    cita = cita_de(esc, 1, SECRETO)
    corregir(esc, "cambiar_visibilidad", [cita["chunk_id"] if pieza == "fragmento" else cita["id"]], {"nivel": "director"}, n="pieza")
    for nivel in ("secreto", "partida"):
        corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": nivel}, n=nivel)
    publicar(esc, version(2, V1))
    assert a_la_vista(esc)[1] == {CANTA, MAR}


def test_repetir_que_un_documento_es_reservado_cierra_lo_que_se_abrio_entre_medias(esc):  # noqa: F811
    publicar(esc, l := version(1, V1))
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="una")
    corregir(esc, "cambiar_visibilidad", [cita_de(esc, 1, CANTA)["id"]], {"nivel": "partida"}, n="abre")
    canta = cita_de(esc, 1, CANTA)["id"]
    assert nodo(esc, M.EVIDENCIA, canta)["nivel"] == "partida" and a_la_vista(esc)[1] == set()      # el documento sigue cerrado (`citas`)
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="dos")
    assert nodo(esc, M.EVIDENCIA, canta)["nivel"] == "secreto"


def test_lo_movido_y_retocado_se_avisa_aunque_nada_lo_cite(esc):  # noqa: F811
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "fragmento")
    movido = "Bajo el viejo altar esconde Dora aquella llave dorada"
    publicar(esc, l := version(2, [[CANTA], [MAR], [movido]], citadas=[CANTA, MAR]))
    suyo = l.frases[2]["id"]
    assert avisados(esc) == {suyo} and nodo(esc, M.FRAGMENTO, suyo)["nivel"] == "secreto" and nodo(esc, M.FRAGMENTO, suyo)["hereda_de"]


def test_solo_un_lote_que_unicamente_anade_deja_como_estaba_la_revision_exigible(esc):  # noqa: F811
    def sube():
        b, antes = nodo(esc, M.BOVEDA, V), sube.exigible
        sube.exigible = b["revision_exigible"]
        assert sube.exigible in (antes, b["revision"])
        return sube.exigible == b["revision"]
    sube.exigible = None
    assert sube()                                                             # el catálogo de la fixture
    publicar(esc, l := version(1, V1))
    assert not sube()
    publicar(esc, otra := ajeno("otra", "Dora paga la cena"))                 # más citas de quien ya estaba
    assert not sube()
    ocultar(esc, l, "cita")
    assert sube()
    publicar(esc, l := version(2, V1))
    assert sube()
    publicar(esc, ajeno("tercera", "Dora cierra la puerta"))
    assert not sube()
    mover(esc, otra, P2)
    assert sube()
    publicar(esc, ajeno("cuarta", "Dora barre el patio"))
    assert not sube()
    esc.retirar_fuente(V, l.doc, autor="ana", motivo="prueba")
    assert sube()


def test_un_nombre_corto_que_desaparece_no_cierra_nada(esc):  # noqa: F811
    l = Lote("v1", ambito=P1, nivel="partida", doc="cuaderno")
    e = l.frase("Dora, llamada Eco, canta")
    l.entidad("Dora", e, alias=[("Eco", [e])])
    publicar(esc, l)
    corregir(esc, "cambiar_visibilidad", [ent("Dora")], {"nivel": "secreto", "ambito_id": P1.ambito_id, "elementos": [
        elemento("alias", ent("Dora"), "Eco").model_dump(mode="json")]})
    ecos, paga = "Dora oye ecos en la cueva vieja", "Eco paga la cena de todos"
    publicar(esc, version(2, [[ecos], [NUEVA]]))
    assert a_la_vista(esc)[0] == hechos(ecos, NUEVA) and avisados(esc) == set()
    publicar(esc, version(3, [[ecos], [NUEVA], [paga]]))
    assert a_la_vista(esc)[0] == hechos(ecos, NUEVA)


def test_un_documento_mas_reservado_cierra_lo_que_solo_se_apoya_en_el(esc):  # noqa: F811
    publicar(esc, l := version(1, V1))
    otra = Lote("otra", ambito=P1, nivel="partida", doc="otra")
    e = otra.frase(CANTA)
    otra.afirma(otra.entidad("Dora", e), "cuenta", CANTA, e)
    publicar(esc, otra)
    antes = a_la_vista(esc)
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="cierra")
    solo_la_otra = (hechos(CANTA), {CANTA})
    assert a_la_vista(esc) == solo_la_otra and nodo(esc, M.ENTIDAD, ent("Dora"))["nivel"] == "partida"
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "partida"}, n="abre")
    assert a_la_vista(esc) == solo_la_otra                   # abrirlo no abre en cascada
    corregir(esc, "deshacer", [l.doc], undo_of=derive_id("cor", V, "cambiar_visibilidad", "abre"), n="d1")
    corregir(esc, "deshacer", [l.doc], undo_of=derive_id("cor", V, "cambiar_visibilidad", "cierra"), n="d2")
    assert a_la_vista(esc) == antes


def test_una_entidad_que_solo_sale_en_el_documento_reservado_deja_de_verse(esc):  # noqa: F811
    l = Lote("v1", ambito=P1, nivel="partida", doc="cuaderno")
    l.entidad("Eva", l.frase("Eva manda el puerto"))
    publicar(esc, l)
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"})
    assert not leer(esc, lambda b: visible(b, M.ENTIDAD, ent("Eva"), jugador(b, P1, None, 99)))


# ----------------------------------------------------------------- deshacer, con versiones publicadas después
def deshacer(esc, l, op_n, n):  # noqa: F811
    return corregir(esc, "deshacer", [l.doc], undo_of=derive_id("cor", V, "cambiar_visibilidad", op_n), n=n)


@pytest.mark.parametrize("de_una_vez", [False, True])
def test_deshacer_una_apertura_cierra_tambien_lo_que_se_publico_despues(esc, de_una_vez):  # noqa: F811
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "fragmento")
    texto = NUEVA if de_una_vez else RETOCADO
    publicar(esc, l := version(2, [[CANTA], [texto], [MAR]]))
    if de_una_vez:
        corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "partida", "por_decidir": True}, n="abre")
    else:
        decidir(esc, 2, texto, "abre")
    publicar(esc, l3 := version(3, [[MAR], [CANTA], [texto]]))
    assert texto in a_la_vista(esc)[1]
    a = esc.alcance_de_deshacer(V, derive_id("cor", V, "cambiar_visibilidad", "abre"))      # también lo de la versión posterior
    de_v3 = {e.id: set(e.niveles) for e in a.elementos}
    assert a.codigo is None and {"partida", "secreto"} <= de_v3[l3.frases[2]["id"]] and {"partida", "secreto"} <= de_v3[cita_de(esc, 3, texto)["id"]]
    deshacer(esc, l, "abre", "d")
    assert a_la_vista(esc) == (hechos(CANTA, MAR), {CANTA, MAR})
    assert avisados(esc) == {l.frases[1]["id"], l3.frases[2]["id"]}
    publicar(esc, version(4, [[texto], [MAR], [CANTA]]))
    assert a_la_vista(esc) == (hechos(CANTA, MAR), {CANTA, MAR})


@pytest.mark.parametrize("pieza", ["fragmento", "cita", "afirmacion"])
def test_deshacer_una_ocultacion_abre_lo_que_la_heredo_despues(esc, pieza):  # noqa: F811
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, pieza)
    publicar(esc, version(2, [[CANTA], [RETOCADO], [NUEVA], [MAR]]))
    publicar(esc, version(3, [[SECRETO], [CANTA], [RETOCADO, NUEVA], [MAR]]))
    assert a_la_vista(esc)[0] == hechos(CANTA, MAR)
    deshacer(esc, l, "1", "d")
    assert a_la_vista(esc)[1] == {CANTA, SECRETO, RETOCADO, NUEVA, MAR} and avisados(esc) == set()
    assert a_la_vista(esc)[0] >= hechos(CANTA, SECRETO, RETOCADO, NUEVA, MAR)


def test_deshacer_no_toca_lo_que_alguien_decidio_despues_ni_abre_lo_que_cerro_otra_orden(esc):  # noqa: F811
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "cita")
    publicar(esc, l2 := version(2, [[SECRETO, OTRA], [CANTA], [MAR]]))
    decidir(esc, 2, CANTA, "aparte", "secreto")                               # expresa: se queda
    corregir(esc, "cambiar_visibilidad", [l2.frases[0]["id"]], {"nivel": "secreto"}, n="fragmento")
    deshacer(esc, l, "1", "d")
    assert SECRETO not in {e["cita"] for e in nodos(esc, M.EVIDENCIA) if e["nivel"] == "partida" and e["chunk_id"] == l2.frases[0]["id"]}
    assert cita_de(esc, 2, CANTA)["nivel"] == "secreto"


@pytest.mark.parametrize("cierra", [True, False])
def test_deshacer_el_nivel_del_documento_alcanza_a_lo_publicado_mientras(esc, cierra):  # noqa: F811
    publicar(esc, l := version(1, V1))
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="cierra")
    if not cierra:
        corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "partida"}, n="abre")
    l = version(2, [[CANTA], [NUEVA]])
    for f in l.frases:
        f["nivel"] = "secreto" if cierra else "partida"
    publicar(esc, l)
    assert (NUEVA in a_la_vista(esc)[1]) == (not cierra)
    deshacer(esc, l, "cierra" if cierra else "abre", "d")
    assert NUEVA not in a_la_vista(esc)[1]
    if cierra:                                                                # su fuente no dijo qué sería sin esa orden
        assert avisados(esc) == {f["id"] for f in l.frases}


def test_no_se_deshace_lo_que_otra_orden_posterior_tambien_oculta(esc):  # noqa: F811
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "cita")
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="todo")
    corregir(esc, "cambiar_visibilidad", [l.frases[1]["id"]], {"nivel": "secreto"}, n="fragmento")
    primera, *despues = (derive_id("cor", V, "cambiar_visibilidad", n) for n in ("1", "todo", "fragmento"))
    antes = esc.almacen.volcado(V)
    r = corregir(esc, "deshacer", [l.doc], undo_of=primera, n="pronto", estado="rechazado")
    assert codigos(r) == {"DESHACER_ANTES_LA_POSTERIOR"} and r.deshacer_antes == despues[::-1]
    a = esc.alcance_de_deshacer(V, primera)
    assert (a.codigo, a.deshacer_antes) == ("DESHACER_ANTES_LA_POSTERIOR", despues[::-1])
    assert cita_de(esc, 1, SECRETO)["id"] in {e.id for e in a.elementos} and {"partida", "secreto"} <= set(a.niveles)
    assert esc.almacen.volcado(V) == antes
    deshacer(esc, l, "fragmento", "d0")
    deshacer(esc, l, "todo", "d1")
    deshacer(esc, l, "1", "d2")
    assert a_la_vista(esc)[1] == {CANTA, SECRETO, MAR}


def test_lo_que_abrio_una_orden_y_se_fue_a_otra_partida_no_se_cierra_deshaciendola(esc):  # noqa: F811
    publicar(esc, l := version(1, V1))
    hecho, = [a["afirmacion_id"] for a in nodos(esc, M.APOYO, evidencia_id=cita_de(esc, 1, SECRETO)["id"])]
    corregir(esc, "cambiar_visibilidad", [hecho], {"nivel": "secreto"}, n="cierra")
    corregir(esc, "cambiar_visibilidad", [hecho], {"nivel": "partida"}, n="abre")
    mover(esc, l, P2)
    abre = derive_id("cor", V, "cambiar_visibilidad", "abre")
    assert codigos(corregir(esc, "deshacer", [l.doc], undo_of=abre, n="d", estado="rechazado")) == {"APERTURA_EN_OTRO_AMBITO"}
    a = esc.alcance_de_deshacer(V, abre)
    assert a.codigo == "APERTURA_EN_OTRO_AMBITO" and hecho in {e.id for e in a.elementos}


# ----------------------------------------------------------------- qué palabras son propias de lo ocultado
def test_una_palabra_corriente_que_se_lee_en_otro_fragmento_no_hace_heredar(esc):  # noqa: F811
    """El fragmento ocultado es largo y no se cita: «porque» y «estaba» también se leen en otro, que tampoco se cita."""
    largo = "La llave de plata seguía escondida porque nadie sabía dónde estaba el altar viejo"
    otro = "Hubo fiesta porque el barco nuevo estaba por fin en el muelle"
    publicar(esc, l := version(1, [[CANTA], [largo], [otro]], citadas=[CANTA]))
    corregir(esc, "cambiar_visibilidad", [l.frases[1]["id"]], {"nivel": "secreto"})
    nueva, suya = "Dora rio porque su hermana estaba contenta", "Dora buscó plata en la playa"
    publicar(esc, l := version(2, [[CANTA], [nueva], [suya], [otro]], citadas=[CANTA, nueva, suya]))
    assert avisados(esc) == {l.frases[1]["id"], l.frases[2]["id"]}
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "partida", "por_decidir": True}, n="todo")
    assert a_la_vista(esc)[1] == {CANTA, nueva} and avisados(esc) == {l.frases[2]["id"]}


@pytest.mark.parametrize("oculto, retocado", [
    ("Eva robó aquel collar", "Fue Eva quien entró primero"), ("El tesoro pesa 13 libras", "Son 13 pasos hacia dentro")])
def test_un_nombre_corto_o_una_cifra_tambien_delatan(esc, oculto, retocado):  # noqa: F811
    publicar(esc, version(1, [[CANTA], [oculto], [MAR]]))
    corregir(esc, "cambiar_visibilidad", [cita_de(esc, 1, oculto)["id"]], {"nivel": "secreto"})
    publicar(esc, l := version(2, [[CANTA], [retocado], [MAR], [NUEVA]]))
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "partida", "por_decidir": True}, n="todo")
    assert a_la_vista(esc)[1] == {CANTA, MAR, NUEVA} and avisados(esc) == {l.frases[1]["id"]}


# ----------------------------------------------------------------- lo que cambia entre mirar y ordenar (`vista`)
def revision(esc):  # noqa: F811
    return nodo(esc, M.BOVEDA, V)["revision"]


def ajeno(nombre="ajena", frase=CANTA):
    """Otro documento de la misma partida: publicarlo no toca nada del cuaderno."""
    l = Lote(nombre, ambito=P1, nivel="partida", doc=nombre)
    e = l.frase(frase)
    l.afirma(l.entidad("Dora", e), "cuenta", frase, e)
    return l


def rechaza(esc, objetivos, payload):  # noqa: F811
    antes = esc.almacen.volcado(V)
    r = corregir(esc, "cambiar_visibilidad", objetivos, payload, n="tarde", estado="rechazado")
    assert codigos(r) == {"VISTA_CAMBIADA"} and esc.almacen.volcado(V) == antes


@pytest.mark.parametrize("caso", ["por_decidir", "documento", "fragmento"])
def test_no_se_abre_lo_que_llego_despues_de_mirar(esc, caso):  # noqa: F811
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "fragmento")
    publicar(esc, l := version(2, [[CANTA], [NUEVA], [MAR]]))                 # NUEVA espera decisión
    objetivo, payload = l.doc, {"nivel": "general"}
    if caso == "por_decidir":
        payload = {"nivel": "partida", "por_decidir": True}
    elif caso == "fragmento":
        objetivo = l.frases[0]["id"]
    visto = {"revision": revision(esc)}
    publicar(esc, ajeno())                                                    # no va con esta orden
    if caso == "fragmento":                                                   # el mismo fragmento, leído otra vez: una cita más
        otra = Lote("v2-otra-lectura", ambito=P1, nivel="partida", doc="cuaderno", revision=2)
        otra.frase(CANTA, citada=False)
        e = otra.cita("Dora canta cada noche")
        otra.afirma(otra.entidad("Dora", e), "suele", "cantar", e)
        otra.frase(NUEVA, citada=False), otra.frase(MAR, citada=False)
        publicar(esc, otra)
    else:
        publicar(esc, version(3, [[CANTA], [NUEVA], [OTRA], [MAR]]))
    rechaza(esc, [objetivo], {**payload, "vista": visto})
    corregir(esc, "cambiar_visibilidad", [objetivo], {**payload, "vista": {"revision": revision(esc)}}, n="vista")


def test_lo_ajeno_y_los_pasos_propios_no_estorban_y_lo_de_otra_persona_si(esc):  # noqa: F811
    publicar(esc, l := version(1, V1))
    canta, secreto, _ = (f["id"] for f in l.frases)
    visto = {"revision": revision(esc)}
    publicar(esc, ajeno())
    corregir(esc, "cambiar_visibilidad", [canta], {"nivel": "secreto", "vista": visto}, n="paso1")
    paso = derive_id("cor", V, "cambiar_visibilidad", "paso1")
    rechaza(esc, [canta], {"nivel": "partida", "vista": visto})               # sin decir que el paso anterior es suyo
    corregir(esc, "cambiar_visibilidad", [canta], {"nivel": "partida", "vista": {**visto, "tras": [paso]}}, n="paso2")
    corregir(esc, "retractar", [ent("Dora")], n="otra")
    corregir(esc, "cambiar_visibilidad", [secreto], {"nivel": "secreto", "vista": visto}, n="paso3")
    for mala in ({}, {"revision": revision(esc) + 1}, {"revision": True}, {**visto, "tras": [derive_id("cor", V, "no")]}):
        r = corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "general", "vista": mala}, n="mala", estado="rechazado")
        assert codigos(r) == {"CORRECCION_NO_APLICABLE"}


def _dice(doc, quien, que, alias=None):
    l = Lote(doc, ambito=P1, nivel="partida", doc=doc)
    e = l.frase(f"{quien} dice que {que}")
    return l, l.afirma(l.entidad(quien, e, alias=[(alias, [e])] if alias else []), "dice", que, e)


@pytest.mark.parametrize("caso", ["editar un hecho", "editar una entidad", "retractar", "fusionar", "separar"])
def test_no_se_corrige_lo_que_ha_cambiado_desde_que_se_miro(esc, caso):  # noqa: F811
    l, hecho = _dice("una", "Dora", "viene el barco")
    publicar(esc, l)
    publicar(esc, _dice("dos", "Eva", "hace frío")[0])
    op, objetivo, payload, llega = {
        "editar un hecho": ("editar", hecho, {"cambios": {"polarity": "negativa"}}, ("Dora", "viene el barco")),   # otra fuente lo dice
        "editar una entidad": ("editar", ent("Dora"), {"nombre": "Dora la Vieja"}, ("Dora", "viene el barco", "la Vecina")),
        "retractar": ("retractar", ent("Dora"), {}, ("Dora", "llueve")),
        "separar": ("separar", ent("Dora"), {"nombre": "Dora la menor", "tipo": {"code": "persona", "label_es": "persona"}}, ("Dora", "llueve")),
        "fusionar": ("fusionar", ent("Eva"), {"superviviente": ent("Dora"), "revela_identidad": True}, ("Dora", "llueve"))}[caso]
    visto = {"revision": revision(esc)}
    publicar(esc, _dice("tres", *llega)[0])
    antes = esc.almacen.volcado(V)
    r = corregir(esc, op, [objetivo], {**payload, "vista": visto}, n="tarde", estado="rechazado")
    assert codigos(r) == {"VISTA_CAMBIADA"} and esc.almacen.volcado(V) == antes
    visto = {"revision": revision(esc)}
    publicar(esc, _dice("ajena", "Zoe", "truena")[0])                         # no va con esta orden
    corregir(esc, op, [objetivo], {**payload, "vista": visto}, n="vista")
    if op in ("retractar", "fusionar"):                                       # ya lo ha hecho otra persona: tampoco lo había visto
        r = corregir(esc, op, [objetivo], {**payload, "vista": visto}, n="repetida", estado="rechazado")
        assert codigos(r) == {"VISTA_CAMBIADA"}
    corregir(esc, "deshacer", [objetivo], undo_of=derive_id("cor", V, op, "vista"))
    assert nodo(esc, M.ENTIDAD, ent("Eva"))["estado"] == nodo(esc, M.ENTIDAD, ent("Dora"))["estado"] == "vigente"


def test_deshacer_una_retirada_no_publica_lo_que_dijo_una_fuente_que_no_se_ha_visto(esc):  # noqa: F811
    """La fuente que lo repite se publica entera: solo consta que espera en lo retirado."""
    l, hecho = _dice("una", "Dora", "viene el barco")
    publicar(esc, l)
    corregir(esc, "retractar", [hecho])
    retirada, visto = derive_id("cor", V, "retractar", "1"), {"revision": revision(esc)}
    assert esc.publish(*_dice("otra", "Dora", "viene el barco")[0].lote()).state != "rechazado"
    assert len(nodos(esc, M.APOYO, afirmacion_id=hecho)) == 1
    r = corregir(esc, "deshacer", [hecho], {"vista": visto}, n="tarde", estado="rechazado", undo_of=retirada)
    assert codigos(r) == {"VISTA_CAMBIADA"}
    corregir(esc, "deshacer", [hecho], {"vista": {"revision": revision(esc)}}, undo_of=retirada)
    assert len(nodos(esc, M.APOYO, afirmacion_id=hecho)) == 2


def test_cuenta_como_cambio_que_su_documento_deje_de_decirlo(esc):  # noqa: F811
    """No añade ni quita apoyos: otra fuente lo sigue diciendo y sigue vigente. Pero lo que se miró no es lo que hay."""
    publicar(esc, version(1, V1))
    publicar(esc, ajeno())
    hecho, visto = derive_id("clm", V, f"1-{CANTA}"), {"revision": revision(esc)}
    publicar(esc, version(2, [[SECRETO], [MAR]]))
    assert nodo(esc, M.AFIRMACION, hecho)["estado"] == "vigente"
    r = corregir(esc, "editar", [hecho], {"cambios": {"polarity": "negativa"}, "vista": visto}, n="tarde", estado="rechazado")
    assert codigos(r) == {"VISTA_CAMBIADA"}
    corregir(esc, "editar", [hecho], {"cambios": {"polarity": "negativa"}, "vista": {"revision": revision(esc)}}, n="vista")


@pytest.mark.parametrize("caso", ["cierra el documento", "cierra un fragmento", "abre uno a uno", "abre de una vez", "deshace",
                                  "deshace una apertura"])
def test_la_consulta_dice_lo_mismo_que_luego_hace_la_orden(esc, caso):  # noqa: F811
    publicar(esc, l := version(1, V1))
    if caso != "cierra un fragmento":
        ocultar(esc, l, "fragmento")
    publicar(esc, l2 := version(2, [[CANTA], [RETOCADO], [NUEVA], [MAR]]))
    if caso == "deshace una apertura":
        decidir(esc, 2, RETOCADO, "abre")
        publicar(esc, version(3, [[MAR], [CANTA], [RETOCADO]]))
    primera, abre = (derive_id("cor", V, "cambiar_visibilidad", n) for n in ("1", "abre"))
    op, objetivo, payload, kw = {
        "cierra el documento": ("cambiar_visibilidad", l.doc, {"nivel": "secreto"}, {}),
        "cierra un fragmento": ("cambiar_visibilidad", l2.frases[1]["id"], {"nivel": "secreto"}, {}),
        "abre uno a uno": ("cambiar_visibilidad", l2.frases[1]["id"], {"nivel": "partida"}, {}),
        "abre de una vez": ("cambiar_visibilidad", l.doc, {"nivel": "partida", "por_decidir": True}, {}),
        "deshace": ("deshacer", l.doc, {}, {"undo_of": primera}),
        "deshace una apertura": ("deshacer", l.doc, {}, {"undo_of": abre})}[caso]
    orden = Correction(schema_version="1.2.0", correction_id=derive_id("cor", V, op, "orden"), vault_id=V, op=op, target_ids=[objetivo],
                       payload=payload, reason_es="prueba", author="direccion", created_at=T0, **kw)

    def mirar():
        """De cada elemento, su nivel y su estado; y los fragmentos y citas que esperan."""
        return ({(e, i): (r["nivel"], r["estado"]) for (e, i), r in esc.almacen.volcado(V).items() if e in ETIQUETA_DE.values()},
                {i for a in nodos(esc, M.AVISO, clase="por_decidir", estado="pendiente") for i in [*a["elementos"], *a["evidencias"]]})
    (antes, esperaban), copia, revisiones = mirar(), esc.almacen.volcado(V), revision(esc)
    a = esc.alcance_de(orden)
    assert (a.codigo, a.revision) == (None, revisiones) and esc.almacen.volcado(V) == copia
    r = esc.apply_correction(orden)
    despues, esperan = mirar()
    dichos = {(e.etiqueta, e.id): e for e in a.elementos if e.etiqueta != M.AVISO}
    cambian = {k for k in antes.keys() | despues.keys() if antes.get(k) != despues.get(k)}
    assert r.state == "publicado" and cambian and {k for k, e in dichos.items() if e.cambio in ("aparece", "desaparece", "abre", "cierra")} == cambian
    for k, e in dichos.items():
        assert ((e.nivel_antes, e.estado_antes), (e.nivel_despues, e.estado_despues)) == (antes.get(k, (None, None)), despues[k])
        assert (e.por_decidir, e.pasa_a_esperar) == (k[1] in esperan, k[1] in esperan - esperaban)
        assert k not in cambian or e.cambio == ("abre" if e.nivel_despues == "partida" else "cierra")
    assert (esperan ^ esperaban) <= {i for _, i in dichos}
    assert a.decisiones_sustituidas == getattr(r, "decisiones_sustituidas", [])


def test_la_consulta_de_una_orden_que_no_se_puede_dar_dice_por_que(esc):  # noqa: F811
    publicar(esc, l := version(1, V1))
    orden = Correction(schema_version="1.2.0", correction_id=derive_id("cor", V, "orden"), vault_id=V, op="cambiar_visibilidad", target_ids=[l.doc],
                       payload={"nivel": "partida", "por_decidir": True}, reason_es="prueba", author="direccion", created_at=T0)
    a = esc.alcance_de(orden)                                                 # no hay nada por decidir
    assert a.codigo == esc.apply_correction(orden).rejected[0].code == "CORRECCION_NO_APLICABLE" and not a.registros
    assert [(e.id, e.cambio, e.nivel_antes, e.despues) for e in a.elementos] == [(l.doc, None, "partida", None)]


@pytest.mark.parametrize("caso", ["ajena", "version", "posterior"])
def test_no_se_deshace_sobre_lo_que_ha_cambiado_desde_que_se_miro(esc, caso):  # noqa: F811
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "cita")
    primera = derive_id("cor", V, "cambiar_visibilidad", "1")
    visto = {"revision": esc.alcance_de_deshacer(V, primera).revision}
    for mala in ({}, {"revision": revision(esc) + 1}):
        r = corregir(esc, "deshacer", [l.doc], {"vista": mala}, n="mala", estado="rechazado", undo_of=primera)
        assert codigos(r) == {"CORRECCION_NO_APLICABLE"}
    if caso == "ajena":                                                       # otro documento y otra cita del mismo
        publicar(esc, ajeno())
        corregir(esc, "cambiar_visibilidad", [cita_de(esc, 1, MAR)["id"]], {"nivel": "secreto"}, n="otra")
    elif caso == "version":                                                   # deshacer abriría también lo que lo heredó
        publicar(esc, version(2, [[CANTA], [RETOCADO], [MAR]]))
    else:                                                                     # la impide una orden que quien pide no ha visto
        corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="todo")
    if caso != "ajena":
        antes = esc.almacen.volcado(V)
        r = corregir(esc, "deshacer", [l.doc], {"vista": visto}, n="tarde", estado="rechazado", undo_of=primera)
        assert codigos(r) == {"VISTA_CAMBIADA"} and not getattr(r, "deshacer_antes", None) and esc.almacen.volcado(V) == antes
        visto = {"revision": esc.alcance_de_deshacer(V, primera).revision}
    r = corregir(esc, "deshacer", [l.doc], {"vista": visto}, n="d", undo_of=primera, estado="rechazado" if caso == "posterior" else "publicado")
    assert codigos(r) == ({"DESHACER_ANTES_LA_POSTERIOR"} if caso == "posterior" else set())


@pytest.mark.parametrize("caso", ["cita", "reponer", "reservada", "ajena"])
def test_no_se_oculta_un_nombre_que_ha_pasado_a_leerse_en_otro_sitio(esc, caso):  # noqa: F811
    publicar(esc, version(1, V1))
    publicar(esc, previa := ajeno("previa", "Dora paga la cena"))
    if caso == "reponer":
        esc.retirar_fuente(V, previa.doc, autor="ana", motivo="prueba")
    orden = {"nivel": "secreto", "ambito_id": P1.ambito_id,
             "elementos": [elemento("nombre", ent("Dora"), "Dora").model_dump(mode="json")]}
    visto = {"revision": revision(esc)}
    if caso == "reponer":
        esc.reponer_fuente(V, previa.doc, autor="ana", motivo="prueba")
    else:
        l = Lote("nueva", ambito=P1, nivel="secreto" if caso == "reservada" else "partida", doc="nueva")
        frase = "Eva manda el puerto" if caso == "ajena" else "Eva y Dora mandan el puerto"
        l.entidad("Eva", l.frase(frase))
        publicar(esc, l)
    if caso in ("cita", "reponer"):
        rechaza(esc, [ent("Dora")], {**orden, "vista": visto})
        visto = {"revision": revision(esc)}
    corregir(esc, "cambiar_visibilidad", [ent("Dora")], {**orden, "vista": visto}, n="vista")


# ----------------------------------------------------------------- lo que restringe a la pieza misma
CENA = "Dora, la Dama para unos y la Vecina para otros, organiza una cena"
MOTOR = {"nivel": "director", "origen": "indicada_en_texto", "reason_code": "prueba", "reason_es": "lo dice el texto"}


@pytest.mark.parametrize("caso", ["deshacer", "de una vez"])
def test_lo_que_nace_cerrado_no_pierde_su_propia_restriccion_al_reabrirse(esc, caso):  # noqa: F811
    """Nace mientras su fragmento está cerrado, así que en su nivel no se nota que además es reservado por sí mismo."""
    publicar(esc, version(1, [[CANTA], [CENA if caso == "deshacer" else SECRETO], [MAR]]))
    corregir(esc, "cambiar_visibilidad", [cita_de(esc, 1, CENA if caso == "deshacer" else SECRETO)["chunk_id"]], {"nivel": "secreto"})
    l = version(2, [[CANTA], [CENA], [MAR]])
    e, = [x for x, n in l.evs.items() if n == 1]
    d, cena = ent("Dora"), l.entidad("la cena", e, is_event=True)
    l.afirma(d, "opina", CENA, e)
    va = l.afirma(d, "sospecha", CENA, e, restriccion_propuesta=MOTOR)
    l.ents[d]["aliases"] = [{"text": "la Vecina", "kind": "alias", "evidence_ids": [e]},
                            {"text": "la Dama", "kind": "alias", "evidence_ids": [e], "restriccion_propuesta": MOTOR}]
    l.entidad("Luis", e, description_es="Un vecino", description_evidence_ids=[e])
    l.entidad("Zoe", e, description_es="Una espía", description_evidence_ids=[e], restriccion_propuesta=MOTOR)
    l.eventos.append({"event_id": cena, "evidence_ids": [e], "claim_ids": [va], "decision": l.claims[0]["decision"],
                      "restriccion_propuesta": MOTOR})
    l.frases, resto = l.frases[:2], l.frases[2:]                             # la región, en el fragmento de la cena
    l.afirma(d, "dibuja", "la bodega", l.region("Plano de una bodega tapiada", "director"))
    l.frases += resto
    publicar(esc, l)

    def niveles():
        uno = {(q, f["texto"]): f["nivel"] for q, etiqueta in (("nombre", M.NOMBRE), ("descripción", M.DESCRIPCION)) for f in nodos(esc, etiqueta)}
        uno |= {("hecho", r["predicado_codigo"]): r["nivel"] for r in nodos(esc, M.AFIRMACION)}
        uno |= {("evento", ""): nodo(esc, M.EVENTO, cena)["nivel"], ("entidad", "Zoe"): nodo(esc, M.ENTIDAD, ent("Zoe"))["nivel"],
                ("entidad", "Luis"): nodo(esc, M.ENTIDAD, ent("Luis"))["nivel"], ("cita", "cena"): cita_de(esc, 2, CENA)["nivel"],
                ("cita", "plano"): cita_de(esc, 2, "Plano de una bodega tapiada")["nivel"]}
        return uno
    reservado = {("hecho", "sospecha"), ("hecho", "dibuja"), ("nombre", "la Dama"), ("descripción", "Una espía"), ("entidad", "Zoe"),
                 ("evento", ""), ("cita", "plano")}
    abierto = {("hecho", "opina"), ("nombre", "la Vecina"), ("nombre", "Zoe"), ("descripción", "Un vecino"), ("entidad", "Luis"), ("cita", "cena")}
    assert {k: v for k, v in niveles().items() if k in reservado | abierto} == dict.fromkeys(reservado | abierto, "secreto")
    if caso == "deshacer":
        deshacer(esc, l, "1", "d")
    else:
        corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "partida", "por_decidir": True}, n="todo")
    assert {k: v for k, v in niveles().items() if k in reservado | abierto} == {
        **dict.fromkeys(reservado, "director"), **dict.fromkeys(abierto, "partida")}


def test_lo_que_se_funde_con_algo_reservado_mientras_esta_cerrado_no_se_abre_al_deshacer(esc):  # noqa: F811
    l = version(1, V1)
    eva = l.entidad("Eva", next(iter(l.evs)))
    rie = l.afirma(eva, "rie", "mucho", next(iter(l.evs)))
    publicar(esc, l)
    corregir(esc, "cambiar_visibilidad", [eva], {"nivel": "director"}, n="eva")
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="todo")
    corregir(esc, "fusionar", [eva], {"superviviente": ent("Dora"), "revela_identidad": True})
    deshacer(esc, l, "todo", "d")
    assert nodo(esc, M.AFIRMACION, rie)["nivel"] == "director" and a_la_vista(esc)[0] == hechos(CANTA, SECRETO, MAR)
    suyo, = nodos(esc, M.NOMBRE, texto="Eva")                # no sale de sus apoyos, como el hecho: solo lo cierra la fusión
    assert suyo["nivel"] == "director"


def test_lo_que_se_cerro_por_decir_lo_que_alguien_oculto_cierra_a_aquello_con_lo_que_se_une(esc):  # noqa: F811
    """Nadie nombró «esconde»: nació cerrado porque sale del texto de lo que alguien ocultó."""
    l = Lote("otra", ambito=P1, nivel="partida", doc="otra")
    e = l.frase("Eva esconde algo")
    l.afirma(l.entidad("Eva", e), "esconde", SECRETO, e)
    for x in (l, version(1, V1)):
        publicar(esc, x)
    corregir(esc, "cambiar_visibilidad", [derive_id("clm", V, f"1-{SECRETO}")], {"nivel": "secreto"})
    publicar(esc, version(2, V1))
    de_dora, = nodos(esc, M.AFIRMACION, sujeto_id=ent("Dora"), predicado_codigo="esconde")
    assert de_dora["hereda_de"] and a_la_vista(esc)[0] == hechos(CANTA, MAR) | {("esconde", SECRETO)}      # lo que dice «otra» de Eva
    corregir(esc, "fusionar", [ent("Eva")], {"superviviente": ent("Dora"), "revela_identidad": True})
    assert a_la_vista(esc)[0] == hechos(CANTA, MAR)


def test_lo_que_junta_dos_pasajes_ocultos_con_niveles_que_no_se_comparan_vuelve_al_de_su_fuente(esc):  # noqa: F811
    """Nace sin clasificar, por lo que hereda. Deshecho todo lo que lo cerraba, es lo que declaró su fuente, y se ve otra vez."""
    publicar(esc, l := version(1, V1))
    corregir(esc, "cambiar_visibilidad", [cita_de(esc, 1, SECRETO)["chunk_id"]], {"nivel": "personaje"}, n="uno")
    corregir(esc, "cambiar_visibilidad", [cita_de(esc, 1, MAR)["chunk_id"]], {"nivel": "secreto"}, n="otro")
    publicar(esc, version(2, [[CANTA, SECRETO, MAR]]))
    junto = cita_de(esc, 2, CANTA)["chunk_id"]
    assert nodo(esc, M.FRAGMENTO, junto)["nivel"] == "pendiente_clasificacion" and a_la_vista(esc) == (set(), {CANTA})
    deshacer(esc, l, "otro", "d1")
    assert (nodo(esc, M.FRAGMENTO, junto)["nivel"], a_la_vista(esc)) == ("personaje", (set(), {CANTA, MAR}))
    deshacer(esc, l, "uno", "d2")
    f = nodo(esc, M.FRAGMENTO, junto)
    assert (f["nivel"], f["niveles_origen"], cita_de(esc, 2, CANTA)["nivel"]) == ("partida", ["partida"], "partida")
    assert a_la_vista(esc)[0] >= hechos(CANTA, MAR) and not avisados(esc)


@pytest.mark.parametrize("como", ["editar", "separar"])
def test_lo_que_una_persona_atribuye_a_alguien_reservado_no_se_abre_al_deshacer(esc, como):  # noqa: F811
    """Su fuente nunca nombró a esa persona: consta por la fusión, no por lo que se ingirió."""
    l = version(1, V1)
    quien, suyo = l.entidad("Eva", next(iter(l.evs))), derive_id("clm", V, f"1-{MAR}")
    publicar(esc, l)
    if como == "editar":
        corregir(esc, "editar", [suyo], {"cambios": {"subject_id": quien}})
    else:
        corregir(esc, "separar", [ent("Dora")], {"nombre": "La otra", "tipo": {"code": "persona", "label_es": "persona"}, "afirmaciones": [suyo]})
        quien = derive_id("ent", V, "separada", derive_id("cor", V, "separar", "1"))
    corregir(esc, "cambiar_visibilidad", [quien], {"nivel": "director"}, n="quien")
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="todo")
    corregir(esc, "fusionar", [quien], {"superviviente": ent("Dora"), "revela_identidad": True})
    deshacer(esc, l, "todo", "d")
    assert nodo(esc, M.AFIRMACION, suyo)["nivel"] == "director" and a_la_vista(esc)[0] == hechos(CANTA, SECRETO)


def _fundida_con_reservada(esc, *ordenes):  # noqa: F811
    """Dora y Eva cuentan lo mismo, cada una en su documento, y Eva es reservada. Se dan las `ordenes` y Eva pasa a ser Dora.
    Devuelve lo de cada una: (documento, hecho, equivalencia con Zoe)."""
    res = {}
    for quien, doc in (("Dora", "cuaderno"), ("Eva", "otra")):
        l = Lote(doc, ambito=P1, nivel="partida", doc=doc)
        e = l.frase(f"{quien} dice, como Zoe: {CANTA}")
        x, zoe = l.entidad(quien, e), l.entidad("Zoe", e)
        hecho = l.afirma(x, "cuenta", CANTA, e)
        l.opera("equivalencia", [x, zoe], e)
        publicar(esc, l)
        igual, = [q["id"] for q in nodos(esc, M.EQUIVALENCIA) if x in q["entidades"]]
        res |= {f"{quien} documento": l.doc, f"{quien} hecho": hecho, f"{quien} equivalencia": igual}
    corregir(esc, "cambiar_visibilidad", [ent("Eva")], {"nivel": "director"}, n="eva")
    for n, (que, nivel) in enumerate(ordenes):
        corregir(esc, "cambiar_visibilidad", [res[que]], {"nivel": nivel}, n=f"orden{n}")
    corregir(esc, "fusionar", [ent("Eva")], {"superviviente": ent("Dora"), "revela_identidad": True})
    return res


def test_una_fusion_posterior_cierra_tambien_lo_que_alguien_abrio_por_su_nombre(esc):  # noqa: F811
    ids = _fundida_con_reservada(esc, ("Dora hecho", "secreto"), ("Eva hecho", "partida"), ("Eva documento", "secreto"))
    corregir(esc, "deshacer", [ids["Eva documento"]], undo_of=derive_id("cor", V, "cambiar_visibilidad", "orden2"))
    r = nodo(esc, M.AFIRMACION, ids["Eva hecho"])
    assert (r["estado"], r["nivel_humano"], r["nivel"]) == ("unida", True, "director")


@pytest.mark.parametrize("que", ["hecho", "documento", "equivalencia"])
def test_lo_que_se_le_unio_mientras_estaba_cerrado_no_se_olvida_al_reabrirlo(esc, que):  # noqa: F811
    ids = _fundida_con_reservada(esc, (f"Dora {que}", "secreto"))
    corregir(esc, "deshacer", [ids[f"Dora {que}"]], undo_of=derive_id("cor", V, "cambiar_visibilidad", "orden0"))
    visto = "equivalencia" if que == "equivalencia" else "hecho"
    # Lo sostiene también, por sí solo, lo que decía el documento de Dora, que ve la partida: con esa cita, y sin la de Eva.
    assert nodo(esc, M.EQUIVALENCIA if que == "equivalencia" else M.AFIRMACION, ids[f"Dora {visto}"])["nivel"] == "partida"

    def citas(b):
        ctx, ident = jugador(b, P1, None, 99), ids[f"Dora {visto}"]
        suyas = evidencias_para(b, b.nodo(M.EQUIVALENCIA, ident), ctx) if que == "equivalencia" else ver_afirmacion(b, ident, ctx).evidencias_visibles
        return [b.nodo(M.EVIDENCIA, i)["cita"] for i in suyas]
    assert leer(esc, citas) == [f"Dora dice, como Zoe: {CANTA}"]


@pytest.mark.parametrize("antes", [(), (("Dora hecho", "partida"),)], ids=["solo", "y alguien había abierto el otro"])
def test_si_alguien_cerro_lo_que_se_le_unio_no_se_abre_al_reabrirlo(esc, antes):  # noqa: F811
    ids = _fundida_con_reservada(esc, *antes, ("Eva hecho", "director"), ("Dora hecho", "secreto"))
    corregir(esc, "deshacer", [ids["Dora hecho"]], undo_of=derive_id("cor", V, "cambiar_visibilidad", f"orden{len(antes) + 1}"))
    assert nodo(esc, M.AFIRMACION, ids["Dora hecho"])["nivel"] == "director" and hechos(CANTA).isdisjoint(a_la_vista(esc)[0])


@pytest.mark.parametrize("formato", [None, M.FORMATO - 1, M.FORMATO + 1])
def test_lo_publicado_con_otra_version_del_escritor_solo_se_lee(esc, formato):  # noqa: F811
    publicar(esc, l := version(1, V1))
    ocultar(esc, l, "cita")
    publicar(esc, l := version(2, [[CANTA], [NUEVA], [MAR]]))
    hecho, vista = nodos(esc, M.AFIRMACION, nivel="partida")[0]["id"], a_la_vista(esc)

    def envejecer(tx):
        b = Borrador(tx)
        b.cambiar(M.BOVEDA, V, formato=formato)
        tx.ejecutar(b.plan())
    esc.almacen.en_transaccion(V, envejecer)
    antes = esc.almacen.volcado(V)
    dichos = {r.rejected[0].message_es for r in (
        esc.publish(*ajeno().lote()),
        corregir(esc, "deshacer", [l.doc], undo_of=derive_id("cor", V, "cambiar_visibilidad", "1"), n="a", estado="rechazado"),
        corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "partida", "por_decidir": True}, n="b", estado="rechazado"),
        corregir(esc, "cambiar_visibilidad", [hecho], {"nivel": "general"}, n="c", estado="rechazado"),
        corregir(esc, "retractar", [hecho], n="d", estado="rechazado"),
        esc.registrar_ambito(P2, "Otro nombre", "direccion")) if codigos(r) == {"FORMATO_ANTERIOR"} or pytest.fail(str(r))}
    for orden in (lambda: esc.retirar_fuente(V, l.doc, autor="d", motivo="m"), lambda: esc.migrar_claves(V, "d", "m"),
                  lambda: esc.reclasificar_ambito(V, l.doc, P2.ambito_id, "d", "m")):
        with pytest.raises(NoAplicable) as e:
            orden()
        assert e.value.codigo == "FORMATO_ANTERIOR"
        dichos.add(e.value.mensaje_es)
    previsto = esc.alcance_de(Correction(schema_version="1.2.0", correction_id=derive_id("cor", V, "previsto"), vault_id=V, op="retractar",
                                         target_ids=[hecho], reason_es="p", author="d", created_at=T0))
    assert len(dichos | {previsto.mensaje_es}) == 1 and "bóveda limpia" in previsto.mensaje_es
    assert esc.almacen.volcado(V) == antes and a_la_vista(esc) == vista


def test_una_version_nueva_no_vuelve_a_trocear_las_citas_publicadas(monkeypatch):
    """Se cuentan los textos que se trocean, no segundos: con algo oculto, crecen como las citas; sin nada, ninguno de antes."""
    veces, trocear = [0], ocultacion._palabras_en

    def contado(texto):
        veces[0] += 1
        return trocear(texto)
    monkeypatch.setattr(ocultacion, "_palabras_en", contado)

    def coste(n, oculta):
        e, frases = _escritor_en_memoria(), [[" ".join(f"{p}{i}" for p in ("voz", "eco", "luz", "mar", "sal", "pez", "red"))] for i in range(n)]
        res = []
        for rev in (1, 2):
            l, veces[0] = version(rev, frases), 0
            publicar(e, l)
            res.append(veces[0])
            if oculta and rev == 1:
                corregir(e, "cambiar_visibilidad", [l.frases[0]["id"]], {"nivel": "secreto"})
        assert len(nodos(e, M.EVIDENCIA, nivel="secreto")) == (2 if oculta else 0)
        return res
    primera, segunda = coste(40, False)
    assert segunda == primera
    assert coste(40, True)[1] < 6 * coste(10, True)[1]                        # al cuadrado serían 16
    # Se ocultó algo y se deshizo: ya no consta que nunca hubo nada oculto, pero las de antes se siguen comparando letra a letra.
    e, frases, troceadas, de_cita = _escritor_en_memoria(), [[CANTA], [MAR]], [], ocultacion.Seguimiento._de_cita
    publicar(e, l := version(1, frases))
    corregir(e, "cambiar_visibilidad", [l.frases[0]["id"]], {"nivel": "secreto"})
    corregir(e, "deshacer", [l.frases[0]["id"]], undo_of=derive_id("cor", V, "cambiar_visibilidad", "1"))
    monkeypatch.setattr(ocultacion.Seguimiento, "_de_cita", lambda self, r: troceadas.append(r["id"]) or de_cita(self, r))
    publicar(e, version(2, frases))
    assert not troceadas and len(nodos(e, M.EVIDENCIA)) == 4 and not nodos(e, M.EVIDENCIA, nivel="secreto")
