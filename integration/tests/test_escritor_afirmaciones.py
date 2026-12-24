"""Un hecho se ve por la fuente que lo dice, y con sus palabras: ni el orden en que llegaron ni lo que diga otra que no se ve lo cambian."""
from __future__ import annotations

import json
import random
from itertools import permutations

import pytest

from escritor_fabrica import P1, V, Lote
from s9k_contrato.ids import derive_id
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.lectura import texto_para, ver_afirmacion
from test_escritor import base_partida, corregir, jugador, leer, nodo, nodos, publicar
from test_escritor_ambito import _escritor_en_memoria
from test_escritor_ocultacion import MOTOR
from test_escritor_orden import DORA, EVA, GIL, LECTORES, tres
from test_escritor_quien import orden, quien_dirige_sin_secretos, revision


def fuente(ana, doc, nivel, palabras, restriccion=None, valor="la llave", lote=None, nombre="Ana"):
    """Dice que Ana guarda algo, con esas palabras. `lote`: dentro de ese, y no en uno suyo."""
    l = lote or Lote(doc, ambito=P1, nivel=nivel, doc=doc)
    if ana not in l.referidas:
        l.referir(ana)
    e = l.frase(f"{nombre} {palabras} {valor}, dice {doc}", nivel=nivel)
    l.afirma(ana, "guarda", valor, e, predicate_original=palabras, restriccion_propuesta=restriccion)
    return l


def lo_que_leen(esc, bruno):
    """De cada lector y cada hecho que ve: qué se guarda, con qué palabras y con qué citas."""
    def mirar(b, ctx):
        res = []
        for r in b.listar(M.AFIRMACION):
            if (d := ver_afirmacion(b, r["id"], ctx)).visible:
                c = json.loads(texto_para(b, r["id"], ctx))
                citas = sorted(b.nodo(M.EVIDENCIA, i)["cita"] for i in d.evidencias_visibles)
                res.append((c["object_value"]["original_text"], c["predicate_original"], citas))
        return sorted(res)
    dirigen = {quien: quien_dirige_sin_secretos(esc, *permisos)[0] for quien, permisos in LECTORES.items()}
    return {"juega": leer(esc, lambda b: mirar(b, jugador(b, P1, bruno, 99))),
            **{quien: leer(esc, lambda b, c=ctx: mirar(b, c)) for quien, ctx in dirigen.items()}}


def como_queda(esc, bruno):
    """Todo lo que puede depender del orden, menos los identificadores."""
    hechos = {r["id"]: r for r in nodos(esc, M.AFIRMACION)}
    citas = {r["id"]: r["cita"] for r in nodos(esc, M.EVIDENCIA)}
    de = {i: json.loads(r["contenido"])["object_value"]["original_text"] for i, r in hechos.items()}
    return (lo_que_leen(esc, bruno),
            sorted((de[i], r["nivel"], r["niveles_origen"], json.loads(r["contenido"])["predicate_original"]) for i, r in hechos.items()),
            sorted((de[a["registro_id"]], a["nivel_publicado"], a["nivel_fuente"], sorted(citas[i] for i in a["evidencias"]))
                   for a in nodos(esc, M.AVISO, estado="pendiente") if a.get("registro_id") in de))


def test_al_abrir_por_la_fuente_publica_no_salen_las_palabras_de_la_secreta():
    quedan = []
    for llegan in permutations([("aparte", "secreto", "esconde del rey"), ("cuento", "partida", "guarda")]):
        w = _escritor_en_memoria()
        ana, bruno = base_partida(w)
        for f in llegan:
            publicar(w, fuente(ana, *f))
        hecho, = nodos(w, M.AFIRMACION)
        assert hecho["nivel"] == "partida" and "esconde" not in hecho["contenido"]
        quedan.append(como_queda(w, bruno))
        leen = quedan[-1][0]
        assert leen["juega"] == [("la llave", "guarda", ["Ana guarda la llave, dice cuento"])]
        assert [len(citas) for *_, citas in leen["secretos"]] == [2]
    assert quedan[0] == quedan[1]


def test_cada_lector_lee_el_hecho_con_las_palabras_de_una_fuente_que_ve():
    """Dos que no se comparan: la pieza se dice con las de una, y quien solo ve la otra lo lee con las suyas."""
    for llegan in permutations([("diario", "futuro", "guardará"), ("aparte", "secreto", "esconde")]):
        w = _escritor_en_memoria()
        ana, bruno = base_partida(w)
        for f in llegan:
            publicar(w, fuente(ana, *f))
        leen = lo_que_leen(w, bruno)
        assert {q: [(p, len(citas)) for _, p, citas in leen[q]] for q in leen} == {
            "juega": [], "dirige": [], "nadie": [], "secretos": [("esconde", 1)], "futuro": [("guardará", 1)]}


@pytest.mark.parametrize("juntas", [False, True])
def test_un_hecho_no_depende_del_orden_en_que_llegan_sus_fuentes(juntas):
    """Al azar: fuentes de cualquier nivel, con o sin restricción del motor, en cualquier orden, en un lote o en varios, y releídas."""
    for semilla in range(24):
        azar = random.Random(semilla)
        fuentes = [(f"doc{n}", azar.choice(["partida", "referencia", "personaje", "director", "secreto", "futuro"]),
                    azar.choice(["guarda", "esconde", "custodia"]), MOTOR if azar.random() < .2 else None,
                    azar.choice(["la llave", "la llave", "el anillo"])) for n in range(4)]
        quedan = []
        for vez in range(3):
            w = _escritor_en_memoria()
            ana, bruno = base_partida(w)
            llegan = fuentes if vez == 0 else azar.sample(fuentes, len(fuentes))
            if juntas:
                lote = Lote("junto", ambito=P1, nivel="partida", doc="junto")
                for f in llegan:
                    fuente(ana, *f, lote=lote)
                lotes = [lote]
            else:
                lotes = [fuente(ana, *f) for f in llegan]
            for l in lotes:
                publicar(w, l)
            antes = w.almacen.volcado(V)
            for l in lotes[::-1]:
                publicar(w, l)
            assert w.almacen.volcado(V) == antes, (semilla, llegan)
            quedan.append(como_queda(w, bruno))
        assert quedan[0] == quedan[1] == quedan[2], (semilla, fuentes)


def test_la_misma_cita_con_lo_que_propone_el_motor_da_lo_mismo_en_cualquier_orden():
    """El motor la relee y propone restringirla, o deja de proponerlo; después, otra fuente la dice sin restricción."""
    quedan = []
    for propone in ((None, MOTOR), (MOTOR, None)):
        w = _escritor_en_memoria()
        ana, bruno = base_partida(w)
        for n, restriccion in enumerate(propone):
            l = Lote(f"pasada {n}", ambito=P1, nivel="partida", doc="uno")
            l.referir(ana)
            publicar(w, fuente(ana, "uno", "partida", "guarda", restriccion, lote=l))
        assert [r["nivel"] for r in nodos(w, M.AFIRMACION)] == [MOTOR["nivel"]] and lo_que_leen(w, bruno)["juega"] == []
        publicar(w, fuente(ana, "dos", "partida", "custodia"))
        quedan.append(como_queda(w, bruno))
        assert quedan[-1][0]["juega"] == [("la llave", "custodia", ["Ana custodia la llave, dice dos"])]
    assert quedan[0] == quedan[1]


# ----------------------------------------------------------------- lo que hace una persona, y deshacerlo
@pytest.mark.parametrize("op, payload", [("cambiar_visibilidad", {"nivel": "secreto"}), ("cambiar_visibilidad", {"nivel": "partida"})])
def test_al_deshacer_lo_que_se_decidio_sobre_un_hecho_vuelve_lo_que_sostienen_sus_fuentes(op, payload):
    """Mientras dura, manda; la fuente que llegó entretanto cuenta al deshacerlo. Y si no llegó ninguna pública, sigue siendo un secreto."""
    for publica in (True, False):
        w = _escritor_en_memoria()
        ana, bruno = base_partida(w)
        publicar(w, fuente(ana, "aparte", "secreto", "esconde"))
        hecho, = nodos(w, M.AFIRMACION)
        corregir(w, op, [hecho["id"]], payload)
        if publica:
            publicar(w, fuente(ana, "cuento", "partida", "guarda"))
        ve = [("la llave", "guarda", ["Ana guarda la llave, dice cuento"])] if publica else []
        assert lo_que_leen(w, bruno)["juega"] == (ve if payload["nivel"] == "partida" else [])
        corregir(w, "deshacer", [hecho["id"]], undo_of=derive_id("cor", V, op, "1"))
        hecho, = nodos(w, M.AFIRMACION)
        assert (hecho["nivel"], lo_que_leen(w, bruno)["juega"]) == ("partida" if publica else "secreto", ve)


def test_deshacerlo_todo_deja_lo_que_dicen_las_fuentes():
    """Al azar: fuentes que llegan entre cierres, retiradas, fusiones y sus deshacer. En ningún momento quien juega lee palabras de una
    fuente que no ve; y con todo deshecho y releído queda lo mismo que si nadie hubiera ordenado nada."""
    for semilla in range(24):
        azar, historia, ordenes = random.Random(semilla), [], []
        w, control = _escritor_en_memoria(), _escritor_en_memoria()
        for x in (w, control):
            ana, bruno = base_partida(x)
            l = Lote("eva", doc="eva")
            eva = l.entidad("Eva", l.frase("Eva viaja sola"))
            publicar(x, l)
        lotes = []
        for n in range(5):
            quien, nombre = azar.choice([(ana, "Ana"), (eva, "Eva")])
            lotes.append(fuente(quien, f"doc{n}", azar.choice(["partida", "personaje", "secreto"]), azar.choice(["guarda", "esconde", "custodia"]),
                                nombre=nombre))
        esperan = list(lotes)
        for paso in range(12):
            vigentes = [r["id"] for r in nodos(w, M.AFIRMACION, estado="vigente")]
            que = azar.choice(["llega", "llega", "cierra", "cierra la fuente", "retira", "funde", "deshace"])
            if que == "llega" and esperan:
                publicar(w, esperan.pop())
            elif que == "deshace" and ordenes:
                op, n, objetivo = ordenes.pop()
                corregir(w, "deshacer", [objetivo], undo_of=derive_id("cor", V, op, n), n=f"d{paso}")
            elif que in ("cierra", "retira") and vigentes:
                ordenes.append(("cambiar_visibilidad" if que == "cierra" else "retractar", str(paso), azar.choice(sorted(vigentes))))
                corregir(w, ordenes[-1][0], [ordenes[-1][2]], {"nivel": "secreto"} if que == "cierra" else {}, n=str(paso))
            elif que == "cierra la fuente" and len(esperan) < len(lotes):
                ordenes.append(("cambiar_visibilidad", str(paso), azar.choice(lotes[len(esperan):]).doc))
                corregir(w, "cambiar_visibilidad", [ordenes[-1][2]], {"nivel": "secreto"}, n=str(paso))
            elif que == "funde" and not any(op == "fusionar" for op, *_ in ordenes):
                ordenes.append(("fusionar", str(paso), eva))
                corregir(w, "fusionar", [eva], {"superviviente": ana, "revela_identidad": True}, n=str(paso))
            else:
                continue
            historia.append((que, ordenes[-1:]))
            for _, palabras, citas in lo_que_leen(w, bruno)["juega"]:
                assert any(palabras in cita for cita in citas), (semilla, historia)
        while ordenes:
            op, n, objetivo = ordenes.pop()
            corregir(w, "deshacer", [objetivo], undo_of=derive_id("cor", V, op, n), n=f"fin{n}")
        for x in (w, control):
            for l in lotes:
                publicar(x, l)
        quedan = [(lo_que_leen(x, bruno), sorted((r["sujeto_id"], r["nivel"]) for r in nodos(x, M.AFIRMACION, estado="vigente")))
                  for x in (w, control)]
        assert quedan[0] == quedan[1], (semilla, historia)


@pytest.mark.parametrize("cual", [DORA, EVA])                # se cierra el que recibe al otro, o el que se le une
def test_lo_que_alguien_cerro_sigue_cerrado_si_otro_funde_sin_verlo(cual):
    w = _escritor_en_memoria()
    bruno = tres(w)
    for ella, doc, nombre in ((DORA, "uno", "Dora"), (EVA, "dos", "Eva"), (GIL, "tres", "Gil")):
        publicar(w, fuente(ella, doc, "partida", "guarda", nombre=nombre))
    cerrado, = nodos(w, M.AFIRMACION, sujeto_id=cual)
    corregir(w, "cambiar_visibilidad", [cerrado["id"]], {"nivel": "secreto"})
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    solo_gil = [("la llave", "guarda", ["Gil guarda la llave, dice tres"])]
    assert lo_que_leen(w, bruno)["juega"] == solo_gil
    r = w.apply_correction(orden("fusionar", [DORA], {"superviviente": GIL, "revela_identidad": True}, n="2"), lectores=quien_dirige_sin_secretos(w))
    assert r.state == "publicado" and lo_que_leen(w, bruno)["juega"] == solo_gil


@pytest.mark.parametrize("pasa", ["llega", "se cierra"])
@pytest.mark.parametrize("clase", [M.EQUIVALENCIA, M.AFIRMACION])
def test_no_se_dice_que_ha_cambiado_por_una_fuente_que_no_ve_y_por_una_que_ve_si(clase, pasa):
    """Lo mismo, hable la fuente que no ve de esa pieza o de otra: si «lo publicado ha cambiado» saltara, diría que la sostiene algo más."""
    dichos = []
    for de_ella in (True, False):
        w = _escritor_en_memoria()
        tres(w)

        def dice(doc, nivel, suya=True):
            l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
            e = l.frase(f"Dora, dice {doc}")
            if clase == M.AFIRMACION:
                l.afirma(l.referir(DORA), "guarda", "la llave" if suya else "el anillo", e, predicate_original=f"guarda, dice {doc}")
            else:
                l.opera("equivalencia", [l.referir(DORA), l.referir(EVA if suya else GIL)], e)
            publicar(w, l)
            return l.doc
        dice("propia", "futuro")
        pieza, = nodos(w, clase)
        oculta = dice("aparte", "secreto", de_ella) if pasa == "se cierra" else None
        antes, vista = nodo(w, clase, pieza["id"])["nivel"], {"vista": {"revision": revision(w)}}
        if oculta is None:
            dice("aparte", "secreto", de_ella)
        else:
            corregir(w, "cambiar_visibilidad", [oculta], {"nivel": "denegado"}, n="otra")
        assert (nodo(w, clase, pieza["id"])["nivel"] != antes) == de_ella

        def codigos():
            lectores = quien_dirige_sin_secretos(w, *LECTORES["futuro"])
            return [w.alcance_de(orden(op, [pieza["id"]], {**payload, **vista}), lectores=lectores).codigo
                    for op, payload in (("cambiar_visibilidad", {"nivel": "director"}), ("retractar", {}))]
        dichos.append(codigos())
        dice("cuento", "partida")
        dichos.append(codigos())
    assert dichos == [[None, None], ["VISTA_CAMBIADA"] * 2] * 2
