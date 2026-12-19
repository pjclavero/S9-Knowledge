"""B5 (ronda 2): presupuesto de inferencia, traza por llamada y ruta de comprobación con resultados fuera del repo."""
from __future__ import annotations

import json

import pytest

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import GenerationRequest, ProviderConfig

from s9k_integracion import comprobacion
from s9k_integracion.errores import ConfiguracionInvalida, PresupuestoAgotado
from s9k_integracion.proveedores import construir_proveedores
from s9k_integracion.trazas import Presupuesto

S = 1_000_000_000


def _ollama_resp(prellenado=1.5, salida=1.5, carga=10.0):
    return {"model": "qwen2.5:7b", "message": {"content": "ok"}, "done": True, "done_reason": "stop",
            "prompt_eval_count": 40, "eval_count": 9, "load_duration": int(carga * S),
            "prompt_eval_duration": int(prellenado * S), "eval_duration": int(salida * S),
            "total_duration": int((carga + prellenado + salida + 0.2) * S)}


def _cfg():
    return ProviderConfig(provider_id="ollama-ia", kind="ollama", local=True, capabilities=["generacion", "verificacion"],
                          model="qwen2.5:7b", params={"num_ctx": 8192, "keep_alive": "2h", "timeout_s": 900})


def test_presupuesto_cuenta_inferencia_separa_carga_y_corta(ollama):
    p = Presupuesto(tope_s=5.0, carga_max_s=300)
    ps = construir_proveedores([_cfg()], endpoints={"ollama-ia": ollama.url}, presupuesto=p)
    for _ in range(2):
        ollama.programar(_ollama_resp())
    req = GenerationRequest(prompt="x" * 30, max_tokens=64, privacy=PrivacyClass.privado)
    ps.generation.generate(req)
    assert ps.generation.opciones[0].modelo.plazo_maximo_s == pytest.approx(5.0 + 300)   # restante + carga máxima
    ps.verification.generate(req)
    assert p.consumido_s == pytest.approx(6.0) and p.carga_s == pytest.approx(20.0) and p.agotado
    with pytest.raises(PresupuestoAgotado):
        ps.generation.generate(req)
    assert len(ollama.peticiones) == 2                       # la tercera no se envió
    assert ollama.peticiones[0]["cuerpo"]["options"]["num_ctx"] == 8192
    assert ollama.peticiones[0]["cuerpo"]["keep_alive"] == "2h"
    ult = ps.traza.llamadas[-1]
    assert ult.rechazo and ult.rechazo.startswith("presupuesto_agotado")
    llamada = ps.traza.llamadas[0]
    assert (llamada.inferencia_s, llamada.carga_s, llamada.tokens_entrada) == (3.0, 10.0, 40)


def test_prellenado_estimado_que_no_cabe_no_se_envia(ollama):
    p = Presupuesto(tope_s=2.0, tokens_por_s_entrada=10, caracteres_por_token=3)
    ps = construir_proveedores([_cfg()], endpoints={"ollama-ia": ollama.url}, presupuesto=p)
    with pytest.raises(PresupuestoAgotado):     # ~100 tokens a 10 tok/s = 10 s > 2 s
        ps.generation.generate(GenerationRequest(prompt="x" * 300, max_tokens=8, privacy=PrivacyClass.publico))
    assert ollama.peticiones == []


def _docs(tmp_path):
    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_text("Ana vive en Roma. Ana es pintora.", encoding="utf-8")
    b.write_text("La pintora Ana volvió a Roma.", encoding="utf-8")
    return ["--documento", f"docs/a.txt={a}", "--documento", f"docs/b.txt={b}"]


def test_comprobacion_real_corta_por_presupuesto_y_deja_registro(ollama, tmp_path, monkeypatch):
    monkeypatch.setenv("S9K_OLLAMA_URL", ollama.url)
    for v in ("S9K_E5_DIR", "S9K_ENGINE_SRC"):
        monkeypatch.delenv(v, raising=False)
    ollama.programar(_ollama_resp(prellenado=2.0, salida=1.0))
    res = tmp_path / "res"
    rc = comprobacion._main(["--boveda", "boveda-a", "--idioma", "es", "--privacidad", "publico", *_docs(tmp_path),
                             "--resultados", str(res), "--presupuesto-s", "3.5", "--motor", "motor_doble_b5:crear_motor"])
    assert rc == comprobacion.SALIDA_PRESUPUESTO_AGOTADO
    resumen = json.loads((res / "resumen.json").read_text())
    assert resumen["presupuesto"]["consumido_s"] == 3.0 and resumen["presupuesto"]["carga_s"] == 10.0
    assert [f["outcome"] for f in resumen["fases"]] == ["completo_sin_hechos", "fallido"]
    assert all(not f["contabilidad"] and not f["violaciones"] for f in resumen["fases"])
    llamadas = [json.loads(x) for x in (res / "llamadas_ia.jsonl").read_text().splitlines()]
    assert [bool(x["rechazo"]) for x in llamadas] == [False, True] and len(ollama.peticiones) == 1
    opciones = ollama.peticiones[0]["cuerpo"]
    assert opciones["options"]["num_ctx"] == 8192 and opciones["keep_alive"] == "2h"
    assert (res / "etapa_candidatos.jsonl").exists() and (res / "lote_fase2.json").exists()
    manifiesto = (res / "manifiesto.json").read_text()
    assert ollama.url not in manifiesto and ollama.url not in (res / "llamadas_ia.jsonl").read_text()


def test_comprobacion_simulada_sin_red_y_resultados_fuera_del_repo(tmp_path, monkeypatch):
    monkeypatch.delenv("S9K_OLLAMA_URL", raising=False)
    monkeypatch.delenv("S9K_E5_DIR", raising=False)
    base = ["--boveda", "boveda-a", *_docs(tmp_path), "--simulado", "--motor", "motor_doble_b5:crear_motor"]
    assert comprobacion._main(base + ["--resultados", str(tmp_path / "r")]) == 0
    with pytest.raises(ConfiguracionInvalida):
        comprobacion._main(base + ["--resultados", str(comprobacion.RAIZ_REPO / "resultados-b5")])
    with pytest.raises(ConfiguracionInvalida):       # modo real sin presupuesto
        comprobacion._main(["--boveda", "boveda-a", *_docs(tmp_path), "--resultados", str(tmp_path / "r2")])
