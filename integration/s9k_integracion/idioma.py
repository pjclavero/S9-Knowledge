"""En qué idioma está un documento, de los que el análisis lingüístico tiene instalados (español, inglés y francés).

Cuenta palabras gramaticales, que no dependen del tema: sin modelos ni dependencias. Decide el documento entero, no cada
fragmento, para no cambiar de modelo a mitad. Si no hay bastante para decidir, vale el español, el idioma del producto.
"""
from __future__ import annotations

import re

PREDETERMINADO = "es"
_PALABRAS = {
    "es": "el la los las de del que y en un una por con para se su sus lo como más pero no es al le era fue había este esta "
          "cuando muy sin sobre también hasta donde quien desde todo nos ya ha son",
    "en": "the of and to in a is that it was for on with as his her he she they at by this from had not are but or an be were "
          "which you have their who there been would when all will",
    "fr": "le la les de des du et un une dans que qui pour pas sur il elle est au aux ce cette ces avec se son sa ses ne plus "
          "par mais ou où était je vous nous dit comme tout leur sont été avait c'est d'un d'une qu'il",
}
_CONJUNTOS = {k: frozenset(v.split()) for k, v in _PALABRAS.items()}
_PALABRA = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?")


def detectar_idioma(texto: str, maximo: int = 20000) -> str:
    palabras = [p.replace("’", "'").lower() for p in _PALABRA.findall(texto[:maximo])]
    cuentas = {k: sum(p in c for p in palabras) for k, c in _CONJUNTOS.items()}
    mejor = max(cuentas, key=lambda k: (cuentas[k], k == PREDETERMINADO))
    return mejor if cuentas[mejor] else PREDETERMINADO
