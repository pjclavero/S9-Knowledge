"""El OCR real y los modelos reales están desactivados por defecto en las pruebas (conftest)."""
from __future__ import annotations

import subprocess
import sys

from s9k_integracion.ocr import MotorOcr


def test_sin_marca_no_hay_tesseract_ni_motor_real():
    assert MotorOcr.si_disponible() is None                       # `ocr="auto"` queda sin OCR, no usa el real
    hijo = subprocess.run(["tesseract", "--version"], capture_output=True, text=True)
    assert hijo.returncode == 97 and "OCR real desactivado" in hijo.stderr
    hijo = subprocess.run([sys.executable, "-c", "import shutil, subprocess; "
                           "print(subprocess.run([shutil.which('pdftoppm'), '-v']).returncode)"],
                          capture_output=True, text=True)
    assert hijo.stdout.strip() == "97"                            # también en un proceso hijo
    # Ni Stanza ni el motor de A se pueden importar (se comprueba sin intentarlo: importar Stanza ya carga torch).
    assert sys.modules["stanza"] is None and sys.modules["s9k_engine"] is None
