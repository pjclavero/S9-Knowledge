"""B02.4 punto 3 (orden del propietario, 23-12): defectos de identidad y relaciones con causa en el
código, vistos en las respuestas grabadas del modelo real.

- Un «alias» cuyo nombre y alias son miembros de una misma coordinación («A, B y C») unía a dos
  personas distintas: dos nombres coordinados nunca son un nombre y su alias.
- Una afirmación sin `p` cuyo tramo devuelto era el propio objeto daba una relación cuyo predicado
  es uno de sus extremos («X — Liga → Liga»): no expresa ninguna relación y no se emite.
Nombres inventados.
"""
from __future__ import annotations

from fabricas import GeneradorFalso, VerificadorFalso, documento_stanza, ejecutar, fragmento
from test_motor import afirm, sin_violaciones
from test_ronda5 import entidades

PER = ("persona", "persona")


def _alias(texto, arbol, nombres, alias):
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[(n, "PER") for n in nombres], arbol=arbol, verbos={"Llegaron", "Llegó"})
    e = entidades(*[(n, "persona") for n in nombres]) + [alias]
    lote = ejecutar([ch], GeneradorFalso(e, []), VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    return lote


def test_nombres_coordinados_no_son_alias_uno_del_otro():
    texto = "Llegaron Irene Valdés, Tomás Ruiz y Lía Brun."
    arbol = {"Irene": ("Llegaron", "nsubj"), "Valdés": ("Irene", "flat"), "Tomás": ("Irene", "conj"),
             "Ruiz": ("Tomás", "flat"), "Lía": ("Irene", "conj"), "Brun": ("Lía", "flat")}
    for nombre, otro in (("Irene Valdés", "Tomás Ruiz"), ("Tomás Ruiz", "Lía Brun")):   # con el núcleo y entre hermanos
        lote = _alias(texto, arbol, ["Irene Valdés", "Tomás Ruiz", "Lía Brun"],
                      ("alias", texto[9:-1], {"nombre": nombre, "alias": otro, "ta": "alias"}))
        por_nombre = {e.preferred_label: e for e in lote.entities}
        assert por_nombre[nombre].entity_id != por_nombre[otro].entity_id
        assert all(not e.aliases for e in lote.entities)
        assert lote.metrics.discarded_by_reason.get("alias_coordinado") == 1


def test_alias_en_aposicion_sigue_siendo_alias():
    texto = "Llegó Irene Valdés, llamada Lía Brun."
    arbol = {"Irene": ("Llegó", "nsubj"), "Valdés": ("Irene", "flat"), "llamada": ("Irene", "acl"),
             "Lía": ("llamada", "xcomp"), "Brun": ("Lía", "flat")}
    lote = _alias(texto, arbol, ["Irene Valdés"],
                  ("alias", "Irene Valdés, llamada Lía Brun", {"nombre": "Irene Valdés", "alias": "Lía Brun", "ta": "apodo"}))
    [e] = [e for e in lote.entities if e.preferred_label == "Irene Valdés"]
    assert [a.text for a in e.aliases] == ["Lía Brun"]
    assert not lote.metrics.discarded_by_reason.get("alias_coordinado")
    # Aposición directa («Irene Valdés, la Sabia, llegó»): la cabeza del alias cuelga del nombre, pero no es `conj`.
    texto = "Irene Valdés, la Sabia, llegó."
    arbol = {"Irene": ("llegó", "nsubj"), "Valdés": ("Irene", "flat"), "Sabia": ("Irene", "appos"), "la": ("Sabia", "det")}
    lote = _alias(texto, arbol, ["Irene Valdés"],
                  ("alias", "Irene Valdés, la Sabia", {"nombre": "Irene Valdés", "alias": "la Sabia", "ta": "apodo"}))
    [e] = [e for e in lote.entities if e.preferred_label == "Irene Valdés"]
    assert [a.text for a in e.aliases] == ["la Sabia"]


def _relacion(cita, **kw):
    texto = "Irene Valdés sirvió en la Liga Austral."
    ch = fragmento(texto)
    doc = documento_stanza(texto, entidades=[("Irene Valdés", "PER"), ("Liga Austral", "ORG")], verbos={"sirvió"})
    e = entidades(("Irene Valdés", "persona"), ("Liga Austral", "organización"))
    r = [("afirmacion", cita, {"s": "Irene Valdés", "o": "Liga Austral", "f": "+ hecho narrador", **kw})]
    lote = ejecutar([ch], GeneradorFalso(e, r), VerificadorFalso(), documentos={ch.chunk_id: doc})
    sin_violaciones(lote, ch)
    return lote


def test_predicado_que_es_uno_de_sus_extremos_no_se_emite():
    for cita, kw in (("Liga Austral", {}),                      # sin `p`: el tramo devuelto es el objeto
                     ("sirvió en", {"p": "Liga Austral"}),      # `p` igual al objeto
                     ("sirvió en", {"p": "irene valdés"})):     # `p` igual al sujeto (sin mayúsculas)
        lote = _relacion(cita, **kw)
        assert not lote.claims, (cita, kw)
        assert lote.metrics.discarded_by_reason.get("predicado_es_extremo") == 1
    [c] = _relacion("sirvió en").claims                          # control: el predicado literal
    assert c.predicate.label_es == "sirvió en"


def test_coordinacion_encadenada_tampoco_es_alias():
    # El análisis puede colgar «Lía Brun» de «Tomás Ruiz» y no del primer miembro: sigue siendo coordinación.
    texto = "Llegaron Irene Valdés, Tomás Ruiz y Lía Brun."
    arbol = {"Irene": ("Llegaron", "nsubj"), "Valdés": ("Irene", "flat"), "Tomás": ("Irene", "conj"),
             "Ruiz": ("Tomás", "flat"), "Lía": ("Tomás", "conj"), "Brun": ("Lía", "flat")}
    lote = _alias(texto, arbol, ["Irene Valdés", "Tomás Ruiz", "Lía Brun"],
                  ("alias", "Irene Valdés, Tomás Ruiz y Lía Brun", {"nombre": "Irene Valdés", "alias": "Lía Brun", "ta": "alias"}))
    assert all(not e.aliases for e in lote.entities)
    assert lote.metrics.discarded_by_reason.get("alias_coordinado") == 1
