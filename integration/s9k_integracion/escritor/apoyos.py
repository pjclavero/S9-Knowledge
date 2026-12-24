"""Lo que se apoya en las citas de un documento, y cómo sigue a esas citas cuando cambian de nivel."""
from __future__ import annotations

from typing import Iterator, Sequence

from s9k_contrato.comun import NivelVisibilidad as N, combinar_restrictivo

from . import modelo as M
from .contexto import Contexto, mas_permisivo
from .estado import Borrador, Registro
from .niveles import el_menos_cerrado, nivel_por
from .ocultacion import expreso, libre
from .resolucion import ANULADA, nota_de


#: Primero aquello de lo que dependen las demás.
_TURNO = {"fusionada": 0, "unida": 1}


def de_nota(b: Borrador, r: Registro) -> bool:
    """¿Es una cita de una nota personal, o algo que solo dicen notas, y sigue siendo solo de quien la escribió?"""
    if r["nivel"] != N.usuario.value:
        return False
    citas = [r] if r.get("chunk_id") else [e for i in r.get("evidencias") or [] if (e := b.nodo(M.EVIDENCIA, i)) is not None]
    return bool(r.get("nota_de")) or (bool(citas) and all(nota_de(b, [(e["document_id"], e["chunk_id"])]) for e in citas))


def sin_notas(b: Borrador, r: Registro, rs: Sequence[Registro]) -> list[Registro]:
    """De lo que sostiene a `r`, lo que cuenta para su nivel. Que la nota de alguien hable de ella no se lo cambia a los demás, ni debe
    notarse. Si ella misma es de una nota, sí: es lo que la sostiene."""
    return list(rs) if r["nivel"] == N.usuario.value else [x for x in rs if not de_nota(b, x)]


def apoyado_en(cx: Contexto, documento_id: str, citas: set[str]) -> list[tuple[str, Registro, list[Registro]]]:
    """Todo lo publicado que se apoya en alguna de esas citas del documento, con todas las citas que tiene (de una entidad, un nombre o un
    evento, las que cuentan: `sin_notas`). Las entidades, al final: dependen de lo demás."""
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
    con_citas = [(e, r, [b.nodo(M.EVIDENCIA, i) for i in suyas]) for e, r, suyas in res if r["estado"] != ANULADA]

    def cuentan(etiqueta: str, r: Registro, es: list[Registro]) -> list[Registro]:
        if etiqueta == M.EVENTO:                             # con todas ellas se calcula el suyo: si solo hay notas, son lo que lo sostiene
            return sin_notas(b, r, es) or es
        return sin_notas(b, r, es) if etiqueta in (M.ENTIDAD, M.NOMBRE) else es
    return [(e, r, cuentan(e, r, es)) for e, r, es in con_citas]                                      # type: ignore[misc,arg-type]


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
        if not ajeno(r) and cx.reabrir(etiqueta, r, juntar([nivel_por(b, r, e, antes) for e in suyas])).value == r["nivel"]:
            siguen.append((etiqueta, r, suyas, juntar))
    for etiqueta, r, suyas, juntar in sorted(siguen, key=lambda x: _TURNO.get(x[1]["estado"], len(_TURNO))):
        if juntar is None:
            nuevo = a.nivel if (a := el_menos_cerrado(cx, r)) is not None else N(r["nivel"])
        else:
            nuevo = cx.reabrir(etiqueta, r, juntar([nivel_por(b, r, e) for e in suyas]))
        if nuevo.value != r["nivel"]:
            yield etiqueta, r, nuevo
