"""Escritor canónico (B06): casos de la propuesta 1.2.0 con persistencia. Cada prueba protege una regla y
se pone roja con su mutación. `almacen` es el de memoria (planificación pura) y, si hay servidor de
pruebas, también Neo4j real: las mismas afirmaciones en ambos."""
from __future__ import annotations

import pytest

from s9k_contrato.comun import NivelVisibilidad
from s9k_contrato.ids import derive_id, sesion_id
from s9k_contrato.publicacion import Correction, Destinatario
from s9k_contrato.validacion import pendientes_del_escritor, validar_lote
from s9k_contrato.web import AccesoBoveda, Permiso, TopeSesion

from escritor_fabrica import CAMPANA, P1, P2, R, RAIZ, T0, V, Lote, Reloj, elemento, ent, grupo, membresia, revelacion, sesion
from s9k_integracion.escritor import EscritorCanonico, modelo as M
from s9k_integracion.escritor.contexto import NoAplicable
from s9k_integracion.escritor.estado import Borrador
from s9k_integracion.escritor.lectura import (
    avisos_para,
    contexto_lector,
    contradicciones_para,
    estado_de,
    estado_para,
    eventos_para,
    evidencias_para,
    nombres_para,
    participantes_para,
    tipo_para,
    ver_afirmacion,
    visible,
)


# ----------------------------------------------------------------- apoyo
@pytest.fixture
def esc(almacen):
    e = EscritorCanonico(almacen, Reloj())
    for a, n in ((RAIZ, "Bóveda"), (CAMPANA, "Campaña"), (P1, "Partida 1"), (P2, "Partida 2")):
        assert e.registrar_ambito(a, n, "direccion").state == "publicado"
    return e


def publicar(esc, lote, estado="publicado", **kw):
    r = esc.publish(*lote.lote(**kw))
    assert r.state == estado, r.rejected
    return r


def nodos(esc, etiqueta, **filtro):
    return [r for (e, _), r in esc.almacen.volcado(V).items() if e == etiqueta and all(r.get(k) == v for k, v in filtro.items())]


def nodo(esc, etiqueta, ident):
    return esc.almacen.volcado(V)[(etiqueta, ident)]


def codigos(r):
    return {x.code for x in r.rejected}


def leer(esc, f):
    return esc.almacen.leer_con(V, lambda tx: f(Borrador(tx)))


def jugador(b, ambito, personaje, tope):
    pertenencias = [i for i in [*ambito.cadena, ambito.ambito_id] if i != R]
    return contexto_lector(b, ambito.ambito_id, usuario_id=derive_id("usr", V, "u"), acceso_boveda=AccesoBoveda.miembro,
                           pertenencias=pertenencias, personaje_activo_id=personaje,
                           topes={ambito.ambito_id: TopeSesion(estado="valor", valor=tope)})


def ve(esc, afirmacion, personaje, tope=99, ambito=P1):
    return leer(esc, lambda b: ver_afirmacion(b, afirmacion, jugador(b, ambito, personaje, tope))).visible


def corregir(esc, op, objetivos, payload=None, n="1", estado="publicado", **kw):
    r = esc.apply_correction(Correction(schema_version="1.2.0", correction_id=derive_id("cor", V, op, n), vault_id=V, op=op,
                                        target_ids=objetivos, payload=payload or {}, reason_es="prueba", author="direccion",
                                        created_at=T0, **kw))
    assert r.state == estado, r.rejected
    return r


def base_partida(esc, ambito=P1, sesiones=(3, 7, 9)):
    """Ana y Bruno, personajes visibles en la bóveda, y las sesiones de la partida."""
    l = Lote("personajes", doc="personajes")
    e = l.frase("Ana y Bruno viajan juntos")
    ana, bruno = l.entidad("Ana", e), l.entidad("Bruno", e)
    publicar(esc, l)
    for o in sesiones:
        assert esc.registrar_sesion(sesion(ambito, o, [ana, bruno], compartida=True)).state == "publicado"
    return ana, bruno


def secreto_en(esc, ana, nombre="secreto", ambito=P1, nivel="secreto", orden=3, cosa="la llave de plata"):
    l = Lote(nombre, ambito=ambito, nivel=nivel, sesion=orden, doc=nombre)
    e = l.frase(f"Ana guarda {cosa}")
    c = l.afirma(l.referir(ana), "guarda", cosa, e)
    publicar(esc, l)
    return c


# ----------------------------------------------------------------- rechazo, transacción e idempotencia
def test_lote_invalido_o_sin_fragmentos_se_rechaza_sin_escribir(esc):
    antes = esc.almacen.volcado(V)
    l = Lote()
    e = l.frase("Ana vive en Bruma")
    l.afirma(l.entidad("Ana", e), "vive_en", l.entidad("Bruma", e), e)
    b, chunks = l.lote()
    assert codigos(esc.publish(b)) == {"FRAGMENTOS_AUSENTES"}
    assert "FRAGMENTOS_AUSENTES" in codigos(esc.publish(b, {}))
    roto = b.model_copy(deep=True)
    roto.claims[0].subject_id = derive_id("ent", "otra-boveda", "x")
    r = esc.publish(roto, chunks)
    assert r.state == "rechazado" and "AISLAMIENTO_BOVEDA" in codigos(r) and r.confirmed_chunk_ids == []
    assert esc.almacen.volcado(V) == antes


def test_un_fragmento_procesado_no_proporcionado_rechaza_el_lote(esc):
    l = Lote()
    e = l.frase("Ana vive en Bruma")
    l.frase("Nada que contar", citada=False)
    l.entidad("Ana", e)
    b, chunks = l.lote()
    del chunks[l.frases[1]["id"]]
    assert codigos(esc.publish(b, chunks)) == {"FRAGMENTOS_AUSENTES"}


def test_reingesta_no_escribe_nada_y_otro_lote_con_lo_mismo_consolida(esc):
    def lote(nombre, doc):
        l = Lote(nombre, doc=doc)
        e = l.frase("Ana vive en Bruma desde niña")
        l.afirma(l.entidad("Ana", e), "vive_en", l.entidad("Bruma", e), e)
        return l
    r = publicar(esc, lote("l1", "d1"))
    assert (r.entities_created, r.claims_written, len(r.confirmed_chunk_ids)) == (2, 1, 1)
    antes = esc.almacen.volcado(V)
    r2 = publicar(esc, lote("l1", "d1"))
    assert (r2.claims_written, r2.claims_unchanged, r2.graph_revision) == (0, 1, r.graph_revision)
    assert esc.almacen.volcado(V) == antes
    publicar(esc, lote("l2", "d2"))                               # otra fuente, otro claim_id: misma proposición
    a, = nodos(esc, M.AFIRMACION)
    assert a["id"] == derive_id("clm", V, "l1-0")                 # el id canónico es el del primer lote
    assert a["clave_logica_version"] == 2 and a["instrucciones_version"] == "inst-1"
    assert {x["afirmacion_lote_id"] for x in nodos(esc, M.APOYO)} == {derive_id("clm", V, "l1-0"), derive_id("clm", V, "l2-0")}


def test_un_fallo_a_mitad_no_deja_nada(esc):
    antes = esc.almacen.volcado(V)
    l = Lote()
    l.entidad("Ana", l.frase("Ana vive en Bruma"))
    esc.almacen.fallar = True
    with pytest.raises(Exception, match="fallo después de escribir"):
        esc.publish(*l.lote())
    esc.almacen.fallar = False
    assert esc.almacen.volcado(V) == antes
    publicar(esc, l)


def test_solo_se_publica_lo_aceptado(esc):
    l = Lote()
    e = l.frase("Ana vive en Bruma")
    ana = l.entidad("Ana", e)
    l.afirma(ana, "vive_en", l.entidad("Bruma", e), e, auto=False)
    r = publicar(esc, l)
    assert nodos(esc, M.AFIRMACION) == [] and r.objects_pending_review == 1


# ----------------------------------------------------------------- ámbitos (caso A)
def test_a_partidas_hermanas_no_comparten_nada_y_lo_general_si(esc):
    ana, _ = base_partida(esc)
    ids = []
    for a in (P1, P2):                                            # misma frase y mismo claim_id en dos partidas
        l = Lote(f"en-{a.ambito_id[-4:]}", ambito=a, nivel="partida", doc=f"doc-{a.ambito_id[-4:]}")
        e = l.frase("Ana manda la guardia")
        l.afirma(l.referir(ana), "manda", "la guardia", e, clave="igual")
        publicar(esc, l)
    afs = nodos(esc, M.AFIRMACION)
    assert len(afs) == 2 and {x["ambito_id"] for x in afs} == {P1.ambito_id, P2.ambito_id}
    ids = {x["ambito_id"]: x["id"] for x in afs}
    assert ve(esc, ids[P1.ambito_id], ana, ambito=P1) and not ve(esc, ids[P1.ambito_id], ana, ambito=P2)
    assert ve(esc, ids[P2.ambito_id], ana, ambito=P2)


def test_a_una_entidad_de_la_hermana_no_se_usa_ni_se_fusiona(esc):
    l = Lote("p1", ambito=P1, nivel="partida")
    cuervo = l.entidad("Cuervo", l.frase("Cuervo acecha"))
    publicar(esc, l)
    l = Lote("p2", ambito=P2, nivel="partida", doc="d2")
    e = l.frase("Dora es Cuervo y teme al mar")
    dora = l.entidad("Dora", e)
    l.referir(cuervo)
    l.opera("fusionar", [dora, cuervo], e, resultado=dora)
    c = l.afirma(dora, "teme_a", "el mar", e)
    r = publicar(esc, l, "parcial")
    assert codigos(r) == {"AISLAMIENTO_AMBITO"} and c in {x.object_id for x in r.rejected}
    l = Lote("p2b", ambito=P2, nivel="partida", doc="d3")
    e = l.frase("Cuervo teme al mar")
    l.afirma(l.referir(cuervo), "teme_a", "el mar", e)
    assert codigos(publicar(esc, l, "parcial")) == {"AISLAMIENTO_AMBITO"}
    assert nodo(esc, M.ENTIDAD, cuervo)["estado"] == "vigente" and nodos(esc, M.AFIRMACION) == []
    eva = Lote("eva", ambito=P2, nivel="partida", doc="d4")         # tampoco una persona fusiona hermanas
    ident = eva.entidad("Eva", eva.frase("Eva calla"))
    publicar(esc, eva)
    assert codigos(corregir(esc, "fusionar", [ident], {"superviviente": cuervo, "revela_identidad": True}, estado="rechazado")) == {"AISLAMIENTO_AMBITO"}


def test_ambito_no_registrado_o_con_otra_cadena_se_rechaza(esc):
    otro = P1.model_copy(update={"ambito_id": derive_id("amb", V, "p9")})
    corta = P1.model_copy(update={"cadena": [R]})
    for a in (otro, corta):
        l = Lote("x", ambito=a, nivel="partida")
        l.entidad("Ana", l.frase("Ana acecha"))
        assert codigos(publicar(esc, l, "rechazado")) == {"AISLAMIENTO_AMBITO"}
    # La cadena del lector sale del catálogo: no hay parámetro para darla.
    assert leer(esc, lambda b: jugador(b, P1, None, 1).cadena()) == [R, CAMPANA.ambito_id, P1.ambito_id]


def test_cambiar_un_documento_de_ambito_es_una_migracion(esc):
    for a, estado in ((P1, "publicado"), (P2, "rechazado")):
        l = Lote("x", ambito=a, nivel="partida")
        l.entidad("Ana", l.frase("Ana acecha"))
        r = publicar(esc, l, estado)
    assert codigos(r) == {"AISLAMIENTO_AMBITO"}


# ----------------------------------------------------------------- clasificación
@pytest.mark.parametrize("orden", [("secreto", "general"), ("general", "secreto")])
def test_una_fuente_mas_abierta_abre_lo_que_sostiene_y_una_mas_reservada_ni_lo_cierra_ni_se_calla(esc, orden):
    """En los dos órdenes queda lo mismo: el hecho, con el nivel de la fuente menos reservada que lo dice, y el aviso de la otra."""
    for n, nivel in zip("ab", orden):
        l = Lote(n, nivel=nivel, doc=n)
        e = l.frase("Ana guarda la llave")
        l.afirma(l.entidad("Ana", e), "guarda", "la llave", e)
        publicar(esc, l)
    a, = nodos(esc, M.AFIRMACION)
    assert a["nivel"] == "general"
    clave = f"afirmacion|{a['id']}|"
    aviso, = nodos(esc, M.AVISO, elemento_clave=clave)
    assert (aviso["nivel_publicado"], aviso["nivel_fuente"], aviso["estado"]) == ("general", "secreto", "pendiente")

    def ven_el_aviso(*permisos):
        return leer(esc, lambda b: clave in [x["elemento_clave"] for x in avisos_para(b, contexto_lector(
            b, R, usuario_id=derive_id("usr", V, "d"), acceso_boveda=AccesoBoveda.miembro, permisos_por_ambito={R: set(permisos)}))])
    assert ven_el_aviso(Permiso.clasificar, Permiso.dirigir, Permiso.ver_secreto)
    assert not ven_el_aviso() and not ven_el_aviso(Permiso.clasificar)       # sin ver los dos niveles no hay aviso
    corregir(esc, "cambiar_visibilidad", [a["id"]], {"nivel": "general"})
    l = Lote("c", nivel="secreto", doc="c")                                    # ni una tercera fuente lo reabre
    e = l.frase("La llave, la guarda Ana")
    l.afirma(l.entidad("Ana", e), "guarda", "la llave", e)
    publicar(esc, l)
    assert [x["estado"] for x in nodos(esc, M.AVISO, elemento_clave=clave)] == ["resuelto"]
    assert nodo(esc, M.AFIRMACION, a["id"])["nivel"] == "general"
    assert {x["nivel"] for x in nodos(esc, M.EVIDENCIA)} == {"general", "secreto"}   # cada evidencia, la suya
    assert nodos(esc, M.ENTIDAD)[0]["nivel"] == orden[0]             # la entidad no se abre ni se oculta por una cita nueva


@pytest.mark.parametrize("orden", [("secreto", "general"), ("general", "secreto")])
def test_dos_fuentes_en_el_mismo_lote_dan_lo_mismo_que_en_dos(esc, orden):
    l = Lote()
    a, b_ = l.frase("Ana guarda la llave", nivel=orden[0]), l.frase("La llave la guarda Ana", nivel=orden[1])
    ana = l.entidad("Ana", a, b_)
    l.afirma(ana, "guarda", "la llave", a)
    l.afirma(ana, "guarda", "la llave", b_)
    publicar(esc, l)
    aviso, = nodos(esc, M.AVISO, estado="pendiente")
    assert [x["nivel"] for x in nodos(esc, M.AFIRMACION)] == ["general"] == [aviso["nivel_publicado"]] and aviso["nivel_fuente"] == "secreto"


def _vista(b, ctx, volcado):
    """Todo lo que un lector obtiene, ya filtrado, con sus contadores (lo que hará B07)."""
    def filas(etiqueta, *campos):
        return sorted([r["id"], *(r.get(c) for c in campos)] for r in todos[etiqueta] if visible(b, etiqueta, r["id"], ctx))
    ambitos = ctx.cadena()
    todos = {e: [r for (et, _), r in volcado.items() if et == e and r.get("ambito_id") in ambitos]
             for e in (M.DOCUMENTO, M.FRAGMENTO, M.EVIDENCIA, M.ENTIDAD, M.NOMBRE, M.DESCRIPCION, M.EQUIVALENCIA, M.EVENTO,
                       M.AFIRMACION)}
    v = {M.DOCUMENTO: filas(M.DOCUMENTO, "titulo", "revision"), M.FRAGMENTO: filas(M.FRAGMENTO), M.EVIDENCIA: filas(M.EVIDENCIA, "cita"),
         M.ENTIDAD: [[i, tipo_para(b, b.nodo(M.ENTIDAD, i), ctx).code] for i, in filas(M.ENTIDAD)], M.DESCRIPCION: filas(M.DESCRIPCION, "texto", "titular_id"),
         M.EQUIVALENCIA: filas(M.EQUIVALENCIA, "entidades")}
    citas = {(e, r["id"]): evidencias_para(b, r, ctx) for e in (M.ENTIDAD, M.DESCRIPCION, M.EQUIVALENCIA) for r in todos[e]}
    for e in (M.ENTIDAD, M.DESCRIPCION, M.EQUIVALENCIA):
        v[e] = [[*f, citas[e, f[0]]] for f in v[e]]
    v[M.NOMBRE] = sorted([n["id"], n["titular_id"], n["texto"], n["preferido"], n["evidencias"]]
                         for f in v[M.ENTIDAD] for n in nombres_para(b, f[0], ctx))
    v[M.EVENTO] = sorted([r["id"], r["entidad_id"], r.get("lugar_id"), r.get("tiempo"), r["evidencias"]]
                         for f in v[M.ENTIDAD] for r in eventos_para(b, f[0], ctx))
    decisiones = {r["id"]: ver_afirmacion(b, r["id"], ctx) for r in todos[M.AFIRMACION]}
    v[M.AFIRMACION] = sorted((i, estado_para(b, i, ctx), b.nodo(M.AFIRMACION, i)["contenido"], tuple(sorted(d.evidencias_visibles)))
                             for i, d in decisiones.items() if d.visible)
    v[M.PARTICIPACION] = sorted((p["evento_id"], p["entidad_id"], p["afirmacion_id"], p["evidencias"])
                                for ev in v[M.EVENTO] for p in participantes_para(b, ev[0], ctx))
    v[M.CONTRADICCION] = sorted({(r["id"], tuple(r["afirmaciones"]), tuple(r["evidencias"]))
                                 for i, d in decisiones.items() if d.visible for r in contradicciones_para(b, i, ctx)})
    v["avisos"] = [r["id"] for r in avisos_para(b, ctx)]
    return {**v, "contadores": {k: len(x) for k, x in v.items()}}


def test_un_jugador_ve_lo_mismo_antes_y_despues_de_una_fuente_secreta(esc):
    ana, bruno = base_partida(esc)

    def lote(nombre, doc, nivel, frases, revision=1):
        l = Lote(nombre, ambito=P1, nivel=nivel, doc=doc, revision=revision)
        for texto, valor in frases:
            e = l.frase(texto)
            tregua = l.entidad("la tregua", e, is_event=True)
            c = l.afirma(l.referir(ana), "firma", tregua, e, clave=f"{nombre}-{valor}")
            l.afirma(ana, "guarda", valor, e)
            l.eventos.append({"event_id": tregua, "evidence_ids": [e], "claim_ids": [c], "decision": l.claims[0]["decision"],
                              "participants": [{"entity_id": ana, "role": {"code": "firmante", "label_es": "firmante"}, "claim_id": c}]})
        return l
    publicar(esc, lote("p1", "publico", "partida", [("Ana, tras la tregua, guarda la llave", "la llave")]))
    publicar(esc, lote("p2", "publico", "partida", [("Ana, tras la tregua, guarda el anillo", "el anillo")], revision=2))

    def vista():
        return leer(esc, lambda b: _vista(b, jugador(b, P1, bruno, 99), esc.almacen.volcado(V)))
    antes = vista()
    assert sorted(x[1] for x in antes[M.AFIRMACION]) == ["reemplazada", "vigente", "vigente"] and antes[M.EVENTO]
    s = lote("s", "secreto", "secreto", [("Tras la tregua Ana guarda la llave", "la llave"), ("Tras la tregua, Ana y el anillo", "el anillo")])
    e = s.frase("Bruno es El Cuervo")
    s.opera("equivalencia", [s.referir(bruno), s.entidad("El Cuervo", e)], e)
    s.entidad("Ana", e, clave="Ana", alias=[("La Dama", [e])], description_es="Guarda secretos", description_evidence_ids=[e])
    s.referidas.remove(ana)
    publicar(esc, s)
    assert len(nodos(esc, M.AVISO)) >= 3 and len(nodos(esc, M.APOYO)) > 4 and nodos(esc, M.EQUIVALENCIA)
    assert vista() == antes
    # Tampoco otro fragmento, secreto, del mismo documento y versión.
    otro = Lote("otro", ambito=P1, nivel="partida", doc="publico", revision=2)
    otro.frase("Ana, tras la tregua, guarda el anillo", citada=False)
    otro.afirma(otro.referir(ana), "guarda", "el anillo", otro.frase("El anillo lo guarda Ana", nivel="secreto"))
    b, chunks = _sin_primero(otro)
    assert esc.publish(b, chunks).state == "publicado"
    assert vista() == antes


def _sin_primero(l):
    """El lote solo con el segundo fragmento de su documento (el primero llegó en un lote anterior)."""
    b, chunks = l.lote(validar=False)
    primero = l.frases[0]["id"]
    del chunks[primero]
    b = b.model_copy(update={"chunk_ids_processed": [i for i in b.chunk_ids_processed if i != primero],
                             "metrics": b.metrics.model_copy(update={"chunks_received": 1, "chunks_processed": 1})})
    assert validar_lote(b, chunks) == [], validar_lote(b, chunks)
    return b, chunks


def test_afirmacion_con_citas_de_distinto_nivel_toma_el_mas_restrictivo(esc):
    l = Lote()
    g, s = l.frase("Ana guarda algo"), l.frase("Es la llave", nivel="secreto")
    c = l.afirma(l.entidad("Ana", g), "guarda", "la llave", g, s)
    publicar(esc, l)
    assert nodo(esc, M.AFIRMACION, c)["nivel"] == "secreto"


def test_sin_ambito_o_con_niveles_incomparables_queda_en_cuarentena(esc):
    l = Lote("viejo", ambito=None)
    e = l.frase("Ana guarda la llave")
    l.afirma(l.entidad("Ana", e), "guarda", "la llave", e)
    r = publicar(esc, l)
    assert {x["nivel"] for x in nodos(esc, M.AFIRMACION)} == {"pendiente_clasificacion"} and r.objetos_en_cuarentena >= 2
    l = Lote("mixto", doc="d2")
    e1, e2 = l.frase("Eva calla", nivel="usuario"), l.frase("Eva calla siempre", nivel="campana")
    c = l.afirma(l.entidad("Eva", e1, e2), "calla", "siempre", e1, e2)
    publicar(esc, l)
    a = nodo(esc, M.AFIRMACION, c)
    assert a["nivel"] == "pendiente_clasificacion" and a["niveles_origen"] == ["campana", "usuario"]


def test_lote_1_1_0_sin_fragmentos_se_publica_entero_en_cuarentena(esc):
    l = Lote("viejo", ambito=None, nivel=None, version="1.1.0")
    e = l.frase("Ana guarda la llave")
    l.afirma(l.entidad("Ana", e), "guarda", "la llave", e)
    b, _ = l.lote()
    assert esc.publish(b).state == "publicado"
    assert {x["nivel"] for et in (M.ENTIDAD, M.NOMBRE, M.AFIRMACION, M.EVIDENCIA, M.FRAGMENTO, M.DOCUMENTO)
            for x in nodos(esc, et)} == {"pendiente_clasificacion"}


def test_g_alias_y_atributo_secretos_no_se_abren_con_su_entidad(esc):
    l = Lote()
    g, s = l.frase("Akira sirve té"), l.frase("Akira es El Cuervo y roba", nivel="secreto")
    akira = l.entidad("Akira", g, s, alias=[("El Cuervo", [s])])
    c = l.afirma(akira, "roba", "de noche", s)
    publicar(esc, l)
    assert nodo(esc, M.ENTIDAD, akira)["nivel"] == "general" and nodo(esc, M.AFIRMACION, c)["nivel"] == "secreto"
    assert {x["texto"]: x["nivel"] for x in nodos(esc, M.NOMBRE)} == {"Akira": "general", "El Cuervo": "secreto"}


# ----------------------------------------------------------------- pendientes, equivalencias y fusiones (G y L)
def _akira_publicado(esc):
    l = Lote("publico", doc="publico")
    akira = l.entidad("Akira", l.frase("Akira sirve té"))
    publicar(esc, l)
    return akira


def test_g_equivalencia_no_fusiona_ni_cruza_alias(esc):
    akira = _akira_publicado(esc)
    l = Lote("s", nivel="secreto", doc="s")
    e = l.frase("El Cuervo es Akira")
    cuervo = l.entidad("El Cuervo", e)
    op = l.opera("equivalencia", [l.referir(akira), cuervo], e)
    publicar(esc, l)
    assert nodo(esc, M.EQUIVALENCIA, op)["nivel"] == "secreto"
    assert {nodo(esc, M.ENTIDAD, i)["estado"] for i in (akira, cuervo)} == {"vigente"}
    assert [x["texto"] for x in nodos(esc, M.NOMBRE, titular_id=akira)] == ["Akira"]


@pytest.mark.parametrize("estado", ["consolidada", "provisional"])     # con aviso del contrato y sin él
def test_g_fusion_que_revela_la_identidad_publicada_se_retiene_con_lo_que_cuelga(esc, estado):
    akira = _akira_publicado(esc)
    l = Lote("s", nivel="secreto", doc="s")
    e, otra = l.frase("El Cuervo es Akira y roba"), l.frase("Dora calla")
    l.entidad("Akira", e, estado=estado)
    cuervo = l.entidad("El Cuervo", e)
    op = l.opera("fusionar", [akira, cuervo], e, resultado=akira)
    c, d = l.afirma(akira, "roba", "de noche", e), l.afirma(l.entidad("Dora", otra), "calla", "siempre", otra)
    r = publicar(esc, l, "parcial")
    assert codigos(r) == {"EQUIVALENCIA_EXPUESTA"} and {op, c, cuervo} <= {x.object_id for x in r.rejected}
    assert [x["id"] for x in nodos(esc, M.AFIRMACION)] == [d]                # el resto del lote sí
    assert r.confirmed_chunk_ids == [l.frases[1]["id"]]


def test_pendiente_resuelto_con_el_nivel_publicado_se_publica(esc):
    l = Lote("s1", nivel="secreto", doc="s1")
    akira = l.entidad("Akira", l.frase("Akira sirve té"))
    publicar(esc, l)
    l = Lote("s2", nivel="secreto", doc="s2")
    e = l.frase("El Cuervo es Akira")
    cuervo = l.entidad("El Cuervo", e)
    l.opera("fusionar", [l.referir(akira), cuervo], e, resultado=akira)
    publicar(esc, l)
    assert nodo(esc, M.ENTIDAD, cuervo)["fusionada_en"] == akira


def test_entidad_publicada_que_llega_como_provisional_no_da_aviso_del_contrato(esc):
    """Observación 5 del contrato: con las citas propias del lote, `pendientes_del_escritor` da por nueva una
    entidad ya publicada. El escritor lo comprueba siempre contra lo publicado."""
    akira = _akira_publicado(esc)
    avisos = {}
    for estado in ("consolidada", "provisional"):
        l = Lote("s", nivel="secreto", doc="s")
        e = l.frase("El Cuervo es Akira")
        l.entidad("Akira", e, estado=estado)
        l.opera("fusionar", [akira, l.entidad("El Cuervo", e)], e, resultado=akira)
        b, chunks = l.lote()
        avisos[estado] = [p.code.value for p in pendientes_del_escritor(b, chunks)]
        assert codigos(esc.publish(b, chunks)) == {"EQUIVALENCIA_EXPUESTA"}
    assert avisos == {"consolidada": ["EQUIVALENCIA_NO_COMPROBABLE"], "provisional": []}


def test_contexto_previo_se_resuelve_con_lo_publicado(esc):
    def lote(nombre, previo):
        l = Lote(nombre, doc=nombre)
        e, limpia = l.frase("Ana manda", previo=[previo]), l.frase("Eva calla")
        l.afirma(l.entidad("Ana", e), "manda", "mucho", e)
        l.entidad("Eva", limpia)
        return l
    previos = {}
    for n in ("general", "secreto"):
        l = Lote(n, nivel=n, doc=n)
        l.entidad("Cosa", l.frase("Cosa rara"), clave=n)
        publicar(esc, l)
        previos[n] = l.frases[0]["id"]
    r = publicar(esc, lote("b", previos["secreto"]), "parcial")
    assert codigos(r) == {"CONTEXTO_NO_COMPROBABLE"} and nodos(esc, M.AFIRMACION) == [] and len(r.confirmed_chunk_ids) == 1
    assert ("S9KEntidad", ent("Eva")) in esc.almacen.volcado(V)
    publicar(esc, lote("a", previos["general"]))
    assert len(nodos(esc, M.AFIRMACION)) == 1


def test_l_una_fusion_no_amplia_afirmaciones_nombres_ni_concesiones(esc):
    ana, bruno = base_partida(esc)
    l = Lote("uno", ambito=P1, nivel="partida", doc="uno")
    e = l.frase("Akira sirve té")
    akira = l.entidad("Akira", e)
    a = l.afirma(akira, "sirve", "té", e)                                       # publicada antes: sobrevive a la unión
    publicar(esc, l)
    l = Lote("dos", ambito=P1, nivel="partida", doc="dos")
    e = l.frase("El Cuervo sirve té y sisa")
    cuervo = l.entidad("El Cuervo", e)
    c = l.afirma(cuervo, "sirve", "té", e)
    s = l.afirma(cuervo, "sisa", "monedas", e)
    publicar(esc, l)
    corregir(esc, "cambiar_visibilidad", [cuervo], {"nivel": "secreto"})        # la entidad entera es secreta
    r = esc.apply_revelation(revelacion(P1, [elemento("entidad", cuervo)], Destinatario(tipo="personaje", id=ana), 3))
    assert r.concesiones_creadas == 1
    assert not ve(esc, s, bruno)
    corregir(esc, "fusionar", [cuervo], {"superviviente": akira, "revela_identidad": True})
    assert not ve(esc, s, bruno) and nodo(esc, M.AFIRMACION, s)["nivel"] == "secreto"
    assert nodo(esc, M.AFIRMACION, s)["sujeto_id"] == akira and nodo(esc, M.AFIRMACION, s)["claves_anteriores"]
    assert {x["texto"]: x["nivel"] for x in nodos(esc, M.NOMBRE, titular_id=akira)} == {"Akira": "partida", "El Cuervo": "secreto"}
    unida, = nodos(esc, M.AFIRMACION, estado="unida")       # misma proposición: se une; lo que dice «uno» se sigue viendo por «uno», y nada más
    ganadora = nodo(esc, M.AFIRMACION, unida["unida_a"])
    assert (ganadora["id"], unida["id"]) == (a, c) and ganadora["nivel"] == "partida" and len(nodos(esc, M.APOYO, afirmacion_id=ganadora["id"])) == 2
    citas = leer(esc, lambda b: ver_afirmacion(b, a, jugador(b, P1, bruno, 99)).evidencias_visibles)
    assert [nodo(esc, M.EVIDENCIA, i)["cita"] for i in citas] == ["Akira sirve té"]
    assert [x["elemento_clave"] for x in nodos(esc, M.CONCESION)] == [f"entidad|{cuervo}|"]    # sigue en su origen
    # Deshacer la fusión devuelve el estado y el motor no la repite.
    corregir(esc, "deshacer", [cuervo], undo_of=derive_id("cor", V, "fusionar", "1"))
    assert nodo(esc, M.ENTIDAD, cuervo)["estado"] == "vigente" and nodo(esc, M.AFIRMACION, s)["sujeto_id"] == cuervo
    assert nodos(esc, M.AFIRMACION, estado="unida") == []
    l = Lote("otra", ambito=P1, nivel="partida", doc="otra")
    e = l.frase("Akira es El Cuervo")
    l.opera("fusionar", [l.referir(akira), l.referir(cuervo)], e, resultado=akira)
    assert codigos(publicar(esc, l, "parcial")) == {"CORRECCION_HUMANA_PREVALECE"}


# ----------------------------------------------------------------- revelaciones (E, F, M, N y temporales 2 y 14)
def test_e_f_revelacion_grupal_a_los_miembros_de_esa_sesion(esc):
    ana, bruno = base_partida(esc)
    c, g = secreto_en(esc, ana, orden=3), grupo(P1)                 # sesión de ORIGEN 3
    esc.registrar_grupo(g)
    esc.registrar_membresia(membresia(g, ana, 0))
    esc.registrar_membresia(membresia(g, bruno, 8))
    rev = revelacion(P1, [elemento("afirmacion", c)], Destinatario(tipo="grupo", id=g.grupo_id), 7,
                     miembros_materializados=[ana, bruno])            # lo que diga quien la pide no cuenta
    assert esc.apply_revelation(rev).concesiones_creadas == 1
    assert ve(esc, c, ana, 7) and not ve(esc, c, ana, 6)             # revelada en la 7, no en la de origen
    assert not ve(esc, c, bruno, 99)
    antes = esc.almacen.volcado(V)
    assert esc.apply_revelation(rev).concesiones_creadas == 0 and esc.almacen.volcado(V) == antes


def test_revelacion_indebida_se_rechaza(esc):
    ana, bruno = base_partida(esc)
    c = secreto_en(esc, ana)
    ajena = secreto_en(esc, ana, "p2", ambito=P2, nivel="partida", orden=1)
    d, af = Destinatario(tipo="personaje", id=ana), elemento("afirmacion", c)
    casos = {
        "sin sesión": revelacion(P1, [af], d, None),
        "sesión sin registrar": revelacion(P1, [af], d, 5),
        "de otra partida": revelacion(P1, [elemento("afirmacion", ajena)], d, 3),
        "sin publicar": revelacion(P1, [elemento("afirmacion", derive_id("clm", V, "nada"))], d, 3),
        "tipo que no abre": revelacion(P1, [elemento("atributo", c)], d, 3),
        "propuesta inexistente": revelacion(P1, [af], d, 3, procedencia="importada", propuesta_id=derive_id("rvp", V, "x")),
        "ámbito general": revelacion(RAIZ, [elemento("entidad", bruno)], d, None),
    }
    antes = esc.almacen.volcado(V)
    for nombre, r in casos.items():
        recibo = esc.apply_revelation(r)
        assert recibo.state == "rechazado", nombre
        if nombre == "tipo que no abre":                             # y dice con qué tipo sí
            assert "afirmacion" in recibo.rejected[0].message_es
    assert esc.almacen.volcado(V) == antes


def test_n_revocar_en_cascada_y_volver_a_revelar_cita_la_revocacion(esc):
    ana, bruno = base_partida(esc)
    c = secreto_en(esc, ana)
    d = Destinatario(tipo="participantes_sesion")
    el = [elemento("afirmacion", c)]
    rev = revelacion(P1, el, d, 3)
    assert esc.apply_revelation(rev).concesiones_creadas == 2 and ve(esc, c, bruno)
    concesion = next(x for x in nodos(esc, M.CONCESION) if x["beneficiario_id"] == bruno)
    corregir(esc, "revocar_revelacion", [concesion["id"]], n="una")
    assert ve(esc, c, ana) and not ve(esc, c, bruno)
    assert corregir(esc, "revocar_revelacion", [rev.revelacion_id], n="todas").concesiones_revocadas == 1
    assert not ve(esc, c, ana)
    assert len(nodos(esc, M.CONCESION)) == 2 and len(nodos(esc, M.REVOCACION)) == 2          # historial completo
    assert esc.apply_revelation(rev).state == "rechazado"                                    # repetirla no la revive
    otra = secreto_en(esc, ana, "otro", orden=7, cosa="un mapa")
    r2 = revelacion(P1, [elemento("afirmacion", otra)], d, 3)
    esc.apply_revelation(r2)
    corregir(esc, "revocar_revelacion", [r2.revelacion_id], n="ajena")
    ajena = next(x["revocacion_id"] for x in nodos(esc, M.REVOCACION) if x["causa"] == "revelacion_revocada"
                 and nodo(esc, M.CONCESION, x["concesion_id"])["revelacion_id"] == r2.revelacion_id)
    propia = next(x["id"] for x in nodos(esc, M.REVELACION, revoca_a=rev.revelacion_id))
    rev_ajena = next(x["id"] for x in nodos(esc, M.REVELACION, revoca_a=r2.revelacion_id))
    for cita in (derive_id("rvc", V, "inventada"), ajena, rev_ajena):
        assert esc.apply_revelation(revelacion(P1, el, d, 3, generacion=1, tras_revocacion=cita)).state == "rechazado"
    assert esc.apply_revelation(revelacion(P1, el, d, 3, generacion=1, tras_revocacion=propia)).concesiones_creadas == 2
    assert ve(esc, c, ana) and ve(esc, c, bruno)


def test_n_corregir_una_revelacion_revoca_la_anterior(esc):
    ana, bruno = base_partida(esc)
    c = secreto_en(esc, ana)
    mala = revelacion(P1, [elemento("afirmacion", c)], Destinatario(tipo="personaje", id=ana), 3)
    esc.apply_revelation(mala)
    r = esc.apply_revelation(revelacion(P1, mala.elementos, Destinatario(tipo="personaje", id=bruno), 3,
                                        corrige_a=mala.revelacion_id))
    assert (r.concesiones_creadas, r.concesiones_revocadas) == (1, 1)
    assert ve(esc, c, bruno) and not ve(esc, c, ana)
    assert nodo(esc, M.REVELACION, mala.revelacion_id)["estado"] == "corregida"


# ----------------------------------------------------------------- regla automática (E y M)
def _lote_revelado(ana, nombre="rev", nivel="grupo", orden=3, evidencia="partida"):
    l = Lote(nombre, ambito=P1, nivel=nivel, sesion=orden, doc=nombre)
    e, dicho = l.frase("Ana guarda la llave de plata", nivel=nivel), l.frase("Todos lo oyen", nivel="partida")
    e2 = l.frase("La llave de plata la guarda Ana", nivel=evidencia)      # se puede citar, pero lo que dice es de `nivel`
    motor = {"nivel": nivel, "origen": "indicada_en_texto", "reason_code": "prueba", "reason_es": "lo dice el texto"}
    c = l.afirma(l.referir(ana), "guarda", "la llave de plata", e, clave="llave")
    l.afirma(ana, "guarda", "la llave de plata", e2, clave="llave-bis", restriccion_propuesta=motor if evidencia != nivel else None)
    l.propone([elemento("afirmacion", c).model_dump(mode="json")],
              {"tipo": "participantes_sesion", "resolution": "resuelta"}, dicho)
    return l, c


def _activar(esc):
    esc.registrar_precision(V, derive_id("run", V, "eval"), 0.99, "evaluador")
    assert esc.activar_regla(P1.ambito_id, True, "direccion").state == "publicado"


def test_e_m_la_regla_automatica_solo_con_interruptor_y_la_reingesta_no_repite(esc):
    ana, bruno = base_partida(esc)
    assert esc.activar_regla(P1.ambito_id, True, "direccion").state == "rechazado"           # sin precisión medida
    l, c = _lote_revelado(ana)
    r = publicar(esc, l)
    assert (r.revelaciones_aplicadas, r.revelaciones_pendientes) == (0, 1) and not ve(esc, c, bruno)
    assert nodos(esc, M.PROPUESTA)[0]["motivo_no_aplicada"] == "regla_no_activada"
    p = nodos(esc, M.PROPUESTA)[0]
    desde_fuera = revelacion(P1, [elemento("afirmacion", c)], Destinatario(tipo="participantes_sesion"), 3, propuesta_id=p["id"],
                             procedencia="regla_sesion_compartida", concedida_por="regla:sesion_compartida")
    assert esc.apply_revelation(desde_fuera).state == "rechazado"
    _activar(esc)
    assert publicar(esc, l).revelaciones_aplicadas == 0                                       # la reingesta no revela
    r = esc.registrar_sesion(sesion(P1, 3, [ana, bruno], compartida=True))                    # registrar la sesión reevalúa
    assert (r.revelaciones_aplicadas, r.concesiones_creadas) == (1, 2) and ve(esc, c, bruno, 3) and not ve(esc, c, bruno, 2)
    antes = esc.almacen.volcado(V)
    r = publicar(esc, l)
    assert (r.revelaciones_aplicadas, r.concesiones_creadas) == (0, 0) and esc.almacen.volcado(V) == antes
    corregir(esc, "revocar_revelacion", [nodos(esc, M.REVELACION)[0]["id"]])
    publicar(esc, l)
    esc.registrar_sesion(sesion(P1, 3, [ana, bruno], compartida=True))
    assert not ve(esc, c, bruno)                                                              # lo revocado no vuelve solo


@pytest.mark.parametrize("cambio,motivo", [({"nivel": "secreto"}, "nivel_no_admisible"),
                                           ({"evidencia": "grupo", "nivel": "grupo"}, "cierre_incompleto")])
def test_la_regla_no_revela_secretos_ni_lo_que_no_se_puede_mostrar(esc, cambio, motivo):
    ana, bruno = base_partida(esc)
    _activar(esc)
    l, c = _lote_revelado(ana, **cambio)
    r = publicar(esc, l)
    assert r.revelaciones_aplicadas == 0 and nodos(esc, M.PROPUESTA)[0]["motivo_no_aplicada"] == motivo
    p = nodos(esc, M.PROPUESTA)[0]["id"]                          # una persona sí puede aceptarla
    assert corregir(esc, "revelar", [c], {"propuesta_id": p}).concesiones_creadas == 2
    assert nodo(esc, M.PROPUESTA, p)["estado"] == "aplicada" and ve(esc, c, bruno)


@pytest.mark.parametrize("caso", ["hecho", "sesión", "grupo"])
def test_no_se_revela_ni_se_revoca_lo_que_ha_cambiado_desde_que_se_miro(esc, caso):
    ana, bruno = base_partida(esc)
    c, g = secreto_en(esc, ana), grupo(P1)
    assert esc.registrar_grupo(g).state == esc.registrar_membresia(membresia(g, ana, 1)).state == "publicado"
    d = Destinatario(tipo="grupo", id=g.grupo_id) if caso == "grupo" else Destinatario(tipo="participantes_sesion")
    rev = revelacion(P1, [elemento("afirmacion", c)], d, 3)
    orden = {"revelacion": rev.model_dump(mode="json")}

    def visto():
        return {"vista": {"revision": nodo(esc, M.BOVEDA, V)["revision"]}}
    mirado = visto()
    if caso == "hecho":
        secreto_en(esc, ana, "otra")                              # otra fuente dice lo mismo
    elif caso == "sesión":
        assert esc.registrar_sesion(sesion(P1, 3, [bruno], compartida=True)).state == "publicado"
    else:
        assert esc.registrar_membresia(membresia(g, bruno, 1)).state == "publicado"
    r = corregir(esc, "revelar", [c], {**orden, **mirado}, n="tarde", estado="rechazado")
    assert codigos(r) == {"VISTA_CAMBIADA"} and not nodos(esc, M.CONCESION)
    mirado = visto()
    secreto_en(esc, ana, "ajeno", cosa="un mapa")                 # no va con esta orden
    assert corregir(esc, "revelar", [c], {**orden, **mirado}, n="vista").concesiones_creadas == (2 if caso != "sesión" else 1)
    mirado = visto()
    corregir(esc, "revocar_revelacion", [nodos(esc, M.CONCESION)[0]["id"]], n="una")
    r = corregir(esc, "revocar_revelacion", [rev.revelacion_id], mirado, n="tarde", estado="rechazado")
    assert codigos(r) == {"VISTA_CAMBIADA"}
    corregir(esc, "revocar_revelacion", [rev.revelacion_id], visto(), n="toda")


def test_no_se_pisa_una_sesion_ni_una_membresia_que_ha_cambiado_desde_que_se_miro(esc):
    ana, bruno = base_partida(esc)
    g, otro = grupo(P1), grupo(P1, "Otra")
    assert esc.registrar_grupo(g).state == esc.registrar_grupo(otro).state == "publicado"

    def vista():
        return {"revision": nodo(esc, M.BOVEDA, V)["revision"]}

    def pide(orden, x, mirado, bien):
        antes = esc.almacen.volcado(V)
        r = orden(x, vista=mirado)
        assert (r.state == "publicado") == bien, r.rejected
        if not bien:                                             # ni escribe, ni dice qué ha cambiado
            assert esc.almacen.volcado(V) == antes
            return codigos(r), r.rejected[0].message_es, r.rejected[0].object_id
        return None
    suya, mia = membresia(g, bruno, 1), sesion(P1, 3, [ana])
    # Lo ajeno no cuenta: otra sesión, otro grupo, otra membresía del mismo grupo y otra fuente.
    mirado = vista()
    assert esc.registrar_sesion(sesion(P1, 7, [bruno], compartida=True)).state == "publicado"
    assert esc.registrar_membresia(membresia(otro, ana, 1)).state == esc.registrar_membresia(membresia(g, ana, 1)).state == "publicado"
    secreto_en(esc, ana)
    pide(esc.registrar_sesion, mia, mirado, True)
    pide(esc.registrar_membresia, suya, mirado, True)
    # Esa sesión, una propuesta suya, esa membresía, su grupo.
    motivos = []
    mirado = vista()
    assert esc.registrar_sesion(sesion(P1, 3, [ana, bruno])).state == "publicado"
    motivos.append(pide(esc.registrar_sesion, mia, mirado, False))
    mirado = vista()
    publicar(esc, _lote_revelado(ana)[0])
    assert nodos(esc, M.PROPUESTA)[0]["session_id"] == mia.session_id
    motivos.append(pide(esc.registrar_sesion, mia, mirado, False))
    assert len(set(map(str, motivos))) == 1 and motivos[0][0] == {"VISTA_CAMBIADA"}
    pide(esc.registrar_sesion, mia, vista(), True)
    mirado = vista()
    assert esc.registrar_membresia(membresia(g, bruno, 1, 5)).state == "publicado"
    assert pide(esc.registrar_membresia, suya, mirado, False)[0] == {"VISTA_CAMBIADA"}
    mirado = vista()
    assert esc.registrar_grupo(g.model_copy(update={"nombre": "Renombrada"})).state == "publicado"
    assert pide(esc.registrar_membresia, suya, mirado, False)[0] == {"VISTA_CAMBIADA"}
    pide(esc.registrar_membresia, suya, vista(), True)
    for mala in ({}, {"revision": "1"}, {"revision": 10**6}, {"revision": True}):
        assert pide(esc.registrar_sesion, mia, mala, False)[0] == {"VISTA_INVALIDA"}


# ----------------------------------------------------------------- correcciones (temporal 13) y tiempo
def test_13_corregir_prevalece_sobre_la_reingesta_y_se_deshace(esc):
    l = Lote()
    e = l.frase("Ana vive en Bruma")
    ana, bruma = l.entidad("Ana", e), l.entidad("Bruma", e)
    c = l.afirma(ana, "vive_en", bruma, e)
    publicar(esc, l)
    original = nodo(esc, M.AFIRMACION, c)
    corregir(esc, "editar", [c], {"cambios": {"polarity": "negativa"}})
    editada = nodo(esc, M.AFIRMACION, c)
    assert editada["polaridad"] == "negativa" and editada["claves_anteriores"] == [original["clave_logica"]]
    publicar(esc, l)
    assert [x["id"] for x in nodos(esc, M.AFIRMACION)] == [c]      # el motor no resucita lo corregido
    corregir(esc, "deshacer", [c], undo_of=derive_id("cor", V, "editar", "1"))
    assert nodo(esc, M.AFIRMACION, c) == original
    corregir(esc, "retractar", [c])
    publicar(esc, l)
    assert nodo(esc, M.AFIRMACION, c)["estado"] == "retractada" and len(nodos(esc, M.CORRECCION)) == 3


def test_lo_retirado_no_vuelve_con_otra_fuente_ni_sostiene_nada(esc):
    def lote(nombre):
        l = Lote(nombre, doc=nombre)
        e = l.frase("Ana y Eva firmaron la tregua; son la misma")
        ana, eva, tregua = l.entidad("Ana", e), l.entidad("Eva", e), l.entidad("la tregua", e, is_event=True)
        c = l.afirma(ana, "firma", tregua, e)
        l.opera("equivalencia", [ana, eva], e)
        l.eventos.append({"event_id": tregua, "evidence_ids": [e], "claim_ids": [c], "decision": l.claims[0]["decision"],
                          "participants": [{"entity_id": ana, "role": {"code": "firmante", "label_es": "firmante"}, "claim_id": c}]})
        l.afirma(eva, "calla", "siempre", e, valid_time={"precision": "relativa", "relation": "antes", "relative_to_id": c,
                                                         "original_text": "antes de la firma"})
        return l, c
    l, c = lote("l1")
    publicar(esc, l)
    q, = nodos(esc, M.EQUIVALENCIA)
    corregir(esc, "retractar", [c, q["id"]])
    def hay():
        return {e: [{k: v for k, v in x.items() if k != "en_espera"} for x in nodos(esc, e)]
                for e in (M.AFIRMACION, M.APOYO, M.PARTICIPACION, M.EQUIVALENCIA)}
    antes, visto = hay(), {"vista": {"revision": nodo(esc, M.BOVEDA, V)["revision"]}}
    r = publicar(esc, lote("l2")[0], "parcial")
    assert hay() == antes                                            # ni estado, ni apoyos, ni citas nuevas
    assert codigos(r) == {"CORRECCION_HUMANA_PREVALECE"} and len(r.rejected) == 2   # la participación y lo relativo a ella
    r = corregir(esc, "deshacer", [c], visto, n="tarde", estado="rechazado", undo_of=derive_id("cor", V, "retractar", "1"))
    assert codigos(r) == {"VISTA_CAMBIADA"}                          # publicaría lo que dice una fuente que no había llegado
    # Al deshacer la retirada, la segunda fuente dice lo que habría dicho: también lo que dependía de ello.
    corregir(esc, "deshacer", [c], undo_of=derive_id("cor", V, "retractar", "1"))
    assert [len(x["evidencias"]) for x in (*nodos(esc, M.EQUIVALENCIA), *nodos(esc, M.PARTICIPACION))] == [2, 2]
    assert len(nodos(esc, M.APOYO, afirmacion_id=c)) == 2 and not any(x.get("en_espera") for x in nodos(esc, M.AFIRMACION))
    antes = esc.almacen.volcado(V)
    publicar(esc, lote("l2")[0])
    assert esc.almacen.volcado(V) == antes


def test_reclasificar_no_cambia_la_clave_y_queda_en_el_historial(esc):
    l = Lote(nivel="secreto")
    e = l.frase("Ana guarda la llave")
    c = l.afirma(l.entidad("Ana", e), "guarda", "la llave", e)
    publicar(esc, l)
    clave = nodo(esc, M.AFIRMACION, c)["clave_logica"]
    corregir(esc, "cambiar_visibilidad", [c, l.doc], {"nivel": "general"})
    publicar(esc, l)                                              # la fuente secreta no deshace la decisión humana
    assert nodo(esc, M.DOCUMENTO, l.doc)["nivel"] == "general"
    a = nodo(esc, M.AFIRMACION, c)
    assert (a["nivel"], a["clave_logica"]) == ("general", clave)
    historial = sorted(nodos(esc, M.CLASIFICACION, elemento_clave=f"afirmacion|{c}|"), key=lambda x: (x["revision"], x["orden"]))
    assert [(x["nivel"], x["origen"]) for x in historial] == [("secreto", "fuente"), ("general", "humano")]


def test_separar_conserva_ids_y_no_amplia(esc):
    l = Lote(nivel="secreto")
    e = l.frase("Ana manda y Ana canta")
    ana = l.entidad("Ana", e)
    m, c = l.afirma(ana, "manda", "mucho", e), l.afirma(ana, "canta", "poco", e)
    publicar(esc, l)
    corregir(esc, "separar", [ana], {"nombre": "Ana la menor", "tipo": {"code": "persona", "label_es": "persona"}, "afirmaciones": [c]})
    nueva, = nodos(esc, M.ENTIDAD, separada_de=ana)
    assert nodo(esc, M.AFIRMACION, c)["sujeto_id"] == nueva["id"] and nodo(esc, M.AFIRMACION, m)["sujeto_id"] == ana
    assert nueva["nivel"] == nodo(esc, M.AFIRMACION, c)["nivel"] == "secreto"


def test_version_nueva_del_documento_reemplaza_sin_borrar(esc):
    for rev, frase, valor in ((1, "Ana guarda la llave", "la llave"), (2, "Ana guarda el anillo", "el anillo")):
        l = Lote(f"v{rev}", revision=rev)
        e = l.frase(frase)
        l.afirma(l.entidad("Ana", e), "guarda", valor, e)
        r = publicar(esc, l)
    assert r.claims_superseded == 1
    assert sorted(x["estado"] for x in nodos(esc, M.AFIRMACION)) == ["reemplazada", "vigente"]
    l = Lote("v1", revision=1)
    l.entidad("Ana", l.frase("Ana guarda la llave"))
    assert codigos(publicar(esc, l, "rechazado")) == {"VERSION_DOCUMENTAL_ANTERIOR"}


def test_un_hecho_con_tiempo_precisa_al_mismo_sin_tiempo(esc):
    l = Lote()
    e, f = l.frase("Ana partió"), l.frase("Ana partió en 1204")
    ana = l.entidad("Ana", e, f)
    t = {"precision": "anio", "calendar": "desconocido", "start": "1204", "original_text": "en 1204"}
    con, sin = l.afirma(ana, "partio", "lejos", f, valid_time=t), l.afirma(ana, "partio", "lejos", e)
    publicar(esc, l)
    assert nodo(esc, M.AFIRMACION, con)["precisa_a"] == [sin]


def test_tiempo_relativo_a_otra_afirmacion_no_depende_del_id_del_lote(esc):
    for n in ("l1", "l2"):                                        # reingesta con otros claim_id
        l = Lote(n, doc=n)
        e = l.frase("Ana partió antes de la boda de Ana")
        ana = l.entidad("Ana", e)
        ref = derive_id("clm", V, f"{n}-1")
        l.afirma(ana, "partio", "lejos", e, valid_time={"precision": "relativa", "relation": "antes", "relative_to_id": ref,
                                                        "original_text": "antes de la boda"})
        assert l.afirma(ana, "caso", "con Bruno", e) == ref
        publicar(esc, l)
    assert len(nodos(esc, M.AFIRMACION)) == 2


def test_evento_con_participante_no_publicado_se_publica_sin_el(esc):
    l = Lote()
    e = l.frase("Ana y Eva firmaron la tregua")
    ana, eva = l.entidad("Ana", e), l.entidad("Eva", e)
    tregua = l.entidad("la tregua", e, is_event=True)
    c, d = l.afirma(ana, "firma", tregua, e), l.afirma(eva, "firma", tregua, e, auto=False)
    rol = {"code": "firmante", "label_es": "firmante"}
    l.eventos.append({"event_id": tregua, "evidence_ids": [e], "claim_ids": [c, d], "decision": l.claims[0]["decision"],
                      "participants": [{"entity_id": ana, "role": rol, "claim_id": c}, {"entity_id": eva, "role": rol, "claim_id": d}]})
    r = publicar(esc, l, "parcial")
    assert codigos(r) == {"EXTREMO_NO_PUBLICABLE"} and [x["entidad_id"] for x in nodos(esc, M.PARTICIPACION)] == [ana]


# ----------------------------------------------------------------- estado para la lectura (B07)
def test_estado_y_apoyos_conjuntos_para_la_lectura(esc):
    ana, bruno = base_partida(esc)
    l = Lote("dos", ambito=P1, doc="dos", nivel="partida")
    a, b_ = l.frase("Ana guarda algo"), l.frase("Es la llave de plata")
    c = l.afirma(l.referir(ana), "guarda", "la llave de plata", a, b_)
    publicar(esc, l)
    assert ve(esc, c, bruno)
    evs = [x["id"] for x in nodos(esc, M.EVIDENCIA) if x["cita"] == "Es la llave de plata"]
    corregir(esc, "cambiar_visibilidad", evs, {"nivel": "secreto"})
    assert not ve(esc, c, bruno)                                  # la cita visible no la sustenta por sí sola

    def mirar(b):
        e = estado_de(b, b.nodo(M.AFIRMACION, c))
        directora = contexto_lector(b, P1.ambito_id, usuario_id=derive_id("usr", V, "d"), acceso_boveda=AccesoBoveda.miembro,
                                    pertenencias=[CAMPANA.ambito_id, P1.ambito_id],
                                    permisos_por_ambito={P1.ambito_id: {Permiso.dirigir, Permiso.ver_secreto}})
        return e, visible(b, M.EVIDENCIA, evs[0], directora)
    e, la_ve = leer(esc, mirar)
    assert (e.nivel_ambito, e.eje_sesiones, la_ve) == ("partida", P1.ambito_id, True)
    assert sesion_id(V, P1.ambito_id, 3) in {x["id"] for x in nodos(esc, M.SESION)}


# ----------------------------------------------------------------- lo que cambia mientras el motor trabaja
def test_un_lote_hecho_con_otro_nivel_u_otro_ambito_no_se_publica(esc):
    def version(n, ambito=P1, nivel="partida"):
        l = Lote(f"v{n}", ambito=ambito, nivel=nivel, doc="d", revision=n)
        l.entidad("Ana", l.frase(f"Ana canta {n}"))
        return l
    leido = (P1, NivelVisibilidad.partida)
    l = version(1)
    assert esc.publish(*l.lote(), vigente=(RAIZ, NivelVisibilidad.pendiente_clasificacion)).state == "publicado"   # aún no estaba
    assert esc.publish(*version(2).lote(), vigente=leido).state == "publicado"
    corregir(esc, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"})
    antes = esc.almacen.volcado(V)
    assert codigos(esc.publish(*version(3).lote(), vigente=leido)) == {"CLASIFICACION_CAMBIADA"}
    assert codigos(esc.publish(*version(3).lote(), vigente=(P2, NivelVisibilidad.secreto))) == {"CLASIFICACION_CAMBIADA"}
    assert esc.almacen.volcado(V) == antes
    assert esc.publish(*version(3, nivel="secreto").lote(), vigente=esc.ambito_y_nivel(V, l.doc)).state == "publicado"


# ----------------------------------------------------------------- el tipo dice tanto como un hecho
def test_el_tipo_solo_se_da_a_quien_ve_de_donde_sale(esc):
    from s9k_integracion.escritor.candidatas import CandidatasPublicadas
    from s9k_contrato.motor import AlcanceConsulta

    def fuente(nombre, tipo, *frases):
        l = Lote(nombre, ambito=P1, nivel="partida", doc=nombre)
        g = l.entidad("El Gremio", *[l.frase(f, nivel=n) for f, n in frases])
        l.ents[g]["entity_type"] = {"code": tipo, "label_es": tipo.replace("_", " ")}
        return l
    g = ent("El Gremio")

    def tipos():
        c = CandidatasPublicadas(esc.almacen)
        return (leer(esc, lambda b: tipo_para(b, b.nodo(M.ENTIDAD, g), jugador(b, P1, None, 99))).code,
                *(c.get(V, [g], alcance=AlcanceConsulta.de_ambito(P1, n))[0].entity_type.code for n in ("partida", "secreto")))
    publicar(esc, fuente("a", "organizacion_criminal", ("El Gremio ayuda al barrio", "partida"), ("El Gremio roba barcos", "secreto")))
    assert leer(esc, lambda b: visible(b, M.ENTIDAD, g, jugador(b, P1, None, 99)))
    assert tipos() == ("entidad", "entidad", "organizacion_criminal")
    publicar(esc, fuente("b", "asociacion", ("El Gremio da pan", "partida")))              # otro tipo no confirma el publicado
    assert tipos() == ("entidad", "entidad", "organizacion_criminal")
    publicar(esc, fuente("c", "organizacion_criminal", ("El Gremio estafa al barrio", "partida")))
    assert tipos() == ("organizacion_criminal",) * 3
    publicar(esc, fuente("d", "organizacion_criminal", ("El Gremio quema barcos", "secreto")))      # lo que ya se veía no cambia
    assert tipos() == ("organizacion_criminal",) * 3


def test_el_tipo_que_pone_una_persona_se_da_con_la_entidad(esc):
    l = Lote("a", ambito=P1, nivel="partida", doc="a")
    g = l.entidad("El Gremio", l.frase("El Gremio ayuda"), l.frase("El Gremio roba", nivel="secreto"))
    publicar(esc, l)
    corregir(esc, "editar", [g], {"tipo": {"code": "asociacion", "label_es": "asociación"}})
    assert leer(esc, lambda b: tipo_para(b, b.nodo(M.ENTIDAD, g), jugador(b, P1, None, 99))).code == "asociacion"


def test_dar_de_alta_un_ambito_con_otra_grafia_lo_dice_y_no_lo_renombra(esc):
    a = esc.crear_ambito(V, "campana", "La Liga", "dirección")
    antes = esc.almacen.volcado(V)
    assert esc.crear_ambito(V, "campana", "La  Liga", "dirección") == a
    with pytest.raises(NoAplicable, match="«La Liga»") as e:
        esc.crear_ambito(V, "campana", "la liga", "dirección")
    assert e.value.objeto == a.ambito_id and {k: r for k, r in esc.almacen.volcado(V).items() if k[0] == M.AMBITO} == {
        k: r for k, r in antes.items() if k[0] == M.AMBITO}
