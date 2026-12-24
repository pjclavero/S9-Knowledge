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


def verbo_del_predicado(palabras: list[Palabra], texto: str, ini: int, fin: int, predicado: str) -> Palabra | None:
    """La única palabra VERB/AUX de [ini, fin) cuya forma es una palabra del predicado
    («conferian» en «…de honor que conferian los ricoshombres…»); None si no hay
    exactamente una (no se juzga)."""
    formas = {w.casefold() for w in predicado.split()}
    verbos = [p for p in palabras if ini <= p.inicio and p.fin <= fin and p.upos in ("VERB", "AUX")
              and texto[p.inicio:p.fin].casefold() in formas]
    return verbos[0] if len(verbos) == 1 else None


def sujetos_del_predicado(palabras: list[Palabra], texto: str, ini: int, fin: int, predicado: str
                          ) -> list[tuple[int, int]] | None:
    """Sujetos (`nsubj`, no pasivos) del verbo del predicado; None si no se localiza el verbo."""
    v = verbo_del_predicado(palabras, texto, ini, fin, predicado)
    if v is None:
        return None
    return [(p.inicio, p.fin) for p in palabras if p.nucleo == (v.inicio, v.fin) and (p.deprel or "") == "nsubj"]


def cabeza(palabras: list[Palabra], i: int, f: int) -> Palabra | None:
    """La única palabra de [i, f) cuyo núcleo queda fuera del tramo (None si no hay una sola)."""
    hs = [p for p in palabras if i <= p.inicio and p.fin <= f
          and (p.nucleo is None or not (i <= p.nucleo[0] and p.nucleo[1] <= f))]
    return hs[0] if len(hs) == 1 else None


def coordinados(palabras: list[Palabra], a: tuple[int, int], b: tuple[int, int]) -> bool:
    """B02.4: los dos tramos son miembros de una misma coordinación («A, B y C»): subiendo por los
    enlaces `conj` desde sus cabezas se llega al mismo primer miembro (el análisis puede encadenar
    «C» a «B» en vez de a «A»). Dos nombres coordinados son referentes distintos; nunca un nombre y
    su alias."""
    ha, hb = cabeza(palabras, *a), cabeza(palabras, *b)
    if ha is None or hb is None or ha is hb:
        return False
    idx = _indice(palabras)
    conj = lambda h: (h.deprel or "").split(":")[0] == "conj"

    def primero(h):
        vistos = set()
        while conj(h) and h.nucleo in idx and h.nucleo not in vistos:
            vistos.add(h.nucleo)
            h = idx[h.nucleo]
        return h
    return (conj(ha) or conj(hb)) and primero(ha) is primero(hb)


def nucleo_comun(palabras: list[Palabra], tramos: list[tuple[int, int]]) -> Palabra | None:
    """Primer antecesor común de las cabezas de los tramos (sujeto y objeto o valor)."""
    idx = _indice(palabras)
    cadenas = []
    for i, f in tramos:
        p = cabeza(palabras, i, f)
        if p is None:
            return None
        cadena, vistos = [], set()
        while p is not None and (p.inicio, p.fin) not in vistos:
            vistos.add((p.inicio, p.fin))
            cadena.append((p.inicio, p.fin))
            p = idx.get(p.nucleo) if p.nucleo else None
        cadenas.append(cadena)
    if len(cadenas) < 2:
        return None
    comunes = [k for k in cadenas[0] if all(k in c for c in cadenas[1:])]
    return idx[comunes[0]] if comunes else None


def negacion_del_hecho(palabras: list[Palabra], ini: int, fin: int, tramos: list[tuple[int, int]]) -> bool:
    """Ronda 6: la negación tiene que afectar al predicado que une los extremos, no estar en
    cualquier sitio del tramo («pero no así en Aragón, donde las caballerías… constituyen
    nobleza»: el «no» niega lo anterior, no «constituyen»). Con árbol: palabra negativa
    dependiente del núcleo común de sujeto y objeto (o dentro de un extremo). Sin árbol
    o sin núcleo común (extremo fuera de la frase): la regla de la ronda 5 sobre el tramo."""
    h = nucleo_comun(palabras, tramos)
    if h is None:
        return negacion(palabras, ini, fin)
    k = (h.inicio, h.fin)
    return any(_negativa(p) and (p.nucleo == k or any(i <= p.inicio and p.fin <= f for i, f in tramos))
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


def _subir_conj(p: Palabra, idx: dict) -> Palabra:
    vistos = set()
    while (p.deprel or "") == "conj" and p.nucleo in idx and p.nucleo not in vistos:
        vistos.add(p.nucleo)
        p = idx[p.nucleo]
    return p


def matriz_no_verbal(palabras: list[Palabra], ini: int, fin: int) -> Palabra | None:
    """El núcleo no verbal («falso», «cierto», «posible») del que el predicado es completiva, o None."""
    idx = _indice(palabras)
    for p in nucleos(palabras, ini, fin):
        p = _subir_conj(p, idx)
        if (p.deprel or "") in _COMPLETIVAS and p.nucleo in idx and idx[p.nucleo].upos not in ("VERB", "AUX"):
            return idx[p.nucleo]
    return None


def negada(palabras: list[Palabra], h: Palabra) -> bool:
    """Una palabra negativa depende directamente de `h`."""
    return any(_negativa(p) and p.nucleo == (h.inicio, h.fin) for p in palabras)


def completiva_no_verbal(palabras: list[Palabra], ini: int, fin: int) -> bool:
    """M2 (revisión independiente): el núcleo del predicado es completiva de un núcleo NO verbal
    («Es falso que X sirviera…», «No es cierto que…», «Es posible que…»: `csubj` de un adjetivo o
    sustantivo con cópula). El hecho está incrustado en una valoración: ni el «+» ni la atribución al
    narrador se pueden dar por buenos. Solo categorías UD."""
    idx = _indice(palabras)
    for p in nucleos(palabras, ini, fin):
        p = _subir_conj(p, idx)
        if (p.deprel or "") in _COMPLETIVAS and p.nucleo in idx and idx[p.nucleo].upos not in ("VERB", "AUX"):
            return True
    return False


def verbo_de_los_argumentos(palabras: list[Palabra], tramos: list[tuple[int, int]]) -> tuple[int, int] | None:
    """M2: para un acontecimiento anclado por argumentos (sin tramo del disparador), el núcleo verbal del que
    dependen sus argumentos literales: el núcleo común, o el núcleo de un único argumento. None si no hay uno."""
    idx = _indice(palabras)
    h = nucleo_comun(palabras, tramos) if len(tramos) >= 2 else None
    if h is None and tramos:
        c = cabeza(palabras, *tramos[0])
        h = idx.get(c.nucleo) if c is not None and c.nucleo else None
    while h is not None and h.upos not in ("VERB", "AUX") and h.nucleo in idx:
        h = idx[h.nucleo]
    return (h.inicio, h.fin) if h is not None and h.upos in ("VERB", "AUX") else None


def marco_de_los_argumentos(palabras: list[Palabra], tramos: list[tuple[int, int]]) -> dict | None:
    """N5/M2 (segunda revisión), acontecimiento anclado por argumentos (sin disparador literal). Con TODOS sus
    argumentos literales (participantes, lugar, tiempo):

    - `verbo`: el verbo que los rige (núcleo común, o el núcleo de un argumento único), sobre el que se
      contrasta la negación. Si el núcleo común de dos o más argumentos es un NOMBRE (inciso «Aldo Ferro (Villa
      Roca, 1120) nunca visitó…»), el acontecimiento está en el inciso y no hereda la negación del verbo de la
      oración: `verbo` None e `inciso` True;
    - `referido` / `incrustada`: en TODO el camino hasta la raíz, algún enlace completiva (de un verbo / de un
      núcleo no verbal) o algún verbo que rige una completiva. Dos señales independientes: el rumor no depende
      de un solo enlace del árbol.
    None si algún argumento no tiene cabeza única o no hay núcleo."""
    idx = _indice(palabras)
    cabezas = [cabeza(palabras, *t) for t in tramos]
    if not cabezas or any(c is None for c in cabezas):
        return None
    h = nucleo_comun(palabras, tramos) if len(tramos) >= 2 else idx.get(cabezas[0].nucleo) if cabezas[0].nucleo else None
    if h is None:
        return None
    verbal = ("VERB", "AUX")
    inciso = len(tramos) >= 2 and h.upos not in verbal
    v = h
    while v is not None and v.upos not in verbal and v.nucleo in idx:
        v = idx[v.nucleo]
    referido = incrustada = False
    p, vistos = h, set()
    while p is not None and (p.inicio, p.fin) not in vistos:
        vistos.add((p.inicio, p.fin))
        if (p.deprel or "") in _COMPLETIVAS and p.nucleo in idx:
            if idx[p.nucleo].upos in verbal:
                referido = True
            else:
                incrustada = True
        if p.upos in verbal and any(q.nucleo == (p.inicio, p.fin) and (q.deprel or "") in _COMPLETIVAS
                                    for q in palabras):
            referido = True
        p = idx.get(p.nucleo) if p.nucleo else None
    return {"verbo": None if inciso or v is None or v.upos not in verbal else (v.inicio, v.fin),
            "inciso": inciso, "referido": referido, "incrustada": incrustada}
