"""B02.4: el motor con el contrato 1.2.0 (docs/PROPUESTA_CONTRATO_1_2.md §3, §5.3, §5.4).

- Regla de colocación A2: evento y afirmación puntual → `valid_time`; afirmación con
  intervalo → `vigencia`. `calendar_kind` y `granularity` deterministas, sin inferir.
- Entrada con ámbito ajeno rechazada (`AISLAMIENTO_AMBITO`); alcance en las búsquedas.
- Caché separada por ámbito y clasificación; versión de instrucciones en el lote.
- Cuarentena con incidencia de lo que violaría una regla 1.2.0.
Nombres inventados.
"""
from __future__ import annotations

import dataclasses
from datetime import datetime

import pytest

from s9k_contrato.comun import AmbitoRef, Granularidad, NivelVisibilidad, TipoCalendario
from s9k_contrato.errores import CodigoError, ContratoInvalido
from s9k_contrato.ids import ambito_raiz, derive_id
from s9k_contrato.validacion import validar_lote

from fabricas import (AnalizadorFalso, BusquedaFalsa, GeneradorFalso, VerificadorFalso, VAULT, contexto,
                      documento_stanza, fragmento)
from s9k_engine import MotorIntegrado
from s9k_engine.engine import poner_en_cuarentena
from s9k_engine.langextract_adapter import VERSION_INSTRUCCIONES
from test_ronda5 import entidades, sin_violaciones

F = {"f": "+ hecho narrador"}
E = entidades(("Irene Valdés", "persona"), ("Compañía Blanca", "organización"))
TEXTO = "Irene Valdés mandó la Compañía Blanca de 1302 a 1305. En 1310 Irene Valdés fundó la Compañía Blanca."
R = [("afirmacion", "mandó la Compañía Blanca de 1302 a 1305",
      {"s": "Irene Valdés", "p": "mandó", "o": "Compañía Blanca", "t": "de 1302 a 1305", "tp": "intervalo",
       "tc": "gregoriano", "ti": "1302", "tf": "1305", **F}),
     ("afirmacion", "En 1310 Irene Valdés fundó la Compañía Blanca",
      {"s": "Irene Valdés", "p": "fundó", "o": "Compañía Blanca", "t": "En 1310", "tp": "exacta", "ti": "1310", **F})]


def _proceso(ctx_cambios=None, gen=None, motor=None, busqueda=None):
    ch = fragmento(TEXTO)
    doc = documento_stanza(TEXTO, entidades=[("Irene Valdés", "PER"), ("Compañía Blanca", "ORG"),
                                             ("Irene Valdés", "PER", 1), ("Compañía Blanca", "ORG", 1)],
                           verbos={"mandó", "fundó"})
    motor = motor or MotorIntegrado(analizador=AnalizadorFalso({ch.chunk_id: doc}))
    ctx = dataclasses.replace(contexto(gen or GeneradorFalso(E, R), VerificadorFalso(), busqueda), **(ctx_cambios or {}))
    return ch, motor.process([ch], ctx), motor


def test_colocacion_a2_y_forma_de_la_fecha():
    ch, lote, _ = _proceso()
    sin_violaciones(lote, ch)
    por = {c.predicate.label_es: c for c in lote.claims}
    mando, funda = por["mandó"], por["fundó"]
    assert mando.valid_time is None and (mando.vigencia.start, mando.vigencia.end) == ("1302", "1305")
    assert mando.vigencia.calendar_kind == TipoCalendario.gregoriano and mando.vigencia.granularity == Granularidad.anio
    assert not mando.vigencia.open_end
    assert funda.vigencia is None and funda.valid_time.start == "1310"
    assert funda.valid_time.calendar_kind is None                   # calendario no declarado: no se infiere
    assert lote.engine.instructions_version == VERSION_INSTRUCCIONES


def test_entrada_con_ambito_ajeno_se_rechaza():
    p1 = AmbitoRef(ambito_id=derive_id("amb", VAULT, "p1"), nivel="partida", cadena=[ambito_raiz(VAULT)])
    with pytest.raises(ContratoInvalido) as e:
        _proceso({"ambito": p1})                                     # los fragmentos no declaran ese ámbito
    assert CodigoError.AISLAMIENTO_AMBITO in {v.code for v in e.value.violaciones}


def test_alcance_en_las_busquedas_y_cache_por_clasificacion():
    class Registro(BusquedaFalsa):
        def find_contextual(self, vault_id, profile, limit=10, *, alcance):   # obligatorio: el motor lo pasa
            self.alcances.append(("alcance", alcance))
            return []
    b = Registro()
    b.alcances = []
    gen = GeneradorFalso(E, R)
    _, _, motor = _proceso(gen=gen, busqueda=b)
    assert b.alcances and all(a == ("alcance", None) for a in b.alcances)   # sin ámbito: B da raíz y general
    n = len(gen.peticiones)
    _proceso({"nivel_lote": NivelVisibilidad.general}, gen=gen, motor=motor)  # otra clasificación: no reutiliza
    assert len(gen.peticiones) > n
    m = len(gen.peticiones)
    _proceso({"nivel_lote": NivelVisibilidad.general}, gen=gen, motor=motor)  # misma: reutiliza
    assert len(gen.peticiones) == m


def test_cuarentena_de_lo_que_violaria_una_regla_nueva():
    ch, lote, _ = _proceso()
    hoy = lote.created_at.date().isoformat()
    malo = lote.claims[0].model_copy(update={"valid_time": lote.claims[0].valid_time or lote.claims[1].valid_time})
    from s9k_contrato.comun import TemporalValue
    malo = malo.model_copy(update={"vigencia": None, "valid_time": TemporalValue(
        precision="exacta", start=hoy, original_text="ayer")})
    datos = dict(lote)
    datos["claims"] = [malo, *lote.claims[1:]]
    for k in ("issues",):
        datos.pop(k)
    limpio, retirados = poner_en_cuarentena(datos, {ch.chunk_id: ch}, [])
    assert [(c, i) for c, i in retirados] == [(CodigoError.TIEMPO_DE_INGESTA, malo.claim_id)]
    assert malo.claim_id not in {c.claim_id for c in limpio["claims"]}
    assert len(limpio["claims"]) == len(lote.claims) - 1
    from s9k_contrato.conocimiento import KnowledgeBatch
    assert not [v for v in validar_lote(KnowledgeBatch(**limpio, issues=[]), {ch.chunk_id: ch})
                if v.code == CodigoError.TIEMPO_DE_INGESTA]
