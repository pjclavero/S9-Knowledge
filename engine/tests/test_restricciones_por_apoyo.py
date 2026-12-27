"""B02.4 (punto 3, 24-12): el escritor calcula la visibilidad a partir de cada apoyo. Un hecho visto en una fuente
secreta y en otra general, consolidado en un lote, no pierde de qué fuente viene cada apoyo, y el resultado no
depende del orden (DO-17 (1)). Afirmación (relación y atributo), alias, entidad y evento. Nombres inventados."""
from __future__ import annotations

from s9k_contrato.ids import derive_id, sha256_de

from fabricas import AnalizadorFalso, BusquedaFalsa, GeneradorFalso, VerificadorFalso, VAULT, contexto, \
    documento_stanza, fragmento
from s9k_engine import MotorIntegrado
from test_motor import NAR
from test_ronda5 import sin_violaciones

TEXTO = ("Aldo Ferro, a quien llaman el Zorro Gris, defendió Villa Roca. Aldo Ferro tenía 12 barcos. "
         "Aldo Ferro y Gema Sol celebraron la feria en Villa Roca.")
E = [("entidad", "Aldo Ferro", {"tipo_es": "persona"}), ("entidad", "Gema Sol", {"tipo_es": "persona"}),
     ("entidad", "Villa Roca", {"tipo_es": "ciudad"}),
     ("alias", "Aldo Ferro, a quien llaman el Zorro Gris",
      {"nombre": "Aldo Ferro", "alias": "el Zorro Gris", "tipo_alias": "apodo"})]
R = [("afirmacion", "Aldo Ferro, a quien llaman el Zorro Gris, defendió Villa Roca",
      {"sujeto": "Aldo Ferro", "predicado_es": "defendió", "predicado_original": "defendió", "objeto": "Villa Roca",
       **NAR}),
     ("afirmacion", "Aldo Ferro tenía 12 barcos",
      {"sujeto": "Aldo Ferro", "predicado_es": "tenía barcos", "predicado_original": "tenía", "valor": "12",
       "tipo_valor": "numero", **NAR}),
     ("evento", "Aldo Ferro y Gema Sol celebraron la feria en Villa Roca",
      {"tipo_es": "celebración", "participantes": ["Aldo Ferro|organizador", "Gema Sol|organizadora"],
       "lugar": "Villa Roca", **NAR})]


def _lote(niveles):
    """Un documento por nivel, con el mismo texto; el primero se procesa antes."""
    chunks, docs = [], {}
    for i, nivel in enumerate(niveles):
        base = fragmento(TEXTO).model_dump()
        ch = type(fragmento(TEXTO)).model_validate({
            **base, "visibilidad_documental": nivel, "document_id": derive_id("doc", VAULT, f"documento-{i}"),
            "chunk_id": derive_id("chk", VAULT, f"documento-{i}", "0"),
            "source_hash": sha256_de(f"documento-{i}".encode())})
        chunks.append(ch)
        docs[ch.chunk_id] = documento_stanza(
            TEXTO, entidades=[("Aldo Ferro", "PER"), ("Villa Roca", "LOC"), ("Aldo Ferro", "PER", 1),
                              ("Aldo Ferro", "PER", 2), ("Gema Sol", "PER"), ("Villa Roca", "LOC", 1)],
            verbos={"defendió", "tenía", "celebraron"})
    lote = MotorIntegrado(analizador=AnalizadorFalso(docs)).process(
        chunks, contexto(GeneradorFalso(E, R), VerificadorFalso(identidad=lambda el: "misma"), BusquedaFalsa()))
    sin_violaciones(lote, *chunks)
    return lote, {c.chunk_id: c.visibilidad_documental.value for c in chunks}


def _apoyos(lote, nivel_de):
    """Por elemento, los niveles de las fuentes de sus apoyos (lo que el escritor usa para la visibilidad) y la
    restricción propuesta con los niveles de SUS apoyos."""
    ev = {e.evidence_id: nivel_de[e.chunk_id] for e in lote.evidences}
    lab = {e.entity_id: e.preferred_label for e in lote.entities}

    def niveles(ids):
        return tuple(sorted(ev[x] for x in ids))

    def restr(x):
        r = x.restriccion_propuesta
        return None if r is None else (r.nivel.value, r.origen.value, niveles(r.evidence_ids or x.evidence_ids))

    out = []
    for e in lote.entities:
        if not e.is_event:
            out.append(("entidad", e.preferred_label, niveles(e.evidence_ids), restr(e)))
            out += [("alias", a.text, niveles(a.evidence_ids), restr(a)) for a in e.aliases]
    for c in lote.claims:
        objeto = lab.get(c.object_entity_id) if c.object_entity_id else (c.object_value.model_dump_json() if c.object_value else None)
        out.append(("afirmacion", lab.get(c.subject_id), c.predicate.code, objeto, niveles(c.evidence_ids), restr(c)))
    for v in lote.events:
        out.append(("evento", lab.get(v.event_id), niveles(v.evidence_ids), restr(v)))
    return sorted(out, key=repr)


def test_cada_apoyo_conserva_su_fuente_en_los_dos_ordenes():
    a = _apoyos(*_lote(["secreto", "general"]))
    b = _apoyos(*_lote(["general", "secreto"]))
    assert a == b                                    # el orden de ingesta no cambia nada
    tipos = {x[0] for x in a}
    assert {"entidad", "alias", "afirmacion", "evento"} <= tipos, tipos
    # Ningún apoyo se pierde: cada elemento conserva los apoyos de las dos fuentes, o queda uno por fuente.
    for clase in ("entidad", "afirmacion", "evento", "alias"):
        niveles = [x[-2] for x in a if x[0] == clase]
        assert sorted(n for t in niveles for n in t).count("general") == \
               sorted(n for t in niveles for n in t).count("secreto") >= 1, (clase, niveles)
    # La entidad nombrada en las dos fuentes lleva los apoyos de las dos (no solo el de la primera que llega).
    assert all(x[2] == ("general", "secreto") for x in a if x[0] == "entidad"), [x for x in a if x[0] == "entidad"]
