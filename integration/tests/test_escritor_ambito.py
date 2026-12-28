"""Reclasificar el ámbito de un documento (PROPUESTA §4.3.4): para los lectores de los dos ámbitos, el resultado es
el de haberlo ingerido solo en el nuevo. También combinado con cada corrección, antes y después."""
from __future__ import annotations

import json

import pytest

from escritor_almacen_memoria import AlmacenMemoria
from escritor_fabrica import CAMPANA, P1, P2, R, RAIZ, V, Lote, Reloj, elemento, ent, revelacion
from s9k_contrato.comun import AmbitoRef, NivelVisibilidad as N
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Destinatario
from s9k_integracion.escritor import EscritorCanonico, modelo as M, registrar_ambito
from s9k_integracion.escritor.contexto import NoAplicable, ref_de, sustituir_ids
from s9k_integracion.escritor.lectura import la_cerro_alguien
from test_escritor import corregir, esc, jugador, leer, nodo, nodos, publicar  # noqa: F401
from test_escritor_reingesta import (  # noqa: F401
    CUERVO, DORA, EN_1204, OPERACIONES, clasificador, en_palabras, foto, lote_cuervo, lote_dora, mundo, poblar, reingerir, vistas)


def _escritor_en_memoria():
    e = EscritorCanonico(AlmacenMemoria(), Reloj())
    for a in (RAIZ, CAMPANA, P1, P2):
        assert e.registrar_ambito(a, "x", "d").state == "publicado"
    return e


def mover(esc, l, destino, **kw):  # noqa: F811
    """Simula, comprueba que la simulación no escribe y ejecuta con su huella."""
    antes = esc.almacen.volcado(V)
    s = esc.reclasificar_ambito(V, l.doc, destino.ambito_id, "dirección", "estaba en otra partida", **kw)
    assert s.simulada and esc.almacen.volcado(V) == antes
    r = esc.reclasificar_ambito(V, l.doc, destino.ambito_id, "dirección", "estaba en otra partida", simular=False,
                                huella_simulada=s.huella, **kw)
    assert r.huella == s.huella
    return r


@pytest.mark.parametrize("cambios, palabras", [
    ({"polarity": "negativa"}, "vigila"), ({"polarity": "negativa", "predicate_original": "ya no guarda"}, "ya no guarda"),
    ({"predicate_original": "custodia"}, "custodia")])
def test_lo_que_una_persona_cambio_de_un_hecho_va_con_el_en_cada_traslado(esc, cambios, palabras):  # noqa: F811
    """Se lleva lo que cambió una persona, aunque sean solo las palabras; lo demás, como lo dice el documento que se va."""
    docs = []
    for doc, dice in (("se queda", "guarda del rey"), ("se va", "vigila")):
        docs.append(l := Lote(doc, ambito=P1, nivel="partida", doc=doc))
        l.afirma(l.entidad("Eva", e := l.frase(f"Eva {dice} la llave")), "guarda", "la llave", e, predicate_original=dice)
        publicar(esc, l)
    hecho, = nodos(esc, M.AFIRMACION)
    corregir(esc, "editar", [hecho["id"]], {"cambios": cambios})
    otra = AmbitoRef(ambito_id=derive_id("amb", V, "p3"), nivel="partida", cadena=[R, CAMPANA.ambito_id])
    assert esc.registrar_ambito(otra, "x", "d").state == "publicado"
    for destino in (P2, otra):                               # dos traslados seguidos
        mover(esc, docs[1], destino)
        alli, = nodos(esc, M.AFIRMACION, ambito_id=destino.ambito_id, estado="vigente")
        assert (alli["polaridad"], json.loads(alli["contenido"])["predicate_original"]) == (cambios.get("polarity", "afirmativa"), palabras)
        assert "del rey" not in json.dumps([alli, *nodos(esc, M.APOYO, afirmacion_id=alli["id"])], default=str)


def en(l, ambito, nivel=None):
    """El mismo lote, declarado en otro ámbito."""
    l.ambito, l.sesion = ambito, None
    for f in l.frases:
        f["nivel"] = nivel or f["nivel"]
    return l


def estable(esc, l):  # noqa: F811
    antes = esc.almacen.volcado(V)
    for _ in range(2):
        r = esc.publish(*l.lote())
        assert r.state != "rechazado" and r.claims_written == 0, r
        assert not {x.code for x in r.rejected} & {"AISLAMIENTO_AMBITO", "EXTREMO_NO_PUBLICABLE"}, r
    assert esc.almacen.volcado(V) == antes


def sin_citas_ajenas(esc):  # noqa: F811
    """Nada publicado en un ámbito cuelga de una cita que ese ámbito no contiene: si no, la otra partida lo sostendría."""
    v = esc.almacen.volcado(V)
    cadena = {a["id"]: {a["id"], *a["cadena"]} for a in nodos(esc, M.AMBITO)}
    pares = [(r["afirmacion_id"], [r["evidencia_id"]]) for r in nodos(esc, M.APOYO)] + [(r["id"], r.get("evidencias") or []) for r in v.values()]
    de = {i: r for (e, i), r in v.items() if e in (M.AFIRMACION, M.ENTIDAD, M.NOMBRE, M.DESCRIPCION, M.EVENTO, M.EQUIVALENCIA,
                                                   M.PARTICIPACION, M.CONTRADICCION, M.AVISO)}
    return all(v[M.EVIDENCIA, x]["ambito_id"] in cadena[de[i]["ambito_id"]] for i, citas in pares if i in de and
               de[i].get("estado") != "anulada" for x in citas)


def lectores(esc):  # noqa: F811
    esc = foto(esc)
    return {
        "ana P1": en_palabras(esc, lambda b: jugador(b, P1, esc.ana, 99)), "bruno P1": en_palabras(esc, lambda b: jugador(b, P1, esc.bruno, 99)),
        "dirige P1": en_palabras(esc, clasificador), "ana P2": en_palabras(esc, lambda b: jugador(b, P2, esc.ana, 99)),
        "dirige P2": en_palabras(esc, lambda b: clasificador(b, P2))}


def traspapelado(nivel="partida"):
    """Repite cosas ya publicadas (nombres, afirmaciones, evento) y añade otras."""
    return lote_cuervo("traspapelado", nivel, alias="la Sombra", lugar=True)


def ajeno(l):
    """El mismo lote con otros ids de entidad: como llegaría si el ámbito antiguo no lo hubiera visto nunca."""
    b, chunks = l.lote()
    ids = {i: derive_id("ent", V, "gemela", i) for i in l.ents}
    ids |= {c.claim_id: derive_id("clm", V, "gemela", c.claim_id) for c in b.claims}
    return type(b).model_validate(sustituir_ids(b.model_dump(mode="json"), ids)), chunks


def solo(vistas_, partida):
    return {k: v for k, v in vistas_.items() if k.endswith(partida)}


#: Lo que estas decidieron sobre lo que también dice el documento va con él: el destino ve menos, nunca más.
RESTRINGEN = ("editar", "retirar", "reclasificar", "ocultar_entidad")


@pytest.mark.parametrize("nivel", ["partida", "secreto"])
@pytest.mark.parametrize("nombre,antes_de_publicar", [("", True), *((n, a) for n in OPERACIONES for a in (True, False))])
def test_cada_ambito_queda_como_si_el_documento_solo_se_hubiera_ingerido_en_el_nuevo(mundo, nombre, antes_de_publicar, nivel):  # noqa: F811
    l = traspapelado(nivel)
    otro = poblar(_escritor_en_memoria())                    # la historia de referencia
    if nombre:
        OPERACIONES[nombre](otro, "1")
    esperado_p1 = solo(lectores(otro), "P1")
    assert otro.publish(*ajeno(en(traspapelado(nivel), P2))).state != "rechazado"
    esperado_p2 = solo(lectores(otro), "P2")
    assert solo(lectores(otro), "P1") == esperado_p1

    if nombre and antes_de_publicar:
        OPERACIONES[nombre](mundo, "1")
    publicar(mundo, l)
    if nombre and not antes_de_publicar:
        OPERACIONES[nombre](mundo, "1")
    r = mover(mundo, l, P2)
    assert sin_citas_ajenas(mundo)
    for _ in range(2):
        v = lectores(mundo)
        assert solo(v, "P1") == esperado_p1
        if nombre in RESTRINGEN:
            assert r.decisiones_trasladadas
            for quien, x in solo(v, "P2").items():
                textos = [{(y[1], *y[3]) for y in z["nombres"]} for z in (x, esperado_p2[quien])]
                assert nombre != "reclasificar" or quien == "dirige P2" or "El Cuervo" not in [y[1] for y in x["nombres"]]
                assert textos[0] <= textos[1] and len(x["eventos"]) <= len(esperado_p2[quien]["eventos"])
                assert ("roba" in str(x["afirmaciones"])) <= (nombre not in ("editar", "retirar") or quien == "dirige P2" or "negativa" in str(x))
        else:
            assert solo(v, "P2") == esperado_p2
        estable(mundo, en(l, P2))
        reingerir(mundo)


# ----------------------------------------------------------------- reglas sueltas
def test_lo_que_solo_queda_en_una_fuente_secreta_deja_de_verse(esc):  # noqa: F811
    """El documento, lo primero que se ingirió, abrió el nombre; al irse, lo sostiene solo una fuente secreta."""
    primera = traspapelado()
    primera.claims[0]["predicate_original"] = "birla"
    publicar(esc, primera)
    publicar(esc, lote_cuervo("oculto", "secreto", "el Ladrón"))
    esc.ana = esc.bruno = ent("El Cuervo")
    assert "El Cuervo" in str(lectores(esc)["ana P1"])
    mover(esc, primera, P2)
    v = lectores(esc)
    assert not any(v["ana P1"].values()) and "El Cuervo" in str(v["ana P2"]) and "la Sombra" not in str(v["dirige P1"])
    assert "El Cuervo" in str(v["dirige P1"])
    assert [e[1:3] for e in v["dirige P1"]["eventos"]] == [("", "")]                 # lugar y fecha eran del documento
    assert ["birla" in r["contenido"] for r in nodos(esc, M.AFIRMACION, predicado_codigo="roba", estado="vigente", ambito_id=P1.ambito_id)] == [False]


def test_las_concesiones_se_revocan_y_no_pasan_a_la_otra_partida(mundo):  # noqa: F811
    l = lote_cuervo("traspapelado", "secreto", "la Sombra", sesion=3)
    publicar(mundo, l)
    r = mundo.apply_revelation(revelacion(P1, [elemento("alias", CUERVO, "la Sombra")], Destinatario(tipo="personaje", id=mundo.ana), 7))
    assert r.concesiones_creadas == 1 and "la Sombra" in str(lectores(mundo)["ana P1"])
    inf = mover(mundo, l, P2)
    assert sin_citas_ajenas(mundo)
    assert not any(f.get("session_id") for f in nodos(mundo, M.FRAGMENTO, document_id=l.doc))    # la sesión era de P1
    v = lectores(mundo)
    assert inf.concesiones_revocadas == len(nodos(mundo, M.REVOCACION)) == 1 and not any("la Sombra" in str(v[q]) for q in ("ana P1", "bruno P1", "dirige P1", "ana P2"))
    assert "la Sombra" in str(v["dirige P2"])


def test_una_nota_personal_se_traslada_sin_abrirse_ni_avisar_a_nadie(mundo):  # noqa: F811
    """Sigue siendo solo de quien la escribió, en un ámbito y en el otro, y a los demás no les cambia nada."""
    n = Lote("nota", ambito=P1, nivel="usuario", doc="nota")
    e = n.frase("El Cuervo, el Miedoso, me asustó en la boda en 1204")
    c = n.entidad("El Cuervo", e, alias=[("el Miedoso", [e])], description_es="Me da miedo", description_evidence_ids=[e])
    boda = n.entidad("la boda", e, is_event=True)
    asusta = n.afirma(c, "asusta", "a cualquiera", e)
    n.eventos.append({"event_id": boda, "evidence_ids": [e], "claim_ids": [asusta], "decision": n.claims[0]["decision"], "time": EN_1204})
    antes = lectores(mundo)
    publicar(mundo, n)
    assert lectores(mundo) == antes
    citas = {r["id"] for r in nodos(mundo, M.EVIDENCIA, document_id=n.doc)}
    for destino in (P2, P1):
        mover(mundo, n, destino)
        assert lectores(mundo) == antes and sin_citas_ajenas(mundo)
        suyas = [r for etiqueta in (M.NOMBRE, M.DESCRIPCION, M.EVENTO, M.ENTIDAD) for r in nodos(mundo, etiqueta, estado="vigente")
                 if r.get("evidencias") and set(r["evidencias"]) <= citas]
        suyas += [nodo(mundo, M.AFIRMACION, a["afirmacion_id"]) for a in nodos(mundo, M.APOYO, document_id=n.doc)]
        suyas = [r for r in suyas if r["estado"] == "vigente"]
        assert len(suyas) >= 4 and {(r["nivel"], r["ambito_id"]) for r in suyas} == {("usuario", destino.ambito_id)}


def test_sale_de_cuarentena_con_nivel_firmado(esc):  # noqa: F811
    l = Lote("suelto", ambito=None, nivel=None, doc="suelto")
    e = l.frase("Dora canta")
    l.afirma(l.entidad("Dora", e), "canta", "bien", e)
    publicar(esc, l)
    esc.ana = esc.bruno = ent("Dora")
    assert not any(lectores(esc)["ana P1"].values())
    with pytest.raises(NoAplicable, match="no declara nivel"):
        mover(esc, l, P1)
    mover(esc, l, P1, nivel=N.partida)
    v = lectores(esc)
    assert len(v["ana P1"]["afirmaciones"]) == 1 and not any(v["ana P2"].values()) and not any(v["dirige P2"].values())
    assert mover(esc, l, P1).vacia                                                   # repetirla no hace nada
    estable(esc, en(l, P1, "partida"))
    traza, = nodos(esc, M.MIGRACION)
    assert (traza["autor"], traza["destino_id"], traza["documento_id"]) == ("dirección", P1.ambito_id, l.doc)


def _dice_que_teme(doc, **kw):
    l = Lote(doc, doc=doc, **kw)
    e = l.frase(f"Dora teme al mar, dice {doc}")
    l.afirma(l.entidad("Dora", e), "teme", "al mar", e)
    return l


def test_un_documento_recien_llegado_se_mueve_y_se_vuelve_a_ingerir_igual(esc):  # noqa: F811
    """Llega a la raíz sin clasificar, como todos, y su lote se guarda sin texto: moverlo no lo toma por otro texto. Ingerirlo sí lo compara."""
    l = _dice_que_teme("nuevo", ambito=None, nivel=None)
    publicar(esc, l)
    mover(esc, l, P1, nivel=N.partida)
    fragmento, = nodos(esc, M.FRAGMENTO, document_id=l.doc)
    assert (fragmento["nivel"], fragmento["ambito_id"]) == ("partida", P1.ambito_id)
    assert [r["ambito_id"] for r in nodos(esc, M.AFIRMACION, predicado_codigo="teme", estado="vigente")] == [P1.ambito_id]
    antes = esc.almacen.volcado(V)
    publicar(esc, _dice_que_teme("nuevo", ambito=P1, nivel="partida"))
    assert esc.almacen.volcado(V) == antes
    otro = Lote("nuevo", doc="nuevo", ambito=P1, nivel="partida")
    otro.frase("Dora teme al río, dice nuevo", citada=False)
    r = esc.publish(*otro.lote())
    assert r.state == "rechazado" and {x.code for x in r.rejected} == {"FRAGMENTO_DISTINTO"} and esc.almacen.volcado(V) == antes


@pytest.mark.parametrize("se_puede", [True, False])
def test_al_deshacer_se_vuelve_a_leer_lo_que_llego_entre_medias_o_se_dice_que_no(se_puede, caplog):
    """Si la fuente que esperaba no se puede volver a leer (aquí, porque su fragmento consta en otro sitio), no se deshace a medias."""
    w = _escritor_en_memoria()
    publicar(w, _dice_que_teme("uno", ambito=P1, nivel="partida"))
    teme, = nodos(w, M.AFIRMACION, predicado_codigo="teme")
    corregir(w, "retractar", [teme["id"]])
    dos = _dice_que_teme("dos", ambito=P1, nivel="partida")
    publicar(w, dos)
    assert nodos(w, M.APOYO, document_id=dos.doc) == []
    if not se_puede:
        clave = (M.FRAGMENTO, V, dos.frases[0]["id"])
        w.almacen.nodos[clave] = {**w.almacen.nodos[clave], "inicio": 7}
    antes = w.almacen.volcado(V)
    r = corregir(w, "deshacer", [teme["id"]], estado="publicado" if se_puede else "rechazado", undo_of=derive_id("cor", V, "retractar", "1"))
    if se_puede:
        assert len(nodos(w, M.APOYO, document_id=dos.doc, afirmacion_id=teme["id"])) == 1
    else:
        assert [x.code for x in r.rejected] == ["CORRECCION_NO_APLICABLE"] and w.almacen.volcado(V) == antes
        assert "FRAGMENTO_DISTINTO" in caplog.text and "Dora" not in caplog.text and dos.doc not in str(r.rejected)


@pytest.mark.parametrize("declarado,decidido", [("secreto", "partida"), ("partida", "secreto")])
def test_el_nivel_nunca_se_abre_al_reclasificar(esc, declarado, decidido):  # noqa: F811
    l = traspapelado(declarado)
    publicar(esc, l)
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": decidido})               # lo que se abrió, solo era para la partida antigua
    assert mover(esc, l, P2, nivel=N.partida).nivel == "secreto"
    assert {r["nivel"] for e in (M.DOCUMENTO, M.FRAGMENTO, M.EVIDENCIA) for r in nodos(esc, e)} == {"secreto"}


def test_todas_las_versiones_y_la_vuelta_atras(mundo):  # noqa: F811
    antes = lectores(mundo)
    v1, v2 = traspapelado(), Lote("v2", ambito=P1, nivel="partida", doc="traspapelado", revision=2)
    e = v2.frase("El Cuervo teme al mar")
    v2.afirma(v2.entidad("El Cuervo", e), "teme", "al mar", e)
    publicar(mundo, v1)
    publicar(mundo, v2)
    con_el = lectores(mundo)
    mover(mundo, v2, P2)
    assert {a[3] for a in lectores(mundo)["dirige P2"]["afirmaciones"]} == {"vigente", "reemplazada"}
    mover(mundo, v2, P1)
    v = lectores(mundo)
    for quien in con_el:
        for que in v[quien]:
            assert v[quien][que] == (con_el if "P1" in quien else antes)[quien][que], (quien, que)
    estable(mundo, v2)


def test_lo_que_no_se_puede_separar_se_rechaza_sin_escribir(mundo):  # noqa: F811
    personajes = Lote("personajes", doc="personajes")
    volcado = mundo.almacen.volcado(V)
    for l, destino, motivo in ((personajes, P2, "personaje registrado"), (traspapelado(), P2, "no está publicado")):
        with pytest.raises(NoAplicable, match=motivo):
            mover(mundo, l, destino)
    publicar(mundo, l)
    volcado = mundo.almacen.volcado(V)
    s = mundo.reclasificar_ambito(V, l.doc, P2.ambito_id, "a", "m")
    with pytest.raises(NoAplicable, match="se firma"):
        mundo.reclasificar_ambito(V, l.doc, P2.ambito_id, " ", "m")
    with pytest.raises(NoAplicable, match="simula de nuevo"):
        mundo.reclasificar_ambito(V, l.doc, P2.ambito_id, "a", "m", nivel=N.secreto, simular=False, huella_simulada=s.huella)
    assert mundo.almacen.volcado(V) == volcado


def test_el_lote_guardado_no_lleva_el_texto_de_los_fragmentos(esc):  # noqa: F811
    l = Lote("largo")
    l.entidad("Dora", l.frase("Dora canta"))
    publicar(esc, l)
    guardado, = nodos(esc, M.LOTE)
    assert "Dora canta" in guardado["contenido"] and "Dora canta" not in guardado["fragmentos"]


def test_un_lote_de_dos_documentos_no_se_puede_separar(esc):  # noqa: F811
    a, b = traspapelado(), lote_cuervo("otro")
    publicar(esc, a)
    lote, chunks = b.lote()
    ajena = a.lote()[0].evidences[0]
    lote.evidences.append(ajena)
    lote.referenced_chunk_ids.append(ajena.chunk_id)
    lote.claims[0].evidence_ids.append(ajena.evidence_id)
    assert esc.publish(lote, {**chunks, **a.lote()[1]}).state != "rechazado"
    with pytest.raises(NoAplicable, match="cita también otros"):
        mover(esc, a, P2)


# ----------------------------------------------------------------- lo que restringió una persona
def wanda(nombre="wanda"):
    l = Lote(nombre, ambito=P1, nivel="partida", doc=nombre)
    e = l.frase("Wanda, la Bruja, canta de noche")
    w = l.entidad("Wanda", e, alias=[("la Bruja", [e])])
    return l, w, l.afirma(w, "canta", "de noche", e), e


def _ocultar(objetivos, **payload):
    return lambda esc, ids: corregir(esc, "cambiar_visibilidad", [ids[o] for o in objetivos], {"nivel": "secreto", **{
        k: v(ids) for k, v in payload.items()}})


def _fundir(x, y):
    return lambda esc, ids: corregir(esc, "fusionar", [ids[x]], {"superviviente": ids[y], "revela_identidad": True})


ALIAS = _ocultar(["wanda"], elementos=lambda ids: [elemento("alias", ids["wanda"], "la Bruja").model_dump(mode="json")], ambito_id=lambda ids: P1.ambito_id)
#: pieza oculta -> (órdenes, lo que en el destino no puede ver quien no clasifica: afirmaciones, citas o textos).
OCULTO = {
    "afirmación": ([_ocultar(["canta"])], "canta"), "afirmación unida después": ([_ocultar(["canta"]), _fundir("wanda", "dora")], "canta"),
    "afirmación ya unida": ([_fundir("wanda", "dora"), _ocultar(["unida"])], "canta"), "cita": ([_ocultar(["cita"])], "cita"),
    "fragmento": ([_ocultar(["fragmento"])], "fragmento"), "alias unido después": ([ALIAS, _fundir("wanda", "dora")], "la Bruja"),
    "entidad unida después": ([_ocultar(["wanda"]), _fundir("wanda", "dora")], "Wanda"),
    "la entidad en que se fundió": ([_fundir("wanda", "dora"), _ocultar(["dora"])], "Wanda")}


@pytest.mark.parametrize("caso", OCULTO)
def test_reclasificar_traslada_todo_lo_que_oculto_una_persona(mundo, caso):  # noqa: F811
    ordenes, que = OCULTO[caso]
    l, w, c, e = wanda()
    publicar(mundo, l)
    ids = {"wanda": w, "canta": c, "cita": e, "fragmento": l.frases[0]["id"], "dora": DORA}
    for orden in ordenes:
        ids["unida"] = resolucion_hoy(mundo, c)
        orden(mundo, ids)

    def ve(quien):
        v = lectores(mundo)[quien]
        visibles = {x[0] for q in ("ana", "hermana") for x in vistas(mundo)[q][M.EVIDENCIA]}
        return {"canta": "canta" in {a[1] for a in v["afirmaciones"] if a[0] in ("Wanda", "la Bruja", "Dora")} and
                any("Wanda" in str(a) for a in v["afirmaciones"]), "cita": e in visibles,
                "fragmento": nodo(mundo, M.FRAGMENTO, ids["fragmento"])["nivel"] != "secreto" or e in visibles,
                **{t: t in {n[1] for n in v["nombres"]} for t in ("la Bruja", "Wanda")}}[que]
    inf = mover(mundo, l, P2)
    assert inf.decisiones_trasladadas and not ve("ana P2")
    vuelta = mover(mundo, en(l, P2), P1)                     # sigue siendo una decisión humana; aquí, quizá, sobre algo ya compartido
    assert (vuelta.decisiones_trasladadas or vuelta.decisiones_en_aviso) and not ve("ana P1")
    reingerir(mundo)
    estable(mundo, en(l, P1))
    assert not ve("ana P1")


def resolucion_hoy(esc, afirmacion):  # noqa: F811
    r = nodo(esc, M.AFIRMACION, afirmacion)
    return r["unida_a"] if r["estado"] == "unida" else r["id"]


@pytest.mark.parametrize("paso", ["mover", "deshacer"])
def test_se_vuelve_a_leer_un_documento_con_regiones_visuales(mundo, paso):  # noqa: F811
    """El lote se guarda sin los textos de sus regiones. También un fragmento que solo es imagen y una región que nadie cita."""
    l = Lote("lamina", ambito=P1, nivel="partida", doc="lamina")
    l.frase("Lámina del puerto", citada=False)
    plano = l.region("Plano de una bodega tapiada", "director")
    l.frases[0]["regiones"].append({"region_id": derive_id("reg", V, "barco"), "description": "Un barco", "origin": "vision_model", "model": "m"})
    l.frase("", citada=False)
    pie = l.region("Dora teme al mar", None)
    d = l.entidad("Dora", pie)
    l.afirma(d, "dibuja", "una bodega", plano)
    l.afirma(d, "teme", "al mar", pie)
    teme, = [r["id"] for r in nodos(mundo, M.AFIRMACION, predicado_codigo="teme", sujeto_id=DORA)]
    if paso == "deshacer":                                   # llega mientras lo que dice está retirado, y al deshacer se vuelve a leer
        corregir(mundo, "retractar", [teme])
        publicar(mundo, l)
        assert not nodos(mundo, M.APOYO, document_id=l.doc, afirmacion_id=teme)
        corregir(mundo, "deshacer", [teme], undo_of=derive_id("cor", V, "retractar", "1"))
        assert len(nodos(mundo, M.APOYO, document_id=l.doc, afirmacion_id=teme)) == 1
    else:
        publicar(mundo, l)
        mover(mundo, l, P2)
        en(l, P2)
    ambito = l.ambito.ambito_id
    assert {r["cita"]: (r["nivel"], r["ambito_id"]) for r in nodos(mundo, M.EVIDENCIA, document_id=l.doc)} == {
        "Plano de una bodega tapiada": ("director", ambito), "Dora teme al mar": ("partida", ambito)}
    assert [(r["nivel"], r["ambito_id"]) for r in nodos(mundo, M.AFIRMACION, predicado_codigo="dibuja", estado="vigente")] == [
        ("director", ambito)]
    estable(mundo, l)


def test_lo_que_ya_decia_otra_fuente_en_el_destino_no_se_cierra_y_queda_aviso(mundo):  # noqa: F811
    uno, _, _, _ = wanda("uno")
    dos, w, c, e = wanda("dos")
    publicar(mundo, uno)
    mover(mundo, uno, P2)
    publicar(mundo, dos)
    canta, = [r["id"] for r in nodos(mundo, M.AFIRMACION, predicado_codigo="canta", estado="vigente", ambito_id=P1.ambito_id)
              if any(a["document_id"] == dos.doc for a in nodos(mundo, M.APOYO, afirmacion_id=r["id"]))]
    corregir(mundo, "cambiar_visibilidad", [canta], {"nivel": "secreto"})
    antes = len(nodos(mundo, M.AVISO, estado="pendiente"))
    inf = mover(mundo, dos, P2)
    v = lectores(mundo)["ana P2"]
    assert "Wanda" in str(v["afirmaciones"]) and len(inf.decisiones_en_aviso) == 1
    assert nodo(mundo, M.EVIDENCIA, e)["nivel"] == "secreto" and len(nodos(mundo, M.AVISO, estado="pendiente")) > antes


@pytest.mark.parametrize("nombre", ["fusionar", "separar", "renombrar"])
def test_se_enumera_lo_que_hay_que_decidir_de_nuevo(mundo, nombre):  # noqa: F811
    l = traspapelado() if nombre == "fusionar" else lote_dora("traspapelado")
    publicar(mundo, l)
    OPERACIONES[nombre](mundo, "1")
    suya, = [c["id"] for c in nodos(mundo, M.CORRECCION, estado="vigente")]
    corregir(mundo, "editar", [ent("Zoe")], {"nombre": "Zoe la Seria"}, n="ajena")
    assert mover(mundo, l, P2).correcciones_sin_trasladar == [suya]


def test_migrar_claves_tras_reclasificar(mundo):  # noqa: F811
    """Lo anulado ya no tiene clave: no se migra y no impide migrar."""
    publicar(mundo, l := traspapelado())
    mover(mundo, l, P2)
    antes = lectores(mundo)
    OPERACIONES["migrar_claves"](mundo, "1")
    assert lectores(mundo) == antes
    reingerir(mundo)


def test_fusionar_no_tropieza_con_lo_que_se_fue(mundo):  # noqa: F811
    l = Lote("miedo", ambito=P1, nivel="partida", doc="miedo")
    e = l.frase("Dora teme al mar")
    l.afirma(l.entidad("Dora", e), "teme", "al mar", e)
    publicar(mundo, l)
    mover(mundo, l, P2)
    _fundir("dora", "cuervo")(mundo, {"dora": DORA, "cuervo": CUERVO})


def test_deshacer_una_fusion_no_deja_una_entidad_sin_nada(mundo):  # noqa: F811
    l, w, _, _ = wanda()
    publicar(mundo, l)
    _fundir("w", "dora")(mundo, {"w": w, "dora": DORA})
    mover(mundo, l, P2)
    corregir(mundo, "deshacer", [w], undo_of=derive_id("cor", V, "fusionar", "1"))
    assert nodo(mundo, M.ENTIDAD, w)["estado"] == "anulada"


def _de_la_boveda(esc, *frases_p2):  # noqa: F811
    """Un documento de la bóveda nombra un lugar y dice algo de él; P2 solo lo cita."""
    l = Lote("puerto", ambito=RAIZ, nivel="general", doc="puerto")
    e = l.frase("Puerto Gris huele a sal")
    b = l.entidad("Puerto Gris", e)
    l.afirma(b, "huele", "a sal", e)
    publicar(esc, l)
    k = Lote("p2", ambito=P2, nivel="partida", doc="p2")
    ana, alli = k.referir(esc.ana), k.referir(b)
    ids = [k.afirma(ana, f"vive_{n}", alli, k.frase(f)) for n, f in enumerate(frases_p2)]
    publicar(esc, k)
    return l, k, b, ids


def test_otra_partida_no_pierde_lo_suyo_al_reclasificar_un_documento_de_la_boveda(mundo):  # noqa: F811
    l, k, _, _ = _de_la_boveda(mundo, "Ana vive en Puerto Gris")
    antes = lectores(mundo)["ana P2"]["afirmaciones"]
    inf = mover(mundo, l, P1)
    v = lectores(mundo)
    assert [a for a in antes if a[1] == "vive_0"] == [a for a in v["ana P2"]["afirmaciones"] if a[1] == "vive_0"] != []
    assert ("Puerto Gris", ["Ana vive en Puerto Gris"]) in [(n[1], n[3]) for n in v["ana P2"]["nombres"]]     # con su propia cita
    assert "huele a sal" not in str(v["ana P2"]) and "Puerto Gris huele a sal" in str(v["ana P1"])
    assert not inf.afectadas and not inf.entidades_sin_nombre and sin_citas_ajenas(mundo)
    estable(mundo, k)
    estable(mundo, en(l, P1))


@pytest.mark.parametrize("cual", ["el que se queda", "el que se va"])
def test_el_nombre_que_se_queda_no_guarda_como_de_su_fuente_lo_que_cerro_una_persona(mundo, cual):  # noqa: F811
    """Alguien cierra uno de los documentos. Si se guardara, bajar después el nombre parecería devolverlo a su fuente, y la regla podría concederlo."""
    l, k, b, _ = _de_la_boveda(mundo, "Ana vive en Puerto Gris")
    corregir(mundo, "cambiar_visibilidad", [(k if cual == "el que se queda" else l).doc], {"nivel": "personaje"})
    mover(mundo, l, P1)
    n, = nodos(mundo, M.NOMBRE, titular_id=b, ambito_id=P2.ambito_id, estado="vigente")
    assert n["nivel"] == "personaje" and [a.split("|")[1] for a in n["aportes"]] == ["partida"]
    corregir(mundo, "cambiar_visibilidad", [b], {"nivel": "grupo", "ambito_id": P2.ambito_id, "elementos": [
        ref_de(n).model_dump(mode="json")]}, n="baja")
    assert leer(mundo, lambda x: la_cerro_alguien(x, x.nodo(M.NOMBRE, n["id"])))


def test_lo_que_otra_partida_pierde_se_enumera_antes_de_ejecutar(mundo):  # noqa: F811
    """El nombre que solo daba el documento que se va no se le deja a P2, que conserva lo que dijo."""
    l, _, b, suyas = _de_la_boveda(mundo, "Ana vive allí", "Ana vive en Puerto Grisáceo")
    s = mundo.reclasificar_ambito(V, l.doc, P1.ambito_id, "dirección", "m")
    assert s.simulada and s.entidades_sin_nombre == [b] and s.afectadas == sorted([P2.ambito_id, i] for i in suyas)
    mover(mundo, l, P1)
    v = str(lectores(mundo)["ana P2"])
    assert "Ana vive allí" in v and "huele" not in v
    ve = {q: {x[0] for x in filas[M.ENTIDAD]} for q, filas in vistas(mundo).items()}
    assert b not in ve["hermana"] and b in ve["ana"]         # a P2 no se le devuelve un registro sin nombre; a P1 sí, con él
    assert not nodos(mundo, M.NOMBRE, titular_id=b, ambito_id=P2.ambito_id, estado="vigente")


@pytest.mark.parametrize("oculta", [False, True])
def test_la_descripcion_que_tambien_da_otro_documento_se_conserva_con_su_cita(mundo, oculta):  # noqa: F811
    uno, otro = wanda("uno")[0], wanda("otro")[0]
    for l in (uno, otro):
        w, = l.ents
        l.ents[w] |= {"description_es": "Una bruja", "description_evidence_ids": l.ents[w]["evidence_ids"]}
        publicar(mundo, l)
    suya, = nodos(mundo, M.DESCRIPCION, titular_id=w)
    if oculta:
        ref = suya["elemento_clave"].split("|")
        corregir(mundo, "cambiar_visibilidad", [w], {"nivel": "secreto", "ambito_id": P1.ambito_id, "elementos": [
            {"tipo": ref[0], "id": ref[1], "subclave": ref[2]}]})
    mover(mundo, uno, P2)
    queda, = nodos(mundo, M.DESCRIPCION, titular_id=w, estado="vigente")
    assert [nodo(mundo, M.EVIDENCIA, i)["document_id"] for i in queda["evidencias"]] == [otro.doc]
    assert ("Una bruja" in str(lectores(mundo)["ana P1"]["descripciones"])) is not oculta
    estable(mundo, otro)


def test_registrar_una_partida_y_pasarle_un_documento(almacen, capsys):
    """En una bóveda sin catálogo: el error dice qué falta, y la orden que lo registra da el id que se necesita."""
    esc = EscritorCanonico(almacen, Reloj())
    l = Lote("suelto", nivel="general", doc="suelto")
    l.entidad("Dora", l.frase("Dora canta"))
    assert esc.publish(*l.lote()).state == "publicado"
    with pytest.raises(NoAplicable, match="regístralo antes"):
        esc.reclasificar_ambito(V, l.doc, P1.ambito_id, "a", "m")

    def registrar(*args):
        rc = registrar_ambito.ejecutar(esc, registrar_ambito.argumentos(["--boveda", V, "--autor", "dirección", *args]))
        return rc, json.loads(capsys.readouterr().out)
    _, campana = registrar("--nivel", "campana", "--nombre", "La campaña")
    orden = ("--nivel", "partida", "--nombre", "Los martes", "--padre", campana["ambito_id"])
    rc, partida = registrar(*orden)
    assert (rc, partida["cadena"]) == (0, [R, campana["ambito_id"]]) and registrar(*orden) == (0, partida)
    assert registrar("--nivel", "partida", "--nombre", "x", "--padre", P1.ambito_id)[0] == 1
    s = esc.reclasificar_ambito(V, l.doc, partida["ambito_id"], "a", "m")
    esc.reclasificar_ambito(V, l.doc, partida["ambito_id"], "a", "m", simular=False, huella_simulada=s.huella)
    assert esc.ambito_y_nivel(V, l.doc)[0].ambito_id == partida["ambito_id"]
