"""Un hecho se ve por la fuente que lo dice, y con sus palabras: ni el orden en que llegaron ni lo que diga otra que no se ve lo cambian."""
from __future__ import annotations

import json
import random
from itertools import permutations

import pytest

from escritor_fabrica import P1, P2, V, Lote, elemento, ent, revelacion
from s9k_contrato.comun import NivelVisibilidad
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Destinatario
from s9k_contrato.web import Permiso, decidir_visibilidad
from s9k_integracion.escritor import fundidas, modelo as M, niveles, revelaciones
from s9k_integracion.escritor.alcance import A_ALGUIEN, DE_FORMA_DIRECTA
from s9k_integracion.escritor.contexto import CIERRE_COPIADO, SIN_VERLO
from s9k_integracion.escritor.lectura import (
    afirmacion_para,
    avisos_para,
    contradicciones_para,
    estado_de,
    nombres_para,
    participantes_para,
    texto_para,
    ver_afirmacion,
)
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
    """De cada lector y cada hecho que ve: qué se guarda, con qué palabras y con qué citas. Uno que es parte de otro, solo si no ve ese; y si lo
    ve, con las citas del suyo. Menos las de fuentes que, siendo uno, quedan cerradas por dos niveles que no se comparan: en el suyo los ve por
    separado (el que le puso alguien y el de la cita), y juntos solo los ve quien clasifica. Así se lee de menos, nunca de más. Eso, solo a quien
    ve cada uno de esos niveles: a quien le falte alguno, no le podía llegar por el suyo."""
    def mirar(b, ctx):
        def llega(r, n):
            estado = estado_de(b, {**r, "nivel": n, "niveles_origen": [n]}).model_copy(update={"concesiones": []})      # por sí mismo
            return decidir_visibilidad(estado, ctx).visible
        res = []
        for r in b.listar(M.AFIRMACION):
            if (d := ver_afirmacion(b, r["id"], ctx)).visible and (entero := afirmacion_para(b, r["id"], ctx)) != r["id"]:
                suyo = b.nodo(M.AFIRMACION, entero)
                juntos = {i for a in niveles.apoyos_de(niveles.de_lectura(b), suyo) if a.nivel == NivelVisibilidad.pendiente_clasificacion
                          and all(llega(suyo, n) for n in a.origenes) for i in a.citas}
                assert set(d.evidencias_visibles) - juntos <= set(ver_afirmacion(b, entero, ctx).evidencias_visibles), r["id"]
            elif d.visible:
                if (texto := texto_para(b, r["id"], ctx)) is None:         # no consta con qué palabras se puede decir
                    res.append((r["predicado_codigo"], None, []))
                    continue
                c = json.loads(texto)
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


# ----------------------------------------------------------------- con qué palabras se dice lo revelado
def revela(w, hecho, bruno):
    rev = revelacion(P1, [elemento("afirmacion", hecho)], Destinatario(tipo="personaje", id=bruno), 3, concedida_por="p")
    r = w.apply_correction(orden("revelar", [hecho], {"revelacion": rev.model_dump(mode="json")}))
    assert r.state == "publicado", r.rejected


def lee(w, hecho, bruno):
    """(¿lo ve?, con qué palabras) quien juega."""
    def mirar(b):
        ctx = jugador(b, P1, bruno, 99)
        texto = texto_para(b, hecho, ctx)
        return ver_afirmacion(b, hecho, ctx).visible, json.loads(texto)["predicate_original"] if texto else None
    return leer(w, mirar)


def dicho_por_dos(w):
    """«uno» y «dos» dicen lo mismo de Ana; cada cual, según el motor, más o menos en secreto. Y se le revela a Bruno."""
    ana, bruno = base_partida(w)
    uno = fuente(ana, "uno", "partida", "guarda", MOTOR)
    publicar(w, uno)
    publicar(w, fuente(ana, "dos", "partida", "esconde del rey", SECRETO))
    hecho, = nodos(w, M.AFIRMACION)
    revela(w, hecho["id"], bruno)
    assert lee(w, hecho["id"], bruno) == (True, "guarda")
    return uno, hecho["id"], bruno


@pytest.mark.parametrize("despues", ["mover", "denegado", "secreto"])
def test_lo_revelado_se_sigue_diciendo_con_las_palabras_con_que_se_revelo(despues):
    """Se reveló lo que decía «uno». Que «uno» se vaya o se cierre (también hasta donde está «dos») no hace que se lea «dos»."""
    w = _escritor_en_memoria()
    uno, hecho, bruno = dicho_por_dos(w)
    if despues == "mover":
        mover(w, uno, P2)
    else:
        corregir(w, "cambiar_visibilidad", [uno.doc], {"nivel": despues})
    assert lee(w, hecho, bruno) == (True, "guarda")
    # Lo que alguien cambia del hecho vale también para lo revelado; sus palabras siguen siendo las que se contaron.
    corregir(w, "editar", [hecho], {"cambios": {"polarity": "negativa"}})
    dice = json.loads(leer(w, lambda b: texto_para(b, hecho, jugador(b, P1, bruno, 99))))
    assert (dice["polarity"], dice["predicate_original"]) == ("negativa", "guarda")


def test_lo_revelado_siendo_una_no_se_dice_al_separarlas_con_las_palabras_de_la_otra():
    w = _escritor_en_memoria()
    bruno = tres(w)
    publicar(w, fuente(DORA, "dos", "partida", "esconde del rey", SECRETO, nombre="Dora"))
    publicar(w, fuente(EVA, "uno", "partida", "guarda", MOTOR, nombre="Eva"))
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    hecho, = nodos(w, M.AFIRMACION, estado="vigente")
    revela(w, hecho["id"], bruno)
    assert lee(w, hecho["id"], bruno) == (True, "guarda")
    corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"))
    assert "esconde" in nodo(w, M.AFIRMACION, hecho["id"])["contenido"] and lee(w, hecho["id"], bruno) == (True, "guarda")


def test_si_no_consta_con_que_palabras_se_revelo_no_se_dice_ninguna(monkeypatch):
    """Mientras alcance la fuente que se le abrió, las de ella; después, ninguna: hay que volver a revelarlo."""
    monkeypatch.setattr(revelaciones, "al_revelar", lambda *_: None)
    w = _escritor_en_memoria()
    uno, hecho, bruno = dicho_por_dos(w)
    corregir(w, "cambiar_visibilidad", [uno.doc], {"nivel": "denegado"})
    assert lee(w, hecho, bruno) == (True, None)


def test_a_quien_se_le_revelo_sin_ver_la_cita_no_nota_que_alguien_cambia_las_palabras_de_esa_fuente():
    w = _escritor_en_memoria()
    ana, bruno = base_partida(w)
    publicar(w, fuente(ana, "uno", "director", "guarda"))
    hecho, = nodos(w, M.AFIRMACION)
    revela(w, hecho["id"], bruno)
    corregir(w, "editar", [hecho["id"]], {"cambios": {"predicate_original": "vigila"}})
    dirige, = quien_dirige_sin_secretos(w)
    assert json.loads(leer(w, lambda b: texto_para(b, hecho["id"], dirige)))["predicate_original"] == "vigila"
    assert lee(w, hecho["id"], bruno) == (True, "guarda")
    corregir(w, "cambiar_visibilidad", [hecho["id"]], {"nivel": "denegado"})
    assert not lee(w, hecho["id"], bruno)[0]                 # cerrar el hecho manda sobre lo revelado


def test_quien_ya_no_ve_ninguna_fuente_de_un_hecho_no_lo_edita():
    """Se le sigue diciendo con las palabras con que se le reveló, pero no hay fuente que vea a la que atribuirle un cambio."""
    w = _escritor_en_memoria()
    uno, hecho, bruno = dicho_por_dos(w)
    corregir(w, "cambiar_visibilidad", [uno.doc], {"nivel": "denegado"})
    juega = leer(w, lambda b: [jugador(b, P1, bruno, 99)])
    r = w.apply_correction(orden("editar", [hecho], {"cambios": {"polarity": "negativa"}}), lectores=juega)
    assert r.state == "rechazado" and "esconde" not in str(r.rejected) and nodo(w, M.AFIRMACION, hecho)["polaridad"] == "afirmativa"
    e, = [e for e in w.alcance_de(orden("retractar", [hecho]), lectores=juega).elementos if e.id == hecho]
    assert {json.loads(x["contenido"])["predicate_original"] for x in (e.antes, e.despues)} == {"guarda"}


# ----------------------------------------------------------------- papeles y contradicciones: lo que una fuente dice al afirmar otra cosa
def avisos_de_copia(w):
    """De qué pieza, y por qué orden."""
    return leer(w, lambda b: [(a["registro_id"], a.get("correccion_id")) for a in avisos_para(b, clasificador(b)) if a["clase"] == CIERRE_COPIADO])


@pytest.mark.parametrize("llega", ["antes de cerrarlo", "después", "separadas ya"])
@pytest.mark.parametrize("op, payload", [("cambiar_visibilidad", {"nivel": "secreto"}), ("retractar", {})])
def test_lo_que_alguien_cierra_de_un_hecho_vale_para_los_que_eran_uno_con_el(op, payload, llega):
    """Mientras Dora y Eva son una, que guarda la llave es un solo hecho. Al separarlas, el de Eva sigue como se dejó, con aviso, lo dijera ya
    su fuente o lo diga después; y deshacer esa orden lo quita de los dos."""
    w = _escritor_en_memoria()
    bruno, de_eva = tres(w), fuente(EVA, "dos", "partida", "guarda", nombre="Eva")
    publicar(w, fuente(DORA, "uno", "partida", "guarda", nombre="Dora"))
    if llega == "antes de cerrarlo":
        publicar(w, de_eva)
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    hecho, = nodos(w, M.AFIRMACION, estado="vigente")
    corregir(w, op, [hecho["id"]], payload)
    if llega == "después":
        assert w.publish(*de_eva.lote()).state != "rechazado"
    corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"), n="separa")
    assert w.publish(*de_eva.lote()).state != "rechazado"
    suyo, = nodos(w, M.AFIRMACION, sujeto_id=EVA)
    assert lo_que_leen(w, bruno)["juega"] == [] and avisos_de_copia(w) == [(suyo["id"], derive_id("cor", V, op, "1"))]
    corregir(w, "deshacer", [hecho["id"]], undo_of=derive_id("cor", V, op, "1"), n="abre")
    assert lo_que_leen(w, bruno)["juega"] == [("la llave", "guarda", [f"{quien} guarda la llave, dice {doc}"])
                                              for quien, doc in (("Dora", "uno"), ("Eva", "dos"))]
    assert avisos_de_copia(w) == []


def test_lo_que_un_hecho_tiene_cerrado_por_otro_no_se_abre_porque_ese_se_traslade():
    w = _escritor_en_memoria()
    bruno, uno = tres(w), fuente(DORA, "uno", "partida", "guarda", nombre="Dora")
    publicar(w, uno)
    publicar(w, fuente(EVA, "dos", "partida", "guarda", nombre="Eva"))
    for n in ("1", "2"):
        corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True}, n=n)
        if n == "1":
            hecho, = nodos(w, M.AFIRMACION, estado="vigente")
            corregir(w, "cambiar_visibilidad", [hecho["id"]], {"nivel": "secreto"})
        corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", n), n=f"separa{n}")
        if n == "1":
            mover(w, uno, P2)
    assert [r["nivel"] for r in nodos(w, M.AFIRMACION, sujeto_id=EVA)] == ["secreto"] and lo_que_leen(w, bruno)["juega"] == []


def test_lo_cerrado_antes_de_fundir_no_lo_abre_deshacer_lo_que_se_cerro_despues():
    """Lo que Eva dice mientras son una entra en un hecho que ya estaba cerrado: al separarlas sigue así, aunque lo de después se deshaga."""
    w = _escritor_en_memoria()
    bruno = tres(w)
    publicar(w, fuente(DORA, "uno", "partida", "guarda", nombre="Dora"))
    hecho, = nodos(w, M.AFIRMACION, estado="vigente")
    corregir(w, "cambiar_visibilidad", [hecho["id"]], {"nivel": "director"}, n="antes")
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    publicar(w, fuente(EVA, "dos", "partida", "guarda", nombre="Eva"))
    corregir(w, "cambiar_visibilidad", [hecho["id"]], {"nivel": "secreto"}, n="después")
    corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"), n="separa")
    corregir(w, "deshacer", [hecho["id"]], undo_of=derive_id("cor", V, "cambiar_visibilidad", "después"), n="abre")
    assert {r["nivel"] for r in nodos(w, M.AFIRMACION, estado="vigente")} == {"director"} and lo_que_leen(w, bruno)["juega"] == []


@pytest.mark.parametrize("op, payload", [("cambiar_visibilidad", {"nivel": "secreto"}), ("retractar", {})])
def test_deshacer_el_cierre_de_un_hecho_lo_quita_tambien_si_vuelven_a_ser_uno(op, payload):
    w = _escritor_en_memoria()
    bruno = tres(w)
    citas = ["Dora guarda la llave, dice uno", "Eva guarda la llave, dice dos"]
    for ella, doc, nombre in ((DORA, "uno", "Dora"), (EVA, "dos", "Eva")):
        publicar(w, fuente(ella, doc, "partida", "guarda", nombre=nombre))
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    hecho, = nodos(w, M.AFIRMACION, estado="vigente")
    corregir(w, op, [hecho["id"]], payload)
    corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"), n="separa")
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True}, n="2")
    assert lo_que_leen(w, bruno)["juega"] == []
    corregir(w, "deshacer", [hecho["id"]], undo_of=derive_id("cor", V, op, "1"), n="abre")
    assert lo_que_leen(w, bruno)["juega"] == [("la llave", "guarda", citas)]
    corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "2"), n="separa2")
    assert lo_que_leen(w, bruno)["juega"] == [("la llave", "guarda", [x]) for x in citas]


@pytest.mark.parametrize("op, payload", [("cambiar_visibilidad", {"nivel": "denegado"}), ("retractar", {})])
def test_lo_que_se_retira_o_se_deniega_de_un_hecho_no_se_lee_por_los_que_son_parte_de_el(op, payload):
    """El de Eva, que es parte del que se retira, se le había revelado a Bruno, y otra fuente lo dijo siendo ya uno."""
    w = _escritor_en_memoria()
    bruno = tres(w)
    publicar(w, fuente(DORA, "uno", "partida", "guarda", nombre="Dora"))
    publicar(w, fuente(EVA, "dos", "partida", "guarda", nombre="Eva"))
    suyo, = nodos(w, M.AFIRMACION, sujeto_id=EVA)
    revela(w, suyo["id"], bruno)
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    publicar(w, fuente(EVA, "tres", "partida", "guarda", nombre="Eva"))
    hecho, = nodos(w, M.AFIRMACION, estado="vigente")
    assert hecho["id"] != suyo["id"]
    corregir(w, op, [hecho["id"]], payload)
    assert not any(lo_que_leen(w, bruno).values())
    assert leer(w, lambda b: afirmacion_para(b, suyo["id"], jugador(b, P1, bruno, 99))) is None


def test_cerrar_un_hecho_avisa_del_que_se_quedo_aparte_aunque_quien_lo_ordena_lo_vea():
    """Quien fundió no veía el de Eva; quien cierra el de Dora ve los dos, y vale para los dos. Los demás que leían el de Eva no saben por qué."""
    w = _escritor_en_memoria()
    tres(w)
    publicar(w, fuente(DORA, "uno", "futuro", "guarda", nombre="Dora"))
    publicar(w, fuente(EVA, "dos", "secreto", "guarda", nombre="Eva"))
    (suyo,), (hecho,) = (nodos(w, M.AFIRMACION, sujeto_id=quien) for quien in (EVA, DORA))
    todo = quien_dirige_sin_secretos(w, Permiso.dirigir, Permiso.clasificar, Permiso.ver_secreto, Permiso.ver_futuro)
    r = w.apply_correction(orden("fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True}),
                           lectores=quien_dirige_sin_secretos(w, *LECTORES["futuro"]))
    assert r.state == "publicado" and nodo(w, M.AFIRMACION, suyo["id"])["union_aparte"]
    cierra = orden("cambiar_visibilidad", [hecho["id"]], {"nivel": "secreto"})
    assert w.apply_correction(cierra, lectores=todo).state == "publicado"
    assert [(a["afectados"], a["junto_a"]) for a in nodos(w, M.AVISO, estado="pendiente")
            if a["clase"] == SIN_VERLO and a["correccion_id"] == cierra.correction_id] == [
        ([f"{M.AFIRMACION} {suyo['id']}"], f"{hecho['id']} futuro")]


@pytest.mark.parametrize("op, payload, le_pasa, cambio", [("cambiar_visibilidad", {"nivel": "secreto"}, "cierra", "cierra"),
                                                          ("retractar", {}, "retira", "desaparece")])
def test_el_alcance_dice_que_vale_tambien_para_la_otra_que_es_una_con_la_que_se_nombra_si_se_ve(op, payload, le_pasa, cambio):
    w = _escritor_en_memoria()
    tres(w)
    l = Lote("aparte", ambito=P1, nivel="secreto", doc="aparte")
    zoe = l.entidad("Zoe", l.frase("Zoe calla"))
    publicar(w, l)
    corregir(w, "fusionar", [EVA, zoe], {"superviviente": DORA, "revela_identidad": True})
    for quien, suyas in (("dirige", {EVA}), ("secretos", {EVA, zoe})):
        lectores = quien_dirige_sin_secretos(w, *LECTORES[quien])
        a = w.alcance_de(orden(op, [DORA], payload), lectores=lectores)
        assert a.codigo is None and a.vale_tambien == {f"{M.ENTIDAD} {i}": le_pasa for i in suyas}
        assert a.al_separarse == {f"{M.ENTIDAD} {i}": "vale" for i in suyas}
        dicen = {e.id: e.cambio for e in a.elementos if e.etiqueta == M.ENTIDAD}
        assert dicen[EVA] == cambio and (zoe in dicen) == (quien == "secretos" and op == "retractar")      # ya era secreta
    cierra = orden(op, [DORA], payload)
    r = w.apply_correction(cierra, lectores=quien_dirige_sin_secretos(w, *LECTORES["dirige"]))
    assert (r.state, r.vale_tambien) == ("publicado", {f"{M.ENTIDAD} {EVA}": le_pasa})


@pytest.mark.parametrize("separadas", [False, True])
def test_al_reabrir_una_se_dice_si_se_quita_de_la_otra_o_si_sigue_cerrada(separadas):
    w = _escritor_en_memoria()
    tres(w)
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    abre = orden("cambiar_visibilidad", [DORA], {"nivel": "partida"}, n="abre")
    assert w.alcance_de(abre).vale_tambien == {}
    corregir(w, "cambiar_visibilidad", [DORA], {"nivel": "secreto"})
    if separadas:
        corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"), n="separa")
    r = w.apply_correction(abre)
    assert (r.state, r.vale_tambien) == ("publicado", {f"{M.ENTIDAD} {EVA}": "sigue_cerrada" if separadas else "deja_de_cerrar"})
    if not separadas:
        corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"), n="separa")
    assert (nodo(w, M.ENTIDAD, DORA)["nivel"], nodo(w, M.ENTIDAD, EVA)["nivel"]) == ("partida", "secreto" if separadas else "partida")


@pytest.mark.parametrize("queda", [DORA, EVA])
def test_si_vuelven_a_ser_una_no_hay_cierre_copiado_que_decidir_hasta_que_se_separen(queda):
    w = _escritor_en_memoria()
    tres(w)
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    corregir(w, "cambiar_visibilidad", [DORA], {"nivel": "secreto"}, n="cierra")
    corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"), n="separa")
    suyo = [(EVA, derive_id("cor", V, "cambiar_visibilidad", "cierra"))]
    assert avisos_de_copia(w) == suyo
    otra = EVA if queda == DORA else DORA
    for n in ("2", "3"):
        corregir(w, "fusionar", [otra], {"superviviente": queda, "revela_identidad": True}, n=n)
        assert avisos_de_copia(w) == []
        if n == "3":                                         # la orden que la cerró se deshace entretanto
            corregir(w, "deshacer", [DORA], undo_of=derive_id("cor", V, "cambiar_visibilidad", "cierra"), n="abre")
        corregir(w, "deshacer", [otra], undo_of=derive_id("cor", V, "fusionar", n), n=f"separa{n}")
        assert [a["registro_id"] for a in nodos(w, M.AVISO, estado="pendiente") if a["clase"] == CIERRE_COPIADO] == ([EVA] if n == "2" else [])


@pytest.mark.parametrize("lo_ve", [False, True])            # quien lo retira
def test_el_hecho_que_se_quedo_aparte_solo_se_retira_si_quien_lo_ordena_lo_ve_y_si_no_se_avisa(lo_ve):
    """Quien fundió no veía el de Eva, y quien retira el de Dora tampoco: sigue leyéndose, y se le dice a quien ve los dos."""
    w = _escritor_en_memoria()
    bruno = tres(w)
    publicar(w, fuente(DORA, "uno", "futuro", "guarda", nombre="Dora"))
    publicar(w, fuente(EVA, "dos", "secreto", "guarda", nombre="Eva"))
    (suyo,), (hecho,) = (nodos(w, M.AFIRMACION, sujeto_id=quien) for quien in (EVA, DORA))
    sin_verlo = quien_dirige_sin_secretos(w, *LECTORES["futuro"])
    todo = quien_dirige_sin_secretos(w, Permiso.dirigir, Permiso.clasificar, Permiso.ver_secreto, Permiso.ver_futuro)
    r = w.apply_correction(orden("fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True}), lectores=sin_verlo)
    assert r.state == "publicado" and nodo(w, M.AFIRMACION, suyo["id"])["union_aparte"]
    retira, lectores = orden("retractar", [hecho["id"]]), todo if lo_ve else sin_verlo
    cambios = {e.id: e.cambio for e in w.alcance_de(retira, lectores=lectores).elementos if e.etiqueta == M.AFIRMACION}
    assert cambios == {hecho["id"]: "desaparece", **({suyo["id"]: "desaparece"} if lo_ve else {})}
    assert w.apply_correction(retira, lectores=lectores).state == "publicado"
    cambios = {e.id: e.cambio for e in w.alcance_de_deshacer(V, retira.correction_id, lectores=lectores).elementos if e.etiqueta == M.AFIRMACION}
    assert cambios == {hecho["id"]: "aparece", **({suyo["id"]: "aparece"} if lo_ve else {})}
    assert [x[2] for x in lo_que_leen(w, bruno)["secretos"]] == ([] if lo_ve else [["Eva guarda la llave, dice dos"]])

    def avisan(ctx):
        return leer(w, lambda b: [a["afectados"] for a in avisos_para(b, ctx or clasificador(b))
                                  if a["clase"] == SIN_VERLO and a["correccion_id"] == derive_id("cor", V, "retractar", "1")])
    assert (avisan(todo[0]), avisan(None), avisan(sin_verlo[0])) == ([] if lo_ve else [[f"{M.AFIRMACION} {suyo['id']}"]], [], [])
    cita, = nodos(w, M.EVIDENCIA, cita="Dora guarda la llave, dice uno")
    corregir(w, "cambiar_visibilidad", [cita["id"]], {"nivel": "denegado"})
    assert avisan(todo[0]) == []                             # ya no ve ninguna cita del que se retiró: tampoco de cuál era


def test_al_deshacer_la_retirada_consta_tambien_el_que_cuelga_del_que_se_quedo_aparte():
    """El de Gil era ya parte del de Eva cuando alguien, sin ver ninguno de los dos, unió el de Eva al de Dora."""
    w = _escritor_en_memoria()
    tres(w)
    publicar(w, fuente(DORA, "uno", "futuro", "guarda", nombre="Dora"))
    publicar(w, fuente(EVA, "dos", "secreto", "guarda", nombre="Eva"))
    publicar(w, fuente(GIL, "tres", "secreto", "guarda", nombre="Gil"))
    suyos = {r["sujeto_id"]: r["id"] for r in nodos(w, M.AFIRMACION)}
    corregir(w, "fusionar", [GIL], {"superviviente": EVA, "revela_identidad": True}, n="gil")
    funde = orden("fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    assert w.apply_correction(funde, lectores=quien_dirige_sin_secretos(w, *LECTORES["futuro"])).state == "publicado"
    assert [bool(nodo(w, M.AFIRMACION, suyos[i]).get("union_aparte")) for i in (EVA, GIL)] == [True, False]
    todo = quien_dirige_sin_secretos(w, Permiso.dirigir, Permiso.clasificar, Permiso.ver_secreto, Permiso.ver_futuro)
    retira = orden("retractar", [suyos[DORA]])

    def cambian(alcance):
        return {e.id: e.cambio for e in alcance.elementos if e.etiqueta == M.AFIRMACION}
    assert cambian(w.alcance_de(retira, lectores=todo)) == dict.fromkeys(suyos.values(), "desaparece")
    assert w.apply_correction(retira, lectores=todo).state == "publicado"
    assert cambian(w.alcance_de_deshacer(V, retira.correction_id, lectores=todo)) == dict.fromkeys(suyos.values(), "aparece")


@pytest.mark.parametrize("tope", [fundidas.TOPE, 1])         # 1: demasiadas maneras de decirlo; se cierra lo que se diga así de cualquiera
def test_lo_que_alguien_cierra_despues_de_editarlo_vale_tambien_dicho_como_antes(monkeypatch, tope):
    """El de Eva llega cuando ya están separadas, y su fuente lo dice como se decía antes de la edición."""
    monkeypatch.setattr(fundidas, "TOPE", tope)
    w = _escritor_en_memoria()
    bruno = tres(w)
    publicar(w, fuente(DORA, "uno", "partida", "guarda", nombre="Dora"))
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    hecho, = nodos(w, M.AFIRMACION, estado="vigente")
    corregir(w, "editar", [hecho["id"]], {"cambios": {"predicate": {"code": "vigila", "label_es": "vigila"}}})
    corregir(w, "cambiar_visibilidad", [hecho["id"]], {"nivel": "secreto"})
    corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"), n="separa")
    publicar(w, fuente(EVA, "dos", "partida", "guarda", nombre="Eva"))
    suyo, = nodos(w, M.AFIRMACION, sujeto_id=EVA)
    assert lo_que_leen(w, bruno)["juega"] == []
    assert avisos_de_copia(w) == [(suyo["id"], derive_id("cor", V, "cambiar_visibilidad", "1"))]
    corregir(w, "deshacer", [hecho["id"]], undo_of=derive_id("cor", V, "cambiar_visibilidad", "1"), n="abre")
    assert sorted(citas for *_, citas in lo_que_leen(w, bruno)["juega"]) == [["Dora guarda la llave, dice uno"], ["Eva guarda la llave, dice dos"]]


def test_lo_que_se_rebaja_siendo_uno_queda_rebajado_en_los_dos():
    """Estaba en secreto antes de fundir. Siendo uno, alguien lo deja en la dirección: al separarlos también lo está el otro, con su aviso; y
    si se deshace esa orden, los dos vuelven al secreto."""
    w = _escritor_en_memoria()
    bruno = tres(w)
    publicar(w, fuente(DORA, "uno", "partida", "guarda", nombre="Dora"))
    hecho, = nodos(w, M.AFIRMACION, estado="vigente")
    corregir(w, "cambiar_visibilidad", [hecho["id"]], {"nivel": "secreto"}, n="antes")
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    publicar(w, fuente(EVA, "dos", "partida", "guarda", nombre="Eva"))
    corregir(w, "cambiar_visibilidad", [hecho["id"]], {"nivel": "director"}, n="baja")
    corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"), n="separa")
    suyo, = nodos(w, M.AFIRMACION, sujeto_id=EVA)
    leen = lo_que_leen(w, bruno)
    assert leen["juega"] == [] and [citas for *_, citas in leen["dirige"]] == [["Dora guarda la llave, dice uno"], ["Eva guarda la llave, dice dos"]]
    assert avisos_de_copia(w) == [(suyo["id"], derive_id("cor", V, "cambiar_visibilidad", "baja"))]
    corregir(w, "deshacer", [hecho["id"]], undo_of=derive_id("cor", V, "cambiar_visibilidad", "baja"), n="vuelve")
    assert [r["nivel"] for r in nodos(w, M.AFIRMACION, estado="vigente")] == ["secreto", "secreto"] and lo_que_leen(w, bruno)["dirige"] == []


def fundidos(w, nivel=None):
    """Lo mismo, de Dora y de Eva, cada uno puesto antes por alguien en ese nivel, y fundidas ya las dos. El hecho que queda."""
    for ella, doc, nombre in ((DORA, "uno", "Dora"), (EVA, "dos", "Eva")):
        publicar(w, fuente(ella, doc, "partida", "guarda", nombre=nombre))
    for r in nodos(w, M.AFIRMACION) if nivel else []:
        corregir(w, "cambiar_visibilidad", [r["id"]], {"nivel": nivel}, n=r["sujeto_id"])
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    return nodos(w, M.AFIRMACION, estado="vigente")[0]["id"]


def del_grupo(w, nombre, doc, *, guarda=True, nivel="grupo"):
    l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
    ella = l.entidad(nombre, e := l.frase(f"{nombre} guarda la llave, dice {doc}" if guarda else f"{nombre} calla"))
    if guarda:
        l.afirma(ella, "guarda", "la llave", e)
    assert w.publish(*l.lote()).state != "rechazado"
    return l


@pytest.mark.parametrize("llega", ["ya estaba", "después"])
@pytest.mark.parametrize("que", ["el hecho", "la entidad"])
def test_cerrar_lo_que_ya_cerraba_su_documento_vale_para_la_otra(que, llega):
    """Las dos, del grupo, y fundidas. Alguien cierra el documento de una a «secreto», que con «grupo» no se compara, y luego a ella por su nombre."""
    w, zoe, uma = _escritor_en_memoria(), ent("Zoe"), ent("Uma")
    tres(w)
    uno = del_grupo(w, "Zoe", "uno")
    del_grupo(w, "Uma", "calla", guarda=False)
    if llega == "ya estaba":
        del_grupo(w, "Uma", "dos")
    corregir(w, "fusionar", [uma], {"superviviente": zoe, "revela_identidad": True})
    hecho, = nodos(w, M.AFIRMACION, estado="vigente")
    corregir(w, "cambiar_visibilidad", [uno.doc], {"nivel": "secreto"}, n="el documento")
    corregir(w, "cambiar_visibilidad", [zoe if que == "la entidad" else hecho["id"]], {"nivel": "secreto"}, n="por su nombre")
    if llega == "después":
        del_grupo(w, "Uma", "dos")
    corregir(w, "deshacer", [uma], undo_of=derive_id("cor", V, "fusionar", "1"), n="separa")
    otra = nodo(w, M.ENTIDAD, uma) if que == "la entidad" else nodos(w, M.AFIRMACION, sujeto_id=uma)[0]
    assert otra["nivel"] in ("secreto", "pendiente_clasificacion")


@pytest.mark.parametrize("ordenes, consta", [(["partida", "grupo"], True), (["grupo"], True), (["partida"], False)])
@pytest.mark.parametrize("cerrada", [False, True])
@pytest.mark.parametrize("que", ["el hecho", "la entidad"])
def test_abrir_o_devolver_lo_que_cerro_su_documento_no_toca_a_la_otra(que, cerrada, ordenes, consta):
    """Ni la cierra ni, si alguien las había cerrado por su nombre, la rebaja. `consta`: si se guardó lo que decía la fuente de esas citas. Si nadie
    las había cerrado, lo de Uma se dice después de la orden: con su fuente ya, seguiría en «grupo», y ordenarlo sería confirmarlo."""
    w, zoe, uma = _escritor_en_memoria(), ent("Zoe"), ent("Uma")
    tres(w)
    uno = del_grupo(w, "Zoe", "uno")
    del_grupo(w, "Uma", "dos" if cerrada else "calla", guarda=cerrada)

    def otra():
        r = nodo(w, M.ENTIDAD, uma) if que == "la entidad" else nodos(w, M.AFIRMACION, sujeto_id=uma)[0]
        return {k: r.get(k) for k in ("nivel", "nivel_humano", "estado", "copia_de")}
    for x in (zoe, uma) if cerrada else ():                  # las dos, como en `fundidos`
        corregir(w, "cambiar_visibilidad", [x if que == "la entidad" else nodos(w, M.AFIRMACION, sujeto_id=x)[0]["id"]], {"nivel": "secreto"}, n=x)
    antes = {"nivel": "secreto" if cerrada else "grupo", "nivel_humano": cerrada, "estado": "vigente", "copia_de": None}
    assert not (cerrada or que == "la entidad") or otra() == antes
    corregir(w, "fusionar", [uma], {"superviviente": zoe, "revela_identidad": True})
    corregir(w, "cambiar_visibilidad", [uno.doc], {"nivel": "secreto"}, n="el documento")
    assert {nodo(w, M.EVIDENCIA, i).get("nivel_al_llegar") for i in uno.evs} == {"grupo"}
    if not consta:                                           # como en lo que se cerró antes de que se guardara
        for r in w.almacen.nodos.values():
            r.pop("nivel_al_llegar", None)
    suya = zoe if que == "la entidad" else nodos(w, M.AFIRMACION, estado="vigente")[0]["id"]
    for nivel in ordenes:
        corregir(w, "cambiar_visibilidad", [suya], {"nivel": nivel}, n=nivel)
    if not cerrada:
        del_grupo(w, "Uma", "dos")
    corregir(w, "deshacer", [uma], undo_of=derive_id("cor", V, "fusionar", "1"), n="separa")
    assert otra() == antes and avisos_de_copia(w) == []


def unidas(w, que):
    """Zoe y Uma, cada una con su fuente del grupo, y fundidas ya: la que queda y la que es parte de ella, o sus hechos."""
    zoe, uma = ent("Zoe"), ent("Uma")
    tres(w)
    uno = del_grupo(w, "Zoe", "uno")
    del_grupo(w, "Uma", "dos")
    hechos = {r["id"] for r in nodos(w, M.AFIRMACION)}
    corregir(w, "fusionar", [uma], {"superviviente": zoe, "revela_identidad": True})
    if que == "la entidad":
        return zoe, uma, uno
    queda, = nodos(w, M.AFIRMACION, estado="vigente")
    otro, = hechos - {queda["id"]}
    return queda["id"], otro, uno


def test_confirmar_el_nivel_que_ya_tiene_un_hecho_vale_para_el_otro():
    """Se cerró el documento de Zoe, pero el de Uma lo sigue diciendo al grupo: ordenar «grupo» no devuelve nada, confirma lo que hay."""
    w = _escritor_en_memoria()
    hecho, _, uno = unidas(w, "el hecho")
    corregir(w, "cambiar_visibilidad", [uno.doc], {"nivel": "secreto"}, n="el documento")
    assert nodo(w, M.AFIRMACION, hecho)["nivel"] == "grupo"
    corregir(w, "cambiar_visibilidad", [hecho], {"nivel": "grupo"}, n="confirma")
    corregir(w, "deshacer", [ent("Uma")], undo_of=derive_id("cor", V, "fusionar", "1"), n="separa")
    suyo, = nodos(w, M.AFIRMACION, sujeto_id=ent("Uma"))
    assert (suyo["nivel"], suyo["nivel_humano"], suyo["copia_de"]) == ("grupo", True, [hecho])
    assert avisos_de_copia(w) == [(suyo["id"], derive_id("cor", V, "cambiar_visibilidad", "confirma"))]


@pytest.mark.parametrize("que", ["el hecho", "la entidad"])
def test_el_alcance_dice_si_lo_que_se_ordena_de_una_vale_para_la_otra_cuando_se_separen(que):
    w, etiqueta = _escritor_en_memoria(), M.ENTIDAD if que == "la entidad" else M.AFIRMACION
    una, otra, _ = unidas(w, que)
    dirige = quien_dirige_sin_secretos(w, *LECTORES["secretos"])

    def dicen(op, **payload):
        return [w.alcance_de(orden(op, [una], payload, n="mira"), lectores=quien).al_separarse for quien in (None, dirige)]
    vale, no_vale = ([{f"{etiqueta} {otra}": x}] * 2 for x in ("vale", "no_vale"))
    assert dicen("cambiar_visibilidad", nivel="partida") == no_vale                   # abrir
    assert dicen("cambiar_visibilidad", nivel="grupo") == vale                        # repetir el que tiene
    assert dicen("retractar") == vale
    r = w.apply_correction(orden("cambiar_visibilidad", [una], {"nivel": "secreto"}, n="cierra"), lectores=dirige)
    assert (r.state, [r.al_separarse]) == ("publicado", vale[:1])
    assert dicen("cambiar_visibilidad", nivel="grupo") == no_vale                     # devolver al de su fuente
    assert dicen("cambiar_visibilidad", nivel="secreto") == vale


def test_lo_que_el_alcance_dice_de_la_otra_no_depende_de_una_fuente_que_no_ve_quien_ordena():
    """Gil también guarda la llave, en secreto: para quien no lo ve, ordenar «secreto» es cerrar lo de Dora, y no devolverlo a ninguna fuente."""
    dicen = []
    for con_gil in (False, True):
        w = _escritor_en_memoria()
        tres(w)
        publicar(w, fuente(DORA, "uno", "futuro", "guarda", nombre="Dora"))
        publicar(w, fuente(EVA, "dos", "futuro", "guarda", nombre="Eva"))
        if con_gil:
            publicar(w, fuente(GIL, "tres", "secreto", "guarda", nombre="Gil"))
        corregir(w, "fusionar", [EVA, GIL], {"superviviente": DORA, "revela_identidad": True})
        hecho, = nodos(w, M.AFIRMACION, estado="vigente")
        corregir(w, "cambiar_visibilidad", [hecho["id"]], {"nivel": "futuro"}, n="fija")
        cierra = orden("cambiar_visibilidad", [hecho["id"]], {"nivel": "secreto"}, n="cierra")
        dicen.append((hecho["id"], w.alcance_de(cierra, lectores=quien_dirige_sin_secretos(w, *LECTORES["futuro"])).al_separarse))
    assert dicen[0] == dicen[1] and list(dicen[0][1].values()) == ["vale"]


def separa(w):
    corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"), n="separa")
    return [nodos(w, M.AFIRMACION, sujeto_id=quien)[0]["nivel"] for quien in (DORA, EVA)], nodos(w, M.AFIRMACION, sujeto_id=EVA)[0]["id"]


@pytest.mark.parametrize("ordenes, quedan", [
    (["partida", "director"], ["director", "secreto"]),      # se abrió, que no se extiende; cerrarlo después no abre el otro
    (["director", "director"], ["director", "director"])])   # repetir la orden que lo rebajó no deja de rebajarlo
def test_solo_rebaja_al_otro_la_orden_que_rebajo(ordenes, quedan):
    w = _escritor_en_memoria()
    tres(w)
    hecho = fundidos(w, "secreto")
    for n, nivel in enumerate(ordenes):
        corregir(w, "cambiar_visibilidad", [hecho], {"nivel": nivel}, n=str(n))
    assert separa(w)[0] == quedan


def test_repetir_la_orden_que_rebajo_no_rebaja_lo_que_alguien_decidio_despues_del_otro():
    """Separadas ya, alguien vuelve a poner el de Eva en secreto; y quien las funde otra vez no lo ve, así que el de Dora sigue como estaba."""
    w = _escritor_en_memoria()
    tres(w)
    hecho = fundidos(w, "secreto")
    corregir(w, "cambiar_visibilidad", [hecho], {"nivel": "director"}, n="0")
    niveles, suyo = separa(w)
    assert niveles == ["director", "director"]
    corregir(w, "cambiar_visibilidad", [suyo], {"nivel": "secreto"}, n="suya")
    funde = orden("fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True}, n="2")
    assert w.apply_correction(funde, lectores=quien_dirige_sin_secretos(w)).state == "publicado"
    assert nodo(w, M.AFIRMACION, suyo)["union_aparte"] and nodo(w, M.AFIRMACION, hecho)["nivel"] == "director"
    corregir(w, "cambiar_visibilidad", [hecho], {"nivel": "director"}, n="otra")
    corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "2"), n="otra")
    assert nodo(w, M.AFIRMACION, suyo)["nivel"] == "secreto"


@pytest.mark.parametrize("restriccion", [None, SECRETO])
def test_abrir_un_hecho_con_otro_denegado_dentro_no_abre_lo_que_dice_en_secreto_una_fuente(restriccion):
    """Todo lo que lo sostiene está denegado por el de Eva: si abriera hasta ahí, también se leería lo que «dos» dice en secreto. Qué orden hay
    que deshacer se le dice a quien veía el de Eva."""
    w = _escritor_en_memoria()
    bruno = tres(w)
    publicar(w, fuente(DORA, "uno", "partida", "guarda", nombre="Dora"))
    publicar(w, fuente(DORA, "dos", "partida", "esconde", SECRETO, nombre="Dora"))
    publicar(w, fuente(EVA, "tres", "partida", "guarda", restriccion, nombre="Eva"))
    corregir(w, "cambiar_visibilidad", [nodos(w, M.AFIRMACION, sujeto_id=EVA)[0]["id"]], {"nivel": "denegado"}, n="eva")
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    hecho, = nodos(w, M.AFIRMACION, estado="vigente")
    abre, deniega = orden("cambiar_visibilidad", [hecho["id"]], {"nivel": "partida"}, n="abre"), derive_id("cor", V, "cambiar_visibilidad", "eva")
    assert w.alcance_de(abre, lectores=quien_dirige_sin_secretos(w)).denegado_por == ({} if restriccion else {hecho["id"]: [deniega]})
    r = w.apply_correction(abre)
    assert (r.abiertas_sin_cita, r.denegado_por) == ({hecho["id"]: []}, {hecho["id"]: [deniega]}) and lo_que_leen(w, bruno)["juega"] == []


@pytest.mark.parametrize("op", ["cambiar_visibilidad", "revelar"])
def test_abrir_lo_que_tiene_dos_niveles_que_no_se_comparan_no_abre_lo_que_dice_en_secreto_una_fuente(op):
    """El de Eva está cerrado a la dirección, y es parte del de Dora: lo que oyó el grupo queda sin poder compararse. Quien dirige lo abre, o lo
    revela, sin ver que «dos» lo dice en secreto con una cita a la vista de todos."""
    w = _escritor_en_memoria()
    bruno, dirige = tres(w), quien_dirige_sin_secretos(w)

    def del_grupo(quien, doc, nombre):
        publicar(w, fuente(quien, doc, "grupo", "guarda", nombre=nombre, lote=Lote(doc, ambito=P1, nivel="grupo", doc=doc, sesion=3)))
    del_grupo(DORA, "uno", "Dora")
    publicar(w, fuente(DORA, "dos", "partida", "esconde", SECRETO, nombre="Dora"))
    del_grupo(EVA, "tres", "Eva")
    corregir(w, "cambiar_visibilidad", [nodos(w, M.AFIRMACION, sujeto_id=EVA)[0]["id"]], {"nivel": "director"}, n="eva")
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    hecho, = [r["id"] for r in nodos(w, M.AFIRMACION, estado="vigente")]
    rev = revelacion(P1, [elemento("afirmacion", hecho)], Destinatario(tipo="personaje", id=bruno), 3, concedida_por="p")
    payload = {"revelacion": rev.model_dump(mode="json")} if op == "revelar" else {"nivel": "partida"}
    r = w.apply_correction(orden(op, [hecho], payload), lectores=dirige)
    assert r.state == "publicado", r.rejected
    leen = lo_que_leen(w, bruno)
    assert leen["juega"] == ([("la llave", "guarda", [])] if op == "revelar" else [])
    if op != "revelar":                                      # y sí abre lo que veía: lo lee quien ve lo del grupo y no puede clasificar
        assert [citas for *_, citas in leen["secretos"]] == [[
            "Dora esconde la llave, dice dos", "Dora guarda la llave, dice uno", "Eva guarda la llave, dice tres"]]


@pytest.mark.parametrize("nivel, cierra, a, lee", [("grupo", "director", "partida", "juega"), ("director", None, "grupo", "secretos")])
def test_lo_que_queda_entre_dos_niveles_que_no_se_comparan_se_puede_abrir(nivel, cierra, a, lee):
    """Lo oyó el grupo y se cierra su documento a la dirección; o era de la dirección, y se le da al grupo. El hecho se nombra el primero."""
    w = _escritor_en_memoria()
    bruno, dirige = tres(w), quien_dirige_sin_secretos(w)
    l = Lote("uno", ambito=P1, nivel=nivel, doc="uno", sesion=3 if nivel == "grupo" else None)
    publicar(w, fuente(DORA, "uno", nivel, "guarda", nombre="Dora", lote=l))
    if cierra:
        corregir(w, "cambiar_visibilidad", [l.doc], {"nivel": cierra}, n="cierra")
        assert nodos(w, M.EVIDENCIA, document_id=l.doc)[0]["nivel"] == "pendiente_clasificacion" and lo_que_leen(w, bruno)[lee] == []
    hecho, = nodos(w, M.AFIRMACION)
    r = w.apply_correction(orden("cambiar_visibilidad", [hecho["id"], l.doc, l.frases[0]["id"], *l.evs], {"nivel": a}), lectores=dirige)
    assert (r.state, r.abiertas_sin_cita) == ("publicado", {})
    assert lo_que_leen(w, bruno)[lee] == [("la llave", "guarda", ["Dora guarda la llave, dice uno"])]


def test_abrir_lo_que_estaba_sin_clasificar_abre_esas_citas_y_no_lo_que_llegue_despues():
    w = _escritor_en_memoria()
    bruno = tres(w)
    publicar(w, uno := fuente(DORA, "uno", "pendiente_clasificacion", "guarda", nombre="Dora"))
    hecho, = nodos(w, M.AFIRMACION)
    assert lo_que_leen(w, bruno)["juega"] == []
    r = corregir(w, "cambiar_visibilidad", [uno.doc, uno.frases[0]["id"], *uno.evs, hecho["id"]], {"nivel": "partida"})
    leen = lo_que_leen(w, bruno)["juega"]
    assert r.abiertas_sin_cita == {} and leen == [("la llave", "guarda", ["Dora guarda la llave, dice uno"])]
    publicar(w, dos := fuente(DORA, "dos", "pendiente_clasificacion", "esconde", nombre="Dora"))
    assert lo_que_leen(w, bruno)["juega"] == leen
    # Tampoco si se abre su cita: lo que se dice con ella nadie lo ha abierto.
    corregir(w, "cambiar_visibilidad", [dos.doc, dos.frases[0]["id"], *dos.evs], {"nivel": "partida"}, n="dos")
    assert nodos(w, M.EVIDENCIA, document_id=dos.doc)[0]["nivel"] == "partida" and lo_que_leen(w, bruno)["juega"] == leen
    # Lo que se guarda son citas, y quien ordena puede no ver alguna: no se le dice.
    assert any(i in nodo(w, M.AFIRMACION, hecho["id"])["nivel_abierto"] for i in uno.evs)
    e, = [e for e in w.alcance_de(orden("retractar", [hecho["id"]]), lectores=quien_dirige_sin_secretos(w)).elementos if e.id == hecho["id"]]
    assert [x.get("nivel_abierto") for x in (e.antes, e.despues)] == [None, None]
    # Y la que se abrió por su id, si alguien la cierra después por su nombre, deja de leerse.
    corregir(w, "cambiar_visibilidad", [*uno.evs], {"nivel": "secreto"}, n="tres")
    assert lo_que_leen(w, bruno)["juega"] == []


def test_si_alguien_abre_un_hecho_de_su_nota_y_despues_la_cita_y_su_fragmento_se_lee():
    """El nivel que les pone no se compara con el de la nota, pero abre: junto con lo que ya había abierto, no cierra nada. La cita sola no
    basta: su fragmento sigue siendo de quien la escribió."""
    w = _escritor_en_memoria()
    bruno, nota = tres(w), fuente(DORA, "apunte", "usuario", "guarda", nombre="Dora")
    publicar(w, nota)
    hecho, = nodos(w, M.AFIRMACION)
    corregir(w, "cambiar_visibilidad", [hecho["id"]], {"nivel": "partida"}, n="hecho")
    assert lo_que_leen(w, bruno)["juega"] == []
    corregir(w, "cambiar_visibilidad", [*nota.evs], {"nivel": "partida"}, n="cita")
    assert lo_que_leen(w, bruno)["juega"] == []
    corregir(w, "cambiar_visibilidad", [nota.frases[0]["id"]], {"nivel": "partida"}, n="fragmento")
    assert lo_que_leen(w, bruno)["juega"] == [("la llave", "guarda", ["Dora guarda la llave, dice apunte"])]


@pytest.mark.parametrize("primero", ["la del grupo", "la que está sin clasificar"])
def test_de_lo_que_se_abre_se_guarda_solo_lo_menos_cerrado_de_lo_que_consta(primero):
    """Una fuente la oyó el grupo y se cerró a la dirección; de la otra no consta nivel. Se abren las dos citas, y el hecho por la primera."""
    w = _escritor_en_memoria()
    bruno = tres(w)
    l = Lote("uno", ambito=P1, nivel="grupo", doc="uno", sesion=3)
    lotes = [fuente(DORA, "uno", "grupo", "guarda", nombre="Dora", lote=l), fuente(DORA, "dos", "pendiente_clasificacion", "esconde", nombre="Dora")]
    for x in lotes if primero == "la del grupo" else lotes[::-1]:
        publicar(w, x)
    corregir(w, "cambiar_visibilidad", [l.doc], {"nivel": "director"}, n="cierra")
    hecho, = nodos(w, M.AFIRMACION)
    corregir(w, "cambiar_visibilidad", [hecho["id"], *(i for x in lotes for i in (x.doc, x.frases[0]["id"], *x.evs))], {"nivel": "partida"})
    assert set(nodo(w, M.AFIRMACION, hecho["id"])["nivel_abierto"].split(",")) <= {"director", "grupo"}
    assert lo_que_leen(w, bruno)["juega"] == [("la llave", "guarda", ["Dora guarda la llave, dice uno"])]


def test_al_trasladar_se_dice_que_se_queda_lo_que_se_abrio_estando_sin_clasificar():
    w = _escritor_en_memoria()
    l = Lote("uno", ambito=P1, nivel="pendiente_clasificacion", doc="uno")
    e = l.frase("Zoe guarda la llave")
    l.afirma(l.entidad("Zoe", e), "guarda", "la llave", e)
    publicar(w, l)
    corregir(w, "cambiar_visibilidad", [nodos(w, M.AFIRMACION)[0]["id"]], {"nivel": "partida"})
    inf = mover(w, l, P2, nivel=NivelVisibilidad.director)
    alli, = nodos(w, M.AFIRMACION, estado="vigente")
    assert inf.aperturas_sin_trasladar == [alli["id"]] and alli["nivel"] == "director"


def test_que_orden_denego_un_hecho_se_dice_a_quien_conocia_el_que_abre_y_solo_la_que_manda():
    """El de Dora solo lo dice «dos», en secreto y con una cita a la vista. El de Eva, que hoy es parte de él, se denegó, se abrió y se denegó."""
    w = _escritor_en_memoria()
    tres(w)
    publicar(w, fuente(DORA, "dos", "partida", "esconde", SECRETO, nombre="Dora"))
    publicar(w, fuente(EVA, "tres", "partida", "guarda", nombre="Eva"))
    suyo, = nodos(w, M.AFIRMACION, sujeto_id=EVA)
    for n, nivel in (("una", "denegado"), ("abre", "partida"), ("otra", "denegado")):
        corregir(w, "cambiar_visibilidad", [suyo["id"]], {"nivel": nivel}, n=n)
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    hecho, = nodos(w, M.AFIRMACION, estado="vigente")
    abre = orden("cambiar_visibilidad", [hecho["id"]], {"nivel": "partida"}, n="todo")
    dicen = {quien: w.alcance_de(abre, lectores=quien_dirige_sin_secretos(w, *LECTORES[quien])) for quien in ("dirige", "secretos")}
    assert {quien: (x.codigo, x.denegado_por) for quien, x in dicen.items()} == {
        "dirige": (None, {}), "secretos": (None, {hecho["id"]: [derive_id("cor", V, "cambiar_visibilidad", "otra")]})}


def test_sin_clasificar_y_denegado_no_dicen_hasta_donde_se_abrio():
    """También lo que ya se guardó así: por encima de eso no hay nada, y lo abriría todo."""
    assert not any(niveles.abre(hasta, [suyo]) for hasta in ("pendiente_clasificacion", "denegado") for suyo in ("partida", "secreto"))
    assert niveles.abre("secreto", ["partida", "director"]) and not niveles.abre("director,grupo", ["partida", "secreto"])


def test_varios_niveles_son_un_texto_con_comas_tambien_al_preguntar():
    assert niveles.abre("director", "partida") and niveles.abre("director,grupo", "director,grupo")
    assert not niveles.abre("director", "director,grupo") and not niveles.abre("director", "") and not niveles.abre(None, "partida")


def test_lo_denegado_no_lo_rebaja_lo_que_se_decide_de_otro_y_se_avisa():
    w = _escritor_en_memoria()
    tres(w)
    hecho = fundidos(w, "denegado")
    corregir(w, "cambiar_visibilidad", [hecho], {"nivel": "director"}, n="baja")
    niveles, suyo = separa(w)
    assert niveles == ["director", "denegado"] and avisos_de_copia(w) == [(suyo, derive_id("cor", V, "cambiar_visibilidad", "baja"))]
    corregir(w, "deshacer", [hecho], undo_of=derive_id("cor", V, "cambiar_visibilidad", "baja"), n="vuelve")
    assert nodo(w, M.AFIRMACION, suyo)["nivel"] == "denegado" and avisos_de_copia(w) == []


def test_retirar_un_hecho_que_se_dice_de_demasiadas_maneras_deniega_los_que_podrian_serlo(monkeypatch):
    """Solo se parece en de quién habla y en qué dice de ella: puede ser otro, y no se retira. Lo sabe quien lo veía."""
    monkeypatch.setattr(fundidas, "TOPE", 1)
    w = _escritor_en_memoria()
    bruno = tres(w)
    publicar(w, fuente(DORA, "uno", "partida", "guarda", nombre="Dora"))
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    hecho, = nodos(w, M.AFIRMACION, estado="vigente")
    corregir(w, "retractar", [hecho["id"]])
    corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"), n="separa")
    publicar(w, fuente(EVA, "dos", "partida", "guarda", nombre="Eva", valor="el anillo"))
    suyo, = nodos(w, M.AFIRMACION, sujeto_id=EVA)
    assert (suyo["estado"], suyo["nivel"]) == ("vigente", "denegado") and lo_que_leen(w, bruno)["secretos"] == []
    assert avisos_de_copia(w) == [(suyo["id"], derive_id("cor", V, "retractar", "1"))]
    corregir(w, "deshacer", [hecho["id"]], undo_of=derive_id("cor", V, "retractar", "1"), n="vuelve")
    assert [valor for valor, *_ in lo_que_leen(w, bruno)["juega"]] == ["el anillo", "la llave"] and avisos_de_copia(w) == []


# ----------------------------------------------------------------- quién lo sigue leyendo porque se le reveló
def test_al_cerrar_un_hecho_se_dice_a_quien_se_revelo_el_que_ya_es_parte_de_el():
    w = _escritor_en_memoria()
    bruno = tres(w)
    publicar(w, fuente(DORA, "cero", "partida", "guarda", nombre="Dora"))      # queda el que se dijo primero
    publicar(w, fuente(EVA, "antes", "partida", "guarda", nombre="Eva"))
    suyo, = nodos(w, M.AFIRMACION, sujeto_id=EVA)
    revela(w, suyo["id"], bruno)
    hecho = fundidos(w)
    assert hecho != suyo["id"]
    r = w.apply_correction(orden("cambiar_visibilidad", [hecho], {"nivel": "secreto"}), lectores=quien_dirige_sin_secretos(w))
    assert (r.state, r.siguen_revelados) == ("publicado", {f"{M.AFIRMACION} {hecho}": [bruno]}) and lee(w, suyo["id"], bruno)[0]


def test_se_dice_a_quien_se_revelo_el_que_se_quedo_aparte_solo_a_quien_lo_ve():
    """Quien fundió no veía el de Eva. Cerrar el de Dora no lo cierra: Bruno lo sigue leyendo."""
    w = _escritor_en_memoria()
    bruno, dirige = tres(w), quien_dirige_sin_secretos(w)
    publicar(w, fuente(DORA, "uno", "partida", "guarda", MOTOR, nombre="Dora"))
    publicar(w, fuente(EVA, "dos", "partida", "guarda", SECRETO, nombre="Eva"))
    (suyo,), (hecho,) = ([r["id"] for r in nodos(w, M.AFIRMACION, sujeto_id=quien)] for quien in (EVA, DORA))
    revela(w, suyo, bruno)
    funde = orden("fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    assert w.apply_correction(funde, lectores=dirige).state == "publicado" and nodo(w, M.AFIRMACION, suyo)["union_aparte"]
    cierra = orden("cambiar_visibilidad", [hecho], {"nivel": "secreto"})
    dicen = [w.alcance_de(cierra, lectores=x).siguen_revelados for x in (quien_dirige_sin_secretos(w, *LECTORES["secretos"]), dirige)]
    assert dicen == [{f"{M.AFIRMACION} {hecho}": [bruno]}, {}]


def test_a_quien_se_le_revelo_solo_se_le_dice_a_quien_dirige():
    w = _escritor_en_memoria()
    ana, bruno = base_partida(w)
    publicar(w, fuente(ana, "uno", "partida", "guarda"))
    hecho, = [r["id"] for r in nodos(w, M.AFIRMACION)]
    personas = sorted(derive_id("usr", V, x) for x in ("una", "otra"))
    for n, persona in enumerate(personas):
        rev = revelacion(P1, [elemento("afirmacion", hecho)], Destinatario(tipo="usuario", id=persona), 3, concedida_por="p")
        r = w.apply_correction(orden("revelar", [hecho], {"revelacion": rev.model_dump(mode="json")}, n=f"persona{n}"))
        assert r.state == "publicado", r.rejected
    revela(w, hecho, bruno)
    cierra = orden("cambiar_visibilidad", [hecho], {"nivel": "secreto"})
    dicen = {quien: w.alcance_de(cierra, lectores=quien_dirige_sin_secretos(w, *LECTORES[quien])).siguen_revelados for quien in ("dirige", "nadie")}
    suyo = f"{M.AFIRMACION} {hecho}"
    assert dicen == {"dirige": {suyo: sorted([*personas, bruno])}, "nadie": {suyo: [A_ALGUIEN, DE_FORMA_DIRECTA]}}


@pytest.mark.parametrize("con_otro", [False, True])
def test_al_cerrar_un_hecho_se_dice_a_quien_sigue_revelado_si_se_ve_esa_revelacion(con_otro):
    """La misma revelación pudo abrir algo que quien ordena no ve: entonces no consta para esa persona."""
    w = _escritor_en_memoria()
    ana, bruno = base_partida(w)
    publicar(w, fuente(ana, "uno", "partida", "guarda", MOTOR))
    publicar(w, fuente(ana, "dos", "partida", "esconde", SECRETO, valor="el anillo"))
    hecho, anillo = [r["id"] for r in sorted(nodos(w, M.AFIRMACION), key=lambda r: r["nivel"])]
    suyos = [hecho, anillo] if con_otro else [hecho]
    rev = revelacion(P1, [elemento("afirmacion", i) for i in suyos], Destinatario(tipo="personaje", id=bruno), 3, concedida_por="p")
    assert w.apply_correction(orden("revelar", suyos, {"revelacion": rev.model_dump(mode="json")})).state == "publicado"
    dirige, secretos = (quien_dirige_sin_secretos(w, *LECTORES[quien]) for quien in ("dirige", "secretos"))
    cierra, sigue = orden("cambiar_visibilidad", [hecho], {"nivel": "secreto"}), {f"{M.AFIRMACION} {hecho}": [bruno]}
    assert w.alcance_de(cierra, lectores=secretos).siguen_revelados == sigue
    assert w.alcance_de(cierra, lectores=dirige).siguen_revelados == ({} if con_otro else sigue)
    # Denegarlo o retirarlo manda sobre lo revelado: nadie lo sigue leyendo.
    for otra in (orden("cambiar_visibilidad", [hecho], {"nivel": "denegado"}, n="deniega"), orden("retractar", [hecho])):
        assert w.alcance_de(otra, lectores=secretos).siguen_revelados == {}
    r = w.apply_correction(cierra, lectores=dirige)
    assert (r.state, r.siguen_revelados) == ("publicado", {} if con_otro else sigue) and lee(w, hecho, bruno) == (True, "guarda")


@pytest.mark.parametrize("como", ["se edita", "se cierra", "se retira"])
def test_al_corregir_o_retirar_la_fuente_de_lo_revelado_se_dice_quien_lo_sigue_leyendo(como):
    w = _escritor_en_memoria()
    uno, hecho, bruno = dicho_por_dos(w)
    secretos = quien_dirige_sin_secretos(w, *LECTORES["secretos"])
    if como == "se retira":
        r = w.retirar_fuente(V, uno.doc, autor="d", motivo="m", lectores=secretos)
    elif como == "se cierra":
        r = w.apply_correction(orden("cambiar_visibilidad", [uno.doc], {"nivel": "secreto"}), lectores=secretos)
    else:
        r = w.apply_correction(orden("editar", [hecho], {"cambios": {"polarity": "negativa"}}), lectores=secretos)
    assert (r.state, r.siguen_revelados) == ("publicado", {f"{M.AFIRMACION} {hecho}": [bruno]}) and lee(w, hecho, bruno) == (True, "guarda")


def en_la_fiesta(doc, papel=None, va_a=None, no_baila=None, quien=DORA, de=None):
    """Según `doc`, `quien` (Dora) va a la fiesta y no baila: con ese papel o, si no da ninguno, diciendo que se contradice. `va_a` y `no_baila`: lo
    que propone el motor que se restrinja cada cosa. `de`: quién tiene el papel, si es otro. Todo, con la misma cita, que está a la vista."""
    l = Lote(doc, ambito=P1, nivel="partida", doc=doc)
    d, e = l.referir(quien), l.frase(f"{'Dora' if quien == DORA else 'Eva'} va a la fiesta y no baila, dice {doc}")
    fiesta = l.entidad("la fiesta", e, is_event=True)
    va = l.afirma(d, "va_a", fiesta, e, restriccion_propuesta=va_a)
    no = l.afirma(d, "no_va_a", fiesta, e, restriccion_propuesta=no_baila)
    l.eventos.append({"event_id": fiesta, "evidence_ids": [e], "claim_ids": [va], "decision": l.claims[0]["decision"], "participants": [
        {"entity_id": l.referir(de) if de else d, "role": {"code": papel, "label_es": f"{papel}, según {doc}"}, "claim_id": va}] if papel else []})
    if papel is None:
        l.contras.append({"contradiction_id": derive_id("ctr", V, doc), "claim_ids": [va, no], "kind": "incompatibles", "note_es": f"según {doc}"})
    return l


def papeles_y_contradicciones(w, bruno):
    def mirar(b, ctx):
        def de(citas):
            return sorted(b.nodo(M.EVIDENCIA, i)["cita"].rsplit(" ", 1)[1] for i in citas)
        va, = [r["id"] for r in b.listar(M.AFIRMACION) if r["predicado_codigo"] == "va_a"]
        fiesta, = [r["id"] for r in b.listar(M.EVENTO)]
        return (sorted((p["rol_es"], de(p["evidencias"])) for p in participantes_para(b, fiesta, ctx)),
                sorted((c["nota_es"], de(c["evidencias"])) for c in contradicciones_para(b, va, ctx)))
    dirigen = {quien: quien_dirige_sin_secretos(w, *LECTORES[quien])[0] for quien in ("dirige", "secretos")}
    return {"juega": leer(w, lambda b: mirar(b, jugador(b, P1, bruno, 99))), **{q: leer(w, lambda b, c=c: mirar(b, c)) for q, c in dirigen.items()}}


def test_un_papel_que_dice_una_fuente_en_secreto_no_se_lee_aunque_su_cita_este_a_la_vista():
    for llegan in permutations([("uno", "invitada", None), ("dos", "asesina", SECRETO)]):
        w = _escritor_en_memoria()
        bruno = tres(w)
        for f in llegan:
            publicar(w, en_la_fiesta(*f))
        ven = {quien: papeles for quien, (papeles, _) in papeles_y_contradicciones(w, bruno).items()}
        invitada, asesina = ("invitada, según uno", ["uno"]), ("asesina, según dos", ["dos"])
        assert ven == {"juega": [invitada], "dirige": [invitada], "secretos": [asesina, invitada]}


def test_al_fundir_no_se_responde_con_las_palabras_de_un_papel_que_dice_una_fuente_en_secreto():
    w = _escritor_en_memoria()
    tres(w)
    for doc, restriccion in (("dos", SECRETO), ("uno", None)):      # las que guarda el registro son las de la primera
        publicar(w, en_la_fiesta(doc, "invitada", restriccion))
    cita, = nodos(w, M.EVIDENCIA, cita="Dora va a la fiesta y no baila, dice uno")
    funde = orden("fusionar", [DORA], {"superviviente": EVA, "revela_identidad": True})
    escrito = w.alcance_de(funde, lectores=quien_dirige_sin_secretos(w)).registros
    assert [(r["rol_es"], r["evidencias"], r["dicho_por"]) for (e, _), r in escrito.items() if e == M.PARTICIPACION] == [
        ("invitada, según uno", [cita["id"]], None)]


def test_una_contradiccion_se_lee_por_una_fuente_que_dice_a_la_vista_las_dos_cosas():
    """«dos» dice en secreto una de las dos, que ya se sabía por «tres»: que las contraponga, también lo es. Después lo dice «uno», a la
    vista, y se lee con sus palabras."""
    w = _escritor_en_memoria()
    bruno = tres(w)
    publicar(w, en_la_fiesta("tres", "invitada"))
    publicar(w, en_la_fiesta("dos", no_baila=SECRETO))
    ven = {quien: contras for quien, (_, contras) in papeles_y_contradicciones(w, bruno).items()}
    assert ven == {"juega": [], "dirige": [], "secretos": [("según dos", ["dos"])]}
    publicar(w, en_la_fiesta("uno"))
    ven = {quien: contras for quien, (_, contras) in papeles_y_contradicciones(w, bruno).items()}
    assert ven == {"juega": [("según uno", ["uno"])], "dirige": [("según uno", ["uno"])], "secretos": [("según dos", ["dos", "uno"])]}


@pytest.mark.parametrize("papel", ["guia", None])
@pytest.mark.parametrize("antes", [DORA, EVA])               # de quién habla la fuente que ya estaba
def test_al_separarlas_cada_papel_y_cada_contradiccion_van_con_lo_que_afirma_su_fuente(antes, papel):
    """Gil la guía, o se contradice: lo dice una fuente de Dora y otra de Eva, siendo una. No se pierde lo de ninguna, ni lo dice la otra."""
    w = _escritor_en_memoria()
    bruno, de = tres(w), {"uno": antes, "dos": EVA if antes == DORA else DORA}
    publicar(w, en_la_fiesta("uno", papel, quien=de["uno"], de=GIL))
    corregir(w, "fusionar", [EVA], {"superviviente": DORA, "revela_identidad": True})
    publicar(w, en_la_fiesta("dos", papel, quien=de["dos"], de=GIL))
    corregir(w, "deshacer", [EVA], undo_of=derive_id("cor", V, "fusionar", "1"))

    def leen(b):
        ctx, sujeto = jugador(b, P1, bruno, 99), lambda i: b.nodo(M.AFIRMACION, i)["sujeto_id"]
        if papel:
            return {(sujeto(p["afirmacion_id"]), p["entidad_id"], p["rol_es"])
                    for r in b.listar(M.EVENTO) for p in participantes_para(b, r["id"], ctx)}
        return {(sujeto(r["id"]), GIL, c["nota_es"]) for r in b.listar(M.AFIRMACION) if r["estado"] == "vigente"
                for c in contradicciones_para(b, r["id"], ctx)}
    assert leer(w, leen) == {(quien, GIL, f"{papel}, según {doc}" if papel else f"según {doc}") for doc, quien in de.items()}


@pytest.mark.parametrize("como", ["se traslada", "se cierra", "se retira"])
def test_un_nombre_que_ya_solo_dice_en_secreto_una_fuente_no_se_ve_aunque_se_vea_su_cita(como):
    w = _escritor_en_memoria()
    bruno, lotes = tres(w), []
    for doc, restriccion in (("uno", None), ("dos", SECRETO)):
        lotes.append(l := Lote(doc, ambito=P1, nivel="partida", doc=doc))
        l.entidad("Dora", e := l.frase(f"A Dora la llaman la Dama, dice {doc}"))
        l.ents[DORA]["aliases"] = [{"text": "la Dama", "kind": "alias", "evidence_ids": [e], "restriccion_propuesta": restriccion}]
        publicar(w, l)

    def la_llaman():
        ctx, = quien_dirige_sin_secretos(w, *LECTORES["secretos"])
        return ["la Dama" in {n["texto"] for n in leer(w, lambda b: nombres_para(b, DORA, c(b)))}
                for c in (lambda b: jugador(b, P1, bruno, 99), lambda b: ctx)]
    assert la_llaman() == [True, True]
    if como == "se traslada":
        mover(w, lotes[0], P2)
    elif como == "se cierra":
        corregir(w, "cambiar_visibilidad", [lotes[0].doc], {"nivel": "denegado"})
    else:
        w.retirar_fuente(V, lotes[0].doc, autor="d", motivo="no era de aquí")
    assert la_llaman() == [False, True]


def test_el_nombre_que_queda_al_trasladar_es_tan_cerrado_como_lo_que_se_dice_con_el():
    """A Fío solo lo nombraba «uno». «dos» también lo nombra, en una cita a la vista, pero lo que dice de él es un secreto."""
    w, fio = _escritor_en_memoria(), ent("Fío")
    bruno, uno = tres(w), Lote("uno", ambito=P1, nivel="partida", doc="uno")
    uno.entidad("Fío", uno.frase("Fío canta de noche"))
    publicar(w, uno)
    publicar(w, fuente(fio, "dos", "partida", "guarda", SECRETO, nombre="Fío"))
    mover(w, uno, P2)
    nombre, = [n for n in nodos(w, M.NOMBRE, texto="Fío", estado="vigente") if n["ambito_id"] == P1.ambito_id]
    secretos, = quien_dirige_sin_secretos(w, *LECTORES["secretos"])
    assert nombre["nivel"] == "secreto"
    assert [[n["texto"] for n in leer(w, lambda b: nombres_para(b, fio, c(b)))]
            for c in (lambda b: jugador(b, P1, bruno, 99), lambda b: secretos)] == [[], ["Fío"]]


def test_al_cerrar_un_documento_su_nombre_cuenta_lo_que_dicen_en_secreto_las_citas_que_lo_contienen():
    """«dos» llama a Dora «la Dama» al decir un secreto, sin apuntarlo como nombre: no lo deja más a la vista que ese secreto."""
    w = _escritor_en_memoria()
    tres(w)
    uno = Lote("uno", ambito=P1, nivel="partida", doc="uno")
    uno.entidad("Dora", e := uno.frase("A Dora la llaman la Dama"), alias=[("la Dama", [e])])
    publicar(w, uno)
    publicar(w, fuente(DORA, "dos", "partida", "guarda", SECRETO, nombre="La Dama"))
    corregir(w, "cambiar_visibilidad", [uno.doc], {"nivel": "denegado"})
    assert [n["nivel"] for n in nodos(w, M.NOMBRE, texto="la Dama")] == ["secreto"]


def test_un_nombre_no_ensena_la_cita_que_lo_dice_en_secreto():
    w = _escritor_en_memoria()
    bruno = tres(w)
    for doc, restriccion in (("uno", None), ("dos", SECRETO)):
        l = Lote(doc, ambito=P1, nivel="partida", doc=doc)
        e = l.frase(f"A Dora la llaman la Dama, dice {doc}")
        l.entidad("Dora", e)
        l.ents[DORA]["aliases"] = [{"text": "la Dama", "kind": "alias", "evidence_ids": [e], "restriccion_propuesta": restriccion}]
        publicar(w, l)

    def citas(b, ctx):
        dama, = [n for n in nombres_para(b, DORA, ctx) if n["texto"] == "la Dama"]
        return sorted(b.nodo(M.EVIDENCIA, i)["cita"].rsplit(" ", 1)[1] for i in dama["evidencias"])
    secretos, = quien_dirige_sin_secretos(w, *LECTORES["secretos"])
    assert leer(w, lambda b: citas(b, jugador(b, P1, bruno, 99))) == ["uno"]
    assert leer(w, lambda b: citas(b, secretos)) == ["dos", "uno"]
