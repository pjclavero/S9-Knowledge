"""Muestra estratificada para la segunda anotación independiente (PLAN_DE_PRUEBAS §4.2).

Regla (fijada antes de anotar y sin mirar el contenido de los hechos, solo sus
posiciones): por ámbito, se ordenan sus fragmentos al azar con una semilla y se
toman prefijos de fragmento, cortados en un límite de párrafo, hasta que la
primera anotación tenga dentro al menos `minimo` elementos obligatorios de cada
categoría (entidades, relaciones, atributos, eventos y pares de cronología). Es
el mínimo de CRITERIOS §4.1 para que una tasa cuente en H1: el acuerdo entre
anotadores también es una tasa por ámbito y categoría. Si el ámbito no llega en
una categoría, entra todo su material (y la categoría queda señalada).

El resultado son ventanas `[inicio, fin)` en coordenadas del texto de referencia.
"""
from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass

CATS = ("entidades", "relaciones", "atributos", "eventos", "cronologia")


@dataclass(frozen=True)
class Ventana:
    vault_id: str
    documento_indice: int
    sha256: str
    inicio: int
    fin: int
    fragmento_completo: bool


def posiciones(doc: dict) -> dict[str, list[int]]:
    """Posición de cada elemento obligatorio: primera mención o inicio de su evidencia."""
    ev = {e["id"]: (e.get("evidencia") or {}).get("inicio") for e in doc["eventos"]}
    p: dict[str, list[int]] = {c: [] for c in CATS}
    for e in doc["entidades"]:
        if e["peso"] == "obligatorio" and e.get("menciones"):
            p["entidades"].append(min(m["inicio"] for m in e["menciones"]))
    for r in doc["relaciones"]:
        i = (r.get("evidencia") or {}).get("inicio")
        if r["peso"] == "obligatorio" and i is not None:
            p["atributos" if r.get("objeto") is None or r.get("valor") is not None else "relaciones"].append(i)
    for a in doc["atributos"]:
        i = (a.get("evidencia") or {}).get("inicio")
        if a["peso"] == "obligatorio" and i is not None:
            p["atributos"].append(i)
    for e in doc["eventos"]:
        i = (e.get("evidencia") or {}).get("inicio")
        if e["peso"] == "obligatorio" and i is not None:
            p["eventos"].append(i)
    for c in doc["cronologia"]:
        a, b = ev.get(c["antes"]), ev.get(c["despues"])
        if c["peso"] == "obligatorio" and a is not None and b is not None:
            p["cronologia"].append(max(a, b))
    return {k: sorted(v) for k, v in p.items()}


def _limite_parrafo(texto: str, pos: int, fin: int) -> int:
    i = texto.find("\n\n", pos, fin)
    return fin if i == -1 else i


def seleccionar(golds: list[dict], textos: dict[str, str], minimo: int = 15,
                semilla: int = 20261219) -> tuple[list[Ventana], dict]:
    """`textos`: sha256 -> texto de referencia. Devuelve (ventanas, resumen por ámbito)."""
    por_ambito: dict[str, list[tuple[str, int, dict]]] = {}
    for g in sorted(golds, key=lambda g: g["vault_id"]):
        for i, d in enumerate(g["documentos"]):
            if d["fragmento"].get("exhaustivo") is True:
                por_ambito.setdefault(g.get("ambito") or "?", []).append((g["vault_id"], i, d))
    ventanas: list[Ventana] = []
    resumen: dict = {}
    for ambito in sorted(por_ambito):
        frags = list(por_ambito[ambito])
        random.Random(f"{semilla}:{ambito}").shuffle(frags)
        total = Counter()
        for _, _, d in frags:
            for c, v in posiciones(d).items():
                total[c] += len(v)
        objetivo = {c: min(minimo, total[c]) for c in CATS}
        acum = Counter()
        for vid, i, d in frags:
            if all(acum[c] >= objetivo[c] for c in CATS):
                break
            pos = posiciones(d)
            ini, fin = d["fragmento"]["inicio"], d["fragmento"]["fin"]
            corte = fin
            # Menor prefijo que completa todas las categorías pendientes.
            necesarios = []
            for c in CATS:
                falta = objetivo[c] - acum[c]
                if falta > 0:
                    necesarios.append(pos[c][falta - 1] if len(pos[c]) >= falta else fin)
            if necesarios and max(necesarios) < fin:
                corte = _limite_parrafo(textos[d["sha256"]], max(necesarios) + 1, fin)
            for c in CATS:
                acum[c] += sum(1 for p in pos[c] if p < corte)
            ventanas.append(Ventana(vid, i, d["sha256"], ini, corte, corte == fin))
        resumen[ambito] = {"orden": [f"{v}#{i}" for v, i, _ in frags], "objetivo": objetivo,
                           "en_muestra": dict(acum), "total_ambito": dict(total),
                           "insuficiente": sorted(c for c in CATS if total[c] < minimo)}
    return ventanas, resumen
