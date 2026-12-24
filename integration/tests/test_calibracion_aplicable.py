"""El calibrador de mutaciones sigue al código: ninguna garantía deja de poder comprobarse en silencio. No ejecuta ninguna."""
from __future__ import annotations

import importlib.util
from pathlib import Path

_RUTA = Path(__file__).resolve().parents[1] / "herramientas" / "calibrar_mutaciones.py"
_spec = importlib.util.spec_from_file_location("calibrar_mutaciones", _RUTA)
calibrador = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(calibrador)


def test_cada_mutacion_se_puede_aplicar():
    assert calibrador.no_aplicables(calibrador.MUTACIONES) == []
    ids = [m[0] for m in calibrador.MUTACIONES]
    assert len(ids) == len(set(ids))


def test_una_mutacion_que_ya_no_se_puede_aplicar_se_dice():
    ident, garantia, fichero, texto, mutado, prueba = next(m for m in calibrador.MUTACIONES if m[0] == "DO13")
    for mala, dice in (((fichero, "TEXTO QUE NO ESTÁ", mutado, prueba), "aparece 0 veces"),
                       ((fichero, texto, "            if (:", prueba), "no compila"),
                       ((fichero, texto, mutado, "tests/test_lector_bovedas.py::test_que_no_existe"), "no existe la prueba")):
        (aviso,) = calibrador.no_aplicables([(ident, garantia, *mala)])
        assert dice in aviso
