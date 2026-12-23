"""Reclasificar el ámbito de un documento (PROPUESTA §4.3.4): para los lectores de los dos ámbitos, el resultado es
el de haberlo ingerido solo en el nuevo. También combinado con cada corrección, antes y después."""
from __future__ import annotations

import pytest

from escritor_almacen_memoria import AlmacenMemoria
from escritor_fabrica import CAMPANA, P1, P2, RAIZ, V, Lote, Reloj, elemento, ent, revelacion
from s9k_contrato.comun import NivelVisibilidad as N
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Destinatario
from s9k_integracion.escritor import EscritorCanonico, modelo as M
from s9k_integracion.escritor.contexto import NoAplicable, sustituir_ids
from test_escritor import corregir, esc, jugador, nodos, publicar  # noqa: F401
from test_escritor_reingesta import CUERVO, OPERACIONES, clasificador, en_palabras, lote_cuervo, mundo, poblar, reingerir  # noqa: F401


def _escritor_en_memoria():
    e = EscritorCanonico(AlmacenMemoria(), Reloj())
    e.almacen = e._almacen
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
    for l, destino, motivo in ((personajes, P2, "personaje registrado"), (traspapelado(), P2, "no están registrados")):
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
