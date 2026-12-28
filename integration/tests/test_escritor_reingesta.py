"""Operación → reingesta → deshacer → reingesta, para cada operación y por pares.

La fuente vuelve a llegar siempre con los ids de entonces. Reingerir TODO no puede escribir nada, y deshacer
devuelve exactamente la vista anterior: la de cada jugador y la de quien clasifica."""
from __future__ import annotations

import itertools
from types import SimpleNamespace

import pytest

from escritor_almacen_memoria import AlmacenMemoria
from escritor_fabrica import CAMPANA, P1, P2, R, RAIZ, V, Lote, Reloj, elemento, ent, revelacion
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Destinatario
from s9k_contrato.web import AccesoBoveda, Permiso, TopeSesion
from s9k_integracion.escritor.contexto import ETIQUETA_DE, NoAplicable
from s9k_integracion.escritor import EscritorCanonico, modelo as M
from s9k_integracion.escritor.correcciones import POR_PREFIJO
from s9k_integracion.escritor.lectura import avisos_para, contexto_lector, nombres_para
from test_escritor import _vista, base_partida, codigos, corregir, esc, jugador, leer, nodo, nodos, publicar  # noqa: F401
from test_escritor_migracion import envejecer, migrar

PERSONA = {"code": "persona", "label_es": "persona"}
ROL = {"code": "invitada", "label_es": "invitada"}
EN_1204 = {"precision": "anio", "calendar": "desconocido", "start": "1204", "original_text": "en 1204"}
DORA, CUERVO, BODA = ent("Dora"), ent("El Cuervo"), ent("la boda")


# ----------------------------------------------------------------- mundo y vistas
def lote_dora(nombre="dora", nivel="partida", **kw):
    l = Lote(nombre, ambito=P1, nivel=nivel, doc=nombre, **kw)
    e, f = l.frase("Dora, la Dama, canta de noche"), l.frase("Dora teme al mar")
    d = l.entidad("Dora", e, f, alias=[("la Dama", [e])], description_es="Una cantante", description_evidence_ids=[e])
    l.afirma(d, "canta", "de noche", e, clave=f"{nombre}-canta")
    l.afirma(d, "teme", "al mar", f, clave=f"{nombre}-teme")
    return l


def lote_cuervo(nombre="cuervo", nivel="partida", alias="el Pájaro", lugar=False, **kw):
    l = Lote(nombre, ambito=P1, nivel=nivel, doc=nombre, **kw)
    e, f, g = l.frase(f"El Cuervo, {alias}, roba monedas"), l.frase("El Cuervo teme al mar"), l.frase("El Cuervo fue a la boda en Bruma en 1204")
    c = l.entidad("El Cuervo", e, f, g, alias=[(alias, [e])], description_es="Un ladrón", description_evidence_ids=[e])
    boda = l.entidad("la boda", g, is_event=True)
    roba = l.afirma(c, "roba", "monedas", e, clave=f"{nombre}-roba")
    teme = l.afirma(c, "teme", "al mar", f, clave=f"{nombre}-teme")
    l.contras.append({"contradiction_id": derive_id("ctr", V, nombre), "claim_ids": [roba, teme], "kind": "incompatibles", "note_es": "x"})
    va = l.afirma(c, "va_a", boda, g, clave=f"{nombre}-va")
    l.afirma(c, "huye", "lejos", g, clave=f"{nombre}-huye", valid_time={
        "precision": "relativa", "relation": "despues", "relative_to_id": va, "original_text": "tras la boda"})
    datos = {"place_entity_id": l.entidad("Bruma", g), "time": EN_1204} if lugar else {}
    l.eventos.append({"event_id": boda, "evidence_ids": [g], "claim_ids": [va], "decision": l.claims[0]["decision"],
                      "participants": [{"entity_id": c, "role": ROL, "claim_id": va}], **datos})
    return l


def lote_motor():
    """Con una fusión hecha por el propio motor en el lote."""
    l = Lote("motor", ambito=P1, nivel="partida", doc="motor")
    e, f = l.frase("Zoe ríe"), l.frase("Zoe es la Risueña")
    z, r = l.entidad("Zoe", e, f), l.entidad("la Risueña", f)
    l.opera("fusionar", [z, r], f, resultado=z)
    l.afirma(r, "rie", "siempre", f)
    l.opera("equivalencia", [z, l.referir(CUERVO)], f)
    g = l.frase("Zoe fue al banquete")
    banquete = l.entidad("el banquete", g, is_event=True)
    va = l.afirma(z, "va_a", banquete, g)
    l.eventos.append({"event_id": banquete, "evidence_ids": [g], "claim_ids": [va], "decision": l.claims[0]["decision"],
                      "participants": [{"entity_id": z, "role": ROL, "claim_id": va}]})
    return l


def poblar(esc):  # noqa: F811
    ana, bruno = base_partida(esc)
    lotes = [lote_dora(), lote_cuervo(), lote_motor(), lote_dora("dora2"), lote_cuervo("oculto", "secreto", "el Ladrón", sesion=3)]
    for l in lotes:
        publicar(esc, l)
    robo, = [r["id"] for r in nodos(esc, M.AFIRMACION, sujeto_id=CUERVO, predicado_codigo="roba")]
    r = esc.apply_revelation(revelacion(P1, [elemento("alias", CUERVO, "el Ladrón")], Destinatario(tipo="personaje", id=ana), 3))
    assert r.state == "publicado", r.rejected
    esc.lotes, esc.robo, esc.ana, esc.bruno = lotes, robo, ana, bruno
    return esc


@pytest.fixture
def mundo(esc):  # noqa: F811
    return poblar(esc)


def clasificador(b, ambito=P1):
    cadena = [*ambito.cadena, ambito.ambito_id]
    todos = {Permiso.clasificar, Permiso.dirigir, Permiso.ver_secreto, Permiso.ver_referencia}
    return contexto_lector(b, ambito.ambito_id, usuario_id=derive_id("usr", V, "d"), acceso_boveda=AccesoBoveda.miembro,
                           pertenencias=[i for i in cadena if i != R], permisos_por_ambito={i: todos for i in cadena},
                           topes={ambito.ambito_id: TopeSesion(estado="valor", valor=99)})


def vistas(esc):  # noqa: F811
    f = foto(esc)
    return leer(f, lambda b: _vistas(f, b, f.almacen.volcado(V)))


def foto(esc):  # noqa: F811
    """Lo PERSISTIDO (también en Neo4j) en una sola lectura, para mirarlo después cuantas veces haga falta sin una
    consulta por elemento. Las consultas de lectura contra Neo4j las ejercita `test_escritor.py`."""
    copia = AlmacenMemoria()
    copia.nodos = {(e, V, i): r for (e, i), r in esc.almacen.volcado(V).items()}
    return SimpleNamespace(almacen=copia, ana=esc.ana, bruno=esc.bruno)


def _vistas(esc, b, v):  # noqa: F811
    return {
        **{n: _vista(b, jugador(b, P1, p, 99), v) for n, p in (("ana", esc.ana), ("bruno", esc.bruno))},
        "hermana": _vista(b, jugador(b, P2, esc.ana, 99), v), "clasifica": _vista(b, clasificador(b), v)}


def reingerir(esc):  # noqa: F811
    """Todo lo que ya se había publicado, dos veces: no cambia ni un registro."""
    antes = esc.almacen.volcado(V)
    for l in esc.lotes * 2:
        r = esc.publish(*l.lote())
        assert r.state != "rechazado" and (r.claims_written, r.entities_created, r.entities_updated) == (0, 0, 0), r
    assert esc.almacen.volcado(V) == antes


# ----------------------------------------------------------------- operaciones: devuelven cómo deshacerlas
def _correccion(op, objetivos, payload=lambda esc: {}):  # noqa: F811
    def hacer(esc, n):  # noqa: F811
        corregir(esc, op, objetivos(esc), payload(esc), n=n)
        return lambda: corregir(esc, "deshacer", [DORA], n=n, undo_of=derive_id("cor", V, op, n))
    return hacer


def _claim(esc, predicado, sujetos):  # noqa: F811
    return next(r["id"] for r in nodos(esc, M.AFIRMACION, predicado_codigo=predicado)
                if r["sujeto_id"] in sujetos and r["estado"] in ("vigente", "retractada"))


def _migrar(esc, n):  # noqa: F811
    envejecer(esc, [(e, r["id"], {"clave_logica_version": 1}) for e in (M.AFIRMACION, M.CLAVE_HISTORICA) for r in nodos(esc, e)
                    if r.get("clave_logica_version")])
    migrar(esc)
    return None


OPERACIONES = {
    "fusionar": _correccion("fusionar", lambda esc: [CUERVO], lambda esc: {"superviviente": DORA, "revela_identidad": True}),
    "separar": _correccion("separar", lambda esc: [DORA], lambda esc: {
        "nombre": "Dora la menor", "tipo": PERSONA, "afirmaciones": [_claim(esc, "canta", {DORA})],
        "nombres": [elemento("alias", DORA, "la Dama").model_dump(mode="json")]}),
    "editar": _correccion("editar", lambda esc: [esc.robo], lambda esc: {"cambios": {"polarity": "negativa"}}),
    "renombrar": _correccion("editar", lambda esc: [DORA], lambda esc: {"nombre": "Dora de Bruma"}),
    "retirar": _correccion("retractar", lambda esc: [esc.robo, nodos(esc, M.EQUIVALENCIA)[0]["id"]]),
    "reclasificar": _correccion("cambiar_visibilidad", lambda esc: [CUERVO], lambda esc: {
        "nivel": "secreto", "ambito_id": P1.ambito_id, "elementos": [
            elemento("nombre", CUERVO, "El Cuervo").model_dump(mode="json"), {"tipo": "descripcion", "id": CUERVO, "subclave": "partida"}]}),
    "ocultar_entidad": _correccion("cambiar_visibilidad", lambda esc: [
        CUERVO if nodo(esc, M.ENTIDAD, CUERVO)["estado"] == "vigente" else DORA, _claim(esc, "huye", {CUERVO, DORA})], lambda esc: {"nivel": "secreto"}),
    "migrar_claves": _migrar,
}


#: Sin combinarla con las demás: ejercita la misma fusión, pero sobre acontecimientos.
DE_EVENTOS = {"fusionar_eventos": _correccion("fusionar", lambda esc: [BODA], lambda esc: {"superviviente": ent("el banquete"), "revela_identidad": True})}

PARES = [p for p in itertools.permutations(OPERACIONES, 2) if p != ("retirar", "editar")]       # lo retirado no se edita


@pytest.mark.parametrize("nombres", [*((n,) for n in [*OPERACIONES, *DE_EVENTOS]), *PARES], ids="+".join)
def test_operar_reingerir_deshacer_reingerir(mundo, nombres):
    pila = [(None, vistas(mundo))]
    reingerir(mundo)
    for n, nombre in enumerate(nombres):
        deshacer = {**OPERACIONES, **DE_EVENTOS}[nombre](mundo, f"{nombre}-{n}")
        tras = vistas(mundo)
        assert (tras == pila[-1][1]) == (nombre == "migrar_claves")      # la operación hace algo; migrar no se nota
        reingerir(mundo)
        assert vistas(mundo) == tras
        pila.append((deshacer, tras))
    while len(pila) > 1:
        deshacer, _ = pila.pop()
        if deshacer is None:                                             # una migración no se deshace: sigue sin notarse
            continue
        deshacer()
        esperada = pila[-1][1]
        assert vistas(mundo) == esperada
        reingerir(mundo)
        assert vistas(mundo) == esperada


# ----------------------------------------------------------------- lo que llega DESPUÉS de la operación
def en_palabras(esc, ctx):  # noqa: F811
    """La vista sin ids: comparable entre dos historias distintas."""
    def mirar(b):
        v, c = _vista(b, ctx(b), esc.almacen.volcado(V)), ctx(b)

        def nombre(i):
            return next((n["texto"] for n in nombres_para(b, i, c)), None)
        citas = lambda ids: sorted(b.nodo(M.EVIDENCIA, i)["cita"] for i in ids)       # noqa: E731
        return {
            "nombres": sorted((nombre(t), x, p, citas(e)) for _, t, x, p, e in v[M.NOMBRE]),
            "descripciones": sorted((x, nombre(t), citas(e)) for _, x, t, e in v[M.DESCRIPCION]),
            "eventos": sorted((nombre(t), nombre(l) if l else "", x or "", citas(e)) for _, t, l, x, e in v[M.EVENTO]),
            "participa": sorted((nombre(i) or "", citas(e)) for _, i, _, e in v[M.PARTICIPACION]),
            "contradicciones": sorted((len(a), citas(e)) for _, a, e in v[M.CONTRADICCION]),
            "afirmaciones": sorted((nombre(r["sujeto_id"]) or "", r["predicado_codigo"], r["polaridad"], x, r["nivel"], citas(e))
                                   for i, x, _, e in v[M.AFIRMACION] for r in [b.nodo(M.AFIRMACION, i)]),
            "equivalencias": sorted(sorted(nombre(i) or "" for i in e) for _, e, _ in v[M.EQUIVALENCIA]),
            "avisos": len(v["avisos"])}
    return leer(esc, mirar)


def todas_en_palabras(esc):  # noqa: F811
    esc = foto(esc)
    return [en_palabras(esc, c) for c in (lambda b: jugador(b, P1, esc.ana, 99), lambda b: jugador(b, P1, esc.bruno, 99), clasificador)]


def posteriores():
    return [lote_cuervo("tarde", alias="la Sombra"), lote_cuervo("lugar", alias="el Tuerto", lugar=True), lote_dora("tarde-dora")]


@pytest.fixture
def sin_operacion(mundo):
    """Lo que se vería si la operación nunca se hubiera hecho: el mismo mundo más las fuentes posteriores."""
    otro = EscritorCanonico(AlmacenMemoria(), Reloj())
    for a in (RAIZ, CAMPANA, P1, P2):
        otro.registrar_ambito(a, "x", "direccion")
    otro.ana, otro.bruno = base_partida(otro)
    for l in mundo.lotes:
        publicar(otro, l)
    otro.apply_revelation(revelacion(P1, [elemento("alias", CUERVO, "el Ladrón")], Destinatario(tipo="personaje", id=otro.ana), 3))
    for l in posteriores():
        publicar(otro, l)
    return todas_en_palabras(otro)


@pytest.mark.parametrize("nombre", [*(n for n in OPERACIONES if n != "migrar_claves"), *DE_EVENTOS])
def test_deshacer_devuelve_a_su_sitio_lo_que_llego_despues(mundo, sin_operacion, nombre):
    deshacer = {**OPERACIONES, **DE_EVENTOS}[nombre](mundo, nombre)
    for l in posteriores():
        assert mundo.publish(*l.lote()).state != "rechazado"
        mundo.lotes = [*mundo.lotes, l]
    reingerir(mundo)
    deshacer()
    for l in mundo.lotes * 2:                      # lo que una persona retiró no se había anotado: ahora sí
        assert mundo.publish(*l.lote()).state != "rechazado"
    assert todas_en_palabras(mundo) == sin_operacion
    reingerir(mundo)


@pytest.mark.parametrize("op, payload", [("cambiar_visibilidad", {"nivel": "secreto"}), ("retractar", {})])
def test_lo_cerrado_siendo_uno_vale_para_todo_lo_que_era_parte_de_otra_pieza(mundo, op, payload):
    """Sea de la clase que sea: si al fundir aparece otra que pasa a ser parte de otra, tiene que estar en `SE_UNEN`, y cumplirlo."""
    l = Lote("otra", ambito=P1, nivel="partida", doc="otra")
    l.opera("equivalencia", [l.referir(ent("Zoe")), l.referir(DORA)], l.frase("Zoe es Dora"))
    publicar(mundo, l)
    antes = mundo.almacen.volcado(V)
    corregir(mundo, "fusionar", [CUERVO], {"superviviente": DORA, "revela_identidad": True})
    unidas = {x: r for x, r in mundo.almacen.volcado(V).items() if antes.get(x, {}).get("estado") == "vigente" != r["estado"]}
    assert {e for e, _ in unidas} == set(M.SE_UNEN)
    corregir(mundo, op, sorted({r[M.SE_UNEN[e]] for (e, _), r in unidas.items()}), payload)
    corregir(mundo, "deshacer", [CUERVO], undo_of=derive_id("cor", V, "fusionar", "1"))
    quedan = mundo.almacen.volcado(V)
    assert {(e, quedan[e, i]["estado" if op == "retractar" else "nivel"]) for e, i in unidas} == {
        (e, "retractada" if op == "retractar" else "secreto") for e in M.SE_UNEN}


def test_de_cada_clase_que_alguien_puede_cerrar_consta_si_pasa_a_ser_parte_de_otra():
    """Una clase nueva tiene que decir en cuál de las tres está: si se une, lo que se cierra siendo una vale para la otra."""
    dicho = [*M.SE_UNEN, *M.SE_LEEN_JUNTAS, *M.NUNCA_SE_UNEN]
    assert sorted(dicho) == sorted({*POR_PREFIJO.values(), *ETIQUETA_DE.values()})


def test_lo_que_llega_de_una_fundida_no_avisa_otra_vez_de_lo_mismo(mundo):
    """Que «oculto» dice en secreto que El Cuervo teme al mar ya consta en el hecho de El Cuervo, hoy unido al de Dora."""
    corregir(mundo, "fusionar", [CUERVO], {"superviviente": DORA, "revela_identidad": True})

    def suyos():
        return sorted(leer(mundo, lambda b: [a["id"] for a in avisos_para(b, clasificador(b)) if a["clase"] == "nivel"]))
    antes = suyos()
    publicar(mundo, lote_cuervo("tarde"))
    assert antes and suyos() == antes


@pytest.mark.parametrize("nombre", [*(n for n in OPERACIONES if n != "migrar_claves"), *DE_EVENTOS])
def test_el_alcance_de_deshacer_dice_todo_lo_que_cambia_y_no_escribe(mundo, nombre):
    deshacer = {**OPERACIONES, **DE_EVENTOS}[nombre](mundo, nombre)
    for l in posteriores():
        assert mundo.publish(*l.lote()).state != "rechazado"
    antes = mundo.almacen.volcado(V)
    correccion = max(nodos(mundo, M.CORRECCION), key=lambda r: r["revision"])
    a = mundo.alcance_de_deshacer(V, correccion["id"])
    assert mundo.almacen.volcado(V) == antes and a.codigo is None
    deshacer()
    dichos, despues = {(e.etiqueta, e.id): e for e in a.elementos}, mundo.almacen.volcado(V)
    cambian = {k for k in antes.keys() | despues.keys() if k[0] in ETIQUETA_DE.values() and antes.get(k) != despues.get(k)}
    assert cambian and cambian <= dichos.keys()
    for k in cambian:
        for r in (antes.get(k), despues.get(k)):
            assert r is None or (r["nivel"] in dichos[k].niveles and r["ambito_id"] in dichos[k].ambitos), k
    for (etiqueta, i) in antes.keys() | despues.keys():
        if etiqueta == M.APOYO and antes.get((etiqueta, i)) != despues.get((etiqueta, i)):
            assert {(M.AFIRMACION, v[(etiqueta, i)]["afirmacion_id"]) for v in (antes, despues) if (etiqueta, i) in v} <= dichos.keys()
    with pytest.raises(NoAplicable):
        mundo.alcance_de_deshacer(V, derive_id("cor", V, "no consta"))


def test_lo_que_llega_a_una_absorbida_secreta_no_delata_la_fusion(mundo):
    OPERACIONES["reclasificar"](mundo, "1")
    OPERACIONES["ocultar_entidad"](mundo, "2")
    deshacer = OPERACIONES["fusionar"](mundo, "3")
    antes = vistas(mundo)
    publicar(mundo, lote_cuervo("tarde", alias="la Sombra"))
    despues = vistas(mundo)
    for quien in ("ana", "bruno", "hermana"):
        for que in (M.NOMBRE, M.DESCRIPCION, M.AFIRMACION, M.PARTICIPACION, M.EQUIVALENCIA, "avisos"):
            de_dora = [[x for x in v[quien][que] if DORA in str(x)] for v in (antes, despues)]
            assert de_dora[0] == de_dora[1], (quien, que)
    assert [n["nivel"] for n in nodos(mundo, M.NOMBRE, titular_id=DORA) if n["texto"] == "la Sombra"] == ["secreto"]
    deshacer()                                               # sin la fusión, su nivel es el de su fuente
    assert [n["nivel"] for n in nodos(mundo, M.NOMBRE, titular_id=CUERVO) if n["texto"] == "la Sombra"] == ["partida"]


def test_deshacer_tras_cambiar_la_formula_de_la_clave(mundo, monkeypatch):
    """La migración cambia de verdad todas las claves entre la corrección y su deshacer."""
    from s9k_integracion.escritor import identidad
    antes = vistas(mundo)
    deshacer = [OPERACIONES[n](mundo, n) for n in ("fusionar", "editar", "separar")]
    corregidas = vistas(mundo)
    original = identidad.claves_de
    monkeypatch.setattr(identidad, "claves_de", lambda c, a, nota=None: tuple(f"otra-{k}" for k in original(c, a, nota)))
    _migrar(mundo, "")
    assert vistas(mundo) == corregidas and all(r["clave_logica"].startswith("otra-") for r in nodos(mundo, M.AFIRMACION)
                                               if r.get("clave_logica"))
    # Un apoyo guarda la clave con que se ingirió, así que la reingesta es la prueba de que se sigue encontrando todo.
    for d in (None, *reversed(deshacer)):
        if d:
            d()
        for l in mundo.lotes:
            r = mundo.publish(*l.lote())
            assert r.state != "rechazado" and r.claims_written == 0, r
    for q, v in vistas(mundo).items():
        for k in v:
            assert v[k] == antes[q][k], (q, k)


def test_deshacer_que_choca_con_algo_posterior_se_rechaza_sin_escribir(mundo):
    OPERACIONES["separar"](mundo, "1")
    menor, = nodos(mundo, M.ENTIDAD, separada_de=DORA)
    l = Lote("nueva", ambito=P1, nivel="partida", doc="nueva")
    e = l.frase("Dora la menor ríe")
    l.afirma(l.entidad("Dora la menor", e), "rie", "poco", e)                    # por su nombre: otra entidad para el motor
    b, chunks = l.lote()
    texto = b.model_dump_json().replace(ent("Dora la menor"), menor["id"])       # y una vez enlazada con la separada
    assert mundo.publish(type(b).model_validate_json(texto), chunks).state == "publicado"
    antes = mundo.almacen.volcado(V)
    r = corregir(mundo, "deshacer", [DORA], estado="rechazado", undo_of=derive_id("cor", V, "separar", "1"))
    assert codigos(r) == {"CORRECCION_NO_APLICABLE"} and mundo.almacen.volcado(V) == antes


# ----------------------------------------------------------------- eventos, versiones y avisos
def test_lugar_y_fecha_de_otra_fuente_con_su_clasificacion_y_aviso_de_lo_contradictorio(mundo):
    antes = vistas(mundo)
    publicar(mundo, lote_cuervo("lugar", "secreto", "el Tuerto", lugar=True))
    evento, = nodos(mundo, M.EVENTO, id=BODA)
    assert not evento.get("tiempo") and not evento.get("lugar_id")
    detalles = nodos(mundo, M.EVENTO, detalle_de=BODA)
    assert sorted((bool(d.get("tiempo")), bool(d.get("lugar_id")), d["nivel"]) for d in detalles) == \
        [(False, True, "secreto"), (True, False, "secreto")]
    assert {q: vistas(mundo)[q] for q in ("ana", "bruno")} == {q: antes[q] for q in ("ana", "bruno")}
    otro = lote_cuervo("otro", alias="el Cojo", lugar=True)
    otro.eventos[0]["time"] = {**EN_1204, "start": "1210", "original_text": "en 1210"}
    # La fecha pública se publica: no hacerlo delataría la secreta. Quien ve las dos recibe el aviso.
    publicar(mundo, otro)
    aviso, = nodos(mundo, M.AVISO, clase="contradiccion")
    assert (aviso["nivel_publicado"], aviso["nivel_fuente"], "1210" in aviso["propuesto"]) == ("secreto", "partida", True)
    assert ["1210" in e[3] for e in vistas(mundo)["bruno"][M.EVENTO] if e[3]] == [True]
    assert not vistas(mundo)["bruno"]["avisos"] and aviso["id"] in vistas(mundo)["clasifica"]["avisos"]
    assert len(nodos(mundo, M.EVENTO, entidad_id=BODA)) == 4                        # el lugar es el mismo; las fechas, dos
    antes = mundo.almacen.volcado(V)
    publicar(mundo, otro)
    assert mundo.almacen.volcado(V) == antes
    # Una persona lo resuelve, con su firma: deja lo publicado, y la misma fuente no vuelve a avisar.
    de_nivel = nodos(mundo, M.AVISO, clase="nivel")[0]["id"]
    for ident, autor, motivo in ((aviso["id"], " ", "m"), (aviso["id"], "d", ""), ("no-existe", "d", "m"), (de_nivel, "d", "m")):
        with pytest.raises(NoAplicable, match="AVISO_NO_APLICABLE"):
            mundo.resolver_aviso(V, ident, autor=autor, motivo=motivo)
    assert mundo.almacen.volcado(V) == antes
    evento = nodos(mundo, M.EVENTO, entidad_id=BODA)
    assert mundo.resolver_aviso(V, aviso["id"], autor="dirección", motivo="fue en 1204").state == "publicado"
    traza, = nodos(mundo, M.MIGRACION, clase="aviso_resuelto")
    assert (traza["aviso_id"], traza["autor"], traza["motivo_es"]) == (aviso["id"], "dirección", "fue en 1204")
    assert aviso["id"] not in vistas(mundo)["clasifica"]["avisos"] and nodos(mundo, M.EVENTO, entidad_id=BODA) == evento
    antes = mundo.almacen.volcado(V)
    mundo.resolver_aviso(V, aviso["id"], autor="dirección", motivo="otra vez")
    publicar(mundo, otro)
    assert mundo.almacen.volcado(V) == antes


def _version(esc, rev, *hechos, nivel="partida"):  # noqa: F811
    l = Lote(f"v{rev}", ambito=P1, nivel=nivel, doc="diario", revision=rev)
    for texto, valor, auto in hechos:
        e = l.frase(texto)
        l.afirma(l.referir(esc.ana), "guarda", valor, e, auto=auto)
    return publicar(esc, l)


def estados(esc):  # noqa: F811
    return {r["contenido"].split('"original_text": "')[1].split('"')[0]: r["estado"] for r in nodos(esc, M.AFIRMACION, predicado_codigo="guarda")}


def test_lo_pendiente_de_revision_en_la_version_nueva_no_retira_lo_anterior(mundo):
    _version(mundo, 1, ("Ana guarda la llave", "la llave", True), ("Ana guarda el anillo", "el anillo", True))
    antes = vistas(mundo)["bruno"][M.AFIRMACION]
    r = _version(mundo, 2, ("Ana guarda aún la llave", "la llave", False))
    assert r.claims_superseded == 1 and estados(mundo) == {"la llave": "vigente", "el anillo": "reemplazada"}
    llave = next(x for x in antes if "la llave" in x[2])
    assert llave in vistas(mundo)["bruno"][M.AFIRMACION]
    _version(mundo, 2, ("Ana guarda aún la llave", "la llave", True))                # se acepta: la sostiene la nueva
    assert estados(mundo)["la llave"] == "vigente" and not nodos(mundo, M.DOCUMENTO, id=derive_id("doc", V, "diario"))[0].get("en_revision")
    _version(mundo, 3, ("Ana guarda el mapa", "el mapa", True))
    assert estados(mundo) == {"la llave": "reemplazada", "el anillo": "reemplazada", "el mapa": "vigente"}


def test_una_version_mas_restrictiva_no_retira_ni_oculta_y_solo_una_persona_reclasifica(mundo):
    doc = derive_id("doc", V, "diario")
    _version(mundo, 1, ("Ana guarda la llave", "la llave", True))
    antes = vistas(mundo)
    _version(mundo, 2, ("Ana guarda el anillo", "el anillo", True), nivel="secreto")
    despues = vistas(mundo)
    assert {q: despues[q] for q in ("ana", "bruno", "hermana")} == {q: antes[q] for q in ("ana", "bruno", "hermana")}
    assert nodo(mundo, M.DOCUMENTO, doc)["nivel"] == "partida" and estados(mundo) == {"la llave": "vigente", "el anillo": "vigente"}
    assert len(despues["clasifica"]["avisos"]) == len(antes["clasifica"]["avisos"]) + 1
    corregir(mundo, "cambiar_visibilidad", [doc], {"nivel": "secreto"})
    d = nodo(mundo, M.DOCUMENTO, doc)
    assert (d["nivel"], d["revision"], d.get("ultima_revision")) == ("secreto", 2, None)
    assert estados(mundo) == {"la llave": "reemplazada", "el anillo": "vigente"}
    corregir(mundo, "deshacer", [doc], undo_of=derive_id("cor", V, "cambiar_visibilidad", "1"))
    assert {q: v for q, v in vistas(mundo).items() if q != "clasifica"} == {q: v for q, v in antes.items() if q != "clasifica"}
    _version(mundo, 3, ("Ana guarda el mapa", "el mapa", True))                      # una versión abierta reemplaza a las dos
    assert estados(mundo) == {"la llave": "reemplazada", "el anillo": "reemplazada", "el mapa": "vigente"}


def test_quien_dirige_otra_partida_no_recibe_avisos_de_esta(esc):  # noqa: F811
    l = Lote("s", nivel="secreto", doc="s")
    l.entidad("Dora", l.frase("Dora acecha"))
    publicar(esc, l)
    l = Lote("p", ambito=P1, nivel="general", doc="p")
    l.entidad("Dora", l.frase("Dora canta en la taberna"))
    publicar(esc, l)
    assert nodos(esc, M.AVISO)
    assert leer(esc, lambda b: [bool(_vista(b, clasificador(b, a), esc.almacen.volcado(V))["avisos"]) for a in (P1, P2)]) == [True, False]


def test_un_participante_se_ve_si_se_ve_la_fuente_que_lo_coloca_en_el_evento(mundo):
    """El evento y la afirmación son conocidos; que alguien estuvo allí solo lo dice una fuente secreta."""
    publicar(mundo, _con_testigo("conocido", "partida", participa=False))
    antes = vistas(mundo)
    assert antes["bruno"][M.PARTICIPACION] and antes["bruno"][M.CONTRADICCION]
    publicar(mundo, _con_testigo("delator", "secreto"))
    despues = vistas(mundo)
    dora = [p for p in despues["clasifica"][M.PARTICIPACION] if p[1] == DORA]
    assert len(dora) == 1 and all(despues[q] == antes[q] for q in ("ana", "bruno", "hermana"))
    publicar(mundo, _con_testigo("testigo", "partida"))                              # y ahora también una que sí ven
    suya, = [p for p in vistas(mundo)["bruno"][M.PARTICIPACION] if p[1] == DORA]
    todas, = [p for p in vistas(mundo)["clasifica"][M.PARTICIPACION] if p[1] == DORA]
    assert (len(suya[3]), len(todas[3])) == (1, 2)
    corregir(mundo, "separar", [DORA], {"nombre": "la testigo", "tipo": PERSONA, "afirmaciones": [suya[2]], "nombres": []}, n="t")
    nueva, = [e["id"] for e in nodos(mundo, M.ENTIDAD, separada_de=DORA)]
    assert [p[1:3] for p in vistas(mundo)["bruno"][M.PARTICIPACION] if p[2] == suya[2]] == [(nueva, suya[2])]


def test_dos_participantes_que_eran_la_misma_persona_salen_una_vez_y_su_contradiccion_no_se_duplica(mundo):
    publicar(mundo, _con_testigo("uno", "partida"))
    publicar(mundo, _con_testigo("dos", "partida", quien="El Cuervo"))
    suelta, contra = (Lote(n, ambito=P1, nivel="partida", doc=n) for n in ("suelta", "contra"))
    for l, quien in ((suelta, "Dora"), (contra, "El Cuervo")):
        e = l.frase(f"{quien} dice sí y no")
        x = l.entidad(quien, e)
        dichos = [l.afirma(x, "dice", v, e, clave=f"{quien}-{v}") for v in ("sí", "no")]
    contra.contras.append({"contradiction_id": derive_id("ctr", V, "x"), "claim_ids": dichos, "kind": "incompatibles", "note_es": "x"})
    for l in (suelta, contra):
        publicar(mundo, l)
        mundo.lotes.append(l)
    OPERACIONES["fusionar"](mundo, "1")
    testigos = [p for p in vistas(mundo)["bruno"][M.PARTICIPACION] if "ve" in nodo(mundo, M.AFIRMACION, p[2])["predicado_codigo"].split("_")]
    assert [(p[1], len(p[3])) for p in testigos] == [(DORA, 2)]
    reingerir(mundo)


def _con_testigo(nombre, nivel, participa=True, quien="Dora"):
    l = Lote(nombre, ambito=P1, nivel=nivel, doc=nombre)
    e = l.frase(f"{quien} vio la boda")
    d, boda = l.entidad(quien, e), l.entidad("la boda", e, is_event=True)
    c = l.afirma(d, "ve", boda, e, clave=nombre)
    if participa:
        l.eventos.append({"event_id": boda, "evidence_ids": [e], "claim_ids": [c], "decision": l.claims[0]["decision"],
                          "participants": [{"entity_id": d, "role": {**ROL, "code": "testigo"}, "claim_id": c}]})
    return l


@pytest.mark.parametrize("nombres", [("editar",), ("fusionar", "editar"), ("editar", "fusionar")], ids="+".join)
def test_otra_fuente_de_lo_corregido_no_sostiene_la_version_humana(mundo, nombres):
    for n in nombres:
        OPERACIONES[n](mundo, n)
    humana, = nodos(mundo, M.AFIRMACION, polaridad="negativa")
    antes = nodos(mundo, M.APOYO, afirmacion_id=humana["id"])
    publicar(mundo, lote_cuervo("eco"))
    if "fusionar" in nombres:                                # también dicho ya con el nombre de la superviviente
        l = Lote("dora-roba", ambito=P1, nivel="partida", doc="dora-roba")
        l.afirma(l.referir(DORA), "roba", "monedas", l.frase("Dora roba monedas"))
        assert mundo.publish(*l.lote()).claims_written == 0
    assert antes and nodos(mundo, M.APOYO, afirmacion_id=humana["id"]) == antes


def test_un_hecho_nuevo_se_situa_respecto_a_lo_publicado_no_a_los_ids_de_su_lote(mundo):
    l = lote_cuervo("eco")
    va = next(c["claim_id"] for c in l.claims if c["predicate"]["code"] == "va_a")
    l.afirma(CUERVO, "duerme", "mucho", next(iter(l.evs)), valid_time={
        "precision": "relativa", "relation": "despues", "relative_to_id": va, "original_text": "tras la boda"})
    publicar(mundo, l)
    duerme, = nodos(mundo, M.AFIRMACION, predicado_codigo="duerme")
    boda, = nodos(mundo, M.AFIRMACION, predicado_codigo="va_a", sujeto_id=CUERVO)
    assert boda["id"] in duerme["referidos"] and va != boda["id"]


def test_listar_da_todo_lo_de_una_boveda_en_la_misma_transaccion(mundo):
    por_etiqueta, revision = mundo.almacen.leer_con(V, lambda tx: ({e: tx.listar(e) for e in M.ETIQUETAS}, tx.leer(M.BOVEDA, [V])))
    assert {(e, r["id"]): r for e, rs in por_etiqueta.items() for r in rs} == mundo.almacen.volcado(V) and len(revision) == 1


@pytest.mark.parametrize("cambia", ["su texto", "su región", "su sitio", "no viene"])
def test_un_fragmento_publicado_no_se_vuelve_a_publicar_con_otro_texto(esc, cambia):  # noqa: F811
    """La misma versión leída de otra manera, con los mismos ids: se rechaza entera, sin decir qué texto era. Releída igual, no cambia nada."""
    def lote(frase="Ana guarda la llave", plano="Plano del sótano", antes="Bruma es un puerto"):
        l = Lote("a", doc="leído")
        l.frase(antes, citada=False)
        e = l.frase(frase)
        l.region(plano, None)
        l.afirma(l.entidad("Ana", e), "guarda", "algo", e)
        return l
    assert esc.publish(*lote().lote()).state == "publicado"
    antes = esc.almacen.volcado(V)
    assert esc.publish(*lote().lote()).state == "publicado" and esc.almacen.volcado(V) == antes
    otro = lote(**{"su texto": {"frase": "Ana guarda la nave"}, "su región": {"plano": "Plano del sobrado"}}.get(cambia, {}))
    b, chunks = otro.lote()
    suyo = otro.frases[1]["id"]
    if cambia == "su sitio":
        c = chunks[suyo]
        chunks[suyo] = c.model_copy(update={"char_start": c.char_start + 1, "char_end": c.char_end + 1})
        for e in b.evidences:
            if e.char_start is not None:
                e.char_start, e.char_end = e.char_start + 1, e.char_end + 1
    elif cambia == "no viene":
        viejo = Lote("viejo", ambito=None, nivel=None, version="1.1.0", doc="leído")
        viejo.frase("Bruma es un puerto", citada=False)
        viejo.entidad("Ana", viejo.frase("Ana guarda la nave"))
        b, chunks = viejo.lote()[0], None
    r = esc.publish(b, chunks)
    assert (r.state, [(x.code, x.object_id) for x in r.rejected]) == ("rechazado", [("FRAGMENTO_DISTINTO", suyo)])
    assert "Ana" not in r.rejected[0].message_es and esc.almacen.volcado(V) == antes


def test_un_id_de_evidencia_repetido_con_otra_cita_es_otra_evidencia(esc):  # noqa: F811
    def lote(quien):
        l = Lote("a")
        e = l.frase("Ana guarda la llave y Ana teme al mar")
        ana = l.entidad("Ana", e)
        l.afirma(ana, *(("guarda", "la llave") if quien == 1 else ("teme", "al mar")), e, clave=str(quien))
        b, chunks = l.lote()
        ev, = b.evidences
        ev.quote, ev.char_start, ev.char_end = ("Ana guarda la llave", 0, 19) if quien == 1 else ("Ana teme al mar", 22, 37)
        return b, chunks
    for n in (1, 2):
        assert esc.publish(*lote(n)).state == "publicado"
    citas = {e["id"]: e["cita"] for e in nodos(esc, M.EVIDENCIA)}
    assert {(r["predicado_codigo"], citas[a["evidencia_id"]]) for r in nodos(esc, M.AFIRMACION)
            for a in nodos(esc, M.APOYO, afirmacion_id=r["id"])} == {("guarda", "Ana guarda la llave"), ("teme", "Ana teme al mar")}


# ----------------------------------------------------------------- una clave antigua que hoy tiene otra afirmación
def dos_temen(esc):  # noqa: F811
    """Dora y El Cuervo temen al mar, cada uno en su documento."""
    esc.ana, esc.bruno = base_partida(esc)
    res = []
    for n, quien in (("dora", "Dora"), ("cuervo", "El Cuervo")):
        l = Lote(n, ambito=P1, nivel="partida", doc=n)
        e = l.frase(f"{quien} teme al mar")
        res += [l, l.afirma(l.entidad(quien, e), "teme", "al mar", e)]
        publicar(esc, l)
    esc.lotes = res[::2]
    return res


def citas(esc, afirmacion):  # noqa: F811
    return sorted(nodo(esc, M.EVIDENCIA, a["evidencia_id"])["cita"] for a in nodos(esc, M.APOYO, afirmacion_id=afirmacion))


@pytest.mark.parametrize("op", ["editar", "separar"])
def test_la_fuente_de_lo_corregido_no_acaba_en_la_afirmacion_que_hereda_su_clave(esc, op):  # noqa: F811
    _, dora, cuervo, otra = dos_temen(esc)
    corregir(esc, op, [dora if op == "editar" else DORA], {"cambios": {"polarity": "negativa"}} if op == "editar" else {
        "nombre": "Nueva", "tipo": PERSONA, "afirmaciones": [dora]})
    corregir(esc, "fusionar", [CUERVO], {"superviviente": DORA, "revela_identidad": True})
    reingerir(esc)
    assert (citas(esc, dora), citas(esc, otra)) == (["Dora teme al mar"], ["El Cuervo teme al mar"])
    esc.retirar_fuente(V, cuervo.doc, autor="d", motivo="m")
    assert nodo(esc, M.AFIRMACION, otra)["estado"] == "reemplazada"                    # nadie más la decía


def test_separar_fusionar_migrar_y_deshacer_deja_cada_cita_en_lo_suyo(esc):  # noqa: F811
    _, dora, _, otra = dos_temen(esc)
    corregir(esc, "separar", [CUERVO], {"nombre": "Nueva", "tipo": PERSONA, "afirmaciones": [otra]})
    corregir(esc, "fusionar", [DORA], {"superviviente": CUERVO, "revela_identidad": True})
    _migrar(esc, "")
    corregir(esc, "deshacer", [DORA], undo_of=derive_id("cor", V, "fusionar", "1"))
    reingerir(esc)
    assert (citas(esc, dora), citas(esc, otra)) == (["Dora teme al mar"], ["El Cuervo teme al mar"])


def test_deshacer_una_separacion_no_cuelga_nada_de_una_entidad_fundida_despues(esc):  # noqa: F811
    _, _, _, otra = dos_temen(esc)
    corregir(esc, "separar", [CUERVO], {"nombre": "Nueva", "tipo": PERSONA, "afirmaciones": [otra]})
    corregir(esc, "fusionar", [CUERVO], {"superviviente": DORA, "revela_identidad": True})
    r = corregir(esc, "deshacer", [CUERVO], undo_of=derive_id("cor", V, "separar", "1"), estado="rechazado")
    assert "deshazla antes" in r.rejected[0].message_es


def test_cambiar_el_nivel_de_una_cita_no_duplica_la_descripcion(mundo):  # noqa: F811
    cita, = nodos(mundo, M.DESCRIPCION, titular_id=CUERVO, nivel="partida")[0]["evidencias"]
    corregir(mundo, "cambiar_visibilidad", [cita], {"nivel": "secreto"})
    antes = vistas(mundo)
    for l in mundo.lotes:
        mundo.publish(*l.lote())
    assert vistas(mundo) == antes


# ----------------------------------------------------------------- un documento que vuelve a un contenido anterior (A→B→A)
def _revision(rev, contenido, *hechos, total=None):
    """`contenido`: el mismo hash en dos revisiones, con otros `chunk_id` y `claim_id`. `total`: quedan fragmentos por leer."""
    l = Lote(f"r{rev}-{total}", ambito=P1, nivel="partida", doc="vuelve", revision=rev, contenido=contenido)
    for cosa in hechos:
        e = l.frase(f"Ana guarda {cosa}")
        l.afirma(l.entidad("Ana", e), "guarda", cosa, e)
    lote, chunks = l.lote()
    if total:
        chunks = {i: c.model_copy(update={"chunk_count": total}) for i, c in chunks.items()}
    return l, lote, chunks


def test_volver_a_un_contenido_anterior_es_otra_version_y_no_se_da_por_leida(esc):  # noqa: F811
    for rev, contenido, hechos in ((1, "A", ("la llave", "el anillo")), (2, "B", ("el mapa",))):
        assert esc.publish(*_revision(rev, contenido, *hechos)[1:]).state == "publicado"
    assert estados(esc) == {"la llave": "reemplazada", "el anillo": "reemplazada", "el mapa": "vigente"}
    r = esc.publish(*_revision(3, "A", "la llave", total=2)[1:])                     # falta un fragmento de la revisión 3
    assert r.claims_superseded == 0
    assert estados(esc) == {"la llave": "vigente", "el anillo": "reemplazada", "el mapa": "vigente"}
    assert esc.publish(*_revision(3, "A", "la llave", "el anillo")[1:]).claims_superseded == 1
    assert estados(esc) == {"la llave": "vigente", "el anillo": "vigente", "el mapa": "reemplazada"}


@pytest.mark.parametrize("pieza", ["fragmento", "cita"])
def test_lo_que_una_persona_oculto_sigue_oculto_si_el_mismo_texto_vuelve_en_otra_revision(esc, pieza):  # noqa: F811
    l, *lote = _revision(1, "A", "la llave", "el anillo")
    assert esc.publish(*lote).state == "publicado"
    oculto = l.frases[0]["id"] if pieza == "fragmento" else next(iter(l.evs))
    corregir(esc, "cambiar_visibilidad", [oculto], {"nivel": "secreto"})
    assert esc.publish(*_revision(2, "B", "el mapa")[1:]).state == "publicado"
    l, *lote = _revision(3, "A", "la llave", "el anillo")
    assert esc.publish(*lote).state == "publicado"
    llave, anillo = l.evs
    assert [nodo(esc, M.EVIDENCIA, i)["nivel"] for i in (llave, anillo)] == ["secreto", "partida"]
    assert nodo(esc, M.FRAGMENTO, l.frases[0]["id"])["nivel"] == ("secreto" if pieza == "fragmento" else "partida")
    d = nodo(esc, M.DOCUMENTO, l.doc)                         # lo demás sigue su curso: el documento no se oculta entero
    assert (d["nivel"], d["revision"], d.get("ultima_version")) == ("partida", 3, None)
