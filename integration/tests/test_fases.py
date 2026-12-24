"""Separación Stanza / modelo generativo: coordinador con Ollama, fases, reanudación por etapa y limpieza."""
from __future__ import annotations

import json
import os
from pathlib import Path
from datetime import datetime, timezone

import pytest

from s9k_integracion import comprobacion, fases
from s9k_integracion.recursos import Coordinador, Ollama


def _coord(tmp_path, cargados):
    estado = {"v": cargados}

    def ollama():
        if isinstance(estado["v"], Exception):
            raise estado["v"]
        return [{"name": n} for n in estado["v"]]

    c = Coordinador(tmp_path / "cola", capacidad_mib=7000, margen_mib=0, intervalo_s=0.01, memoria=lambda: 10_000,
                    rss=lambda pids: 0, ollama=ollama, modelos_producto=("qwen2.5:7b",))
    return c, estado


def test_stanza_espera_mientras_el_modelo_del_producto_esta_cargado(tmp_path):
    c, ollama = _coord(tmp_path, ["qwen2.5:7b"])
    t = c.solicitar("stanza_coref")
    assert not c.intentar(t)
    assert "modelo_generativo_cargado" in c.motivo_llm()
    llm = c.solicitar("fase_llm")                       # D2 con Qwen ya cargado: se admite sin esperar
    assert c.intentar(llm)
    c.liberar(llm)
    ollama["v"] = ["otro-proyecto:3b"]                  # un modelo ajeno no bloquea con la regla «producto»
    assert c.intentar(t)
    c.liberar(t)
    c.bloquean_stanza = "cualquiera"                    # regla prudente: cualquiera bloquea
    t = c.solicitar("stanza_coref")
    assert not c.intentar(t)
    ollama["v"] = []
    assert c.intentar(t)


def test_sin_saber_el_estado_de_ollama_stanza_espera(tmp_path):
    c, ollama = _coord(tmp_path, ConnectionError("sin red"))
    t = c.solicitar("stanza_coref")
    assert not c.intentar(t) and c.motivo_llm().startswith("estado_de_ollama_desconocido")
    assert c.estado()["servidor_de_modelos"]["accesible"] is False


def test_fase_llm_y_stanza_se_excluyen(tmp_path):
    c, _ = _coord(tmp_path, [])
    s = c.solicitar("stanza_coref")
    assert c.intentar(s)
    llm = c.solicitar("fase_llm")
    assert not c.intentar(llm)                          # cabe en memoria, pero Stanza está viva
    c.liberar(s)
    assert c.intentar(llm)
    s2 = c.solicitar("stanza_coref")
    assert not c.intentar(s2)                           # y al revés: la fase LLM puede cargar el modelo
    est = c.estado()
    assert est["servidor_de_modelos"]["stanza_admitible"] is True and est["vigilancia"]["configurada"] is False


class OllamaFalso:
    def __init__(self, expira_en: float | None) -> None:
        self.expira_en, self.liberados = expira_en, []

    def cargados(self):
        if self.expira_en is None:
            return []
        iso = datetime.fromtimestamp(self.expira_en, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "123+00:00"
        return [{"name": "qwen2.5:7b", "expires_at": iso}]

    def liberar(self, modelo):
        self.liberados.append(modelo)


@pytest.mark.parametrize("caso,al_inicio,otras,expira,esperado", [
    ("propio", [], False, 1000 + 300, "liberado"),
    ("estaba_cargado", ["qwen2.5:7b"], False, 1300, "cargado_antes_de_la_fase_no_se_toca"),
    ("otra_fase", [], True, 1300, "otra_fase_llm_activa"),
    ("uso_ajeno_posterior", [], False, 1000 + 300 + 120, "uso_posterior_ajeno_se_espera_al_vencimiento"),
    ("sin_datos", None, False, 1300, "sin_datos_suficientes_se_espera_al_vencimiento"),
])
def test_solo_se_libera_el_modelo_que_cargo_el_trabajo(caso, al_inicio, otras, expira, esperado):
    o = OllamaFalso(expira)
    r = fases.liberar_si_propio(o, "qwen2.5:7b", presente_al_inicio=al_inicio, fin_ultima_llamada=1000.0,
                                keep_alive_s=300, otras_fases_llm=otras)
    assert r == esperado and o.liberados == (["qwen2.5:7b"] if esperado == "liberado" else [])


def test_la_liberacion_usa_la_interfaz_oficial_sin_generar(ollama):
    ollama.programar({"model": "qwen2.5:7b", "done": True, "done_reason": "unload"})
    Ollama(ollama.url).liberar("qwen2.5:7b")
    assert ollama.peticiones == [{"ruta": "/api/generate", "cuerpo": {"model": "qwen2.5:7b", "keep_alive": 0}}]


def _docs(tmp_path):
    a = tmp_path / "a.txt"
    a.write_text("Ana vive en Roma. Ana es pintora.\n\nLuis viaja a Lisboa.", encoding="utf-8")
    return ["--documento", f"docs/a.txt={a}"]


def test_dos_fases_sin_stanza_en_la_segunda_reanudacion_y_limpieza(tmp_path, monkeypatch):
    for v in ("S9K_OLLAMA_URL", "S9K_E5_DIR", "S9K_ENGINE_SRC", "S9K_VENTANA_MAX"):
        monkeypatch.delenv(v, raising=False)
    registro = tmp_path / "registro.json"
    monkeypatch.setenv("S9K_DOBLE_REGISTRO", str(registro))
    monkeypatch.setenv("S9K_STANZA_DIR", str(tmp_path))
    almacen = tmp_path / "almacen"
    base = ["--boveda", "boveda-a", *_docs(tmp_path), "--simulado", "--motor", "motor_doble_fases:crear_motor",
            "--almacen", str(almacen)]
    assert comprobacion._main(base + ["--fase", "analisis", "--resultados", str(tmp_path / "f1")]) == 0
    r1 = json.loads((tmp_path / "f1" / "resumen.json").read_text())
    assert [g["estado"] for g in r1["grupos"]] == ["analizado"] and json.loads(registro.read_text())["liberaciones"] == 1
    n_stanza = json.loads(registro.read_text())["analisis_stanza"]
    # Reanudación: el grupo ya analizado no se vuelve a analizar.
    monkeypatch.setenv("S9K_STANZA_DIR", str(tmp_path))
    assert comprobacion._main(base + ["--fase", "analisis", "--resultados", str(tmp_path / "f1b")]) == 0
    r1b = json.loads((tmp_path / "f1b" / "resumen.json").read_text())
    assert [g["estado"] for g in r1b["grupos"]] == ["reutilizado"]
    assert json.loads(registro.read_text())["analisis_stanza"] == n_stanza
    # Fase 2: sin Stanza (la propia comprobación retira S9K_STANZA_DIR) y con el análisis guardado.
    monkeypatch.setenv("S9K_STANZA_DIR", str(tmp_path))
    assert comprobacion._main(base + ["--fase", "llm", "--resultados", str(tmp_path / "f2"),
                                      "--retener-intermedios-s", "3600"]) == 0
    reg = json.loads(registro.read_text())
    assert reg["usos_precalculado"] == 1 and reg["analisis_stanza"] == n_stanza
    assert reg["motores_con_stanza"] == 2                 # las dos fases 1; la fase 2 no pudo ni construirlo
    r2 = json.loads((tmp_path / "f2" / "resumen.json").read_text())
    assert r2["estado_trabajo"] == "completo" and r2["cierre_fase_llm"]["intermedios"] == "marcados"
    assert fases.limpiar(tmp_path, ahora=0) == [] and almacen.exists()          # aún no ha vencido
    assert fases.limpiar(tmp_path, ahora=10**12) == ["almacen"] and not almacen.exists()


def test_fase_llm_sin_analisis_se_niega_sin_procesar(tmp_path, monkeypatch):
    for v in ("S9K_OLLAMA_URL", "S9K_E5_DIR", "S9K_ENGINE_SRC", "S9K_VENTANA_MAX", "S9K_DOBLE_REGISTRO"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("S9K_STANZA_DIR", str(tmp_path))
    almacen = tmp_path / "almacen"
    base = ["--boveda", "boveda-a", *_docs(tmp_path), "--simulado", "--motor", "motor_doble_fases:crear_motor",
            "--almacen", str(almacen)]
    with pytest.raises(comprobacion.AnalisisAusente, match="falta el análisis de la fase 1"):
        comprobacion._main(base + ["--fase", "llm", "--resultados", str(tmp_path / "f2")])
    assert not (tmp_path / "f2" / "lote_fase1.json").exists() and not (tmp_path / "f2" / "resumen.json").exists()


def test_cerrar_almacen_borra_marca_o_conserva(tmp_path):
    for n, ret, esperado in (("a", 0, "borrados"), ("b", 60, "marcados"), ("c", -1, "conservados")):
        d = tmp_path / n
        d.mkdir()
        assert fases.cerrar_almacen(d, ret, ahora=100) == esperado
    assert not (tmp_path / "a").exists() and (tmp_path / "b" / fases.MARCA_COMPLETADO).exists()
    assert fases.limpiar(tmp_path, ahora=159) == [] and fases.limpiar(tmp_path, ahora=160) == ["b"]
    assert (tmp_path / "c").exists()                     # sin marca nunca se borra
    # Un trabajo que no terminó bien conserva sus intermedios (la continuación los necesita), sea cual sea la retención.
    import argparse
    for estado in ("parcial_continuable", "parcial", "fallido", "no_iniciada"):
        d = tmp_path / estado
        d.mkdir()
        (d / "analisis.json").write_text("{}")
        a = argparse.Namespace(liberar_llm=False, simulado=True, almacen=d, retener_intermedios_s=0, modelo="m",
                               keep_alive="0")
        assert fases.tras_fase_llm(a, estado, None, None, otras_fases_llm=False)["intermedios"] == "conservados_para_continuar"
        assert (d / "analisis.json").exists() and not (d / fases.MARCA_COMPLETADO).exists()


def test_orquestador_reanuda_solo_tras_una_interrupcion_real_sin_repetir(tmp_path, monkeypatch):
    """Parte D en pequeño: SIGKILL a mitad de la fase 2; el orquestador la relanza sin intervención, la fase 1
    no se repite y las respuestas del grupo ya hecho se reutilizan."""
    from s9k_integracion.recursos import Coordinador
    raiz = Path(__file__).resolve().parents[2]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(raiz / "contracts"), str(raiz / "integration"),
                                                       str(raiz / "integration" / "tests")]))
    for v in ("S9K_OLLAMA_URL", "S9K_E5_DIR", "S9K_ENGINE_SRC", "S9K_VENTANA_MAX", "S9K_RECURSOS_DIR"):
        monkeypatch.delenv(v, raising=False)
    registro = tmp_path / "registro.json"
    monkeypatch.setenv("S9K_DOBLE_REGISTRO", str(registro))
    monkeypatch.setenv("S9K_STANZA_DIR", str(tmp_path))
    monkeypatch.setenv("S9K_DOBLE_INTERRUMPIR_MARCA", str(tmp_path / "interrumpido"))
    monkeypatch.setenv("S9K_DOBLE_INTERRUMPIR_TRAS", "1")
    b = tmp_path / "b.txt"
    b.write_text("Luis viaja a Lisboa con Ana.", encoding="utf-8")
    opciones = ["--boveda", "boveda-a", *_docs(tmp_path), "--documento", f"docs/b.txt={b}", "--simulado",
                "--motor", "motor_doble_fases:crear_motor"]
    coord = Coordinador(tmp_path / "cola", intervalo_s=0.05)
    sin = fases.orquestar(coord, opciones, almacen=tmp_path / "almacen0", resultados=tmp_path / "res0",
                          reintentos=0, pausa_reintento_s=0)
    assert sin["estado"] == "fase2_sin_terminar" and len(sin["intentos"]) == 2   # sin reintentos no se da por bueno
    (tmp_path / "interrumpido").unlink()
    registro.unlink()
    inf = fases.orquestar(coord, opciones, almacen=tmp_path / "almacen", resultados=tmp_path / "res",
                          reintentos=2, pausa_reintento_s=0)
    assert inf["estado"] == "completo"
    assert [(x["fase"], x["intento"]) for x in inf["intentos"]] == [("fase1", 0), ("fase2", 0), ("fase2", 1)]
    assert inf["intentos"][1]["rc"] != 0 and (tmp_path / "interrumpido").exists()
    reg = json.loads(registro.read_text())
    assert reg["motores_con_stanza"] == 1                         # la fase 1 no se repite
    r2 = inf["fase2"]["resumen"]
    assert r2["estado_trabajo"] == "completo" and r2["punto_de_control"]["reutilizadas"] > 0
    assert r2["cierre_fase_llm"]["liberar_llm"] is True
    assert r2["tiempos"]["documental"]["procesamiento_documental_s"] >= 0 and r2["memoria"]["rss_pico_proceso_mib"] > 0


def test_d1_y_d2_por_separado_d2_sin_stanza_reanuda_y_sin_analisis_se_niega(tmp_path, monkeypatch):
    """Parte D en dos pasos: D1 (análisis) antes de cargar el modelo; D2 (LLM) sin Stanza, con SIGKILL y
    reanudación, sin descargar el modelo al terminar. D2 sin D1 se niega en el acto, sin reintentos."""
    raiz = Path(__file__).resolve().parents[2]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(raiz / "contracts"), str(raiz / "integration"),
                                                       str(raiz / "integration" / "tests")]))
    for v in ("S9K_OLLAMA_URL", "S9K_E5_DIR", "S9K_ENGINE_SRC", "S9K_VENTANA_MAX", "S9K_RECURSOS_DIR"):
        monkeypatch.delenv(v, raising=False)
    registro = tmp_path / "registro.json"
    monkeypatch.setenv("S9K_DOBLE_REGISTRO", str(registro))
    monkeypatch.setenv("S9K_STANZA_DIR", str(tmp_path))
    monkeypatch.setenv("S9K_DOBLE_INTERRUMPIR_MARCA", str(tmp_path / "interrumpido"))
    monkeypatch.setenv("S9K_DOBLE_INTERRUMPIR_TRAS", "1")
    b = tmp_path / "b.txt"
    b.write_text("Luis viaja a Lisboa con Ana.", encoding="utf-8")
    opciones = ["--boveda", "boveda-a", *_docs(tmp_path), "--documento", f"docs/b.txt={b}", "--simulado",
                "--motor", "motor_doble_fases:crear_motor"]
    coord = Coordinador(tmp_path / "cola", intervalo_s=0.05)
    kw = dict(almacen=tmp_path / "almacen", reintentos=2, pausa_reintento_s=0)
    sin = fases.orquestar(coord, opciones, resultados=tmp_path / "d2-sin-d1", solo_fase="llm", **kw)
    assert sin["estado"] == "fase2_sin_analisis_de_fase1"
    assert [(x["fase"], x["rc"]) for x in sin["intentos"]] == [("fase2", fases.SALIDA_SIN_ANALISIS)]
    assert not registro.exists() and not (tmp_path / "interrumpido").exists()
    d1 = fases.orquestar(coord, opciones, resultados=tmp_path / "d1", solo_fase="analisis", **kw)
    assert d1["estado"] == "completo" and [x["fase"] for x in d1["intentos"]] == ["fase1"]
    assert json.loads(registro.read_text()) == {"motores_con_stanza": 1, "analisis_stanza": 2, "liberaciones": 1}
    d2 = fases.orquestar(coord, opciones, resultados=tmp_path / "d2", solo_fase="llm", liberar_llm=False, **kw)
    assert d2["estado"] == "completo" and [(x["fase"], x["intento"]) for x in d2["intentos"]] == [("fase2", 0), ("fase2", 1)]
    assert d2["intentos"][0]["rc"] != 0 and (tmp_path / "interrumpido").exists()
    reg = json.loads(registro.read_text())
    assert reg["motores_con_stanza"] == 1 and reg["analisis_stanza"] == 2      # D2 no cargó ni usó Stanza
    r2 = d2["fase2"]["resumen"]
    assert r2["estado_trabajo"] == "completo" and r2["punto_de_control"]["reutilizadas"] > 0
    assert r2["cierre_fase_llm"]["liberar_llm"] is False


def _esperar_fichero(ruta, plazo_s=60.0):
    import time
    fin = time.monotonic() + plazo_s
    while not ruta.exists():
        assert time.monotonic() < fin, f"no apareció {ruta.name}"
        time.sleep(0.05)


def test_d1_se_aborta_si_la_guarda_deniega_y_d2_se_pausa_con_sigterm(tmp_path, monkeypatch):
    """D1: la guarda se consulta durante Stanza; si deniega, el proceso se aborta y lo analizado se conserva.
    D2: SIGTERM cierra la petición en curso enseguida, conserva lo completado y sale en pausa (sin reintentos)."""
    import signal
    import threading
    import time
    raiz = Path(__file__).resolve().parents[2]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(raiz / "contracts"), str(raiz / "integration"),
                                                       str(raiz / "integration" / "tests")]))
    for v in ("S9K_OLLAMA_URL", "S9K_E5_DIR", "S9K_ENGINE_SRC", "S9K_VENTANA_MAX", "S9K_RECURSOS_DIR"):
        monkeypatch.delenv(v, raising=False)
    registro, permiso, lento = tmp_path / "registro.json", tmp_path / "permiso", tmp_path / "lento"
    permiso.write_text("")
    monkeypatch.setenv("S9K_DOBLE_REGISTRO", str(registro))
    monkeypatch.setenv("S9K_STANZA_DIR", str(tmp_path))
    monkeypatch.setenv("S9K_IA_GUARDA_CMD", f"test -e {permiso}")
    monkeypatch.setenv("S9K_DOBLE_ANALISIS_LENTO_MARCA", str(lento))
    b = tmp_path / "b.txt"
    b.write_text("Luis viaja a Lisboa con Ana.", encoding="utf-8")
    opciones = ["--boveda", "boveda-a", *_docs(tmp_path), "--documento", f"docs/b.txt={b}", "--simulado",
                "--motor", "motor_doble_fases:crear_motor"]
    coord = Coordinador(tmp_path / "cola", intervalo_s=0.05)
    kw = dict(almacen=tmp_path / "almacen", reintentos=2, pausa_reintento_s=0, intervalo_guarda_s=0.2)

    def denegar():
        _esperar_fichero(lento)
        permiso.unlink()
    threading.Thread(target=denegar, daemon=True).start()
    t0 = time.monotonic()
    d1 = fases.orquestar(coord, opciones, resultados=tmp_path / "d1", solo_fase="analisis", **kw)
    assert d1["estado"] == "fase1_pausada_por_guarda" and time.monotonic() - t0 < 30
    assert [x["rc"] for x in d1["intentos"]] == [fases.SALIDA_ABORTADA_POR_VIGIA]       # sin reintentos
    pid = int(lento.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)                                                                   # Stanza ya no vive
    permiso.write_text("")
    d1b = fases.orquestar(coord, opciones, resultados=tmp_path / "d1b", solo_fase="analisis", **kw)
    assert d1b["estado"] == "completo"
    assert [g["estado"] for g in d1b["fase1"]["resumen"]["grupos"]] == ["reutilizado", "analizado"]

    monkeypatch.setenv("S9K_DOBLE_INTERRUMPIR_MARCA", str(tmp_path / "en-curso"))
    monkeypatch.setenv("S9K_DOBLE_INTERRUMPIR_TRAS", "1")
    monkeypatch.setenv("S9K_DOBLE_INTERRUMPIR_MODO", "colgar")
    enviado = {}

    def terminar():
        _esperar_fichero(tmp_path / "en-curso")
        enviado["t"] = time.monotonic()
        os.kill(int((tmp_path / "d2" / "fase2.pid").read_text()), signal.SIGTERM)
    threading.Thread(target=terminar, daemon=True).start()
    d2 = fases.orquestar(coord, opciones, resultados=tmp_path / "d2", solo_fase="llm", **kw)
    assert d2["estado"] == "fase2_pausada" and time.monotonic() - enviado["t"] < 10
    assert [x["rc"] for x in d2["intentos"]] == [fases.SALIDA_PAUSA]
    assert json.loads((tmp_path / "d2" / "fase2" / "pausa.json").read_text())["senal"] == "SIGTERM"
    assert not (tmp_path / "d2" / "fase2.pid").exists()
    d2b = fases.orquestar(coord, opciones, resultados=tmp_path / "d2b", solo_fase="llm", **kw)
    r = d2b["fase2"]["resumen"]
    assert d2b["estado"] == "completo" and r["punto_de_control"]["reutilizadas"] > 0
    assert json.loads(registro.read_text())["motores_con_stanza"] == 2                    # solo los dos D1


def test_modo_real_sin_guarda_ni_senal_se_niega_a_empezar(tmp_path, monkeypatch, capsys):
    for v in ("S9K_IA_GUARDA_CMD", "S9K_VIGILANTE_FICHERO"):
        monkeypatch.delenv(v, raising=False)
    for fase in ("analisis", "llm"):
        rc = fases._main(["ejecutar", "--almacen", str(tmp_path / "a"), "--resultados", str(tmp_path / fase),
                          "--solo-fase", fase, "--", "--boveda", "boveda-a"])
        assert rc == 2 and not (tmp_path / fase).exists() and "sin_proteccion" in capsys.readouterr().err
    assert fases.sin_proteccion(["--simulado"]) is None
    monkeypatch.setenv("S9K_VIGILANTE_FICHERO", str(tmp_path / "senal.json"))
    assert fases.sin_proteccion([]) is None
    monkeypatch.delenv("S9K_VIGILANTE_FICHERO")
    monkeypatch.setenv("S9K_IA_GUARDA_CMD", "true")
    assert fases.sin_proteccion([]) is None


def test_ambito_y_clasificacion_separan_lo_reutilizable(tmp_path):
    """1.2.0: el análisis guardado y el punto de control de respuestas no se reutilizan con otro ámbito
    u otra clasificación; los fragmentos declaran siempre su ámbito (la raíz por defecto)."""
    from s9k_contrato.comun import AmbitoRef
    from s9k_contrato.ids import ambito_raiz, derive_id, sha256_de
    from s9k_contrato.proveedores import ProviderConfig
    from s9k_contrato.proveedores import GenerationRequest
    from s9k_integracion.documentos import leer_texto
    from s9k_integracion.fragmentacion import fragmentar
    from s9k_integracion.trazas import RespuestasPersistentes
    datos = "Ana vive en Bruma.".encode("utf-8")
    kw = dict(vault_id="boveda-a", vault_path="a.txt", source_hash=sha256_de(datos), document_revision=1,
              run_id=derive_id("run", "boveda-a", "r"), job_id=derive_id("job", "boveda-a", "j"),
              config_snapshot_id="cfg:" + "0" * 32)
    doc = leer_texto(datos, nombre="a.txt")
    raiz = fragmentar(doc, **kw)
    assert raiz[0].ambito.ambito_id == ambito_raiz("boveda-a") and raiz[0].visibilidad_documental is None
    general = fragmentar(doc, **kw, visibilidad_documental="general")
    partida = AmbitoRef(ambito_id=derive_id("amb", "boveda-a", "p"), nivel="partida",
                        cadena=[ambito_raiz("boveda-a"), derive_id("amb", "boveda-a", "c")])
    en_partida = fragmentar(doc, **kw, visibilidad_documental="general", ambito=partida, session_order=2)
    assert en_partida[0].session_order == 2 and en_partida[0].chunk_id == raiz[0].chunk_id
    claves = {fases.Almacen.clave(cs, 3, True) for cs in (raiz, general, en_partida)}
    assert len(claves) == 3
    cfg = ProviderConfig(provider_id="local", kind="ollama", local=True, capabilities=["generacion"], model="m")
    req = GenerationRequest(prompt="hola", privacy="privado", max_tokens=10)
    a = RespuestasPersistentes(tmp_path / "r", [(ambito_raiz("boveda-a"), "general")])
    b = RespuestasPersistentes(tmp_path / "r", [(partida.ambito_id, "general")])
    c = RespuestasPersistentes(tmp_path / "r", [(ambito_raiz("boveda-a"), "director")])
    assert len({a.clave(cfg, req), b.clave(cfg, req), c.clave(cfg, req)}) == 3


def test_nivel_de_candidata_y_contexto_de_ambito_del_lote(tmp_path):
    """1.2.0: la candidata toma el nivel más permisivo de sus evidencias solo si es comparable con todas y
    todas están clasificadas; el lote no mezcla ámbitos y su nivel es el más restrictivo."""
    from s9k_contrato.ids import derive_id, sha256_de
    from s9k_integracion.documentos import leer_texto
    from s9k_integracion.fragmentacion import fragmentar
    N = comprobacion.nivel_mas_permisivo
    assert N(["partida", "secreto"]) == "partida" and N(["general"]) == "general"
    assert N(["partida", None]) is None and N([]) is None and N(["referencia", "usuario"]) is None
    datos = "Ana vive en Bruma.".encode("utf-8")
    kw = dict(vault_id="boveda-a", vault_path="a.txt", source_hash=sha256_de(datos), document_revision=1,
              run_id=derive_id("run", "boveda-a", "r"), job_id=derive_id("job", "boveda-a", "j"),
              config_snapshot_id="cfg:" + "0" * 32)
    doc = leer_texto(datos, nombre="a.txt")
    g = fragmentar(doc, **kw, visibilidad_documental="general")
    d = fragmentar(doc, **kw, visibilidad_documental="director")
    amb, nivel = comprobacion.contexto_de_ambito(g + d)
    assert amb == g[0].ambito and nivel == "director"
    assert comprobacion.contexto_de_ambito(g + fragmentar(doc, **kw))[1] == "pendiente_clasificacion"
    from s9k_contrato.comun import AmbitoRef
    from s9k_contrato.ids import ambito_raiz
    otro = AmbitoRef(ambito_id=derive_id("amb", "boveda-a", "p"), nivel="partida",
                     cadena=[ambito_raiz("boveda-a")])
    with pytest.raises(Exception, match="AISLAMIENTO_AMBITO"):
        comprobacion.contexto_de_ambito(g + fragmentar(doc, **kw, ambito=otro))
    # El mismo ámbito con otra cadena tampoco se junta en un lote.
    en_otro = fragmentar(doc, **kw, ambito=otro)
    otra_cadena = otro.model_copy(update={"cadena": [*otro.cadena, otro.ambito_id]})
    with pytest.raises(Exception, match="AISLAMIENTO_AMBITO"):
        comprobacion.contexto_de_ambito(en_otro + [c.model_copy(update={"ambito": otra_cadena}) for c in en_otro])


def test_vigia_de_stanza_consulta_sin_pausa_y_aborta_en_cuanto_deniega(tmp_path):
    """La consulta siguiente empieza en cuanto termina la anterior: la demora desde el bloqueo hasta el aborto
    es como mucho la consulta en curso más la siguiente (aquí 0,3 s cada una), no un intervalo fijo."""
    import inspect
    import subprocess
    import sys
    import time
    from s9k_integracion import recursos
    assert inspect.signature(fases.orquestar).parameters["intervalo_guarda_s"].default == 0.0
    hijo = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    t0 = time.monotonic()
    bloqueo, consultas = t0 + 1.0, []

    def vigia():
        consultas.append(time.monotonic())
        time.sleep(0.3)                                   # lo que tarda la guarda
        return "guarda_denegada" if time.monotonic() >= bloqueo else None
    try:
        rc = recursos._esperar_vigilando(hijo, vigia, intervalo_s=0.0, gracia_s=5.0, espaciado_min_s=0.0)
    finally:
        hijo.kill()
    demora = time.monotonic() - bloqueo
    assert rc == recursos.SALIDA_ABORTADA_POR_VIGIA and hijo.poll() is not None
    assert demora < 0.3 + 0.3 + 0.5 and len(consultas) >= 3
