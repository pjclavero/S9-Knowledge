"""Lo que se apoya en las citas de un documento, y cómo sigue a esas citas cuando cambian de nivel."""
from __future__ import annotations

from typing import Iterator

from s9k_contrato.comun import NivelVisibilidad as N, combinar_restrictivo

from . import modelo as M
from .contexto import Contexto, mas_permisivo
from .estado import Registro
from .niveles import el_menos_cerrado
from .ocultacion import expreso, libre
from .resolucion import ANULADA


#: Primero aquello de lo que dependen las demás.
_TURNO = {"fusionada": 0, "unida": 1}


def apoyado_en(cx: Contexto, documento_id: str, citas: set[str]) -> list[tuple[str, Registro, list[Registro]]]:
    """Todo lo publicado que se apoya en alguna de esas citas del documento, con todas las citas que tiene. Las entidades,
    al final: dependen de lo demás."""
    b = cx.b
    res = []
    afirmaciones = {i for a in b.buscar(M.APOYO, "document_id", [documento_id]) if a["evidencia_id"] in citas
                    for i in (a["afirmacion_id"], a["afirmacion_origen_id"])}
    for i in sorted(afirmaciones):
        r = b.nodo(M.AFIRMACION, i)
        campo = "afirmacion_origen_id" if r["estado"] == "unida" else "afirmacion_id"
        res.append((M.AFIRMACION, r, [a["evidencia_id"] for a in b.buscar(M.APOYO, campo, [i])]))
    for etiqueta in (M.EVENTO, M.EQUIVALENCIA, M.DESCRIPCION, M.NOMBRE, M.ENTIDAD):
        res += [(etiqueta, r, r["evidencias"]) for r in b.listar(etiqueta) if citas & set(r.get("evidencias") or [])]
    return [(e, r, [b.nodo(M.EVIDENCIA, i) for i in suyas]) for e, r, suyas in res if r["estado"] != ANULADA]   # type: ignore[misc]


def ajeno(r: Registro) -> bool:
    """Dice lo ocultado, o alguien decidió ya sobre ello en concreto: no sigue a lo demás."""
    return bool(r.get("hereda_de")) or expreso(r)


def siguen_a_sus_citas(cx: Contexto, documento_id: str, antes: dict[str, N]) -> Iterator[tuple[str, Registro, N]]:
    """Lo que tenía el nivel que le daban sus citas (y su propia restricción, `Contexto.reabrir`), y el que le dan ahora que
    esas citas han cambiado. `antes`: el de cada cita antes del cambio. Lo que estaba restringido por otro motivo se queda como
    está. Quien lo recorre aplica cada uno antes de pedir el siguiente: lo que cuelga de una entidad absorbida mira el de ella."""
    b = cx.b
    cambiadas = {i for i, n in antes.items() if b.nodo(M.EVIDENCIA, i)["nivel"] != n.value}           # type: ignore[index]
    siguen = []                                              # se decide antes de cambiar nada: unas dependen de otras
    for etiqueta, r, suyas in apoyado_en(cx, documento_id, cambiadas):
        if etiqueta == M.AFIRMACION:                         # su nivel es el de la primera vez que se publicó
            apoyos = b.buscar(M.APOYO, "afirmacion_origen_id" if r["estado"] == "unida" else "afirmacion_id", [r["id"]])
            primera = min(a["revision"] for a in apoyos)
            suyas = [b.nodo(M.EVIDENCIA, a["evidencia_id"]) for a in apoyos if a["revision"] == primera]  # type: ignore[misc]
        if etiqueta in M.CON_APOYOS and libre(r):            # la sostienen sus apoyos, cada uno por su lado
            tenia = el_menos_cerrado(cx, r, antes)
            if tenia is not None and tenia.nivel.value == r["nivel"]:
                siguen.append((etiqueta, r, suyas, None))
            continue
        juntar = mas_permisivo if etiqueta in (M.ENTIDAD, M.NOMBRE) else (lambda ns: combinar_restrictivo(*ns))
        if not ajeno(r) and cx.reabrir(etiqueta, r, juntar([antes.get(e["id"], N(e["nivel"])) for e in suyas])).value == r["nivel"]:
            siguen.append((etiqueta, r, suyas, juntar))
    for etiqueta, r, suyas, juntar in sorted(siguen, key=lambda x: _TURNO.get(x[1]["estado"], len(_TURNO))):
        if juntar is None:
            nuevo = a.nivel if (a := el_menos_cerrado(cx, r)) is not None else N(r["nivel"])
        else:
            nuevo = cx.reabrir(etiqueta, r, juntar([N(e["nivel"]) for e in suyas]))
        if nuevo.value != r["nivel"]:
            yield etiqueta, r, nuevo
