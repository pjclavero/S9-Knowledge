"""Cuándo se ve una cita. ÚNICO sitio: lo usan las lecturas, quien da órdenes, el alcance, los avisos, la regla automática y las candidatas del
motor.

Una cita se ve si se ven ella y su fragmento, lo cerrara su fuente, alguien nombrándolo, una decisión sobre todo lo que esperaba o lo que se
ocultó de su texto en otra versión (`ocultacion`). Su documento solo cuenta si una persona lo cerró nombrándolo: si es más cerrado porque lo dice
su fuente (un documento con partes de distinto nivel), lo que una parte sostiene por sí sola se enseña, sin su documento
(`lectura.documento_de_la_cita`) y sin decir que tiene más.

A quien se le reveló la cita, no le hace falta ver su fragmento ni su documento. Pero si alguno de los dos lo cerró una persona, manda lo último
que se ordenó de cualquiera de los tres: revelarla (o volver a revelarla) después se la abre a esa persona, y cerrarlos después se la vuelve a
cerrar; si no consta qué fue antes, cerrada; y lo que concedió la regla automática no cuenta como orden. Deshacer un cierre es como si no se
hubiera dado. Si lo único que se cerró es la cita, por su nombre, manda el contrato: la concesión sigue abriéndola, y para quitarla se revoca.

Cuándo se cerró cada pieza lo lleva ella (`cerrada_en`): quien lee no recorre las órdenes ni el historial, que la web no carga.
"""
from __future__ import annotations

from math import inf
from typing import Callable

from s9k_contrato.comun import NivelVisibilidad as N

from . import modelo as M
from .estado import Borrador, Registro
from .ocultacion import expreso, restringe


def cerrado_por_alguien(x: Registro) -> bool:
    """¿Lo tiene cerrado una persona, ella misma o por lo que decidió de otra versión o de todo lo que esperaba? Con más de lo que lo cierra su
    fuente; o con lo mismo, si lo último que ordenó nombrándolo fue eso: no, si lo que hizo fue devolverlo a ese nivel (`cerrada_en`, 0)."""
    if not x["nivel_humano"]:
        return False
    origenes = x.get("niveles_origen") or [x["nivel"]]
    if any(restringe(N(x["nivel"]), N(n)) for n in origenes):
        return True
    return expreso(x) and x["nivel"] in origenes and x.get("cerrada_en") != 0


def encima_de(b: Borrador, e: Registro) -> list[tuple[str, Registro]]:
    """Lo que, además de ella, hay que ver para ver esa cita."""
    f, d = b.nodo(M.FRAGMENTO, e["chunk_id"]), b.nodo(M.DOCUMENTO, e["document_id"])
    return [*([(M.FRAGMENTO, f)] if f is not None else []), *([(M.DOCUMENTO, d)] if d is not None and cerrado_por_alguien(d) else [])]


def cita_a_la_vista(b: Borrador, e: Registro, alcanza: Callable[[Registro], bool], revelada_en: Callable[[Registro], int | None]) -> bool:
    """`alcanza`: si ve, por sí misma, una pieza como esa. `revelada_en`: la revisión en que una persona se la reveló a quien mira, la última
    vez; 0, si no consta o la concedió la regla; None, si no se le reveló."""
    if not alcanza(e):
        return False
    cierran = [x for _, x in encima_de(b, e) if not alcanza(x)]
    if not cierran:
        return True
    cuando = revelada_en(e)
    return cuando is not None and not _cerrada_desde(cuando, [e, *cierran])


def vuelta_a_cerrar(b: Borrador, e: Registro, revelada: int) -> bool:
    """Revelada en esa revisión, ¿la ha cerrado después alguien al cerrar su fragmento o su documento? Entonces, revelarla otra vez es otra
    orden (`revelaciones.aplicar`)."""
    cierran = [x for _, x in encima_de(b, e) if cerrado_por_alguien(x)]
    return bool(cierran) and _cerrada_desde(revelada, [e, *cierran])


def _cerrada_desde(revision: int, piezas: list[Registro]) -> bool:
    """¿Cerró una persona alguna de esas desde entonces? Sí, si no consta cuándo la cerró."""
    return any((x.get("cerrada_en") or inf) >= revision for x in piezas if cerrado_por_alguien(x))


__all__ = ["cerrado_por_alguien", "cita_a_la_vista", "encima_de", "vuelta_a_cerrar"]
