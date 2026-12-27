"""Lo que se ve no depende del orden en que llegaron las fuentes: cada una sostiene lo que dice por sí sola, y cada lector lo ve por la
que ve. Aquí, equivalencias y descripciones; y fundir dos entidades cuando lo que las une no lo ve todo el mundo."""
from __future__ import annotations

import json
import random
from itertools import combinations, permutations

import pytest

from escritor_fabrica import CAMPANA, P1, P2, RAIZ, V, Lote, elemento, ent, revelacion
from s9k_contrato.comun import ElementoRef
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Destinatario
from s9k_contrato.web import AccesoBoveda, Permiso, TopeSesion
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.contexto import CIERRE_COPIADO, ref_de
from s9k_integracion.escritor.lectura import avisos_para, contexto_lector, descripciones_para, eventos_para, evidencias_para, visible
from test_escritor import base_partida, corregir, esc, jugador, leer, nodo, nodos, publicar  # noqa: F401
from test_escritor_ambito import _escritor_en_memoria, mover
from test_escritor_ocultacion import MOTOR
from test_escritor_reingesta import EN_1204, clasificador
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
    if forma == "en el mismo lote":                          # sus partes no se comparan: hasta que alguien lo clasifique no se lee nada de él
        assert nodo(esc, M.DOCUMENTO, lotes[0].doc)["nivel"] == "pendiente_clasificacion"
        corregir(esc, "cambiar_visibilidad", [lotes[0].doc], {"nivel": "partida"}, n="clasifica")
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
    previsto = esc.alcance_de(orden("fusionar", [ZORRO], {"superviviente": ALDO}, n="consulta").model_copy(update={"author": "direccion"}))
    r = corregir(esc, "fusionar", [ZORRO], {"superviviente": ALDO})
    assert nodo(esc, M.ENTIDAD, ZORRO)["estado"] == ("fusionada" if consta == "para todos" else "vigente")
    if consta == "para todos":
        assert not previsto.equivalencias and not previsto.identidad_revelada
        return
    dichas = [q["id"] for q in nodos(esc, M.EQUIVALENCIA, estado="vigente")]
    assert r.equivalencias == dichas and previsto.equivalencias == dichas and not r.identidad_revelada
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


def dice(esc, doc, quien, otro, nivel="partida", estado="publicado"):  # noqa: F811
    """Un documento dice que son la misma persona, sin publicar sus nombres."""
    l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
    l.opera("equivalencia", [l.referir(ent(quien)), l.referir(ent(otro))], l.frase(f"{quien} es {otro}, según {doc}"))
    return publicar(esc, l, estado)


def tres(esc):  # noqa: F811
    l = Lote("raiz", ambito=P1, nivel="partida", doc="raiz")
    for quien in ("Dora", "Eva", "Gil"):
        l.entidad(quien, l.frase(f"{quien} calla"))
    publicar(esc, l)
    return base_partida(esc)[1]


def lo_que_ve(esc, bruno):  # noqa: F811
    """Las citas con las que un jugador ve que dos son la misma."""
    def mirar(b):
        ctx = jugador(b, P1, bruno, 99)
        return {b.nodo(M.EVIDENCIA, i)["cita"] for q in b.listar(M.EQUIVALENCIA) if visible(b, M.EQUIVALENCIA, q["id"], ctx)
                for i in evidencias_para(b, q, ctx)}
    return leer(esc, mirar)


@pytest.mark.parametrize("ya_estaba", [False, True])         # la suya: la hace nacer al deshacer lo dicho mientras eran una, o vuelve
@pytest.mark.parametrize("op, payload", [("cambiar_visibilidad", {"nivel": "secreto"}), ("retractar", {})])
def test_deshacer_una_fusion_no_abre_lo_que_alguien_cerro_mientras_eran_una(esc, op, payload, ya_estaba):  # noqa: F811
    bruno = tres(esc)
    dice(esc, "uno", "Dora", "Gil")
    if ya_estaba:
        dice(esc, "dos", "Eva", "Gil")
    corregir(esc, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    if not ya_estaba:
        dice(esc, "tarde", "Eva", "Gil")
    junta, = nodos(esc, M.EQUIVALENCIA, estado="vigente")
    assert len(lo_que_ve(esc, bruno)) == 2
    corregir(esc, op, [junta["id"]], payload)
    assert lo_que_ve(esc, bruno) == set()
    corregir(esc, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"))
    assert lo_que_ve(esc, bruno) == set()
    dice(esc, "despues", "Eva", "Gil")
    assert lo_que_ve(esc, bruno) == set()


@pytest.mark.parametrize("op, payload", [("cambiar_visibilidad", {"nivel": "secreto"}), ("retractar", {})])
def test_fundir_sin_ver_lo_que_alguien_cerro_no_lo_abre_a_la_siguiente_fuente(esc, op, payload):  # noqa: F811
    bruno = tres(esc)
    dice(esc, "uno", "Dora", "Eva", nivel="secreto")
    vieja, = nodos(esc, M.EQUIVALENCIA)
    corregir(esc, op, [vieja["id"]], payload)
    r = esc.apply_correction(orden("fusionar", [EVA], {"superviviente": DORA}), lectores=quien_dirige_sin_secretos(esc))
    assert r.state == "publicado" and r.equivalencias != [vieja["id"]]
    dicho = dice(esc, "dos", "Dora", "Eva")
    assert lo_que_ve(esc, bruno) == set() and not dicho.rejected
    antes = esc.almacen.volcado(V)
    dice(esc, "dos", "Dora", "Eva")
    assert esc.almacen.volcado(V) == antes
    assert esc.apply_correction(orden("deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"))).state == "publicado"
    assert lo_que_ve(esc, bruno) == set()


@pytest.mark.parametrize("op, payload", [("cambiar_visibilidad", {"nivel": "secreto"}), ("retractar", {})])
def test_lo_que_alguien_cerro_sigue_cerrado_aunque_acabe_dentro_de_otra_que_acabo_dentro_de_otra(esc, op, payload):  # noqa: F811
    """También lo que otra fuente diga de Fío, que ya era Dora cuando se cerró: de esa pareja no hay ninguna equivalencia que lo diga."""
    bruno = tres(esc)
    l = Lote("fio", ambito=P1, nivel="partida", doc="fio")
    l.entidad("Fío", l.frase("Fío calla"))
    publicar(esc, l)
    corregir(esc, "fusionar", [ent("Fío")], {"superviviente": DORA, "revela_identidad": True}, n="fio")
    dice(esc, "uno", "Dora", "Eva", nivel="secreto")
    vieja, = nodos(esc, M.EQUIVALENCIA)
    corregir(esc, op, [vieja["id"]], payload)
    r = esc.apply_correction(orden("fusionar", [EVA], {"superviviente": DORA}), lectores=quien_dirige_sin_secretos(esc))
    suya, = r.equivalencias
    dice(esc, "dos", "Eva", "Gil", nivel="secreto")
    corregir(esc, "fusionar", [DORA], {"superviviente": GIL, "revela_identidad": True}, n="2")
    queda = nodo(esc, M.EQUIVALENCIA, suya)["absorbida_en"]
    assert nodo(esc, M.EQUIVALENCIA, vieja["id"])["absorbida_en"] == suya and nodo(esc, M.EQUIVALENCIA, queda)["estado"] == "vigente"
    dice(esc, "tres", "Dora", "Eva")
    dice(esc, "cuatro", "Fío", "Eva")
    assert lo_que_ve(esc, bruno) == set()


@pytest.mark.parametrize("alguien", [None, "cambiar_visibilidad", "retractar"])
def test_lo_que_se_dice_mientras_son_una_queda_como_si_se_hubiera_dicho_antes(alguien):
    res = []
    for antes in (True, False):
        w = _escritor_en_memoria()
        bruno = tres(w)
        dice(w, "uno", "Dora", "Eva")
        if antes:
            dice(w, "dos", "Eva", "Dora")
        igual, = nodos(w, M.EQUIVALENCIA)
        if alguien:
            corregir(w, alguien, [igual["id"]], {"nivel": "secreto"} if alguien != "retractar" else {})
        corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
        dice(w, "dos", "Eva", "Dora")
        copia = w.almacen.volcado(V)
        assert dice(w, "dos", "Eva", "Dora").rejected == [] and w.almacen.volcado(V) == copia and lo_que_ve(w, bruno) == set()
        pasos = []
        for n, op in enumerate(["fusionar", *([alguien] if alguien else [])]):
            corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, op, "1"), n=str(n))
            vigentes = nodos(w, M.EQUIVALENCIA, estado="vigente")
            pasos.append((lo_que_ve(w, bruno), [(q["nivel"], q["entidades"]) for q in vigentes]))
        res.append(pasos)
    assert res[0] == res[1] and res[0][-1][0] == {"Dora es Eva, según uno", "Eva es Dora, según dos"}
    assert not alguien or res[0][0][0] == set()


def test_lo_dicho_de_dos_que_llegaron_a_ser_una_por_otras_vuelve_a_la_pareja_que_toca(esc):  # noqa: F811
    """Dora y Eva se funden en Gil: al salir una, lo que se dijo de las dos es de ella y de Gil; al salir la otra, de las dos."""
    bruno = tres(esc)
    for n, quien in enumerate((DORA, EVA)):
        corregir(esc, "fusionar", [quien], {"superviviente": GIL, "revela_identidad": True}, n=str(n))
    dice(esc, "uno", "Dora", "Eva")
    for n, par in (("1", (EVA, GIL)), ("0", (DORA, EVA))):
        corregir(esc, "deshacer", [GIL], undo_of=derive_id("cor", V, "fusionar", n), n=n)
        igual, = nodos(esc, M.EQUIVALENCIA, estado="vigente")
        assert igual["entidades"] == sorted(par) and lo_que_ve(esc, bruno) == {"Dora es Eva, según uno"}


@pytest.mark.parametrize("deshace", ["0", "1"])              # la primera que se fundió, o la última
@pytest.mark.parametrize("op, payload", [("cambiar_visibilidad", {"nivel": "secreto"}), ("retractar", {})])
def test_lo_cerrado_sigue_cerrado_aunque_se_deshaga_solo_una_de_las_fusiones(op, payload, deshace):
    """Quien funde Dora y Eva en Gil no ve que alguien cerró «Dora es Eva». Lo que otra fuente diga de ellas va con lo cerrado, lo diga
    mientras son una, con una sola fusión deshecha o con las dos; y si se deshace el cierre, se ve."""
    w = _escritor_en_memoria()
    bruno = tres(w)
    dice(w, "uno", "Dora", "Eva", nivel="secreto" if op == "retractar" else "partida")       # lo retirado lo sigue viendo quien lo veía
    vieja, = nodos(w, M.EQUIVALENCIA)
    corregir(w, op, [vieja["id"]], payload)
    no_la_ve = quien_dirige_sin_secretos(w, Permiso.dirigir)
    for n, quien in enumerate((DORA, EVA)):
        o = orden("fusionar", [quien], {"superviviente": GIL, "revela_identidad": True}, n=str(n))
        assert w.apply_correction(o, lectores=no_la_ve).state == "publicado"
    dice(w, "juntas", "Eva", "Dora")
    assert nodo(w, M.EQUIVALENCIA, vieja["id"])["estado"] == "retractada" and lo_que_ve(w, bruno) == set()
    for n in (deshace, "1" if deshace == "0" else "0"):
        o = orden("deshacer", [GIL], undo_of=derive_id("cor", V, "fusionar", n), n=n)
        r = w.apply_correction(o, lectores=no_la_ve)
        assert r.state == "publicado", r.rejected
        assert lo_que_ve(w, bruno) == set()
        dice(w, f"tras {n}", "Dora", "Eva")
        assert lo_que_ve(w, bruno) == set()
        antes = w.almacen.volcado(V)
        dice(w, f"tras {n}", "Dora", "Eva")
        assert w.almacen.volcado(V) == antes
    corregir(w, "deshacer", [vieja["id"]], undo_of=derive_id("cor", V, op, "1"), n="cierre")
    dice(w, "al final", "Dora", "Eva")
    suyas = {"Eva es Dora, según juntas", *(f"Dora es Eva, según {x}" for x in ("tras 0", "tras 1", "al final"))}
    assert lo_que_ve(w, bruno) == suyas | (set() if op == "retractar" else {"Dora es Eva, según uno"})
    assert [q["entidades"] for q in nodos(w, M.EQUIVALENCIA, estado="vigente")] == [sorted([DORA, EVA])]


@pytest.mark.parametrize("clase", ["equivalencia", "descripción"])
def test_las_mismas_citas_con_lo_que_propone_el_motor_dan_lo_mismo_en_cualquier_orden(clase):
    res = []
    for orden_ in ((None, MOTOR), (MOTOR, None)):
        w = _escritor_en_memoria()
        bruno = tres(w)
        for n, restriccion in enumerate(orden_):
            l = Lote(f"pasada {n}", ambito=P1, nivel="partida", doc="uno")
            e = l.frase("Dora es Eva, y canta")
            if clase == "equivalencia":
                l.opera("equivalencia", [l.referir(DORA), l.referir(EVA)], e)
                l.ops[-1]["restriccion_propuesta"] = restriccion
            else:
                l.entidad("Dora", e, description_es="Canta", description_evidence_ids=[e], restriccion_propuesta=restriccion)
            publicar(w, l)
        r, = nodos(w, M.EQUIVALENCIA if clase == "equivalencia" else M.DESCRIPCION)
        res.append((r["nivel"], r["niveles_origen"], r["aportes"], lo_que_ve(w, bruno), se_lee(w, DORA, bruno)))
    assert res[0] == res[1] and res[0][0] == MOTOR["nivel"] and res[0][3:] == (set(), [])


# ----------------------------------------------------------------- lo que se cerró siendo una, y se copia al separarlas
@pytest.mark.parametrize("otro", ["Gil", "Luis"])            # Luis era también Gil, y vuelve: la pareja no comparte a nadie con la otra
@pytest.mark.parametrize("op, payload", [("cambiar_visibilidad", {"nivel": "secreto"}), ("retractar", {})])
def test_lo_que_se_sumo_a_otra_pareja_sigue_cerrado_con_ella(op, payload, otro):
    """«Eva es Gil» se sumó a «Dora es Gil» cuando Eva y Dora eran una. Alguien lo cerró, y vale para las dos aunque vuelva solo Eva."""
    w = _escritor_en_memoria()
    bruno, no_la_ve = tres(w), quien_dirige_sin_secretos(w, Permiso.dirigir)

    def da(o):
        r = w.apply_correction(o, lectores=no_la_ve)
        assert r.state == "publicado", r.rejected
    dice(w, "uno", "Dora", "Gil")
    da(orden("fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True}, n="0"))
    if otro == "Luis":
        l = Lote("padrón", ambito=P1, nivel="partida", doc="padrón")
        l.entidad("Luis", l.frase("Luis calla"))
        publicar(w, l)
        da(orden("fusionar", [ent("Luis")], {"superviviente": GIL, "revela_identidad": True}, n="2"))
        # Su nombre acabará en Dora, y eso impediría deshacer esta fusión antes que la otra a quien lo viera.
        nombre, = (ref_de(r) for r in nodos(w, M.NOMBRE, texto="Luis"))
        corregir(w, "cambiar_visibilidad", [nombre.id], {"nivel": "secreto", "ambito_id": P1.ambito_id,
                                                         "elementos": [nombre.model_dump(mode="json")]}, n="nombre")
    dice(w, "dos", "Eva", otro)
    junta, = nodos(w, M.EQUIVALENCIA, estado="vigente")
    assert len(junta["aportes"]) == 2
    corregir(w, op, [junta["id"]], payload)
    da(orden("fusionar", [GIL], {"superviviente": DORA, "revela_identidad": True}, n="1"))
    da(orden("deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "0"), n="0"))
    if otro == "Luis":
        da(orden("deshacer", [GIL], undo_of=derive_id("cor", V, "fusionar", "2"), n="2"))
    for doc in ("dos", "tres"):                              # releer la misma, u otra que diga lo mismo
        dice(w, doc, "Eva", otro)
        assert lo_que_ve(w, bruno) == set()
    da(orden("deshacer", [GIL], undo_of=derive_id("cor", V, "fusionar", "1"), n="1"))
    assert lo_que_ve(w, bruno) == set()


def test_lo_cerrado_manda_tambien_sobre_una_fuente_de_su_mismo_nivel():
    """Si naciera aparte, bastaría con deshacer después lo que cerraba su cita para que se viera, con el otro cierre en pie."""
    w = _escritor_en_memoria()
    bruno, no_la_ve = tres(w), quien_dirige_sin_secretos(w, Permiso.dirigir)
    dice(w, "uno", "Dora", "Eva")
    vieja, = nodos(w, M.EQUIVALENCIA)
    corregir(w, "cambiar_visibilidad", [vieja["id"]], {"nivel": "secreto"})
    for o in (*(orden("fusionar", [quien], {"superviviente": GIL, "revela_identidad": True}, n=quien) for quien in (DORA, EVA)),
              orden("deshacer", [DORA], undo_of=derive_id("cor", V, "fusionar", DORA))):
        assert w.apply_correction(o, lectores=no_la_ve).state == "publicado"
    l = Lote("antes", ambito=P1, nivel="partida", doc="dos")
    l.afirma(l.referir(DORA), "firma", "la carta", l.frase("Dora es Eva, según dos"))
    publicar(w, l)
    corregir(w, "cambiar_visibilidad", list(l.evs), {"nivel": "secreto"}, n="cita")
    dice(w, "dos", "Dora", "Eva")                            # la misma cita: hoy, tan cerrada como la vieja
    corregir(w, "deshacer", list(l.evs), undo_of=derive_id("cor", V, "cambiar_visibilidad", "cita"), n="cita")
    assert lo_que_ve(w, bruno) == set()


def copiados(esc, lectores=None):  # noqa: F811
    """Los avisos de esas copias: a quien clasifica y lo ve todo o, con `lectores`, a esa persona."""
    return leer(esc, lambda b: [a["registro_id"] for a in avisos_para(b, lectores[0] if lectores else clasificador(b))
                                if a["clase"] == CIERRE_COPIADO])


def cerrada_siendo_una(esc, *ordenes):  # noqa: F811
    """Dora y Eva se funden, alguien cierra o retira lo que se dice de las dos, y se deshace la fusión: la suya y la que recibe lo mismo."""
    bruno = tres(esc)
    dice(esc, "uno", "Dora", "Gil")
    dice(esc, "dos", "Eva", "Gil")
    corregir(esc, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    junta, = nodos(esc, M.EQUIVALENCIA, estado="vigente")
    for n, (op, payload) in enumerate(ordenes, 1):
        corregir(esc, op, [junta["id"]], payload, n=str(n))
    corregir(esc, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"), n="fusion")
    copia, = (q["id"] for q in nodos(esc, M.EQUIVALENCIA) if q["id"] != junta["id"])
    return bruno, junta["id"], copia


@pytest.mark.parametrize("a_la_vez", [True, False])
@pytest.mark.parametrize("op, payload", [("cambiar_visibilidad", {"nivel": "secreto"}), ("retractar", {})])
def test_al_deshacer_un_cierre_se_dice_que_otra_sigue_cerrada_y_se_puede_recuperar(esc, op, payload, a_la_vez):  # noqa: F811
    bruno, junta, copia = cerrada_siendo_una(esc, (op, payload))
    assert copiados(esc) == [copia] and lo_que_ve(esc, bruno) == set()
    cierre, sin_secretos = derive_id("cor", V, op, "1"), quien_dirige_sin_secretos(esc)
    assert esc.alcance_de_deshacer(V, cierre).copias_cerradas == [copia]
    ve = op == "retractar"                                   # la retirada conserva su nivel; la cerrada ya no la ve
    assert esc.alcance_de_deshacer(V, cierre, lectores=sin_secretos).copias_cerradas == copiados(esc, sin_secretos) == ([copia] if ve else [])
    if not a_la_vez:
        assert corregir(esc, "deshacer", [junta], undo_of=cierre, n="a").copias_cerradas == [copia]
        assert lo_que_ve(esc, bruno) == {"Dora es Gil, según uno"} and copiados(esc) == [copia]
    corregir(esc, "deshacer", [junta], {"copias": [DORA]}, undo_of=cierre, n="b", estado="rechazado")
    r = corregir(esc, "deshacer", [junta], {"copias": [copia]}, undo_of=cierre, n="c")
    assert not getattr(r, "copias_cerradas", []) and copiados(esc) == []
    assert lo_que_ve(esc, bruno) == {"Dora es Gil, según uno", "Eva es Gil, según dos"}


def test_no_se_recupera_la_copia_de_lo_que_otra_orden_sigue_cerrando(esc):  # noqa: F811
    bruno, junta, copia = cerrada_siendo_una(esc, ("cambiar_visibilidad", {"nivel": "secreto"}), ("cambiar_visibilidad", {"nivel": "denegado"}))
    for n, siguen in (("2", [copia]), ("1", [])):
        r = corregir(esc, "deshacer", [junta], {"copias": [copia]}, undo_of=derive_id("cor", V, "cambiar_visibilidad", n), n=n)
        assert getattr(r, "copias_cerradas", []) == siguen
        assert len(lo_que_ve(esc, bruno)) == (0 if siguen else 2)


@pytest.mark.parametrize("primero", ["cambiar_visibilidad", "retractar"])
def test_recuperar_copias_de_una_que_se_quedo_vacia_espera_a_las_dos_ordenes(esc, primero):  # noqa: F811
    """Cerrada y después retirada, sus apoyos se van a dos parejas: en ella ya no se nota que siga retirada."""
    bruno = tres(esc)
    l = Lote("fede", ambito=P1, nivel="partida", doc="fede")
    fede = l.entidad("Fede", l.frase("Fede calla"))
    publicar(esc, l)
    corregir(esc, "fusionar", [EVA, fede], {"superviviente": DORA, "revela_identidad": True})
    dice(esc, "uno", "Eva", "Gil")
    dice(esc, "dos", "Fede", "Gil")
    junta, = nodos(esc, M.EQUIVALENCIA)
    for op, payload in (("cambiar_visibilidad", {"nivel": "secreto"}), ("retractar", {})):
        corregir(esc, op, [junta["id"]], payload)
    corregir(esc, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"), n="fusion")
    copias = sorted(q["id"] for q in nodos(esc, M.EQUIVALENCIA, estado="retractada"))
    assert len(copias) == 2 and nodo(esc, M.EQUIVALENCIA, junta["id"])["estado"] == "anulada"
    for op in sorted(("cambiar_visibilidad", "retractar"), key=lambda x: x != primero):
        r = corregir(esc, "deshacer", [junta["id"]], {"copias": copias}, undo_of=derive_id("cor", V, op, "1"), n=op)
        assert (r.copias_cerradas, len(lo_que_ve(esc, bruno))) == ((copias, 0) if op == primero else ([], 2))


def test_del_aviso_de_una_copia_no_se_entera_quien_no_la_ve(esc):  # noqa: F811
    _, _, copia = cerrada_siendo_una(esc, ("retractar", {}))
    lectores = quien_dirige_sin_secretos(esc)
    assert copiados(esc, lectores) == [copia]
    corregir(esc, "cambiar_visibilidad", [GIL], {"nivel": "secreto"})
    assert copiados(esc, quien_dirige_sin_secretos(esc)) == [] and copiados(esc) == [copia]


def funde(esc, una, otra):  # noqa: F811
    corregir(esc, "fusionar", [una], {"superviviente": otra, "revela_identidad": True})


def separa(esc, una):  # noqa: F811
    corregir(esc, "deshacer", [una], undo_of=derive_id("cor", V, "fusionar", "1"), n="separa")


@pytest.mark.parametrize("op, payload", [("cambiar_visibilidad", {"nivel": "secreto"}), ("retractar", {})])
def test_lo_que_se_cierra_de_dos_entidades_fundidas_vale_para_las_dos(esc, op, payload):  # noqa: F811
    bruno = tres(esc)

    def ve():
        return [leer(esc, lambda b, i=i: visible(b, M.ENTIDAD, i, jugador(b, P1, bruno, 99))) for i in (DORA, EVA)]
    funde(esc, EVA, DORA)
    corregir(esc, op, [DORA], payload)
    separa(esc, EVA)
    assert ve() == [False, False] and copiados(esc) == [EVA]
    assert copiados(esc, quien_dirige_sin_secretos(esc)) == ([EVA] if op == "retractar" else [])
    corregir(esc, "deshacer", [DORA], undo_of=derive_id("cor", V, op, "1"), n="abre")
    assert ve() == [True, True] and copiados(esc) == []


def test_la_entidad_que_se_vuelve_a_abrir_antes_de_separarlas_no_cierra_a_la_otra(esc):  # noqa: F811
    bruno = tres(esc)
    funde(esc, EVA, DORA)
    for n, nivel in (("1", "secreto"), ("2", "partida")):
        corregir(esc, "cambiar_visibilidad", [DORA], {"nivel": nivel}, n=n)
    separa(esc, EVA)
    assert leer(esc, lambda b: visible(b, M.ENTIDAD, EVA, jugador(b, P1, bruno, 99))) and copiados(esc) == []


def test_si_lo_que_sostenia_la_cerrada_se_fue_a_otra_deshacer_el_cierre_lo_dice(esc):  # noqa: F811
    bruno = tres(esc)
    dice(esc, "uno", "Dora", "Eva", nivel="secreto")
    vieja, = nodos(esc, M.EQUIVALENCIA)
    r = esc.apply_correction(orden("fusionar", [EVA], {"superviviente": DORA}), lectores=quien_dirige_sin_secretos(esc))
    suya, = r.equivalencias
    dice(esc, "dos", "Dora", "Eva")
    corregir(esc, "cambiar_visibilidad", [suya], {"nivel": "secreto"})
    corregir(esc, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"), n="fusion")
    assert nodo(esc, M.EQUIVALENCIA, suya)["estado"] == "anulada" and lo_que_ve(esc, bruno) == set()
    cierre = derive_id("cor", V, "cambiar_visibilidad", "1")
    r = corregir(esc, "deshacer", [suya], undo_of=cierre)
    assert (r.ya_no_estan, r.copias_cerradas) == ([suya], [vieja["id"]]) and lo_que_ve(esc, bruno) == set()
    corregir(esc, "deshacer", [suya], {"copias": r.copias_cerradas}, undo_of=cierre, n="2")
    assert lo_que_ve(esc, bruno) == {"Dora es Eva, según dos"}


def test_dos_fusiones_seguidas_no_pierden_lo_que_sostenia_cada_fuente(esc):  # noqa: F811
    bruno = tres(esc)
    l = Lote("hugo", ambito=P1, nivel="partida", doc="hugo")
    hugo = l.entidad("Hugo", l.frase("Hugo calla"))
    publicar(esc, l)
    dice(esc, "uno", "Dora", "Gil")
    dice(esc, "dos", "Eva", "Gil")
    todo = lo_que_ve(esc, bruno)
    corregir(esc, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    corregir(esc, "fusionar", [GIL], {"superviviente": hugo, "revela_identidad": True}, n="2")
    assert lo_que_ve(esc, bruno) == todo and len(todo) == 2
    for n in "21":
        corregir(esc, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", n), n=n)
        assert lo_que_ve(esc, bruno) == todo


def test_lo_que_se_responde_al_fundir_no_dice_que_haya_una_concesion_que_no_ve():
    dichos = {}
    for lo_ve in (False, True):
        for concedida in (False, True):
            w = _escritor_en_memoria()
            base_partida(w)
            for quien, nivel in (("Dora", "partida"), ("Eva", "director"), ("la Sombra", "secreto")):
                l = Lote(quien, ambito=P1, nivel=nivel, doc=quien)
                l.entidad(quien, l.frase(f"{quien} calla"))
                publicar(w, l)
            dice(w, "uno", "Dora", "Eva")
            if concedida:
                rev = revelacion(P1, [elemento("entidad", EVA)], Destinatario(tipo="personaje", id=ent("la Sombra")), 3)
                assert corregir(w, "revelar", [EVA], {"revelacion": rev.model_dump(mode="json")}).concesiones_creadas == 1
            r = w.apply_correction(orden("fusionar", [EVA], {"superviviente": DORA}), lectores=None if lo_ve else quien_dirige_sin_secretos(w))
            dichos[lo_ve, concedida] = r.state, bool(r.equivalencias), r.identidad_revelada
    assert dichos[False, False] == dichos[False, True] == dichos[True, False] == ("publicado", False, False)
    assert dichos[True, True] == ("publicado", True, False)


@pytest.mark.parametrize("antes", [False, True])             # se cierra la que se une a otra, o la que ya las tiene a las dos dentro
def test_lo_que_estaba_dentro_de_la_que_alguien_cerro_sigue_cerrado_si_otro_funde_sin_verla(esc, antes):  # noqa: F811
    bruno = tres(esc)
    dice(esc, "uno", "Dora", "Gil")
    dice(esc, "dos", "Eva", "Gil")
    if antes:
        suya, = nodos(esc, M.EQUIVALENCIA, entidades=sorted([DORA, GIL]))
        corregir(esc, "cambiar_visibilidad", [suya["id"]], {"nivel": "secreto"})
    corregir(esc, "fusionar", [DORA], {"superviviente": EVA, "revela_identidad": True})
    if not antes:
        junta, = nodos(esc, M.EQUIVALENCIA, estado="vigente")
        corregir(esc, "cambiar_visibilidad", [junta["id"]], {"nivel": "secreto"})
    assert lo_que_ve(esc, bruno) == set()
    r = esc.apply_correction(orden("fusionar", [EVA], {"superviviente": GIL}, n="2"), lectores=quien_dirige_sin_secretos(esc))
    assert r.state == "publicado" and len(r.equivalencias) == 1 and lo_que_ve(esc, bruno) == set()


def test_lo_que_se_quedo_aparte_dentro_de_la_que_alguien_cerro_sigue_cerrado_si_acaba_en_otra(esc):  # noqa: F811
    """Quien funde Dora en Eva no ve «uno», que se queda aparte dentro de «dos». Alguien cierra «dos», con las dos, y otra fusión a ciegas la
    deja dentro de una tercera: aunque se deshaga lo que cerraba la cita de «uno», ese cierre sigue valiendo para ella."""
    bruno, no_la_ve = tres(esc), quien_dirige_sin_secretos(esc)
    dice(esc, "uno", "Dora", "Gil")
    una, = nodos(esc, M.EQUIVALENCIA)
    corregir(esc, "cambiar_visibilidad", una["evidencias"], {"nivel": "secreto"}, n="cita")
    dice(esc, "dos", "Eva", "Gil")
    funde = orden("fusionar", [DORA], {"superviviente": EVA, "revela_identidad": True}, n="1")
    assert esc.apply_correction(funde, lectores=no_la_ve).state == "publicado"
    dentro = nodo(esc, M.EQUIVALENCIA, una["id"])
    assert dentro["union_aparte"]
    corregir(esc, "cambiar_visibilidad", [dentro["absorbida_en"]], {"nivel": "secreto"})
    r = esc.apply_correction(orden("fusionar", [EVA], {"superviviente": GIL}, n="2"), lectores=no_la_ve)
    assert r.state == "publicado" and nodo(esc, M.EQUIVALENCIA, dentro["absorbida_en"])["absorbida_en"] == r.equivalencias[0]
    corregir(esc, "deshacer", una["evidencias"], undo_of=derive_id("cor", V, "cambiar_visibilidad", "cita"), n="cita")
    assert lo_que_ve(esc, bruno) == set()


def test_lo_que_alguien_cerro_y_se_queda_aparte_no_cierra_la_que_se_ve(esc):  # noqa: F811
    """Si la cerrara, quien ordenó la fusión sabría que había otra."""
    bruno = tres(esc)
    dice(esc, "uno", "Dora", "Gil")
    una, = nodos(esc, M.EQUIVALENCIA)
    corregir(esc, "cambiar_visibilidad", [una["id"]], {"nivel": "secreto"})
    dice(esc, "dos", "Eva", "Gil")
    funde = orden("fusionar", [DORA], {"superviviente": EVA, "revela_identidad": True})
    assert esc.apply_correction(funde, lectores=quien_dirige_sin_secretos(esc)).state == "publicado"
    assert nodo(esc, M.EQUIVALENCIA, una["id"])["union_aparte"] and lo_que_ve(esc, bruno) == {"Eva es Gil, según dos"}


def test_la_que_ya_es_parte_de_otra_no_vuelve_a_ocupar_su_lugar_en_la_siguiente_fusion(esc):  # noqa: F811
    """Y así se puede deshacer solo la primera, y vuelve."""
    bruno = tres(esc)
    dice(esc, "uno", "Dora", "Gil")
    una, = nodos(esc, M.EQUIVALENCIA)
    dice(esc, "dos", "Eva", "Gil")
    for n, quien in enumerate((DORA, GIL)):
        corregir(esc, "fusionar", [quien], {"superviviente": EVA, "revela_identidad": True}, n=str(n))
        hoy = nodo(esc, M.EQUIVALENCIA, una["id"])
        assert (hoy["estado"], hoy.get("clave_par")) == ("retractada", None)
    corregir(esc, "deshacer", [DORA], undo_of=derive_id("cor", V, "fusionar", "0"))
    assert lo_que_ve(esc, bruno) == {"Dora es Gil, según uno"}


def test_el_recibo_de_una_correccion_lleva_siempre_los_mismos_campos(esc):  # noqa: F811
    tres(esc)
    lectores, da = quien_dirige_sin_secretos(esc), orden("fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    recibos = [esc.apply_correction(c, lectores=lectores) for c in (da, da, orden("fusionar", [EVA], {"superviviente": GIL}, n="2"))]
    assert [r.state for r in recibos] == ["publicado", "publicado", "rechazado"]
    assert {frozenset(r.model_dump()) for r in recibos} == {frozenset(type(recibos[0]).model_fields)} and recibos[2].equivalencias == []


#: Principios que el azar casi nunca encuentra, con (paso, lo que tiene de fijo). Después, al azar.
#: Lo que decía una fuente se sumó a otra pareja, que se cierra o se retira y se funde del todo; vuelve solo la primera y otra lo repite.
_SUMADA = [("dice", ("Dora", "Gil"), "partida"), ("funde", EVA, DORA), ("dice", ("Eva", "Gil"), "partida"), (None,), ("funde", GIL, DORA),
           ("deshace", 0)]
#: Las dos se funden en una tercera, vuelve solo la primera, y lo repite una fuente del mismo nivel que el cierre, que después se abre.
_IGUAL = [("dice", ("Dora", "Eva"), "partida"), ("cierra",), ("funde", DORA, GIL), ("funde", EVA, GIL), ("deshace", 0),
          ("dice", ("Dora", "Eva"), "secreto"), ("abre",)]
#: Desde la semilla `SIN_PRINCIPIO`, la historia empieza por `PRINCIPIOS[semilla % 3]`. Las anteriores son las de siempre.
PRINCIPIOS = ([*_SUMADA[:3], ("cierra",), *_SUMADA[4:], ("dice", ("Eva", "Gil"), "partida")],
              [*_SUMADA[:3], ("retira",), *_SUMADA[4:], ("dice", ("Eva", "Gil"), "secreto"), ("abre",)], _IGUAL)
SIN_PRINCIPIO = 48


@pytest.mark.parametrize("semilla", range(SIN_PRINCIPIO + 24))
def test_al_azar_nada_abre_la_equivalencia_que_alguien_cerro(semilla):
    """Ingerir, cerrar, retirar, abrir la cita de una fuente, y fundir (también en cadena) y deshacer, fuera de orden, viéndolo todo o sin
    ver lo secreto. Las últimas semillas empiezan por una de las historias de `PRINCIPIOS`."""
    azar, w, historia = random.Random(semilla), _escritor_en_memoria(), []
    bruno, cerradas, fusiones = tres(w), set(), []
    principio = PRINCIPIOS[semilla % len(PRINCIPIOS)] if semilla >= SIN_PRINCIPIO else []
    pasos = ["dice", "dice", "dice", "cierra", "retira", "funde", "funde", "deshace", "deshace", *(["abre"] if principio else [])]
    for n in range(20):
        paso, *fijo = principio[n] if n < len(principio) else (azar.choice(pasos),)
        vivas = [r["id"] for r in nodos(w, M.ENTIDAD, estado="vigente") if r["id"] in (DORA, EVA, GIL)]
        dichas = [q for q in nodos(w, M.EQUIVALENCIA, estado="vigente") if q["evidencias"]]
        if paso == "dice":
            par, nivel = fijo or (azar.choice(list(combinations(("Dora", "Eva", "Gil"), 2))), azar.choice(["partida", "partida", "secreto"]))
            l = Lote(f"n{n}", ambito=P1, nivel=nivel, doc=f"n{n}")
            l.opera("equivalencia", [l.referir(ent(x)) for x in par], l.frase(f"{par[0]} es {par[1]}, según n{n}"))
            hecho = w.publish(*l.lote()).state != "rechazado" and (par, nivel)
        elif paso in ("cierra", "retira") and dichas:
            q = azar.choice(dichas)
            op, payload = ("retractar", {}) if paso == "retira" else ("cambiar_visibilidad", {"nivel": "secreto"})
            corregir(w, op, [q["id"]], payload, n=str(n))
            hecho = [a.split("|")[2] for x in [q, *nodos(w, M.EQUIVALENCIA, absorbida_en=q["id"])] for a in x["aportes"] if a.split("|")[0]]
            cerradas |= set(hecho)
        elif paso == "abre" and (citas := nodos(w, M.EVIDENCIA, nivel="secreto")):
            hecho = azar.choice(citas)["id"]
            corregir(w, "cambiar_visibilidad", [hecho], {"nivel": "partida"}, n=str(n))
        elif paso == "funde" and len(vivas) > 1:
            x, y = fijo or azar.sample(vivas, 2)
            lectores = quien_dirige_sin_secretos(w) if fijo else azar.choice([None, quien_dirige_sin_secretos(w)])
            o = orden("fusionar", [x], {"superviviente": y, "revela_identidad": bool(fijo) or azar.random() < .5}, n=str(n))
            fuera = {q["id"] for q in nodos(w, M.EQUIVALENCIA, estado="retractada")}
            r = w.apply_correction(o, lectores=lectores)
            hecho = r.state == "publicado" and (x[-4:], y[-4:], lectores is None)
            fusiones += [str(n)] if hecho else []
            for i in fuera & {*r.equivalencias} if hecho else ():      # lo retirado que ve, si ahora dice que sí, vuelve con lo de dentro
                cerradas -= {a.split("|")[2] for q in [nodo(w, M.EQUIVALENCIA, i), *nodos(w, M.EQUIVALENCIA, absorbida_en=i)] for a in q["aportes"]}
        elif paso == "deshace" and fusiones:
            cual = fusiones[fijo[0]] if fijo else azar.choice(fusiones)
            lectores = quien_dirige_sin_secretos(w) if fijo else azar.choice([None, quien_dirige_sin_secretos(w)])
            r = w.apply_correction(orden("deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", cual), n=str(n)), lectores=lectores)
            hecho = r.state == "publicado" and (cual, lectores is None)
            fusiones = [x for x in fusiones if not hecho or x != cual]
        else:
            hecho = None
        assert hecho or n >= len(principio), f"semilla {semilla}: el principio no llega a su sitio en el paso {n}: {paso}"
        if hecho is None:
            continue
        historia.append((paso, hecho))
        nombres = {" ".join(sorted(map(ent, p))): p for p in combinations(("Dora", "Eva", "Gil"), 2)}
        prohibidas = {f"{a} es {b}" for a, b in (nombres[c] for c in cerradas)}
        delatan = {c for c in lo_que_ve(w, bruno) if c.split(",")[0] in prohibidas}
        assert not delatan, f"semilla {semilla}: {delatan}\n" + "\n".join(map(str, historia))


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


# ----------------------------------------------------------------- el nivel que sale de los apoyos
def calculados(esc, correccion):  # noqa: F811
    """De lo que cambió esa orden, lo que tenía el nivel de sus apoyos antes y lo que lo tiene después."""
    r = nodo(esc, M.CORRECCION, correccion)
    return r["niveles_calculados_antes"], r["niveles_calculados_despues"]


@pytest.mark.parametrize("decidido", [False, True])
def test_el_nivel_que_decidio_alguien_no_consta_como_calculado_aunque_la_orden_cambie_otra_cosa(esc, decidido):  # noqa: F811
    tres(esc)
    dice(esc, "uno", "Dora", "Eva")
    igual, = nodos(esc, M.EQUIVALENCIA)
    if decidido:
        corregir(esc, "cambiar_visibilidad", [igual["id"]], {"nivel": "secreto"})
    corregir(esc, "fusionar", [DORA], {"superviviente": GIL, "revela_identidad": True})
    assert nodo(esc, M.EQUIVALENCIA, igual["id"])["entidades"] == sorted([EVA, GIL])
    suya = [] if decidido else [f"{M.EQUIVALENCIA} {igual['id']}"]
    assert calculados(esc, derive_id("cor", V, "fusionar", "1")) == (suya, suya)


@pytest.mark.parametrize("ambito, suyo, pone, oculto, permisos, queda", [
    # Los dos niveles del suyo no se comparan: quien clasifica y ve los dos, la sigue viendo.
    (P1, "partida", "referencia", "secreto", (Permiso.clasificar, Permiso.ver_referencia), "pendiente_clasificacion"),
    (RAIZ, "general", "referencia", "campana", (Permiso.ver_referencia,), "referencia"),
    (RAIZ, "general", "referencia", "partida", (Permiso.dirigir, Permiso.ver_referencia), "referencia"),
    (RAIZ, "referencia", "denegado", "campana", (Permiso.dirigir, Permiso.ver_referencia), None)])     # la pieza sigue en «campana»
@pytest.mark.parametrize("nombrada", [False, True])
def test_cambiar_un_documento_no_delata_el_apoyo_que_no_ve(ambito, suyo, pone, oculto, permisos, queda, nombrada):
    """La misma orden sobre su documento; solo cambia de quién habla el otro, que no ve. `nombrada`: antes de deshacerla, alguien decide el
    nivel de la pieza."""
    dichos = []
    for de_ella in (True, False):
        w = _escritor_en_memoria()
        l = Lote("raiz", ambito=ambito, nivel="general" if ambito is RAIZ else "partida", doc="raiz")
        for quien in ("Dora", "Eva", "Gil"):
            l.entidad(quien, l.frase(f"{quien} calla"))
        publicar(w, l)
        docs, dicen_que = {}, {}
        for doc, nivel, otra in (("propio", suyo, EVA), ("oculto", oculto, EVA if de_ella else GIL)):
            l = Lote(doc, ambito=ambito, nivel=nivel, doc=doc)
            dicen_que[doc] = l.opera("equivalencia", [l.referir(DORA), l.referir(otra)], l.frase(f"Son la misma, dice {doc}"))
            docs[doc] = l.doc
            publicar(w, l)
        igual = dicen_que["propio"]
        lectores = leer(w, lambda b: [contexto_lector(
            b, ambito.ambito_id, usuario_id=derive_id("usr", V, "p"), acceso_boveda=AccesoBoveda.miembro,
            permisos_por_ambito={ambito.ambito_id: set(permisos)}, pertenencias=[] if ambito is RAIZ else [CAMPANA.ambito_id, P1.ambito_id],
            topes={} if ambito is RAIZ else {P1.ambito_id: TopeSesion(estado="valor", valor=99)})])
        da = orden("cambiar_visibilidad", [docs["propio"]], {"nivel": pone})
        quita = orden("deshacer", [docs["propio"]], undo_of=da.correction_id)
        ensayos = [w.alcance_de(da, lectores=lectores)]
        assert w.apply_correction(da, lectores=lectores).state == "publicado"
        assert (nodo(w, M.EQUIVALENCIA, igual)["nivel"] == oculto) == de_ella
        decidido = "general" if ambito is RAIZ else "partida"
        if nombrada:
            corregir(w, "cambiar_visibilidad", [igual], {"nivel": decidido}, n="nombrada")
        ensayos += [w.alcance_de_deshacer(V, da.correction_id, lectores=lectores), w.alcance_de(quita, lectores=lectores)]
        assert w.apply_correction(quita, lectores=lectores).state == "publicado"
        assert all(a.codigo is None and oculto not in a.niveles for a in ensayos)
        if nombrada:                                         # lo decidido sigue; y si también se deshace, vuelve el de sus apoyos
            assert nodo(w, M.EQUIVALENCIA, igual)["nivel"] == decidido
            corregir(w, "deshacer", [igual], undo_of=derive_id("cor", V, "cambiar_visibilidad", "nombrada"), n="nombrada")
            assert nodo(w, M.EQUIVALENCIA, igual)["nivel"] == (oculto if de_ella and pone == "denegado" else suyo)
        for c in () if nombrada else (da, quita):
            suyas = [] if de_ella and pone == "denegado" else [f"{M.EQUIVALENCIA} {igual}"]
            assert calculados(w, c.correction_id) == (suyas, suyas)
        for a, vistos in () if nombrada else zip(ensayos, ((suyo, queda), (queda, suyo), (queda, suyo))):
            suya, = (e for e in a.elementos if e.id == igual)
            assert (suya.nivel_visto_antes, suya.nivel_visto_despues) == vistos and set(suya.niveles) == {*vistos} - {None}
        dichos.append([[(e.etiqueta, e.id, e.ambitos, e.niveles, e.cambio, e.nivel_visto_antes, e.nivel_visto_despues) for e in a.elementos]
                       for a in ensayos])
    assert dichos[0] == dichos[1]


def test_consta_de_que_lado_el_nivel_lo_decidio_alguien(esc):  # noqa: F811
    """Quien clasifica decide el de una pieza que, sin que lo vea, sostiene además otra fuente; y lo deshace."""
    l = Lote("raiz", ambito=RAIZ, nivel="general", doc="raiz")
    for quien in ("Dora", "Eva"):
        l.entidad(quien, l.frase(f"{quien} calla"))
    publicar(esc, l)
    for nivel in ("referencia", "campana"):
        l = Lote(nivel, ambito=RAIZ, nivel=nivel, doc=nivel)
        l.opera("equivalencia", [l.referir(DORA), l.referir(EVA)], l.frase(f"Son la misma, dice {nivel}"))
        publicar(esc, l)
    igual, = nodos(esc, M.EQUIVALENCIA)
    assert igual["nivel"] == "campana"
    lectores = leer(esc, lambda b: [contexto_lector(b, RAIZ.ambito_id, usuario_id=derive_id("usr", V, "p"), acceso_boveda=AccesoBoveda.miembro,
                                                    permisos_por_ambito={RAIZ.ambito_id: {Permiso.clasificar, Permiso.ver_referencia}})])
    decide, suya = orden("cambiar_visibilidad", [igual["id"]], {"nivel": "general"}), [f"{M.EQUIVALENCIA} {igual['id']}"]
    quita = orden("deshacer", [igual["id"]], undo_of=decide.correction_id)
    for c, vistos, constan in ((decide, ("referencia", "general"), (suya, [])), (quita, ("general", "referencia"), ([], suya))):
        pieza, = (e for e in esc.alcance_de(c, lectores=lectores).elementos if e.id == igual["id"])
        assert (pieza.nivel_visto_antes, pieza.nivel_visto_despues) == vistos and set(pieza.niveles) == {*vistos}
        assert esc.apply_correction(c, lectores=lectores).state == "publicado"
        assert calculados(esc, c.correction_id) == constan
    assert nodo(esc, M.EQUIVALENCIA, igual["id"])["nivel"] == "campana"


def test_la_correccion_guarda_los_apoyos_de_entonces_y_no_los_cuenta(esc):  # noqa: F811
    """Aunque después llegue otro, o cambie la cita de uno. Solo de la pieza cuyo nivel no decidió nadie, y de cada lado."""
    generales(esc)
    suyo, oculto = dicen(("partida", "Aldo es el Zorro"), ("secreto", "En secreto, Aldo es el Zorro"))
    for l in (suyo, oculto):
        publicar(esc, l)
    igual, = nodos(esc, M.EQUIVALENCIA)

    def guardados(op, n="1"):
        r = nodo(esc, M.CORRECCION, derive_id("cor", V, op, n))
        return [[x.removeprefix(f"{M.EQUIVALENCIA} {igual['id']} ") for x in r[f"apoyos_calculados_{lado}"]] for lado in ("antes", "despues")]
    lectores = quien_dirige_sin_secretos(esc)
    cierra = orden("cambiar_visibilidad", [suyo.doc], {"nivel": "director"})
    alcance = esc.alcance_de(cierra, lectores=lectores)
    r = esc.apply_correction(cierra, lectores=lectores)
    assert r.state == "publicado" and "apoyos_calculados" not in f"{alcance} {r.model_dump()}"
    dichos = [["partida partida", "secreto secreto"], ["director director", "secreto secreto"]]
    assert guardados("cambiar_visibilidad") == dichos
    publicar(esc, *dicen(("personaje", "Aldo es el Zorro, dice otra fuente")))
    corregir(esc, "cambiar_visibilidad", [oculto.doc], {"nivel": "futuro"}, n="otra")
    assert guardados("cambiar_visibilidad") == dichos
    corregir(esc, "cambiar_visibilidad", [igual["id"]], {"nivel": "partida"}, n="decide")
    assert [len(x) for x in guardados("cambiar_visibilidad", "decide")] == [3, 0]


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


@pytest.mark.parametrize("textos", [("Canta de noche", "Una cantante"), ("Una cantante", "Canta de noche")])
def test_la_descripcion_que_se_cambia_no_depende_de_una_fuente_que_no_ve(textos):
    """Dos descripciones que para quien ordena tienen el mismo nivel. La segunda la dice además otra fuente, que no ve: el nivel de la pieza
    es el de esa, pero ni la elige ni la cierra con la otra."""
    dichos = []
    for de_ella in (True, False):
        w, docs = _escritor_en_memoria(), {}
        for doc, quien, texto in (("raiz", "Dora", None), ("raiz2", "Gil", None), ("una", "Dora", textos[0]), ("dos", "Dora", textos[1]),
                                  ("oculto", "Dora" if de_ella else "Gil", textos[1])):
            l = Lote(doc, ambito=RAIZ, nivel="general", doc=doc)
            e = l.frase(f"{quien}, dice {doc}")
            l.entidad(quien, e, **({"description_es": texto, "description_evidence_ids": [e]} if texto else {}))
            publicar(w, l)
            docs[doc] = l.doc
        for doc, nivel in (("una", "referencia"), ("dos", "referencia"), ("oculto", "campana")):
            corregir(w, "cambiar_visibilidad", [docs[doc]], {"nivel": nivel}, n=doc)
        assert {r["texto"]: r["nivel"] for r in nodos(w, M.DESCRIPCION, titular_id=DORA)} == {
            textos[0]: "referencia", textos[1]: "campana" if de_ella else "referencia"}
        lectores = leer(w, lambda b: [contexto_lector(b, RAIZ.ambito_id, usuario_id=derive_id("usr", V, "p"), acceso_boveda=AccesoBoveda.miembro,
                                                      permisos_por_ambito={RAIZ.ambito_id: {Permiso.clasificar, Permiso.ver_referencia}})])
        ensena = leer(w, lambda b: [r["texto"] for r in descripciones_para(b, DORA, lectores[0])])
        c = orden("cambiar_visibilidad", [DORA], {"nivel": "referencia", "ambito_id": RAIZ.ambito_id, "elementos": [
            {"tipo": "descripcion", "id": DORA, "subclave": "general"}]})
        assert w.apply_correction(c, lectores=lectores).state == "publicado"
        decididas = [r["texto"] for r in nodos(w, M.DESCRIPCION, titular_id=DORA) if r["nivel_humano"]]
        assert decididas == ensena[:1] == ["Canta de noche"]
        dichos.append(ensena)
    assert dichos[0] == dichos[1]


def sostiene(w, clase, doc, nivel, restriccion):
    """Un documento dice que Dora es Eva, o que canta. Devuelve la etiqueta de la pieza y el lote."""
    l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
    e = l.frase(f"Dora es Eva, y canta, según {doc}")
    if clase == "equivalencia":
        l.opera("equivalencia", [l.referir(DORA), l.referir(EVA)], e)
        l.ops[-1]["restriccion_propuesta"] = restriccion
    else:
        l.entidad("Dora", e, description_es="Canta", description_evidence_ids=[e], restriccion_propuesta=restriccion)
    publicar(w, l)
    return M.EQUIVALENCIA if clase == "equivalencia" else M.DESCRIPCION, l


@pytest.mark.parametrize("nivel", ["director", "secreto", "futuro"])
@pytest.mark.parametrize("suyo", ["grupo", "personaje"])
def test_no_se_avisa_de_una_cita_de_un_personaje_a_quien_clasifica_para_la_direccion(suyo, nivel):
    """No se comparan, pero quien dirige ve las dos cosas. De la dirección a un personaje, sí se avisa."""
    w = _escritor_en_memoria()
    tres(w)
    etiqueta, una = sostiene(w, "equivalencia", "una", suyo, None)
    etiqueta, dos = sostiene(w, "descripción", "dos", nivel, None)
    r, = nodos(w, M.EQUIVALENCIA)
    assert w.alcance_de(orden("cambiar_visibilidad", [r["id"]], {"nivel": nivel})).abiertas_sin_cita == {}
    d, = [x for x in nodos(w, etiqueta) if x["evidencias"] == list(dos.evs)]
    ref = ref_de(d)
    payload = {"nivel": suyo, "ambito_id": P1.ambito_id, "elementos": [ref.model_dump(mode="json")]}
    assert w.alcance_de(orden("cambiar_visibilidad", [ref.id], payload)).abiertas_sin_cita == {d["id"]: list(dos.evs)}


@pytest.mark.parametrize("hace", ["revela", "clasifica"])
@pytest.mark.parametrize("nivel", ["director", "partida"])   # la cita que la abre: cerrada, o a la vista con lo que dice restringido
@pytest.mark.parametrize("clase", ["equivalencia", "descripción"])
def test_abrir_una_pieza_a_proposito_no_dice_que_la_sostiene_una_fuente_mas_cerrada(clase, nivel, hace):
    """La cita de la otra la ve cualquiera; que diga eso, según el motor, es secreto. Sin ninguna cita a la vista solo se
    enseña a quien se le reveló; quien la abre lo sabe antes, y qué más tiene que abrir."""
    w = _escritor_en_memoria()
    bruno = tres(w)
    etiqueta, una = sostiene(w, clase, "una", nivel, MOTOR if nivel == "partida" else None)
    _, dos = sostiene(w, clase, "dos", "partida", {**MOTOR, "nivel": "secreto"})
    r, = [x for x in nodos(w, etiqueta) if x["nivel"] == "director"]      # con otro nivel, la misma frase es otra descripción
    assert len(r["aportes"]) == (2 if clase == "equivalencia" else 1)

    def mirar(b):
        ctx = jugador(b, P1, bruno, 99)
        citas = [b.nodo(M.EVIDENCIA, i)["cita"] for i in evidencias_para(b, b.nodo(etiqueta, r["id"]), ctx)]
        return visible(b, etiqueta, r["id"], ctx), citas, visible(b, M.EVIDENCIA, next(iter(dos.evs)), ctx)
    assert leer(w, mirar) == (False, [], True)
    ref = ref_de(r)
    if hace == "revela":
        rev = revelacion(P1, [ref], Destinatario(tipo="personaje", id=bruno), 3)
        corregir(w, "revelar", [ref.id], {"revelacion": rev.model_dump(mode="json")})
    else:
        payload = {"nivel": "partida", **({} if clase == "equivalencia" else {
            "ambito_id": P1.ambito_id, "elementos": [ref.model_dump(mode="json")]})}
        alcance = w.alcance_de(orden("cambiar_visibilidad", [ref.id], payload), lectores=quien_dirige_sin_secretos(w))
        assert alcance.abiertas_sin_cita == ({} if nivel == "partida" else {r["id"]: list(una.evs)})
        assert corregir(w, "cambiar_visibilidad", [ref.id], payload).abiertas_sin_cita == alcance.abiertas_sin_cita
    se_ve = hace == "revela" or nivel == "partida"
    assert leer(w, mirar) == (se_ve, ["Dora es Eva, y canta, según una"] if nivel == "partida" else [], True)
    w.retirar_fuente(V, una.doc, autor="d", motivo="m")
    assert leer(w, mirar) == (hace == "revela" and clase == "equivalencia", [], True)      # aún la sostiene la otra, que no se dice


@pytest.mark.parametrize("cierra, abre, avisa", [
    ("cita", ("cita",), False), ("fragmento", ("cita",), True), ("documento", ("fragmento", "cita"), True),
    ("documento", ("documento", "cita"), True), ("documento", ("documento", "fragmento", "cita"), False)])
def test_abrir_un_hecho_avisa_solo_si_su_cita_seguira_cerrada(esc, cierra, abre, avisa):  # noqa: F811
    """La misma orden abre la cita y después el hecho. La cita no se enseña si siguen cerrados su fragmento o su documento."""
    tres(esc)
    l = Lote("una", ambito=P1, nivel="partida", doc="una")
    cita = l.frase("Dora canta en la ermita")
    hecho = l.afirma(l.referir(DORA), "canta", "en la ermita", cita)
    publicar(esc, l)
    de = {"cita": cita, "fragmento": nodo(esc, M.EVIDENCIA, cita)["chunk_id"], "documento": l.doc}
    corregir(esc, "cambiar_visibilidad", [de[cierra]], {"nivel": "secreto"}, n="cierra")
    objetivos, esperado = [*(de[x] for x in abre), hecho], {hecho: [cita]} if avisa else {}
    assert esc.alcance_de(orden("cambiar_visibilidad", objetivos, {"nivel": "partida"})).abiertas_sin_cita == esperado
    assert corregir(esc, "cambiar_visibilidad", objetivos, {"nivel": "partida"}).abiertas_sin_cita == esperado
    if cierra == "fragmento":                                # a quien no ve el fragmento no se le dice que está cerrado
        o = orden("cambiar_visibilidad", [hecho], {"nivel": "director"}, n="otra")
        assert [esc.alcance_de(o, lectores=x).abiertas_sin_cita for x in (None, quien_dirige_sin_secretos(esc))] == [esperado, {}]


@pytest.mark.parametrize("nivel", ["secreto", "usuario"])
@pytest.mark.parametrize("clase", ["equivalencia", "descripción"])
def test_abrir_lo_que_solo_sostiene_una_cita_cerrada_no_se_lo_ensena_a_nadie_mas(esc, clase, nivel):  # noqa: F811
    """Ni a quien dirige: de una nota personal, o de un secreto, le llegaría el texto sin su fuente."""
    bruno = tres(esc)
    etiqueta, _ = sostiene(esc, clase, "una", nivel, None)
    r, = nodos(esc, etiqueta)
    ref = ref_de(r)
    corregir(esc, "cambiar_visibilidad", [ref.id], {"nivel": "partida", **({} if clase == "equivalencia" else {
        "ambito_id": P1.ambito_id, "elementos": [ref.model_dump(mode="json")]})})
    assert nodo(esc, etiqueta, r["id"])["nivel"] == "partida"
    dirige, = quien_dirige_sin_secretos(esc)
    assert leer(esc, lambda b: [visible(b, etiqueta, r["id"], c) for c in (jugador(b, P1, bruno, 99), dirige)]) == [False, False]


def test_la_equivalencia_que_puso_una_persona_se_ve_por_su_nivel_aunque_no_tenga_citas(esc):  # noqa: F811
    """Su fuente es la propia orden. Y sigue así aunque después lo diga también una fuente que no ve."""
    bruno = tres(esc)
    suya, = corregir(esc, "fusionar", [EVA], {"superviviente": DORA}).equivalencias
    assert nodo(esc, M.EQUIVALENCIA, suya)["evidencias"] == []
    dirige, = quien_dirige_sin_secretos(esc)

    def la_ven():
        return leer(esc, lambda b: [visible(b, M.EQUIVALENCIA, suya, c) for c in (jugador(b, P1, bruno, 99), dirige)])
    assert la_ven() == [False, True]
    assert corregir(esc, "cambiar_visibilidad", [suya], {"nivel": "partida"}).abiertas_sin_cita == {}
    assert la_ven() == [True, True]
    dice(esc, "uno", "Dora", "Eva", nivel="secreto")
    assert la_ven() == [True, True] and lo_que_ve(esc, bruno) == set()


def test_al_trasladar_se_dice_que_se_queda_lo_que_alguien_habia_abierto(esc):  # noqa: F811
    tres(esc)
    _, l = sostiene(esc, "descripción", "una", "partida", MOTOR)
    ref = ref_de(nodos(esc, M.DESCRIPCION)[0])
    corregir(esc, "cambiar_visibilidad", [ref.id], {"nivel": "partida", "ambito_id": P1.ambito_id, "elementos": [ref.model_dump(mode="json")]})
    inf = mover(esc, l, P2)
    alli, = nodos(esc, M.DESCRIPCION, estado="vigente")
    assert inf.aperturas_sin_trasladar == [alli["id"]] and alli["nivel"] == "director"


def test_lo_que_sostenia_solo_un_documento_trasladado_lo_puede_decir_otro(esc):  # noqa: F811
    """La equivalencia se va con él, pero no se queda con el sitio de esa pareja: si no, el lote que la vuelve a decir se rechazaría."""
    bruno = tres(esc)
    _, una = sostiene(esc, "equivalencia", "una", "partida", None)
    mover(esc, una, P2)
    assert lo_que_ve(esc, bruno) == set()
    sostiene(esc, "equivalencia", "dos", "partida", None)
    assert lo_que_ve(esc, bruno) == {"Dora es Eva, y canta, según dos"}


def test_el_alcance_no_da_la_cita_a_la_vista_de_lo_que_dice_en_secreto(esc):  # noqa: F811
    tres(esc)
    for doc, restriccion in (("una", None), ("dos", {**MOTOR, "nivel": "secreto"})):
        sostiene(esc, "equivalencia", doc, "partida", restriccion)
    r, = nodos(esc, M.EQUIVALENCIA)
    alcance = esc.alcance_de(orden("retractar", [r["id"]]), lectores=quien_dirige_sin_secretos(esc))
    suya, = (e for e in alcance.elementos if e.id == r["id"])
    assert [[nodo(esc, M.EVIDENCIA, i)["cita"] for i in x["evidencias"]] for x in (suya.antes, suya.despues)] == [
        ["Dora es Eva, y canta, según una"]] * 2


def se_lee(esc, de, bruno):  # noqa: F811
    return leer(esc, lambda b: [r["texto"] for r in descripciones_para(b, de, jugador(b, P1, bruno, 99))])


def test_solo_se_ensenan_las_citas_de_los_apoyos_que_se_ven_enteros(esc):  # noqa: F811
    """La que ve de un apoyo con otra que no ve diría que hay algo más."""
    bruno = tres(esc)
    l = Lote("doble", ambito=P1, nivel="partida", doc="doble")
    una, otra = l.frase("Dora firma como Eva"), l.frase("Eva firma como Dora")
    l.opera("equivalencia", [l.referir(DORA), l.referir(EVA)], una, otra)
    publicar(esc, l)
    dice(esc, "dos", "Dora", "Eva")
    assert len(lo_que_ve(esc, bruno)) == 3
    corregir(esc, "cambiar_visibilidad", [otra], {"nivel": "secreto"})
    assert lo_que_ve(esc, bruno) == {"Dora es Eva, según dos"}


@pytest.mark.parametrize("sesion", [None, 3])
def test_lo_revelado_se_ve_sin_ver_sus_citas_haya_o_no_sesiones(esc, sesion):  # noqa: F811
    """También por quien, además, alcanza después la pieza por su nivel: la cita sigue sin verla."""
    _, bruno = base_partida(esc, sesiones=() if sesion is None else (sesion,))
    l = Lote("quien", ambito=P1, nivel="partida", doc="quien")
    for quien in ("Dora", "Eva"):
        l.entidad(quien, l.frase(f"{quien} calla"))
    publicar(esc, l)
    describe(esc, "una", "director", "Una cantante")
    dice(esc, "dos", "Dora", "Eva", nivel="director")
    igual, = nodos(esc, M.EQUIVALENCIA)

    def ve_bruno():
        def mirar(b):
            ctx = jugador(b, P1, bruno, 99)
            if sesion is None:
                ctx = ctx.model_copy(update={"topes": {P1.ambito_id: TopeSesion(estado="no_aplica")}})
            return ([r["texto"] for r in descripciones_para(b, DORA, ctx)], visible(b, M.EQUIVALENCIA, igual["id"], ctx),
                    evidencias_para(b, b.nodo(M.EQUIVALENCIA, igual["id"]), ctx))
        return leer(esc, mirar)
    assert ve_bruno() == ([], False, [])
    for n, e in enumerate((ElementoRef(tipo="descripcion", id=DORA, subclave="director"), elemento("equivalencia_identidad", igual["id"]))):
        rev = revelacion(P1, [e], Destinatario(tipo="personaje", id=bruno), sesion)
        assert corregir(esc, "revelar", [e.id], {"revelacion": rev.model_dump(mode="json")}, n=str(n)).concesiones_creadas == 1
    assert ve_bruno() == (["Una cantante"], True, [])
    corregir(esc, "cambiar_visibilidad", [igual["id"]], {"nivel": "partida"})
    assert ve_bruno() == (["Una cantante"], True, [])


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


# ----------------------------------------------------------------- acontecimientos
FIESTA, VERBENA = ent("la fiesta"), ent("la verbena")


def se_habla_de_ella(esc):  # noqa: F811
    l = Lote("raiz", ambito=P1, nivel="partida", doc="raiz")
    for fiesta in ("la fiesta", "la verbena"):
        l.entidad(fiesta, l.frase(f"Se habla de {fiesta}"), is_event=True)
    publicar(esc, l)


def celebran(esc, doc, nivel, cuando=None, restriccion=None, de="la fiesta"):  # noqa: F811
    """Un documento que habla de la fiesta y, quizá, de cuándo fue."""
    l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
    e = l.frase(f"Hubo fiesta en {cuando}, según {doc}" if cuando else f"Hubo fiesta, según {doc}")
    fiesta = l.entidad(de, e, is_event=True)
    l.eventos.append({"event_id": fiesta, "evidence_ids": [e], "claim_ids": [], "decision": l.ents[fiesta]["decision"],
                      "restriccion_propuesta": restriccion,
                      **({"time": {**EN_1204, "start": cuando, "original_text": f"en {cuando}"}} if cuando else {})})
    publicar(esc, l)
    return l


def fiestas(b, ctx, fiesta=FIESTA):
    """Lo que sabe de ella: (fecha, citas), y de qué se le avisa."""
    return (sorted((json.loads(r["tiempo"])["start"] if r.get("tiempo") else "", [b.nodo(M.EVIDENCIA, i)["cita"] for i in r["evidencias"]])
                   for r in eventos_para(b, fiesta, ctx)),
            sorted((a["clase"], a["propuesto"], [b.nodo(M.EVIDENCIA, i)["cita"] for i in a["evidencias"]])
                   for a in avisos_para(b, ctx) if a["clase"] == "contradiccion"))


def test_cada_lector_sabe_de_un_acontecimiento_lo_que_dicen_las_fuentes_que_ve_y_en_cualquier_orden():
    fuentes = [("una", "secreto", "1204"), ("dos", "partida", None), ("tres", "partida", "1210")]
    vistas = []
    for orden_ in permutations(fuentes):
        w = _escritor_en_memoria()
        _, bruno = base_partida(w)
        se_habla_de_ella(w)
        for doc, nivel, cuando in orden_:
            celebran(w, doc, nivel, cuando)
        vistas.append([leer(w, lambda b: fiestas(b, jugador(b, P1, bruno, 99))), leer(w, lambda b: fiestas(b, clasificador(b)))])
        assert vistas[-1] == vistas[0], orden_
    (sabe, avisos), (todo, avisa) = vistas[0]
    dos, tres_, una = "Hubo fiesta, según dos", "Hubo fiesta en 1210, según tres", "Hubo fiesta en 1204, según una"
    assert [(f, sorted(citas)) for f, citas in sabe] == [("", sorted([dos, tres_])), ("1210", [tres_])] and not avisos
    assert [(f, sorted(citas)) for f, citas in todo] == [("", sorted([una, dos, tres_])), ("1204", [una]), ("1210", [tres_])]
    assert len(avisa) == 1 and avisa[0][2] == [tres_]


def test_un_aviso_de_dos_fechas_no_lo_recibe_quien_ha_dejado_de_ver_una(esc):  # noqa: F811
    una = celebran(esc, "una", "partida", "1204")
    celebran(esc, "dos", "partida", "1210")

    def avisado():
        return bool(leer(esc, lambda b, c=quien_dirige_sin_secretos(esc)[0]: fiestas(b, c)[1]))
    assert avisado()
    corregir(esc, "cambiar_visibilidad", [una.doc], {"nivel": "secreto"})
    assert not avisado() and leer(esc, lambda b: fiestas(b, clasificador(b)))[1]
    corregir(esc, "deshacer", [una.doc], undo_of=derive_id("cor", V, "cambiar_visibilidad", "1"))
    assert avisado()
    mover(esc, una, P2)
    assert not avisado()
    mover(esc, una, P1)
    assert avisado()


def test_lo_que_se_decide_sobre_un_acontecimiento_vale_para_su_fecha(esc):  # noqa: F811
    _, bruno = base_partida(esc)
    celebran(esc, "una", "partida", "1204")

    def fechas():
        return [f for f, _ in leer(esc, lambda b: fiestas(b, jugador(b, P1, bruno, 99)))[0]]
    assert fechas() == ["", "1204"]
    payload = {"nivel": "director", "ambito_id": P1.ambito_id, "elementos": [{"tipo": "evento", "id": FIESTA}]}
    fecha, = [r["id"] for r in nodos(esc, M.EVENTO) if r.get("detalle_de")]
    lectores = quien_dirige_sin_secretos(esc)
    alcance = esc.alcance_de(orden("cambiar_visibilidad", [FIESTA], payload), lectores=lectores)
    assert {(e.id, e.cambio) for e in alcance.elementos if e.etiqueta == M.EVENTO} == {(FIESTA, "cierra"), (fecha, "cierra")}
    corregir(esc, "cambiar_visibilidad", [FIESTA], payload)
    assert fechas() == []
    corregir(esc, "deshacer", [FIESTA], undo_of=derive_id("cor", V, "cambiar_visibilidad", "1"))
    assert fechas() == ["", "1204"]


def test_revelar_un_acontecimiento_abre_su_fecha_y_no_la_que_es_mas_secreta(esc):  # noqa: F811
    _, bruno = base_partida(esc)
    se_habla_de_ella(esc)
    celebran(esc, "una", "director", "1204")
    celebran(esc, "dos", "director", "1210", {**MOTOR, "nivel": "secreto"})
    celebran(esc, "cita a la vista", "partida", "1214", {**MOTOR, "nivel": "secreto"})      # ve la cita, y no por eso la fecha

    def fechas():
        return [f for f, _ in leer(esc, lambda b: fiestas(b, jugador(b, P1, bruno, 99)))[0]]
    assert fechas() == []
    rev = revelacion(P1, [ElementoRef(tipo="evento", id=FIESTA)], Destinatario(tipo="personaje", id=bruno), 3)
    corregir(esc, "revelar", [FIESTA], {"revelacion": rev.model_dump(mode="json")})
    assert fechas() == ["", "1204"]
    celebran(esc, "tres", "secreto", "1212")                 # ni la que llega después
    assert fechas() == ["", "1204"]


def test_deshacer_la_fusion_de_dos_acontecimientos_da_lo_mismo_que_no_haberla_hecho():
    """Lo que se dijo mientras eran uno vuelve a aquel del que hablaba su fuente, y el aviso de las dos fechas sobra."""
    res = []
    for funde in (False, True):
        w = _escritor_en_memoria()
        _, bruno = base_partida(w)
        se_habla_de_ella(w)
        celebran(w, "una", "partida", "1204")
        if funde:
            corregir(w, "fusionar", [VERBENA], {"superviviente": FIESTA, "revela_identidad": True})
        celebran(w, "dos", "partida", "1210", de="la verbena")
        if funde:
            sabe, avisa = leer(w, lambda b: fiestas(b, clasificador(b)))
            assert {f for f, _ in sabe} == {"", "1204", "1210"} and len(avisa) == 1
            corregir(w, "deshacer", [VERBENA], undo_of=derive_id("cor", V, "fusionar", "1"))
        res.append([*(leer(w, lambda b, i=i: [fiestas(b, c, i) for c in (jugador(b, P1, bruno, 99), clasificador(b))]) for i in (FIESTA, VERBENA)),
                    [[r.get(k) for k in ("id", "entidad_id", "detalle_de", "nivel", "estado", "evidencias", "aportes")] for r in nodos(w, M.EVENTO)]])
    assert res[0] == res[1] and [f for f, _ in res[1][1][0][0]] == ["", "1210"] and not res[1][0][1][1]


def decide(esc, fiesta, nivel, n="1"):  # noqa: F811
    corregir(esc, "cambiar_visibilidad", [fiesta], {"nivel": nivel, "ambito_id": P1.ambito_id, "elementos": [{"tipo": "evento", "id": fiesta}]}, n=n)


def saben(esc, bruno=None):  # noqa: F811
    """De cada una, las fechas que ve quien juega o, sin él, quien lo ve todo."""
    return [leer(esc, lambda b, i=i: [f for f, _ in fiestas(b, jugador(b, P1, bruno, 99) if bruno else clasificador(b), i)[0]])
            for i in (FIESTA, VERBENA)]


@pytest.mark.parametrize("cuando", range(4))                 # antes de fundirlas, tras fundirlas, tras cerrar, tras deshacer la fusión
@pytest.mark.parametrize("nombrada", [FIESTA, VERBENA])
def test_lo_que_se_cierra_siendo_uno_vale_para_los_dos_llegue_cuando_llegue_el_otro(esc, nombrada, cuando):  # noqa: F811
    _, bruno = base_partida(esc)
    se_habla_de_ella(esc)
    una, otra = ("la fiesta", "la verbena") if nombrada == FIESTA else ("la verbena", "la fiesta")
    celebran(esc, "una", "partida", "1204", de=una)
    pasos = [lambda: funde(esc, VERBENA, FIESTA), lambda: decide(esc, nombrada, "secreto"), lambda: separa(esc, VERBENA)]
    pasos.insert(cuando, lambda: celebran(esc, "dos", "partida", "1204", de=otra))
    for paso in pasos:
        paso()
    assert saben(esc, bruno) == [[], []] and saben(esc) == [["", "1204"]] * 2
    assert copiados(esc) == [ent(otra)] and copiados(esc, quien_dirige_sin_secretos(esc)) == []
    corregir(esc, "deshacer", [nombrada], undo_of=derive_id("cor", V, "cambiar_visibilidad", "1"), n="abre")
    assert saben(esc, bruno) == [["", "1204"]] * 2 and copiados(esc) == []


def test_abrir_un_acontecimiento_fundido_no_abre_lo_que_dice_otro(esc):  # noqa: F811
    _, bruno = base_partida(esc)
    se_habla_de_ella(esc)
    reservada = {**MOTOR, "nivel": "director"}

    def citas():
        return [leer(esc, lambda b, i=i: sorted(c[-3:] for _, cs in fiestas(b, jugador(b, P1, bruno, 99), i)[0] for c in cs))
                for i in (FIESTA, VERBENA)]
    celebran(esc, "una", "partida", None, reservada)
    funde(esc, VERBENA, FIESTA)
    decide(esc, FIESTA, "partida")
    celebran(esc, "dos", "partida", None, reservada, de="la verbena")
    assert citas()[0] == ["una"]                             # lo que llega después, por su fuente
    celebran(esc, "tre", "partida", de="la verbena")
    assert citas()[0] == ["tre", "una"]
    decide(esc, FIESTA, "secreto", "2")
    assert citas()[0] == []
    decide(esc, FIESTA, "partida", "3")                      # la última decisión sobre las dos ya no cierra
    assert citas()[0] == ["tre", "una"]
    decide(esc, FIESTA, "secreto", "4")
    separa(esc, VERBENA)
    decide(esc, FIESTA, "partida", "5")                      # ya no son una: solo la que nombra
    assert citas() == [["una"], []] and copiados(esc) == [VERBENA]
    decide(esc, VERBENA, "partida", "6")
    assert citas() == [["una"], ["tre"]] and copiados(esc) == []


def test_abrir_algo_un_acontecimiento_secreto_no_cierra_lo_que_otra_fuente_dice_a_la_vista(esc):  # noqa: F811
    _, bruno = base_partida(esc)
    se_habla_de_ella(esc)
    celebran(esc, "una", "partida", None, {**MOTOR, "nivel": "secreto"})
    celebran(esc, "dos", "partida", de="la verbena")
    funde(esc, VERBENA, FIESTA)
    for n, (nivel, sabe) in enumerate([("director", [""]), ("denegado", []), ("secreto", [""])]):     # el último, el de su fuente
        decide(esc, FIESTA, nivel, str(n))
        assert saben(esc, bruno)[0] == sabe


@pytest.mark.parametrize("nivel", ["partida", "secreto"])
def test_el_alcance_de_cerrar_uno_dice_lo_que_cierra_del_otro_si_quien_ordena_lo_ve(esc, nivel):  # noqa: F811
    base_partida(esc)
    se_habla_de_ella(esc)
    celebran(esc, "una", "partida")
    celebran(esc, "dos", nivel, de="la verbena")
    funde(esc, VERBENA, FIESTA)
    lectores, ve = quien_dirige_sin_secretos(esc), nivel == "partida"
    o = orden("cambiar_visibilidad", [FIESTA], {"nivel": "denegado", "ambito_id": P1.ambito_id, "elementos": [{"tipo": "evento", "id": FIESTA}]})
    alcance = esc.alcance_de(o, lectores=lectores)
    assert {(e.id, e.cambio) for e in alcance.elementos if e.etiqueta == M.EVENTO} == {(FIESTA, "cierra"), *([(VERBENA, "cierra")] if ve else [])}
    assert esc.apply_correction(o, lectores=lectores).state == "publicado"
    assert [a["afectados"] for a in nodos(esc, M.AVISO, clase="sin_verlo")] == ([] if ve else [[f"{M.EVENTO} {VERBENA}"]])


def test_lo_que_se_cerro_siendo_uno_sigue_cerrado_si_se_va_a_otra_partida(esc):  # noqa: F811
    base_partida(esc)
    se_habla_de_ella(esc)
    celebran(esc, "una", "partida")
    dos = celebran(esc, "dos", "partida", de="la verbena")
    funde(esc, VERBENA, FIESTA)
    decide(esc, FIESTA, "secreto")
    separa(esc, VERBENA)
    mover(esc, dos, P2)
    assert [r["nivel"] for r in nodos(esc, M.EVENTO, ambito_id=P2.ambito_id) if r["estado"] == "vigente"] == ["secreto"]


def test_revelar_un_acontecimiento_no_abre_la_fecha_que_se_cerro_con_la_de_otro(esc):  # noqa: F811
    _, bruno = base_partida(esc)
    se_habla_de_ella(esc)
    celebran(esc, "una", "director", "1204")
    celebran(esc, "dos", "director", "1204", de="la verbena")
    funde(esc, VERBENA, FIESTA)
    fecha, = [r["id"] for r in nodos(esc, M.EVENTO) if r.get("detalle_de") == VERBENA]
    decide(esc, fecha, "secreto")
    rev = revelacion(P1, [ElementoRef(tipo="evento", id=FIESTA)], Destinatario(tipo="personaje", id=bruno), 3)
    corregir(esc, "revelar", [FIESTA], {"revelacion": rev.model_dump(mode="json")})
    assert saben(esc, bruno)[0] == [""]


@pytest.mark.parametrize("nivel", ["partida", "secreto"])
def test_fundir_dos_acontecimientos_con_fechas_distintas_avisa_a_quien_ve_las_dos(esc, nivel):  # noqa: F811
    base_partida(esc)
    se_habla_de_ella(esc)
    celebran(esc, "una", nivel, "1204")
    celebran(esc, "dos", "partida", "1210", de="la verbena")

    def avisados():
        ve_todo, dirige = (leer(esc, lambda b, c=c: len(fiestas(b, c or clasificador(b))[1])) for c in (None, *quien_dirige_sin_secretos(esc)))
        return ve_todo, dirige
    esperado = (1, int(nivel == "partida"))
    assert avisados() == (0, 0)
    for n in "12":
        corregir(esc, "fusionar", [VERBENA], {"superviviente": FIESTA, "revela_identidad": True}, n=n)
        assert avisados() == esperado
        if n == "2":                                         # que alguien lo resuelva no impide deshacer
            aviso, = nodos(esc, M.AVISO, clase="contradiccion")
            assert esc.resolver_aviso(V, aviso["id"], autor="d", motivo="m").state == "publicado"
        corregir(esc, "deshacer", [VERBENA], undo_of=derive_id("cor", V, "fusionar", n), n=n)
        assert avisados() == (0, 0)


def test_al_cerrar_una_entidad_y_su_acontecimiento_se_dice_a_quien_se_revelo_cada_uno(esc):  # noqa: F811
    """Tienen el mismo id. A Ana se le contó quién es; a Bruno, que ocurrió."""
    ana, bruno = base_partida(esc)
    l = celebran(esc, "una", "partida")
    for quien, suyos in ((ana, [elemento("entidad", FIESTA), elemento("nombre", FIESTA, "la fiesta")]), (bruno, [elemento("evento", FIESTA)])):
        rev = revelacion(P1, suyos, Destinatario(tipo="personaje", id=quien), 3)
        corregir(esc, "revelar", [FIESTA], {"revelacion": rev.model_dump(mode="json")}, n=quien)
    cierra = orden("cambiar_visibilidad", [l.doc], {"nivel": "secreto"})
    dicen = esc.alcance_de(cierra, lectores=quien_dirige_sin_secretos(esc)).siguen_revelados
    assert [dicen.get(f"{etiqueta} {FIESTA}") for etiqueta in (M.ENTIDAD, M.EVENTO)] == [[ana], [bruno]]
    assert esc.apply_correction(cierra, lectores=quien_dirige_sin_secretos(esc)).siguen_revelados == dicen


def test_lo_que_alguien_habia_decidido_de_una_entidad_y_de_su_acontecimiento_se_dice_por_separado_y_solo_lo_que_se_ve(esc):  # noqa: F811
    tres(esc)
    l = celebran(esc, "una", "partida")
    corregir(esc, "cambiar_visibilidad", [FIESTA], {"nivel": "partida"}, n="entidad")
    suyo = {"ambito_id": P1.ambito_id, "elementos": [elemento("evento", FIESTA).model_dump(mode="json")]}
    corregir(esc, "cambiar_visibilidad", [FIESTA], {"nivel": "futuro", **suyo}, n="acontecimiento")
    cierra = orden("cambiar_visibilidad", [l.doc], {"nivel": "secreto"})
    todo = quien_dirige_sin_secretos(esc, Permiso.dirigir, Permiso.clasificar, Permiso.ver_secreto, Permiso.ver_futuro)
    dicen = [[x for x in esc.alcance_de(cierra, lectores=quien).decisiones_sustituidas if x.endswith(FIESTA)]
             for quien in (quien_dirige_sin_secretos(esc, *LECTORES["secretos"]), todo)]
    assert dicen == [[f"{M.ENTIDAD} {FIESTA}"], sorted([f"{M.ENTIDAD} {FIESTA}", f"{M.EVENTO} {FIESTA}"])]


def test_si_dos_acontecimientos_vuelven_a_ser_uno_no_hay_cierre_que_decidir_hasta_que_se_separen(esc):  # noqa: F811
    tres(esc)
    celebran(esc, "una", "partida")
    celebran(esc, "otra", "partida", de="la verbena")

    def pendientes():
        return [a["registro_id"] for a in nodos(esc, M.AVISO, estado="pendiente") if a["clase"] == CIERRE_COPIADO]
    cierra = {"ambito_id": P1.ambito_id, "elementos": [elemento("evento", VERBENA).model_dump(mode="json")]}
    for n in ("1", "2"):
        corregir(esc, "fusionar", [FIESTA], {"superviviente": VERBENA, "revela_identidad": True}, n=n)
        assert pendientes() == []
        if n == "1":
            corregir(esc, "cambiar_visibilidad", [VERBENA], {"nivel": "secreto", **cierra}, n="cierra")
        corregir(esc, "deshacer", [FIESTA], undo_of=derive_id("cor", V, "fusionar", n), n=f"separa{n}")
        assert pendientes() == [FIESTA]
    abre = orden("cambiar_visibilidad", [VERBENA], {"nivel": "partida", **cierra}, n="abre")
    assert esc.alcance_de(abre).vale_tambien == {f"{M.EVENTO} {FIESTA}": "sigue_cerrada"}
