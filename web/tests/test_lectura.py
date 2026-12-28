"""Casos B07 de la PROPUESTA §6 que la propiedad de no interferencia no dice por sí sola. Cada prueba
protege una regla y se pone roja con su mutación (`herramientas/calibrar_mutaciones.py`)."""
from __future__ import annotations

import copy
import json
import time
from concurrent.futures import ThreadPoolExecutor
from enum import StrEnum

import escritor_fabrica as fabrica
import pytest

from consultar import diferencias, en_bytes, ids_de
from mundo import (ANA, BRUNO, CAMPANA, CUERVO, EVA, LECTORES, OBRA, P1, P1_, P2_, PASAJE, PUERTO, R, SOMBRA, T, TODOS, TREGUA, V, Accesos, Lote,
                   Mundo, Seleccion, corregir, grupo, derive_id, elemento, revelacion, servicio, usr, Destinatario)
from ocultaciones import BAILE, BUSCA, COMPRA, DAMA, FUE, cuaderno, ocultar_pasaje, oculto, ocultos_en, reservado_por_una_frase, sin_nombre, vaiven
from s9k_contrato.web import DimensionTemporal
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.lectura import documento_de_la_cita, visible
from s9k_web import Cuenta, NoEncontrado, PeticionInvalida, SinPermiso, textos
from s9k_web.acceso import resolver
from s9k_web.errores import NoDisponible
from s9k_web.instantanea import Instantaneas


@pytest.fixture(scope="module")
def m():
    return Mundo()


def abrir(m, lector, **kw):
    usuario, sel, _ = LECTORES[lector]
    return servicio(m.almacen, **kw).abrir(V, usuario, sel)


DECIDIDO = fabrica.decision()


def clm(clave):
    return derive_id("clm", V, clave)


def frases(q, entidad=None):
    return [a.frase for a in q._afirmaciones(entidad)]


def test_la_pagina_del_original_exige_ver_lo_sin_clasificar_y_todos_los_fragmentos_del_documento():
    """En su imagen sale todo. Las dos condiciones, por separado: a quien le falta una ve igual la cita y su documento."""
    m, l = Mundo(), Lote("hoja", doc="hoja")
    una, otra = l.frase("Ana tiene un plano del puerto"), l.frase("El plano está roto")
    l.afirma(l.referir(ANA), "tiene", "un plano", una, clave="plano")
    l.afirma(ANA, "guarda", "un plano roto", otra, clave="roto")
    m.lote(l)
    m.almacen.nodos[(M.EVIDENCIA, V, una)]["pagina"] = 3

    def pagina(lector):
        q = abrir(m, lector)
        assert q.cita(una).cita.evidence_id == una and q._p.documento_de(una) == l.doc                 # si no, no se prueba nada
        x = q.pagina_de_la_cita(una)
        return x and (x.ruta, x.pagina)
    trozos = [m.almacen.nodos[(M.EVIDENCIA, V, i)]["chunk_id"] for i in (una, otra)]
    assert all(abrir(m, "ana")._p.ve_registro(M.FRAGMENTO, i) for i in trozos)                         # los ve todos, y no lo sin clasificar
    assert (pagina("dirección general"), pagina("ana")) == ((l.ruta, 3), None)
    corregir(m, "cambiar_visibilidad", [trozos[1]], {"nivel": "denegado"}, "esto no lo lee nadie")
    q = abrir(m, "dirección general")._p
    assert q.sin_clasificar_visible(V, R) and not q.ve_registro(M.FRAGMENTO, trozos[1])                # ve lo sin clasificar, y no ese
    assert pagina("dirección general") is None


@pytest.mark.parametrize("region, se_ve", [("denegado", False), ("usuario", False), ("secreto", True), (None, True)])
def test_la_pagina_del_original_no_se_ensena_si_lleva_una_region_mas_reservada_que_no_se_puede_ver(region, se_ve):
    """No la cita nadie: su fragmento y sus citas se leen igual, y en la imagen saldría."""
    m, l = Mundo(), Lote("hoja", doc="hoja")
    una = l.frase("Ana tiene un plano del puerto")
    l.afirma(l.referir(ANA), "tiene", "un plano", una, clave="plano")
    l.frases[0]["regiones"] = [{"region_id": derive_id("reg", V, "hoja"), "extracted_text": "Al dorso", "origin": "ocr", "visibilidad": region}]
    m.lote(l)
    m.almacen.nodos[(M.EVIDENCIA, V, una)]["pagina"] = 3
    q = abrir(m, "dirección general")
    assert q._p.ve_registro(M.FRAGMENTO, l.frases[0]["id"]) and q._p.documento_de(una) == l.doc          # si no, no se prueba nada
    assert (q.pagina_de_la_cita(una) is not None) == se_ve


def test_la_pagina_del_original_se_sigue_viendo_cuando_alguien_clasifica_el_documento():
    m, l = Mundo(), Lote("hoja", nivel="pendiente_clasificacion", doc="hoja")
    una = l.frase("Ana tiene un plano del puerto")
    l.afirma(l.referir(ANA), "tiene", "un plano", una, clave="plano")
    m.lote(l)
    m.almacen.nodos[(M.EVIDENCIA, V, una)]["pagina"] = 3
    trozo = l.frases[0]["id"]
    assert abrir(m, "dirección general").pagina_de_la_cita(una) is not None
    corregir(m, "cambiar_visibilidad", [l.doc, trozo, una], {"nivel": "general"}, "que lo lean todos")
    f = m.almacen.nodos[(M.FRAGMENTO, V, trozo)]
    assert (f["nivel"], f["nivel_contexto"]) == ("general", "pendiente_clasificacion")                 # si no, no se prueba nada
    assert abrir(m, "dirección general").pagina_de_la_cita(una) is not None


# ----------------------------------------------------------------- contexto del lector
AJENO, NADIE = derive_id("amb", V, "no-existe"), derive_id("ent", V, "nadie")


@pytest.mark.parametrize("usuario, sel", [
    ("jugador", Seleccion(ambito_id=P2_)), ("jugador", Seleccion(ambito_id=AJENO)), ("jugador", Seleccion(ambito_id="basura")),
    ("jugador", Seleccion(personaje_id=EVA)), ("jugador", Seleccion(personaje_id=ANA, ambito_id=P2_)),
    ("otra", Seleccion(personaje_id=ANA)), ("miembro", Seleccion(ambito_id=P1_)), ("admin", Seleccion(ambito_id=P1_)),
    (None, Seleccion(personaje_id=ANA)), (None, Seleccion(ambito_id=P1_)), ("jugador", Seleccion(sesiones={P2_: 1})),
    ("director2", Seleccion(ver_como=ANA)), ("director2", Seleccion(ver_como=NADIE)),
    ("general", Seleccion(ver_como=PUERTO))])
def test_una_seleccion_ajena_y_una_inexistente_reciben_la_misma_respuesta(m, usuario, sel):
    s = servicio(m.almacen)
    with pytest.raises(NoEncontrado) as e:
        s.abrir(V, usr(usuario) if usuario else None, sel)
    assert (str(e.value), e.value.args, e.value.__cause__) == (NoEncontrado.mensaje_es, (NoEncontrado.mensaje_es,), None)
    assert s.registro == []
    with pytest.raises(NoEncontrado):                        # ya al calcular el contexto, no solo al servir
        resolver(s._instantaneas.de(V), Accesos(), usr(usuario) if usuario else None, sel, T)


def test_boveda_ajena_no_publica_o_acceso_retirado(m):
    a = Accesos()
    a.publica = False
    s = servicio(m.almacen, a)
    for vault, quien in (("otra-boveda", "general"), (V, None), (V, "expulsada"), (V, "desconocida")):
        with pytest.raises(NoEncontrado):
            s.abrir(vault, usr(quien) if quien else None)
    # Si la bóveda es pública, a quien se retiró el acceso le queda lo mismo que a cualquiera, sin sus permisos.
    ids = ids_de(m.almacen)
    p = servicio(m.almacen)
    assert en_bytes(p.abrir(V, usr("expulsada")), ids) == en_bytes(p.abrir(V, None), ids)


def test_la_sesion_pedida_solo_baja_el_tope_y_sin_tope_no_se_abre_nada(m):
    revelado = lambda q: [x for x in frases(q) if "conoce" in x]  # noqa: E731
    s = servicio(m.almacen)
    de = lambda n: s.abrir(V, usr("jugador"), Seleccion(personaje_id=ANA, sesiones={P1_: n}))  # noqa: E731
    assert [len(revelado(de(n))) for n in (1, 2, 3, 4, 99)] == [0, 1, 2, 2, 2]
    assert [x.titulo for x in de(99).sesiones()] == [f"Sesión {n}" for n in (1, 2, 3, 4)]      # el tope de Ana es 4
    a = Accesos()
    a.perspectivas[ANA] = type(a.perspectivas[ANA])(ANA, P1_, {})
    q = servicio(m.almacen, a).abrir(V, usr("jugador"), Seleccion(personaje_id=ANA))
    assert revelado(q) == [] and q.sesiones() == [] and q.revelaciones() == []


def test_peticion_mal_formada():
    s = servicio(Mundo().almacen)
    for sel in (Seleccion(personaje_id=ANA, ver_como=ANA), Seleccion(sesiones={P1_: -1}), Seleccion(sesiones={P1_: True}),
                Seleccion(ambito_id=7)):
        with pytest.raises(PeticionInvalida):
            s.abrir(V, usr("jugador"), sel)
    q = s.abrir(V, usr("jugador"))
    for f in (lambda: q.afirmaciones(desde=-1), lambda: q.afirmaciones(limite=10**6), lambda: q.buscar(" "), lambda: q.vecindad(ANA, 99),
              lambda: q.linea_temporal("todas"), lambda: q.autocompletar("")):
        with pytest.raises(PeticionInvalida):
            f()


# ----------------------------------------------------------------- «ver como»
@pytest.mark.parametrize("quien", ["general", "director"])
def test_ver_como_es_la_proyeccion_exacta_del_personaje_y_queda_auditado(m, quien):
    s, ids = servicio(m.almacen), ids_de(m.almacen)
    for personaje in (ANA, BRUNO):
        suya = en_bytes(s.abrir(V, usr("jugador"), Seleccion(personaje_id=personaje)), ids)
        assert en_bytes(s.abrir(V, usr(quien), Seleccion(ver_como=personaje)), ids) == suya
    assert [(r.usuario_id, r.personaje_id, r.ambito_id, r.instante) for r in s.registro] == \
        [(usr(quien), x, P1_, T) for x in (ANA, BRUNO)]


def test_ver_como_exige_rol_y_sin_auditoria_no_se_abre(m):
    s = servicio(m.almacen)
    for quien in ("jugador", "miembro", "admin", None):               # sin rol: lo mismo exista o no el personaje
        for p in (ANA, NADIE):
            with pytest.raises(SinPermiso):
                s.abrir(V, usr(quien) if quien else None, Seleccion(ver_como=p))

    def falla(_):
        raise OSError("disco lleno")
    s._auditar = falla
    with pytest.raises(OSError):
        s.abrir(V, usr("director"), Seleccion(ver_como=ANA))


def test_la_lectura_no_escribe(m):
    antes, n = copy.deepcopy(m.almacen.nodos), m.almacen.escrituras
    for lector in LECTORES:
        en_bytes(abrir(m, lector), ids_de(m.almacen)[:20])
    assert m.almacen.nodos == antes and m.almacen.escrituras == n


# ----------------------------------------------------------------- casos A-O
def test_a_j_cada_partida_y_cada_direccion_ve_lo_suyo(m):
    una, otra = frases(abrir(m, "directora de P1")), frases(abrir(m, "directora de P2"))
    assert "Bruno — conoce — la verdad" in una and not any("conoce" in x or "traiciona" in x for x in otra)
    assert any("Marta" in x for x in otra) and not any("Marta" in x for x in una)


def test_c_d_o_cada_personaje_conserva_lo_suyo(m):
    ana, bruno = abrir(m, "ana"), abrir(m, "bruno")
    c = ana.afirmacion(clm("conoce-ana"))
    assert (c.evidences, c.revelada_desde_sesion, c.fuente_revelacion_es, c.nivel_visibilidad) == \
        ([], None, "Revelado por la dirección en la sesión «Sesión 3»", None)
    for q, i in ((bruno, "conoce-ana"), (ana, "conoce-bruno"), (ana, "conoce-nadie")):
        with pytest.raises(NoEncontrado):
            q.afirmacion(clm(i))
    assert bruno.afirmacion(clm("conoce-bruno")).fuente_revelacion_es == "Revelado por la dirección"   # en la 5, que no se le enseña
    assert {r.destinatario_es for r in ana.revelaciones()} == {None}          # no se dice a quién más
    assert {r.destinatario_es for r in abrir(m, "directora de P1").revelaciones()} == {"Ana", "Bruno", "Grupo Compañía"}


def test_g_identidad_oculta_son_dos_fichas(m):
    q = abrir(m, "dirección general")
    assert sorted(sorted(e.nombres) for e in q.equivalencias(BRUNO)) == [["Ana", "Bruno"], ["Bruno", "El Cuervo"]]
    assert q.ficha(CUERVO).entity_id != q.ficha(BRUNO).entity_id
    assert abrir(m, "bruno").equivalencias(BRUNO) == []


def test_i_rumor_y_verdad(m):
    rumor = "Rumor (rumorea): Bruno — roba — el grano"
    assert rumor in frases(abrir(m, "ana")) and "Bruno — no roba — el grano" not in frases(abrir(m, "ana"))
    assert {rumor, "Bruno — no roba — el grano"} <= set(frases(abrir(m, "dirección general")))
    r = abrir(m, "ana").buscar("grano").elementos
    assert [x.titulo_es for x in r] == [rumor]                               # nunca se busca o se lista como hecho


def test_n_una_revocacion_se_nota_en_la_consulta_siguiente():
    w = Mundo()
    s = servicio(w.almacen)
    ver = lambda: s.abrir(V, usr("jugador"), Seleccion(personaje_id=ANA))  # noqa: E731
    assert ver().afirmacion(clm("conoce-ana"))
    d = Destinatario(tipo="personaje", id=ANA)
    e = [elemento("afirmacion", clm("conoce-ana"))]
    original = revelacion(P1, e, d, 3)
    w.ok(w.esc.apply_revelation(revelacion(P1, e, d, 3, revoca_a=original.revelacion_id)))
    with pytest.raises(NoEncontrado):
        ver().afirmacion(clm("conoce-ana"))
    assert len(ver().revelaciones()) == 1                                    # queda la del grupo


# ----------------------------------------------------------------- estado y avisos según el lector
def test_estado_y_avisos_dependen_de_lo_que_ve_cada_uno(m):
    assert abrir(m, "ana").afirmacion(clm("guarda-1")).state == "reemplazada"
    general = abrir(m, "dirección general")
    assert general.afirmacion(clm("guarda-1")).state == "vigente"            # la sostiene el documento secreto
    avisos = {(a.texto_es, a.nivel_publicado.value, a.nivel_fuente.value) for a in general.avisos()}
    assert ("Ana — vive en — Puerto", "general", "secreto") in avisos
    assert all(abrir(m, x).avisos() == [] for x in LECTORES if x != "dirección general")
    a = Accesos()                                            # ve los dos niveles, pero no clasifica
    c = a.cuentas[usr("general")]
    a.cuentas[usr("general")] = type(c)(**{**c.__dict__, "permisos": {R: c.permisos[R] - {"clasificar"}}})
    q = servicio(m.almacen, a).abrir(V, usr("general"), Seleccion(ambito_id=P1_))
    assert q.avisos() == [] and q.afirmacion(clm("ana-sombra"))
    assert b"revision" not in general.exportar()                             # la revisión del grafo no se muestra


def test_lo_que_dice_a_la_vista_un_documento_que_no_ve_mantiene_vigente_lo_que_lee_hasta_que_alguien_lo_cierra():
    """El cuaderno tiene algo secreto, así que nace secreto entero, con una cita suya a la vista. Quien no ve el cuaderno lee la cita, sin que se le
    diga de dónde es, y el hecho sigue vigente por ella. Si alguien cierra el cuaderno, no notaría que está."""
    w = Mundo()
    l = Lote("cuaderno", doc="cuaderno")
    l.ruta = f"{oculto()}.txt"
    l.frase("Bruno lo sabe todo", nivel="secreto", citada=False)
    l.afirma(l.referir(ANA), "guarda", "la llave", cita := l.frase("Ana guarda aún la llave"))
    w.lote(l)
    assert ocultos_en(abrir(w, "dirección general").exportar().decode())                                 # si no, no se prueba nada

    def lee():
        q = abrir(w, "ana")
        x = q.afirmacion(clm("guarda-1"))
        assert not q._p.ve_registro(M.DOCUMENTO, l.doc) and not ocultos_en(q.exportar().decode())
        return x.state, [(c.quote, bool(c.document_title)) for c in x.evidences]
    assert lee() == ("vigente", [("Ana guarda la llave", True), ("Ana guarda aún la llave", False)])
    corregir(w, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, "el cuaderno no lo lee nadie")
    for i in (w.almacen.nodos[(M.EVIDENCIA, V, cita)]["chunk_id"], cita):
        corregir(w, "cambiar_visibilidad", [i], {"nivel": "general"}, f"esto sí: {i}")                      # lo cierra solo el documento
    assert lee() == ("reemplazada", [("Ana guarda la llave", True)])


def test_una_cita_cuyo_documento_no_ve_va_sin_nada_de_el_ni_que_diga_que_falta():
    """Ni por el orden: por la ruta iría antes el abrojo. Ni por salir dos veces una frase que está en dos documentos. Ni en un recuento."""
    w, hecho = Mundo(), clm("pozo")
    antes = abrir(w, "anónimo").resumen().documents
    suyos = dict(reservado_por_una_frase(w, doc, texto, "pozo") for doc, texto in (
        ("abrojo", "Vio Ana el pozo"), ("brezo", "Ana vio el pozo"), ("cardo", "Ana vio el pozo")))
    q, todo = abrir(w, "anónimo"), abrir(w, "dirección general")
    citas = q.afirmacion(hecho).evidences
    assert [(c.quote, c.document_title, c.vault_path, c.page, c.char_start, c.char_end) for c in citas] == [
        (x, "", "", None, 0, len(x)) for x in ("Ana vio el pozo", "Vio Ana el pozo")]
    assert [(c.quote, bool(c.document_title)) for c in todo.afirmacion(hecho).evidences] == [
        ("Vio Ana el pozo", True), ("Ana vio el pozo", True), ("Ana vio el pozo", True)]
    assert q.resumen().documents == antes and todo.resumen().documents > antes
    assert q.documentos_de(suyos.values()) == {} and {*todo.documentos_de(suyos.values()).values()} == {*suyos}
    for cita in suyos.values():
        with pytest.raises(NoEncontrado):
            q.cita(cita)
    dicho = q.exportar().decode() + str(q._p.donde_se_lee("pozo")[0].contexto_es)
    assert not [x for x in ("abrojo", "brezo", "cardo", *suyos) if x in dicho]


def test_una_frase_que_lee_con_su_documento_no_sale_otra_vez_sin_el():
    """La dicen la crónica y un documento que no ve: dos citas, una sin pie, dirían que hay otro. Quien ve los dos lee las dos."""
    w, texto = Mundo(), "Ana guarda la llave"
    doc, cita = reservado_por_una_frase(w, "abrojo", texto, "pozo")
    l = Lote("pregón", doc="pregón")
    l.afirma(l.referir(ANA), "vio", "el pozo", l.frase(texto), clave="pozo")
    w.lote(l)
    q, todo = abrir(w, "anónimo"), abrir(w, "dirección general")
    lee = lambda q: [(c.quote, bool(c.document_title)) for c in q.afirmacion(clm("pozo")).evidences]  # noqa: E731
    assert lee(q) == [(texto, True)] and lee(todo) == [(texto, True)] * 2
    assert q._p.ve_registro(M.EVIDENCIA, cita) and cita not in q.exportar().decode() and doc not in q.exportar().decode()


def test_entre_lo_revelado_una_frase_no_sale_dos_veces_si_no_se_ve_de_donde_es_una():
    w, citas = Mundo(), []
    for doc, nivel in (("pregón", None), ("abrojo", "secreto")):
        l = Lote(doc, ambito=P1, nivel="partida", doc=doc)
        l.frase(f"Nadie más sabe lo del {doc}", nivel=nivel, citada=False)
        citas.append(l.frase("Ana guarda la llave"))
        l.afirma(l.referir(ANA), "guarda", "la llave", citas[-1], clave=f"llave-{doc}")
        w.lote(l)
    w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("evidencia", i) for i in citas], Destinatario(tipo="personaje", id=BRUNO), 3)))
    dice = lambda quien: [x.elemento.id for r in abrir(w, quien).revelaciones() for x in r.elementos if x.elemento.id in citas]  # noqa: E731
    assert dice("bruno") == citas[:1] and sorted(dice("directora de P1")) == sorted(citas)


def test_el_documento_de_una_cita_es_el_que_dice_el_escritor(m):
    """`documento_de` no repite decisiones: tiene que dar lo mismo que `documento_de_la_cita` a cada lector."""
    w, casos = Mundo(), set()
    reservado_por_una_frase(w, "abrojo", "Vio Ana el pozo", "pozo")
    for lector in LECTORES:
        p = abrir(w, lector)._p
        for r in p._b.todos(M.EVIDENCIA):
            suyo = documento_de_la_cita(p._b, r["id"], p._ctx)
            assert p.documento_de(r["id"]) == (suyo and suyo["id"]) and p.ve_registro(M.EVIDENCIA, r["id"]) == visible(p._b, M.EVIDENCIA, r["id"], p._ctx)
            casos.add((p.ve_registro(M.EVIDENCIA, r["id"]), suyo is not None))
    assert casos == {(True, True), (True, False), (False, False)}                                          # si no, no se prueba nada


def test_un_nombre_que_ya_solo_dice_en_secreto_una_fuente_no_se_ve_aunque_se_vea_su_cita():
    w, docs, citas = Mundo(), [], []
    for doc, solo in (("uno", None), ("dos", "secreto")):
        l = Lote(doc, ambito=P1, nivel="partida", doc=doc)
        eva = l.entidad("Eva", e := l.frase(f"A Eva la llaman la Garza, dice {doc}"))
        motor = solo and {"nivel": solo, "origen": "indicada_en_texto", "reason_code": "prueba", "reason_es": "lo dice el texto"}
        l.ents[eva]["aliases"] = [{"text": "la Garza", "kind": "alias", "evidence_ids": [e], "restriccion_propuesta": motor}]
        w.lote(l)
        docs.append(l.doc)
        citas.append(e)
    garza, = (r["id"] for (e, _, _), r in w.almacen.nodos.items() if e == M.NOMBRE and r["texto"] == "la Garza")
    ve = lambda quien: abrir(w, quien)._p.ve_registro(M.NOMBRE, garza)  # noqa: E731
    assert ve("ana") and ve("directora de P1")
    w.ok(w.esc.retirar_fuente(V, docs[0], autor="direccion", motivo="no era de aquí"))
    assert abrir(w, "ana")._p.ve_registro(M.EVIDENCIA, citas[1])                                           # si no, no se prueba nada
    assert not ve("ana") and ve("directora de P1")


def test_participantes_y_contradicciones_por_sus_citas(m):
    """Cada papel lo ve quien ve su afirmación y una cita de la fuente que la coloca en el evento."""
    papeles = lambda q: {(p.label, p.rol.code) for p in q.evento(TREGUA).participantes}  # noqa: E731
    firmantes = {("Ana", "firmante"), ("Bruno", "firmante")}
    general = abrir(m, "dirección general")
    assert papeles(general) == firmantes | {("Bruno", "traidor")} and [c.nota_es for c in general.contradicciones()] == ["Sombra lo desmiente"]
    for lector in ("ana", "anónimo", "directora de P1"):
        assert papeles(abrir(m, lector)) == firmantes and abrir(m, lector).contradicciones() == []


@pytest.mark.parametrize("nivel", ["general", "secreto"])
def test_una_contradiccion_la_ve_quien_ve_la_fuente_que_la_senala(nivel):
    """Las dos afirmaciones son públicas. La nota es de la primera fuente, que puede no ser la que ve el lector."""
    w = Mundo()
    antes = abrir(w, "anónimo").contradicciones()
    l = Lote("disputa", nivel=nivel, doc="disputa")
    a, b = l.frase("Ana vive en Puerto, dice uno"), l.frase("Bruno vive en Puerto, dice otro")
    ids = [l.afirma(l.referir(x), "vive_en", l.referir(PUERTO), e, clave=f"d-{x}") for x, e in ((ANA, a), (BRUNO, b))]
    l.contras.append({"contradiction_id": derive_id("ctr", V, "d"), "claim_ids": ids, "kind": "incompatibles", "note_es": "no pueden ser los dos"})
    w.lote(l)
    q = abrir(w, "anónimo")
    assert q.afirmacion(clm("ana-puerto")) and q.afirmacion(clm("bruno-puerto"))
    if nivel == "secreto":
        assert q.contradicciones() == antes == []
    else:
        c, = q.contradicciones()
        assert set(c.claim_ids) == {clm("ana-puerto"), clm("bruno-puerto")} and c.nota_es is None
    assert "no pueden ser los dos" in {x.nota_es for x in abrir(w, "dirección general").contradicciones()}


def test_el_lugar_de_un_evento_que_aporta_una_fuente_oculta_solo_lo_ve_quien_ve_esa_fuente():
    """La feria no tenía lugar: lo añaden una fuente secreta o una pública, cada una con su registro."""
    def con(nivel):
        w = Mundo(sin={"cerrado"})
        l = Lote("primero", doc="primero")
        x = l.frase("Hubo una feria")
        l.eventos.append({"event_id": l.entidad("la feria", x, is_event=True), "evidence_ids": [x], "decision": DECIDIDO})
        w.lote(l)
        l = Lote("lugar", nivel=nivel, doc="lugar")
        x = l.frase("La feria fue en Puerto")
        l.eventos.append({"event_id": l.entidad("la feria", x, is_event=True), "place_entity_id": l.referir(PUERTO), "evidence_ids": [x],
                          "decision": DECIDIDO})
        w.lote(l)
        return {n: abrir(w, n).evento(derive_id("ent", V, "la feria")) for n in ("anónimo", "dirección general")}
    publico, secreto = con("general"), con("secreto")
    lugares = lambda v: [x.lugar for x in v.lugares]  # noqa: E731
    assert lugares(publico["anónimo"]) == lugares(secreto["dirección general"]) == ["Puerto"] and len(publico["anónimo"].evidences) == 2
    assert lugares(secreto["anónimo"]) == [] and len(secreto["anónimo"].evidences) == 1


def test_las_fechas_de_un_acontecimiento_salen_en_el_orden_de_la_cronologia():
    """El 998 es anterior al 1302, aunque escrito vaya detrás."""
    w, l = Mundo(), Lote("otra", doc="otra")
    x = l.frase("La tregua se firmó en 998")
    l.eventos.append({"event_id": l.entidad("la tregua", x, is_event=True), "evidence_ids": [x], "decision": DECIDIDO,
                      "time": {"precision": "exacta", "calendar": "de Puerto", "start": "998", "original_text": "998"}})
    w.lote(l)
    q = abrir(w, "anónimo")
    en_la_linea = [i.time.start for i in q.linea_temporal(DimensionTemporal.mundo).elementos if i.event_id == TREGUA]
    assert [f.tiempo.start for f in q.evento(TREGUA).fechas] == en_la_linea == ["998", "1302"]


@pytest.mark.parametrize("nivel", ["general", "secreto"])
def test_dos_fuentes_que_no_coinciden_dan_cada_una_su_lugar_y_su_fecha_a_quien_ve_las_dos(nivel):
    """Quien solo ve una recibe lo mismo que si la otra no existiera. Una misma fecha con otras palabras no son dos."""
    w, CRONICA, VALLE = Mundo(), "Ana y Bruno firmaron la tregua en 1302", "La tregua se firmó en el Valle el año 1305"
    l = Lote("otra", nivel=nivel, doc="otra")
    otra, igual = l.frase(VALLE), l.frase("La tregua es del año 1302")
    tregua, valle = l.entidad("la tregua", otra, igual, is_event=True), l.entidad("el Valle", otra)
    for cita, lugar, inicio in ((otra, valle, "1305"), (igual, None, "1302")):
        l.eventos.append({"event_id": tregua, "evidence_ids": [cita], "decision": DECIDIDO, **({"place_entity_id": lugar} if lugar else {}),
                          "time": {"precision": "exacta", "calendar": "de Puerto", "start": inicio, "original_text": f"el año {inicio}"}})
    w.lote(l)
    citas = lambda x: {c.quote for c in x.evidences}  # noqa: E731
    q = abrir(w, "dirección general" if nivel == "secreto" else "anónimo")
    v = q.evento(TREGUA)
    assert {x.lugar: citas(x) for x in v.lugares} == {"Puerto": {CRONICA}, "el Valle": {VALLE}}
    assert {x.tiempo.start: citas(x) for x in v.fechas} == {"1302": {CRONICA, "La tregua es del año 1302"}, "1305": {VALLE}} and len(v.fechas) == 2
    assert [i.time.start for i in q.linea_temporal(DimensionTemporal.mundo).elementos if i.event_id == TREGUA] == ["1302", "1305"]
    assert all(TREGUA in q.ficha(i).events for i in (PUERTO, valle))
    if nivel == "secreto":
        fuga = diferencias(abrir(w, "anónimo"), abrir(Mundo(), "anónimo"), w.almacen)
        assert not fuga, fuga


def test_dos_registros_de_la_misma_persona_son_un_participante():
    """La fuente la nombra de dos maneras; al fundirlas quedan dos registros con la misma entidad."""
    w = Mundo()
    l = Lote("doble", doc="doble")
    e = l.frase("Anita firmó la tregua")
    c = l.afirma(l.entidad("Anita", e), "firma", l.entidad("la tregua", e, is_event=True), e, clave="anita-tregua")
    l.eventos.append({"event_id": TREGUA, "evidence_ids": [e], "claim_ids": [c], "decision": DECIDIDO, "participants": [
        {"entity_id": derive_id("ent", V, "Anita"), "role": {"code": "firmante", "label_es": "firmante"}, "claim_id": c}]})
    w.lote(l)
    assert {"Anita", "Ana"} < {p.label for p in abrir(w, "anónimo").evento(TREGUA).participantes}
    corregir(w, "fusionar", [ANA, derive_id("ent", V, "Anita")], {"superviviente": ANA, "revela_identidad": True})
    ps = [(p.label, p.rol.code, p.claim_id) for p in abrir(w, "anónimo").evento(TREGUA).participantes]
    assert len(ps) == len(set(ps)) and "Anita" not in {x[0] for x in ps}


def test_una_fuente_retirada_y_lo_anulado_no_se_ven():
    w = Mundo()
    cronica = derive_id("doc", V, "cronica")
    w.esc.retirar_fuente(V, cronica, autor="direccion", motivo="era falsa")
    for lector in ("anónimo", "dirección general"):
        q = abrir(w, lector)
        assert cronica not in {d.document_id for d in q.documentos().elementos}
        assert "Ana y Bruno firmaron la tregua en 1302".encode() not in q.exportar()
    assert "Ana — firma — la tregua" not in frases(abrir(w, "anónimo"))
    w = Mundo()
    nueva = corregir(w, "separar", [ANA], {"tipo": {"code": "persona", "label_es": "persona"}, "nombre": "Ana la Vieja", "afirmaciones": [], "nombres": []})
    assert "Ana la Vieja".encode() in abrir(w, "dirección general").exportar()
    corregir(w, "deshacer", [ANA], motivo="no eran dos", undo_of=nueva)
    assert "Ana la Vieja".encode() not in abrir(w, "dirección general").exportar()


def test_sin_ningun_nombre_a_la_vista_se_muestra_la_cita_y_nunca_el_id():
    w = Mundo()
    sin_nombre(w)
    q = abrir(w, "anónimo")
    c = q.afirmacion(clm("dama"))
    assert (c.subject_label, c.object_label) == ("Ana", textos.SIN_NOMBRE) and {f"«{BUSCA}»", f"«{FUE}»"} <= set(frases(q))
    v = next(v for v in q._p.eventos.values() if v.label == f"«{FUE}»")
    assert ([x.lugar for x in v.lugares], [(p.entity_id, p.label) for p in v.participantes]) == (["Puerto"], [(None, textos.SIN_NOMBRE)])
    assert q.evento(v.event_id) == v and q.vecindad(ANA).nodes and q.buscar("tejados").total == 1
    assert not any(i.encode() in en_bytes(q, []) for i in (DAMA, BAILE))
    for i in (DAMA, BAILE, c.object_entity_id):
        with pytest.raises(NoEncontrado):
            q.ficha(i)
    general = abrir(w, "dirección general")
    assert general.ficha(DAMA).preferred_label == "la Dama Gris" and general.evento(BAILE).label == "el baile"


def test_una_frase_que_vuelve_en_otra_version_se_cita_una_vez():
    w = Mundo()
    for rev, contenido, objeto in ((1, "uno", "un espejo"), (2, "dos", "un peine"), (3, "uno", "un espejo")):
        vaiven(w, rev, contenido, objeto)
    assert len([r for (e, _, _), r in w.almacen.nodos.items() if e == M.EVIDENCIA and r["cita"] == "Ana colecciona un espejo"]) == 2
    q = abrir(w, "anónimo")
    c = q.afirmacion(clm("vaiven-1"))
    assert len(c.evidences) == 1 and c.state == "vigente"
    assert next(d.fragmentos for d in q.documentos(limite=200).elementos if "vaiven" in d.ruta) == 1


def test_la_posicion_de_una_cita_solo_la_ve_quien_clasifica(m):
    def cita(lector):
        return abrir(m, lector).afirmacion(clm("mixto")).evidences[0]
    e = cita("anónimo")
    assert (e.char_start, e.char_end) == (0, len(e.quote)) and cita("dirección general").char_start == len(PASAJE) + 1


def test_un_tipo_que_solo_dice_una_cita_oculta_no_se_ve():
    """Ni en la ficha, ni en el árbol o el grafo, ni buscándolo: contesta como si no lo dijera nadie."""
    w = Mundo()
    l = Lote("doble", doc="doble")
    a, b = l.frase("Nicolás vive en el molino"), l.frase("Nicolás es el asesino", nivel="secreto")
    quien = l.entidad("Nicolás", a, b, entity_type={"code": "asesino", "label_es": "asesino"})
    l.afirma(quien, "vive_en", "el molino", a, clave="doble")
    w.lote(l)
    corregir(w, "cambiar_visibilidad", [l.doc], {"nivel": "general"}, "se abre el documento")
    q, todo = abrir(w, "anónimo"), abrir(w, "dirección general")
    assert (q.ficha(quien).entity_type.code, todo.ficha(quien).entity_type.code) == ("entidad", "asesino")
    assert b"asesino" not in q.exportar() + en_bytes(q, []) and q.buscar("asesino").total == 0 and todo.buscar("asesino").total
    assert "asesino" not in {n.key for n in q.arbol()} and "asesino" in {n.key for n in todo.arbol()}
    assert q.ficha(ANA).entity_type.code == "persona"


# ----------------------------------------------------------------- coste
class Contado:
    """Un almacén que cuenta las cargas enteras y tarda en darlas."""

    def __init__(self, almacen):
        self.almacen, self.cargas = almacen, 0

    def leer_con(self, vault_id, trabajo):
        def contado(tx):
            fuera = self

            class Tx:
                vault_id = tx.vault_id

                def leer(self, *a):
                    return tx.leer(*a)

                def listar(self, etiqueta):
                    if etiqueta == M.ENTIDAD:
                        fuera.cargas += 1
                        time.sleep(0.05)
                    return tx.listar(etiqueta)
            return trabajo(Tx())
        return self.almacen.leer_con(vault_id, contado)


def test_sin_acceso_no_se_carga_nada_y_una_carga_sirve_a_todos(m):
    a, puertas = Contado(m.almacen), Accesos()
    puertas.publica = False
    s = servicio(a, puertas)
    for quien in (None, usr("nadie"), usr("expulsada")):
        with pytest.raises(NoEncontrado):
            s.abrir(V, quien)
    assert a.cargas == 0
    with ThreadPoolExecutor(6) as e:
        assert len({id(x) for x in e.map(lambda _: s.publicado(V), range(6))}) == 1
    assert a.cargas == 1


def test_la_cache_se_acota_por_memoria(m):
    for maximo, quedan in ((1, 1), (1 << 40, len(LECTORES))):
        s = servicio(m.almacen, cache_bytes=maximo)
        for usuario, sel, _ in LECTORES.values():
            s.abrir(V, usuario, sel)
        assert len(s._proyecciones._hechas) == quedan


def test_correcciones_solo_para_quien_ve_todo_lo_que_tocaron(m):
    assert {a.reason_es for a in abrir(m, "dirección general").auditoria()} >= {"Sombra no es su madre", "alias", "identidad"}
    assert all(abrir(m, x).auditoria() == [] for x in LECTORES if x != "dirección general")


def test_fusion_deja_una_sola_ficha_y_conserva_los_nombres():
    w = Mundo()
    l = Lote("doble", doc="doble")
    e = l.frase("Anita vive en Puerto")
    l.afirma(l.entidad("Anita", e), "vive_en", l.referir(PUERTO), e, clave="anita-puerto")
    w.lote(l)
    anita = derive_id("ent", V, "Anita")
    corregir(w, "fusionar", [ANA, anita], {"superviviente": ANA, "revela_identidad": True})
    q = abrir(w, "anónimo")
    with pytest.raises(NoEncontrado):
        q.ficha(anita)
    assert "Anita" in [a.text for a in q.ficha(ANA).aliases] and frases(q).count("Ana — vive en — Puerto") == 1
    assert len(q.afirmacion(clm("ana-puerto")).evidences) == 2


# ----------------------------------------------------------------- consultas
def test_el_tiempo_no_mezcla_dimensiones(m):
    q = abrir(m, "ana")
    por = {d: q.linea_temporal(d).elementos for d in DimensionTemporal}
    assert all(i.dimension == d for d, xs in por.items() for i in xs)
    assert {(i.event_id or i.claim_id, i.time.start) for i in por["mundo"]} == {(TREGUA, "1302"), (clm("ana-tregua"), "1302")}
    assert [(i.session_order, i.label_es) for i in por["revelacion"]] == [(2, "Bruno — conoce — el santo y seña"),
                                                                          (3, "Bruno — conoce — la contraseña")]
    assert {i.session_order for i in por["sesion_origen"]} == {1} and len(por["sesion_origen"]) == 3   # sin las reveladas sin cita
    assert len(por["registro"]) == q.resumen().claims and por["vigencia"] == []


def test_el_numero_de_una_sesion_solo_lo_recibe_quien_la_dirige(m):
    """A Bruno solo se le enseñan las compartidas: con sus números sabría cuántas hubo sin él."""
    def numeros(x):
        if isinstance(x, dict):
            return [v for k, v in x.items() if k in ("orden", "sesion_orden", "revelada_desde_sesion", "desde_sesion_orden") and v is not None] + \
                [n for v in x.values() for n in numeros(v)]
        return [n for v in x for n in numeros(v)] if isinstance(x, list) else []
    lee = lambda quien: json.loads(abrir(m, quien).exportar())  # noqa: E731
    assert numeros(lee("directora de P1")) and not numeros(lee("ana")) and not numeros(lee("bruno"))
    q = abrir(m, "bruno")
    assert [s.titulo for s in q.sesiones()] == ["Sesión 2", "Sesión 4", "Sesión 6"]
    assert [(r.sesion_titulo, r.texto_es) for r in q.revelaciones()] == [
        ("Sesión 2", "Revelado por la dirección en la sesión «Sesión 2»"), (None, "Revelado por la dirección")]


def test_las_revelaciones_no_dicen_entre_que_sesiones_cae_una_que_no_se_ve():
    """Bruno ve la 2 y la 4. Lo que se le reveló en las que no ve sale igual si es todo de la 5 que de la 3 y la 5."""
    def las_de(orden: int) -> list[list[dict]]:
        w = Mundo()
        for clave, n in (("ana", 4), ("nadie", orden)):                       # otra, ya en `Mundo`, en la 5
            w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("afirmacion", derive_id("clm", V, f"conoce-{clave}"))],
                                                   Destinatario(tipo="personaje", id=BRUNO), n)))
        q = servicio(w.almacen).abrir(V, usr("jugador"), Seleccion(personaje_id=BRUNO))
        dirige = [r.sesion_orden for r in servicio(w.almacen).abrir(V, usr("director"), Seleccion(ambito_id=P1_)).revelaciones()]
        assert len(dirige) == 5 and dirige == sorted(dirige)                  # quien dirige, en su orden
        return [[{k: v for k, v in r.items() if k != "revelacion_id"} for r in rs]
                for rs in ([r.model_dump(mode="json") for r in q.revelaciones()], json.loads(q.exportar())["revelaciones"])]
    juntas, separadas = las_de(5), las_de(3)
    assert juntas == separadas
    for rs in juntas:
        assert [r["sesion_titulo"] for r in rs] == ["Sesión 2", "Sesión 4", None, None]


def test_grafo_y_paginas(m):
    q = abrir(m, "ana")
    assert sorted([n.label for n in g.nodes] for g in q.rutas(ANA, BRUNO)) == \
        [["Ana", "Bruno", "Puerto"], ["Ana", "Bruno", "la tregua"]]
    creencia = [e for e in abrir(m, "dirección general").vecindad(BRUNO, 2).edges if e.modality != "hecho"]
    assert [(e.texto_es, e.modality.value) for e in creencia] == [("Bruno — desea a — Eva (deseo)", "deseo")]
    assert len(abrir(m, "dirección general").rutas(ANA, SOMBRA)[0].edges) == 1
    v = q.vecindad(ANA)
    assert {n.label for n in v.nodes} == {"Ana", "Puerto", "la tregua"} and not v.truncated and q.vecindad(ANA, limite=2).truncated
    paginas = [q.afirmaciones(desde=d, limite=3) for d in range(0, 12, 3)]
    assert [c.claim_id for p in paginas for c in p.elementos] == [c.claim_id for c in q.afirmaciones().elementos]
    assert {p.total for p in paginas} == {q.resumen().claims}


def test_la_via_semantica_solo_recibe_textos_visibles(m):
    recibidos: list = []

    class Espia:
        def puntuar(self, consulta, ts):
            recibidos.extend(ts)
            return [0.5] * len(ts)
    q = abrir(m, "ana", puntuador=Espia())
    assert q.buscar("cualquier cosa").total == len(recibidos) == q.resumen().entities + q.resumen().claims
    assert not any(x in " ".join(recibidos) for x in ("Sombra", "Heredera", "Cuervo", "Marta", "mapa", "traición"))


# ----------------------------------------------------------------- instantánea y textos
def test_la_proyeccion_guardada_es_solo_de_ese_lector_y_esa_instantanea(m):
    """Un mismo servicio atiende a todos, dos veces y en desorden: cada uno recibe siempre lo suyo."""
    ids, s = ids_de(m.almacen)[:40], servicio(m.almacen)
    solo = {n: en_bytes(abrir(m, n), ids) for n in LECTORES}
    for n in [*LECTORES, *reversed(LECTORES)]:
        usuario, sel, _ = LECTORES[n]
        assert en_bytes(s.abrir(V, usuario, sel), ids) == solo[n], n
    otro = Mundo(sin={"p1"} | set(LECTORES["miembro sin partida"][2]))      # restaurada, con el mismo número de revisión
    boveda = (M.BOVEDA, V, V)
    otro.almacen.nodos[boveda]["revision"] = m.almacen.nodos[boveda]["revision"]
    usuario, sel, _ = LECTORES["jugador sin personaje"]
    s.abrir(V, usuario, sel)
    s._instantaneas = servicio(otro.almacen)._instantaneas
    assert en_bytes(s.abrir(V, usuario, sel), ids) == en_bytes(servicio(otro.almacen).abrir(V, usuario, sel), ids) != \
        solo["jugador sin personaje"]


def test_no_se_mezclan_dos_revisiones():
    w = Mundo()
    s = servicio(w.almacen)
    original, veces = w.almacen.leer_con, []

    def leer_con(vault_id, trabajo):
        def dentro(tx):
            listar = tx.listar

            def intercalada(etiqueta):
                if etiqueta == M.EVENTO and not veces:       # otra publicación termina a mitad de la carga
                    veces.append(1)
                    corregir(w, "retractar", [clm("ana-puerto")])
                    tx.nodos.update(copy.deepcopy(w.almacen.nodos))
                return listar(etiqueta)
            tx.listar = intercalada
            return trabajo(tx)
        return original(vault_id, dentro)
    w.almacen.leer_con = leer_con
    q = s.abrir(V, None)
    assert veces and "Ana — vive en — Puerto" not in frases(q)
    assert s._instantaneas.de(V).nodo(M.CORRECCION, derive_id("cor", V, "retractar", "prueba")) is not None


@pytest.fixture
def ingiriendo():
    """Una bóveda abierta en la que entra un lote que solo añade: el escritor deja `revision_exigible` como estaba."""
    w = Mundo()
    s = servicio(w.almacen)
    w.ahora, w.s = 0.0, s
    s._instantaneas._cronometro = lambda: w.ahora
    w.sale = lambda: "Ana — toca — el laúd" in frases(s.abrir(V, None))
    assert not w.sale()
    l = Lote("laud", doc="laud")
    l.afirma(l.referir(ANA), "toca", "el laúd", l.frase("Ana toca el laúd"), clave="laud")
    w.lote(l)
    w.boveda = w.almacen.nodos[(M.BOVEDA, V, V)]
    assert w.boveda["revision_exigible"] < w.boveda["revision"]
    return w


def sin_poder_cargar(w, monkeypatch, entretanto=lambda: None):
    """Cada vez que se lee la bóveda entera, otra publicación termina a mitad."""
    original = w.almacen.leer_con

    def leer_con(vault_id, trabajo):
        def dentro(tx):
            listar = tx.listar

            def intercalada(etiqueta):
                if etiqueta == M.EVENTO:
                    tx.nodos[(M.BOVEDA, V, V)] = {**tx.nodos[(M.BOVEDA, V, V)], "revision": tx.nodos[(M.BOVEDA, V, V)]["revision"] + 1}
                    entretanto()
                return listar(etiqueta)
            tx.listar = intercalada
            return trabajo(tx)
        return original(vault_id, dentro)
    monkeypatch.setattr(w.almacen, "leer_con", leer_con)


def test_mientras_se_ingiere_no_se_recarga_con_cada_lote(ingiriendo):
    w = ingiriendo
    w.ahora = Instantaneas.MARGEN_S
    assert not w.sale()
    w.ahora += 1
    assert w.sale()
    assert w.s.publicado(V).revision == w.boveda["revision"]


@pytest.mark.parametrize("marca", ["la nueva", "ninguna", "imposible"])
def test_un_cierre_se_ve_al_momento_aunque_se_este_ingiriendo(ingiriendo, marca):
    """Y si el escritor no lo dice, o dice algo imposible, se sirve siempre lo último."""
    w = ingiriendo
    w.boveda["revision_exigible"] = {"la nueva": w.boveda["revision"], "ninguna": None, "imposible": w.boveda["revision"] + 1}[marca]
    assert w.sale()


def test_lo_que_ordena_una_persona_se_ve_al_momento_aunque_se_este_ingiriendo(ingiriendo):
    w = ingiriendo
    assert not w.sale() and "Ana — vive en — Puerto" in frases(w.s.abrir(V, None))
    corregir(w, "retractar", [clm("ana-puerto")])
    assert "Ana — vive en — Puerto" not in frases(w.s.abrir(V, None))


def test_lo_pendiente_de_decidir_se_ve_al_momento_aunque_se_este_ingiriendo(ingiriendo, monkeypatch):
    """Un aviso solo añade, así que no sube `revision_exigible`; quien decide lo ve ya. Los demás no recargan por eso."""
    w = ingiriendo
    l = Lote("otro lugar", doc="otro lugar")
    e = l.frase("La tregua se firmó en el Valle")
    l.eventos.append({"event_id": l.entidad("la tregua", e, is_event=True), "place_entity_id": l.entidad("el Valle", e), "evidence_ids": [e],
                      "decision": fabrica.decision()})
    assert w.esc.publish(*l.lote()).state == "publicado"        # los dos lugares, y un aviso
    boveda, cargada = w.almacen.nodos[(M.BOVEDA, V, V)], lambda: w.s._instantaneas._ultima[V].revision
    assert boveda["revision_exigible"] <= cargada() < boveda["revision"]
    juega, dirige = w.s.abrir(V, usr("jugador")), w.s.abrir(V, usr("general"))
    assert not juega.avisos() and not juega.propuestas() and not w.sale() and cargada() < boveda["revision"]
    with monkeypatch.context() as mp:
        sin_poder_cargar(w, mp)
        for f in (dirige.avisos, dirige.esperas, dirige.propuestas):     # mejor decirlo que dar una lista a la que le falta algo
            with pytest.raises(NoDisponible):
                f()
        assert not juega.avisos()
    assert "contradiccion" in {a.clase for a in dirige.avisos()} and cargada() == boveda["revision"]


def test_si_no_se_consigue_cargar_vale_la_anterior_un_rato(ingiriendo, monkeypatch):
    w = ingiriendo
    sin_poder_cargar(w, monkeypatch)
    w.ahora = Instantaneas.LIMITE_S
    assert not w.sale()
    with pytest.raises(NoDisponible):                        # para saber si una orden se aplicó, no vale
        w.s.publicado(V)
    w.ahora += 1
    with pytest.raises(NoDisponible):
        w.sale()


def test_tras_no_conseguir_cargar_no_se_reintenta_con_cada_lectura(ingiriendo, monkeypatch):
    w, intentos = ingiriendo, []
    sin_poder_cargar(w, monkeypatch, lambda: intentos.append(1))
    w.ahora = Instantaneas.MARGEN_S + 1
    for _ in range(3):
        assert not w.sale()
    assert len(intentos) == Instantaneas.INTENTOS
    w.ahora += Instantaneas.PAUSA_S
    assert not w.sale() and len(intentos) == 2 * Instantaneas.INTENTOS
    w.boveda["revision_exigible"] = w.boveda["revision"]     # algo se cierra durante la pausa: el respaldo ya no vale
    with pytest.raises(NoDisponible):
        w.sale()
    monkeypatch.undo()
    assert w.sale()


def test_si_no_se_consigue_cargar_tampoco_vale_una_anterior_a_un_cierre(ingiriendo, monkeypatch):
    w = ingiriendo

    def cierre():
        w.boveda["revision_exigible"] = w.boveda["revision"]
    sin_poder_cargar(w, monkeypatch, cierre)
    w.ahora = Instantaneas.LIMITE_S
    with pytest.raises(NoDisponible):
        w.sale()


def test_un_registro_de_otra_boveda_no_se_sirve():
    w = Mundo()
    original = w.almacen.nodos[(M.ENTIDAD, V, ANA)]
    original["vault_id"] = "otra-boveda"
    with pytest.raises(ValueError, match="AISLAMIENTO_BOVEDA"):
        servicio(w.almacen).abrir(V, None)


def test_todo_valor_visible_tiene_texto_en_castellano():
    for clase, tabla in textos._TEXTOS.items():
        assert issubclass(clase, StrEnum) and set(tabla) == {x.value for x in clase}, clase
        assert all(t and not ("_" in t) for t in tabla.values())


# ----------------------------------------------------------------- una pieza visible que depende de otra que no lo es
def test_una_descripcion_exige_ver_todas_las_citas_de_alguna_de_sus_fuentes():
    """Se cierra una cita y nada más: por esa fuente ya no se lee entera. Por otra que dice lo mismo, sí."""
    w = Mundo(sin={"secreto", "correccion"})
    cita, = [r["id"] for (e, _, _), r in w.almacen.nodos.items() if e == M.EVIDENCIA and r["cita"] == "Ana vive en Puerto"]
    lee = lambda quien: b"Vecina de Puerto" in abrir(w, quien).exportar()  # noqa: E731
    assert lee("anónimo")
    corregir(w, "cambiar_visibilidad", [cita], {"nivel": "secreto"}, "solo la cita")
    assert ANA in abrir(w, "anónimo")._p.entidades and not lee("anónimo") and lee("dirección general")
    l = Lote("eco", doc="eco")
    a, b = l.frase("Ana es vecina de Puerto"), l.frase("Ana paga allí sus impuestos")
    l.entidad("Ana", a, b, description_es="Vecina de Puerto", description_evidence_ids=[a, b])
    w.lote(l)
    assert lee("anónimo")
    corregir(w, "cambiar_visibilidad", [b], {"nivel": "secreto"}, "la mitad de lo que resume la otra")
    assert ANA in abrir(w, "anónimo")._p.entidades and not lee("anónimo") and lee("dirección general")


def iguales(nombre, nivel, *citas):
    """Una fuente de P1 que dice que Eva y la Dama son la misma."""
    l = Lote(nombre, ambito=P1, nivel=nivel, doc=nombre)
    l.opera("equivalencia", [l.referir(EVA), l.referir(derive_id("ent", V, "la Dama"))], *map(l.frase, citas))
    return l


@pytest.mark.parametrize("antes", [True, False])
def test_una_identidad_se_ve_por_la_fuente_que_se_ve_y_no_se_nota_que_hay_otra(antes):
    """Llegue antes o después la secreta: ni otra entrada, ni otro orden, ni otro nombre."""
    w, l = Mundo(), Lote("dama", ambito=P1, nivel="partida", doc="dama")
    l.entidad("la Dama", l.frase("La Dama canta en la plaza"))
    w.lote(l)
    ve = lambda quien: [sorted(x.nombres) for x in abrir(w, quien).equivalencias(EVA)]  # noqa: E731
    publica, secreta = iguales("carta", "partida", "Eva es la Dama"), iguales("informe", "secreto", "Bajo la capa de la Dama está Eva")
    if antes:
        w.lote(secreta)
        assert ve("jugador sin personaje") == [] and ve("directora de P1") == [["Eva", "la Dama"]]
    w.lote(publica)
    solo_una = abrir(w, "jugador sin personaje").exportar()
    if not antes:
        w.lote(secreta)
    assert ve("jugador sin personaje") == ve("directora de P1") == [["Eva", "la Dama"]]
    leido = abrir(w, "jugador sin personaje").exportar()
    assert leido == solo_una and b"capa de la Dama" not in leido
    citas = lambda quien: sorted(e.quote for x in abrir(w, quien).equivalencias(EVA) for e in x.evidences)  # noqa: E731
    assert citas("jugador sin personaje") == ["Eva es la Dama"] and len(citas("directora de P1")) == 2
    # Una tercera lo dice con dos citas juntas: si no ve una, la otra no sale como si lo dijera.
    w.lote(iguales("firmas", "partida", "Eva firma con una rosa", "La Dama firma con la misma rosa"))
    assert len(citas("jugador sin personaje")) == 3
    una, = [r["id"] for (e, _, _), r in w.almacen.nodos.items() if e == M.EVIDENCIA and r["cita"] == "Eva firma con una rosa"]
    corregir(w, "cambiar_visibilidad", [una], {"nivel": "secreto"}, "solo la cita")
    assert citas("jugador sin personaje") == ["Eva es la Dama"] and len(citas("directora de P1")) == 4


def test_una_identidad_no_sale_a_quien_no_ve_ningun_nombre_de_una_de_las_dos():
    """Se cierra solo el nombre: la entidad, la identidad y su cita siguen a la vista, y decir que son la misma diría que hay otra."""
    w, l = Mundo(), Lote("dama", ambito=P1, nivel="partida", doc="dama")
    dama = l.entidad("la Dama", l.frase("La Dama canta en la plaza"))
    w.lote(l)
    w.lote(iguales("carta", "partida", "Eva es la Dama"))
    ve = lambda quien: [sorted(x.nombres) for x in abrir(w, quien).equivalencias(EVA)]  # noqa: E731
    assert ve("jugador sin personaje") == [["Eva", "la Dama"]] and abrir(w, "jugador sin personaje").buscar("Dama").total
    corregir(w, "cambiar_visibilidad", [dama], {"nivel": "secreto", "ambito_id": P1_,
                                                "elementos": [elemento("nombre", dama, "la Dama").model_dump(mode="json")]}, "el nombre de la Dama")
    juega = abrir(w, "jugador sin personaje")
    idn, = (r["id"] for (e, _, _), r in w.almacen.nodos.items() if e == M.EQUIVALENCIA and dama in r["entidades"])
    assert juega._p.ve_registro(M.EQUIVALENCIA, idn) and dama not in juega._p.entidades                  # si no, no se prueba nada
    assert ve("jugador sin personaje") == [] and ve("directora de P1") == [["Eva", "la Dama"]]
    todo = en_bytes(juega, [])                                 # ni en listas, ni en el buscador, ni preguntando por ella
    assert not juega.buscar("Dama").total and dama.encode() not in todo and idn.encode() not in todo and b"la Dama" not in todo
    assert dama not in {n.entity_id for n in juega.vecindad(EVA).nodes}
    for f in (juega.ficha, juega.vecindad):
        with pytest.raises(NoEncontrado):
            f(dama)


def test_la_identidad_que_puso_una_persona_no_lleva_citas_y_la_ve_quien_dirige():
    w, l = Mundo(), Lote("dama", ambito=P1, nivel="partida", doc="dama")
    dama = l.entidad("la Dama", l.frase("La Dama canta en la plaza"))
    w.lote(l)
    corregir(w, "fusionar", [EVA, dama], {"superviviente": EVA}, "son la misma")       # sin confirmar que se revela: no se funden
    x, = abrir(w, "directora de P1").equivalencias(EVA)
    assert sorted(x.nombres) == ["Eva", "la Dama"] and not x.evidences and abrir(w, "jugador sin personaje").equivalencias(EVA) == []
    assert abrir(w, "jugador sin personaje").ficha(dama).preferred_label == "la Dama"


def test_una_afirmacion_que_se_situa_por_otra_sale_solo_si_la_otra_se_muestra():
    """La otra sigue siendo general, pero sin ninguna cita a la vista no se muestra: ni ella ni su id."""
    w, l = Mundo(), Lote("fragua", doc="fragua")
    a, b = l.frase("Ana abre la fragua"), l.frase("Antes de eso, Ana cierra el molino")
    otra = l.afirma(l.referir(ANA), "abre", "la fragua", a, clave="fragua")
    l.afirma(ANA, "cierra", "el molino", b, clave="molino", valid_time={"precision": "relativa", "relation": "antes", "relative_to_id": otra,
                                                                         "original_text": "antes de eso"})
    w.lote(l)
    suyas = lambda quien: {otra, clm("molino")} & set(abrir(w, quien)._p.afirmaciones)  # noqa: E731
    assert suyas("anónimo") == {otra, clm("molino")}
    corregir(w, "cambiar_visibilidad", [a], {"nivel": "secreto"}, "solo la cita")
    assert suyas("dirección general") == {otra, clm("molino")} and not suyas("anónimo")
    assert otra.encode() not in abrir(w, "anónimo").exportar()


def test_que_un_hecho_salga_tambien_de_una_cita_que_espera_no_se_dice_a_quien_no_puede_saberlo():
    """Ve el hecho por otra fuente, y la cita que espera. Que esa cita lo dice, no: «por decidir» se lo diría."""
    w, otra, hecho = Mundo(), Lote("mercado", ambito=P1, nivel="partida", doc="mercado"), clm("cuaderno-2-2")
    cuaderno(w, 1)
    ocultar_pasaje(w)
    x = otra.frase("En el mercado conocen a Nora")
    otra.afirma(otra.entidad("Nora", x), "cuenta", COMPRA, x, clave="cuaderno-2-2")
    w.lote(otra)
    l, nodos = cuaderno(w, 2, COMPRA), w.almacen.nodos
    espera, = [k for k, r in nodos.items() if k[0] == M.APOYO and r["afirmacion_id"] == hecho and r["evidencia_id"] in l.evs]
    cita = nodos[espera]["evidencia_id"]
    for k in [k for k, r in nodos.items() if k[0] == M.AVISO and r["clase"] == "nivel"]:      # que no lo diga uno suyo
        del nodos[k]
    clave = (M.AFIRMACION, V, hecho)
    nodos[clave] = {**nodos[clave], "cautela_de": [clm("cuaderno-1-1")], "nivel_humano": True}

    def mira():
        p = abrir(w, "directora de P1")._p
        return hecho in p.afirmaciones, p.por_decidir(M.AFIRMACION, p._b.nodo(M.AFIRMACION, hecho))
    assert mira() == (True, True)                                             # si no, no se prueba nada
    nodos[espera] = {**nodos[espera], "aportes": [f"{cita}|denegado|"]}
    assert mira() == (True, False)


def test_un_hecho_revelado_no_pasa_a_decirse_con_las_palabras_de_una_fuente_mas_cerrada():
    """La que lo decía al revelarlo se da de baja, y queda otra que nadie le abrió."""
    w, hecho, docs = Mundo(), clm("ganzúa"), []
    for doc, nivel, dice in (("bodega", "director", "custodia"), ("posada", "secreto", "escamotea")):
        l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
        l.afirma(l.referir(ANA), "guarda", "la ganzúa", l.frase(f"Ana {dice} la ganzúa"), clave="ganzúa", predicate_original=dice)
        w.lote(l)
        docs.append(l.doc)
        if nivel == "director":
            w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("afirmacion", hecho)], Destinatario(tipo="personaje", id=BRUNO), 3)))
    w.ok(w.esc.retirar_fuente(V, docs[0], autor="direccion", motivo="era falsa"))
    assert "escamotea" in w.almacen.nodos[(M.AFIRMACION, V, hecho)]["contenido"]      # si no, no se prueba nada
    q = abrir(w, "bruno")
    assert q._p.contenido(hecho)["predicate_original"] == "custodia" and b"escamotea" not in q.exportar()


def revelado_y_cerrado():
    """A Bruno se le reveló lo que decía la bodega; después alguien cerró esa cita, y lo dice también otra fuente que nadie le abrió."""
    w, hecho, l = Mundo(), clm("ganzúa"), Lote("bodega", ambito=P1, nivel="director", doc="bodega")
    cita = l.frase("Ana escamotea la ganzúa")
    l.afirma(l.referir(ANA), "guarda", "la ganzúa", cita, clave="ganzúa", predicate_original="escamotea")
    w.lote(l)
    w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("afirmacion", hecho)], Destinatario(tipo="personaje", id=BRUNO), 3)))
    corregir(w, "cambiar_visibilidad", [cita], {"nivel": "secreto"}, "que no lo lea nadie")
    l = Lote("posada", ambito=P1, nivel="secreto", doc="posada")
    l.afirma(l.referir(ANA), "guarda", "la ganzúa", l.frase("Ana custodia la ganzúa"), clave="ganzúa", predicate_original="custodia")
    w.lote(l)
    return w, hecho


def test_un_hecho_revelado_se_dice_siempre_con_las_palabras_con_que_se_revelo():
    w, hecho = revelado_y_cerrado()
    q = abrir(w, "bruno")
    v = q.afirmacion(hecho)
    assert q._p.contenido(hecho)["predicate_original"] == "escamotea" and b"custodia" not in q.exportar()
    assert v.evidences == [] and not v.corrected and not q._p.con_que_lee(hecho)          # de ninguna fuente consta que la lea


def test_un_hecho_revelado_sin_constar_con_que_palabras_no_se_dice_y_quien_dirige_sabe_que_hay_que_repetirlo():
    w, hecho = revelado_y_cerrado()
    faltan = lambda quien: [x.elemento.id for r in abrir(w, quien).revelaciones() for x in r.sin_palabras]  # noqa: E731
    assert hecho in abrir(w, "bruno")._p.afirmaciones and hecho not in faltan("directora de P1")     # si no, no se prueba nada
    for k, r in w.almacen.nodos.items():                                                  # como lo reveló una versión anterior del escritor
        if k[0] == M.CONCESION and hecho in r["elemento_clave"]:
            w.almacen.nodos[k] = {**r, "palabras": None}
    q = abrir(w, "bruno")
    assert hecho not in q._p.afirmaciones and not [x for r in q.revelaciones() for x in r.elementos if x.elemento.id == hecho]
    assert not any(x in q.exportar() for x in (b"escamotea", b"custodia", hecho.encode())) and not faltan("bruno")
    assert hecho in faltan("directora de P1")


@pytest.mark.parametrize("retirado", [False, True])
def test_el_aviso_de_un_hecho_que_sigue_igual_por_lo_que_se_decidio_de_otro_lo_dice_con_lo_que_lee_quien_mira(retirado):
    """Aunque se le revelara con unas palabras que ya no lee en ninguna fuente, o que no consten."""
    w, hecho = revelado_y_cerrado()
    if retirado:
        corregir(w, "retractar", [hecho], motivo="era falso")
    r = w.almacen.nodos[(M.AFIRMACION, V, hecho)]
    aviso = {"id": M.huella("aviso", "de prueba"), "clase": "cierre_copiado", "ambito_id": P1_, "elemento_clave": r["elemento_clave"],
             "afectados": [f"{M.AFIRMACION} {hecho}"], "nivel_publicado": "secreto", "nivel_fuente": "secreto"}
    v = abrir(w, "directora de P1")._p._aviso_de_lo_que_paso(aviso)
    assert (v.copiado_es, v.retirada) == ("hecho", retirado) and "ganzúa" in v.texto_es
    for k, c in w.almacen.nodos.items():
        if k[0] == M.CONCESION and hecho in c["elemento_clave"]:
            w.almacen.nodos[k] = {**c, "palabras": None}
    assert abrir(w, "bruno")._p._texto_hecho(r) is None                     # sin palabras que lea, no le sale


def test_un_aviso_que_espera_tambien_una_cita_que_no_se_ve_no_sale():
    w = Mundo()
    cuaderno(w, 1)
    ocultar_pasaje(w)
    l = cuaderno(w, 2, COMPRA)
    nodos = w.almacen.nodos
    aviso, = [k for k, r in nodos.items() if k[0] == M.AVISO and r["clase"] == "por_decidir" and r["estado"] == "pendiente"]
    cita = (M.EVIDENCIA, V, next(i for i, n in l.evs.items() if n == 0))
    nodos[aviso] = {**nodos[aviso], "evidencias": [cita[2]]}
    esperan = lambda: [e.id for a in abrir(w, "directora de P1").avisos() if a.clase == "por_decidir" for e in a.uno_a_uno]  # noqa: E731
    assert cita[2] in esperan()
    nodos[cita] = {**nodos[cita], "nivel": "denegado"}
    assert not [a for a in abrir(w, "directora de P1").avisos() if a.clase == "por_decidir"]


def test_en_una_sesion_anterior_no_constan_los_que_entraron_despues(m):
    miembros = lambda **sel: {x.personaje_id for g in servicio(m.almacen).abrir(  # noqa: E731
        V, usr("director"), Seleccion(ambito_id=P1_, **sel)).grupos() for x in g.miembros}
    assert {ANA, BRUNO, EVA} <= miembros() and {ANA, BRUNO} <= miembros(sesiones={P1_: 2}) and EVA not in miembros(sesiones={P1_: 2})


def test_pertenecer_a_una_partida_no_deja_ver_como_su_grupo_a_quien_dirige_otra(m):
    a = Accesos()
    a.cuentas[usr("director2")] = Cuenta(usr("director2"), pertenencias=frozenset({CAMPANA.ambito_id, P1_, P2_}), topes={P1_: 6, P2_: 6},
                                         permisos={P2_: frozenset(TODOS)})
    s = servicio(m.almacen, a)
    assert s.abrir(V, usr("director2"), Seleccion(ambito_id=P1_)).resumen()
    for como in (grupo(P1).grupo_id, ANA):
        with pytest.raises(NoEncontrado):
            s.abrir(V, usr("director2"), Seleccion(ver_como=como))
    assert s.abrir(V, usr("director"), Seleccion(ver_como=grupo(P1).grupo_id)).advertencia_es


def test_un_ambito_compartido_sin_nada_a_la_vista_es_como_si_no_existiera(m):
    """Que exista «El libro» ya cuenta algo a quien no puede leer nada en él."""
    pide = lambda w, amb: servicio(w.almacen).abrir(V, usr("miembro"), Seleccion(ambito_id=amb))  # noqa: E731
    assert pide(m, OBRA.ambito_id).resumen()
    vacia = Mundo(sin={"obra"})
    for amb in (OBRA.ambito_id, AJENO):
        with pytest.raises(NoEncontrado):
            pide(vacia, amb)


def test_la_partida_ajena_no_da_lector_ni_a_quien_pregunta_sin_pasar_por_la_lista_de_ambitos(m):
    """`ServicioLectura.alcance` (destinos de un documento, avisos sin nadie) resuelve el lector sin mirar qué ámbitos puede elegir."""
    b = Instantaneas(m.almacen).de(V)
    assert resolver(b, Accesos(), usr("jugador"), Seleccion(ambito_id=P1_), T)
    for amb in (P2_, AJENO):
        with pytest.raises(NoEncontrado):
            resolver(b, Accesos(), usr("jugador"), Seleccion(ambito_id=amb), T)
