# -*- coding: utf-8 -*-
"""M-1 / N-4: no se sella ni se aplica en un juego que ya no es del despliegue.

Por la UI entera del panel de operaciones (ingesta -> aprobar -> sellar), con
el arnés del apply reusado TAL CUAL. Después de aprobar, la bóveda pasa a tener
DOS carpetas que declaran el juego de la corrida (N-4, `docs/v3/66`): ese juego
deja de ser del despliegue, y sellar (o aplicar) responde `JUEGO_NO_DISPONIBLE`
sin dejar ningún plan. El control positivo es la misma corrida con una sola
carpeta: sella como siempre.
"""
from __future__ import annotations

import json

import pytest

# El arnés, por NOMBRE (ver `test_panel_causa_del_plan_superseded.py`: un
# `import *` arrastraría y re-ejecutaría sus casos).
from test_panel_apply_desde_la_ui import (  # noqa: F401
    _aplicar,
    _aprobar_una,
    _aviso_de,
    _filas_de_plan,
    _sellado_del_arnes,
    _sellar,
)
from test_panel_apply_desde_la_ui import (  # noqa: F401,E402
    _entorno_limpio,
    _grafo_de_mentira,
    _salud_aislada,
    almacenes,
    auth_on,
    cola,
    operador,
    paneles_on,
    real_app,
)

WS_DE_LA_CORRIDA = "ws-cofradia"


def _boveda(tmp_path, carpetas):
    from app.config import get_settings

    raiz = tmp_path / "bovedas-m1"
    for carpeta in carpetas:
        (raiz / carpeta).mkdir(parents=True)
        (raiz / carpeta / "perfil-operador.json").write_text(
            json.dumps({"workspace": WS_DE_LA_CORRIDA}), encoding="utf-8")
    get_settings.cache_clear()
    return raiz


def test_sellar_y_aplicar_un_juego_repetido_no_hace_nada(
    real_app, paneles_on, operador, cola, almacenes, monkeypatch, tmp_path
):
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    raiz = _boveda(tmp_path, ("cofradia", "cofradia-copia"))
    monkeypatch.setenv("S9K_VAULT_ROOT", str(raiz))
    monkeypatch.setenv("S9K_VAULT_REQUIRE_MOUNT", "0")

    assert _aviso_de(_sellar(operador, job_id)) == "JUEGO_NO_DISPONIBLE", (
        "se sello un plan de un juego que dos carpetas declaran a la vez")
    assert _filas_de_plan(almacenes["base"]) == [], (
        "se sello un plan de un juego que dos carpetas declaran a la vez")
    assert _aviso_de(_aplicar(operador, job_id)) == "JUEGO_NO_DISPONIBLE"


def test_control_con_una_sola_carpeta_se_sella_como_siempre(
    real_app, paneles_on, operador, cola, almacenes, monkeypatch, tmp_path
):
    job_id, _ = _aprobar_una(operador, cola, almacenes, monkeypatch)
    raiz = _boveda(tmp_path, ("cofradia",))
    monkeypatch.setenv("S9K_VAULT_ROOT", str(raiz))
    monkeypatch.setenv("S9K_VAULT_REQUIRE_MOUNT", "0")
    assert _aviso_de(_sellar(operador, job_id)) == _sellado_del_arnes(job_id)
