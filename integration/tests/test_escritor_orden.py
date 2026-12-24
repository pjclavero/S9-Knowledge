"""Lo que se ve no depende del orden en que llegaron las fuentes: cada una sostiene lo que dice por sí sola, y cada lector lo ve por la
que ve. Aquí, equivalencias y descripciones; y fundir dos entidades cuando lo que las une no lo ve todo el mundo."""
from __future__ import annotations

from itertools import permutations

import pytest

from escritor_fabrica import P1, RAIZ, V, Lote, elemento, ent, revelacion
from s9k_contrato.comun import ElementoRef
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Destinatario
from s9k_contrato.web import Permiso
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.lectura import descripciones_para, evidencias_para, visible
from test_escritor import base_partida, corregir, esc, jugador, leer, nodo, nodos, publicar  # noqa: F401
from test_escritor_ambito import _escritor_en_memoria
from test_escritor_quien import iguala, orden, quien_dirige_sin_secretos

ALDO, ZORRO, DORA, EVA, GIL = map(ent, ("Aldo", "el Zorro", "Dora", "Eva", "Gil"))
LECTORES = {"dirige": (Permiso.dirigir, Permiso.clasificar), "secretos": (Permiso.dirigir, Permiso.ver_secreto),
            "futuro": (Permiso.dirigir, Permiso.ver_futuro), "nadie": (Permiso.clasificar,)}


# ----------------------------------------------------------------- equivalencias
def generales(esc, ambito=P1):  # noqa: F811
    l = Lote("raiz", ambito=ambito, doc="raiz")
    l.entidad("Aldo", l.frase("Aldo sirve té"))
    l.entidad("el Zorro", l.frase("El Zorro roba"))
    publicar(esc, l)


def dicen(*fuentes, doc=None):
    """Un lote por fuente (nivel, frase) o, con `doc`, uno con todas."""
    lotes = [Lote(doc, ambito=P1, nivel="partida", doc=doc)] if doc else [Lote(n, ambito=P1, nivel=n, doc=n) for n, _ in fuentes]
    for n, (nivel, frase) in enumerate(fuentes):
        l = lotes[0 if doc else n]
        e = l.frase(frase, nivel=nivel)
        l.opera("equivalencia", [l.referir(ALDO), l.referir(ZORRO)], e)
    return lotes


def ven(esc):  # noqa: F811
    """De cada lector, las citas con las que ve que son la misma; None si no lo ve."""
    def mirar(b, ctx):
        res = [sorted(b.nodo(M.EVIDENCIA, i)["cita"] for i in evidencias_para(b, q, ctx))
               for q in b.listar(M.EQUIVALENCIA) if visible(b, M.EQUIVALENCIA, q["id"], ctx)]
        assert len(res) < 2
        return res[0] if res else None
    return {quien: leer(esc, lambda b, c=quien_dirige_sin_secretos(esc, *permisos)[0]: mirar(b, c)) for quien, permisos in LECTORES.items()}


@pytest.mark.parametrize("forma", ["en orden", "al revés", "en el mismo lote"])
@pytest.mark.parametrize("otra, nivel, esperado", [
    ("personaje", "personaje", {"dirige": "o", "secretos": "os", "futuro": "o", "nadie": None}),
    ("futuro", "secreto", {"dirige": None, "secretos": "s", "futuro": "o", "nadie": None})])
def test_cada_lector_ve_la_equivalencia_por_la_fuente_que_ve(esc, forma, otra, nivel, esperado):  # noqa: F811
    generales(esc)
    frase = {"s": "En secreto, Aldo es el Zorro", "o": "Aldo es el Zorro, dice otra fuente"}
    fuentes = [("secreto", frase["s"]), (otra, frase["o"])]
    lotes = dicen(*fuentes, doc="junto") if forma == "en el mismo lote" else dicen(*(fuentes if forma == "en orden" else fuentes[::-1]))
    for l in lotes:
        publicar(esc, l)
    esperado = {q: sorted(frase[x] for x in xs) if xs else None for q, xs in esperado.items()}
    igual, = nodos(esc, M.EQUIVALENCIA)
    assert (ven(esc), igual["nivel"]) == (esperado, nivel)
    antes = esc.almacen.volcado(V)
    for l in lotes:
        publicar(esc, l)
    assert esc.almacen.volcado(V) == antes
    cita, = nodos(esc, M.EVIDENCIA, cita=frase["o"])
    corregir(esc, "cambiar_visibilidad", [cita["id"]], {"nivel": "denegado"})
    assert ven(esc) == {q: [frase["s"]] if q == "secretos" else None for q in LECTORES}
    corregir(esc, "deshacer", [cita["id"]], undo_of=derive_id("cor", V, "cambiar_visibilidad", "1"))
    assert (ven(esc), nodo(esc, M.EQUIVALENCIA, igual["id"])["nivel"]) == (esperado, nivel)


def test_la_equivalencia_que_dicen_dos_citas_juntas_pide_ver_las_dos(esc):  # noqa: F811
    generales(esc)
    l = Lote("dos", ambito=P1, nivel="partida", doc="dos")
    una, otra = l.frase("Aldo lleva la capa"), l.frase("Quien lleva la capa es el Zorro")
    l.opera("equivalencia", [l.referir(ALDO), l.referir(ZORRO)], una, otra)
    publicar(esc, l)
    antes = ven(esc)
    assert all(len(citas) == 2 for citas in antes.values())
    corregir(esc, "cambiar_visibilidad", [otra], {"nivel": "denegado"})
    assert set(ven(esc).values()) == {None}
    corregir(esc, "deshacer", [otra], undo_of=derive_id("cor", V, "cambiar_visibilidad", "1"))
    assert ven(esc) == antes


# ----------------------------------------------------------------- fundir
@pytest.mark.parametrize("consta", ["en secreto", "para todos", "solo en una partida", "en ninguna parte"])
def test_fundir_lo_que_solo_dice_una_fuente_secreta_pide_confirmarlo(esc, consta):  # noqa: F811
    """Lo que dice una partida, aunque sea para toda ella, no lo sabe quien conoce a las dos por otra."""
    generales(esc, RAIZ if consta == "solo en una partida" else P1)
    if consta != "en ninguna parte":
        publicar(esc, *dicen(("secreto" if consta == "en secreto" else "general", "Aldo es el Zorro")))
    sabidas, antes = [q["id"] for q in nodos(esc, M.EQUIVALENCIA)], ven(esc)
    previsto = esc.alcance_de(orden("fusionar", [ZORRO], {"superviviente": ALDO}))
    r = corregir(esc, "fusionar", [ZORRO], {"superviviente": ALDO})
    assert nodo(esc, M.ENTIDAD, ZORRO)["estado"] == ("fusionada" if consta == "para todos" else "vigente")
    if consta == "para todos":
        assert not previsto.equivalencias and not previsto.identidad_revelada
        return
    dichas = [q["id"] for q in nodos(esc, M.EQUIVALENCIA, estado="vigente")]
    assert r.equivalencias == dichas and not r.identidad_revelada and len(previsto.equivalencias) == 1
    if consta != "en ninguna parte":
        assert dichas == sabidas and ven(esc) == antes
    else:
        assert ven(esc) == {"dirige": [], "secretos": [], "futuro": [], "nadie": None}
    corregir(esc, "deshacer", [ZORRO], undo_of=derive_id("cor", V, "fusionar", "1"))
    assert ven(esc) == antes
    r = corregir(esc, "fusionar", [ZORRO], {"superviviente": ALDO, "revela_identidad": True}, n="2")
    assert r.identidad_revelada and not r.equivalencias and nodo(esc, M.ENTIDAD, ZORRO)["estado"] == "fusionada"
    assert nodo(esc, M.CORRECCION, derive_id("cor", V, "fusionar", "2"))["identidad_revelada"] is True
    corregir(esc, "deshacer", [ZORRO], undo_of=derive_id("cor", V, "fusionar", "2"), n="2")
    assert nodo(esc, M.ENTIDAD, ZORRO)["estado"] == "vigente" and ven(esc) == antes


def test_al_deshacer_una_fusion_cada_apoyo_vuelve_a_su_pareja(esc):  # noqa: F811
    iguala(esc, "uno", "partida", "Dora")
    l = Lote("dos", ambito=P1, nivel="partida", doc="dos")
    l.entidad("Eva", l.frase("Eva calla"))
    publicar(esc, l)
    corregir(esc, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    iguala(esc, "tarde", "partida", "Eva")
    junta, = nodos(esc, M.EQUIVALENCIA)
    assert len(junta["aportes"]) == 2
    corregir(esc, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"))
    hoy = {tuple(q["entidades"]): [nodo(esc, M.EVIDENCIA, i)["cita"] for i in q["evidencias"]] for q in nodos(esc, M.EQUIVALENCIA, estado="vigente")}
    assert hoy == {tuple(sorted([x, GIL])): [f"{quien} y Gil son la misma persona"] for x, quien in ((DORA, "Dora"), (EVA, "Eva"))}


def test_quien_funde_sabe_lo_que_quedara_sin_clasificar_y_solo_lo_que_ve(esc):  # noqa: F811
    hechos = {}
    for doc, nivel, quien, verbo in (("una", "partida", "Dora", "calla"), ("cuento", "partida", "Eva", "rie"), ("aparte", "secreto", "Eva", "trama")):
        l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
        e = l.frase(f"{quien} {verbo} de noche")
        hechos[verbo] = l.afirma(l.entidad(quien, e), verbo, "de noche", e, clave=doc)
        publicar(esc, l)
    corregir(esc, "cambiar_visibilidad", [EVA], {"nivel": "referencia"})
    lectores = quien_dirige_sin_secretos(esc, Permiso.dirigir, Permiso.clasificar, Permiso.ver_referencia)
    o = orden("fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    previsto = esc.alcance_de(o, lectores=lectores).sin_clasificar
    r = esc.apply_correction(o, lectores=lectores)
    assert r.state == "publicado", r.rejected
    assert {nodo(esc, M.AFIRMACION, hechos[x])["nivel"] for x in ("rie", "trama")} == {"pendiente_clasificacion"}
    assert r.sin_clasificar == previsto and hechos["rie"] in previsto and hechos["trama"] not in previsto


# ----------------------------------------------------------------- lo que nombra una orden
def test_cambiar_el_nivel_de_un_nombre_que_no_ve_es_como_si_no_estuviera(esc):  # noqa: F811
    for doc, nivel, nombre in (("una", "director", "Dora"), ("aparte", "secreto", "el Zorro")):
        l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
        l.entidad(nombre, l.frase(f"Dora, {nombre}, canta"), clave="Dora")
        publicar(esc, l)
    antes, dichos = esc.almacen.volcado(V), []
    for n, nombre in enumerate(("el Zorro", "la Garza")):
        r = esc.apply_correction(orden("cambiar_visibilidad", [DORA], {"nivel": "partida", "ambito_id": P1.ambito_id, "elementos": [
            elemento("nombre", DORA, nombre).model_dump(mode="json")]}, n=str(n)), lectores=quien_dirige_sin_secretos(esc))
        dichos.append([(x.code, x.message_es, x.object_id) for x in r.rejected])
    assert dichos[0] == dichos[1] != [] and esc.almacen.volcado(V) == antes


def test_la_correccion_guarda_lo_que_nombraba_y_no_lo_cuenta(esc):  # noqa: F811
    """También si no cambió nada: quien confirma el nombre que ya tenía."""
    l = Lote("una", ambito=P1, nivel="partida", doc="una")
    l.entidad("Dora", l.frase("Dora canta"))
    publicar(esc, l)
    nombre, = nodos(esc, M.NOMBRE)
    r = corregir(esc, "editar", [DORA], {"nombre": "Dora"})
    guardada = nodo(esc, M.CORRECCION, derive_id("cor", V, "editar", "1"))["nombradas"]
    assert guardada == sorted([f"{M.ENTIDAD} {DORA}", f"{M.NOMBRE} {nombre['id']}"]) and "nombradas" not in r.model_dump()


# ----------------------------------------------------------------- descripciones
def describe(esc, doc, nivel, texto, quien="Dora"):  # noqa: F811
    l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
    e = l.frase(f"De {quien}: {texto}")
    l.entidad(quien, e, description_es=texto, description_evidence_ids=[e])
    publicar(esc, l)
    return l


def se_lee(esc, de, bruno):  # noqa: F811
    return leer(esc, lambda b: [r["texto"] for r in descripciones_para(b, de, jugador(b, P1, bruno, 99))])


def test_se_guardan_todas_las_descripciones_y_la_que_se_ensena_no_depende_del_orden():
    fuentes = [("cuento", "partida", "Una cantante"), ("relato", "partida", "Canta de noche"), ("aparte", "secreto", "Una espía")]
    for llegan in permutations(fuentes):
        w = _escritor_en_memoria()
        _, bruno = base_partida(w)
        lotes = {f[0]: describe(w, *f) for f in llegan}
        assert sorted(r["texto"] for r in nodos(w, M.DESCRIPCION)) == sorted(f[2] for f in fuentes)
        assert se_lee(w, DORA, bruno) == ["Canta de noche", "Una cantante"]              # y nada dice que haya otra
        antes = w.almacen.volcado(V)
        for l in lotes.values():
            publicar(w, l)
        assert w.almacen.volcado(V) == antes
        w.retirar_fuente(V, lotes["relato"].doc, autor="d", motivo="m")
        assert se_lee(w, DORA, bruno) == ["Una cantante"]                                # la siguiente ocupa su lugar
        w.reponer_fuente(V, lotes["relato"].doc, autor="d", motivo="m")
        assert se_lee(w, DORA, bruno) == ["Canta de noche", "Una cantante"]


def test_las_descripciones_van_con_su_entidad_al_fundir_y_al_deshacer(esc):  # noqa: F811
    _, bruno = base_partida(esc)
    describe(esc, "una", "partida", "Una cantante")
    describe(esc, "otra", "partida", "Baila", "Eva")
    corregir(esc, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    describe(esc, "tarde", "partida", "Ronda de noche", "Eva")
    assert se_lee(esc, DORA, bruno) == ["Baila", "Ronda de noche", "Una cantante"]
    corregir(esc, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"))
    assert (se_lee(esc, DORA, bruno), se_lee(esc, EVA, bruno)) == (["Una cantante"], ["Baila", "Ronda de noche"])


def test_la_misma_descripcion_en_dos_documentos_es_una_y_cada_uno_la_sostiene(esc):  # noqa: F811
    _, bruno = base_partida(esc)
    una, otra = (describe(esc, doc, "partida", "Una cantante") for doc in ("una", "otra"))
    assert len(nodos(esc, M.DESCRIPCION)) == 1
    for l in (una, otra):
        corregir(esc, "cambiar_visibilidad", [next(iter(l.evs))], {"nivel": "denegado"}, n=l.nombre)
        assert se_lee(esc, DORA, bruno) == (["Una cantante"] if l is una else [])


def test_la_descripcion_que_decide_una_persona_va_primero(esc):  # noqa: F811
    _, bruno = base_partida(esc)
    describe(esc, "una", "general", "Una cantante")
    describe(esc, "otra", "partida", "Baila")
    assert se_lee(esc, DORA, bruno) == ["Baila", "Una cantante"]
    corregir(esc, "cambiar_visibilidad", [DORA], {"nivel": "general", "ambito_id": P1.ambito_id, "elementos": [
        {"tipo": "descripcion", "id": DORA, "subclave": "general"}]})
    assert se_lee(esc, DORA, bruno) == ["Una cantante", "Baila"]
    corregir(esc, "deshacer", [DORA], undo_of=derive_id("cor", V, "cambiar_visibilidad", "1"))
    assert se_lee(esc, DORA, bruno) == ["Baila", "Una cantante"]


def test_revelar_la_descripcion_abre_solo_la_que_se_ensena(esc):  # noqa: F811
    """En el contrato las dos se llaman igual (la entidad y el nivel): se abre la que ve quien lo ordena, y no otra a sus espaldas."""
    _, bruno = base_partida(esc)
    l = Lote("quien", ambito=P1, nivel="partida", doc="quien")
    l.entidad("Dora", l.frase("Dora canta"))
    publicar(esc, l)
    describe(esc, "una", "director", "Una cantante")
    describe(esc, "otra", "director", "Baila")
    assert se_lee(esc, DORA, bruno) == []
    rev = revelacion(P1, [ElementoRef(tipo="descripcion", id=DORA, subclave="director")], Destinatario(tipo="personaje", id=bruno), 3)
    for n in ("1", "otra vez"):
        corregir(esc, "revelar", [DORA], {"revelacion": rev.model_dump(mode="json")}, n=n)
        assert se_lee(esc, DORA, bruno) == ["Baila"]
