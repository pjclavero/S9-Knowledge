"""Lo que se apoya en las citas de un documento, y cómo sigue a esas citas cuando cambian de nivel."""
from __future__ import annotations

from s9k_contrato.comun import NivelVisibilidad as N, combinar_restrictivo

from . import modelo as M
from .contexto import Contexto, mas_permisivo
from .estado import Registro
from .ocultacion import heredado
from .resolucion import ANULADA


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
    return bool(r.get("hereda_de")) or (r["nivel_humano"] and not heredado(r) and not r.get("en_bloque"))


def siguen_a_sus_citas(cx: Contexto, documento_id: str, antes: dict[str, N]) -> list[tuple[str, Registro, N]]:
    """Lo que tenía el nivel que le daban sus citas, y el que le dan ahora que esas citas han cambiado. `antes`: el de cada
    cita antes del cambio. Lo que estaba restringido por otro motivo se queda como está."""
    b, res = cx.b, []
    cambiadas = {i for i, n in antes.items() if b.nodo(M.EVIDENCIA, i)["nivel"] != n.value}           # type: ignore[index]
    for etiqueta, r, suyas in apoyado_en(cx, documento_id, cambiadas):
        if etiqueta == M.AFIRMACION:                         # su nivel es el de la primera vez que se publicó
            apoyos = b.buscar(M.APOYO, "afirmacion_origen_id" if r["estado"] == "unida" else "afirmacion_id", [r["id"]])
            primera = min(a["revision"] for a in apoyos)
            suyas = [b.nodo(M.EVIDENCIA, a["evidencia_id"]) for a in apoyos if a["revision"] == primera]  # type: ignore[misc]
        juntar = mas_permisivo if etiqueta in (M.ENTIDAD, M.NOMBRE) else (lambda ns: combinar_restrictivo(*ns))
        if ajeno(r) or juntar([antes.get(e["id"], N(e["nivel"])) for e in suyas]).value != r["nivel"]:
            continue
        nuevo = juntar([N(e["nivel"]) for e in suyas])
        if nuevo.value != r["nivel"]:
            res.append((etiqueta, r, nuevo))
    return res
