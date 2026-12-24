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
    with pytest.raises(PresupuestoAgotado) as exc:
        ps.generation.generate(req)
    assert exc.value.retryable and exc.value.codigo == "presupuesto_agotado"   # distinguible y reintentable
    assert exc.value.estimacion["tokens_entrada_estimados"] == 11 and exc.value.estimacion["restante_s"] == 0
    assert len(ollama.peticiones) == 2                       # la tercera no se envió
    assert ollama.peticiones[0]["cuerpo"]["options"]["num_ctx"] == 8192
    assert ollama.peticiones[0]["cuerpo"]["keep_alive"] == "2h"
    ult = ps.traza.llamadas[-1]
    assert ult.estado == "rechazada_por_presupuesto" and ult.rechazo.startswith("rechazada_por_presupuesto")
    assert ult.estimacion == exc.value.estimacion and ult.tokens_entrada == 0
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


def test_comprobacion_real_corta_por_presupuesto_y_deja_trabajo_continuable(ollama, tmp_path, monkeypatch):
    """Con el comportamiento de A (verificación fallida → lote «completo»), B deja la fase parcial y continuable."""
    monkeypatch.setenv("S9K_OLLAMA_URL", ollama.url)
    for v in ("S9K_E5_DIR", "S9K_ENGINE_SRC"):
        monkeypatch.delenv(v, raising=False)
    for _ in range(2):
        ollama.programar(_ollama_resp(prellenado=2.0, salida=1.0))
    res = tmp_path / "res"
    rc = comprobacion._main(["--boveda", "boveda-a", "--idioma", "es", "--privacidad", "publico", *_docs(tmp_path),
                             "--resultados", str(res), "--presupuesto-s", "6.5", "--motor", "motor_doble_b5:crear_motor"])
    assert rc == comprobacion.SALIDA_PRESUPUESTO_AGOTADO
    resumen = json.loads((res / "resumen.json").read_text())
    f1, f2 = resumen["fases"]
    assert f1["outcome"] == "completo_sin_hechos" and f1["estado_trabajo"] == "parcial_continuable"
    assert len(f1["defectos_del_motor"]) == 2 and f2["estado_trabajo"] == "no_iniciada"
    fragmentos = [json.loads(x)["chunk_id"] for x in (res / "01_fragmentos.jsonl").read_text().splitlines()]
    assert resumen["estado_trabajo"] == "parcial_continuable" and resumen["reintentar"] == fragmentos
    assert resumen["presupuesto"]["consumido_s"] == 6.0 and resumen["presupuesto"]["carga_s"] == 20.0
    llamadas = [json.loads(x) for x in (res / "llamadas_ia.jsonl").read_text().splitlines()]
    assert [x["tarea"] for x in llamadas] == ["pasada_E", "pasada_R", "verificacion_soporte"]
    assert [x["estado"] for x in llamadas] == ["enviada", "enviada", "rechazada_por_presupuesto"]
    est = llamadas[2]["estimacion"]
    assert est["tokens_entrada_estimados"] > 0 and est["prellenado_estimado_s"] > est["restante_s"] == 0.5
    assert len(ollama.peticiones) == 2
    cuerpo = ollama.peticiones[0]["cuerpo"]
    assert cuerpo["options"]["num_ctx"] == 8192 and cuerpo["keep_alive"] == "5m"     # sin guarda: recortado
    assert resumen["recursos_ia"] == {"decision": "sin_guarda", "keep_alive_pedido": "30m", "keep_alive_efectivo": "5m"}
    t = resumen["tiempos"]
    assert t["stanza_carga_s"] >= 0.04 and t["stanza_analisis_s"] >= 0.015
    assert t["stanza_s"] == pytest.approx(t["stanza_carga_s"] + t["stanza_analisis_s"], abs=0.002)
    assert resumen["llamadas_por_tarea"]["verificacion_soporte"] == {"enviadas": 0, "rechazadas": 1}
    assert resumen["llamadas_por_funcion"] == {"entidades": 2, "verificacion": 1}
    fija = resumen["entrada_fija_estimada"]
    esperado = len("\n" + "[E] instrucciones fijas\n" + "\nQ: " + "\nA: ")
    assert fija["pasada_E"]["caracteres_fijos_medios"] == fija["pasada_R"]["caracteres_fijos_medios"] == esperado
    assert fija["verificacion_soporte"]["caracteres_fijos_medios"] == len("sistema de verificación")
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


def test_los_pendientes_del_escritor_viajan_con_el_lote_y_salen_en_el_informe(tmp_path, monkeypatch):
    """Ningún pendiente del escritor se pierde: se guarda junto al lote, en su fase y en el recuento."""
    from s9k_contrato.validacion import PendienteEscritor
    monkeypatch.delenv("S9K_OLLAMA_URL", raising=False)
    monkeypatch.delenv("S9K_E5_DIR", raising=False)
    falso = PendienteEscritor(code="EQUIVALENCIA_NO_COMPROBABLE", path="entities[0]", elemento="ent:boveda-a:x",
                              motivo_es="nivel publicado desconocido")
    monkeypatch.setattr(comprobacion, "pendientes_del_escritor", lambda batch, chunks: [falso])
    res = tmp_path / "r"
    assert comprobacion._main(["--boveda", "boveda-a", *_docs(tmp_path), "--simulado", "--motor",
                               "motor_doble_b5:crear_motor", "--resultados", str(res)]) == 0
    resumen = json.loads((res / "resumen.json").read_text())
    n = len(resumen["fases"])
    assert n >= 1 and resumen["pendientes_escritor"] == {
        "total": n, "por_codigo": {"EQUIVALENCIA_NO_COMPROBABLE": n}, "elementos": ["ent:boveda-a:x"]}
    for f in range(1, n + 1):
        junto = json.loads((res / f"lote_fase{f}.pendientes_escritor.json").read_text())
        assert junto["pendientes"] == [falso.model_dump(mode="json")]
        assert junto["batch_id"] == json.loads((res / f"lote_fase{f}.json").read_text())["batch_id"]
        assert resumen["fases"][f - 1]["pendientes_escritor"] == [falso.model_dump(mode="json")]
