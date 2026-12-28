"""1.2.0, parte de B: segunda revisión (M3, M5, M7 parciales; N3, N4, N6). Una prueba por punto; cada
una se pone roja con la mutación que revierte su corrección (calibración en el informe de la entrega)."""
from __future__ import annotations

import pytest
from pydantic import BaseModel, ValidationError

from s9k_contrato import web
from s9k_contrato.comun import Calificador, TemporalValue, TypedValue
from s9k_contrato.conocimiento import Attribution
from s9k_contrato.web import ContextoLector, ids_referidos

from test_publicacion_1_2 import revelacion, sesion
from test_visibilidad_1_2 import (
    C, CADENA, MUNDO, NIVEL_AMB, P, P1, P2, R, T, U1, V, conceder, ctx, derive_id, elem, ent, estado, tope, ve,
)

TODOS = {"clasificar", "dirigir", "ver_secreto", "ver_futuro", "ver_referencia"}


def con_campos(e, **cambios):
    return web.EstadoElemento.model_validate({**e.model_dump(), **cambios})


# --------------------------------------------------------------- M3: cadena con hermanas
def _lector(cadena, niveles, activo=P1, pertenencias=(C, P1, P2)):
    return ContextoLector(usuario_id=U1, vault_id=V, acceso_boveda="miembro", pertenencias=list(pertenencias),
                          ambito_activo_id=activo, cadena_ambitos=cadena, niveles_ambito=niveles,
                          topes={activo: tope(9)})


def test_m3_una_cadena_con_una_partida_hermana_se_rechaza():
    niveles = {a: NIVEL_AMB[a] for a in (MUNDO, C, P1, P2)}
    assert _lector(CADENA[P1], niveles)                                              # la legítima
    with pytest.raises(ValidationError, match="HERMANAS"):
        _lector([R, MUNDO, C, P2], niveles)                                          # P2 «ancestro» de P1
    with pytest.raises(ValidationError, match="HERMANAS"):
        _lector([R, MUNDO, C, derive_id("amb", V, "c2")], {**niveles, derive_id("amb", V, "c2"): "campana"})
    with pytest.raises(ValidationError, match="empieza en la raíz"):
        _lector([MUNDO, C], niveles)
    with pytest.raises(ValidationError, match="falta el nivel"):
        _lector(CADENA[P1], {C: "campana", P1: "partida"})
    with pytest.raises(ValidationError, match="bóveda"):
        _lector(CADENA[P1], {**niveles, MUNDO: "boveda"})


def test_m3_una_hermana_disfrazada_de_campana_no_abre_lo_suyo():
    """Si el contexto declara P2 como campaña, la cadena pasa, pero el escritor sabe que P2 es una
    partida: lo de P2 no se ve aunque el lector pertenezca a ambas."""
    lector = _lector([R, MUNDO, P2], {MUNDO: "mundo", P2: "campana", P1: "partida"})
    de_p2 = estado("partida", P2, elem("de-p2"))
    assert de_p2.nivel_ambito == "partida" and not ve(de_p2, lector)
    assert ve(estado("general", MUNDO, elem("del-mundo")), lector)


# --------------------------------------------------------------- M5: todo TemporalValue anidado
def test_m5_ids_referidos_recorre_los_tiempos_anidados():
    rel = {"precision": "relativa", "calendar": "desconocido", "relative_anchor": "objeto", "relation": "despues"}
    q = Calificador.model_validate({"code": "desde", "label_es": "desde", "value": {
        "kind": "fecha", "original_text": "tras la boda",
        "temporal": {**rel, "relative_to_id": derive_id("clm", V, "boda")}}})
    ov = TypedValue.model_validate({"kind": "fecha", "original_text": "en la era del hielo", "temporal": {
        "precision": "periodo", "calendar": "desconocido", "period_entity_id": ent("era-del-hielo")}})
    ids = ids_referidos(None, [q], object_value=ov)
    assert ids == sorted([derive_id("clm", V, "boda"), ent("era-del-hielo")])


def _modelos_alcanzables(*raices) -> set[type[BaseModel]]:
    import typing
    vistos, pend = set(), list(raices)
    while pend:
        m = pend.pop()
        if m in vistos:
            continue
        vistos.add(m)
        for f in m.model_fields.values():
            pila = [f.annotation]
            while pila:
                a = pila.pop()
                if isinstance(a, type) and issubclass(a, BaseModel):
                    pend.append(a)
                pila += list(typing.get_args(a))
    return vistos


def test_m5_ningun_campo_de_id_queda_sin_cubrir():
    """Todo campo *_id / *_ids alcanzable desde lo que arrastra una afirmación lo recoge ids_referidos (o
    está declarado como no-elemento). Si aparece uno nuevo, esta prueba lo enumera: revisar y cubrir."""
    modelos = _modelos_alcanzables(Attribution, Calificador, TypedValue, TemporalValue)
    campos = {(m.__name__, n) for m in modelos for n in m.model_fields if n.endswith(("_id", "_ids"))}
    assert campos == {("Attribution", "speaker_entity_id"), ("Calificador", "entity_id"),
                      ("TemporalValue", "relative_to_id"), ("TemporalValue", "period_entity_id"),
                      ("TemporalValue", "session_id")}, campos
    for m in modelos:
        for n in m.model_fields:
            if n.endswith("_id"):
                recogido = "X" in web._ids_anidados(m.model_construct(**{n: "X"}))
                assert recogido == (n not in web.CAMPOS_ID_NO_ELEMENTO), (m.__name__, n)


# --------------------------------------------------------------- M7: sin niveles de origen, cierra
def test_m7_sin_niveles_de_origen_solo_con_todos_los_permisos():
    e = estado(None, P1, elem("sin-origen"))
    assert not ve(e, ctx(P1, permisos={P1: {"clasificar"}}))
    for falta in TODOS - {"clasificar"}:
        assert not ve(e, ctx(P1, permisos={P1: TODOS - {falta}})), falta
    assert ve(e, ctx(P1, permisos={P1: TODOS}))
    con_pendiente = con_campos(e, niveles_origen=["general", "pendiente_clasificacion"])
    assert not ve(con_pendiente, ctx(P1, permisos={P1: {"clasificar"}})) and ve(con_pendiente, ctx(P1, permisos={P1: TODOS}))


# --------------------------------------------------------------- N3: siempre existe quien clasifica
@pytest.mark.parametrize("origen", [["director", "grupo"], ["secreto", "personaje"], ["referencia", "grupo"]])
def test_n3_el_director_con_todos_los_permisos_clasifica_cualquier_mezcla(origen):
    e = con_campos(estado(None, P1, elem("mezcla")), niveles_origen=origen)
    assert ve(e, ctx(P1, permisos={P1: TODOS}))
    assert not ve(e, ctx(P1, permisos={P1: TODOS - {"dirigir"}}))


@pytest.mark.parametrize("origen", [["usuario", "partida"], ["futuro", "usuario"]])
def test_1_2_1_una_nota_privada_no_se_ve_para_clasificarla(origen):
    """DO-17: antes la veía quien clasifica. Queda sin clasificar, cerrada, y se avisa de que no la decide nadie."""
    e = con_campos(estado(None, P1, elem("nota")), niveles_origen=origen)
    assert not ve(e, ctx(P1, permisos={P1: TODOS | {"administrar"}}))


def test_n3_los_niveles_por_permiso_y_pertenencia_se_siguen_exigiendo():
    e = con_campos(estado(None, P1, elem("mezcla")), niveles_origen=["secreto", "personaje"])
    assert not ve(e, ctx(P1, permisos={P1: {"clasificar", "dirigir"}}))
    pa = con_campos(estado(None, P1, elem("mezcla-pa")), niveles_origen=["general", "partida"])
    assert ve(pa, ctx(P1, permisos={P1: {"clasificar"}}))                          # quien juega la partida
    fu = con_campos(estado(None, P1, elem("mezcla-fu")), niveles_origen=["futuro", "grupo"])
    assert not ve(fu, ctx(P1, permisos={P1: {"clasificar", "dirigir", "ver_secreto"}}))
    assert ve(fu, ctx(P1, permisos={P1: {"clasificar", "dirigir", "ver_futuro"}}))


# --------------------------------------------------------------- N4: con personaje, ni ver_referencia
def test_n4_con_personaje_activo_ningun_permiso_del_usuario():
    ref = estado("referencia", P1, elem("manual"))
    assert ve(ref, ctx(P1, permisos={P1: {"ver_referencia"}}))
    assert not ve(ref, ctx(P1, ent("x"), permisos={P1: {"ver_referencia"}}))
    assert "ver_referencia" in web.decidir_visibilidad.__doc__


# --------------------------------------------------------------- N6: generaciones
def test_n6_una_generacion_nueva_cita_la_revocacion_previa():
    dest = P.Destinatario(tipo="personaje", id=ent("x"))
    g0 = revelacion(dest)
    c0 = P.materializar_concesiones(g0, sesion(), [], T).concesiones
    rvc = P.revocar(c0[0], "concesion_incorrecta", "dir", T, "error")
    rid = P.revelacion_id(V, P1, g0.elementos, dest, g0.session_id, generacion=1)
    with pytest.raises(ValidationError, match="tras_revocacion"):
        revelacion(dest, generacion=1, revelacion_id=rid)
    with pytest.raises(ValidationError, match="tras_revocacion"):
        revelacion(dest, tras_revocacion=rvc.revocacion_id)
    with pytest.raises(ValidationError, match="prefijo"):
        revelacion(dest, generacion=1, revelacion_id=rid, tras_revocacion=ent("x"))
    assert revelacion(dest, generacion=1, revelacion_id=rid, tras_revocacion=rvc.revocacion_id).generacion == 1


def test_n6_revocar_una_generacion_no_deja_efectiva_la_anterior():
    dest = P.Destinatario(tipo="personaje", id=ent("x"))
    g0 = revelacion(dest)
    c0 = P.materializar_concesiones(g0, sesion(), [], T).concesiones
    rvc0 = P.revocar(c0[0], "concesion_incorrecta", "dir", T, "error")
    g1 = revelacion(dest, generacion=1, tras_revocacion=rvc0.revocacion_id,
                    revelacion_id=P.revelacion_id(V, P1, g0.elementos, dest, g0.session_id, generacion=1))
    c1 = P.materializar_concesiones(g1, sesion(), [], T).concesiones
    rvc1 = P.revocar(c1[0], "concesion_incorrecta", "dir", T, "otra vez")
    efectivas = lambda revs: P.concesiones_efectivas(c0 + c1, revs, revelaciones=[g0, g1])
    assert efectivas([rvc0]) == c1
    assert efectivas([rvc1]) == []                    # la generación 0, aunque no esté revocada, no revive
    assert P.concesiones_efectivas(c0 + c1, [], revelaciones=[g0]) == c0      # sin su revelación: no efectiva
