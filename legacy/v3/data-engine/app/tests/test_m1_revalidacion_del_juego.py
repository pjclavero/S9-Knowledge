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


class _LlamadasEntreProcesos:
    """Llamadas al núcleo vistas desde el proceso de la prueba.

    Desde P2 el handler ejecuta `run_ingest` en un PROCESO HIJO (`fork`,
    `jobs/limites.py`). Un espía que apuntara en una lista de memoria apuntaría
    en la del hijo y la prueba la vería siempre vacía. Cada llamada se escribe
    en un fichero y se relee al contar (el mismo patrón que la prueba de P4).
    """

    def __init__(self, ruta: Path):
        self._ruta = ruta

    def append(self, kw: dict) -> None:
        with open(self._ruta, "a", encoding="utf-8") as fichero:
            fichero.write(json.dumps(kw, default=str) + "\n")

    def __len__(self) -> int:
        if not self._ruta.exists():
            return 0
        return len([linea for linea in
                    self._ruta.read_text(encoding="utf-8").splitlines() if linea])


@pytest.fixture
def handler(monkeypatch, tmp_path):
    from jobs.handlers import ingest_v3

    llamadas = _LlamadasEntreProcesos(tmp_path / "llamadas-al-nucleo.jsonl")

    def espia(path, **kw):
        llamadas.append(kw)
        return {"totals": {}, "run": {}, "cola_de_revision": None}

    monkeypatch.setattr(ingest_v3, "run_ingest", espia)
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
    assert exc.code == "JUEGO_NO_DISPONIBLE", (
        f"el worker rechazo el trabajo por otra causa: {exc.code}")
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


def test_una_fuente_fuera_de_la_carpeta_se_decide_por_su_perfil(handler, tmp_path):
    """El juego lo da el PERFIL. Una fuente que no cuelga de la carpeta del
    juego no se rechaza por eso: la tabla de la bóveda no la clasifica y se
    ingiere como `secret` (P4); aquí solo se mira que el juego se revalide igual."""
    mod, llamadas = handler
    raiz = tmp_path / "bovedas"
    base = _juego(raiz, "leyenda", WS)
    fuera = tmp_path / "en-otro-sitio" / "nota.md"
    fuera.parent.mkdir()
    fuera.write_text(NOTA, encoding="utf-8")
    assert _ingiere(mod, llamadas, dict(_payload(base), source_path=str(fuera)))
    _juego(raiz, "leyenda-copia", WS)
    assert not _ingiere(mod, llamadas, dict(_payload(base), source_path=str(fuera))), (
        "con la fuente fuera de la carpeta, el worker no revalido el juego repetido")


def test_si_no_se_puede_cargar_la_regla_falla_cerrado(handler, tmp_path, monkeypatch):
    mod, llamadas = handler
    base = _juego(tmp_path / "bovedas", "leyenda", WS)
    monkeypatch.setattr(mod, "_BOVEDA_JUEGOS", tmp_path / "no-existe" / "boveda_juegos.py")
    assert not _ingiere(mod, llamadas, _payload(base)), (
        "sin poder cargar la regla de juegos, el worker ingirio igual")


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


# ---------------------------------------------------------------------------
# UN JUEGO ES SU CARPETA (`docs/89` §2): carpeta de juego SIN perfil. El
# trabajo llega sin `profile_path`; el juego es el nombre de la carpeta y la
# raiz es la DECLARADA (`S9K_VAULT_ROOT`), porque ya no hay perfil del que
# derivarla.
# ---------------------------------------------------------------------------

def _juego_sin_perfil(raiz: Path, carpeta: str) -> Path:
    base = raiz / carpeta
    nota = base / "compartido" / "lore" / "corte.md"
    nota.parent.mkdir(parents=True, exist_ok=True)
    nota.write_text(NOTA, encoding="utf-8")
    return base


def _payload_sin_perfil(base: Path, ws: str) -> dict:
    return {"source_path": str(base / "compartido" / "lore" / "corte.md"),
            "workspace": ws, "visibility": "player"}


def _ultima_llamada(tmp_path: Path) -> dict:
    lineas = (tmp_path / "llamadas-al-nucleo.jsonl").read_text(encoding="utf-8").splitlines()
    return json.loads(lineas[-1])


def test_sin_perfil_la_carpeta_es_el_juego_y_llega_al_nucleo_con_el_perfil_por_defecto(
        handler, tmp_path, monkeypatch):
    mod, llamadas = handler
    raiz = tmp_path / "bovedas"
    base = _juego_sin_perfil(raiz, "trudvang")
    _juego(raiz, "leyenda", WS)
    monkeypatch.setenv("S9K_VAULT_ROOT", str(raiz))
    assert _ingiere(mod, llamadas, _payload_sin_perfil(base, "trudvang")), (
        "JUEGO_SIN_PERFIL: la carpeta de juego sin perfil no llego al nucleo")
    kw = _ultima_llamada(tmp_path)
    assert kw["profile_path"] is None, kw
    perfil = kw["profile_doc"]
    assert perfil["workspace"] == "trudvang", perfil
    for vacia in ("aliases", "titles", "factions", "calendars", "identity_rules",
                  "ambiguous_terms", "evaluation_examples"):
        assert perfil[vacia] == [], vacia
    # La visibilidad sale de la RUTA (tabla de la boveda), con la raiz declarada.
    assert kw["visibility"] == "player", kw


def test_sin_perfil_y_sin_raiz_declarada_falla_cerrado(handler, tmp_path):
    mod, llamadas = handler
    base = _juego_sin_perfil(tmp_path / "bovedas", "trudvang")
    assert "S9K_VAULT_ROOT" not in os.environ
    assert not _ingiere(mod, llamadas, _payload_sin_perfil(base, "trudvang")), (
        "sin perfil y sin raiz declarada, el worker adivino el juego")


def test_sin_perfil_el_nombre_que_repite_el_perfil_de_otra_carpeta_no_se_ingiere(
        handler, tmp_path, monkeypatch):
    """N-4 con nombre de carpeta frente a perfil."""
    mod, llamadas = handler
    raiz = tmp_path / "bovedas"
    base = _juego_sin_perfil(raiz, "trudvang")
    _juego(raiz, "otra", "trudvang")
    monkeypatch.setenv("S9K_VAULT_ROOT", str(raiz))
    assert not _ingiere(mod, llamadas, _payload_sin_perfil(base, "trudvang")), (
        "N4_NOMBRE_FRENTE_A_PERFIL: el worker ingirio un juego que una carpeta sin "
        "perfil y el perfil de otra declaran a la vez")


@pytest.mark.parametrize("carpeta", ["_plantilla", ".oculta"])
def test_sin_perfil_lo_de_la_plantilla_no_se_ingiere(handler, tmp_path, monkeypatch, carpeta):
    mod, llamadas = handler
    raiz = tmp_path / "bovedas"
    base = _juego_sin_perfil(raiz, carpeta)
    monkeypatch.setenv("S9K_VAULT_ROOT", str(raiz))
    assert not _ingiere(mod, llamadas, _payload_sin_perfil(base, carpeta)), (
        f"el worker ingirio material de «{carpeta}», que no es un juego")


def test_sin_perfil_otro_juego_que_el_de_la_carpeta_no_se_ingiere(handler, tmp_path, monkeypatch):
    mod, llamadas = handler
    raiz = tmp_path / "bovedas"
    base = _juego_sin_perfil(raiz, "trudvang")
    monkeypatch.setenv("S9K_VAULT_ROOT", str(raiz))
    assert not _ingiere(mod, llamadas, _payload_sin_perfil(base, "leyenda"))
