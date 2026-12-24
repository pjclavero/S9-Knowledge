"""Un hecho se ve por la fuente que lo dice, y con sus palabras: ni el orden en que llegaron ni lo que diga otra que no se ve lo cambian."""
from __future__ import annotations

import json
import random
from itertools import permutations

import pytest

from escritor_fabrica import P1, P2, V, Lote, elemento, revelacion
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Destinatario
from s9k_contrato.web import Permiso
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.lectura import avisos_para, texto_para, ver_afirmacion
from test_escritor import _activar, base_partida, corregir, jugador, leer, nodo, nodos, publicar
from test_escritor_ambito import _escritor_en_memoria, mover
from test_escritor_ocultacion import MOTOR
from test_escritor_orden import DORA, EVA, GIL, LECTORES, tres
from test_escritor_quien import orden, quien_dirige_sin_secretos, revision
from test_escritor_reingesta import clasificador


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
        fuentes = []
        for n in range(4):                                   # el motor solo propone lo que cierra más que su fuente
            nivel = azar.choice(["partida", "referencia", "personaje", "director", "secreto", "futuro"])
            fuentes.append((f"doc{n}", nivel, azar.choice(["guarda", "esconde", "custodia"]),
                            MOTOR if nivel == "partida" and azar.random() < .5 else None, azar.choice(["la llave", "la llave", "el anillo"])))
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


def test_releer_un_documento_de_varios_niveles_no_cambia_nada():
    """Los dos que no se comparan lo dejan sin clasificar; el otro ya quedaba dentro del primero."""
    w = _escritor_en_memoria()
    l = Lote("mezcla", ambito=P1, nivel="partida", doc="mezcla")
    for nivel in ("director", "partida", "referencia"):
        l.frase(f"Algo de {nivel}", nivel=nivel, citada=False)
    publicar(w, l)
    documento = nodo(w, M.DOCUMENTO, l.doc)
    assert (documento["nivel"], documento["niveles_origen"]) == ("pendiente_clasificacion", ["director", "referencia"])
    antes = w.almacen.volcado(V)
    publicar(w, l)
    assert w.almacen.volcado(V) == antes


def test_revelar_un_hecho_no_abre_lo_que_dice_de_el_una_fuente_mas_cerrada():
    """El hecho es del grupo; que además lo sostenga una cita a la vista es un secreto. La regla no puede apoyarse en ella, y quien lo recibe
    porque lo revela una persona lo lee sin esa cita."""
    w = _escritor_en_memoria()
    ana, bruno = base_partida(w)
    _activar(w)
    publicar(w, fuente(ana, "aparte", "partida", "esconde del rey", {**MOTOR, "nivel": "secreto"}))
    l = Lote("dicho", ambito=P1, nivel="grupo", sesion=3, doc="dicho")
    c = l.afirma(l.referir(ana), "guarda", "la llave", l.frase("Ana guarda la llave", nivel="grupo"), predicate_original="guarda")
    l.propone([elemento("afirmacion", c).model_dump(mode="json")], {"tipo": "participantes_sesion", "resolution": "resuelta"},
              l.frase("Todos lo oyen", nivel="partida"))
    assert publicar(w, l).revelaciones_aplicadas == 0
    (hecho,), (propuesta,) = nodos(w, M.AFIRMACION), nodos(w, M.PROPUESTA)
    assert (hecho["nivel"], propuesta["motivo_no_aplicada"], lo_que_leen(w, bruno)["juega"]) == ("grupo", "cierre_incompleto", [])
    assert corregir(w, "revelar", [hecho["id"]], {"propuesta_id": propuesta["id"]}).concesiones_creadas == 2
    assert lo_que_leen(w, bruno)["juega"] == [("la llave", "guarda", [])]


SECRETO = {**MOTOR, "nivel": "secreto"}


def test_abrir_un_hecho_a_proposito_no_ensena_que_lo_dice_una_fuente_mas_cerrada():
    """Las dos citas están a la vista; lo que dicen del hecho lo restringe el motor. Quien lo abre abre lo que le daba su nivel, con su cita; lo
    que solo sostenía la otra sigue cerrado, también cuando se retira la primera."""
    w = _escritor_en_memoria()
    ana, bruno = base_partida(w)
    publicar(w, abre := fuente(ana, "dicho", "partida", "guarda", MOTOR))
    publicar(w, fuente(ana, "aparte", "partida", "esconde del rey", SECRETO))
    hecho, = nodos(w, M.AFIRMACION)
    antes = lo_que_leen(w, bruno)
    assert antes["juega"] == []
    corregir(w, "cambiar_visibilidad", [hecho["id"]], {"nivel": "partida"})
    leen = lo_que_leen(w, bruno)
    assert leen["juega"] == leen["dirige"] == [("la llave", "guarda", ["Ana guarda la llave, dice dicho"])]
    assert [len(citas) for *_, citas in leen["secretos"]] == [2]
    corregir(w, "deshacer", [hecho["id"]], undo_of=derive_id("cor", V, "cambiar_visibilidad", "1"))
    assert lo_que_leen(w, bruno) == antes
    corregir(w, "cambiar_visibilidad", [hecho["id"]], {"nivel": "partida"}, n="2")
    w.retirar_fuente(V, abre.doc, autor="d", motivo="m")
    assert lo_que_leen(w, bruno)["juega"] == []


def test_lo_que_se_revelo_de_un_hecho_no_cambia_con_las_fuentes_que_llegan_o_se_retiran():
    """Vale el nivel que tenía al revelarlo: ni lo cierra otra más abierta ni, si se retira la que lo sostenía, abre la más cerrada."""
    w = _escritor_en_memoria()
    ana, bruno = base_partida(w)
    publicar(w, dicho := fuente(ana, "dicho", "partida", "guarda", MOTOR))
    publicar(w, fuente(ana, "aparte", "partida", "esconde del rey", SECRETO))
    hecho, = nodos(w, M.AFIRMACION)
    rev = revelacion(P1, [elemento("afirmacion", hecho["id"])], Destinatario(tipo="personaje", id=bruno), 3)
    corregir(w, "revelar", [hecho["id"]], {"revelacion": rev.model_dump(mode="json")})
    assert lo_que_leen(w, bruno)["juega"] == [("la llave", "guarda", ["Ana guarda la llave, dice dicho"])]
    publicar(w, tarde := fuente(ana, "tarde", "partida", "custodia"))
    assert lo_que_leen(w, bruno)["juega"] == [("la llave", "custodia", ["Ana custodia la llave, dice tarde", "Ana guarda la llave, dice dicho"])]
    for l in (dicho, tarde):
        w.retirar_fuente(V, l.doc, autor="d", motivo="m")
    (_, palabras, citas), = lo_que_leen(w, bruno)["juega"]
    assert citas == [] and "esconde" not in palabras


def test_un_aviso_no_da_la_cita_que_se_ha_cerrado_desde_entonces():
    """Dice que otra fuente, más reservada, sostiene el hecho. Quien ya no ve esa cita se queda sin el aviso."""
    w = _escritor_en_memoria()
    ana, _ = base_partida(w)
    publicar(w, fuente(ana, "cuento", "partida", "guarda"))
    publicar(w, aparte := fuente(ana, "aparte", "partida", "esconde", MOTOR))
    hecho, = nodos(w, M.AFIRMACION)
    cita, = aparte.evs

    def ven():
        dirige, = quien_dirige_sin_secretos(w)
        return [leer(w, lambda b, c=c: [a["evidencias"] for a in avisos_para(b, c or clasificador(b)) if a.get("registro_id") == hecho["id"]])
                for c in (dirige, None)]
    assert ven() == [[[cita]], [[cita]]]
    corregir(w, "cambiar_visibilidad", [cita], {"nivel": "secreto"})
    assert nodos(w, M.AVISO, estado="pendiente", registro_id=hecho["id"]) and ven() == [[], [[cita]]]


def test_no_se_nota_que_dice_un_hecho_una_fuente_mas_cerrada_aunque_su_cita_este_a_la_vista():
    dichos = []
    for de_el in (True, False):                              # habla de ese hecho, o de otro
        w = _escritor_en_memoria()
        ana, _ = base_partida(w)
        publicar(w, fuente(ana, "cuento", "partida", "guarda"))
        hecho, = nodos(w, M.AFIRMACION)
        vista = {"vista": {"revision": revision(w)}}
        publicar(w, fuente(ana, "aparte", "partida", "esconde", SECRETO, valor="la llave" if de_el else "el anillo"))
        lectores = quien_dirige_sin_secretos(w)
        dichos.append([w.alcance_de(orden(op, [hecho["id"]], {**payload, **vista}), lectores=lectores).codigo
                       for op, payload in (("cambiar_visibilidad", {"nivel": "director"}), ("retractar", {}))])
    assert dichos == [[None, None]] * 2


# ----------------------------------------------------------------- lo que hace una persona, y deshacerlo
def palabras_de(esc, bruno):
    return {quien: [p for _, p, _ in hechos] for quien, hechos in lo_que_leen(esc, bruno).items() if quien in ("secretos", "futuro")}


@pytest.mark.parametrize("edita", ["futuro", "secretos", "los dos"])
def test_editar_un_hecho_deja_a_cada_fuente_sus_palabras(edita):
    """Dos fuentes que no se comparan. Quien edita solo ve una, o las dos: lo que cambia del hecho vale para todos; las palabras que pone,
    para las fuentes que ve. Lo que se le responde no depende de la que no ve, y al deshacer cada una vuelve a lo suyo."""
    respuestas = []
    for de_ella in (True, False):                            # la que no ve quien edita habla de esto, o de otra cosa
        w = _escritor_en_memoria()
        ana, bruno = base_partida(w)
        for doc, nivel, palabras in (("diario", "futuro", "guardará"), ("aparte", "secreto", "esconde del rey")):
            otra = not de_ella and nivel != {"futuro": "futuro", "secretos": "secreto"}.get(edita, "futuro")
            publicar(w, fuente(ana, doc, nivel, palabras, valor="el anillo" if otra else "la llave"))
        hecho = next(r for r in nodos(w, M.AFIRMACION) if "la llave" in r["contenido"])
        lectores = quien_dirige_sin_secretos(w, *LECTORES.get(edita, (Permiso.dirigir, Permiso.ver_secreto, Permiso.ver_futuro)))
        antes, ordenes, dichas = como_queda(w, bruno), [], []

        def da(o):
            alcance, r = w.alcance_de(o, lectores=lectores), w.apply_correction(o, lectores=lectores)
            assert r.state == "publicado", r.rejected
            dichas.append((alcance.codigo, r.model_dump(exclude={"published_at"})))
        for cambios, leen in (({"polarity": "negativa"}, {"secretos": "esconde del rey", "futuro": "guardará"}),
                              ({"predicate_original": "vigila"}, {
                                  "secretos": "esconde del rey" if edita == "futuro" else "vigila",
                                  "futuro": "guardará" if edita == "secretos" else "vigila"})):
            ordenes.append(orden("editar", [hecho["id"]], {"cambios": cambios}, n=str(len(ordenes))))
            da(ordenes[-1])
            assert nodo(w, M.AFIRMACION, hecho["id"])["polaridad"] == "negativa"
            # La que no ve también se niega. Consta en la corrección, y en ningún otro sitio.
            oculta = {"futuro": "esconde del rey", "secretos": "guardará"}.get(edita)
            sin_ver = [a["id"] for a in nodos(w, M.APOYO, afirmacion_id=hecho["id"])
                       if "polarity" in cambios and json.loads(a["contenido"])["predicate_original"] == oculta]
            assert len(sin_ver) == (de_ella and edita != "los dos" and "polarity" in cambios)
            assert (nodo(w, M.CORRECCION, ordenes[-1].correction_id).get("apoyos_sin_ver") or []) == sin_ver
            if de_ella:
                assert palabras_de(w, bruno) == {quien: [p] for quien, p in leen.items()}
        for n, o in enumerate(ordenes[::-1]):
            da(orden("deshacer", [hecho["id"]], undo_of=o.correction_id, n=str(n)))
        assert como_queda(w, bruno) == antes
        respuestas.append(dichas)
    assert respuestas[0] == respuestas[1]


@pytest.mark.parametrize("otra, codigo", [("futuro", "VISTA_CAMBIADA"), ("secretos", None)])
def test_que_otra_persona_cambie_las_palabras_solo_cuenta_si_son_de_una_fuente_que_se_ve(otra, codigo):
    """Mira quien ve la fuente del futuro. El hecho ya lo había editado alguien: las palabras son lo único que cambia."""
    w = _escritor_en_memoria()
    ana, _ = base_partida(w)
    publicar(w, fuente(ana, "diario", "futuro", "guardará"))
    publicar(w, fuente(ana, "aparte", "secreto", "esconde"))
    hecho, = nodos(w, M.AFIRMACION)
    corregir(w, "editar", [hecho["id"]], {"cambios": {"polarity": "negativa"}})
    vista = {"vista": {"revision": revision(w)}}
    r = w.apply_correction(orden("editar", [hecho["id"]], {"cambios": {"predicate_original": "vigila"}}, n="otra"),
                           lectores=quien_dirige_sin_secretos(w, *LECTORES[otra]))
    assert r.state == "publicado"
    mira = quien_dirige_sin_secretos(w, *LECTORES["futuro"])
    assert w.alcance_de(orden("cambiar_visibilidad", [hecho["id"]], {"nivel": "secreto", **vista}, n="mia"), lectores=mira).codigo == codigo


def test_las_palabras_que_puso_una_persona_no_las_cambia_otra_fuente():
    """La que llega después conserva las suyas; al deshacer la edición queda lo que dirían las dos."""
    w, control = _escritor_en_memoria(), _escritor_en_memoria()
    for x in (w, control):
        ana, bruno = base_partida(x)
        publicar(x, fuente(ana, "cuento", "partida", "guarda"))
        hecho, = nodos(x, M.AFIRMACION)
        if x is w:
            corregir(w, "editar", [hecho["id"]], {"cambios": {"predicate_original": "vigila"}})
        publicar(x, fuente(ana, "otro", "partida", "custodia"))
    assert [(p, len(citas)) for _, p, citas in lo_que_leen(w, bruno)["juega"]] == [("vigila", 2)]
    assert sorted(json.loads(a["contenido"])["predicate_original"] for a in nodos(w, M.APOYO, afirmacion_id=hecho["id"])) == ["custodia", "vigila"]
    corregir(w, "deshacer", [hecho["id"]], undo_of=derive_id("cor", V, "editar", "1"))
    assert como_queda(w, bruno) == como_queda(control, bruno)


def test_un_hecho_editado_no_se_lleva_a_otra_partida_las_palabras_de_lo_que_se_queda():
    w = _escritor_en_memoria()
    ana, _ = base_partida(w)
    publicar(w, fuente(ana, "se queda", "partida", "guarda"))
    publicar(w, se_va := fuente(ana, "se va", "partida", "vigila"))
    hecho, = nodos(w, M.AFIRMACION)
    corregir(w, "editar", [hecho["id"]], {"cambios": {"polarity": "negativa"}})
    mover(w, se_va, P2)
    alli, = nodos(w, M.AFIRMACION, ambito_id=P2.ambito_id)
    assert alli["polaridad"] == "negativa" and json.loads(alli["contenido"])["predicate_original"] == "vigila"
    assert [json.loads(a["contenido"])["predicate_original"] for a in nodos(w, M.APOYO, afirmacion_id=alli["id"])] == ["vigila"]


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
