"""Pruebas con recursos reales de Stanza (`-m modelos`).

Sin `S9K_STANZA_DIR` se omiten en una ejecución normal (CI), pero si se piden
expresamente con `-m modelos` y falta la variable, la prueba FALLA: una
comprobación pedida no puede darse por hecha en silencio (ronda 6).
"""
from __future__ import annotations

import os

import pytest


def _pedidas_expresamente(config) -> bool:
    expr = (config.option.markexpr or "").replace(" ", "")
    return "modelos" in expr and "notmodelos" not in expr


def pytest_runtest_setup(item):
    if item.get_closest_marker("modelos") is None or os.environ.get("S9K_STANZA_DIR"):
        return
    if _pedidas_expresamente(item.config):
        pytest.fail("se pidió -m modelos pero falta S9K_STANZA_DIR: la prueba con Stanza real no se ha ejecutado",
                    pytrace=False)
    pytest.skip("requiere los recursos reales de Stanza (S9K_STANZA_DIR)")
