"""Las herramientas de engine/herramientas funcionan con datos sintéticos (una prueba barata de cada una)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

HERR = Path(__file__).resolve().parents[1] / "herramientas"


def test_simular_llamadas_con_tiempos_fijos(capsys, monkeypatch):
    monkeypatch.syspath_prepend(str(HERR))
    monkeypatch.setitem(sys.modules, "stanza", sys.modules.get("stanza"))     # main() prohíbe Stanza: se restaura
    import simular_llamadas as S
    assert S.main(["--fragmentos", "3", "--caracteres", "120", "--max-segundos", "20000", "--extraccion-s", "10",
                   "--verificacion-s", "5"]) == 0
    r = json.loads(capsys.readouterr().out)["resultados"][0]
    assert r["rc"] == 0 and r["procesados"] == [3] and r["pendientes"] == [0] and r["llamadas_extraccion"] == 3


def test_calibrar_mutaciones_reparte_y_las_anclas_son_unicas(capsys):
    """Cada mutación ancla en un único sitio del código actual y el reparto en partes no pierde ninguna."""
    todas = json.loads((HERR / "mutaciones.json").read_text(encoding="utf-8"))
    raiz = HERR.parents[1]
    assert all((raiz / f).read_text(encoding="utf-8").count(a) == 1 for f, a, _ in todas.values())
    sys.path.insert(0, str(HERR))
    try:
        import calibrar_mutaciones as C
    finally:
        sys.path.remove(str(HERR))
    assert C.main(["--solo", "--parte", "1/1"]) == 0          # ninguna seleccionada: nada que correr
    with pytest.raises(SystemExit):
        C.main(["--parte", "3/2"])
