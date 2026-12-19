# -*- coding: utf-8 -*-
"""El extractor SEMANTICO (Ollama) en la ingesta REAL, no solo en el benchmark.

QUE DEFIENDE
------------
Medido en el host: un PDF de un juego sin perfil y con el glosario vacio daba
`INGEST_OK`, 100 episodios y 0 menciones (`SIN_GLOSARIO`): el handler de la
cola (`jobs/handlers/ingest_v3.py` -> `run_ingest`) no le pasaba nunca un
cliente de Ollama a la cadena, asi que el extractor semantico --el mismo motor
que mide `docs/v3/12`-- solo existia en el benchmark.

  1. Con `S9K_OLLAMA_URL` en el entorno del worker, los candidatos del modelo
     LLEGAN a la cola de revision, con su proveedor y su modelo en la
     procedencia, y nada se escribe.
  2. Con Ollama CAIDO la ingesta ni se cuelga ni da un cero mudo: el primer
     fallo abre el circuito (una sola llamada aunque haya reintentos y varios
     episodios), el acuse declara `OLLAMA_NO_DISPONIBLE` y el determinista
     sigue con su parte.
  3. Cada llamada se acota al presupuesto que queda (fraccion del plazo del
     trabajo) y al techo de la politica de proveedores; agotado, no se llama.
  4. Sin la variable, la llamada al nucleo es EXACTAMENTE la de siempre.
  5. `SIN_GLOSARIO` deja de explicar el desenlace con el semantico activo,
     pero se sigue publicando.

Nada de esto toca la red: el transporte de Ollama se sustituye en su unico
punto (`ollama_client._urllib_transport`), y las llamadas se cuentan en un
fichero porque la corrida ocurre en un PROCESO HIJO (`jobs/limites.py`).
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

_APP_DIR = Path(__file__).resolve().parents[1]
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

from jobs import semantica  # noqa: E402
from jobs.handlers import ingest_v3  # noqa: E402
from knowledge_v3.extraction import ollama_client as oc  # noqa: E402
from knowledge_v3.extraction.ollama_client import OllamaConfig, OllamaUnavailable  # noqa: E402
from knowledge_v3.extraction.ontology_prompt import TEMPORAL_SOBRE_PREFIJO  # noqa: E402

FRASE = "Ilaria Vandreth dirigió la Casa del Ciervo"
MODELO = "modelo-de-prueba"

#: Lo que «contesta» el modelo: dos menciones y una relacion, citando el texto.
PAYLOAD = {
    "mentions": [
        {"local_ref": "m1", "surface": "Ilaria Vandreth",
         "type_candidates": [{"type": "Character", "confidence": 0.8}],
         "evidence_quote": FRASE},
        {"local_ref": "m2", "surface": "Casa del Ciervo",
         "type_candidates": [{"type": "Faction", "confidence": 0.8}],
         "evidence_quote": FRASE},
    ],
    "claims": [
        {"subject_ref": "m1", "object_ref": "m2",
         "relation_phrase": "dirigió la Casa del Ciervo",
         "predicate_candidates": [{"predicate": "LEADS", "confidence": 0.9},
                                  {"predicate": "MEMBER_OF", "confidence": 0.25}],
         "direction_candidates": [{"direction": "SUBJECT_TO_OBJECT", "confidence": 0.9}],
         "evidence_quote": FRASE, "negated": False, "epistemic_status": "ASSERTED",
         "temporal_expressions": [], "temporal_resolution_required": False},
    ],
    "abstentions": [],
}
RESPUESTA_TEMPORAL = {"temporal_expressions": [], "still_ambiguous": True}


# ---------------------------------------------------------------------------
# Andamiaje: un grafo vacio que responde, un juego SIN glosario y un contador
# de llamadas que se ve desde el proceso de la prueba.
# ---------------------------------------------------------------------------
class _Sesion:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, *args, **kwargs):
        return []


class _GrafoVacio:
    def session(self, **kwargs):
        return _Sesion()

    def verify_connectivity(self):
        return None

    def close(self):
        return None


class _Llamadas:
    """Llamadas al transporte de Ollama, apuntadas en un fichero (el hijo las hace)."""

    def __init__(self, ruta: Path):
        self.ruta = ruta

    def apunta(self, timeout: float) -> None:
        with open(self.ruta, "a", encoding="utf-8") as f:
            f.write(json.dumps({"timeout": timeout}) + "\n")

    def todas(self) -> list:
        if not self.ruta.exists():
            return []
        return [json.loads(l) for l in self.ruta.read_text(encoding="utf-8").splitlines() if l]


@pytest.fixture
def juego_sin_glosario(tmp_path, monkeypatch):
    """Boveda plana: un perfil NEUTRO (sin alias, ni titulos, ni facciones) y su fuente."""
    monkeypatch.setattr(ingest_v3, "_driver_de_observacion", lambda: _GrafoVacio())
    for var in ("S9K_OLLAMA_URL", "S9K_OLLAMA_MODEL", "S9K_OLLAMA_TIMEOUT",
                "S9K_OLLAMA_RETRIES", "S9K_VAULT_ROOT", "S9K_INGEST_MAX_SECONDS"):
        monkeypatch.delenv(var, raising=False)
    carpeta = tmp_path / "ws-semantica"
    carpeta.mkdir()
    perfil = carpeta / "perfil-operador.json"
    perfil.write_text(json.dumps(ingest_v3._perfil_por_defecto("ws-semantica")),
                      encoding="utf-8")
    fuente = carpeta / "cronica.md"
    # Una seccion por frase: los parrafos de una misma seccion viajan juntos al
    # modelo (`multimodal.agrupacion`) y aqui hacen falta VARIOS episodios.
    fuente.write_text(
        "# Cronica\n\n## La casa\n\n" + FRASE + ".\n\n"
        "## La noche\n\nLa lluvia cayo toda la noche.\n\n"
        "## El camino\n\nNadie salio al camino.\n", encoding="utf-8")
    return {"source_path": str(fuente), "profile_path": str(perfil)}


def _con_ollama(monkeypatch, tmp_path, transporte, **extra) -> _Llamadas:
    llamadas = _Llamadas(tmp_path / "llamadas-ollama.jsonl")

    def contado(url, payload, timeout):
        llamadas.apunta(timeout)
        return transporte(url, payload, timeout)

    monkeypatch.setattr(oc, "_urllib_transport", contado)
    monkeypatch.setenv("S9K_OLLAMA_URL", "http://ollama.example.invalid:11434")
    monkeypatch.setenv("S9K_OLLAMA_MODEL", MODELO)
    for clave, valor in extra.items():
        monkeypatch.setenv(clave, valor)
    return llamadas


def _modelo_que_contesta(url, payload, timeout):
    if TEMPORAL_SOBRE_PREFIJO in payload["prompt"]:
        return {"response": json.dumps(RESPUESTA_TEMPORAL), "model": payload["model"]}
    return {"response": json.dumps(PAYLOAD, ensure_ascii=False), "model": payload["model"]}


def _items_exportados() -> list:
    import os

    raiz = Path(os.environ["S9K_V3_REVIEW_PROPOSALS_DIR"])
    items: list = []
    for p in sorted(raiz.glob("*.json")) if raiz.is_dir() else []:
        items.extend(json.loads(p.read_text(encoding="utf-8")).get("items") or [])
    return items


# ===========================================================================
# 1. Los candidatos del modelo llegan a la cola de revision
# ===========================================================================

def test_con_ollama_los_candidatos_del_modelo_llegan_a_la_cola_de_revision(
        juego_sin_glosario, monkeypatch, tmp_path):
    _con_ollama(monkeypatch, tmp_path, _modelo_que_contesta)
    r = ingest_v3.handle_ingest_v3(juego_sin_glosario, job_id="job-semantica-ok")

    decl = r["resumen"].get("extractor_semantico") or {}
    assert decl.get("llamadas", 0) >= 1, (
        "SEMANTICO SIN CABLEAR: con S9K_OLLAMA_URL el nucleo no llamo a Ollama (%s)" % decl)
    assert decl["proveedor"] == "ollama" and decl["modelo"] == MODELO, decl
    assert decl["disponible"] is True, decl
    assert r["resumen"]["menciones"] >= 2, (
        "SEMANTICO SIN CABLEAR: sin glosario, las menciones del modelo no llegaron (%s)"
        % r["resumen"])
    items = _items_exportados()
    assert items, "SEMANTICO SIN CABLEAR: el modelo propuso y la cola de revision esta vacia"
    assert r["resumen"]["propuestas_de_revision"] == len(items), r["resumen"]
    for item in items:
        procedencia = item["provenance"]
        assert "ollama" in procedencia["providers"], procedencia
        assert MODELO in procedencia["models"], procedencia
        assert item["engine_decision"]["decision"] != "ACCEPT", (
            "lo semantico se acepto solo: %s" % item["engine_decision"])
    origen = r["resumen"]["origen_de_las_propuestas"]
    assert any(k.startswith("ollama · %s" % MODELO) for k in origen), origen
    assert r["resumen"]["escritura"] == "NO (simulacion)"


def test_el_consumo_del_modelo_queda_en_el_resultado_sin_texto_del_documento(
        juego_sin_glosario, monkeypatch, tmp_path):
    def con_contadores(url, payload, timeout):
        return {**_modelo_que_contesta(url, payload, timeout), "done_reason": "stop",
                "prompt_eval_count": 100, "eval_count": 20, "load_duration": 5_000_000,
                "prompt_eval_duration": 3_000_000_000, "eval_duration": 2_000_000_000}

    _con_ollama(monkeypatch, tmp_path, con_contadores)
    r = ingest_v3.handle_ingest_v3(juego_sin_glosario, job_id="job-semantica-consumo")
    uso = r["resumen"]["uso_del_modelo"]
    n = uso["llamadas"]
    assert n >= 1 and n == r["resumen"]["extractor_semantico"]["llamadas"], uso
    assert uso["tokens_prompt_evaluados"] == 100 * n and uso["tokens_generados"] == 20 * n
    assert uso["prompt_eval_ms"] == 3000 * n and uso["eval_ms"] == 2000 * n
    assert uso["fin"] == {"stop": n} and uso["errores"] == {}
    assert len(uso["contextos"]) <= 1, "CONTEXTO OSCILANTE: %s" % uso["contextos"]
    assert isinstance(r["resumen"]["diagnosticos_por_codigo"], dict)
    publicado = json.dumps([uso, r["resumen"]["diagnosticos_por_codigo"]], ensure_ascii=False)
    for prohibido in ("Ilaria", "Ciervo", "ollama.example"):
        assert prohibido not in publicado, publicado


def _propuestas_con_contexto(job_id: str, visibilidad: str) -> list:
    """Lo exportado, con la forma en que lo carga el visor (`load_proposals`)."""
    import os

    propuestas: list = []
    for p in sorted(Path(os.environ["S9K_V3_REVIEW_PROPOSALS_DIR"]).glob("*.json")):
        sobre = json.loads(p.read_text(encoding="utf-8"))
        contexto = {**sobre["plan_context"], "visibility": visibilidad}
        for item in [*(sobre.get("items") or ()), *(sobre.get("accepted_items") or ())]:
            propuestas.append({**item, "package_runs": [job_id],
                               "plan_context_by_run": {job_id: contexto}})
    return propuestas


def test_un_hecho_citado_de_un_juego_vacio_lo_incorpora_la_politica(
        juego_sin_glosario, monkeypatch, tmp_path):
    """El recorrido de verdad: modelo local, sin glosario y con el grafo vacio.

    Antes, TODO lo del extractor semantico acababa en revision humana.
    """
    from knowledge_v3 import aceptacion

    _con_ollama(monkeypatch, tmp_path, _modelo_que_contesta)
    ingest_v3.handle_ingest_v3(juego_sin_glosario, job_id="job-semantica-c7")
    resultado = aceptacion.clasificar_corrida(
        _propuestas_con_contexto("job-semantica-c7", "player"), "job-semantica-c7",
        visibilidad_de_la_ruta="player")
    aceptadas = resultado.por_veredicto(aceptacion.ACEPTAR_AUTO)
    assert aceptadas, "TODO A REVISION: %s" % [
        (c.veredicto, c.grupo, c.motivos) for c in resultado.clasificaciones]
    assert sorted(resultado.altas_aprobadas.values()) == ["Character", "Faction"], (
        resultado.altas_aprobadas)


def test_con_ollama_sin_glosario_se_sigue_declarando_pero_no_decide_el_desenlace(
        juego_sin_glosario, monkeypatch, tmp_path):
    _con_ollama(monkeypatch, tmp_path, _modelo_que_contesta)
    r = ingest_v3.handle_ingest_v3(juego_sin_glosario, job_id="job-semantica-glosario")
    assert "SIN_GLOSARIO" in r["carencias"], r["carencias"]
    assert "OLLAMA_NO_DISPONIBLE" not in r["carencias"], r["carencias"]
    assert r["code"] == "INGEST_OK", r


# ===========================================================================
# 2. Ollama caido: declarado, sin colgarse y sin reintentar por episodio
# ===========================================================================

def _caido(url, payload, timeout):
    # Como el transporte real ante un plazo vencido: espera lo que se le deja
    # (acotado) y falla.
    time.sleep(min(float(timeout), 0.2))
    raise TimeoutError("timed out")


def test_ollama_caido_se_declara_y_la_corrida_sigue_sin_colgarse(
        juego_sin_glosario, monkeypatch, tmp_path):
    llamadas = _con_ollama(monkeypatch, tmp_path, _caido, S9K_OLLAMA_RETRIES="2",
                           S9K_OLLAMA_TIMEOUT="1")
    inicio = time.monotonic()
    r = ingest_v3.handle_ingest_v3(juego_sin_glosario, job_id="job-semantica-caido")
    duracion = time.monotonic() - inicio

    assert "OLLAMA_NO_DISPONIBLE" in r["carencias"], (
        "OLLAMA CALLADO: Ollama no contesto y el acuse no lo dice (%s)" % r["carencias"])
    hechas = llamadas.todas()
    # Tres intentos (RETRIES=2) del PRIMER episodio = el umbral: el circuito se
    # abre ahi y ningun episodio posterior vuelve a llamar.
    assert len(hechas) == semantica.UMBRAL_DE_FALLOS_SEGUIDOS, (
        "OLLAMA REINTENTADO: con el circuito abierto se le volvio a llamar %d veces "
        "(reintentos x episodios)" % len(hechas))
    decl = r["resumen"]["extractor_semantico"]
    assert decl["disponible"] is False and decl["motivo"] == semantica.SIN_RESPUESTA, decl
    assert all(h["timeout"] <= 1 for h in hechas), hechas
    assert r["ok"] is True and r["resumen"]["episodios"] >= 1, r["resumen"]
    # Ni un `PROVIDER_UNAVAILABLE` convertido en propuesta: caerse no es contenido.
    assert _items_exportados() == [], "un Ollama caido lleno la cola de abstenciones"
    assert duracion < 30, duracion


# ===========================================================================
# 3. Presupuesto y techo por llamada
# ===========================================================================

class _Reloj:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_cada_llamada_se_acota_al_presupuesto_y_agotado_no_se_llama():
    reloj = _Reloj()
    vistos: list = []

    def transporte(url, payload, timeout):
        vistos.append(timeout)
        return {"response": "{}", "model": "m"}

    carril = semantica.CarrilSemantico(
        OllamaConfig(url="http://ollama.example.invalid:11434", model="m", timeout=300),
        presupuesto_s=10, transporte=transporte, reloj=reloj, techo_por_llamada_s=300)
    carril.cliente.generate("hola")
    assert vistos == [10], "LLAMADA SIN ACOTAR: %s" % vistos
    reloj.t += 4
    carril.cliente.generate("hola")
    assert vistos[-1] == 6, vistos
    reloj.t += 7
    with pytest.raises(OllamaUnavailable):
        carril.cliente.generate("hola")
    assert len(vistos) == 2, "se llamo con el presupuesto agotado: %s" % vistos
    assert carril.caido == semantica.PRESUPUESTO_AGOTADO
    assert carril.declaracion()["disponible"] is False


def test_el_techo_por_llamada_es_el_de_la_politica_para_el_llm_local():
    from knowledge_v3.providers.policy import RoutingPolicy, Tier

    vistos: list = []
    carril = semantica.CarrilSemantico(
        OllamaConfig(url="http://ollama.example.invalid:11434", model="m", timeout=10_000),
        presupuesto_s=100_000,
        transporte=lambda u, p, t: vistos.append(t) or {"response": "{}", "model": "m"})
    carril.cliente.generate("hola")
    assert vistos == [RoutingPolicy().timeout_for(Tier.OLLAMA)], vistos


def test_el_presupuesto_del_handler_es_una_fraccion_del_plazo_del_trabajo():
    assert 0 < semantica.FRACCION_DEL_PLAZO < 1
    # «Casi todo» el plazo (orden del operador): la mitad tiraba tiempo de LLM.
    assert semantica.FRACCION_DEL_PLAZO >= 0.85


def test_los_limites_por_defecto_son_los_ordenados():
    from jobs import limites
    from knowledge_v3.extraction.ollama_client import DEFAULT_TIMEOUT
    from knowledge_v3.providers.policy import RoutingPolicy, Tier

    assert limites.DEFECTO_SEGUNDOS == 7200
    assert DEFAULT_TIMEOUT == 900.0
    assert RoutingPolicy().timeout_for(Tier.OLLAMA) == 900


def _carril_con(transporte, umbral=3):
    return semantica.CarrilSemantico(
        OllamaConfig(url="http://ollama.example.invalid:11434", model="m", timeout=5,
                     retries=0),
        presupuesto_s=100_000, transporte=transporte, umbral_de_fallos=umbral)


def test_un_timeout_aislado_no_abre_el_circuito():
    respuestas = iter([TimeoutError(), {"response": "{}", "model": "m"}])

    def transporte(url, payload, timeout):
        r = next(respuestas)
        if isinstance(r, Exception):
            raise r
        return r

    carril = _carril_con(transporte)
    with pytest.raises(OllamaUnavailable):
        carril.cliente.generate("uno")
    assert carril.caido is None, "UN TIMEOUT AISLADO abrio el circuito"
    assert carril.fallos_seguidos == 1
    carril.cliente.generate("dos")
    assert carril.fallos_seguidos == 0, "un exito no pone la cuenta a cero"
    assert carril.declaracion()["disponible"] is True


def test_los_fallos_seguidos_abren_el_circuito_en_el_umbral():
    vistas: list = []

    def transporte(url, payload, timeout):
        vistas.append(1)
        raise TimeoutError()

    carril = _carril_con(transporte, umbral=3)
    for _ in range(2):
        with pytest.raises(OllamaUnavailable):
            carril.cliente.generate("x")
        assert carril.caido is None
    with pytest.raises(OllamaUnavailable):
        carril.cliente.generate("x")
    assert carril.caido == semantica.SIN_RESPUESTA
    with pytest.raises(OllamaUnavailable):
        carril.cliente.generate("x")
    assert len(vistas) == 3, "con el circuito abierto se siguio llamando"


def test_fallos_no_seguidos_no_abren_el_circuito():
    secuencia = iter([TimeoutError(), TimeoutError(), {"response": "{}", "model": "m"},
                      TimeoutError(), TimeoutError(), {"response": "{}", "model": "m"}])

    def transporte(url, payload, timeout):
        r = next(secuencia)
        if isinstance(r, Exception):
            raise r
        return r

    carril = _carril_con(transporte, umbral=3)
    for _ in range(2):
        for _ in range(2):
            with pytest.raises(OllamaUnavailable):
                carril.cliente.generate("x")
        carril.cliente.generate("x")
    assert carril.caido is None and carril.llamadas == 6


# ===========================================================================
# 4. Sin la variable: exactamente lo de siempre
# ===========================================================================

def test_sin_variable_no_hay_carril():
    assert semantica.carril_desde_entorno(presupuesto_s=60, env={}) is None
    assert semantica.carril_desde_entorno(presupuesto_s=60, env={"S9K_OLLAMA_URL": "  "}) is None


def test_sin_variable_la_llamada_al_nucleo_es_la_de_siempre(juego_sin_glosario, monkeypatch,
                                                            tmp_path):
    traza = tmp_path / "llamada-al-nucleo.json"

    def espia(path, **kw):
        traza.write_text(json.dumps(sorted(kw)), encoding="utf-8")
        return {"totals": {}, "run": {}, "cola_de_revision": None}

    monkeypatch.setattr(ingest_v3, "run_ingest", espia)
    r = ingest_v3.handle_ingest_v3(juego_sin_glosario, job_id="job-sin-semantica")
    claves = json.loads(traza.read_text(encoding="utf-8"))
    assert "ollama_client" not in claves, (
        "SIN VARIABLE Y CON CLIENTE: el nucleo recibio un cliente de Ollama (%s)" % claves)
    assert "extractor_semantico" not in r["resumen"], r["resumen"]
    assert "origen_de_las_propuestas" not in r["resumen"], r["resumen"]


def test_sin_variable_el_informe_no_gana_claves_y_sin_glosario_sigue_siendo_bloqueante(
        juego_sin_glosario):
    from knowledge_v3.pipeline.ingest_cli import run_ingest

    report = run_ingest(Path(juego_sin_glosario["source_path"]),
                        profile_path=Path(juego_sin_glosario["profile_path"]),
                        now="2026-12-01T10:00:00Z")
    assert "origen_de_las_propuestas" not in report
    falta = [c for c in report["carencias"] if c["code"] == "SIN_GLOSARIO"]
    assert falta and "bloqueante" not in falta[0], falta
    assert report["run"]["provider_calls"] == 0


# ===========================================================================
# 5. El desenlace con el semantico activo
# ===========================================================================

def _resumen(**kw):
    base = {"propuestas_de_revision": 0, "en_revision": 0, "menciones": 3, "afirmaciones": 0}
    base.update(kw)
    return base


# ===========================================================================
# 6. Carril B: con la cola del worker, la ingesta se escribe POR FRAGMENTOS
# ===========================================================================

def test_con_la_cola_cada_fragmento_queda_como_trabajo_terminado_para_aceptarse(
        juego_sin_glosario, monkeypatch, tmp_path):
    import os

    from jobs import job_store

    _con_ollama(monkeypatch, tmp_path, _modelo_que_contesta,
                S9K_INGEST_EPISODIOS_POR_LOTE="1")
    monkeypatch.setenv("S9K_V3_REVIEW_PROPOSALS_DIR",
                       os.environ.get("S9K_V3_REVIEW_PROPOSALS_DIR")
                       or str(tmp_path / "propuestas"))
    cola = str(tmp_path / "jobs.db")
    job_store.init_db(cola)
    padre = job_store.create_job("ws-semantica", job_type="ingest_v3",
                                 payload=dict(juego_sin_glosario), db_path=cola)

    r = ingest_v3.handle_ingest_v3(dict(juego_sin_glosario), job_id=padre, cola=cola)

    lotes = r.get("por_lotes") or {}
    assert lotes.get("total", 0) > 1 and lotes["estado"] == "COMPLETO", lotes
    filas = [f for f in job_store.list_jobs(job_type="ingest_v3", db_path=cola)
             if f["job_id"].startswith(padre + "-l")]
    assert len(filas) == lotes["total"], (
        "ESCRITURA NO PROGRESIVA: %d filas de fragmento para %d fragmentos"
        % (len(filas), lotes["total"]))
    for fila in filas:
        assert fila["status"] == "complete" and fila["finished_at"], fila
        resultado = json.loads(fila["result_json"])
        # C4 de la aceptacion automatica exige el bloque `visibilidad`.
        assert isinstance(resultado.get("visibilidad"), dict), resultado
        assert resultado["revision"]["job_id"] == fila["job_id"], resultado["revision"]
    progreso = json.loads(job_store.get_job(padre, db_path=cola)["progress_json"])
    assert progreso["version"] == 1 and progreso["estado"] == "COMPLETO", progreso
    assert progreso["fragmentos"]["hechos"] == progreso["fragmentos"]["total"]
    assert progreso["modelo"] == MODELO, progreso
    assert r["resumen"]["menciones"] >= 2, r["resumen"]
    assert "continuacion" not in r


def test_sin_la_cola_la_ingesta_con_ollama_es_la_de_siempre(
        juego_sin_glosario, monkeypatch, tmp_path):
    _con_ollama(monkeypatch, tmp_path, _modelo_que_contesta,
                S9K_INGEST_EPISODIOS_POR_LOTE="1")
    r = ingest_v3.handle_ingest_v3(juego_sin_glosario, job_id="job-sin-cola")
    assert "por_lotes" not in r and "progreso" not in r


def test_con_semantico_sin_glosario_no_decide_el_desenlace():
    _codigo, con = ingest_v3._desenlace(_resumen(), ["SIN_GLOSARIO"], semantico_activo=True)
    _codigo, sin = ingest_v3._desenlace(_resumen(), ["SIN_GLOSARIO"])
    assert "le falto" not in con, (
        "SIN_GLOSARIO BLOQUEANTE: con el semantico activo sigue explicando el desenlace: %s" % con)
    assert "le falto" in sin, sin
