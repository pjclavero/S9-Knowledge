"""Guarda de recursos previa a la inferencia."""
import sys

import pytest

from s9k_integracion import recursos_ia as r

VERDE = f"{sys.executable} -c 'raise SystemExit(0)'"
ROJO = f"{sys.executable} -c 'raise SystemExit(1)'"
LENTA = f"{sys.executable} -c 'import time; time.sleep(5)'"


def test_sin_guarda_recorta_el_keep_alive_largo_y_respeta_el_corto():
    assert r.preparar("30m", orden="") == ("5m", "sin_guarda")
    assert r.preparar("2m", orden="") == ("2m", "sin_guarda")


def test_guarda_en_verde_concede_lo_pedido():
    assert r.preparar("30m", orden=VERDE) == ("30m", "guarda_en_verde")


@pytest.mark.parametrize("orden", [ROJO, "/no/existe/guarda", "'sin cerrar"])
def test_guarda_en_rojo_o_ilegible_no_deja_inferir(orden):
    with pytest.raises(r.RecursosInsuficientes):
        r.preparar("30m", orden=orden)


def test_guarda_que_no_responde_a_tiempo_no_deja_inferir():
    with pytest.raises(r.RecursosInsuficientes):
        r.preparar("30m", orden=LENTA, plazo_s=0.2)


def test_lee_la_orden_del_entorno(monkeypatch):
    monkeypatch.setenv(r.VARIABLE, ROJO)
    with pytest.raises(r.RecursosInsuficientes):
        r.preparar("30m")
