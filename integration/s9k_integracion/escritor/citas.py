"""Cuándo se ve una cita. ÚNICO sitio: lo usan las lecturas, quien da órdenes, el alcance, los avisos, la regla automática y las candidatas del
motor.

Una cita se ve si se ven ella y su fragmento, lo cerrara su fuente, alguien nombrándolo, una decisión sobre todo lo que esperaba o lo que se
ocultó de su texto en otra versión (`ocultacion`). Su documento solo cuenta si una persona lo cerró nombrándolo, o si está sin clasificar o
denegado, lo decidiera alguien o no. Si está clasificado y es más cerrado que ella porque lo dice su fuente (un documento con partes de distinto
nivel), lo que una parte sostiene por sí sola se enseña, sin su documento (`lectura.documento_de_la_cita`) y sin decir que tiene más.

Sin clasificar o denegado, su fragmento o su documento la cierran también para quien se le reveló: solo la ve quien vea lo sin clasificar, y lo
denegado, nadie. Al abrirla o revelarla, `alcance.siguen_sin_verse` lo dice.

A quien se le reveló la cita, no le hace falta ver su fragmento ni su documento. Pero si alguno de los dos lo cerró una persona, manda lo último
que se ordenó de cualquiera de los tres: revelarla (o volver a revelarla) después se la abre a esa persona, y cerrarlos después se la vuelve a
cerrar; si no consta qué fue antes, cerrada. Deshacer un cierre es como si no se hubiera dado. Si ninguno de los dos lo cerró una persona, aunque
sí la cita, por su nombre, manda el contrato: la concesión sigue abriéndola, y para quitarla se revoca.

Eso, si se la reveló una persona. Lo que concede la regla automática no es una orden: el cierre de una persona gana siempre, el de la cita, el de
su fragmento o el de su documento, antes o después (`lectura.concesiones_que_valen` no la cuenta sobre lo que está cerrado así). Vale para
todo lo que concede, no solo para las citas (`lectura.la_cerro_alguien`); y lo que concedió de un hecho, un nombre, una descripción, una
equivalencia o un acontecimiento, si una persona cerró alguna de las citas que lo sostienen, solo se lee mientras quede otra legible.

Cuándo se cerró cada pieza lo lleva ella (`cerrada_en`): quien lee no recorre las órdenes ni el historial, que la web no carga.
"""
from __future__ import annotations

from math import inf
from typing import Callable, Mapping

from s9k_contrato.comun import NivelVisibilidad as N, combinar_restrictivo

from . import modelo as M
from .estado import Borrador, Registro
from .ocultacion import expreso, restringe


#: En lugar de la revisión en que una persona reveló algo: lo concedió la regla automática.
DE_LA_REGLA = -1
_DE_UNA_CITA = ("documento", "fragmento", "evidencia")
_SIN_ABRIR = (N.pendiente_clasificacion.value, N.denegado.value)
#: En una copia con la que se lee como si la pieza tuviera otro nivel: el que tiene de verdad. Lo que cerró una persona se decide con ese: que
#: quien lee le ponga «denegado» para no enseñarla no es que alguien la cerrara.
NIVEL_DE_VERDAD = "nivel_de_verdad"


def _nivel(x: Registro) -> str:
    return x.get(NIVEL_DE_VERDAD) or x["nivel"]


def sin_abrir(x: Registro) -> bool:
    """Sin clasificar o denegado: ninguna concesión abre lo que tiene debajo."""
    return _nivel(x) in _SIN_ABRIR


def dados_por_su_fuente(x: Registro) -> list[N]:
    """Los niveles con los que se mide si una persona lo ha cerrado más que su fuente. Los de un documento son los de sus partes, y los de las más
    abiertas solo constan si llegaron antes: cuenta el del conjunto, que es el que tiene. Si no se comparan, todos."""
    niveles = [N(n) for n in x.get("niveles_origen") or [_nivel(x)]]
    if x["elemento_clave"].split("|")[0] == "documento" and (junto := combinar_restrictivo(*niveles)) != N.pendiente_clasificacion:
        return [junto]
    return niveles


def cerrado_por_alguien(x: Registro) -> bool:
    """¿Lo tiene cerrado una persona, ella misma o por lo que decidió de otra versión o de todo lo que esperaba? Con más de lo que lo cierra su
    fuente; o con lo mismo, si lo último que ordenó nombrándolo fue eso: no, si lo que hizo fue devolverlo a ese nivel (`cerrada_en`, 0). De lo
    que no es una cita ni lo que tiene encima, si alguien la nombró, solo ese 0 dice que no: entre sus niveles de origen están también los que le
    añadió una persona."""
    if not x["nivel_humano"]:
        return False
    if expreso(x) and x["elemento_clave"].split("|")[0] not in _DE_UNA_CITA:
        return x.get("cerrada_en") != 0
    origenes = dados_por_su_fuente(x)
    if any(restringe(N(_nivel(x)), n) for n in origenes):
        return True
    return expreso(x) and _nivel(x) in origenes and x.get("cerrada_en") != 0


def encima_de(b: Borrador, e: Registro, como: Mapping[str, Registro] | None = None) -> list[tuple[str, Registro]]:
    """Lo que, además de ella, hay que ver para ver esa cita. `como`: si alguno se mira con otro nivel del que tiene hoy."""
    f, d = ((como or {}).get(i) or b.nodo(de, i) for de, i in ((M.FRAGMENTO, e["chunk_id"]), (M.DOCUMENTO, e["document_id"])))
    cuenta = d is not None and (sin_abrir(d) or cerrado_por_alguien(d))
    return [*([(M.FRAGMENTO, f)] if f is not None else []), *([(M.DOCUMENTO, d)] if cuenta else [])]


def cita_a_la_vista(b: Borrador, e: Registro, alcanza: Callable[[Registro], bool], revelada_en: Callable[[Registro], int | None],
                    como: Mapping[str, Registro] | None = None) -> bool:
    """`alcanza`: si ve, por sí misma, una pieza como esa. `revelada_en`: la revisión en que una persona se la reveló a quien mira, la última
    vez; 0, si no consta; `DE_LA_REGLA`; None, si no se le reveló."""
    if not alcanza(e):
        return False
    encima = [x for _, x in encima_de(b, e, como) if not alcanza(x)]
    if not encima:
        return True
    if any(map(sin_abrir, encima)):
        return False
    cuando = revelada_en(e)
    return cuando is not None and not _manda_el_cierre(e, encima, cuando)


def vuelta_a_cerrar(b: Borrador, e: Registro, revelada: int) -> bool:
    """Revelada en esa revisión, ¿la ha cerrado después alguien? Entonces, revelarla otra vez es otra orden (`revelaciones.aplicar`). Con el mismo
    criterio que al leerla, para quien no alcance nada de lo que tiene encima."""
    return _manda_el_cierre(e, [x for _, x in encima_de(b, e)], revelada)


def _manda_el_cierre(e: Registro, encima: list[Registro], revelada: int) -> bool:
    """Entre haberla revelado en esa revisión y lo que tiene encima, ¿manda lo que cerró una persona? Si encima no cerró nada, no. Si no consta
    cuándo lo cerró, sí. Sobre lo que concedió la regla, siempre: `DE_LA_REGLA` es anterior a todas."""
    cerradas = [x for x in encima if cerrado_por_alguien(x)]
    if cerradas and cerrado_por_alguien(e):
        cerradas.append(e)
    return any((x.get("cerrada_en") or inf) >= revelada for x in cerradas)


__all__ = ["DE_LA_REGLA", "NIVEL_DE_VERDAD", "cerrado_por_alguien", "cita_a_la_vista", "encima_de", "sin_abrir", "vuelta_a_cerrar"]
