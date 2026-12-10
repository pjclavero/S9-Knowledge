# -*- coding: utf-8 -*-
"""M-1 / N-4: el worker REVALIDA el juego del trabajo antes de ingerir.

Entre que el panel encola una ingesta y el worker la recoge, el perfil puede
pasar a declarar otro juego, u otra carpeta de la bóveda puede declarar el
mismo (N-4, `docs/v3/66`). El handler real (`jobs/handlers/ingest_v3.py`) lo
comprueba con la MISMA regla que el visor (`viewer/app/boveda_juegos.py`,
cargada por ruta) y falla cerrado con `JUEGO_NO_DISPONIBLE`, sin llamar al
núcleo ni abrir el grafo.

El núcleo y la conexión se sustituyen por espías: lo que se mide es la
decisión del handler, no la ingesta.
"""
from __future__ import annotations

import json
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


def test_control_un_juego_valido_se_ingiere(handler, tmp_path, monkeypatch):
    mod, llamadas = handler
    raiz = tmp_path / "bovedas"
    base = _juego(raiz, "leyenda", WS)
    monkeypatch.setenv("S9K_VAULT_ROOT", str(raiz))
    assert _error(mod, _payload(base)) is None
    assert len(llamadas) == 1, "el control positivo no llego al nucleo"


def test_un_perfil_que_ya_declara_otro_juego_no_se_ingiere(handler, tmp_path):
    mod, llamadas = handler
    base = _juego(tmp_path / "bovedas", "leyenda", "otro-juego")
    exc = _error(mod, _payload(base))
    assert exc is not None and str(exc).startswith("JUEGO_NO_DISPONIBLE"), (
        f"el worker ingirio un trabajo cuyo perfil ya declara otro juego: {exc}")
    assert llamadas == []


def test_un_juego_repetido_en_la_boveda_no_se_ingiere(handler, tmp_path, monkeypatch):
    """N-4: otra carpeta pasó a declarar el mismo juego después de encolar."""
    mod, llamadas = handler
    raiz = tmp_path / "bovedas"
    base = _juego(raiz, "leyenda", WS)
    _juego(raiz, "leyenda-copia", WS)
    monkeypatch.setenv("S9K_VAULT_ROOT", str(raiz))
    exc = _error(mod, _payload(base))
    assert exc is not None and str(exc).startswith("JUEGO_NO_DISPONIBLE"), (
        f"el worker ingirio un juego que dos carpetas declaran a la vez: {exc}")
    assert llamadas == []
    assert "JUEGO_NO_DISPONIBLE" in mod.PERMANENTES


def test_la_plantilla_y_las_ocultas_no_cuentan_como_repeticion(handler, tmp_path, monkeypatch):
    """La misma regla que el visor: `_plantilla/` y las carpetas ocultas no son
    juegos, así que un perfil ahí no repite nada."""
    mod, llamadas = handler
    raiz = tmp_path / "bovedas"
    base = _juego(raiz, "leyenda", WS)
    _juego(raiz, "_plantilla", WS)
    _juego(raiz, ".oculta", WS)
    monkeypatch.setenv("S9K_VAULT_ROOT", str(raiz))
    assert _error(mod, _payload(base)) is None
    assert len(llamadas) == 1
