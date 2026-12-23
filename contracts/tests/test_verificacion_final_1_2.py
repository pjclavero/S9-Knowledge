"""Verificación final de la revisión independiente (F1-F5). Cada prueba falla sin su arreglo."""

from __future__ import annotations

import pytest

from s9k_contrato import KnowledgeBatch
from s9k_contrato import publicacion as P
from s9k_contrato import web
from s9k_contrato.comun import NivelVisibilidad as N
from s9k_contrato.comun import normalizar_texto, unidad_canonica
from s9k_contrato.errores import CodigoError as C
from s9k_contrato.ids import derive_id
from s9k_contrato.validacion import pendientes_del_escritor

from test_contrato_1_2_a import V, _dos_fragmentos, _fragmento, cargar, codigos, lote
from test_contrato_1_2_a_corr import _lote_p1_con_contexto
from test_correcciones2_1_2_b import con_campos
from test_publicacion_1_2 import T, revelacion, sesion
from test_visibilidad_1_2 import P1, ctx, elem, ent, estado


def _pend(d, chs):
    return pendientes_del_escritor(KnowledgeBatch.model_validate(d), chs)


def test_f1_niveles_de_origen_vacios_no_abren_la_cuarentena():
    e = con_campos(estado(None, P1, elem("mezcla")), niveles_origen=[])
    assert not web.decidir_visibilidad(e, ctx(permisos={P1: ["clasificar"]})).visible


def test_f2_lote_1_1_0_con_contexto_sin_nivel_avisa():
    d = lote()
    d["schema_version"] = "1.1.0"
    base = cargar("source_chunk_texto")
    suyo, otro = _fragmento(base, nivel=N.general), _fragmento(base, chunk_id=derive_id("chk", V, "previo"))
    d["referenced_chunk_ids"] = [otro.chunk_id]
    chs = {suyo.chunk_id: suyo, otro.chunk_id: otro}
    assert C.VISIBILIDAD_AMPLIADA not in codigos(d, chs)
    assert [(x.code, x.elemento) for x in _pend(d, chs)] == [(C.CONTEXTO_NO_COMPROBABLE, d["batch_id"])]
    # un 1.1.0 auténtico, sin ninguna clasificación, no recibe avisos nuevos
    sin = {k: _fragmento(c.model_dump(mode="json")) for k, c in chs.items()}
    assert _pend(d, sin) == []


def _eq(d, chs):
    return {x.elemento for x in _pend(d, chs) if x.code == C.EQUIVALENCIA_NO_COMPROBABLE}


def test_f3_entidad_consolidada_o_resultado_publicado_se_senalan():
    d, chs = _dos_fragmentos(N.secreto, N.secreto)
    assert C.EQUIVALENCIA_EXPUESTA not in codigos(d, chs) and _eq(d, chs) == set()
    a = d["entities"][0]
    a["identity_state"] = "consolidada"                  # publicada: su nivel real no es el de estas citas
    assert _eq(d, chs) == {a["entity_id"]}
    a["identity_state"] = "provisional"
    publicada = derive_id("ent", V, "ya-publicada")
    d["identity_operations"][0]["result_entity_ids"] = [publicada]
    assert _eq(d, chs) == {publicada}


def test_f4_los_fragmentos_son_obligatorios_y_se_senala_el_afectado():
    d, chs = _lote_p1_con_contexto(None, previous_chunk_ids=[derive_id("chk", V, "ausente")])
    (x,) = [x for x in _pend(d, chs) if x.code == C.CONTEXTO_NO_COMPROBABLE]
    assert x.elemento in chs and derive_id("chk", V, "ausente") in x.motivo_es
    with pytest.raises(TypeError):
        pendientes_del_escritor(KnowledgeBatch.model_validate(d))
    with pytest.raises(ValueError):
        _pend(d, None)


def test_f5_una_revelacion_anulada_no_deja_concesiones_efectivas():
    dest = P.Destinatario(tipo="personaje", id=ent("x"))
    g0 = revelacion(dest)
    c0 = P.materializar_concesiones(g0, sesion(), [], T).concesiones
    ef = lambda *revs: P.concesiones_efectivas(c0, [], revelaciones=revs)
    assert ef(g0) == c0
    assert ef(g0.model_copy(update={"estado": P.EstadoRevelacion.revocada})) == []
    registro = g0.model_copy(update={"revelacion_id": derive_id("rev", V, "registro"), "revoca_a": g0.revelacion_id})
    assert ef(g0, registro) == []


def test_residuos_de_normalizacion():
    assert unidad_canonica("AÑO") == unidad_canonica("año") and unidad_canonica("L") == unidad_canonica("l")
    assert unidad_canonica("MHz") != unidad_canonica("mHz")
    assert normalizar_texto("«\u20135»") == normalizar_texto("(\u22125)") == normalizar_texto("-5")
