"""`herramientas/medir_escritor.py` mide de verdad (Neo4j real, dos libros muy pequeños) y dice lo que no acaba."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from escritor_almacen_neo4j import abrir_puerto

GUION = Path(__file__).resolve().parents[1] / "herramientas" / "medir_escritor.py"


def ejecutar(tmp_path, *opciones):
    abrir_puerto()                                           # sin servidor: se omite, o falla donde es obligatorio
    informe, tabla = tmp_path / "informe.json", tmp_path / "informe.md"
    r = subprocess.run([sys.executable, str(GUION), "--salida", str(informe), "--tabla", str(tabla), *opciones],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(informe.read_text()), tabla.read_text()


def test_mide_cada_paso_y_su_crecimiento(tmp_path):
    inf, tabla = ejecutar(tmp_path, "--citas", "20,60", "--citas-por-fragmento", "5")
    assert [(t["citas"], t["estado"], len(t["pasos"])) for t in inf["tamanos"]] == [(20, "completo", 9), (60, "completo", 9)]
    for t in inf["tamanos"]:
        p = t["pasos"]
        assert p["publicar"]["lotes"] == t["citas"] / 5 and p["publicar"]["escritos"] > t["citas"]
        assert p["reingesta_igual"]["escritos"] < p["publicar"]["escritos"] and p["reingesta_igual"]["leidos"] > 0
        assert all(p[x]["escritos"] > 0 for x in ("reingesta_1", "ocultar_fragmento", "deshacer_documento"))
        assert p["candidatas"]["escritos"] == 0 and p["candidatas"]["memoria_mib"] > 0
    assert .5 < inf["exponentes"]["publicar"]["escritos"]["todos"] < 1.5 and "no terminó" not in tabla


def test_lo_que_no_cabe_en_el_tope_se_dice_y_no_se_espera(tmp_path):
    inf, tabla = ejecutar(tmp_path, "--citas", "5000", "--tope", "4")
    (t,) = inf["tamanos"]
    assert t["estado"] == "sin_acabar" and "deshacer_documento" not in t["pasos"] and t["en_curso"]["paso"]
    assert "5000 citas: no terminó" in tabla
