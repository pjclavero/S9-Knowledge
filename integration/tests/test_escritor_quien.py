"""La respuesta a quien da una orden no cambia por algo que no ve (`lectores`): ni al consultarla, ni al darla, ni al deshacerla. Lo
que le pasa a eso que no ve no se pierde ni se abre, y queda en un aviso para quien sí lo ve."""
from __future__ import annotations

import pytest

from escritor_fabrica import CAMPANA, P1, T0, V, Lote, ent
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Correction
from s9k_contrato.web import AccesoBoveda, Permiso, TopeSesion
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.contexto import ETIQUETA_DE, SIN_VERLO
from s9k_integracion.escritor.lectura import avisos_para, contexto_lector, estado_para, evidencias_para, ver_afirmacion, visible
from test_escritor import codigos, corregir, esc, leer, nodo, publicar  # noqa: F401
from test_escritor_ambito import _escritor_en_memoria
from test_escritor_ocultacion import MAR, NUEVA, OTRA, V1, CANTA, avisados, cita_de, revision, version
from test_escritor_reingesta import clasificador

ELEMENTOS = sorted(set(ETIQUETA_DE.values()))
PERSONA = {"code": "persona", "label_es": "persona"}


def quien_dirige_sin_secretos(esc):  # noqa: F811
    permisos = {P1.ambito_id: {Permiso.dirigir, Permiso.clasificar}}
    return leer(esc, lambda b: [contexto_lector(
        b, P1.ambito_id, usuario_id=derive_id("usr", V, "p"), acceso_boveda=AccesoBoveda.miembro, permisos_por_ambito=permisos,
        pertenencias=[CAMPANA.ambito_id, P1.ambito_id], topes={P1.ambito_id: TopeSesion(estado="valor", valor=99)})])


def orden(op, objetivos, payload=None, n="1", **kw):
    return Correction(schema_version="1.2.0", correction_id=derive_id("cor", V, op, n), vault_id=V, op=op, target_ids=objetivos,
                      payload=payload or {}, reason_es="prueba", author="p", created_at=T0, **kw)


def poblar(esc):  # noqa: F811
    l = Lote("una", ambito=P1, nivel="partida", doc="una")
    dora, eva = l.entidad("Dora", c := l.frase("Dora canta de noche")), l.entidad("Eva", r := l.frase("Eva rie mucho"))
    canta = l.afirma(dora, "canta", "de noche", c)
    l.afirma(eva, "rie", "mucho", r)
    publicar(esc, l)
    return l.doc, canta


def reservado(esc, *quienes):  # noqa: F811
    """Un documento secreto que habla de dos personas: de la primera, lo mismo que el público y algo más; y de la otra."""
    l = Lote("aparte", ambito=P1, nivel="secreto", doc="aparte")
    e = l.frase("{} y {} silban, cantan y espían de noche".format(*quienes))
    a, b = l.entidad(quienes[0], e, alias=[("la Sombra", [e])]), l.entidad(quienes[1], e)
    l.afirma(a, "canta", "de noche", e)
    silba, espia = l.afirma(a, "silba", "de noche", e), l.afirma(b, "espia", "al gremio", e)
    l.afirma(b, "canta", "de noche", e)
    publicar(esc, l)
    return silba, espia


def lo_que_ve(esc, lectores):  # noqa: F811
    def mirar(b):
        res = {}
        for ctx in lectores:
            for etiqueta in ELEMENTOS:
                for r in b.listar(etiqueta):
                    hecho = etiqueta == M.AFIRMACION
                    if ver_afirmacion(b, r["id"], ctx).visible if hecho else visible(b, etiqueta, r["id"], ctx):
                        res[(etiqueta, r["id"])] = (r["nivel"], r.get("texto"), r.get("titular_id"), r.get("contenido"),
                                                    estado_para(b, r["id"], ctx) if hecho else r["estado"], evidencias_para(b, r, ctx))
        return res
    return leer(esc, mirar)


def secretos(esc):  # noqa: F811
    return {(e, i): (r["estado"], r.get("titular_id"), r.get("referidos"), r.get("clave_logica"))
            for (e, i), r in esc.almacen.volcado(V).items() if e in ELEMENTOS and r["nivel"] == "secreto"}


def avisos(esc, ctx=None):  # noqa: F811
    return leer(esc, lambda b: [a for a in avisos_para(b, ctx or clasificador(b)) if a["clase"] == SIN_VERLO])


@pytest.mark.parametrize("caso", ["renombrar", "editar un hecho", "editarlo hasta decir lo mismo", "retractar", "fusionar", "separar",
                                  "ocultar el documento"])
def test_la_respuesta_es_la_misma_con_y_sin_lo_que_no_ve(caso):
    """La misma orden sobre lo mismo; solo cambia de quién habla un documento secreto publicado después de que mirase."""
    res = []
    for quienes in (("Dora", "Eva"), ("Zoe", "Luis")):
        w = _escritor_en_memoria()
        doc, canta = poblar(w)
        lectores, visto = quien_dirige_sin_secretos(w), {"revision": revision(w)}
        reservado(w, *quienes)
        op, objetivo, payload = {
            "renombrar": ("editar", ent("Dora"), {"nombre": "Dora la Vieja"}),
            "editar un hecho": ("editar", canta, {"cambios": {"polarity": "negativa"}}),
            "editarlo hasta decir lo mismo": ("editar", canta, {"cambios": {
                "predicate": {"code": "silba", "label_es": "silba"}, "predicate_original": "silba"}}),
            "retractar": ("retractar", ent("Dora"), {}),
            "fusionar": ("fusionar", ent("Eva"), {"superviviente": ent("Dora")}),
            "separar": ("separar", ent("Dora"), {"nombre": "Dora la menor", "tipo": PERSONA, "afirmaciones": [canta]}),
            "ocultar el documento": ("cambiar_visibilidad", doc, {"nivel": "director"})}[caso]
        o, antes, hay = orden(op, [objetivo], {**payload, "vista": visto}), secretos(w), quienes[0] == "Dora"
        if hay and op != "cambiar_visibilidad":              # sin saber qué ve, cuenta todo, y lo dice
            a, copia = w.alcance_de(o), w.almacen.volcado(V)
            r = w.apply_correction(o)
            assert a.codigo == "VISTA_CAMBIADA" and codigos(r) == {"VISTA_CAMBIADA"} and r.sin_lectores and w.almacen.volcado(V) == copia
        pasos = [lo_que_ve(w, lectores), w.alcance_de(o, lectores=lectores), w.apply_correction(o, lectores=lectores).model_dump(
            exclude={"published_at", "created_at"})]
        assert pasos[2]["state"] == "publicado" and not pasos[2].get("sin_lectores"), pasos[2]
        pasos.append(lo_que_ve(w, lectores))
        assert set(antes) <= set(secretos(w)) and not avisos(w, lectores[0])
        afecta = hay and caso in ("editarlo hasta decir lo mismo", "retractar", "fusionar")
        assert bool(avisos(w)) == afecta
        d = orden("deshacer", [objetivo], {"vista": {"revision": revision(w)}}, undo_of=o.correction_id)
        pasos += [w.alcance_de_deshacer(V, o.correction_id, lectores=lectores), w.alcance_de(d, lectores=lectores),
                  w.apply_correction(d, lectores=lectores).model_dump(exclude={"published_at", "created_at"}), lo_que_ve(w, lectores)]
        assert pasos[-2]["state"] == "publicado" and secretos(w) == antes and not avisos(w, lectores[0])
        res.append(pasos)
    for n, (con, sin) in enumerate(zip(*res)):
        assert con == sin, f"paso {n}"


@pytest.mark.parametrize("caso", ["otra persona lo editó", "otra fuente habló de ella", "otra persona lo dejó igual"])
def test_deshacer_no_dice_que_lo_impide_algo_que_no_ve(esc, caso):  # noqa: F811
    _, canta = poblar(esc)
    silba, espia = reservado(esc, "Dora", "Eva")
    lectores = quien_dirige_sin_secretos(esc)
    op, objetivo, payload = {
        "otra persona lo editó": ("fusionar", ent("Eva"), {"superviviente": ent("Dora")}),
        "otra fuente habló de ella": ("separar", ent("Dora"), {"nombre": "Dora la menor", "tipo": PERSONA}),
        "otra persona lo dejó igual": ("editar", canta, {"cambios": {"polarity": "negativa"}})}[caso]
    o = orden(op, [objetivo], payload)
    assert esc.apply_correction(o, lectores=lectores).state == "publicado"
    if caso == "otra persona lo editó":
        corregir(esc, "editar", [espia], {"cambios": {"polarity": "negativa"}}, n="otra")
    elif caso == "otra persona lo dejó igual":
        corregir(esc, "editar", [silba], {"cambios": {"predicate": {"code": "canta", "label_es": "canta"}, "predicate_original": "canta"}}, n="otra")
    else:
        l = Lote("despues", ambito=P1, nivel="secreto", doc="despues")
        nueva = l.referir(derive_id("ent", V, "separada", o.correction_id))
        vigila = l.afirma(nueva, "vigila", "el puerto", l.frase("Dora la menor vigila el puerto"))
        publicar(esc, l)
    assert esc.alcance_de_deshacer(V, o.correction_id).codigo and esc.alcance_de_deshacer(V, o.correction_id, lectores=lectores).codigo is None
    r = esc.apply_correction(orden("deshacer", [objetivo], undo_of=o.correction_id), lectores=lectores)
    assert r.state == "publicado" and avisos(esc) and not avisos(esc, lectores[0])
    vista, publico = lo_que_ve(esc, lectores), nodo(esc, M.AFIRMACION, canta)
    assert (publico["nivel"], publico["estado"], publico["polaridad"]) == ("partida", "vigente", "afirmativa") and (M.AFIRMACION, canta) in vista
    if caso == "otra persona lo editó":                      # se queda como la dejó quien la editó
        h = nodo(esc, M.AFIRMACION, espia)
        assert (h["nivel"], h["polaridad"], nodo(esc, M.ENTIDAD, ent("Eva"))["estado"]) == ("secreto", "negativa", "vigente")
    elif caso == "otra persona lo dejó igual":
        h = nodo(esc, M.AFIRMACION, silba)
        assert (h["nivel"], h["estado"], h["unida_a"]) == ("secreto", "unida", canta)
    else:
        h = nodo(esc, M.AFIRMACION, vigila)
        assert (h["nivel"], h["estado"], h["sujeto_id"]) == ("secreto", "vigente", ent("Dora"))


def test_lo_que_se_aparto_no_cierra_lo_que_se_ve(esc):  # noqa: F811
    """Se apartó mientras la que se ve estaba cerrada: al reabrirla no cuenta, o delataría que hay otra."""
    _, canta = poblar(esc)
    reservado(esc, "Dora", "Eva")
    lectores = quien_dirige_sin_secretos(esc)
    cierra = orden("cambiar_visibilidad", [canta], {"nivel": "director"})
    igual = orden("editar", [canta], {"cambios": {"predicate": {"code": "silba", "label_es": "silba"}, "predicate_original": "silba"}})
    for o in (cierra, igual, orden("deshacer", [canta], undo_of=cierra.correction_id)):
        assert esc.apply_correction(o, lectores=lectores).state == "publicado"
    assert nodo(esc, M.AFIRMACION, canta)["nivel"] == "partida"


@pytest.mark.parametrize("caso", ["la cierra más", "la tapa"])
def test_deshacer_deja_cerrado_lo_que_otra_orden_que_no_ve_cerro_despues(esc, caso):  # noqa: F811
    publicar(esc, l := version(1, V1))
    cita, lectores = cita_de(esc, 1, CANTA)["id"], quien_dirige_sin_secretos(esc)
    suya = orden("cambiar_visibilidad", [cita], {"nivel": "director" if caso == "la cierra más" else "secreto"})
    assert esc.apply_correction(suya, lectores=lectores).state == "publicado"
    corregir(esc, "cambiar_visibilidad", [cita if caso == "la cierra más" else l.doc], {"nivel": "secreto"}, n="otra")
    assert esc.alcance_de_deshacer(V, suya.correction_id).codigo
    r = esc.apply_correction(orden("deshacer", [cita], undo_of=suya.correction_id), lectores=lectores)
    assert r.state == "publicado" and nodo(esc, M.EVIDENCIA, cita)["nivel"] == "secreto" and avisos(esc)


def test_decidir_de_una_vez_no_abre_lo_que_no_ve(esc):  # noqa: F811
    publicar(esc, l := version(1, V1))
    corregir(esc, "cambiar_visibilidad", [l.frases[1]["id"]], {"nivel": "director"})
    publicar(esc, l := version(2, [[CANTA], [NUEVA], [MAR]]))                 # falta lo ocultado: lo nuevo espera, para quien dirige
    corregir(esc, "cambiar_visibilidad", [l.frases[2]["id"]], {"nivel": "secreto"}, n="2")
    publicar(esc, version(3, [[CANTA], [NUEVA], [OTRA]]))                     # y aquí falta algo secreto
    esperan = {i: nodo(esc, M.FRAGMENTO, i)["nivel"] for i in avisados(esc)}
    ve, no_ve = ({i for i, n in esperan.items() if (n == "director") == x} for x in (True, False))
    assert ve and no_ve
    o = orden("cambiar_visibilidad", [l.doc], {"nivel": "partida", "por_decidir": True}, n="todo")
    assert esc.apply_correction(o, lectores=quien_dirige_sin_secretos(esc)).state == "publicado"
    assert {nodo(esc, M.FRAGMENTO, i)["nivel"] for i in ve} == {"partida"}
    assert avisados(esc) == no_ve and {i: nodo(esc, M.FRAGMENTO, i)["nivel"] for i in no_ve} == {i: esperan[i] for i in no_ve}


def test_decir_que_no_ve_nada_es_un_error():
    w = _escritor_en_memoria()
    _, canta = poblar(w)
    o = orden("retractar", [canta])
    for llamada in (lambda: w.apply_correction(o, lectores=[]), lambda: w.alcance_de(o, lectores=[]),
                    lambda: w.alcance_de_deshacer(V, o.correction_id, lectores=[])):
        with pytest.raises(ValueError, match="lectores"):
            llamada()
