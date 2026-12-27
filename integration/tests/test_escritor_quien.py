"""La respuesta a quien da una orden no cambia por algo que no ve (`lectores`): ni al consultarla, ni al darla, ni al deshacerla. Lo
que le pasa a eso que no ve no se pierde ni se abre, y queda en un aviso para quien sí lo ve."""
from __future__ import annotations

import pytest

from escritor_fabrica import CAMPANA, P1, P2, T0, V, Lote, elemento, ent, revelacion, sesion
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Correction, Destinatario
from s9k_contrato.web import AccesoBoveda, Permiso, TopeSesion, decidir_visibilidad
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.contexto import ETIQUETA_DE, SIN_VERLO
from s9k_integracion.escritor.estado import Borrador
from s9k_integracion.escritor.revelaciones import generacion_libre
from s9k_integracion.escritor.lectura import avisos_para, contexto_lector, estado_de, estado_para, evidencias_para, ver_afirmacion, visible
from test_escritor import _activar, _lote_revelado, base_partida, codigos, corregir, esc, jugador, leer, nodo, nodos, publicar, ve  # noqa: F401
from test_escritor_ambito import _escritor_en_memoria, mover
from test_escritor_migracion import envejecer
from test_escritor_ocultacion import MAR, NUEVA, OTRA, SECRETO, V1, CANTA, avisados, cita_de, deshacer, revision, version
from test_escritor_reingesta import clasificador

ELEMENTOS = sorted(set(ETIQUETA_DE.values()))
PERSONA = {"code": "persona", "label_es": "persona"}


def quien_dirige_sin_secretos(esc, *permisos):  # noqa: F811
    permisos = {P1.ambito_id: {*(permisos or (Permiso.dirigir, Permiso.clasificar))}}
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


def iguala(esc, doc, nivel, quien):  # noqa: F811
    l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
    e = l.frase(f"{quien} y Gil son la misma persona")
    res = l.opera("equivalencia", [l.entidad(quien, e), l.entidad("Gil", e)], e)
    publicar(esc, l)
    return res


#: Quien ordena sabe quién es Gil de una de las dos que se funden, y un documento que no ve lo dice de la otra: (la suya, la otra).
DE_GIL = {"fusionar, y sabe quién es Gil por la que queda": ("Dora", 1), "fusionar, y sabe quién es Gil por la que se va": ("Eva", 0)}


@pytest.mark.parametrize("caso", ["renombrar", "editar un hecho", "editarlo hasta decir lo mismo", "retractar", "fusionar", "separar",
                                  "ocultar el documento", *DE_GIL])
def test_la_respuesta_es_la_misma_con_y_sin_lo_que_no_ve(caso):
    """La misma orden sobre lo mismo; solo cambia de quién habla un documento secreto publicado después de que mirase."""
    res = []
    for quienes in (("Dora", "Eva"), ("Zoe", "Luis")):
        w = _escritor_en_memoria()
        doc, canta = poblar(w)
        if caso in DE_GIL:
            iguala(w, "pares", "partida", DE_GIL[caso][0])
        lectores, visto = quien_dirige_sin_secretos(w), {"revision": revision(w)}
        reservado(w, *quienes)
        if caso in DE_GIL:
            iguala(w, "pares aparte", "secreto", quienes[DE_GIL[caso][1]])
        op, objetivo, payload = {
            "renombrar": ("editar", ent("Dora"), {"nombre": "Dora la Vieja"}),
            "editar un hecho": ("editar", canta, {"cambios": {"polarity": "negativa"}}),
            "editarlo hasta decir lo mismo": ("editar", canta, {"cambios": {
                "predicate": {"code": "silba", "label_es": "silba"}, "predicate_original": "silba"}}),
            "retractar": ("retractar", ent("Dora"), {}),
            "fusionar": ("fusionar", ent("Eva"), {"superviviente": ent("Dora"), "revela_identidad": True}),
            "separar": ("separar", ent("Dora"), {"nombre": "Dora la menor", "tipo": PERSONA, "afirmaciones": [canta]}),
            "ocultar el documento": ("cambiar_visibilidad", doc, {"nivel": "director"})}[caso.split(",")[0]]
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
        afecta = hay and caso.split(",")[0] in ("editarlo hasta decir lo mismo", "retractar", "fusionar")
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
        "otra persona lo editó": ("fusionar", ent("Eva"), {"superviviente": ent("Dora"), "revela_identidad": True}),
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


CASOS_DE_NOTA = {"polaridad": ("roba", {"polarity": "negativa"}), "modalidad": ("roba", {"modality": "posible"}), "sentido": ("ayuda", {}),
                 "nombre": ("roba", {})}


@pytest.mark.parametrize("nivel, dice_que_ve", [("usuario", True), ("usuario", False), ("secreto", True)])
@pytest.mark.parametrize("caso", sorted(CASOS_DE_NOTA))
def test_editar_no_choca_ni_se_une_con_lo_que_no_ve(caso, nivel, dice_que_ve):
    """La misma edición, con y sin una nota personal (o algo secreto) que ya dice lo mismo. Sin decir qué ve, solo la nota se sabe ajena."""
    con, sin = _editar_con_nota(caso, nivel, dice_que_ve, True), _editar_con_nota(caso, nivel, dice_que_ve, False)
    for paso, (a, b) in enumerate(zip(con, sin)):
        assert a == b, f"paso {paso}"


def _editar_con_nota(caso, nivel, dice_que_ve, de_ellos):
    esc = _escritor_en_memoria()  # noqa: F811
    l = Lote("una", ambito=P1, nivel="partida", doc="una")
    e = l.frase("Bruno roba pan y ayuda a Carla")
    bruno, carla = l.entidad("Bruno", e), l.entidad("Carla", e)
    hechos = {"roba": l.afirma(bruno, "roba", "pan", e), "ayuda": l.afirma(bruno, "ayuda", carla, e)}
    publicar(esc, l)
    pred, cambios = CASOS_DE_NOTA[caso]
    uno, otro = ("Bruno", "Carla") if de_ellos else ("Zoe", "Luis")      # la nota habla de ellos, o de otras personas
    n = Lote("nota", ambito=P1, nivel=nivel, doc="nota")
    e = n.frase(f"{uno}, el Zorro, y {otro}: que si roba pan, que si le ayuda")
    a, b = n.entidad("el Zorro" if caso == "nombre" else uno, e, clave=uno), n.entidad(otro, e)
    if caso == "sentido":
        n.afirma(b, "ayuda", a, e)
    else:
        n.afirma(a, "roba", "pan", e, **cambios)
    publicar(esc, n)
    lectores = quien_dirige_sin_secretos(esc)
    dados, suyas = ({"lectores": lectores} if dice_que_ve else {}), reservadas(esc, nivel)
    if caso == "nombre":
        o = orden("editar", [bruno], {"nombre": "el Zorro"})
    else:
        o = orden("editar", [hechos[pred]], {"cambios": cambios or {"subject_id": carla, "object_entity_id": bruno}})

    def da(c):
        r = esc.apply_correction(c, **dados)
        assert r.state == "publicado", r.rejected
        return r.model_dump(exclude={"published_at"})
    pasos = [esc.alcance_de(o, **dados).codigo, da(o), lo_que_se_lee(esc, lectores)]
    if nivel == "usuario":
        assert reservadas(esc, nivel) == suyas               # ni se pierde, ni se abre, ni se une
    else:
        assert set(suyas) <= set(reservadas(esc, nivel)) and bool(avisos(esc)) == de_ellos and not avisos(esc, lectores[0])
    pasos += [da(orden("deshacer", o.target_ids, undo_of=o.correction_id)), lo_que_se_lee(esc, lectores)]
    assert reservadas(esc, nivel) == suyas
    return pasos


def reservadas(esc, nivel):  # noqa: F811
    return {(e, i): (r["estado"], r.get("texto"), r.get("contenido"), r.get("titular_id"), r.get("clave_logica"), r.get("preferido"))
            for (e, i), r in esc.almacen.volcado(V).items() if e in ELEMENTOS and r["nivel"] == nivel}


def lo_que_se_lee(esc, lectores):  # noqa: F811
    """Sin el id de los nombres, que no se enseña: el de uno nuevo depende de si el suyo ya lo tiene otro registro."""
    return sorted((e, "" if e == M.NOMBRE else i, str(x)) for (e, i), x in lo_que_ve(esc, lectores).items())


ORDENES_CON_NOTA = {
    "cerrar el documento": lambda a, cita: ("cambiar_visibilidad", [a.doc], {"nivel": "secreto"}),
    "cerrar la cita": lambda a, cita: ("cambiar_visibilidad", [cita], {"nivel": "secreto"}),
    "fundir": lambda a, cita: ("fusionar", [ent("Eva")], {"superviviente": ent("Dora"), "revela_identidad": True}),
    "retirar": lambda a, cita: ("retractar", [ent("Eva")], {})}


@pytest.mark.parametrize("cuando", ["antes", "entre medias"])
@pytest.mark.parametrize("con_otra", [True, False])          # otra fuente de la partida también habla de ella
@pytest.mark.parametrize("caso", ORDENES_CON_NOTA)
def test_la_nota_de_otra_persona_no_cambia_una_orden_ni_deshacerla(caso, con_otra, cuando):
    """Todo igual, hable la nota de Eva o de otra: lo que se consulta, lo que se responde, lo que queda y lo que vuelve al deshacer."""
    con, sin = _orden_con_nota(caso, con_otra, cuando, "Eva"), _orden_con_nota(caso, con_otra, cuando, "Zoe")
    for paso, (a, b) in enumerate(zip(con, sin)):
        assert a == b, f"paso {paso}"


def celebra(l, quien, fiesta, cita):
    va = l.afirma(quien, "va_a", l.entidad(fiesta, cita, is_event=True), cita)
    l.eventos.append({"event_id": ent(fiesta), "evidence_ids": [cita], "claim_ids": [va], "decision": l.claims[-1]["decision"]})


def _orden_con_nota(caso, con_otra, cuando, de_quien):
    esc = _escritor_en_memoria()  # noqa: F811
    docs = []
    for doc, hace in (("uno", "canta"), ("dos", "baila"))[:1 + con_otra]:
        docs.append(l := Lote(doc, ambito=P1, nivel="partida", doc=doc))
        cita = l.frase(f"Eva {hace} de noche con Dora, en la boda")
        l.afirma(l.entidad("Eva", cita), hace, "de noche", cita)
        celebra(l, l.entidad("Dora", cita), "la boda", cita)
        publicar(esc, l)
    n = Lote("nota", ambito=P1, nivel="usuario", doc="nota")
    fiesta = "la boda" if de_quien == "Eva" else "la feria"
    e = n.frase(f"{de_quien} me da miedo en {fiesta}")
    n.afirma(n.entidad(de_quien, e), "da", "miedo", e)
    celebra(n, ent(de_quien), fiesta, e)
    if cuando == "antes":
        publicar(esc, n)
    lectores = quien_dirige_sin_secretos(esc)
    op, objetivos, payload = ORDENES_CON_NOTA[caso](docs[0], next(iter(docs[0].evs)))
    o = orden(op, objetivos, payload)

    def pasos(c):
        a = esc.alcance_de(c, lectores=lectores)
        r = esc.apply_correction(c, lectores=lectores)
        assert r.state == "publicado", r.rejected
        niveles = sorted((x["id"], x["nivel"], x["estado"]) for e in (M.ENTIDAD, M.NOMBRE, M.EVENTO)
                         for x in nodos(esc, e) if x["nivel"] != "usuario")
        return [[(x.etiqueta, x.id, x.niveles, x.cambio) for x in a.elementos], r.model_dump(exclude={"published_at"}),
                lo_que_se_lee(esc, lectores), niveles]
    al_principio, hechos = lo_que_se_lee(esc, lectores), pasos(o)
    if caso == "cerrar el documento":
        assert {nodo(esc, e, ent(x))["nivel"] for e, x in ((M.ENTIDAD, "Eva"), (M.EVENTO, "la boda"))} == {"partida" if con_otra else "secreto"}
    if cuando != "antes":
        esc.publish(*n.lote())
    vuelta = pasos(orden("deshacer", objetivos, undo_of=o.correction_id))
    assert vuelta[2] == al_principio
    return [al_principio, *hechos, *vuelta]


@pytest.mark.parametrize("con_nota", [True, False])
def test_la_nota_que_habla_de_un_acontecimiento_sin_apuntar_su_nombre_no_cambia_como_queda_al_cerrar_el_documento(con_nota):
    """El nombre no lleva esa cita, pero sale en ella."""
    esc = _escritor_en_memoria()  # noqa: F811
    l, n = Lote("uno", ambito=P1, nivel="partida", doc="uno"), Lote("nota", ambito=P1, nivel="usuario", doc="nota")
    cita = l.frase("Dora baila en la boda")
    celebra(l, l.entidad("Dora", cita), "la boda", cita)
    publicar(esc, l)
    if con_nota:
        n.eventos.append({**l.eventos[0], "event_id": n.referir(ent("la boda")), "evidence_ids": [n.frase("Me da miedo la boda")], "claim_ids": []})
        publicar(esc, n)
    assert esc.apply_correction(orden("cambiar_visibilidad", [l.doc], {"nivel": "secreto"})).state == "publicado"
    assert [r["nivel"] for r in nodos(esc, M.NOMBRE, titular_id=ent("la boda"))] == ["secreto"]


@pytest.mark.parametrize("con_nota", [True, False])
def test_la_nota_que_habla_de_un_acontecimiento_que_alguien_cerro_no_cambia_como_queda_al_cerrar_el_documento(con_nota):
    """Decidido por una persona, no tiene el nivel de sus apoyos: se cierra con sus citas, y la de la nota no cuenta."""
    esc = _escritor_en_memoria()  # noqa: F811
    l, n = Lote("uno", ambito=P1, nivel="partida", doc="uno"), Lote("nota", ambito=P1, nivel="usuario", doc="nota")
    cita, boda = l.frase("Dora baila en la boda"), ent("la boda")
    celebra(l, l.entidad("Dora", cita), "la boda", cita)
    publicar(esc, l)
    if con_nota:
        n.eventos.append({**l.eventos[0], "event_id": n.referir(boda), "evidence_ids": [n.frase("Me da miedo la boda")], "claim_ids": []})
        publicar(esc, n)
    for o in (orden("cambiar_visibilidad", [boda], {"nivel": "director", "ambito_id": P1.ambito_id, "elementos": [{"tipo": "evento", "id": boda}]}),
              orden("cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="el documento")):
        assert esc.apply_correction(o).state == "publicado"
    assert nodo(esc, M.EVENTO, boda)["nivel"] == "secreto"


def test_llevarse_un_documento_a_otra_partida_no_cierra_lo_que_queda_por_una_nota(esc):  # noqa: F811
    docs = []
    for doc, nivel, hace in (("uno", "partida", "canta"), ("dos", "partida", "baila"), ("nota", "usuario", "miente")):
        docs.append(l := Lote(doc, ambito=P1, nivel=nivel, doc=doc))
        l.afirma(l.entidad("Eva", e := l.frase(f"Eva {hace} de noche")), hace, "de noche", e)
        publicar(esc, l)
    mover(esc, docs[0], P2)
    assert nodo(esc, M.ENTIDAD, ent("Eva"))["nivel"] == "partida"
    assert {r["nivel"] for r in nodos(esc, M.NOMBRE, titular_id=ent("Eva"), ambito_id=P1.ambito_id)} == {"partida"}


@pytest.mark.parametrize("solo_una_cita", [False, True])
def test_al_irse_su_documento_no_queda_pendiente_el_aviso_de_lo_que_no_se_veia(esc, solo_una_cita):  # noqa: F811
    poblar(esc)
    reservado(esc, "Dora", "Eva")
    o = orden("fusionar", [ent("Eva")], {"superviviente": ent("Dora"), "revela_identidad": True})
    assert esc.apply_correction(o, lectores=quien_dirige_sin_secretos(esc)).state == "publicado"
    aparte = Lote("aparte", ambito=P1, doc="aparte")
    aviso, *_ = avisos(esc)
    if solo_una_cita:
        cita = nodos(esc, M.EVIDENCIA, document_id=aparte.doc)[0]["id"]
        envejecer(esc, [(M.AVISO, aviso["id"], {"afectados": [f"{M.EVIDENCIA} {cita}"]})])
    mover(esc, aparte, P2)
    assert nodo(esc, M.AVISO, aviso["id"])["estado"] == "resuelto" and not avisos(esc)


@pytest.mark.parametrize("notas_antes", [True, False])
def test_una_nota_personal_nunca_se_une_con_lo_que_dice_la_partida(esc, notas_antes):  # noqa: F811
    """Ni al publicarla, en cualquier orden, ni al fundir las entidades de las que hablan, ni con la nota de otra persona."""
    base = Lote("base", ambito=P1, nivel="partida", doc="base")
    e = base.frase("Dora y Eva viajan juntas")
    dora, eva = base.entidad("Dora", e), base.entidad("Eva", e)
    publicar(esc, base)
    notas = []
    for doc in ("nota de Ana", "nota de Bruno"):
        notas.append(n := Lote(doc, ambito=P1, nivel="usuario", doc=doc))
        n.afirma(n.entidad("Eva", e := n.frase("Eva canta de noche")), "canta", "de noche", e)
    if not notas_antes:
        _, canta = poblar(esc)
    for n in notas:
        publicar(esc, n)
    if notas_antes:
        _, canta = poblar(esc)
    ids = [n.claims[0]["claim_id"] for n in notas]
    corregir(esc, "fusionar", [eva], {"superviviente": dora, "revela_identidad": True})
    publica = nodo(esc, M.AFIRMACION, canta)
    assert (publica["nivel"], publica["estado"]) == ("partida", "vigente")
    for _ in range(2):                                       # y volver a leerlas las encuentra
        suyas = [nodo(esc, M.AFIRMACION, i) for i in ids]
        assert [(r["nivel"], r["estado"], r["sujeto_id"]) for r in suyas] == [("usuario", "vigente", dora)] * 2
        for n in notas:
            assert publicar(esc, n).claims_written == 0


def test_fundir_la_entidad_que_nacio_en_una_nota_no_cierra_lo_que_dicen_los_demas():
    """Lo que la partida decía de ella y lo que diga después se ve igual se publicara antes la nota o el documento."""
    res = []
    for nota_antes in (True, False):
        w = _escritor_en_memoria()

        def dice(doc, nivel, frase, verbo, alias=None):
            l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
            e = l.frase(frase)
            de_ella = dict(alias=[(alias, [e])], description_es=f"La del {doc}", description_evidence_ids=[e]) if alias else {}
            l.afirma(l.entidad("Eva", e, **de_ella), verbo, "de noche", e, clave=doc)
            publicar(w, l)
        una = Lote("una", ambito=P1, nivel="partida", doc="una")
        dora = una.entidad("Dora", una.frase("Dora calla"))
        publicar(w, una)
        pasos = [("nota", "usuario", "Eva canta de noche", "canta"), ("cuento", "partida", "Eva, la Garza, rie de noche", "rie", "la Garza")]
        for p in pasos if nota_antes else pasos[::-1]:
            dice(*p)
        assert nodo(w, M.ENTIDAD, ent("Eva"))["nivel"] == ("usuario" if nota_antes else "partida")
        corregir(w, "fusionar", [ent("Eva")], {"superviviente": dora, "revela_identidad": True})
        dice("relato", "partida", "Eva, la Grulla, baila de noche", "baila", "la Grulla")
        res.append(sorted((r["nivel"], r["estado"], r.get("texto") or r["predicado_codigo"], r.get("titular_id") or r["sujeto_id"])
                          for e in (M.AFIRMACION, M.NOMBRE, M.DESCRIPCION) for r in nodos(w, e) if r.get("texto") not in ("Dora", "Eva")))
    assert res[0] == sorted([("usuario", "vigente", "canta", dora)] + [("partida", "vigente", x, dora) for x in (
        "rie", "baila", "la Garza", "la Grulla", "La del cuento", "La del relato")])
    assert res[1] == res[0]


@pytest.mark.parametrize("nacio", ["partida", "usuario"])
@pytest.mark.parametrize("funde", ["una persona", "un documento general"])
def test_fundir_una_entidad_que_alguien_cerro_para_una_persona_no_abre_lo_suyo(esc, funde, nacio):  # noqa: F811
    """También si nació en una nota y alguien confirmó después que se quedara así."""
    def dice(doc, verbo, nivel="partida"):
        l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
        e = l.frase(f"Eva {verbo} de noche")
        l.afirma(l.entidad("Eva", e), verbo, "de noche", e, clave=doc)
        publicar(esc, l)
        return derive_id("clm", V, doc)
    una = Lote("una", ambito=P1, nivel="partida", doc="una")
    dora = una.entidad("Dora", una.frase("Dora calla"))
    publicar(esc, una)
    if nacio == "usuario":
        dice("nota", "canta", "usuario")
    hechos = [dice("cuento", "rie")]
    assert nodo(esc, M.ENTIDAD, ent("Eva"))["nivel"] == nacio
    corregir(esc, "cambiar_visibilidad", [ent("Eva")], {"nivel": "usuario"})
    if funde == "una persona":
        corregir(esc, "fusionar", [ent("Eva")], {"superviviente": dora, "revela_identidad": True})
    else:
        l = Lote("dos", ambito=P1, nivel="general", doc="dos")
        e = l.frase("Eva es Dora")
        l.opera("fusionar", [l.entidad("Dora", e), l.entidad("Eva", e)], e, resultado=dora)
        publicar(esc, l)
    assert nodo(esc, M.ENTIDAD, ent("Eva"))["estado"] == "fusionada"
    hechos.append(dice("relato", "baila"))
    assert [(r["sujeto_id"], r["nivel"]) for r in (nodo(esc, M.AFIRMACION, i) for i in hechos)] == [(dora, "pendiente_clasificacion")] * 2
    if funde == "una persona":
        corregir(esc, "deshacer", [ent("Eva")], undo_of=derive_id("cor", V, "fusionar", "1"))
        assert [(r["sujeto_id"], r["nivel"]) for r in (nodo(esc, M.AFIRMACION, i) for i in hechos)] == [(ent("Eva"), "partida")] * 2
        assert nodo(esc, M.ENTIDAD, ent("Eva"))["nivel"] == "usuario"


@pytest.mark.parametrize("cerrada", [False, True])
def test_fundir_una_entidad_general_que_alguien_cerro_a_la_partida_cierra_la_nota(esc, cerrada):  # noqa: F811
    l = Lote("una", doc="una")
    e = l.frase("Dora y Eva viajan juntas")
    dora, eva = l.entidad("Dora", e), l.entidad("Eva", e)
    publicar(esc, l)
    if cerrada:
        corregir(esc, "cambiar_visibilidad", [eva], {"nivel": "partida"})     # quien no está en ella deja de ver también lo que anotó
    n = Lote("nota", ambito=P1, nivel="usuario", doc="nota")
    canta = n.afirma(n.entidad("Eva", e := n.frase("Eva canta de noche")), "canta", "de noche", e)
    publicar(esc, n)
    corregir(esc, "fusionar", [eva], {"superviviente": dora, "revela_identidad": True})
    assert nodo(esc, M.AFIRMACION, canta)["nivel"] == ("pendiente_clasificacion" if cerrada else "usuario")


def test_el_recibo_de_una_revelacion_dice_el_id_con_el_que_se_revoca(esc):  # noqa: F811
    _, bruno = base_partida(esc)
    l = Lote("una", ambito=P1, nivel="director", doc="una")
    dora = l.entidad("Dora", l.frase("Dora canta de noche"))
    publicar(esc, l)
    rev = revelacion(P1, [elemento("nombre", dora, "Dora")], Destinatario(tipo="personaje", id=bruno), 3)
    ids = [esc.apply_revelation(rev).batch_id for _ in range(2)]                       # también al repetirla
    assert ids == [nodos(esc, M.REVELACION)[0]["id"]] * 2 and ids[0] != rev.revelacion_id
    assert corregir(esc, "revocar_revelacion", ids[:1]).concesiones_revocadas == 1


@pytest.mark.parametrize("de_la_nota", ["Eva", "Dora"])
def test_fusionar_no_cierra_una_equivalencia_por_lo_que_dice_una_nota_personal(esc, de_la_nota):  # noqa: F811
    poblar(esc)
    publica = iguala(esc, "pares", "partida", "Dora" if de_la_nota == "Eva" else "Eva")
    nota = iguala(esc, "nota", "usuario", de_la_nota)
    corregir(esc, "fusionar", [ent("Eva")], {"superviviente": ent("Dora"), "revela_identidad": True})
    suya = nodo(esc, M.EQUIVALENCIA, nota)
    assert (suya["estado"], suya["nivel"], len(suya["aportes"])) == ("vigente", "usuario", 1)          # ni se une a ella: sigue aparte
    r = nodo(esc, M.EQUIVALENCIA, publica)
    assert (r["nivel"], r["estado"], r["entidades"]) == ("partida", "vigente", sorted([ent("Dora"), ent("Gil")]))
    corregir(esc, "deshacer", [ent("Eva")], undo_of=derive_id("cor", V, "fusionar", "1"))
    assert [(nodo(esc, M.EQUIVALENCIA, i)["nivel"], nodo(esc, M.EQUIVALENCIA, i)["estado"]) for i in (publica, nota)] == [
        ("partida", "vigente"), ("usuario", "vigente")]


@pytest.mark.parametrize("vuelta_a_cerrar", [False, True])
@pytest.mark.parametrize("op, payload", [("retractar", {}), ("editar", {"cambios": {"polarity": "negativa"}})])
def test_lo_que_se_retiro_de_una_nota_no_vuelve_porque_alguien_la_abra(esc, op, payload, vuelta_a_cerrar):  # noqa: F811
    def nota(rev, nivel, *que):
        l = Lote(f"nota {rev}", ambito=P1, nivel=nivel, doc="nota", revision=rev)
        for x in que:
            e = l.frase(f"Dora canta {x}")
            l.afirma(l.entidad("Dora", e), "canta", x, e)
        assert esc.publish(*l.lote()).state != "rechazado"
        return l
    una = nota(1, "usuario", "de noche")
    corregir(esc, "cambiar_visibilidad", [una.doc], {"nivel": "partida"}, n="abre")
    corregir(esc, op, [una.claims[0]["claim_id"]], payload)
    nota(2, "partida", "de noche", "de día")
    if vuelta_a_cerrar:
        corregir(esc, "cambiar_visibilidad", [una.doc], {"nivel": "usuario"}, n="cierra")
        nota(3, "usuario", "de noche", "de día", "al alba")
    hoy = [r for r in nodos(esc, M.AFIRMACION, estado="vigente") if r["polaridad"] == "afirmativa"]
    assert sorted(o for r in hoy for o in ("de noche", "de día", "al alba") if f'"{o}"' in r["contenido"]) == (
        ["al alba", "de día"] if vuelta_a_cerrar else ["de día"])
    assert all(r["clave_logica"].startswith("nota:") for r in hoy)


@pytest.mark.parametrize("cambia", [False, True])
def test_revelar_un_nombre_no_revela_el_mismo_que_no_ve_ni_se_nota_que_esta(esc, cambia):  # noqa: F811
    """El mismo nombre consta dos veces: el que puso quien dirige y, desde antes, el de un documento secreto."""
    _, bruno = base_partida(esc)
    l = Lote("una", ambito=P1, nivel="director", doc="una")
    dora = l.entidad("Dora", l.frase("Dora canta de noche"))
    publicar(esc, l)
    s = Lote("aparte", ambito=P1, nivel="secreto", doc="aparte")
    s.entidad("el Zorro", s.frase("Dora es el Zorro"), clave="Dora")
    publicar(esc, s)
    oculto, = nodos(esc, M.NOMBRE, texto="el Zorro")
    lectores = quien_dirige_sin_secretos(esc)
    assert esc.apply_correction(orden("editar", [dora], {"nombre": "el Zorro"}), lectores=lectores).state == "publicado"
    suyo, = (n for n in nodos(esc, M.NOMBRE, texto="el Zorro") if n["id"] != oculto["id"])
    assert (suyo["elemento_clave"], suyo["nivel"]) == (oculto["elemento_clave"], "director")
    visto = {"revision": revision(esc)}
    if cambia:                                               # y a lo que no ve le pasa algo mientras
        corregir(esc, "cambiar_visibilidad", [s.doc], {"nivel": "denegado"})
        assert nodo(esc, M.NOMBRE, oculto["id"])["nivel"] == "denegado"
    rev = revelacion(P1, [elemento("nombre", dora, "el Zorro")], Destinatario(tipo="personaje", id=bruno), 3)
    datos = {"revelacion": {**rev.model_dump(mode="json"), "concedida_por": "p"}}

    def abiertos():
        return leer(esc, lambda b: {i for i in (suyo["id"], oculto["id"]) if decidir_visibilidad(
            estado_de(b, b.nodo(M.NOMBRE, i)), jugador(b, P1, bruno, 99)).visible})
    assert not abiertos()
    r = esc.apply_correction(orden("revelar", [dora], {**datos, "vista": visto}), lectores=lectores)
    assert (r.state, r.concesiones_creadas) == ("publicado", 1), r.rejected
    assert abiertos() == {suyo["id"]}
    r = esc.apply_correction(orden("revelar", [dora], datos, n="otra vez"), lectores=lectores)
    assert (r.state, r.concesiones_creadas) == ("publicado", 0)
    todo = {"revelacion": rev.model_dump(mode="json")}
    r = corregir(esc, "revelar", [dora], todo, n="quien lo ve todo", estado="rechazado")       # no se le dice que sí sin haberlo hecho
    assert codigos(r) == {"REVELACION_INDEBIDA"} and abiertos() == {suyo["id"]}


def test_revelar_un_nombre_no_avisa_a_la_partida_que_tambien_lo_dice(esc):  # noqa: F811
    ana, bruno = base_partida(esc)
    for ambito in (P1, P2):
        l = Lote(ambito.ambito_id, ambito=ambito, nivel="partida", doc=ambito.ambito_id)
        l.entidad("Ana", e := l.frase("Ana es el Zorro"), alias=[("el Zorro", [e])])
        publicar(esc, l)
    assert len(nodos(esc, M.NOMBRE, texto="el Zorro")) == 2
    rev = revelacion(P1, [elemento("alias", ana, "el Zorro")], Destinatario(tipo="personaje", id=bruno), 3, concedida_por="p")
    r = esc.apply_correction(orden("revelar", [ana], {"revelacion": rev.model_dump(mode="json")}), lectores=quien_dirige_sin_secretos(esc))
    assert (r.state, r.concesiones_creadas) == ("publicado", 1), r.rejected
    assert not [a for a in nodos(esc, M.AVISO) if a["clase"] == SIN_VERLO]


def test_revelar_un_nombre_no_delata_que_otra_persona_ya_revelo_el_mismo_que_no_ve():
    """El mismo nombre, destinatario y sesión: con y sin que lo haya revelado antes quien ve el de un documento secreto."""
    res = []
    for quien in ("Dora", "Zoe"):
        w = _escritor_en_memoria()
        _, bruno = base_partida(w)
        l = Lote("una", ambito=P1, nivel="director", doc="una")
        dora = l.entidad("Dora", l.frase("Dora canta de noche"))
        publicar(w, l)
        s = Lote("aparte", ambito=P1, nivel="secreto", doc="aparte")
        s.entidad("el Zorro", s.frase(f"{quien} es el Zorro"), clave=quien)
        publicar(w, s)
        oculto, = nodos(w, M.NOMBRE, texto="el Zorro")
        lectores, visto = quien_dirige_sin_secretos(w), {"revision": revision(w)}
        a_bruno = Destinatario(tipo="personaje", id=bruno)

        def revela(de, **kw):
            return {"revelacion": revelacion(P1, [elemento("nombre", de, "el Zorro")], a_bruno, 3, **kw).model_dump(mode="json")}

        def libre():
            sid = sesion(P1, 3).session_id
            return leer(w, lambda b: generacion_libre(b, P1.ambito_id, [elemento("nombre", dora, "el Zorro")], a_bruno, sid, lectores))

        def abiertos():
            return leer(w, lambda b: {i for i in (suyo["id"], oculto["id"]) if decidir_visibilidad(
                estado_de(b, b.nodo(M.NOMBRE, i)), jugador(b, P1, bruno, 99)).visible})

        def da(op, objetivo, payload, n):
            o = orden(op, [objetivo], payload, n=n)
            a = w.alcance_de(o, lectores=lectores)
            r = w.apply_correction(o, lectores=lectores)
            assert r.state == "publicado", r.rejected
            return a.codigo, r.model_dump(exclude={"published_at", "receipt_id"})
        corregir(w, "revelar", [ent(quien)], revela(ent(quien)))                       # quien lo ve
        ajena, = nodos(w, M.REVELACION)
        pasos = [da("editar", dora, {"nombre": "el Zorro"}, "suyo")]
        suyo, = (n for n in nodos(w, M.NOMBRE, texto="el Zorro") if n["id"] != oculto["id"])
        assert libre() == (0, None) and abiertos() == {oculto["id"]}
        vista = {"vista": {**visto, "tras": [derive_id("cor", V, "editar", "suyo")]}}
        pasos.append(da("revelar", dora, {**revela(dora, concedida_por="p"), **vista}, "una"))
        assert abiertos() == {suyo["id"], oculto["id"]} and libre() == (None, None)
        pasos.append(da("revelar", dora, revela(dora, concedida_por="p"), "repetida"))
        propia, = (r["id"] for r in nodos(w, M.REVELACION) if r["id"] != ajena["id"])
        ninguna = derive_id("rev", V, "ninguna")             # se le dice lo mismo que de una que no existe
        r, otra = (w.apply_correction(orden("revocar_revelacion", [i], n=i), lectores=lectores) for i in (ajena["id"], ninguna))
        assert [(x.code, x.message_es) for x in r.rejected] == [(x.code, x.message_es) for x in otra.rejected]
        assert codigos(r) == {"REVELACION_INDEBIDA"} and abiertos() == {suyo["id"], oculto["id"]}
        r = da("revocar_revelacion", propia, {}, "fuera")
        assert r[1]["concesiones_revocadas"] == 1 and abiertos() == {oculto["id"]}
        n, cita = libre()
        assert n == 1
        pasos.append(da("revelar", dora, revela(dora, concedida_por="p", generacion=n, tras_revocacion=cita), "otra vez"))
        assert abiertos() == {suyo["id"], oculto["id"]}                                 # la segunda suya no apaga la primera de otra
        corregir(w, "revocar_revelacion", [ajena["id"]])
        assert abiertos() == {suyo["id"]} and libre() == (None, None)
        res.append(pasos)
    for n, (con, sin) in enumerate(zip(*res)):
        assert con == sin, f"paso {n}"


def test_revelar_otra_vez_lo_que_ya_ve_no_apaga_lo_que_revelo_otra_persona(esc):  # noqa: F811
    """Dos personas revelan el mismo nombre, cada una el que ve. La segunda lo revoca, le abren el otro y revela los dos: al revocar
    también esa, sigue valiendo lo de la primera."""
    _, bruno = base_partida(esc)
    for doc, nivel, nombre in (("una", "director", "Dora"), ("aparte", "secreto", "el Zorro")):
        l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
        dora = l.entidad(nombre, l.frase(f"Dora, {nombre}, canta"), clave="Dora")
        publicar(esc, l)
    zorro, a_bruno, lectores = elemento("nombre", dora, "el Zorro"), Destinatario(tipo="personaje", id=bruno), quien_dirige_sin_secretos(esc)
    oculto, = nodos(esc, M.NOMBRE, texto="el Zorro")

    def abierto():
        return leer(esc, lambda b: decidir_visibilidad(estado_de(b, b.nodo(M.NOMBRE, oculto["id"])), jugador(b, P1, bruno, 99)).visible)

    def da(op, objetivo, payload, n):
        r = esc.apply_correction(orden(op, [objetivo], payload, n=n), lectores=lectores)
        assert r.state == "publicado", r.rejected
        return {x["id"] for x in nodos(esc, M.REVELACION) if x["estado"] == "vigente" and not x.get("revoca_a")}
    corregir(esc, "revelar", [dora], {"revelacion": revelacion(P1, [zorro], a_bruno, 3).model_dump(mode="json")})
    ajena = {x["id"] for x in nodos(esc, M.REVELACION)}
    da("editar", dora, {"nombre": "el Zorro"}, "suyo")
    suya, = da("revelar", dora, {"revelacion": revelacion(P1, [zorro], a_bruno, 3, concedida_por="p").model_dump(mode="json")}, "una") - ajena
    da("revocar_revelacion", suya, {}, "fuera")
    sid = sesion(P1, 3).session_id
    n, cita = leer(esc, lambda b: generacion_libre(b, P1.ambito_id, [zorro], a_bruno, sid, lectores))
    corregir(esc, "cambiar_visibilidad", [dora], {"nivel": "director", "elementos": [zorro.model_dump(mode="json")], "ambito_id": P1.ambito_id})
    otra = revelacion(P1, [zorro], a_bruno, 3, concedida_por="p", generacion=n, tras_revocacion=cita)
    segunda, = da("revelar", dora, {"revelacion": otra.model_dump(mode="json")}, "dos") - ajena
    assert n == 1 and abierto()
    assert da("revocar_revelacion", segunda, {}, "fuera otra vez") == ajena and abierto()


def test_registrar_una_sesion_no_cuenta_las_propuestas_que_no_ve(esc):  # noqa: F811
    ana, bruno = base_partida(esc)
    mia, visto = sesion(P1, 3, [ana, bruno], compartida=True), {"revision": revision(esc)}
    publicar(esc, _lote_revelado(ana, nivel="secreto")[0])
    r = esc.registrar_sesion(mia, vista=visto, lectores=[leer(esc, clasificador)])      # quien la ve
    assert codigos(r) == {"VISTA_CAMBIADA"}
    assert esc.registrar_sesion(mia, vista=visto, lectores=quien_dirige_sin_secretos(esc)).state == "publicado"
    with pytest.raises(ValueError, match="lectores"):
        esc.registrar_sesion(mia, vista=visto, lectores=[])


def test_la_regla_revela_lo_mismo_la_registre_quien_la_registre(esc):  # noqa: F811
    """La aplica el escritor a todo lo publicado; el recibo solo cuenta lo que ve quien registra la sesión. Lo del grupo lo ve quien
    dirige (contrato 1.2.1), así que aquí la registra otra persona."""
    ana, bruno = base_partida(esc)
    l, c = _lote_revelado(ana)
    publicar(esc, l)
    _activar(esc)
    lectores = quien_dirige_sin_secretos(esc, Permiso.clasificar)
    r = esc.registrar_sesion(sesion(P1, 3, [ana, bruno], compartida=True), lectores=lectores)
    assert (r.state, r.revelaciones_aplicadas, r.concesiones_creadas) == ("publicado", 0, 0)
    assert ve(esc, c, bruno) and len(nodos(esc, M.CONCESION)) == 2


def test_un_rechazo_por_duplicado_no_nombra_lo_que_no_ve(esc, monkeypatch):  # noqa: F811
    _, canta = poblar(esc)
    silba, _ = reservado(esc, "Dora", "Eva")
    lectores = quien_dirige_sin_secretos(esc)
    o = orden("editar", [ent("Eva")], {"nombre": "Eva la Vieja"})
    for repetida, dicho in ((silba, o.correction_id), (canta, canta)):
        monkeypatch.setattr(Borrador, "unicidad_violada", lambda self, i=repetida: i)
        r = esc.apply_correction(o, lectores=lectores)
        assert [(x.code, x.object_id) for x in r.rejected] == [("CLAVE_DUPLICADA", dicho)]


@pytest.mark.parametrize("nivel", ["secreto", "denegado"])  # con el primero nace sin clasificar; con el otro, denegada
def test_lo_que_sigue_sin_clasificar_al_deshacer_no_lo_lee_quien_solo_ve_el_nivel_de_su_documento(esc, nivel):  # noqa: F811
    """Un dibujo reservado en un documento del futuro: dos niveles que no se comparan, los haya cerrado alguien además o no."""
    l = Lote("v1", ambito=P1, nivel="futuro", doc="cuaderno")
    l.frase(SECRETO)
    l.entidad("Dora", *l.evs)
    publicar(esc, l)
    corregir(esc, "cambiar_visibilidad", [cita_de(esc, 1, SECRETO)["chunk_id"]], {"nivel": nivel})
    l = Lote("v2", ambito=P1, nivel="futuro", doc="cuaderno", revision=2)
    e = l.frase(CANTA)
    l.entidad("Dora", e, l.region(SECRETO, "secreto"))
    publicar(esc, l)
    plano = cita_de(esc, 2, SECRETO)["id"]
    deshacer(esc, l, "1", "d")
    assert nodo(esc, M.EVIDENCIA, plano)["nivel"] == "pendiente_clasificacion"

    def ve(*permisos):
        ctx, = quien_dirige_sin_secretos(esc, *permisos)
        return leer(esc, lambda b: visible(b, M.EVIDENCIA, plano, ctx))
    assert not ve(Permiso.dirigir, Permiso.clasificar, Permiso.ver_futuro) and ve(*Permiso)
