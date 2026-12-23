"""pdftotext (poppler-utils) es dependencia de instalación: sin él, error claro, nunca el texto de pypdf."""
from __future__ import annotations

import pytest

from s9k_integracion import comprobacion
from s9k_integracion.documentos import leer_pdf
from s9k_integracion.errores import DependenciaSistemaAusente

from test_ocr import NATIVO, _pdf


def test_sin_pdftotext_no_se_lee_ningun_pdf(tmp_path, monkeypatch):
    pdf = _pdf([{"texto": NATIVO}])
    assert "Burgos" in leer_pdf(pdf, nombre="a.pdf", ocr=None).texto        # con pdftotext instalado
    monkeypatch.setenv("PATH", str(tmp_path))                              # sin pdftotext en el PATH
    with pytest.raises(DependenciaSistemaAusente, match="falta pdftotext .paquete poppler-utils"):
        leer_pdf(pdf, nombre="a.pdf", ocr=None)
    a = tmp_path / "a.txt"
    a.write_text("Ana vive en Roma.", encoding="utf-8")
    with pytest.raises(DependenciaSistemaAusente):                         # también al arrancar la comprobación
        comprobacion._main(["--boveda", "boveda-a", "--documento", f"docs/a.txt={a}", "--simulado",
                            "--resultados", str(tmp_path / "r")])
    assert not (tmp_path / "r").exists()
