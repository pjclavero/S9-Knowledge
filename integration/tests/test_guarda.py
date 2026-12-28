"""Guarda externa de IA (`S9K_IA_GUARDA_CMD`): salida 0 = permitido; cualquier otra cosa = denegado.

Se consulta antes de cada petición a Ollama y, como una condición más de la vigilancia, antes de admitir
la fase de Stanza o la LLM. Se suma a la señal del vigilante: no la sustituye."""
from __future__ import annotations

import json
import sys
import time
from types import SimpleNamespace

import pytest

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import FinishReason, GenerationRequest, ProviderConfig

from s9k_integracion import comprobacion, generacion, recursos, vigilancia
from s9k_integracion.generacion import ConfigOllama, OllamaGenerativo
from s9k_integracion.recursos import Coordinador, Ollama
from s9k_integracion.vigilancia import (GuardaDenegada, Umbrales, Vigilancia, consultar_guarda,
                                        consultar_guarda_vigente)

VERDE = {"psi_memoria_some": 0.0, "psi_io_full": 0.0, "robo_cpu_pct": 0.0}


@pytest.mark.parametrize("orden,permitido,motivo", [
    ("true", True, "guarda_permite"),
    ("false", False, "guarda_denegada: salida 1"),
    ("false || true", False, "guarda_denegada: salida 1"),       # sin shell: «||» no se interpreta
    ("sh -c \"echo 'DENEGADO motivos=bloqueo_manual/ruta medido=1'; exit 1\"", False, "guarda_denegada: salida 1"),   # solo se citan códigos
    ("/no/existe/guarda", False, "guarda_no_ejecutable: FileNotFoundError"),
    ("'sin cerrar", False, "guarda_no_ejecutable: ValueError"),
    ("sleep 5", False, "guarda_tiempo_agotado"),
])
def test_todo_lo_que_no_es_salida_cero_a_tiempo_es_denegado(orden, permitido, motivo):
    r = consultar_guarda(orden, plazo_s=0.5)
    assert (r["configurada"], r["permitido"], r["motivo"]) == (True, permitido, motivo)
    assert consultar_guarda(None)["configurada"] is False and consultar_guarda("")["configurada"] is False


def test_la_vigilancia_de_produccion_lee_la_guarda_del_entorno(monkeypatch):
    monkeypatch.setenv("S9K_IA_GUARDA_CMD", "false")
    assert vigilancia.desde_entorno().guarda == "false"
    monkeypatch.delenv("S9K_IA_GUARDA_PLAZO_S", raising=False)
    assert vigilancia._plazo() == 120.0                            # la guarda tarda hasta ~60 s bajo presión
    monkeypatch.setenv("S9K_IA_GUARDA_PLAZO_S", "30")
    assert vigilancia._plazo() == 30.0


def _coord(tmp_path, reloj, v):
    return Coordinador(tmp_path / "cola", capacidad_mib=7000, margen_mib=0, intervalo_s=0.01, memoria=lambda: 10_000,
                       rss=lambda pids: 0, reloj=lambda: reloj["t"], vigilancia=v)


def test_guarda_y_senal_basta_una_con_las_dos_se_exigen_las_dos(tmp_path):
    reloj = {"t": 1_000_000.0}
    senal, permiso = tmp_path / "senal.json", tmp_path / "permiso"

    def escribir():
        senal.write_text(json.dumps({"instante": reloj["t"], "hipervisor": {}, "produccion": {"estado": "ok"}}))
    escribir()
    v = Vigilancia(fichero_vigilante=str(senal), locales=lambda: VERDE, guarda=f"test -e {permiso}",
                   consultar=consultar_guarda, umbrales=Umbrales(estable_s=60, max_edad_s=90))
    c = _coord(tmp_path, reloj, v)
    t = c.solicitar("stanza_coref")
    assert not c.intentar(t)                                       # señal fresca y sana, guarda denegada
    assert any("guarda_denegada" in b for b in c.estado()["vigilancia"]["bloqueos"])
    permiso.write_text("")
    assert not c.intentar(t)                                       # denegado = suspensión con histéresis
    reloj["t"] += 61
    escribir()
    assert c.intentar(t)
    c.liberar(t)
    reloj["t"] += 91                                               # con las dos definidas, la señal caducada bloquea
    assert not c.intentar(c.solicitar("ocr"))
    assert any(b.startswith("sin_vigilancia: senal_caducada") for b in c.estado()["vigilancia"]["bloqueos"])
    v.fichero_vigilante = None                                     # sin fichero definido, la guarda basta
    assert c.intentar(c.solicitar("ocr"))
    v.guarda = None                                                # sin ninguna de las dos: nada pesado
    assert not c.intentar(c.solicitar("fase_llm"))
    assert any(b.startswith("sin_vigilancia: vigilante_no_configurado") for b in c.estado()["vigilancia"]["bloqueos"])


def test_las_consultas_de_estado_reutilizan_la_respuesta_vigente(tmp_path):
    permiso, t = tmp_path / "permiso", {"v": 0.0}
    orden = f"test -e {permiso}"
    assert consultar_guarda_vigente(orden, reloj=lambda: t["v"])["permitido"] is False
    permiso.write_text("")
    t["v"] = 59.0
    assert consultar_guarda_vigente(orden, reloj=lambda: t["v"])["permitido"] is False   # denegación: 60 s
    t["v"] = 60.0
    assert consultar_guarda_vigente(orden, reloj=lambda: t["v"])["permitido"] is True
    permiso.unlink()
    t["v"] = 74.0
    assert consultar_guarda_vigente(orden, reloj=lambda: t["v"])["permitido"] is True    # permiso: 15 s
    t["v"] = 75.0
    assert consultar_guarda_vigente(orden, reloj=lambda: t["v"])["permitido"] is False


def _gen(url):
    cfg = ProviderConfig.model_validate(dict(provider_id="ollama-local", kind="ollama", local=True,
                                             capabilities=["generacion"], model="qwen2.5:7b",
                                             params={"num_ctx": 8192, "timeout_s": 5}))
    return OllamaGenerativo(cfg, ConfigOllama(base_url=url, model="qwen2.5:7b", num_ctx=8192, timeout_s=5))


def test_cada_peticion_a_ollama_consulta_la_guarda(ollama, tmp_path, monkeypatch):
    permiso = tmp_path / "permiso"
    monkeypatch.setenv("S9K_IA_GUARDA_CMD", f"test -e {permiso}")
    with pytest.raises(GuardaDenegada):                            # estado y descarga: se niega sin pedir nada
        Ollama(ollama.url).cargados()
    assert ollama.peticiones == []
    pausas = []

    def dormir(s):                                                 # la guarda pasa a permitir durante la pausa
        pausas.append(s)
        assert ollama.peticiones == []
        permiso.write_text("")
    monkeypatch.setattr(generacion, "time", SimpleNamespace(sleep=dormir, monotonic=time.monotonic))
    ollama.programar({"model": "qwen2.5:7b", "message": {"role": "assistant", "content": '{"a": 1}'},
                      "done": True, "done_reason": "stop", "prompt_eval_count": 10, "eval_count": 3})
    r = _gen(ollama.url).generate(GenerationRequest(prompt="x", max_tokens=64, privacy=PrivacyClass.privado,
                                                    json_schema={"type": "object"}))
    assert r.finish_reason == FinishReason.stop and len(pausas) == 1 and len(ollama.peticiones) == 1


def test_stanza_no_se_carga_hasta_que_la_guarda_permite(tmp_path, monkeypatch):
    for v in ("S9K_OLLAMA_URL", "S9K_E5_DIR", "S9K_ENGINE_SRC", "S9K_VENTANA_MAX"):
        monkeypatch.delenv(v, raising=False)
    registro, permiso = tmp_path / "registro.json", tmp_path / "permiso"
    monkeypatch.setenv("S9K_DOBLE_REGISTRO", str(registro))
    monkeypatch.setenv("S9K_STANZA_DIR", str(tmp_path))
    monkeypatch.setenv("S9K_IA_GUARDA_CMD", f"test -e {permiso}")
    pausas = []

    def dormir(s):
        pausas.append(s)
        assert not registro.exists()                               # Stanza aún sin cargar
        permiso.write_text("")
    monkeypatch.setattr(recursos, "time", SimpleNamespace(sleep=dormir))
    a = tmp_path / "a.txt"
    a.write_text("Ana vive en Roma.", encoding="utf-8")
    assert comprobacion._main(["--boveda", "boveda-a", "--documento", f"docs/a.txt={a}", "--simulado",
                               "--motor", "motor_doble_fases:crear_motor", "--almacen", str(tmp_path / "alm"),
                               "--fase", "analisis", "--resultados", str(tmp_path / "f1")]) == 0
    assert pausas == [60.0] and json.loads(registro.read_text())["motores_con_stanza"] == 1


def _resp():
    return {"model": "qwen2.5:7b", "message": {"content": "ok"}, "done": True, "done_reason": "stop",
            "prompt_eval_count": 40, "eval_count": 9, "prompt_eval_duration": 10**8, "eval_duration": 10**8,
            "total_duration": 3 * 10**8}


def test_un_corte_de_ollama_a_mitad_pausa_y_no_pierde_ni_falla_nada(ollama, tmp_path, monkeypatch):
    """El vigilante del hipervisor puede parar Ollama a mitad de una petición: se pausa al menos 60 s, se
    repite la petición y el documento termina completo, sin llamadas fallidas."""
    monkeypatch.setenv("S9K_OLLAMA_URL", ollama.url)
    for v in ("S9K_E5_DIR", "S9K_ENGINE_SRC"):
        monkeypatch.delenv(v, raising=False)
    pausas = []
    monkeypatch.setattr(generacion, "time", SimpleNamespace(sleep=pausas.append, monotonic=time.monotonic))
    ollama.programar(None)                                         # primera petición: corte sin respuesta
    for _ in range(10):
        ollama.programar(_resp())
    a = tmp_path / "a.txt"
    a.write_text("Ana vive en Roma. Ana es pintora.", encoding="utf-8")
    res = tmp_path / "res"
    rc = comprobacion._main(["--boveda", "boveda-a", "--idioma", "es", "--privacidad", "publico",
                             "--documento", f"docs/a.txt={a}", "--resultados", str(res), "--presupuesto-s", "600",
                             "--motor", "motor_doble_b5:crear_motor"])
    resumen = json.loads((res / "resumen.json").read_text())
    llamadas = [json.loads(x) for x in (res / "llamadas_ia.jsonl").read_text().splitlines()]
    assert rc == 0 and resumen["estado_trabajo"] == "completo" and pausas == [60.0]
    assert all(f["outcome"] != "fallido" for f in resumen["fases"])
    assert {x["estado"] for x in llamadas} == {"enviada"} and len(ollama.peticiones) == len(llamadas) + 1


# ------------------------------------------------- keep_alive condicionado a la guarda (PR #335)
_GUARDA_VERDE = f"{sys.executable} -c 'raise SystemExit(0)'"
_GUARDA_ROJO = f"{sys.executable} -c 'raise SystemExit(1)'"


def test_keep_alive_segun_la_guarda(monkeypatch):
    from s9k_integracion.comprobacion import keep_alive_y_guarda
    from s9k_integracion.errores import RecursosInsuficientes
    monkeypatch.delenv("S9K_IA_GUARDA_CMD", raising=False)
    assert keep_alive_y_guarda("30m") == ("5m", "sin_guarda")          # sin señal: recortado
    assert keep_alive_y_guarda("2m") == ("2m", "sin_guarda")           # lo corto se respeta
    monkeypatch.setenv("S9K_IA_GUARDA_CMD", _GUARDA_VERDE)
    assert keep_alive_y_guarda("30m") == ("30m", "guarda_en_verde")
    for orden in (_GUARDA_ROJO, "/no/existe/guarda"):
        monkeypatch.setenv("S9K_IA_GUARDA_CMD", orden)
        with pytest.raises(RecursosInsuficientes):
            keep_alive_y_guarda("30m")


def test_con_la_guarda_en_rojo_la_comprobacion_real_no_escribe_nada(tmp_path, monkeypatch):
    from s9k_integracion import comprobacion
    from s9k_integracion.errores import RecursosInsuficientes
    monkeypatch.setenv("S9K_IA_GUARDA_CMD", _GUARDA_ROJO)
    monkeypatch.setenv("S9K_KEEP_ALIVE", "45m")
    doc = tmp_path / "a.txt"
    doc.write_text("Ana vive en Bruma.", encoding="utf-8")
    with pytest.raises(RecursosInsuficientes):
        comprobacion._main(["--boveda", "boveda-a", "--documento", f"a.txt={doc}", "--presupuesto-s", "10",
                            "--resultados", str(tmp_path / "r")])
    assert not (tmp_path / "r").exists()
