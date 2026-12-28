"""Primer documento real (28-12-2026): un cuento cuyos personajes no tienen nombre propio salía vacío."""
from fabricas import GeneradorFalso, VerificadorFalso, documento_stanza, ejecutar, fragmento

F = {"f": "+ hecho narrador"}


def _lote(texto, filas, **kw):
    ch = fragmento(texto)
    pal = dict(upos={"el": "DET", "El": "DET", "un": "DET", "los": "DET", "miró": "VERB", "habló": "VERB", "a": "ADP",
                     "al": "ADP", "con": "ADP", "vio": "VERB"},
               feats={"el": "Definite=Def|Number=Sing", "El": "Definite=Def|Number=Sing", "un": "Definite=Ind",
                      "los": "Definite=Def|Number=Plur", "zorros": "Number=Plur"})
    pal.update(kw)
    return ejecutar([ch], GeneradorFalso(filas), VerificadorFalso(), documentos={ch.chunk_id: documento_stanza(texto, **pal)})


def test_personaje_con_articulo_definido_es_una_sola_entidad_y_conserva_sus_hechos():
    lote = _lote("El zorro miró a el niño. Ana habló con el zorro. Luis vio a el niño.",
                 [("entidad", "el zorro", {"tipo": "personaje"}), ("entidad", "niño", {"tipo": "personaje"}),
                  ("afirmacion", "miró", {"s": "El zorro", "p": "miró", "o": "el niño", **F}),
                  ("afirmacion", "habló con", {"s": "Ana", "p": "habló con", "o": "el zorro", **F})])
    nombres = {e.entity_id: e.preferred_label for e in lote.entities}
    assert sorted(n for n in nombres.values() if n in ("zorro", "niño")) == ["niño", "zorro"]
    hechos = {(nombres[c.subject_id], nombres.get(c.object_entity_id)) for c in lote.claims}
    assert ("zorro", "niño") in hechos


def test_nombre_comun_suelto_indefinido_o_en_plural_no_abre_ficha():
    lote = _lote("Ana vio a un zorro. Luis vio a un zorro. Ana miró a el niño. los zorros. los zorros.",
                 [("entidad", "zorro", {"tipo": "animal"}), ("entidad", "niño", {"tipo": "personaje"}),
                  ("entidad", "zorros", {"tipo": "animal"})])
    assert not {e.preferred_label for e in lote.entities} & {"zorro", "niño", "zorros"}
