"""Normalización determinista para comparar predicciones con el gold
(docs/PLAN_DE_PRUEBAS.md §5.1): NFKC, minúsculas y sin acentos."""
from __future__ import annotations

import re
import unicodedata

_NO_PALABRA = re.compile(r"[^\w\s]", re.UNICODE)
_ESPACIOS = re.compile(r"\s+")
_NUMERO = re.compile(r"^[+-]?(\d{1,3}(?:[.\s]\d{3})+|\d+)(?:,(\d+))?$|^[+-]?\d+\.\d+$")
INVERSA = " (inversa)"


def norm(texto: str | None) -> str:
    """Forma canónica de comparación: NFKC, sin diacríticos, minúsculas,
    sin puntuación y con espacios simples. `_` cuenta como espacio."""
    t = unicodedata.normalize("NFKC", texto or "").replace("_", " ")
    t = "".join(c for c in unicodedata.normalize("NFD", t) if unicodedata.category(c) != "Mn")
    t = _NO_PALABRA.sub(" ", t.lower())
    return _ESPACIOS.sub(" ", t).strip()


def numero(texto: str | int | float | None) -> float | None:
    """Número de un literal («40», «1.500», «3,5», 12.0) o None si no es solo un número."""
    if texto is None or isinstance(texto, bool):
        return None
    if isinstance(texto, (int, float)):
        return float(texto)
    t = unicodedata.normalize("NFKC", str(texto)).strip()
    if not _NUMERO.match(t):
        return None
    if re.fullmatch(r"[+-]?\d+\.\d+", t) and not re.fullmatch(r"[+-]?\d{1,3}\.\d{3}", t):
        return float(t)  # decimal con punto
    entero, _, dec = t.partition(",")
    entero = re.sub(r"[.\s]", "", entero)
    return float(f"{entero}.{dec}" if dec else entero)


def contiene_secuencia(a: str, b: str) -> bool:
    """¿La secuencia de palabras normalizada `b` aparece entera dentro de `a`?"""
    pa, pb = norm(a).split(), norm(b).split()
    if not pb:
        return False
    return any(pa[i:i + len(pb)] == pb for i in range(len(pa) - len(pb) + 1))


def solapan(a: tuple[int, int], b: tuple[int, int]) -> int:
    """Caracteres en común de dos tramos [ini, fin)."""
    return max(0, min(a[1], b[1]) - max(a[0], b[0]))


#: Grupos de tipos compatibles. Son categorías generales de cualquier dominio,
#: no vocabulario de una obra o un juego (AGENTS.md §3, motor genérico). Lo que
#: no resuelven decide el juez o queda pendiente.
GRUPOS_TIPO: tuple[frozenset[str], ...] = (
    frozenset({"persona", "personaje", "humano", "individuo", "ser humano", "persona fisica"}),
    frozenset({"lugar", "ubicacion", "localidad", "ciudad", "pueblo", "villa", "aldea", "region", "pais",
               "territorio", "zona", "paraje", "sitio", "provincia", "comarca", "barrio", "isla", "accidente geografico"}),
    frozenset({"organizacion", "institucion", "grupo", "faccion", "orden", "compania", "empresa", "asociacion",
               "colectivo", "clan", "familia", "linaje", "pueblo etnico", "ejercito", "tropa"}),
    frozenset({"obra", "libro", "texto", "documento", "publicacion", "obra literaria"}),
    frozenset({"criatura", "animal", "monstruo", "bestia", "ser"}),
    frozenset({"edificio", "monumento", "construccion", "templo", "iglesia", "basilica", "catedral", "palacio",
               "castillo", "museo", "puente", "estructura"}),
    frozenset({"objeto", "artefacto", "reliquia", "arma", "herramienta", "utensilio"}),
    frozenset({"deidad", "dios", "diosa", "divinidad"}),
)


def tipos_compatibles(a: str | None, b: str | None) -> bool | None:
    """True si son compatibles por regla; None si la regla no decide (juez)."""
    na, nb = norm(a), norm(b)
    if not na or not nb or na == nb:
        return True
    if na.split()[0] == nb.split()[0]:
        return True
    for g in GRUPOS_TIPO:
        if na in g and nb in g:
            return True
    return None
