# -*- coding: utf-8 -*-
"""M-1 / N-4: el worker REVALIDA el juego del trabajo antes de ingerir.

Entre que el panel encola una ingesta y el worker la recoge, el perfil puede
pasar a declarar otro juego, la carpeta puede dejar de ser de juego, u otra
carpeta de la bóveda puede declarar el mismo (N-4, `docs/v3/66`). Se revalida
SIEMPRE, también sin `S9K_VAULT_ROOT` en el entorno del worker (un despliegue
estándar no la tiene): la raíz se deriva de las rutas del trabajo. El handler real (`jobs/handlers/ingest_v3.py`) lo
comprueba con la MISMA regla que el visor (`viewer/app/boveda_juegos.py`,
cargada por ruta) y falla cerrado con `JUEGO_NO_DISPONIBLE`, sin llamar al
núcleo ni abrir el grafo.

El núcleo y la conexión se sustituyen por espías: lo que se mide es la
decisión del handler, no la ingesta.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

WS = "m1-worker-leyenda"
NOTA = "La corte de la Grulla recibe hoy a los embajadores del norte.\n"


class _Cerrable:
    def close(self):
        return None


@pytest.fixture
def handler(monkeypatch):
    from jobs.handlers import ingest_v3

    llamadas: list = []
    monkeypatch.setattr(ingest_v3, "run_ingest",
                        lambda path, **kw: llamadas.append(kw) or {
                            "totals": {}, "run": {}, "cola_de_revision": None})
    monkeypatch.setattr(ingest_v3, "_driver_de_observacion", lambda: _Cerrable())
    monkeypatch.setattr(ingest_v3, "_exigir_almacen_de_decisiones", lambda: None)
    monkeypatch.delenv("S9K_VAULT_ROOT", raising=False)
    return ingest_v3, llamadas


def _juego(raiz: Path, carpeta: str, ws: str) -> Path:
    base = raiz / carpeta
    nota = base / "compartido" / "lore" / "corte.md"
    nota.parent.mkdir(parents=True, exist_ok=True)
    nota.write_text(NOTA, encoding="utf-8")
    (base / "perfil-operador.json").write_text(json.dumps({"workspace": ws}),
                                               encoding="utf-8")
    return base


def _payload(base: Path, ws: str = WS) -> dict:
    return {
        "source_path": str(base / "compartido" / "lore" / "corte.md"),
        "profile_path": str(base / "perfil-operador.json"),
        "workspace": ws,
    }


def _error(mod, payload):
    try:
        mod.handle_ingest_v3(payload, job_id="job-m1")
    except mod.IngestV3Error as exc:
        return exc
    return None


def _ingiere(mod, llamadas, payload) -> bool:
    """¿Llegó el trabajo al núcleo? Y si no, ¿con `JUEGO_NO_DISPONIBLE`?"""
    antes = len(llamadas)
    exc = _error(mod, payload)
    if exc is None:
        assert len(llamadas) == antes + 1, "sin error y sin llegar al nucleo"
        return True
    assert str(exc).startswith("JUEGO_NO_DISPONIBLE"), (
        f"el worker rechazo el trabajo por otra causa: {exc}")
    assert len(llamadas) == antes, "rechazado, pero el nucleo se llamo igual"
    return False


# ---------------------------------------------------------------------------
# Lo que el worker INGIERE, con los mismos casos que el visor
# (`viewer/tests/test_m1_n4_regla_unica.py`) y SIN `S9K_VAULT_ROOT` en su
# entorno, que es como corre en un despliegue estándar.
# ---------------------------------------------------------------------------

def test_sin_variable_el_control_positivo_se_ingiere(handler, tmp_path):
    mod, llamadas = handler
    raiz = tmp_path / "bovedas"
    base = _juego(raiz, "leyenda", WS)
    _juego(raiz, "trudvang", "otro-juego")
    assert "S9K_VAULT_ROOT" not in os.environ
    assert _ingiere(mod, llamadas, _payload(base)), "el control positivo no llego al nucleo"


def test_sin_variable_un_juego_repetido_no_se_ingiere(handler, tmp_path):
    """N-4: otra carpeta pasó a declarar el mismo juego después de encolar."""
    mod, llamadas = handler
    raiz = tmp_path / "bovedas"
    base = _juego(raiz, "leyenda", WS)
    _juego(raiz, "leyenda-copia", WS)
    assert not _ingiere(mod, llamadas, _payload(base)), (
        "el worker ingirio un juego que dos carpetas declaran a la vez (sin "
        "S9K_VAULT_ROOT en su entorno)")
    assert "JUEGO_NO_DISPONIBLE" in mod.PERMANENTES


@pytest.mark.parametrize("carpeta", ["_copia", ".copia"])
def test_sin_variable_lo_de_una_carpeta_que_no_es_de_juego_no_se_ingiere(
        handler, tmp_path, carpeta):
    mod, llamadas = handler
    raiz = tmp_path / "bovedas"
    _juego(raiz, "leyenda", WS)
    copia = _juego(raiz, carpeta, WS)
    assert not _ingiere(mod, llamadas, _payload(copia)), (
        f"el worker ingirio material de «{carpeta}», que no es una carpeta de juego")


@pytest.mark.parametrize("carpeta", ["_plantilla", ".oculta"])
def test_las_carpetas_que_no_son_de_juego_no_repiten_el_juego(handler, tmp_path, carpeta):
    mod, llamadas = handler
    raiz = tmp_path / "bovedas"
    base = _juego(raiz, "leyenda", WS)
    _juego(raiz, carpeta, WS)
    assert _ingiere(mod, llamadas, _payload(base)), (
        f"un perfil en «{carpeta}» cuenta como repeticion del juego")


def test_sin_variable_un_enlace_simbolico_no_se_ingiere(handler, tmp_path):
    mod, llamadas = handler
    raiz = tmp_path / "bovedas"
    base = _juego(raiz, "leyenda", WS)
    enlace = raiz / "leyenda-enlace"
    os.symlink(base, enlace, target_is_directory=True)
    assert not _ingiere(mod, llamadas, _payload(enlace)), (
        "el worker ingirio a traves de un enlace simbolico")
    assert _ingiere(mod, llamadas, _payload(base)), (
        "el enlace a la carpeta cuenta como repeticion del juego")


def test_un_perfil_que_ya_declara_otro_juego_no_se_ingiere(handler, tmp_path):
    mod, llamadas = handler
    base = _juego(tmp_path / "bovedas", "leyenda", "otro-juego")
    assert not _ingiere(mod, llamadas, _payload(base)), (
        "el worker ingirio un trabajo cuyo perfil ya declara otro juego")


def test_si_no_se_puede_decidir_falla_cerrado(handler, tmp_path):
    """La fuente no cuelga de la carpeta del perfil: no hay raíz que derivar."""
    mod, llamadas = handler
    base = _juego(tmp_path / "bovedas", "leyenda", WS)
    fuera = tmp_path / "en-otro-sitio" / "nota.md"
    fuera.parent.mkdir()
    fuera.write_text(NOTA, encoding="utf-8")
    payload = dict(_payload(base), source_path=str(fuera))
    assert not _ingiere(mod, llamadas, payload), (
        "sin poder decidir el juego, el worker ingirio igual")


def test_la_boveda_plana_sigue_igual(handler, tmp_path):
    """Un solo directorio de fuentes con su perfil al lado (`S9K_INGEST_SOURCES_DIR`)."""
    mod, llamadas = handler
    plano = tmp_path / "fuentes"
    plano.mkdir()
    (plano / "perfil-operador.json").write_text(json.dumps({"workspace": WS}),
                                                encoding="utf-8")
    (plano / "nota.md").write_text(NOTA, encoding="utf-8")
    payload = {"source_path": str(plano / "nota.md"),
               "profile_path": str(plano / "perfil-operador.json"), "workspace": WS}
    assert _ingiere(mod, llamadas, payload)


def test_con_la_variable_declarada_decide_lo_mismo(handler, tmp_path, monkeypatch):
    mod, llamadas = handler
    raiz = tmp_path / "bovedas"
    base = _juego(raiz, "leyenda", WS)
    monkeypatch.setenv("S9K_VAULT_ROOT", str(raiz))
    assert _ingiere(mod, llamadas, _payload(base))
    _juego(raiz, "leyenda-copia", WS)
    assert not _ingiere(mod, llamadas, _payload(base))
