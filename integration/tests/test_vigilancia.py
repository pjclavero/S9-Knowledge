"""Vigilancia previa a cada operación pesada (§4): sin vigilancia no se carga, histéresis, enfriamiento Stanza↔LLM."""
from __future__ import annotations

import json

import pytest

from s9k_integracion import recursos, vigilancia
from s9k_integracion.recursos import Coordinador
from s9k_integracion.vigilancia import Umbrales, Vigilancia

VERDE = {"psi_memoria_some": 0.0, "psi_io_full": 0.0, "robo_cpu_pct": 0.0}


class Reloj:
    def __init__(self) -> None:
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t


def _vig(tmp_path, reloj, hipervisor=None, produccion="ok", locales=None, **kw):
    f = tmp_path / "senal.json"

    def escribir(h=hipervisor, p=produccion, instante=None):
        f.write_text(json.dumps({"instante": reloj() if instante is None else instante,
                                 "hipervisor": h or {"psi_memoria_some_avg10": 0.5}, "produccion": {"estado": p}}))
    escribir()
    loc = {"v": dict(locales or VERDE)}
    v = Vigilancia(fichero_vigilante=str(f), umbrales=Umbrales(estable_s=60, enfriamiento_s=120, max_edad_s=90),
                   locales=lambda: loc["v"], **kw)
    return v, escribir, loc


def _coord(tmp_path, reloj, v, ollama=None):
    return Coordinador(tmp_path / "cola", capacidad_mib=7000, margen_mib=0, intervalo_s=0.01, memoria=lambda: 10_000,
                       rss=lambda pids: 0, reloj=reloj, vigilancia=v, ollama=ollama)


def test_sin_vigilante_no_se_carga_nada_pesado_pero_lo_ligero_sigue(tmp_path):
    reloj = Reloj()
    v = Vigilancia(fichero_vigilante=None, locales=lambda: VERDE)
    c = _coord(tmp_path, reloj, v)
    t = c.solicitar("stanza_coref")
    assert not c.intentar(t)
    est = c.estado()["vigilancia"]
    assert any(b.startswith("sin_vigilancia: vigilante_no_configurado") for b in est["bloqueos"])
    assert c.intentar(c.solicitar("pruebas"))


def test_senal_caducada_o_ilegible_es_perdida_de_vigilancia(tmp_path):
    reloj = Reloj()
    v, escribir, _ = _vig(tmp_path, reloj)
    c = _coord(tmp_path, reloj, v)
    t = c.solicitar("ocr")
    escribir(instante=reloj() - 91)
    assert not c.intentar(t)
    (tmp_path / "senal.json").write_text("{roto")
    assert not c.intentar(t)
    escribir()
    assert c.intentar(t)


def test_incidente_20_03_suspende_y_solo_reanuda_tras_estabilidad(tmp_path):
    """PSI de memoria del hipervisor del 44 %: se suspende; con 5 % (entre umbrales) sigue suspendido;
    por debajo del umbral de reanudación hacen falta `estable_s` seguidos."""
    reloj = Reloj()
    v, escribir, _ = _vig(tmp_path, reloj)
    c = _coord(tmp_path, reloj, v)
    t = c.solicitar("stanza_coref")
    escribir(h={"psi_memoria_some_avg10": 44.0})
    assert not c.intentar(t)
    escribir(h={"psi_memoria_some_avg10": 5.0})
    assert not c.intentar(t)
    escribir(h={"psi_memoria_some_avg10": 1.0})
    assert not c.intentar(t)                       # empieza la ventana de estabilidad
    reloj.t += 59
    escribir(h={"psi_memoria_some_avg10": 1.0})
    assert not c.intentar(t)
    reloj.t += 2
    escribir(h={"psi_memoria_some_avg10": 1.0})
    assert c.intentar(t)


def test_produccion_no_sana_swap_creciendo_y_senales_locales_suspenden(tmp_path):
    reloj = Reloj()
    v, escribir, loc = _vig(tmp_path, reloj)
    v.umbrales.estable_s = 0
    c = _coord(tmp_path, reloj, v)
    t = c.solicitar("fase_llm")
    escribir(p="degradada")
    assert not c.intentar(t)
    escribir(h={"swap_tendencia_mib_min": 200})
    assert not c.intentar(t)
    escribir()
    loc["v"] = {**VERDE, "robo_cpu_pct": 30.0}
    assert not c.intentar(t)
    loc["v"] = {**VERDE, "psi_io_full": 40.0}
    assert not c.intentar(t)
    loc["v"] = dict(VERDE)
    assert c.intentar(t)


def test_senales_locales_ilegibles_bloquean(tmp_path):
    reloj = Reloj()
    v, _, _ = _vig(tmp_path, reloj)

    def roto():
        raise OSError("sin /proc")
    v.locales = roto
    c = _coord(tmp_path, reloj, v)
    assert not c.intentar(c.solicitar("ocr"))


def test_enfriamiento_entre_stanza_y_el_modelo_generativo(tmp_path):
    reloj = Reloj()
    v, escribir, _ = _vig(tmp_path, reloj)
    residentes = {"v": []}
    c = _coord(tmp_path, reloj, v, ollama=lambda: [{"name": n} for n in residentes["v"]])
    s = c.solicitar("stanza_coref")
    assert c.intentar(s)
    c.liberar(s)
    llm = c.solicitar("fase_llm")
    reloj.t += 100
    escribir()
    assert not c.intentar(llm)                         # Qwen justo después de Stanza: el incidente
    reloj.t += 21
    escribir()
    assert c.intentar(llm)
    residentes["v"] = ["qwen2.5:7b"]
    c.liberar(llm)
    s2 = c.solicitar("stanza_coref")
    reloj.t += 500
    escribir()
    assert not c.intentar(s2)                          # el modelo sigue residente (keep_alive)
    residentes["v"] = []
    reloj.t += 60
    escribir()
    assert not c.intentar(s2)                          # descargado hace menos del enfriamiento
    reloj.t += 121
    escribir()
    assert c.intentar(s2)


def test_modo_conservador_sin_vigilante_de_uno_en_uno_y_enfriamiento_doble(tmp_path):
    reloj = Reloj()
    v = Vigilancia(fichero_vigilante=None, sin_vigilancia="conservador",
                   umbrales=Umbrales(estable_s=0, enfriamiento_s=100), locales=lambda: VERDE)
    c = _coord(tmp_path, reloj, v)
    a = c.solicitar("stanza_coref")
    assert c.intentar(a)
    b = c.solicitar("ocr")
    assert not c.intentar(b)                           # una operación pesada a la vez sin vigilancia
    c.liberar(a)
    assert c.intentar(b)
    c.liberar(b)
    llm = c.solicitar("fase_llm")
    reloj.t += 150
    assert not c.intentar(llm)                         # 2 × 100 s sin vigilancia
    reloj.t += 51
    assert c.intentar(llm)


def test_lectores_de_proc_y_globo(tmp_path):
    p = tmp_path / "pressure"
    p.mkdir()
    (p / "memory").write_text("some avg10=12.50 avg60=1.00 avg300=0.10 total=1\nfull avg10=3.00 avg60=0 avg300=0 total=1\n")
    assert vigilancia.leer_psi("memory", p) == {"some": 12.5, "full": 3.0}
    st = tmp_path / "stat"
    st.write_text("cpu  100 0 50 800 30 0 10 10 0 0\ncpu0 1 2 3\n")
    assert vigilancia.leer_cpu(st) == (1000, 30, 10)
    d = tmp_path / "virtio" / "virtio0"
    d.mkdir(parents=True)
    (d / "device").write_text("0x0005\n")
    (d / "features").write_text("0100010000\n")
    assert vigilancia.free_page_reporting(tmp_path / "virtio") is True
    (d / "features").write_text("0100000000\n")
    assert vigilancia.free_page_reporting(tmp_path / "virtio") is False
    lecturas = iter([(1000, 30, 10), (2000, 80, 210)])
    s = vigilancia.SenalesLocales(psi=lambda r: {"some": 1.0, "full": 0.5}, cpu=lambda: next(lecturas), pausa_s=0)
    assert s.leer()["robo_cpu_pct"] == 20.0


def test_desde_entorno_impone_la_vigilancia(tmp_path, monkeypatch):
    monkeypatch.setenv("S9K_RECURSOS_DIR", str(tmp_path / "cola"))
    monkeypatch.delenv("S9K_VIGILANTE_FICHERO", raising=False)
    monkeypatch.delenv("S9K_OLLAMA_URL", raising=False)
    monkeypatch.setenv("S9K_VIGILANCIA_ENFRIAMIENTO_S", "300")
    c = recursos.desde_entorno()
    assert isinstance(c.vigilancia, Vigilancia) and c.vigilancia.sin_vigilancia == "suspender"
    assert c.vigilancia.umbrales.enfriamiento_s == 300.0
    assert c.estado()["vigilancia"]["vigilante"]["motivo"] == "vigilante_no_configurado"
