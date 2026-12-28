"""Cuánto de un libro sigue igual, fragmento a fragmento, cuando cambia un párrafo (no forma parte de la suite; sin Neo4j).

    python integration/herramientas/medir_fragmentos.py [--citas 1000,5000,10000] [--veces 10] [--salida informe.json] [--tabla informe.md]

Un fragmento junta párrafos seguidos hasta un máximo: quitar o añadir uno mueve el corte, y con él puede mover los siguientes. Aquí se
corta un libro inventado, se cambia y se corta otra vez con lo mismo que usa el worker, y se cuenta cuántos fragmentos de la versión nueva
tienen EXACTAMENTE el texto de uno de la anterior. Un párrafo por cita, de unos 400 caracteres: diez citas por fragmento, como en
`medir_escritor.py`. Formas:

- markdown: títulos, listas y tablas, con una línea en blanco entre bloques;
- texto: lo mismo sin marcas, también con líneas en blanco;
- texto seguido: un párrafo por línea y ninguna en blanco, que para el fragmentador es un solo párrafo larguísimo.

De cada cambio se prueban varios sitios próximos (`--veces`), porque dónde vuelven a coincidir los cortes depende de lo que mida cada
párrafo: se da la mediana y el peor. `tocados`: fragmentos de la versión anterior en los que cae el cambio, los que habría que rehacer aunque
no se moviera ningún corte. `rehechos`: los de la nueva que no estaban. La diferencia es lo que cuesta que se muevan.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
from bisect import bisect_right
from collections import Counter
from pathlib import Path
from typing import NamedTuple

RAIZ = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(RAIZ / "integration"), str(RAIZ / "contracts")]

from s9k_integracion.documentos import leer_texto  # noqa: E402
from s9k_integracion.fragmentacion import cortes_de_modalidad, tramos_de_fragmento  # noqa: E402

MAXIMO = 4000                                                # el del worker
FORMAS = {"markdown": ("libro.md", "\n\n"), "texto": ("libro.txt", "\n\n"), "texto seguido": ("libro.txt", "\n")}
OPERACIONES = ("insertar", "borrar", "cambiar")
SITIOS = ("principio", "medio", "final")
REPARTIDOS = {"1 % cambiado": ("cambiar",), "1 % de todo": OPERACIONES}
LUGARES = "el puerto|la ermita|el molino viejo|la plaza|el faro|la bodega|el puente|la cantera".split("|")
COSAS = "una llave|un farol|una carta|un mapa|una red|un anillo|una vela|un cuaderno".split("|")
RELLENO = ("Nadie dijo nada más aquella noche.", "Al amanecer seguía lloviendo sobre los tejados y las barcas.",
           "Hubo quien lo contó de otra manera, pero con menos detalle y bastante después.", "La puerta estaba abierta.",
           "El camino hasta allí es largo, y en invierno casi nadie se atreve a recorrerlo sin compañía.")


class Bloque(NamedTuple):
    texto: str
    prosa: bool                                              # solo se cambian los párrafos; ni títulos ni tablas


def parrafo(azar: random.Random, i: int | str) -> str:
    dicho = f"Personaje {azar.randrange(200)} esconde {azar.choice(COSAS)} con la marca {i} en {azar.choice(LUGARES)}."
    return " ".join([dicho, *(azar.choice(RELLENO) for _ in range(azar.randint(1, 11)))])


def libro(citas: int, forma: str) -> list[Bloque]:
    azar, md, res = random.Random(citas), forma == "markdown", []
    for i in range(citas):
        if i % 25 == 0:
            res.append(Bloque(f"## Capítulo {i // 25 + 1}" if md else f"CAPÍTULO {i // 25 + 1}", False))
        if md and i % 60 == 30:
            filas = [f"| {azar.choice(COSAS)} | {azar.choice(LUGARES)} | {i}-{n} |" for n in range(azar.randint(4, 30))]
            res.append(Bloque("\n".join(["| Cosa | Lugar | Marca |", "|---|---|---|", *filas]), False))
        res.append(Bloque(("- " if md and i % 10 == 7 else "") + parrafo(azar, i), True))
    return res


def cortar(bloques: list[Bloque], forma: str) -> tuple[list[str], list[tuple[int, int]]]:
    """El texto de cada fragmento, y dónde empieza y acaba."""
    nombre, separa = FORMAS[forma]
    texto = separa.join(b.texto for b in bloques)
    doc = leer_texto(texto.encode("utf-8"), nombre=nombre)
    if doc.texto != texto:
        raise RuntimeError("la lectura cambia el texto del libro inventado: las posiciones no valdrían")
    tramos = tramos_de_fragmento(doc.texto, MAXIMO, cortes_de_modalidad(doc))
    return [texto[a:b] for a, b in tramos], tramos


def cambiado(bloques: list[Bloque], cambios: dict[int, str], azar: random.Random) -> list[Bloque]:
    """`cambios`: número de bloque -> qué se le hace. Insertar es poner uno nuevo delante."""
    res = []
    for i, b in enumerate(bloques):
        que = cambios.get(i)
        if que == "insertar":
            res.append(Bloque(parrafo(azar, f"nueva {i}"), True))
        if que == "cambiar":
            b = Bloque(b.texto.replace(" con la marca ", " y un reloj de arena con la marca ", 1), True)
        if que != "borrar":
            res.append(b)
    return res


class Medida:
    """Un libro ya cortado, para compararlo con lo que quede de él."""

    def __init__(self, citas: int, forma: str) -> None:
        self.forma, self.bloques = forma, libro(citas, forma)
        self.textos, tramos = cortar(self.bloques, forma)
        self.empiezan = [a for a, _ in tramos]
        self.prosa = [i for i, b in enumerate(self.bloques) if b.prosa]
        self.posicion, donde = [], 0
        for b in self.bloques:
            self.posicion.append(donde)
            donde += len(b.texto) + len(FORMAS[forma][1])

    def con(self, cambios: dict[int, str], azar: random.Random) -> dict[str, int]:
        nuevos, _ = cortar(cambiado(self.bloques, cambios, azar), self.forma)
        iguales = sum((Counter(nuevos) & Counter(self.textos)).values())
        return {"fragmentos": len(nuevos), "rehechos": len(nuevos) - iguales,
                "tocados": len({bisect_right(self.empiezan, self.posicion[i]) - 1 for i in cambios})}

    def sitios(self, sitio: str, veces: int) -> list[int]:
        """Párrafos seguidos: los primeros, los del centro o los últimos."""
        n = len(self.prosa)
        desde = {"principio": 0, "medio": max(0, (n - veces) // 2), "final": max(0, n - veces)}[sitio]
        return self.prosa[desde:desde + veces]


def resumen(citas: int, forma: str, cambio: str, medidas: list[dict[str, int]]) -> dict:
    conserva = [100 * (1 - m["rehechos"] / m["fragmentos"]) for m in medidas]
    return {"citas": citas, "forma": forma, "cambio": cambio, "medidas": len(medidas),
            "fragmentos": round(statistics.median(m["fragmentos"] for m in medidas)),
            "tocados": statistics.median(m["tocados"] for m in medidas),
            "rehechos": statistics.median(m["rehechos"] for m in medidas), "rehechos_peor": max(m["rehechos"] for m in medidas),
            "conserva_pct": round(statistics.median(conserva), 1), "conserva_peor_pct": round(min(conserva), 1)}


def medir(citas: int, forma: str, veces: int) -> list[dict]:
    m, azar, res = Medida(citas, forma), random.Random(f"{citas} {forma}"), []
    for que in OPERACIONES:
        for sitio in SITIOS:
            res.append(resumen(citas, forma, f"{que}, {sitio}", [m.con({i: que}, azar) for i in m.sitios(sitio, veces)]))
    for nombre, ques in REPARTIDOS.items():
        tandas = [{i: azar.choice(ques) for i in azar.sample(m.prosa, max(1, citas // 100))} for _ in range(veces)]
        res.append(resumen(citas, forma, nombre, [m.con(t, azar) for t in tandas]))
    return res


def tabla(filas: list[dict]) -> str:
    def n(x: float) -> str:
        return f"{x:g}".replace(".", ",")
    lineas = ["### Fragmentos que conservan su texto exacto", "",
              "Mediana de varios sitios próximos y, entre paréntesis, el peor. «Tocados»: los que habría que rehacer aunque no se moviera "
              "ningún corte.", "",
              "| Citas | Forma | Cambio | Fragmentos | Tocados | Rehechos | Conserva |", "|---:|---|---|---:|---:|---:|---:|"]
    lineas += [f"| {f['citas']} | {f['forma']} | {f['cambio']} | {f['fragmentos']} | {n(f['tocados'])} | {n(f['rehechos'])} "
               f"({f['rehechos_peor']}) | {n(f['conserva_pct'])} % ({n(f['conserva_peor_pct'])} %) |" for f in filas]
    return "\n".join(lineas) + "\n"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--citas", default="1000,5000,10000")
    p.add_argument("--veces", type=int, default=10)
    p.add_argument("--salida", type=Path)
    p.add_argument("--tabla", type=Path)
    a = p.parse_args(argv)
    tamanos = [int(x) for x in a.citas.split(",")]
    if a.veces < 1 or min(tamanos) < 1:
        p.error("--citas y --veces han de ser positivos")
    filas = [f for citas in tamanos for forma in FORMAS for f in medir(citas, forma, a.veces)]
    if a.salida:
        a.salida.write_text(json.dumps(filas, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.tabla:
        a.tabla.write_text(tabla(filas), encoding="utf-8")
    print(tabla(filas))
    return 0


if __name__ == "__main__":
    sys.exit(main())
