"""Cuándo se ve una cita. ÚNICO sitio: lo usan las lecturas, quien da órdenes, el alcance, los avisos y las candidatas del motor.

Una cita se ve si se ven ella y su fragmento. Su documento solo cuenta si una persona lo cerró nombrándolo: si es más cerrado porque lo dice
su fuente (un documento con partes de distinto nivel), lo que una parte sostiene por sí sola se enseña, sin su documento
(`lectura.documento_de_la_cita`) y sin decir que tiene más. Del fragmento no cuenta lo que se le cerró por si decía algo ocultado en otra
versión, ni lo que se decidió de él sin nombrarlo: ahí cada cita se mira por lo que dice ella (`ocultacion`).

A quien se le reveló la cita, no le hace falta ver su fragmento ni su documento; pero si los cerró una persona, manda lo último que se ordenó de
cualquiera de los tres: revelarla después de cerrar el documento se la abre a esa persona, y cerrarlo después se la vuelve a cerrar. Si no
consta qué fue antes, cerrada. Deshacer un cierre es como si no se hubiera dado.
"""
from __future__ import annotations

import json
from math import inf
from typing import Callable

from s9k_contrato.comun import NivelVisibilidad as N, comparar_restriccion
from s9k_contrato.publicacion import CorrectionOp

from . import modelo as M
from .estado import Borrador, Registro
from .ocultacion import expreso, heredado, restringe


def cerrado_por_alguien(b: Borrador, etiqueta: str, x: Registro) -> bool:
    """¿Lo tiene cerrado una persona, nombrándolo? Con más de lo que lo cierra su fuente, o con lo mismo si lo último que ordenó fue eso: no, si
    lo que hizo fue devolverlo a ese nivel."""
    if not expreso(x):
        return False
    origenes = x.get("niveles_origen") or [x["nivel"]]
    if any(restringe(N(x["nivel"]), N(n)) for n in origenes):
        return True
    return x["nivel"] in origenes and [cierra for _, cierra in _ordenes(b, etiqueta, x)][-1:] == [True]


def encima_de(b: Borrador, e: Registro) -> list[tuple[str, Registro]]:
    """Lo que, además de ella, hay que ver para ver esa cita."""
    f, d = b.nodo(M.FRAGMENTO, e["chunk_id"]), b.nodo(M.DOCUMENTO, e["document_id"])
    return [*([(M.FRAGMENTO, f)] if f is not None and not heredado(f) and not f.get("en_bloque") else []),
            *([(M.DOCUMENTO, d)] if d is not None and cerrado_por_alguien(b, M.DOCUMENTO, d) else [])]


def cita_a_la_vista(b: Borrador, e: Registro, alcanza: Callable[[Registro], bool], revelada_en: Callable[[Registro], int | None]) -> bool:
    """`alcanza`: si ve, por sí misma, una pieza como esa. `revelada_en`: la revisión en que se le reveló a quien mira, la última vez; 0, si no
    consta; None, si no se le reveló."""
    if not alcanza(e):
        return False
    cierran = [x for x in encima_de(b, e) if not alcanza(x[1])]
    if not cierran:
        return True
    cuando = revelada_en(e)
    return cuando is not None and all(cuando > _ultimo_cierre(b, *x) for x in ((M.EVIDENCIA, e), *cierran) if cerrado_por_alguien(b, *x))


def _ultimo_cierre(b: Borrador, etiqueta: str, x: Registro) -> float:
    """La revisión de la última orden que la cerró. Infinito: no consta."""
    return max((revision for revision, cierra in _ordenes(b, etiqueta, x) if cierra), default=inf)


def _ordenes(b: Borrador, etiqueta: str, x: Registro) -> list[tuple[int, bool]]:
    """Las que siguen valiendo y decidieron su nivel nombrándola, por orden: en qué revisión, y si la cerraron o confirmaron que seguía así."""
    decidida = {c["revision"] for c in b.buscar(M.CLASIFICACION, "elemento_clave", [x["elemento_clave"]]) if c["registro_id"] == x["id"]}
    suya = f"{etiqueta} {x['id']}"

    def cierra(c: Registro) -> bool:
        antes, despues = next((p["nivel"] for e, i, p in json.loads(c["cambios"])["cambios"] if (e, i) == (etiqueta, x["id"]) and "nivel" in p),
                              (None, None))
        return antes is None or comparar_restriccion(N(despues), N(antes)) not in ("menor", "igual")
    return sorted((c["revision"], cierra(c)) for c in b.listar(M.CORRECCION)
                  if c["revision"] in decidida and c["estado"] == "vigente" and c["op"] == CorrectionOp.cambiar_visibilidad.value
                  and suya in (c.get("nombradas") or []))


__all__ = ["cerrado_por_alguien", "cita_a_la_vista", "encima_de"]
