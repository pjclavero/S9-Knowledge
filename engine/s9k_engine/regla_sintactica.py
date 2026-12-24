"""Verificación determinista de afirmaciones simples (ronda 4; especificación §6.2).

«Usar reglas deterministas solo para casos que realmente prueben el
significado.» Una afirmación de narrador, afirmativa y de hecho, sin tiempo ni
hablante, cuyo sujeto y objeto aparecen literalmente en una única oración en la
que el análisis de dependencias de Stanza da exactamente:

- el verbo del predicado (palabras literales del predicado, la primera `VERB`
  y el resto preposiciones) como **raíz** de la oración, en forma personal de
  indicativo y no futuro, sin auxiliares, marcas de subordinación, adverbios,
  complementos circunstanciales ni oraciones dependientes;
- una palabra nominal del sujeto como su `nsubj` (activa: no `nsubj:pass`);
- una palabra nominal del objeto como su `obj`/`iobj`/`obl`, y, si el predicado
  lleva preposición, esa preposición es el `case` de ese objeto (si el objeto es
  `obl`, la preposición es obligatoria: «luchó contra» ≠ «luchó con»);
- y en la oración no hay negación (`Polarity=Neg`, `PronType=Neg`), comillas,
  rayas de diálogo, interrogación ni dependencias de discurso referido
  (`ccomp`, `parataxis`…),

está sostenida por la propia sintaxis de la cita: sujeto, predicado, objeto,
dirección, polaridad, modalidad y atribución quedan probados. Todo lo demás
(la gran mayoría en narrativa) va al verificador generativo. Solo usa
categorías UD de Stanza: ninguna lista de palabras ni de obras.
"""
from __future__ import annotations

from .stanza_adapter import Palabra

_SIGNOS_EXCLUIDOS = set("«»\"“”‘’„—–¿?")
_DEP_FRASE_EXCLUIDAS = frozenset({"ccomp", "parataxis", "discourse", "vocative", "dislocated", "reparandum",
                                  "orphan", "list", "csubj"})
_DEP_VERBO_PERMITIDAS = frozenset({"nsubj", "obj", "iobj", "obl", "obl:arg", "punct"})
_DEP_OBJETO = frozenset({"obj", "iobj", "obl", "obl:arg"})
_NOMINALES = frozenset({"NOUN", "PROPN"})


def _norm(t: str) -> str:
    return " ".join(t.casefold().split())


def sustenta_por_regla(palabras: list[Palabra], frase: tuple[int, int], cita: str, predicado: str,
                       sujeto: tuple[int, int], objeto: tuple[int, int]) -> bool:
    a, b = frase
    if not cita or any(c in _SIGNOS_EXCLUIDOS for c in cita) or cita.lstrip()[:1] in "-":
        return False
    w = [p for p in palabras if a <= p.inicio and p.fin <= b]
    if not w or any(p.upos is None or p.deprel is None for p in w):
        return False                                   # sin análisis de dependencias: no se prueba nada
    if any(p.rasgo("Polarity") == "Neg" or p.rasgo("PronType") == "Neg" for p in w):
        return False
    if any(p.deprel.split(":")[0] in _DEP_FRASE_EXCLUIDAS for p in w):
        return False
    texto = lambda p: cita[p.inicio - a:p.fin - a]     # noqa: E731
    tokens = _norm(predicado).split()
    if not tokens:
        return False
    coinciden = [i for i in range(len(w) - len(tokens) + 1)
                 if [_norm(texto(x)) for x in w[i:i + len(tokens)]] == tokens]
    if len(coinciden) != 1:
        return False
    i = coinciden[0]
    v, preps = w[i], w[i + 1:i + len(tokens)]
    if v.upos != "VERB" or v.deprel != "root" or any(p.upos != "ADP" for p in preps):
        return False
    if v.rasgo("VerbForm") != "Fin" or v.rasgo("Mood") != "Ind" or v.rasgo("Tense") == "Fut":
        return False
    span_v = (v.inicio, v.fin)
    dependientes = [p for p in w if p.nucleo == span_v and p is not v]
    if any(p.deprel not in _DEP_VERBO_PERMITIDAS for p in dependientes):
        return False

    def dentro(p: Palabra, tramo: tuple[int, int]) -> bool:
        return tramo[0] <= p.inicio and p.fin <= tramo[1]

    sujetos = [p for p in dependientes if p.deprel == "nsubj"]
    objetos = [p for p in dependientes if p.deprel in _DEP_OBJETO]
    s = [p for p in sujetos if dentro(p, sujeto) and p.upos in _NOMINALES]
    o = [p for p in objetos if dentro(p, objeto) and p.upos in _NOMINALES]
    if len(sujetos) != 1 or len(s) != 1 or len(objetos) != 1 or len(o) != 1:
        return False
    ob = o[0]
    for x in (s[0], ob):
        # A5 (revisión independiente): un sujeto u objeto coordinado («A o B mató a C», «C mató a A o B») no
        # prueba la proposición sobre uno solo de los nombres (una disyunción no afirma ninguno).
        if (x.deprel or "").startswith("conj") or any(p.nucleo == (x.inicio, x.fin) and (p.deprel or "").startswith("conj")
                                                      for p in w):
            return False
    casos = [p for p in w if p.nucleo == (ob.inicio, ob.fin) and p.deprel == "case"]
    if preps:
        # Las preposiciones del predicado son exactamente el `case` de ese objeto.
        if [(p.inicio, p.fin) for p in preps] != [(p.inicio, p.fin) for p in casos]:
            return False
    elif ob.deprel != "obj" and casos:
        return False                                   # «luchó con X» no prueba «luchó X»
    return True
