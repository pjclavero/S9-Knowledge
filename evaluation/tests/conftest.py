"""Control del OCR real en `pytest evaluation`, igual que `integration/tests/conftest.py` (misma variable).

- `ocr_real`: Tesseract y pdftoppm de verdad. Solo con `S9K_PRUEBAS_OCR_REAL=1`; si la variable está y faltan
  las herramientas, la prueba FALLA (no se omite en silencio).
- Sin la marca, `tesseract` y `pdftoppm` del PATH son sustitutos que fallan al instante (código 97), también en
  los procesos hijos: el OCR real no puede ejecutarse sin querer.
"""
from __future__ import annotations

import os
import shutil

import pytest

VARIABLE_OCR_REAL = "S9K_PRUEBAS_OCR_REAL"
_HERRAMIENTAS_OCR = ("tesseract", "pdftoppm")


def pytest_configure(config):
    config.addinivalue_line("markers", f"ocr_real: usa Tesseract y pdftoppm reales (solo con {VARIABLE_OCR_REAL}=1)")


def pytest_collection_modifyitems(config, items):
    for item in items:
        if item.get_closest_marker("ocr_real") and os.environ.get(VARIABLE_OCR_REAL) != "1":
            item.add_marker(pytest.mark.skip(reason=f"ocr_real desactivado por defecto: define {VARIABLE_OCR_REAL}=1"))


@pytest.fixture(scope="session")
def _sustitutos_ocr(tmp_path_factory):
    d = tmp_path_factory.mktemp("sin-ocr-real")
    for nombre in _HERRAMIENTAS_OCR:
        f = d / nombre
        f.write_text(f"#!/bin/sh\necho 'OCR real desactivado en las pruebas: marca ocr_real y {VARIABLE_OCR_REAL}=1' >&2\n"
                     "exit 97\n")
        f.chmod(0o755)
    return d


@pytest.fixture(autouse=True)
def _sin_ocr_real(request, monkeypatch, _sustitutos_ocr):
    if request.node.get_closest_marker("ocr_real"):
        faltan = [h for h in _HERRAMIENTAS_OCR if not shutil.which(h)]
        if faltan:
            pytest.fail(f"{VARIABLE_OCR_REAL}=1 pero faltan {faltan}: instala tesseract-ocr y poppler-utils")
    else:
        monkeypatch.setenv("PATH", f"{_sustitutos_ocr}{os.pathsep}{os.environ.get('PATH', '')}")
