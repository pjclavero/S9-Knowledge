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
from s9k_contrato.ids import ambito_raiz, derive_id, sha256_de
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


P1 = AmbitoRef(ambito_id=derive_id("amb", VAULT, "p1"), nivel="partida", cadena=[ambito_raiz(VAULT)])


def _proceso(ctx_cambios=None, gen=None, motor=None, busqueda=None, **fuente):
    ch = fragmento(TEXTO)
    if fuente:
        ch = type(ch).model_validate({**ch.model_dump(), "privacy": "privado", **fuente})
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


class _Registro(BusquedaFalsa):
    def __init__(self):
        super().__init__()
        self.alcances = []

    def find_contextual(self, vault_id, profile, limit=10, *, alcance):   # obligatorio: el motor lo pasa
        self.alcances.append(alcance)
        return []


def test_alcance_con_ambito_y_clasificacion_del_lote():
    b = _Registro()
    _proceso(busqueda=b)
    assert b.alcances and all(a is None for a in b.alcances)            # sin ámbito: B da raíz y general
    b = _Registro()
    _, lote, _ = _proceso({"ambito": P1, "nivel_lote": NivelVisibilidad.partida}, busqueda=b,
                          ambito=P1.model_dump(), visibilidad_documental="secreto")
    assert lote.ambito == P1
    a = b.alcances[0]
    assert (a.ambito_id, a.cadena) == (P1.ambito_id, P1.cadena)
    assert a.nivel_lote == NivelVisibilidad.secreto      # la más restrictiva del contexto y del fragmento
    b = _Registro()
    _proceso({"ambito": P1}, busqueda=b, ambito=P1.model_dump())         # fragmento sin clasificar
    assert b.alcances[0].nivel_lote == NivelVisibilidad.pendiente_clasificacion


def test_cache_por_clasificacion_del_lote():
    gen = GeneradorFalso(E, R)
    _, _, motor = _proceso(gen=gen, visibilidad_documental="general")
    n = len(gen.peticiones)
    _proceso(gen=gen, motor=motor, visibilidad_documental="secreto")    # otra clasificación: no reutiliza
    assert len(gen.peticiones) > n
    m = len(gen.peticiones)
    _proceso(gen=gen, motor=motor, visibilidad_documental="secreto")    # misma: reutiliza
    assert len(gen.peticiones) == m


def test_dos_valores_del_mismo_atributo_siguen_separados_con_la_clave_v2():
    texto = "Irene Valdés fue capitana y cartógrafa."
    r = [("afirmacion", "capitana", {"s": "Irene Valdés", "p": "profesión", "v": "capitana", **F}),
         ("afirmacion", "cartógrafa", {"s": "Irene Valdés", "p": "profesión", "v": "cartógrafa", **F})]
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER")], verbos={"fue"})
    motor = MotorIntegrado(analizador=AnalizadorFalso({ch.chunk_id: doc}))
    lote = motor.process([ch], contexto(GeneradorFalso(E, r), VerificadorFalso()))
    sin_violaciones(lote, ch)
    assert sorted(c.object_value.original_text for c in lote.claims if c.object_value) == ["capitana", "cartógrafa"]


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


def test_cache_por_ambito():
    p2 = AmbitoRef(ambito_id=derive_id("amb", VAULT, "p2"), nivel="partida", cadena=[ambito_raiz(VAULT)])
    gen = GeneradorFalso(E, R)
    _, _, motor = _proceso({"ambito": P1}, gen=gen, ambito=P1.model_dump(), visibilidad_documental="partida")
    n = len(gen.peticiones)
    _proceso({"ambito": p2}, gen=gen, motor=motor, ambito=p2.model_dump(), visibilidad_documental="partida")
    assert len(gen.peticiones) > n                                       # partida hermana: nunca reutiliza


def _dos_documentos(**fuente):
    textos = ["Irene Valdés mandó la Compañía Blanca.", "Años después, Irene Valdés fundó la Compañía Blanca."]
    chunks, docs = [], {}
    for i, t in enumerate(textos):
        base = fragmento(t).model_dump()
        ch = type(fragmento(t)).model_validate({
            **base, **fuente, "document_id": derive_id("doc", VAULT, f"documento-{i}"),
            "chunk_id": derive_id("chk", VAULT, f"documento-{i}", "0"), "source_hash": sha256_de(f"documento-{i}".encode())})
        chunks.append(ch)
        docs[ch.chunk_id] = documento_stanza(t, entidades=[("Irene Valdés", "PER"), ("Compañía Blanca", "ORG")],
                                             verbos={"mandó", "fundó"})
    e = entidades(("Irene Valdés", "persona"), ("Compañía Blanca", "organización"))
    ver = VerificadorFalso(identidad=lambda el: "misma")
    lote = MotorIntegrado(analizador=AnalizadorFalso(docs)).process(
        chunks, contexto(GeneradorFalso(e, []), ver, BusquedaFalsa()))
    doc_de = {c.chunk_id: c.document_id for c in chunks}
    por_entidad = {}
    for m in lote.mentions:
        if m.entity_id:
            por_entidad.setdefault(m.entity_id, set()).add(doc_de[m.chunk_id])
    return lote, por_entidad, ver


def test_sin_clasificar_no_impide_unir_entidades_entre_documentos_del_lote():
    """Fragmentos sin ámbito ni visibilidad (pendiente_clasificacion) de dos documentos de la misma bóveda:
    las candidatas entre documentos del lote se buscan y verifican igual que con visibilidad declarada."""
    _, sin, ver_sin = _dos_documentos()
    _, gen, ver_gen = _dos_documentos(visibilidad_documental="general")
    assert len(ver_sin.peticiones) == len(ver_gen.peticiones) > 0          # la verificación de identidad se pide
    assert sorted(map(len, sin.values())) == sorted(map(len, gen.values())) == [2, 2]   # unidas entre documentos
