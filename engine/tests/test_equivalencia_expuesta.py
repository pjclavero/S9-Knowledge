"""EQUIVALENCIA_EXPUESTA dentro del lote (24-12-2026). Ahora que la entidad lleva la evidencia de todas sus fuentes:
- lo que sostiene una fuente general (el mismo nombre en dos fuentes, o el apodo dicho en público) se une sin saltar;
- un nombre y un apodo que en fuentes generales nombran a dos entidades, y que solo una fuente secreta dice que son
  la misma, NO se unen: siguen separadas, sin motivo ni bloqueo que delate nada, y la identidad se propone como
  equivalencia con la cita secreta (el escritor la muestra solo a quien la ve).
En los dos órdenes (la fuente secreta primero o última). Nombres inventados."""
from __future__ import annotations

import pytest

from s9k_contrato.conocimiento import IdentityOp
from s9k_contrato.ids import derive_id, sha256_de

from fabricas import AnalizadorFalso, BusquedaFalsa, GeneradorFalso, VerificadorFalso, VAULT, contexto, \
    documento_stanza, fragmento
from s9k_engine import MotorIntegrado
from test_motor import NAR
from test_ronda5 import sin_violaciones

DICHO = "Aldo Ferro, a quien llaman el Zorro Gris, defendió Villa Roca."
ALDO = "Aldo Ferro llegó a Puerto Gris."
ZORRO = "Ayer el Zorro Gris atacó Torre Alta."
E = [("entidad", "Aldo Ferro", {"tipo_es": "persona"}), ("entidad", "el Zorro Gris", {"tipo_es": "persona"}),
     ("entidad", "Villa Roca", {"tipo_es": "ciudad"}), ("entidad", "Puerto Gris", {"tipo_es": "ciudad"}),
     ("entidad", "Torre Alta", {"tipo_es": "ciudad"}),
     ("alias", "Aldo Ferro, a quien llaman el Zorro Gris",
      {"nombre": "Aldo Ferro", "alias": "el Zorro Gris", "tipo_alias": "apodo"})]
NER = {DICHO: [("Aldo Ferro", "PER"), ("Zorro Gris", "PER"), ("Villa Roca", "LOC")],
       ALDO: [("Aldo Ferro", "PER"), ("Puerto Gris", "LOC")],
       ZORRO: [("Zorro Gris", "PER"), ("Torre Alta", "LOC")]}


def _lote(fuentes):
    """fuentes: [(texto, nivel)] en orden de documento."""
    chunks, docs = [], {}
    for i, (texto, nivel) in enumerate(fuentes):
        base = fragmento(texto).model_dump()
        ch = type(fragmento(texto)).model_validate({
            **base, "visibilidad_documental": nivel, "document_id": derive_id("doc", VAULT, f"documento-{i}"),
            "chunk_id": derive_id("chk", VAULT, f"documento-{i}", "0"),
            "source_hash": sha256_de(f"documento-{i}".encode())})
        chunks.append(ch)
        docs[ch.chunk_id] = documento_stanza(texto, entidades=NER[texto],
                                             verbos={"defendió", "llegó", "atacó", "llaman"})
    lote = MotorIntegrado(analizador=AnalizadorFalso(docs)).process(
        chunks, contexto(GeneradorFalso(E, []), VerificadorFalso(identidad=lambda el: "misma"), BusquedaFalsa()))
    sin_violaciones(lote, *chunks)
    return lote, {c.chunk_id: c for c in chunks}


def _entidad_de(lote, chunks, texto_fuente, nombre):
    cid = next(k for k, c in chunks.items() if c.text == texto_fuente)
    return next(m.entity_id for m in lote.mentions if m.chunk_id == cid and nombre in m.text and m.entity_id)


@pytest.mark.parametrize("orden", ["secreta_primero", "secreta_ultima"])
def test_la_identidad_que_solo_sostiene_lo_secreto_no_se_une(orden):
    fuentes = [(DICHO, "secreto"), (ALDO, "general"), (ZORRO, "general")]
    if orden == "secreta_ultima":
        fuentes = fuentes[1:] + fuentes[:1]
    lote, chunks = _lote(fuentes)
    aldo, zorro = _entidad_de(lote, chunks, ALDO, "Aldo Ferro"), _entidad_de(lote, chunks, ZORRO, "Zorro Gris")
    assert aldo != zorro                                     # quien ve solo lo general no aprende que son el mismo
    nivel = {e.evidence_id: chunks[e.chunk_id].visibilidad_documental.value for e in lote.evidences}
    por_id = {e.entity_id: e for e in lote.entities}
    for eid in (aldo, zorro):
        e = por_id[eid]
        # Nada visible en general lo delata: ni un alias con apoyo general, ni un motivo propio, ni una candidata.
        assert all(nivel[x] == "secreto" for a in e.aliases for x in a.evidence_ids), e.aliases
        assert e.decision.reason_code not in ("union_incompatible",) and "secret" not in e.decision.reason_es.lower()
    solo_secretas = {e.entity_id for e in lote.entities if e.evidence_ids and all(nivel[x] == "secreto"
                                                                                 for x in e.evidence_ids)}
    assert solo_secretas                                     # la entidad de la fuente secreta sigue aparte
    for m in lote.mentions:
        if chunks[m.chunk_id].visibilidad_documental.value == "general":
            assert m.entity_id not in solo_secretas and not set(m.candidate_entity_ids) & solo_secretas, m
    # La identidad se propone como equivalencia, y su apoyo incluye la cita secreta.
    eq = [o for o in lote.identity_operations if o.op == IdentityOp.equivalencia]
    assert eq and all("secreto" in {nivel[x] for x in o.evidence_ids} for o in eq), \
        [(o.entity_ids, sorted(nivel[x] for x in o.evidence_ids)) for o in eq]
    assert not any(o.op == IdentityOp.fusionar for o in lote.identity_operations)


@pytest.mark.parametrize("orden", ["secreta_primero", "secreta_ultima"])
def test_lo_que_sostiene_una_fuente_general_se_une_sin_saltar(orden):
    """Caso contrario: el apodo también se dice en una fuente general; la unión no expone nada."""
    fuentes = [(DICHO, "secreto"), (ALDO, "general"), (ZORRO, "general"), (DICHO, "general")]
    if orden == "secreta_ultima":
        fuentes = fuentes[1:] + fuentes[:1]
    lote, chunks = _lote(fuentes)
    assert _entidad_de(lote, chunks, ALDO, "Aldo Ferro") == _entidad_de(lote, chunks, ZORRO, "Zorro Gris")
    assert not any(o.op == IdentityOp.equivalencia for o in lote.identity_operations)
