"""Comprobación sintáctica de la factualidad que declara el modelo (ronda 5).

El modelo declara polaridad y atribución en `f`; aquí se contrasta con el
análisis de dependencias de Stanza del propio predicado literal (el tramo que
devuelve el modelo). Solo categorías UD, ninguna lista de palabras:

- negación: una palabra con `Polarity=Neg` o `PronType=Neg` dentro del tramo
  o dependiente directa de su núcleo (o del núcleo del que el tramo es cópula
  o auxiliar) niega el predicado aunque el modelo diga «+» (defecto 8: «no
  irradie un aura divina» salía afirmativa);
- discurso referido: si el núcleo del predicado es una oración completiva
  (`ccomp`, `csubj`, `csubj:pass`) de un verbo, lo afirma quien habla en ese
  verbo, no el narrador (defecto 9: «Se dice que los elfos… son bellos»).

Nada de esto rellena lo que el modelo omitió: si el modelo no da `f`, el hecho
se sigue descartando.
"""
from __future__ import annotations

from .stanza_adapter import Palabra

_COPULA_AUX = ("cop", "aux", "aux:pass")
_COMPLETIVAS = ("ccomp", "csubj", "csubj:pass")


def _indice(palabras: list[Palabra]) -> dict[tuple[int, int], Palabra]:
    return {(p.inicio, p.fin): p for p in palabras}


def nucleos(palabras: list[Palabra], ini: int, fin: int) -> list[Palabra]:
    """Núcleos del tramo [ini, fin): sus palabras cuyo núcleo sintáctico queda fuera
    del tramo; si el tramo es solo cópula o auxiliar, también su núcleo externo."""
    idx = _indice(palabras)
    dentro = [p for p in palabras if ini <= p.inicio and p.fin <= fin]
    out = [p for p in dentro if p.nucleo is None or not (ini <= p.nucleo[0] and p.nucleo[1] <= fin)]
    for p in list(out):
        if (p.deprel or "") in _COPULA_AUX and p.nucleo in idx and idx[p.nucleo] not in out:
            out.append(idx[p.nucleo])
    return out


def _negativa(p: Palabra) -> bool:
    return p.rasgo("Polarity") == "Neg" or p.rasgo("PronType") == "Neg"


def negacion(palabras: list[Palabra], ini: int, fin: int) -> bool:
    if any(_negativa(p) for p in palabras if ini <= p.inicio and p.fin <= fin):
        return True
    cabezas = {(p.inicio, p.fin) for p in nucleos(palabras, ini, fin)}
    return any(_negativa(p) and p.nucleo in cabezas and (p.deprel or "").split(":")[0] == "advmod"
               for p in palabras)


def discurso_referido(palabras: list[Palabra], ini: int, fin: int) -> bool:
    """El núcleo del predicado (subiendo por coordinaciones) es completiva de un verbo."""
    idx = _indice(palabras)
    for p in nucleos(palabras, ini, fin):
        vistos = set()
        while p is not None and (p.deprel or "") == "conj" and p.nucleo in idx and p.nucleo not in vistos:
            vistos.add(p.nucleo)
            p = idx[p.nucleo]
        if p is not None and (p.deprel or "") in _COMPLETIVAS and p.nucleo in idx \
                and idx[p.nucleo].upos in ("VERB", "AUX"):
            return True
    return False
