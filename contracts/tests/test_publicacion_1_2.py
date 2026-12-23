"""1.2.0, parte de B: clave lógica v2, fuente con ámbito y sesión, catálogo, revelaciones,
concesiones y regla automática (docs/PROPUESTA_CONTRATO_1_2.md §4, §5.2, §5.6).

Cada prueba protege una regla y se pone roja con su mutación (calibración en el informe de B02.4).
"""
from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from s9k_contrato import version
from s9k_contrato.comun import ElementoRef
from s9k_contrato.conocimiento import Claim, Decision
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import ambito_raiz, derive_id, sesion_id
from s9k_contrato import publicacion as P
from s9k_contrato.publicacion import clave_logica_afirmacion as clave, material_clave_logica

RAIZ = Path(__file__).resolve().parents[1]
V = "boveda-prueba"
T = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
R = ambito_raiz(V)
C = derive_id("amb", V, "campana")
P1 = derive_id("amb", V, "partida-1")
P2 = derive_id("amb", V, "partida-2")


def ent(n: str) -> str:
    return derive_id("ent", V, n)


def _decision(status="sustentado", verdict="sustenta") -> dict:
    return {"status": status, "reason_code": "prueba", "reason_es": "prueba", "decided_by": "motor",
            "auto_accepted": False,
            "support": {"method": "regla" if verdict != "no_comprobado" else "no_comprobado", "verdict": verdict}}


def afirmacion(**kw) -> Claim:
    base = {"claim_id": derive_id("clm", V, "c1"), "subject_id": ent("ana"),
            "predicate": {"code": "vive_en", "label_es": "vive en"}, "predicate_original": "vive en",
            "object_entity_id": ent("bruma"), "evidence_ids": [derive_id("evd", V, "e1")], "decision": _decision()}
    base.update(kw)
    return Claim.model_validate(base)


def con_campos_1_2(**kw) -> Claim:
    """Afirmación con los campos 1.2.0 de A (vigencia, qualifiers, stance). Si conocimiento.py
    aún no los tiene, la prueba queda pendiente de la parte de A (no se simula en verde)."""
    faltan = {"vigencia", "qualifiers"} & set(kw) - set(Claim.model_fields)
    if faltan or ("attribution" in kw and "stance" in (kw["attribution"] or {})
                  and "stance" not in Claim.model_fields["attribution"].annotation.__args__[0].model_fields):
        pytest.skip(f"pendiente de conocimiento.py 1.2.0 (A): {sorted(faltan) or ['stance']}")
    return afirmacion(**kw)


def anio(start: str, texto: str) -> dict:
    return {"precision": "anio", "calendar": "desconocido", "start": start, "original_text": texto}


# --------------------------------------------------------------- 6.1 identidad (clave v2)
def test_version_de_la_clave_es_la_de_version_py_y_entra_en_el_material():
    assert P.VERSION_CLAVE_LOGICA is version.VERSION_CLAVE_LOGICA
    assert material_clave_logica(afirmacion())["v"] == version.VERSION_CLAVE_LOGICA
    assert P.PublicationReceipt.model_fields["clave_logica_version"].default == version.VERSION_CLAVE_LOGICA


def test_id01_valores_de_texto_distintos_del_mismo_atributo():
    a = afirmacion(object_entity_id=None, predicate={"code": "oficio", "label_es": "oficio"},
                   object_value={"kind": "texto", "original_text": "herrera"})
    b = afirmacion(object_entity_id=None, predicate={"code": "oficio", "label_es": "oficio"},
                   object_value={"kind": "texto", "original_text": "panadera"})
    c = afirmacion(object_entity_id=None, predicate={"code": "oficio", "label_es": "oficio"},
                   object_value={"kind": "texto", "original_text": "  Herrera. ", "text_es": "otra"})
    assert clave(a) != clave(b) and clave(a) == clave(c)


def test_id03_vigencias_explicitas_distintas_son_claves_distintas():
    v1 = {"precision": "intervalo", "calendar": "desconocido", "start": "1302", "end": "1305", "original_text": "de 1302 a 1305"}
    v2 = {**v1, "start": "1306", "end": "1310", "original_text": "de 1306 a 1310"}
    assert clave(con_campos_1_2(vigencia=v1)) != clave(con_campos_1_2(vigencia=v2))
    assert clave(con_campos_1_2(vigencia=v1)) != clave(afirmacion())     # vigencia ausente no se rellena


def test_id06_fecha_estructurada_coincide_vaga_no_colisiona_y_con_tiempo_es_otra():
    assert clave(afirmacion(valid_time=anio("1204", "1204"))) == clave(afirmacion(valid_time=anio("1204", "el año 1204")))
    vaga1 = {"precision": "aproximada", "calendar": "desconocido", "original_text": "en tiempos del rey viejo"}
    vaga2 = {**vaga1, "original_text": "tras la gran helada"}
    assert clave(afirmacion(valid_time=vaga1)) != clave(afirmacion(valid_time=vaga2))
    assert clave(afirmacion(valid_time=anio("1204", "1204"))) != clave(afirmacion())


def test_id07_tiempo_del_mundo_distinto_es_otra_afirmacion():
    assert clave(afirmacion(valid_time=anio("1204", "1204"))) != clave(afirmacion(valid_time=anio("1205", "1205")))


def test_id08_negacion_distinta_y_comparable():
    a, n = afirmacion(), afirmacion(polarity="negativa")
    assert clave(a) != clave(n)
    ma, mn = material_clave_logica(a), material_clave_logica(n)
    assert {k for k in ma if ma[k] != mn[k]} == {"pol"}        # solo difiere la polaridad: comparable


def test_id09_modalidad_distinta():
    assert clave(afirmacion()) != clave(afirmacion(modality="hipotetico"))


def test_id10_atribucion_tipo_hablante_y_verbo():
    narrador = afirmacion(attribution={"kind": "narrador"})
    x = afirmacion(attribution={"kind": "personaje", "speaker_entity_id": ent("x"), "verb_es": "dice"})
    x_cree = afirmacion(attribution={"kind": "personaje", "speaker_entity_id": ent("x"), "verb_es": "cree"})
    y = afirmacion(attribution={"kind": "personaje", "speaker_entity_id": ent("y"), "verb_es": "dice"})
    assert len({clave(narrador), clave(x), clave(y), clave(afirmacion())}) == 4
    assert clave(x) == clave(x_cree)                            # verb_es no entra


def test_id10_postura_en_la_clave():
    nar = con_campos_1_2(attribution={"kind": "narrador", "stance": None})
    nar_afirma = con_campos_1_2(attribution={"kind": "narrador", "stance": "afirma"})
    per = con_campos_1_2(attribution={"kind": "personaje", "speaker_entity_id": ent("x"), "stance": None})
    per_afirma = con_campos_1_2(attribution={"kind": "personaje", "speaker_entity_id": ent("x"), "stance": "afirma"})
    per_cree = con_campos_1_2(attribution={"kind": "personaje", "speaker_entity_id": ent("x"), "stance": "cree"})
    assert clave(nar) == clave(nar_afirma)
    assert len({clave(per), clave(per_afirma), clave(per_cree)}) == 3


def test_id11_calificadores_distintos_y_orden_irrelevante():
    q1 = {"code": "en", "label_es": "en", "entity_id": ent("bruma")}
    q2 = {"code": "como", "label_es": "como", "value": {"kind": "texto", "original_text": "regente"}}
    assert clave(con_campos_1_2(qualifiers=[q1, q2])) == clave(con_campos_1_2(qualifiers=[q2, q1]))
    assert clave(con_campos_1_2(qualifiers=[q1])) != clave(con_campos_1_2(qualifiers=[q2]))


def test_id12_misma_afirmacion_del_lote_misma_clave():
    a = afirmacion()
    otra = afirmacion(claim_id=derive_id("clm", V, "otro"), evidence_ids=[], contradicts=[derive_id("clm", V, "z")],
                      decision=_decision("incierto", "no_comprobado"),
                      predicate={"code": "vive_en", "label_es": "reside en"}, predicate_original="habita")
    assert clave(a) == clave(otra)


def test_id13_lo_de_visibilidad_y_registro_no_entra():
    assert set(material_clave_logica(afirmacion())) == {"v", "b", "a", "s", "p", "o", "sym", "pol", "mod",
                                                        "attr", "t", "vig", "q"}


def test_id14_aislamiento_por_ambito_y_boveda():
    a = afirmacion()
    claves = {clave(a), clave(a, R), clave(a, P1), clave(a, P2)}
    assert len(claves) == 3 and clave(a) == clave(a, R)          # sin ámbito = raíz de la bóveda
    otra = afirmacion(claim_id=derive_id("clm", "otra-boveda", "c1"))
    assert clave(otra) != clave(a)
    sim = afirmacion(symmetric=True)
    inv = afirmacion(symmetric=True, subject_id=ent("bruma"), object_entity_id=ent("ana"))
    assert clave(sim, P1) == clave(inv, P1)
    with pytest.raises(ValueError, match="AISLAMIENTO_AMBITO"):
        clave(a, derive_id("amb", "otra-boveda", "raiz"))


# --------------------------------------------------------------- 5.2 fuente
def _chunk(**kw) -> dict:
    d = copy.deepcopy(json.loads((RAIZ / "ejemplos/v1/source_chunk_texto.json").read_text()))
    d.update(kw)
    return d


VE = "boveda-ejemplo"
RE, CE, PE = ambito_raiz(VE), derive_id("amb", VE, "campana"), derive_id("amb", VE, "partida-1")
_EN_EJEMPLO = {R: RE, C: CE, P1: PE}


def _amb(ambito, nivel, cadena):
    return {"ambito_id": _EN_EJEMPLO[ambito], "nivel": nivel, "cadena": [_EN_EJEMPLO[c] for c in cadena]}


def test_fuente_sesion_de_origen_solo_en_campana_o_partida_y_coherente():
    pe = PE
    amb = _amb(P1, "partida", [R, C])
    ok = SourceChunk.model_validate(_chunk(ambito=amb, session_id=sesion_id(VE, pe, 2), session_order=2))
    assert ok.session_order == 2
    with pytest.raises(ValidationError, match="campaña o de partida"):
        SourceChunk.model_validate(_chunk(ambito=_amb(R, "boveda", []), session_id=sesion_id(VE, ambito_raiz(VE), 2),
                                          session_order=2))
    with pytest.raises(ValidationError, match="no corresponde"):
        SourceChunk.model_validate(_chunk(ambito=amb, session_id=sesion_id(VE, pe, 3), session_order=2))
    with pytest.raises(ValidationError, match="van juntos"):
        SourceChunk.model_validate(_chunk(ambito=amb, session_id=sesion_id(VE, pe, 2)))


@pytest.mark.parametrize("nivel", ["secreto", "director", "futuro"])
def test_fuente_regla_de_catalogo_solo_restringe(nivel):
    with pytest.raises(ValidationError, match="privado o reservado"):
        SourceChunk.model_validate(_chunk(privacy="publico", visibilidad_documental=nivel))
    assert SourceChunk.model_validate(_chunk(privacy="reservado", visibilidad_documental=nivel))
    assert SourceChunk.model_validate(_chunk(privacy="publico", visibilidad_documental="general"))


def test_fuente_clave_de_reutilizacion_incluye_ambito_y_clasificacion():
    a = SourceChunk.model_validate(_chunk(ambito=_amb(R, "boveda", []), visibilidad_documental="general"))
    b = SourceChunk.model_validate(_chunk(ambito=_amb(P1, "partida", [R, C]), visibilidad_documental="general"))
    c = SourceChunk.model_validate(_chunk(ambito=_amb(R, "boveda", []), visibilidad_documental="director",
                                          privacy="reservado"))
    assert len({a.clave_reutilizacion(), b.clave_reutilizacion(), c.clave_reutilizacion()}) == 3
    assert a.chunk_id == b.chunk_id                              # el chunk_id no incluye el ámbito


# --------------------------------------------------------------- 5.6 catálogo y revelaciones
def sesion(orden=3, participantes=("x", "y"), compartida=True, ambito=P1) -> P.Sesion:
    return P.Sesion(session_id=sesion_id(V, ambito, orden), vault_id=V, ambito_id=ambito, orden=orden, titulo="s",
                    compartida=compartida, participantes_autorizados=[ent(p) for p in participantes],
                    registrada_por="dir", registrada_en=T)


GRP = P.grupo_id(V, P1, "La compañía")


def miembro(p: str, desde: int, hasta: int | None = None, estado="vigente") -> P.Membresia:
    return P.Membresia(membresia_id=P.membresia_id(V, GRP, ent(p), desde), vault_id=V, ambito_id=P1, grupo_id=GRP,
                       personaje_id=ent(p), desde_sesion_orden=desde, hasta_sesion_orden=hasta,
                       registrada_por="dir", registrada_en=T, estado=estado)


ELEM = ElementoRef(tipo="afirmacion", id=derive_id("clm", V, "secreto-3"))


def revelacion(dest: P.Destinatario, orden: int | None = 3, elementos=(ELEM,), corrige_a=None, **kw) -> P.Revelacion:
    ses = sesion_id(V, P1, orden) if orden is not None else None
    datos = dict(schema_version="1.2.0", vault_id=V, ambito_id=P1, elementos=list(elementos), destinatario=dest,
                 session_id=ses, session_order=orden, concedida_por="dir", fuente={"nota_es": "lo cuenta"},
                 procedencia="manual", registrada_en=T, corrige_a=corrige_a,
                 revelacion_id=P.revelacion_id(V, P1, elementos, dest, ses, corrige_a))
    datos.update(kw)
    return P.Revelacion.model_validate(datos)


def test_sesion_grupo_y_membresia_ids_deterministas_y_hasta_exclusivo():
    with pytest.raises(ValidationError, match="sesion_id"):
        P.Sesion(**{**sesion().model_dump(), "orden": 4})
    with pytest.raises(ValidationError, match="grupo_id"):
        P.Grupo(grupo_id=GRP, vault_id=V, ambito_id=P1, nombre="Otra", registrado_por="d", registrado_en=T)
    assert P.Grupo(grupo_id=GRP, vault_id=V, ambito_id=P1, nombre="  la COMPAÑÍA ", registrado_por="d", registrado_en=T)
    assert miembro("x", 1, 3).cubre(2) and not miembro("x", 1, 3).cubre(3) and not miembro("x", 1, 3, "anulada").cubre(2)
    with pytest.raises(ValidationError):
        miembro("x", 3, 3)
    with pytest.raises(ValueError, match="solapadas"):
        P.comprobar_membresias([miembro("x", 1, 5), miembro("x", 4)])
    P.comprobar_membresias([miembro("x", 1, 4), miembro("x", 4)])


def test_revelacion_reglas_del_dto():
    dest = P.Destinatario(tipo="personaje", id=ent("x"))
    with pytest.raises(ValidationError, match="propuesta_id"):
        revelacion(dest, procedencia="propuesta_aceptada")
    with pytest.raises(ValidationError, match="regla"):
        revelacion(dest, procedencia="regla_sesion_compartida", propuesta_id=derive_id("rvp", V, "p"))
    with pytest.raises(ValidationError, match="determinista"):
        revelacion(dest, revelacion_id=derive_id("rev", V, "a-mano"))
    with pytest.raises(ValidationError, match="fuente"):
        revelacion(dest, fuente={})
    with pytest.raises(ValidationError, match="participantes_sesion no lleva id"):
        P.Destinatario(tipo="participantes_sesion", id=ent("x"))
    with pytest.raises(ValidationError, match="usr"):
        P.Destinatario(tipo="usuario", id=ent("x"))


def test_caso_e_f_materializar_grupo_por_membresias_de_esa_sesion():
    dest = P.Destinatario(tipo="grupo", id=GRP)
    mems = [miembro("x", 1), miembro("y", 0, 3), miembro("z", 8)]          # y salió antes de la 3; z entra en la 8
    r = P.materializar_concesiones(revelacion(dest), sesion(), mems, T)
    assert r.pendiente is None and r.beneficiarios == [ent("x")]
    assert all(c.desde_sesion_orden == 3 and c.ambito_id == P1 for c in r.concesiones)


def test_materializar_participantes_personaje_usuario_y_sin_destinatarios():
    r = P.materializar_concesiones(revelacion(P.Destinatario(tipo="participantes_sesion")), sesion(), [], T)
    assert sorted(r.beneficiarios) == sorted([ent("x"), ent("y")])
    r = P.materializar_concesiones(revelacion(P.Destinatario(tipo="usuario", id=derive_id("usr", V, "u1"))),
                                   sesion(), [], T)
    assert [c.beneficiario.tipo.value for c in r.concesiones] == ["usuario"]
    r = P.materializar_concesiones(revelacion(P.Destinatario(tipo="grupo", id=GRP)), sesion(), [], T)
    assert r.concesiones == [] and r.pendiente == "sin_destinatarios"
    with pytest.raises(ValueError, match="sesión"):
        P.materializar_concesiones(revelacion(P.Destinatario(tipo="personaje", id=ent("x"))), sesion(orden=4), [], T)


def test_caso_m_idempotente_y_sin_depender_del_instante():
    dest = P.Destinatario(tipo="grupo", id=GRP)
    a = P.materializar_concesiones(revelacion(dest), sesion(), [miembro("x", 1)], T)
    b = P.materializar_concesiones(revelacion(dest, registrada_en=datetime(2027, 1, 1, tzinfo=timezone.utc)),
                                   sesion(), [miembro("x", 1)], T)
    assert a == b and revelacion(dest).revelacion_id == revelacion(dest, registrada_en=T.replace(year=2030)).revelacion_id


def test_caso_n_revocacion_en_cascada_y_concesiones_inmutables():
    dest = P.Destinatario(tipo="participantes_sesion")
    rev = revelacion(dest)
    cons = P.materializar_concesiones(rev, sesion(), [], T).concesiones
    with pytest.raises(ValidationError):
        cons[0].desde_sesion_orden = 0                          # inmutable
    rvc = P.revocar_en_cascada(rev, cons, [], "revelacion_corregida", "dir", T, "era otra sesión")
    assert {r.concesion_id for r in rvc} == {c.concesion_id for c in cons}
    assert P.concesiones_efectivas(cons, rvc, revelaciones=[rev]) == [] and len(cons) == 2          # el historial se conserva
    assert P.revocar_en_cascada(rev, cons, rvc, "revelacion_corregida", "dir", T, "otra vez") == []
    corregida = revelacion(dest, orden=4, corrige_a=rev.revelacion_id)
    assert corregida.revelacion_id != rev.revelacion_id
    assert P.materializar_concesiones(rev.model_copy(update={"estado": "corregida"}), sesion(), [], T).pendiente == \
        "revelacion_no_vigente"


# --------------------------------------------------------------- regla automática (§5.6.3)
def _condiciones(**kw) -> P.CondicionesRegla:
    base = dict(interruptor_activado=True, precision_medida=0.985, destinatario=P.Destinatario(tipo="participantes_sesion"),
                destinatario_resuelto=True, comunicacion="inequivoca", decision=Decision.model_validate(_decision()),
                evidencia_anclada_en_sesion=True, niveles_elementos=["partida"], elementos_publicados=True,
                cierre_visible_para_todos=True)
    base.update(kw)
    return P.CondicionesRegla.model_validate(base)


def test_regla_automatica_se_aplica_solo_con_todas_las_condiciones():
    assert P.evaluar_regla_sesion_compartida(_condiciones(), sesion(), []).aplicar


@pytest.mark.parametrize("cambio,ses,motivo", [
    ({"interruptor_activado": False}, None, "regla_no_activada"),
    ({"precision_medida": None}, None, "regla_no_activada"),           # sin medir: solo propone
    ({"precision_medida": 0.979}, None, "regla_no_activada"),
    ({}, {"compartida": False}, "sesion_no_compartida"),
    ({}, {"participantes": ()}, "sesion_no_compartida"),
    ({"destinatario_resuelto": False}, None, "destinatario_no_resuelto"),
    ({"comunicacion": "ambigua"}, None, "comunicacion_ambigua"),
    ({"destinatario": {"tipo": "personaje", "id": derive_id("ent", V, "w")}}, None, "destinatarios_no_autorizados"),
    ({"destinatario": {"tipo": "usuario", "id": derive_id("usr", V, "u")}}, None, "destinatarios_no_autorizados"),
    ({"evidencia_anclada_en_sesion": False}, None, "evidencia_insuficiente"),
    ({"decision": _decision("sustentado", "parcial")}, None, "evidencia_insuficiente"),
    ({"niveles_elementos": ["partida", "secreto"]}, None, "nivel_no_admisible"),
    ({"niveles_elementos": ["director"]}, None, "nivel_no_admisible"),
    ({"niveles_elementos": ["futuro"]}, None, "nivel_no_admisible"),
    ({"niveles_elementos": [None]}, None, "nivel_no_admisible"),
    ({"elementos_publicados": False}, None, "elemento_no_publicado"),
    ({"cierre_visible_para_todos": False}, None, "cierre_incompleto"),
])
def test_regla_automatica_cada_condicion_ausente(cambio, ses, motivo):
    s = sesion(**ses) if ses else sesion()
    r = P.evaluar_regla_sesion_compartida(_condiciones(**cambio), s, [])
    assert not r.aplicar and r.motivo_no_aplicada.value == motivo


def test_regla_automatica_grupo_con_miembros_no_participantes():
    dest = {"tipo": "grupo", "id": GRP}
    assert P.evaluar_regla_sesion_compartida(_condiciones(destinatario=dest), sesion(), [miembro("x", 1)]).aplicar
    r = P.evaluar_regla_sesion_compartida(_condiciones(destinatario=dest), sesion(), [miembro("x", 1), miembro("w", 0)])
    assert r.motivo_no_aplicada.value == "destinatarios_no_autorizados"
    r = P.evaluar_regla_sesion_compartida(_condiciones(destinatario=dest), sesion(), [miembro("x", 5)])
    assert r.motivo_no_aplicada.value == "sin_destinatarios"


def test_ejemplo_revelacion_grupal_valido_en_modelo_y_esquema():
    import jsonschema
    datos = json.loads((RAIZ / "ejemplos/v1/revelacion_grupal.json").read_text())
    P.Revelacion.model_validate(datos)
    jsonschema.Draft202012Validator(json.loads((RAIZ / "esquemas/v1/revelacion.schema.json").read_text())).validate(datos)


def test_lote_1_1_0_congelado_sigue_cargando_y_recibo_sin_campos_nuevos():
    from s9k_contrato.validacion import cargar_lote
    for f in sorted((RAIZ / "tests/datos/v1_1_0").glob("knowledge_batch_*.json")):
        cargar_lote(json.loads(f.read_text()))
    for f in sorted((RAIZ / "tests/datos/v1_1_0").glob("source_chunk_*.json")):
        assert SourceChunk.model_validate(json.loads(f.read_text())).ambito is None
