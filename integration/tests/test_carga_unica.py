"""Carga única de Qwen (parte D): ninguna petición puede provocar una carga del modelo.

Antes de cada petición, el modelo debe estar residente con el mismo contexto y al menos 60 s de vida; un
corte, un 5xx, una emergencia de la guarda o una denegación demasiado larga son parada final; solo el SIGKILL
registrado por el vigía permite UN relanzamiento, y el informe demuestra qué se reutilizó."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import FinishReason, GenerationRequest, ProviderConfig

from s9k_integracion import fases, generacion, recursos
from s9k_integracion.errores import ParadaFinal
from s9k_integracion.generacion import ConfigOllama, OllamaGenerativo
from s9k_integracion.recursos import Coordinador
from s9k_integracion.trazas import Presupuesto

NUM_CTX = 8192


def _ps(ctx=NUM_CTX, vence_s=1800.0, nombre="qwen2.5:7b"):
    iso = datetime.fromtimestamp(time.time() + vence_s, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "123+00:00"
    return {"models": [{"name": nombre, "context_length": ctx, "expires_at": iso}]}


def _resp():
    return {"model": "qwen2.5:7b", "message": {"content": "ok"}, "done": True, "done_reason": "stop",
            "prompt_eval_count": 40, "eval_count": 9, "prompt_eval_duration": 10**8, "eval_duration": 10**8,
            "total_duration": 3 * 10**8}


def _gen(url):
    cfg = ProviderConfig.model_validate(dict(provider_id="ollama-local", kind="ollama", local=True,
                                             capabilities=["generacion"], model="qwen2.5:7b",
                                             params={"num_ctx": NUM_CTX, "timeout_s": 5}))
    return OllamaGenerativo(cfg, ConfigOllama(base_url=url, model="qwen2.5:7b", num_ctx=NUM_CTX, timeout_s=5))


def _pedir(url):
    return _gen(url).generate(GenerationRequest(prompt="x", max_tokens=64, privacy=PrivacyClass.privado))


@pytest.fixture
def unica(monkeypatch):
    monkeypatch.setenv("S9K_CARGA_UNICA", "1")
    recursos.reiniciar_proceso()
    pausas = []
    monkeypatch.setattr(generacion, "time", SimpleNamespace(sleep=pausas.append, monotonic=time.monotonic))
    return pausas


@pytest.mark.parametrize("ps,motivo", [
    ({"models": []}, "modelo_no_residente"),
    (_ps(ctx=4096), "contexto_distinto"),
    (_ps(vence_s=30), "caduca_en_"),
    (_ps(nombre="otro:3b"), "modelo_no_residente"),
])
def test_sin_el_modelo_residente_y_util_no_se_envia_nada(ollama, unica, ps, motivo):
    ollama.ps = ps
    ollama.programar(_resp())
    with pytest.raises(ParadaFinal, match=motivo):
        _pedir(ollama.url)
    assert ollama.peticiones == [] and unica == []
    recursos.reiniciar_proceso()                                   # la parada es definitiva: otro proceso
    ollama.ps = _ps()                                              # residente, mismo contexto, 30 min de vida
    assert _pedir(ollama.url).finish_reason == FinishReason.stop and len(ollama.peticiones) == 1


@pytest.mark.parametrize("fallo", [None, 500, 503])
def test_corte_o_5xx_es_parada_final_sin_reintento(ollama, unica, fallo):
    ollama.ps = _ps()
    ollama.programar(None) if fallo is None else ollama.programar({"error": "x"}, estado=fallo)
    ollama.programar(_resp())
    with pytest.raises(ParadaFinal):
        _pedir(ollama.url)
    assert len(ollama.peticiones) == 1 and unica == []


def _guarda(tmp_path, monkeypatch, salida, rc=1):
    g = tmp_path / "guarda.sh"
    g.write_text(f"#!/bin/sh\necho '{salida}'\nexit {rc}\n")
    g.chmod(0o700)
    monkeypatch.setenv("S9K_IA_GUARDA_CMD", str(g))
    monkeypatch.setenv("S9K_IA_GUARDA_EMERGENCIA", "motivos=[^ ]*bloqueo_manual")
    monkeypatch.setenv("S9K_IA_GUARDA_AMBIGUO", "motivos=sin_respuesta")
    return g


def test_guarda_emergencia_ambigua_y_ordinaria(ollama, unica, tmp_path, monkeypatch):
    ollama.ps = _ps()
    _guarda(tmp_path, monkeypatch, "DENEGADO motivos=bloqueo_manual,memoria_vm102 medido=2026-12-28T04:00:36+0100 duracion_s=6")
    with pytest.raises(ParadaFinal, match=r"^guarda_emergencia: guarda_denegada: salida 1 \(bloqueo_manual,memoria_vm102\) \(antes de "):
        _pedir(ollama.url)
    assert unica == [] and ollama.peticiones == []
    with pytest.raises(ParadaFinal, match="parada_definitiva_previa"):   # la parada es para todo el proceso
        _pedir(ollama.url)
    recursos.reiniciar_proceso()                                   # otro proceso, relanzado con decisión expresa
    _guarda(tmp_path, monkeypatch, "DENEGADO motivos=sin_respuesta")
    with pytest.raises(ParadaFinal, match="guarda_ambigua_persistente"):
        _pedir(ollama.url)
    assert unica == [60.0] and ollama.peticiones == []           # una sola espera
    unica.clear()
    recursos.reiniciar_proceso()                                   # otro proceso, tras la parada anterior
    _guarda(tmp_path, monkeypatch, "DENEGADO motivos=prodguard")
    with pytest.raises(recursos.GuardaEnEspera, match="guarda_denegada_mas_de_20_min"):   # espera, no parada
        _pedir(ollama.url)
    assert sum(unica) == 20 * 60.0 and ollama.peticiones == []


def test_tras_cada_espera_el_modelo_debe_seguir_residente(ollama, unica, tmp_path, monkeypatch):
    ollama.ps = _ps()
    _guarda(tmp_path, monkeypatch, "DENEGADO motivos=prodguard")
    monkeypatch.setattr(generacion, "time", SimpleNamespace(
        sleep=lambda s: (unica.append(s), setattr(ollama, "ps", {"models": []})), monotonic=time.monotonic))
    with pytest.raises(ParadaFinal, match="modelo_no_residente"):
        _pedir(ollama.url)
    assert unica == [60.0] and ollama.peticiones == []


def test_el_libro_cobra_la_llamada_que_murio_en_curso(tmp_path):
    libro = tmp_path / "libro.json"
    p = Presupuesto(tope_s=900, libro=libro)
    p.reservar(30)
    d = json.loads(libro.read_text())
    assert d["en_curso_desde"] is not None
    d["en_curso_desde"] -= 50                                      # el proceso murió con 50 s de llamada en curso
    libro.write_text(json.dumps(d))
    q = Presupuesto(tope_s=900, libro=libro)
    assert 50 <= q.consumido_s < 60 and q.estado()["interrumpida_cargada_s"] >= 50
    q.reservar(30)
    q.cargar(5.0, 0.0)
    assert json.loads(libro.read_text())["en_curso_desde"] is None
    assert Presupuesto(tope_s=900, libro=libro).consumido_s == pytest.approx(q.consumido_s, abs=0.01)


@pytest.mark.parametrize("rc,registro,relanzados,ps,esperado", [
    (-9, "1 interrupcion SIGKILL pid=123 respuestas=2", 0, "ok", None),
    (-9, "1 interrupcion SIGKILL pid=123 respuestas=2", 1, "ok", "ya_relanzada_una_vez"),
    (-15, "1 interrupcion SIGKILL pid=123 respuestas=2", 0, "ok", "muerte_no_prevista"),
    (1, "1 interrupcion SIGKILL pid=123 respuestas=2", 0, "ok", "muerte_no_prevista"),
    (-9, "1 interrupcion SIGKILL pid=1234 respuestas=2", 0, "ok", "sigkill_no_registrado_por_el_vigia"),
    (-9, None, 0, "ok", "sigkill_no_registrado_por_el_vigia"),
    (-9, "1 interrupcion SIGKILL pid=123 respuestas=2", 0, "ausente", "modelo_no_residente"),
])
def test_solo_el_sigkill_del_vigia_con_qwen_residente_permite_un_relanzamiento(ollama, tmp_path, rc, registro,
                                                                                relanzados, ps, esperado):
    ollama.ps = _ps() if ps == "ok" else {"models": []}
    pid = tmp_path / "fase2.pid"
    pid.write_text("123\n")
    intr = tmp_path / "interrupcion.txt"
    if registro is not None:
        intr.write_text(registro)
    m = fases.motivo_no_relanzable(rc, pid, intr, relanzados, modelo="qwen2.5:7b", num_ctx=NUM_CTX, url=ollama.url)
    assert (m is None) if esperado is None else m.startswith(esperado)


def _entorno(tmp_path, monkeypatch, ollama):
    raiz = Path(__file__).resolve().parents[2]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(raiz / "contracts"), str(raiz / "integration"),
                                                       str(raiz / "integration" / "tests")]))
    for v in ("S9K_E5_DIR", "S9K_ENGINE_SRC", "S9K_VENTANA_MAX", "S9K_RECURSOS_DIR"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("S9K_OLLAMA_URL", ollama.url)
    monkeypatch.setenv("S9K_STANZA_DIR", str(tmp_path))
    docs = []
    for n, t in (("a", "Ana vive en Roma. Ana es pintora."), ("b", "Luis viaja a Lisboa con Ana.")):
        f = tmp_path / f"{n}.txt"
        f.write_text(t, encoding="utf-8")
        docs += ["--documento", f"docs/{n}.txt={f}"]
    opciones = ["--boveda", "boveda-a", "--idioma", "es", "--privacidad", "publico", *docs, "--presupuesto-s", "900",
                "--presupuesto-libro", str(tmp_path / "libro.json"), "--motor", "motor_doble_fases:crear_motor"]
    coord = Coordinador(tmp_path / "cola", intervalo_s=0.05)
    kw = dict(almacen=tmp_path / "almacen", pausa_reintento_s=0, liberar_llm=False)
    assert fases.orquestar(coord, opciones, resultados=tmp_path / "d1", solo_fase="analisis", **kw)["estado"] == "completo"
    ollama.ps = _ps()
    return coord, opciones, kw


def test_d2_sigkill_del_vigia_un_relanzamiento_y_informe_de_reanudacion(ollama, tmp_path, monkeypatch):
    coord, opciones, kw = _entorno(tmp_path, monkeypatch, ollama)
    intr = tmp_path / "interrupcion.txt"
    monkeypatch.setenv("S9K_DOBLE_INTERRUMPIR_MARCA", str(intr))
    monkeypatch.setenv("S9K_DOBLE_INTERRUMPIR_TRAS", "1")
    for _ in range(40):
        ollama.programar(_resp())
    d2 = fases.orquestar(coord, opciones, resultados=tmp_path / "d2", solo_fase="llm", carga_unica=True,
                         fichero_interrupcion=intr, reintentos=5, **kw)
    assert d2["estado"] == "completo" and [x["rc"] for x in d2["intentos"]] == [-9, 0]
    r = d2["reanudacion"]
    assert r["pid_interrumpido"] and f"pid={r['pid_interrumpido']}" in intr.read_text()
    assert r["respuestas_antes_del_corte"] > 0 and r["reutilizadas"] >= r["respuestas_antes_del_corte"]
    assert r["repetidas"] == 0 and r["nuevas"] > 0 and r["completo"] is True
    assert len(ollama.peticiones) == r["respuestas_antes_del_corte"] + r["nuevas"]      # nada se pidió dos veces
    assert json.loads((tmp_path / "libro.json").read_text())["tope_s"] == 900


def test_d2_un_5xx_es_parada_final_sin_relanzar(ollama, tmp_path, monkeypatch):
    coord, opciones, kw = _entorno(tmp_path, monkeypatch, ollama)
    for _ in range(2):
        ollama.programar(_resp())
    ollama.programar({"error": "x"}, estado=500)
    d2 = fases.orquestar(coord, opciones, resultados=tmp_path / "d2", solo_fase="llm", carga_unica=True,
                         fichero_interrupcion=tmp_path / "interrupcion.txt", reintentos=5, **kw)
    assert d2["estado"] == "parada_emergencia" and "ErrorServidor" in d2["motivo"]
    assert [x["rc"] for x in d2["intentos"]] == [fases.SALIDA_PARADA] and len(ollama.peticiones) == 3
    assert json.loads((tmp_path / "d2" / "fase2" / "parada.json").read_text())["estado"] == "parada_emergencia"
    assert len(list((tmp_path / "almacen" / "llm" / "respuestas").glob("*.json"))) == 2   # lo completado queda
