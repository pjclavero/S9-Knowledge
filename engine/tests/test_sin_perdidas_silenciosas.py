"""B02.4 (organizador, 23-12): nada de lo que devuelve el modelo se pierde en silencio.

- Una lista no se recorta al primer elemento: todos los alias; un hecho por sujeto u objeto en lista;
  en un campo de valor único, incidencia y el campo no se usa.
- Un alias sin el nombre en su tramo queda como incidencia con los dos textos.
- Cada motivo de descarte del motor aparece como incidencia visible con su número.
Nombres inventados.
"""
from __future__ import annotations

import re
from collections import Counter

from fabricas import GeneradorFalso, VerificadorFalso, documento_stanza, ejecutar, fragmento
from test_motor import sin_violaciones
from test_ronda5 import entidades

F = {"f": "+ hecho narrador"}


def _lote(texto, nombres, extra, tipos=None):
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[(n, (tipos or {}).get(n, "PER")) for n in nombres],
                           verbos={"venció", "llegó", "Llegó"})
    e = entidades(*[(n, "lugar" if (tipos or {}).get(n) == "LOC" else "persona") for n in nombres])
    lote = ejecutar([ch], GeneradorFalso(e, extra), VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    return lote


def descartes_visibles(lote) -> Counter:
    out = Counter()
    for i in lote.issues:
        if i.code == "elementos_descartados":
            m = re.search(r"\((\w+): (\d+)\)$", i.message_es)
            out[m.group(1)] += int(m.group(2))
    return out


def test_listas_de_alias_y_de_objetos_se_procesan_enteras():
    texto = "Irene Valdés, llamada la Sabia o la Vieja, venció a Tomás Ruiz y a Lía Brun."
    alias = ("alias", "Irene Valdés, llamada la Sabia o la Vieja",
             {"nombre": "Irene Valdés", "alias": ["la Sabia", "la Vieja"], "ta": "apodo"})
    hecho = ("afirmacion", "venció a Tomás Ruiz y a Lía Brun",
             {"s": "Irene Valdés", "p": "venció a", "o": ["Tomás Ruiz", "Lía Brun"], **F})
    lote = _lote(texto, ["Irene Valdés", "Tomás Ruiz", "Lía Brun"], [alias, hecho])
    nombre = {e.entity_id: e.preferred_label for e in lote.entities}
    irene = next(e for e in lote.entities if e.preferred_label == "Irene Valdés")
    assert [a.text for a in irene.aliases] == ["la Sabia", "la Vieja"]
    assert sorted(nombre[c.object_entity_id] for c in lote.claims) == ["Lía Brun", "Tomás Ruiz"]


def test_lista_en_campo_unico_es_incidencia_y_no_se_adivina():
    texto = "Murió Irene Valdés en Montefrío o en Lugarna."
    ev = ("evento", "Murió", {"tipo": "muerte", "part": ["Irene Valdés"], "lugar": ["Montefrío", "Lugarna"], **F})
    lote = _lote(texto, ["Irene Valdés", "Montefrío", "Lugarna"], [ev], {"Montefrío": "LOC", "Lugarna": "LOC"})
    assert [e.place_entity_id for e in lote.events] == [None]
    assert [i.code for i in lote.issues if i.code == "lista_en_campo_unico"] == ["lista_en_campo_unico"]


def test_alias_sin_nombre_en_su_tramo_y_todos_los_descartes_son_visibles():
    texto = "Irene Valdés llegó. También la llamaban Lía Brun."
    alias = ("alias", "Lía Brun", {"nombre": "Irene Valdés", "ta": "alias"})
    hecho = ("afirmacion", "Lía Brun", {"s": "Irene Valdés", "o": "Lía Brun", **F})      # predicado = extremo
    lote = _lote(texto, ["Irene Valdés", "Lía Brun"], [alias, hecho])
    [i] = [i for i in lote.issues if i.code == "alias_no_localizado"]
    assert "Lía Brun" in i.message_es and "Irene Valdés" in i.message_es
    descartes = Counter({k: v for k, v in lote.metrics.discarded_by_reason.items() if v})
    assert descartes["alias_no_localizado"] == 1 and descartes["predicado_es_extremo"] == 1
    assert descartes_visibles(lote) == descartes
    # Un descarte de un fragmento se atribuye a ese fragmento, no solo al lote.
    [cid] = lote.chunk_ids_processed
    assert {i.chunk_id for i in lote.issues if i.code == "elementos_descartados" and "alias_no_localizado" in i.message_es} == {cid}


def test_enumeracion_de_nombres_no_es_una_lista_de_alias():
    texto = "Llegaron Irene Valdés, Tomás Ruiz, Lía Brun y Aldo Ferro."
    alias = ("alias", "Irene Valdés, Tomás Ruiz, Lía Brun y Aldo Ferro",
             {"nombre": "Irene Valdés", "alias": ["Tomás Ruiz", "Lía Brun", "Aldo Ferro"], "ta": "alias"})
    lote = _lote(texto, ["Irene Valdés", "Tomás Ruiz", "Lía Brun", "Aldo Ferro"], [alias])   # sin árbol sintáctico
    assert all(not e.aliases for e in lote.entities)
    assert len({e.entity_id for e in lote.entities}) == 4
    assert [i.code for i in lote.issues if i.code == "alias_enumeracion"] == ["alias_enumeracion"]


def test_elemento_de_lista_que_es_una_coordinacion_son_dos_nombres():
    texto = "Irene Valdés venció a Tomás Ruiz, a Lía Brun y a Aldo Ferro."
    hecho = ("afirmacion", "venció a Tomás Ruiz, a Lía Brun y a Aldo Ferro",
             {"s": "Irene Valdés", "p": "venció a", "o": ["Tomás Ruiz", "Lía Brun y Aldo Ferro"], **F})
    lote = _lote(texto, ["Irene Valdés", "Tomás Ruiz", "Lía Brun", "Aldo Ferro"], [hecho])
    nombre = {e.entity_id: e.preferred_label for e in lote.entities}
    assert sorted(nombre[c.object_entity_id] for c in lote.claims) == ["Aldo Ferro", "Lía Brun", "Tomás Ruiz"]
