import pytest

from s9k_web import contrasenas


@pytest.fixture(autouse=True)
def coste_bajo(request, monkeypatch):
    """scrypt barato en las pruebas; `test_contrasenas_con_scrypt` comprueba el coste real."""
    if "coste_real" not in request.keywords:
        monkeypatch.setattr(contrasenas, "COSTE", (4, 8, 1))
