"""Contrato 1.2.0 (segunda revisión) en el motor: contexto previo y entidades ya publicadas.

- Un `prior_context` cuyo fragmento previo se procesó en otro lote no pierde el lote: el aviso
  viaja con él como incidencia visible (`pendiente_contexto_no_comprobable`).
- Lo que la entrada trae mal (previo más restrictivo que su fragmento, cadena de ámbitos distinta)
  se rechaza antes de procesar, sin llamar al modelo.
- El motor nunca fusiona con una entidad publicada: la vincula; el lote no tiene violaciones
  ni pendientes de equivalencia.
Nombres inventados.
"""
from __future__ import annotations

import dataclasses

import pytest

from s9k_contrato.comun import AmbitoRef, NivelVisibilidad as N
from s9k_contrato.conocimiento import IdentityOp
from s9k_contrato.errores import CodigoError, ContratoInvalido
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import ambito_raiz, derive_id
from s9k_contrato.validacion import pendientes_del_escritor, validar_lote

from fabricas import (VAULT, AnalizadorFalso, BusquedaFalsa, GeneradorFalso, VerificadorFalso, contexto, ejecutar,
                      fragmento)
from s9k_engine import MotorIntegrado
from test_motor import _publicada, afirm, sin_violaciones

TEXTO = "Irene Valdés gobernó Montefrío."
E = [("entidad", "Irene Valdés", {"tipo_es": "persona"}), ("entidad", "Montefrío", {"tipo_es": "ciudad"})]
R = [afirm(TEXTO[:-1], "Irene Valdés", "gobernó", "Montefrío")]
RAIZ = AmbitoRef(ambito_id=ambito_raiz(VAULT), nivel="boveda")


def _con(ch: SourceChunk, **cambios) -> SourceChunk:
    return SourceChunk.model_validate({**ch.model_dump(), **cambios})


class _Contador(GeneradorFalso):
    llamadas = 0

    def generate(self, *a, **k):
        type(self).llamadas += 1
        return super().generate(*a, **k)


def test_previo_de_otro_lote_no_pierde_el_lote_y_viaja_como_incidencia():
    previo = derive_id("chk", VAULT, "documento", "procesado-antes")
    ch = _con(fragmento(TEXTO), prior_context={"previous_chunk_ids": [previo], "text": "Antes."})
    lote = ejecutar([ch], GeneradorFalso(E, R), VerificadorFalso())
    sin_violaciones(lote, ch)
    assert len(lote.claims) == 1
    assert [i.code for i in lote.issues] == ["pendiente_contexto_no_comprobable"]
    assert previo in lote.issues[0].message_es
    assert [p.code for p in pendientes_del_escritor(lote, {ch.chunk_id: ch})] == [CodigoError.CONTEXTO_NO_COMPROBABLE]


def test_previo_mas_restrictivo_que_su_fragmento_se_rechaza_antes_de_procesar():
    base = fragmento(TEXTO)
    previo = _con(fragmento("Texto reservado.", seq=1), ambito=RAIZ.model_dump(), visibilidad_documental="secreto")
    ch = _con(base, ambito=RAIZ.model_dump(), visibilidad_documental="general",
              prior_context={"previous_chunk_ids": [previo.chunk_id]})
    gen = _Contador(E, R)
    motor = MotorIntegrado(analizador=AnalizadorFalso({}))
    ctx = dataclasses.replace(contexto(gen, VerificadorFalso()), ambito=RAIZ)
    with pytest.raises(ContratoInvalido) as e:
        motor.process([previo, ch], ctx)
    assert {v.code for v in e.value.violaciones} == {CodigoError.VISIBILIDAD_AMPLIADA}
    assert _Contador.llamadas == 0
    # Con el previo igual de visible que su fragmento, se procesa.
    previo = _con(previo, visibilidad_documental="general")
    lote = motor.process([previo, ch], ctx)
    assert validar_lote(lote, {previo.chunk_id: previo, ch.chunk_id: ch}) == []


def test_cadena_de_ambitos_distinta_de_la_del_contexto_se_rechaza():
    p1 = AmbitoRef(ambito_id=derive_id("amb", VAULT, "p1"), nivel="partida", cadena=[ambito_raiz(VAULT)])
    otra = derive_id("amb", VAULT, "otra-campana")
    ch = _con(fragmento(TEXTO), ambito={**p1.model_dump(), "cadena": [ambito_raiz(VAULT), otra]})
    ctx = dataclasses.replace(contexto(GeneradorFalso(E, R), VerificadorFalso()), ambito=p1)
    with pytest.raises(ContratoInvalido) as e:
        MotorIntegrado(analizador=AnalizadorFalso({})).process([ch], ctx)
    assert {v.code for v in e.value.violaciones} == {CodigoError.AISLAMIENTO_AMBITO}


def test_entidad_publicada_se_vincula_sin_fusion_ni_pendientes():
    texto = "Irene llegó al puerto."
    ch = fragmento(texto)
    pub = _publicada("Irene", "Irene llegó al puerto.")
    lote = ejecutar([ch], GeneradorFalso([("entidad", "Irene", {"tipo_es": "persona"})], []),
                    VerificadorFalso(identidad=lambda el: "misma"), BusquedaFalsa([pub]))
    sin_violaciones(lote, ch)
    assert not any(o.op in (IdentityOp.fusionar, IdentityOp.equivalencia) for o in lote.identity_operations)
    assert pendientes_del_escritor(lote, {ch.chunk_id: ch}) == []
    assert not any(i.code.startswith("pendiente_") for i in lote.issues)
