"""1.2.0, parte de B: correcciones de la revisión independiente («apto con correcciones»).

Una prueba por hallazgo (A1, A3, M4–M8, M10 y el bajo de la regla automática) y el ejemplo del
asesinato recorrido con topes en dos ejes. Cada una se pone roja con la mutación que revierte su
corrección (calibración en el informe de la entrega).
"""
from __future__ import annotations

import json
import typing

import pytest
from pydantic import BaseModel, ValidationError

from s9k_contrato import web
from s9k_contrato.conocimiento import Alias, Claim
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.web import (
    ApoyoEvidencia,
    AtribucionView,
    EntityCard,
    TopeSesion,
    decidir_visibilidad,
    ids_referidos,
    mostrar_afirmacion,
)

from test_publicacion_1_2 import GRP, _chunk, _condiciones, miembro, revelacion, sesion
from test_visibilidad_1_2 import (
    C, MUNDO, P, P1, P2, T, V, conceder, ctx, derive_id, elem, ent, estado, tope, ve,
)

def con_campos(e: web.EstadoElemento, **cambios) -> web.EstadoElemento:
    return web.EstadoElemento.model_validate({**e.model_dump(), **cambios})


DIRECTOR_P1 = {P1: {"dirigir", "ver_secreto", "ver_futuro", "clasificar", "ver_referencia"}}


# --------------------------------------------------------------- A1: el tope es el del eje de la concesión
def test_a1_concesion_de_campana_se_mide_con_el_tope_de_la_campana():
    e = elem("secreto-p1")
    est = estado("secreto", P1, e, [conceder(e, ent("x"), 8, C)])
    assert not ve(est, ctx(P1, ent("x"), topes={C: tope(3), P1: tope(10)}))          # la fuga demostrada
    assert ve(est, ctx(P1, ent("x"), topes={C: tope(8), P1: tope(0)}))
    assert not ve(est, ctx(P1, ent("x"), topes={P1: tope(10)}))                     # sin tope en ese eje: no


def test_a1_inverso_secreto_del_mundo_revelado_en_dos_partidas():
    e = elem("secreto-del-mundo")
    est = estado("secreto", MUNDO, e, [conceder(e, ent("x"), 2, P1), conceder(e, ent("y"), 4, P2)])
    assert ve(est, ctx(P1, ent("x"), topes={P1: tope(2)}))
    assert ve(est, ctx(P2, ent("y"), topes={P2: tope(4)}))
    assert not ve(est, ctx(P2, ent("y"), topes={P2: tope(3)}))
    assert not ve(est, ctx(P2, ent("x"), topes={P1: tope(9), P2: tope(9)}))        # la de P1 no vale en P2


# --------------------------------------------------------------- A3: con personaje activo no hay permisos
@pytest.mark.parametrize("nivel", ["director", "secreto", "futuro", "referencia", None])
def test_a3_personaje_activo_ignora_los_permisos_de_contenido(nivel):
    est = estado(nivel, P1, elem(f"oculto-{nivel}"))
    assert ve(est, ctx(P1, permisos=DIRECTOR_P1))                                    # el director sí lo ve
    assert not ve(est, ctx(P1, ent("x"), permisos=DIRECTOR_P1))                     # como personaje, no


def test_a3_la_proyeccion_del_personaje_es_identica_con_y_sin_permisos():
    e = elem("pista")
    casos = [estado(n, P1, e, [conceder(e, ent("x"), 2)]) for n in
             ("general", "partida", "grupo", "personaje", "director", "secreto", "futuro", None)]
    for est in casos:
        assert ve(est, ctx(P1, ent("x"))) == ve(est, ctx(P1, ent("x"), permisos=DIRECTOR_P1))


# --------------------------------------------------------------- M4: sesión pedida frente a máximo autorizado
def test_m4_se_aplica_siempre_el_menor_entre_pedida_y_autorizada():
    e = elem("revelado-5")
    est = estado("personaje", P1, e, [conceder(e, ent("x"), 5)])
    def con(aut, ped):
        return ctx(P1, ent("x"), topes={P1: tope(aut)}).model_copy(
            update={"sesion_pedida": {} if ped is None else {P1: ped}})
    assert ve(est, con(9, None))                    # sin pedir: hasta el máximo
    assert not ve(est, con(9, 4))                   # pide la 4: aún no se había revelado
    assert ve(est, con(9, 5))
    assert not ve(est, con(4, 99))                  # pedir más que el máximo no abre nada
    sin_max = ctx(P1, ent("x"), topes={}).model_copy(update={"sesion_pedida": {P1: 9}})
    assert not ve(est, sin_max)                     # pedida sin máximo autorizado: ausente
    with pytest.raises(ValidationError):
        web.ContextoLector.model_validate({**ctx(P1).model_dump(), "sesion_pedida": {P1: -1}})


# --------------------------------------------------------------- M5: hablante, calificadores y tiempos
def _afirmacion_con_referidos():
    return dict(
        attribution={"kind": "personaje", "speaker_entity_id": ent("informante"), "verb_es": "dice"},
        qualifiers=[{"code": "en", "label_es": "en", "entity_id": ent("lugar")}],
        valid_time={"precision": "periodo", "calendar": "desconocido", "period_entity_id": ent("era")},
        vigencia={"precision": "relativa", "calendar": "desconocido", "relative_anchor": "objeto",
                  "relative_to_id": derive_id("clm", V, "ancla"), "relation": "despues"},
    )


@pytest.mark.parametrize("oculto", ["informante", "lugar", "era", "ancla"])
def test_m5_un_referido_oculto_oculta_la_afirmacion(oculto):
    from s9k_contrato.comun import Calificador, TemporalValue
    from s9k_contrato.conocimiento import Attribution
    d = _afirmacion_con_referidos()
    ids = ids_referidos(Attribution.model_validate(d["attribution"]),
                        [Calificador.model_validate(q) for q in d["qualifiers"]],
                        TemporalValue.model_validate(d["valid_time"]), TemporalValue.model_validate(d["vigencia"]))
    assert ids == sorted([ent("informante"), ent("lugar"), ent("era"), derive_id("clm", V, "ancla")])
    tipo = lambda i: "afirmacion" if i.startswith("clm") else "entidad"
    nombre = {i: n for n, i in ((n, ent(n)) for n in ("informante", "lugar", "era"))} | {derive_id("clm", V, "ancla"): "ancla"}
    referidos = {i: estado("secreto" if nombre[i] == oculto else "general", MUNDO, elem(nombre[i], tipo(i)))
                 for i in ids}
    afirm, suj = estado("partida", P1, elem("dicho")), estado("general", MUNDO, elem("ana", "entidad"))
    ev = ApoyoEvidencia(evidence_id=derive_id("evd", V, "e"), estado=estado("partida", P1, elem("e", "evidencia")),
                        anclada=True, sustenta=True)
    todos_visibles = {i: con_campos(e, nivel="general") for i, e in referidos.items()}
    assert mostrar_afirmacion(afirm, suj, None, [ev], ctx(P1), referidos=todos_visibles).visible
    assert not mostrar_afirmacion(afirm, suj, None, [ev], ctx(P1), referidos=referidos).visible
    sin_estado = {**todos_visibles, ids[0]: None}
    assert not mostrar_afirmacion(afirm, suj, None, [ev], ctx(P1), referidos=sin_estado).visible
    cambiado = {**todos_visibles, ids[0]: todos_visibles[ids[1]]}                   # estado de otro id: no vale
    assert not mostrar_afirmacion(afirm, suj, None, [ev], ctx(P1), referidos=cambiado).visible


def test_m5_referidos_es_obligatorio():
    with pytest.raises(TypeError):
        mostrar_afirmacion(estado("general", MUNDO), estado("general", MUNDO), None, [], ctx(P1))  # type: ignore[call-arg]


# --------------------------------------------------------------- M6: DTO web sin modelos del motor
def test_m6_alias_view_no_expone_la_restriccion_propuesta():
    restr = {"nivel": "secreto", "origen": "indicada_en_texto", "reason_code": "identidad_oculta",
             "reason_es": "es El Cuervo"}
    motor = Alias(text="El Cuervo", kind="apodo", evidence_ids=[derive_id("evd", V, "e")], restriccion_propuesta=restr)
    base = dict(entity_id=ent("akira"), vault_id=V, preferred_label="Akira",
                entity_type={"code": "persona", "label_es": "persona"})
    with pytest.raises(ValidationError):
        EntityCard(**base, aliases=[motor.model_dump()])                              # campos internos: rechazados
    card = EntityCard(**base, aliases=[{"text": "El Cuervo", "kind": "apodo"}])
    assert "restriccion_propuesta" not in card.model_dump_json() and "es El Cuervo" not in card.model_dump_json()
    assert "evidence_ids" not in json.dumps(card.model_json_schema()["$defs"]["AliasView"])


def _modelos(anotacion) -> set[type]:
    if isinstance(anotacion, type) and issubclass(anotacion, BaseModel):
        return {anotacion}
    return set().union(*(_modelos(a) for a in typing.get_args(anotacion))) if typing.get_args(anotacion) else set()


def test_m6_ningun_dto_web_reutiliza_un_modelo_del_motor():
    vistos, pendientes = set(), [web.EntityCard, web.ClaimView, web.GraphView, web.TimelineItem, web.TreeNode,
                                 web.VaultSummary, web.DocumentView, web.AuditEntry]
    while pendientes:
        m = pendientes.pop()
        if m in vistos:
            continue
        vistos.add(m)
        for f in m.model_fields.values():
            pendientes += list(_modelos(f.annotation))
    del_motor = sorted(m.__name__ for m in vistos if m.__module__.endswith(".conocimiento"))
    assert del_motor == [], del_motor
    assert web.ClaimView.model_fields["attribution"].annotation == AtribucionView | None


# --------------------------------------------------------------- M7: clasificar una mezcla incomparable
def test_m7_clasificar_exige_ver_cada_nivel_de_origen():
    mezcla = con_campos(estado(None, P1, elem("mezcla")), niveles_origen=["secreto", "referencia"])
    solo_clasificar = ctx(P1, permisos={P1: {"clasificar"}})
    assert not ve(estado(None, P1, elem("sin-origen")), solo_clasificar)            # M7: sin origen, cierra
    assert not ve(mezcla, solo_clasificar)
    assert not ve(mezcla, ctx(P1, permisos={P1: {"clasificar", "dirigir", "ver_secreto"}}))   # sin referencia
    assert ve(mezcla, ctx(P1, permisos={P1: {"clasificar", "dirigir", "ver_secreto", "ver_referencia"}}))
    assert web.EstadoElemento.model_validate({**mezcla.model_dump(), "niveles_origen": None}).niveles_origen is None


# --------------------------------------------------------------- M8: materialización y revocación
def test_m8a_rematerializar_respeta_miembros_materializados():
    dest = P.Destinatario(tipo="participantes_sesion")
    primera = P.materializar_concesiones(revelacion(dest), sesion(), [], T)
    fijada = revelacion(dest, miembros_materializados=primera.beneficiarios)
    otra = P.materializar_concesiones(fijada, sesion(participantes=("x", "y", "w")), [], T)
    assert ent("w") not in otra.beneficiarios and otra.concesiones == primera.concesiones
    grupo = P.Destinatario(tipo="grupo", id=GRP)
    g1 = P.materializar_concesiones(revelacion(grupo), sesion(), [miembro("x", 1)], T)
    g2 = P.materializar_concesiones(revelacion(grupo, miembros_materializados=g1.beneficiarios), sesion(),
                                    [miembro("x", 1), miembro("w", 0)], T)
    assert g2.beneficiarios == [ent("x")]
    with pytest.raises(ValueError, match="destinatario"):
        P.materializar_concesiones(revelacion(P.Destinatario(tipo="personaje", id=ent("x")),
                                              miembros_materializados=[ent("w")]), sesion(), [], T)


def test_m8b_revelar_de_nuevo_tras_revocar_concede_otra_vez():
    dest = P.Destinatario(tipo="personaje", id=ent("x"))
    antes = P.materializar_concesiones(revelacion(dest), sesion(), [], T).concesiones
    rvc = [P.revocar(c, "concesion_incorrecta", "dir", T, "se concedió por error") for c in antes]
    ses = sesion_id_p1(3)
    otra = revelacion(dest, generacion=1, tras_revocacion=rvc[0].revocacion_id,
                      revelacion_id=P.revelacion_id(V, P1, [elem("secreto-3")], dest, ses, generacion=1))
    despues = P.materializar_concesiones(otra, sesion(), [], T).concesiones
    assert {c.concesion_id for c in despues}.isdisjoint({c.concesion_id for c in antes})
    assert P.concesiones_efectivas(antes + despues, rvc, revelaciones=[revelacion(dest), otra]) == despues
    assert revelacion(dest).revelacion_id == P.revelacion_id(V, P1, [elem("secreto-3")], dest, ses)  # gen 0 estable


def sesion_id_p1(orden):
    from s9k_contrato.ids import sesion_id
    return sesion_id(V, P1, orden)


def test_m8c_un_registro_de_revocacion_nunca_concede_ni_comparte_id():
    dest = P.Destinatario(tipo="personaje", id=ent("x"))
    original = revelacion(dest)
    ses = sesion_id_p1(3)
    rid = P.revelacion_id(V, P1, [elem("secreto-3")], dest, ses, revoca_a=original.revelacion_id)
    registro = revelacion(dest, revoca_a=original.revelacion_id, revelacion_id=rid)
    assert registro.revelacion_id != original.revelacion_id
    r = P.materializar_concesiones(registro, sesion(), [], T)
    assert r.concesiones == [] and r.pendiente == "registro_de_revocacion"
    with pytest.raises(ValidationError, match="determinista"):
        revelacion(dest, revoca_a=original.revelacion_id)                       # con el id del original: no
    with pytest.raises(ValidationError, match="no ambas"):
        revelacion(dest, revoca_a=original.revelacion_id, corrige_a=original.revelacion_id)
    with pytest.raises(ValidationError, match="no materializa"):
        revelacion(dest, revoca_a=original.revelacion_id, revelacion_id=rid, miembros_materializados=[ent("x")])


# --------------------------------------------------------------- M10: región restringida en fragmento público
@pytest.mark.parametrize("nivel", ["secreto", "director", "futuro"])
def test_m10_region_restringida_en_fragmento_publico_se_rechaza(nivel):
    region = {"region_id": derive_id("reg", "boveda-ejemplo", "r"), "extracted_text": "x", "origin": "ocr",
              "visibilidad": nivel}
    with pytest.raises(ValidationError, match="regiones"):
        SourceChunk.model_validate(_chunk(privacy="publico", visibilidad_documental="general", visual_regions=[region]))
    ok = SourceChunk.model_validate(_chunk(privacy="privado", visibilidad_documental="general", visual_regions=[region]))
    assert ok.privacy.value == "privado" and ok.visual_regions[0].visibilidad.value == nivel   # nunca se rebaja
    assert SourceChunk.model_validate(_chunk(privacy="publico", visual_regions=[{**region, "visibilidad": "general"}]))


# --------------------------------------------------------------- bajo: la regla mira el ámbito de la membresía
def test_bajo_la_regla_automatica_ignora_membresias_de_otro_ambito():
    dest = {"tipo": "grupo", "id": GRP}
    ajena = P.Membresia(membresia_id=P.membresia_id(V, GRP, ent("w"), 0), vault_id=V, ambito_id=P2, grupo_id=GRP,
                        personaje_id=ent("w"), desde_sesion_orden=0, registrada_por="d", registrada_en=T)
    assert P.evaluar_regla_sesion_compartida(_condiciones(destinatario=dest), sesion(), [miembro("x", 1), ajena]).aplicar
    r = P.evaluar_regla_sesion_compartida(_condiciones(destinatario=dest), sesion(), [ajena])
    assert r.motivo_no_aplicada.value == "sin_destinatarios"


# --------------------------------------------------------------- ejemplo del asesinato, topes en dos ejes
def test_ejemplo_del_asesinato_con_topes_en_dos_ejes():
    """El regente aparece muerto. Que lo mató Akira es secreto de la partida P1. La dirección de la
    campaña se lo revela a x en la sesión 8 de la campaña; la de P1, a y en la sesión 5 de P1. Quién
    es «El Cuervo» (Akira) lo dice un informante cuya identidad también es secreta."""
    asesinato = elem("akira-mato-al-regente")
    akira, regente = estado("general", MUNDO, elem("akira", "entidad")), estado("general", MUNDO, elem("regente", "entidad"))
    est = estado("secreto", P1, asesinato, [conceder(asesinato, ent("x"), 8, C), conceder(asesinato, ent("y"), 5, P1)])
    ev = ApoyoEvidencia(evidence_id=derive_id("evd", V, "acta"),
                        estado=estado("secreto", P1, elem("acta", "evidencia")), anclada=True, sustenta=True)

    def muestra(c, informante="general"):
        refs = {ent("informante"): estado(informante, P1, elem("informante", "entidad"))}
        return mostrar_afirmacion(est, akira, regente, [ev], c, referidos=refs)

    x = lambda campana, partida, **kw: ctx(P1, ent("x"), topes={C: tope(campana), P1: tope(partida)}, **kw)
    y = lambda campana, partida: ctx(P1, ent("y"), topes={C: tope(campana), P1: tope(partida)})
    # x: su concesión es de la campaña; manda el tope de la campaña, no el de la partida
    assert not muestra(x(7, 99)).visible
    d = muestra(x(8, 0))
    assert d.visible and d.sin_cita and d.revelada_desde_sesion == 8 and d.evidencias_visibles == []
    assert not muestra(x(8, 0).model_copy(update={"sesion_pedida": {C: 7}})).visible       # «ver como en la 7»
    # y: su concesión es de P1; manda el tope de P1
    assert not muestra(y(99, 4)).visible and muestra(y(0, 5)).visible
    # z (sin concesión), la partida hermana y el informante secreto
    assert not muestra(ctx(P1, ent("z"), topes={C: tope(99), P1: tope(99)})).visible
    assert not ve(est, ctx(P2, ent("x"), topes={C: tope(99), P2: tope(99)}, pertenencias=[C, P2]))
    assert not muestra(x(8, 0), informante="secreto").visible
    # la dirección de P1 lo ve con cita; si encarna a x, ve exactamente lo de x
    director = ctx(P1, permisos=DIRECTOR_P1)
    assert muestra(director, informante="secreto").evidencias_visibles == [ev.evidence_id]
    como_x = ctx(P1, ent("x"), topes={C: tope(7), P1: tope(99)}, permisos=DIRECTOR_P1)
    assert not muestra(como_x).visible and not ve(est, como_x)
    assert decidir_visibilidad(est, x(8, 0)).revelada_desde_sesion == 8
    assert TopeSesion(estado="no_aplica").valor is None


# --------------------------------------------------------------- clave lógica: calificador repetido
def test_clave_un_calificador_repetido_no_cambia_la_identidad():
    from test_publicacion_1_2 import clave, con_campos_1_2
    q = {"code": "en", "label_es": "en", "entity_id": ent("bruma")}
    assert clave(con_campos_1_2(qualifiers=[q, q])) == clave(con_campos_1_2(qualifiers=[q]))


def test_clave_pasa_la_mencion_del_hablante_sin_resolver(monkeypatch):
    from types import SimpleNamespace
    from test_publicacion_1_2 import afirmacion
    recibido = []
    monkeypatch.setattr(P, "atribucion_canonica", lambda *args: recibido.append(args) or list(args))
    a = afirmacion()
    sin = a.model_copy(update={"attribution": SimpleNamespace(kind="personaje", speaker_entity_id=None, stance=None)})
    con = a.model_copy(update={"attribution": SimpleNamespace(kind="personaje", speaker_entity_id=None, stance=None,
                                                               speaker_text="el viejo del puerto")})
    assert P.material_clave_logica(sin)["attr"][3] is None
    assert P.material_clave_logica(con)["attr"][3] == "el viejo del puerto"
    assert P.material_clave_logica(a)["attr"] == [None, None, None, None]
