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


def _calibrador():
    sys.path.insert(0, str(HERR))
    try:
        import calibrar_mutaciones as C
    finally:
        sys.path.remove(str(HERR))
    return C


def test_las_anclas_de_las_mutaciones_son_unicas_y_el_reparto_valida():
    """Cada mutación ancla en un único sitio del código actual (el fichero no se desfasa). El calibrador excluye
    ESTA prueba: con cualquier mutación se pondría en rojo sin demostrar nada."""
    todas = json.loads((HERR / "mutaciones.json").read_text(encoding="utf-8"))
    raiz = HERR.parents[1]
    assert all((raiz / f).read_text(encoding="utf-8").count(a) == 1 for f, a, _ in todas.values())
    C = _calibrador()
    assert "engine/tests/test_herramientas.py" in C.IGNORADAS
    with pytest.raises(SystemExit):
        C.main(["--parte", "3/2"])


def test_el_calibrador_distingue_detectada_superviviente_y_base_roja(tmp_path, capsys):
    """Suite mínima en un directorio temporal: un mutante vigilado sale ROJO, uno que nadie vigila SOBREVIVE (la
    orden sale con 1 y lo lista), el código queda restaurado y, con la base en rojo, no se calibra nada."""
    (tmp_path / "modulo.py").write_text("def vigilada():\n    return 1\n\n\ndef sin_vigilar():\n    return 3\n")
    (tmp_path / "test_modulo.py").write_text("import modulo\n\n\ndef test_vigilada():\n"
                                             "    assert modulo.vigilada() == 1\n")
    original = (tmp_path / "modulo.py").read_text()
    muts = tmp_path / "m.json"
    muts.write_text(json.dumps({"vigilada": ["modulo.py", "    return 1\n", "    return 2\n"],
                                "sin_vigilar": ["modulo.py", "    return 3\n", "    return 4\n"]}))
    C = _calibrador()
    base = ["--raiz", str(tmp_path), "--mutaciones", str(muts), "--pruebas", ".", "--ignorar"]
    assert C.main(base) == 1
    salida = capsys.readouterr().out
    assert "vigilada: ROJO rc=1" in salida and "sin_vigilar: SOBREVIVE rc=0" in salida
    assert "sobreviven=['sin_vigilar']" in salida and (tmp_path / "modulo.py").read_text() == original
    assert C.main(base + ["--solo", "vigilada"]) == 0
    (tmp_path / "test_modulo.py").write_text("def test_roja():\n    assert False\n")
    assert C.main(base) == 1 and "BASE_NO_VERDE" in capsys.readouterr().out
    assert (tmp_path / "modulo.py").read_text() == original


def test_huella_lote_da_una_huella_por_escenario(capsys, monkeypatch):
    """La huella de los lotes de un solo nivel no depende del nivel (lo que compara con la versión anterior)."""
    monkeypatch.syspath_prepend(str(HERR))
    import huella_lote as H
    assert H.main([]) == 0
    r = json.loads(capsys.readouterr().out)
    assert set(r) == {"general", "secreto", "sin_clasificar", "sin_clasificar_con_publicada_general",
                      "siete_o_mas_del_mismo_nombre"}
    assert r["general"] == r["secreto"] == r["sin_clasificar"], r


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
