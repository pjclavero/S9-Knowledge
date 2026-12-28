"""1.2.0, parte de B: decisión única de visibilidad (docs/PROPUESTA_CONTRATO_1_2.md §5.7, §6.3).

Casos A–O en lo que depende del contrato: se comprueba la PRESENCIA (quien debe ver, ve) y la
AUSENCIA (nadie más). Lo que exige persistencia o web reales (B06/B07) lo certifica el evaluador
independiente; aquí solo la función pura `decidir_visibilidad` / `mostrar_afirmacion`.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from s9k_contrato import publicacion as P
from s9k_contrato.comun import ElementoRef
from s9k_contrato.ids import ambito_raiz, derive_id, sesion_id
from s9k_contrato.web import (
    ApoyoEvidencia,
    ClaimView,
    ContextoLector,
    EstadoElemento,
    TimelineItem,
    TopeSesion,
    decidir_visibilidad,
    mostrar_afirmacion,
)

V = "boveda-prueba"
T = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
R = ambito_raiz(V)
MUNDO = derive_id("amb", V, "mundo")
C = derive_id("amb", V, "campana")
P1 = derive_id("amb", V, "partida-1")
P2 = derive_id("amb", V, "partida-2")
MUNDO2 = derive_id("amb", V, "otro-mundo")
CADENA = {R: [], MUNDO: [R], MUNDO2: [R], C: [R, MUNDO], P1: [R, MUNDO, C], P2: [R, MUNDO, C]}
NIVEL_AMB = {R: "boveda", MUNDO: "mundo", MUNDO2: "mundo", C: "campana", P1: "partida", P2: "partida"}
U1, U2 = derive_id("usr", V, "u1"), derive_id("usr", V, "u2")


def ent(n):
    return derive_id("ent", V, n)


def tope(n):
    return TopeSesion(estado="valor", valor=n)


def ctx(activo=P1, personaje=None, usuario=U1, tope_p=99, permisos=None, pertenencias=None, acceso="miembro",
        topes=None) -> ContextoLector:
    if pertenencias is None:
        pertenencias = [a for a in (C, activo) if NIVEL_AMB[a] in ("campana", "partida")]
    return ContextoLector(usuario_id=usuario, vault_id=V, acceso_boveda=acceso, pertenencias=pertenencias,
                          ambito_activo_id=activo, cadena_ambitos=CADENA[activo], personaje_activo_id=personaje,
                          topes=topes if topes is not None else ({activo: tope(tope_p)} if tope_p is not None else {}),
                          permisos_por_ambito=permisos or {},
                          niveles_ambito={x: NIVEL_AMB[x] for x in [*CADENA[activo], activo]})


def elem(n="c", tipo="afirmacion"):
    return ElementoRef(tipo=tipo, id=derive_id({"afirmacion": "clm", "entidad": "ent", "evidencia": "evd",
                                                "equivalencia_identidad": "idn"}[tipo], V, n))


def estado(nivel, ambito=P1, e=None, concesiones=(), eje="auto") -> EstadoElemento:
    e = e or elem()
    if eje == "auto":
        eje = ambito if NIVEL_AMB[ambito] in ("campana", "partida") else None
    return EstadoElemento(elemento=e, vault_id=V, ambito_id=ambito, nivel_ambito=NIVEL_AMB[ambito], nivel=nivel,
                          concesiones=list(concesiones), eje_sesiones=eje)


def conceder(e: ElementoRef, a_quien: str, desde: int | None, ambito=P1, usuario=False) -> P.Concesion:
    dest = P.Destinatario(tipo="usuario" if usuario else "personaje", id=a_quien)
    ses = sesion_id(V, ambito, desde) if desde is not None else None
    rev = P.Revelacion(schema_version="1.2.0", vault_id=V, ambito_id=ambito, elementos=[e], destinatario=dest,
                       session_id=ses, session_order=desde, concedida_por="dir", fuente={"nota_es": "x"},
                       procedencia="manual", registrada_en=T,
                       revelacion_id=P.revelacion_id(V, ambito, [e], dest, ses))
    s = None if desde is None else P.Sesion(session_id=ses, vault_id=V, ambito_id=ambito, orden=desde, titulo="s",
                                            registrada_por="d", registrada_en=T)
    con = P.materializar_concesiones(rev, s, [], T).concesiones[0]
    REVELACION_DE[con.concesion_id] = rev
    return con


REVELACION_DE: dict = {}


def mostrar(*args):
    """Afirmación sin hablante, calificadores ni referencias temporales (los referidos van en test_correcciones)."""
    return mostrar_afirmacion(*args, referidos={})


def ve(est, c) -> bool:
    return decidir_visibilidad(est, c).visible


# --------------------------------------------------------------- A: dos partidas, un mundo
def test_a_lo_general_compartido_y_lo_particular_aislado():
    general_mundo = estado("general", MUNDO)
    assert ve(general_mundo, ctx(P1)) and ve(general_mundo, ctx(P2))
    de_p1 = estado("partida", P1)
    assert ve(de_p1, ctx(P1)) and not ve(de_p1, ctx(P2))
    assert not ve(estado("general", P1), ctx(P2))                 # ni lo «general» de una partida hermana
    assert not ve(de_p1, ctx(MUNDO))                              # ni desde el mundo
    assert not ve(estado("general", MUNDO2), ctx(P1))             # ni lo general de un ámbito hermano no particular
    assert ve(estado("general", R), ctx(P1))


def test_a_la_concesion_vale_en_su_ambito_y_nunca_en_la_hermana():
    e = elem("personal")
    est = estado("personaje", MUNDO, e, [conceder(e, ent("x"), 3, P1)], eje=P1)
    assert ve(est, ctx(P1, ent("x"), tope_p=3))
    assert not ve(est, ctx(P2, ent("x"), topes={P1: tope(3), P2: tope(3)}))


def test_a_sin_pertenencia_no_se_ve_la_partida_aunque_este_activa():
    assert not ve(estado("general", P1), ctx(P1, pertenencias=[C]))


# --------------------------------------------------------------- B, J: secreto y dirección por ámbito
def test_b_secreto_solo_con_dirigir_y_ver_secreto_en_su_ambito():
    s = estado("secreto", P1)
    assert not ve(s, ctx(P1))
    assert not ve(s, ctx(P1, permisos={P1: {"dirigir"}}))
    assert not ve(s, ctx(P1, permisos={P1: {"administrar", "clasificar", "ver_secreto"}}))
    assert ve(s, ctx(P1, permisos={P1: {"dirigir", "ver_secreto"}}))
    assert ve(s, ctx(P1, permisos={C: {"dirigir", "ver_secreto"}}))         # permiso de un ancestro


def test_j_el_director_de_una_partida_no_ve_los_secretos_de_otra_ni_del_mundo():
    permisos = {P1: {"dirigir", "ver_secreto", "ver_futuro"}}
    assert not ve(estado("secreto", P2), ctx(P2, permisos=permisos))
    assert not ve(estado("secreto", MUNDO), ctx(P1, permisos=permisos))
    assert ve(estado("futuro", P1), ctx(P1, permisos=permisos))
    assert not ve(estado("futuro", P1), ctx(P1, permisos={P1: {"dirigir", "ver_secreto"}}))


# --------------------------------------------------------------- C, D: descubrimiento individual y tope
def test_c_d_descubrimiento_individual_por_sesion_y_tope():
    e = elem("pista")
    est = estado("personaje", P1, e, [conceder(e, ent("x"), 3), conceder(e, ent("y"), 5)])
    assert ve(est, ctx(personaje=ent("x"), tope_p=3)) and not ve(est, ctx(personaje=ent("x"), tope_p=2))
    assert not ve(est, ctx(personaje=ent("y"), tope_p=4)) and ve(est, ctx(personaje=ent("y"), tope_p=5))
    assert not ve(est, ctx(personaje=ent("z"), tope_p=99))
    assert not ve(est, ctx(personaje=ent("x"), tope_p=None))                 # eje sin tope: denegar


def test_tabla_desde_none_frente_al_tope_de_tres_estados():
    e = elem("sin-eje")
    sin_eje = estado("personaje", MUNDO, e, [conceder(e, ent("x"), None, MUNDO)], eje=None)
    assert ve(sin_eje, ctx(P1, ent("x"), topes={MUNDO: TopeSesion(estado="no_aplica")}))
    assert not ve(sin_eje, ctx(P1, ent("x"), topes={MUNDO: tope(5)}))
    assert not ve(sin_eje, ctx(P1, ent("x"), topes={MUNDO: TopeSesion(estado="ausente")}))
    con_eje = estado("personaje", P1, e, [conceder(e, ent("x"), None, P1)], eje=P1)
    assert not ve(con_eje, ctx(P1, ent("x"), topes={P1: TopeSesion(estado="no_aplica")}))
    n = estado("personaje", P1, e, [conceder(e, ent("x"), 2, P1)])
    assert not ve(n, ctx(P1, ent("x"), topes={P1: TopeSesion(estado="no_aplica")}))
    with pytest.raises(ValidationError):
        TopeSesion(estado="valor")


# --------------------------------------------------------------- E, F (decisión): lo materializado se ve
def test_e_f_el_que_entra_despues_no_ve_y_salir_del_grupo_no_borra():
    e = elem("revelado-3")
    grp = P.grupo_id(V, P1, "g")
    mems = [P.Membresia(membresia_id=P.membresia_id(V, grp, ent(p), d), vault_id=V, ambito_id=P1, grupo_id=grp,
                        personaje_id=ent(p), desde_sesion_orden=d, hasta_sesion_orden=h, registrada_por="d",
                        registrada_en=T) for p, d, h in (("x", 1, 4), ("z", 8, None))]
    dest = P.Destinatario(tipo="grupo", id=grp)
    ses = sesion_id(V, P1, 3)
    rev = P.Revelacion(schema_version="1.2.0", vault_id=V, ambito_id=P1, elementos=[e], destinatario=dest,
                       session_id=ses, session_order=3, concedida_por="dir", fuente={"nota_es": "x"},
                       procedencia="manual", registrada_en=T, revelacion_id=P.revelacion_id(V, P1, [e], dest, ses))
    s = P.Sesion(session_id=ses, vault_id=V, ambito_id=P1, orden=3, titulo="s", registrada_por="d", registrada_en=T)
    est = estado("grupo", P1, e, P.materializar_concesiones(rev, s, mems, T).concesiones)
    assert ve(est, ctx(personaje=ent("x"), tope_p=10))          # x salió en la 4: lo sabido no se olvida
    assert not ve(est, ctx(personaje=ent("z"), tope_p=10))      # z entró en la 8


# --------------------------------------------------------------- G, H, I: identidad oculta, atributo secreto, rumor
def test_g_equivalencia_secreta_no_visible_para_el_jugador():
    eq = estado("secreto", P1, elem("akira-cuervo", "equivalencia_identidad"))
    assert not ve(eq, ctx(personaje=ent("x"))) and ve(eq, ctx(permisos={P1: {"dirigir", "ver_secreto"}}))


def test_h_atributo_secreto_de_una_entidad_general():
    sujeto = estado("general", MUNDO, elem("ana", "entidad"))
    attr = estado("secreto", P1, elem("ana-es-espia"))
    ev = ApoyoEvidencia(evidence_id=derive_id("evd", V, "e1"), estado=estado("partida", P1, elem("e1", "evidencia")),
                        anclada=True, sustenta=True)
    c = ctx(personaje=ent("x"))
    assert ve(sujeto, c) and not mostrar(attr, sujeto, None, [ev], c).visible
    director = ctx(permisos={P1: {"dirigir", "ver_secreto"}})
    assert mostrar(attr, sujeto, None, [ev], director).evidencias_visibles == [ev.evidence_id]


def test_i_la_concesion_del_rumor_no_arrastra_la_verdad():
    rumor, verdad = elem("rumor"), elem("verdad")
    c = ctx(personaje=ent("x"))
    assert ve(estado("personaje", P1, rumor, [conceder(rumor, ent("x"), 2)]), c)
    assert not ve(estado("secreto", P1, verdad), c)
    with pytest.raises(ValidationError, match="otro elemento"):
        estado("secreto", P1, verdad, [conceder(rumor, ent("x"), 2)])


# --------------------------------------------------------------- K, L: acceso directo y fusión
def test_k_otra_boveda_o_sin_acceso_siempre_denegado():
    otra = EstadoElemento(elemento=ElementoRef(tipo="afirmacion", id=derive_id("clm", "otra", "c")), vault_id="otra",
                          ambito_id=ambito_raiz("otra"), nivel_ambito="boveda", nivel="general")
    assert not ve(otra, ctx())
    assert not ve(estado("general", MUNDO), ctx(acceso="ninguno"))


def test_l_una_concesion_no_abre_otro_elemento_tras_fusionar():
    e1, e2 = elem("e1", "entidad"), elem("e2", "entidad")
    with pytest.raises(ValidationError):
        estado("personaje", P1, e2, [conceder(e1, ent("x"), 1)])


# --------------------------------------------------------------- N: revocación
def test_n_revocada_deja_de_verse():
    e = elem("mal-concedido")
    con = conceder(e, ent("x"), 2)
    rvc = P.revocar(con, "concesion_incorrecta", "dir", T, "no estaba")
    c = ctx(personaje=ent("x"))
    assert ve(estado("personaje", P1, e, [con]), c)
    assert not ve(estado("personaje", P1, e, P.concesiones_efectivas([con], [rvc],
                                                                       revelaciones=[REVELACION_DE[con.concesion_id]])), c)


# --------------------------------------------------------------- O: dos personajes de una persona
def test_o_cada_perspectiva_conserva_su_conocimiento():
    ex, ez, eu = elem("de-x"), elem("de-z"), elem("del-usuario")
    est_x = estado("personaje", P1, ex, [conceder(ex, ent("x"), 1)])
    est_z = estado("personaje", P1, ez, [conceder(ez, ent("z"), 1)])
    est_u = estado("usuario", P1, eu, [conceder(eu, U1, 1, usuario=True)])
    cx, cz, sin = ctx(personaje=ent("x")), ctx(personaje=ent("z")), ctx()
    assert ve(est_x, cx) and not ve(est_x, cz) and not ve(est_x, sin)
    assert ve(est_z, cz) and not ve(est_z, cx)
    assert ve(est_u, sin) and not ve(est_u, cx) and not ve(est_u, ctx(usuario=U2))


def test_1_2_1_quien_dirige_ve_lo_de_grupos_y_personajes_de_su_partida_y_nada_mas():
    dirige = ctx(permisos={P1: {"dirigir"}})
    for nivel in ("grupo", "personaje"):
        assert ve(estado(nivel, P1), dirige)                                      # sin concesión
        assert not ve(estado(nivel, P2), dirige) and not ve(estado(nivel, R), dirige)   # otra partida; la bóveda
        assert not ve(estado(nivel, P1), ctx(permisos={P1: {"administrar", "ver_secreto", "ver_futuro", "clasificar",
                                                            "ver_referencia"}}))
        assert not ve(estado(nivel, P1), ctx(personaje=ent("x"), permisos={P1: {"dirigir"}}))   # «Ver como»
    assert not ve(estado("usuario", P1), dirige) and not ve(estado("denegado", P1), dirige)
    arriba = {C: {"dirigir"}}                                                       # dirigir la campaña no basta
    assert ve(estado("grupo", P1), ctx(permisos=arriba)) and not ve(estado("grupo", P1), ctx(permisos=arriba, pertenencias=[C]))


# --------------------------------------------------------------- denegado, cuarentena, anónimo, bóveda pública
def test_denegado_absoluto_tambien_con_administrar_y_concesion():
    e = elem("vetado")
    todo = {a: {"administrar", "dirigir", "ver_secreto", "ver_futuro", "clasificar", "ver_referencia"} for a in CADENA}
    assert not ve(estado("denegado", P1, e, [conceder(e, ent("x"), 1)]), ctx(personaje=ent("x"), permisos=todo))


def test_concesion_abre_secreto_pero_no_cuarentena_ni_tope():
    e = elem("secreto-revelado")
    assert ve(estado("secreto", P1, e, [conceder(e, ent("x"), 7)]), ctx(personaje=ent("x"), tope_p=7))
    assert not ve(estado("secreto", P1, e, [conceder(e, ent("x"), 7)]), ctx(personaje=ent("x"), tope_p=6))
    assert not ve(estado(None, P1, e, [conceder(e, ent("x"), 1)]), ctx(personaje=ent("x")))
    todos = {"clasificar", "dirigir", "ver_secreto", "ver_futuro", "ver_referencia"}
    assert ve(estado(None, P1, e), ctx(permisos={P1: todos}))
    assert not ve(estado(None, P1, e), ctx(permisos={P2: todos}))


def test_anonimo_y_boveda_publica():
    anon = ContextoLector(vault_id=V, acceso_boveda="publico", ambito_activo_id=R)
    assert ve(estado("general", R), anon) and ve(estado("referencia", R), anon)
    assert not ve(estado("director", R), anon) and not ve(estado("general", P1), ctx(P1, usuario=None, acceso="publico",
                                                                                    pertenencias=[], tope_p=None))
    assert not ve(estado("general", R), ContextoLector(vault_id=V, ambito_activo_id=R))     # anónimo por defecto
    with pytest.raises(ValidationError, match="anónimo"):
        ContextoLector(vault_id=V, acceso_boveda="miembro", ambito_activo_id=R)
    assert not ve(estado("referencia", R), ctx(R))
    assert ve(estado("referencia", R), ctx(R, permisos={R: {"ver_referencia"}}))


# --------------------------------------------------------------- D3 y vistas
def test_d3_revelada_sin_cita_solo_con_concesion():
    e = elem("revelada")
    afirm = estado("personaje", P1, e, [conceder(e, ent("x"), 4)])
    suj = estado("general", MUNDO, elem("ana", "entidad"))
    oculta = ApoyoEvidencia(evidence_id=derive_id("evd", V, "nota"),
                            estado=estado("secreto", P1, elem("nota", "evidencia")), anclada=True, sustenta=True)
    d = mostrar(afirm, suj, None, [oculta], ctx(personaje=ent("x")))
    assert d.visible and d.sin_cita and d.revelada_desde_sesion == 4 and d.evidencias_visibles == []
    sin_concesion = estado("partida", P1, elem("otra"))
    assert not mostrar(sin_concesion, suj, None, [oculta], ctx(personaje=ent("x"))).visible
    no_sustenta = oculta.model_copy(update={"estado": estado("partida", P1, elem("nota", "evidencia")), "sustenta": False})
    assert not mostrar(sin_concesion, suj, None, [no_sustenta], ctx()).visible
    assert not mostrar(afirm, estado("secreto", P1, elem("ana", "entidad")), None, [oculta],
                                  ctx(personaje=ent("x"))).visible          # sujeto oculto


def test_vistas_claimview_sin_evidencias_y_timeline():
    base = dict(claim_id=derive_id("clm", V, "c"), subject_id=ent("ana"), subject_label="Ana",
                predicate={"code": "sabe", "label_es": "sabe"}, polarity="afirmativa", modality="hecho",
                decided_by="humano", auto_accepted=False)
    with pytest.raises(ValidationError, match="fuente_revelacion_es"):
        ClaimView.model_validate(base)
    assert ClaimView.model_validate({**base, "fuente_revelacion_es": "Revelado por la dirección en la sesión 4"})
    t = {"precision": "desconocida", "calendar": "desconocido"}
    assert TimelineItem(time=t, label_es="x", dimension="revelacion", session_order=4)
    with pytest.raises(ValidationError):
        TimelineItem(time=t, label_es="x", dimension="mundo", session_order=4)
    with pytest.raises(ValidationError):
        TimelineItem(time=t, label_es="x", dimension="sesion_origen")


def test_ambito_sin_nivel_declarado_se_trata_como_particular():
    e = EstadoElemento(elemento=elem("x"), vault_id=V, ambito_id=MUNDO, nivel_ambito=None, nivel="general")
    assert not ve(e, ctx(P1)) and ve(e.model_copy(update={"nivel_ambito": "mundo"}), ctx(P1))
