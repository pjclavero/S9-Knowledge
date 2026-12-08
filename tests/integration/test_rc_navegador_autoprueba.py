# -*- coding: utf-8 -*-
"""Testigo en CI del instrumento de la batería de navegador.

La batería `tests/rc_navegador/` NO corre en CI: mide una instalación real. Lo
que sí puede y debe comprobarse aquí es el INSTRUMENTO que convierte su
resultado en veredicto (`rc_paso.py`): que no dé PASS con un resultado rancio,
con una ejecución parcial, con un pytest que murió al configurarse, con un
estado de otra corrida o con un salto sin motivo declarado.

`rc_paso.py --autoprueba` ejercita eso con dobles locales, sin navegador, sin
red y sin instalación (sólo biblioteca estándar). Este test lo invoca: si el
instrumento vuelve a poder dar un verde falso, la CI se pone roja.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

RC_PASO = Path(__file__).resolve().parents[1] / "rc_navegador" / "rc_paso.py"


def _autoprueba() -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-I", str(RC_PASO), "--autoprueba"],
        capture_output=True, text=True, timeout=300,
    )


def test_el_instrumento_de_la_bateria_de_navegador_supera_su_autoprueba():
    resultado = _autoprueba()
    cola = (resultado.stdout + resultado.stderr)[-4000:]
    assert resultado.returncode == 0, (
        "AUTOPRUEBA_RC_NAVEGADOR: el instrumento rc_paso.py dio un veredicto indebido en algún caso "
        f"(rc {resultado.returncode}). Salida:\n{cola}"
    )


def test_la_autoprueba_ejecuta_sus_comprobaciones_y_no_sale_en_vacio():
    """Un rc 0 sin comprobaciones no probaría nada: se exige que las cuente y
    que cubra los cinco verdes falsos que motivaron el instrumento."""
    resultado = _autoprueba()
    salida = resultado.stdout
    resumen = [l for l in salida.splitlines() if l.startswith("AUTOPRUEBA rc_paso:")]
    assert len(resumen) == 1, f"AUTOPRUEBA_SIN_RESUMEN: la autoprueba no dejó su línea de resumen:\n{salida[-2000:]}"
    hechas, total = resumen[0].split(":", 1)[1].split()[0].split("/")
    assert int(total) >= 55 and hechas == total, (
        f"AUTOPRUEBA_INCOMPLETA: se esperaban al menos 55 comprobaciones, todas en verde, y hay {resumen[0]!r}"
    )
    for caso in ("B1: resultado rancio", "B2: 2 de 6 seleccionadas", "pytest rc 4",
                 "B3: estado de OTRA corrida", "salto sin prefijo",
                 # el contrato con el ejecutor: sólo 0, 1 o 75, también si el guion revienta
                 "N1: una excepción del propio guion se envuelve",
                 "N1: un salto no declarado es fallo del INSTRUMENTO",
                 "N1: en TODOS los casos de esta autoprueba el rc escrito es 0, 1 o 75",
                 # certificado que no verifica: FAIL sólo donde se mide
                 "N3: un certificado que no verifica es FAIL",
                 # HEAD de la batería sin lanzar git
                 "N4: el HEAD se lee del .git",
                 "N4: un resultado en verde con HEAD «desconocido»"):
        assert any(caso in l and l.strip().startswith("ok") for l in salida.splitlines()), (
            f"AUTOPRUEBA_CASO_AUSENTE: falta en verde el caso «{caso}»:\n{salida[-3000:]}"
        )
