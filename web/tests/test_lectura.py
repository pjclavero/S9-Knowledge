"""Casos B07 de la PROPUESTA §6 que la propiedad de no interferencia no dice por sí sola. Cada prueba
protege una regla y se pone roja con su mutación (`herramientas/calibrar_mutaciones.py`)."""
from __future__ import annotations

import copy
from contextlib import contextmanager
from enum import StrEnum

import pytest

from consultar import en_bytes, ids_de
from mundo import (ANA, BRUNO, CUERVO, EVA, LECTORES, P1, P1_, P2_, PUERTO, R, SOMBRA, T, TREGUA, V, Accesos, Lote, Mundo, Seleccion,
                   corregir, derive_id, elemento, revelacion, servicio, usr, Destinatario)
from s9k_contrato.web import DimensionTemporal
from s9k_integracion.escritor import modelo as M
from s9k_web import NoEncontrado, PeticionInvalida, SinPermiso, textos
from s9k_web.acceso import resolver


@pytest.fixture(scope="module")
def m():
    return Mundo()


def abrir(m, lector, **kw):
    usuario, sel, _ = LECTORES[lector]
    return servicio(m.almacen, **kw).abrir(V, usuario, sel)


def clm(clave):
    return derive_id("clm", V, clave)


def frases(q, entidad=None):
    return [a.frase for a in q._afirmaciones(entidad)]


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
    assert [x.orden for x in de(99).sesiones()] == [1, 2, 3, 4]      # el tope de Ana es 4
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
    for quien in ("jugador", "miembro", None):               # sin rol: lo mismo exista o no el personaje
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
        ([], 3, "Revelado por la dirección en la sesión 3", None)
    for q, i in ((bruno, "conoce-ana"), (ana, "conoce-bruno"), (ana, "conoce-nadie")):
        with pytest.raises(NoEncontrado):
            q.afirmacion(clm(i))
    assert bruno.afirmacion(clm("conoce-bruno")).revelada_desde_sesion == 5
    assert {r.destinatario_es for r in ana.revelaciones()} == {None}          # no se dice a quién más
    assert {r.destinatario_es for r in abrir(m, "directora de P1").revelaciones()} == {"Bruno", "Grupo Compañía"}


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


def test_lo_que_no_guarda_su_fuente_solo_lo_ve_la_direccion(m):
    """Participaciones y contradicciones: con `evidencias` (pedido al escritor), según sus citas."""
    general, ana = abrir(m, "dirección general"), abrir(m, "ana")
    assert {(p.label, p.rol.code) for p in general.evento(TREGUA).participantes} == \
        {("Ana", "firmante"), ("Bruno", "firmante"), ("Bruno", "traidor")}
    assert len(general.contradicciones()) == 1 and ana.contradicciones() == [] and ana.evento(TREGUA).participantes == []
    w = Mundo()
    citas = {r["secreta"]: r["id"] for r in ({**r, "secreta": "traición" in r["cita"]} for (e, _, _), r in w.almacen.nodos.items()
                                             if e == M.EVIDENCIA and "firmaron" in r["cita"])}
    for (e, _, _), r in w.almacen.nodos.items():
        if e in (M.PARTICIPACION, M.CONTRADICCION):
            r["evidencias"] = [citas[r.get("rol_codigo") != "firmante"]]
    q = abrir(w, "ana")
    assert {(p.label, p.rol.code) for p in q.evento(TREGUA).participantes} == {("Ana", "firmante"), ("Bruno", "firmante")}
    assert q.contradicciones() == []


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
    corregir(w, "fusionar", [ANA, anita], {"superviviente": ANA})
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
    original, veces = w.almacen.lectura, []

    @contextmanager
    def lectura(vault_id):
        with original(vault_id) as tx:
            listar = tx.listar

            def intercalada(etiqueta):
                if etiqueta == M.EVENTO and not veces:       # otra publicación termina a mitad de la carga
                    veces.append(1)
                    corregir(w, "retractar", [clm("ana-puerto")])
                    tx.nodos.update(copy.deepcopy(w.almacen.nodos))
                return listar(etiqueta)
            tx.listar = intercalada
            yield tx
    w.almacen.lectura = lectura
    q = s.abrir(V, None)
    assert veces and "Ana — vive en — Puerto" not in frases(q)
    assert s._instantaneas.de(V).nodo(M.CORRECCION, derive_id("cor", V, "retractar", "prueba")) is not None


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

