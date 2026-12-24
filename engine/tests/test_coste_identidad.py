"""Coste de la identidad contado en operaciones, no en segundos (B02.4). Aquí y no en `test_herramientas.py`: ese
archivo lo excluye la calibración de mutaciones (comprueba las anclas), y con él la mutación de rendimiento
`RND_pares_de_grupos_todos_contra_todos` sobrevivía sin que ninguna prueba la vigilara (calibración de b0524464)."""
from __future__ import annotations

from pathlib import Path

HERR = Path(__file__).resolve().parents[1] / "herramientas"


def test_identidad_compara_cada_par_de_nombres_una_vez(monkeypatch):
    """Medida de 500 fragmentos (exponente ≈1,9): el recorrido de todos los pares de grupos con `variante_grafica`
    era cuadrático. Se cuentan llamadas, no segundos: con los mismos nombres, triplicar los fragmentos no cambia
    cuántas comparaciones de nombres hace la identidad."""
    monkeypatch.syspath_prepend(str(HERR))
    import medir_lote as M
    import s9k_engine.engine as E
    cuenta = {"n": 0}
    original = E.variante_grafica

    def contar(a, b):
        cuenta["n"] += 1
        return original(a, b)
    monkeypatch.setattr(E, "variante_grafica", contar)
    llamadas = []
    for n in (12, 36):                     # con 12 ya salen todas las personas y todos los lugares
        cuenta["n"] = 0
        assert M.medir(n, 3)["procesados"] == n
        llamadas.append(cuenta["n"])
    assert 0 < llamadas[1] <= llamadas[0], llamadas
