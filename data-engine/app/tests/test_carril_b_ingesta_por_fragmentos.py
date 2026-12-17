"""Carril B · ingesta por fragmentos, progreso, continuacion y cola de un juego.

Lo que se prueba, por conducta:

* `por_lotes.partir`: fragmentos CONTIGUOS de N episodios con texto, ninguna
  evidencia perdida, huella determinista (la marca de hecho);
* `run_ingest(lotes=...)` sobre la fuente de ejemplo: cada fragmento se
  entrega al control con su PROPIA identidad y su paquete de revision; el
  agregado cubre todos los episodios; reanudar salta lo hecho; sin plazo se
  para limpio (`PARCIAL`); un solo fragmento es la corrida de siempre;
* `jobs.progreso.ControlDeLaCola` contra un `jobs.db` real: la fila del
  fragmento nace `complete` con `finished_at` (lo que la aceptacion automatica
  recoge), no se sobrescribe, y el progreso v1 lleva lo aplicado del acta;
* el worker entrega `cola` solo a quien la declara;
* la continuacion respeta su tope;
* `cola_de_juego.planificar`: solo lo nuevo, con el payload del panel.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("jsonschema")

from jobs import job_store, progreso, worker  # noqa: E402
from jobs import cola_de_juego  # noqa: E402
from jobs.handlers import ingest_v3  # noqa: E402
from knowledge_v3.pipeline import ingest_cli, por_lotes  # noqa: E402
from knowledge_v3.pipeline.pipeline import SourceRun  # noqa: E402

REPO = Path(__file__).resolve().parents[3]
EJEMPLOS = REPO / "examples" / "ingesta-v3"
FUENTE = EJEMPLOS / "nota-cofradia-de-ambar.md"
PERFIL = EJEMPLOS / "perfil-operador.json"
CATALOGO = EJEMPLOS / "catalogo-workspace.json"
AHORA = "2026-09-05T10:00:00Z"


# ---------------------------------------------------------------------------
# Andamiaje
# ---------------------------------------------------------------------------
class _Control:
    def __init__(self, tamano, *, hechos=(), cabe=None, raiz="raiz-x"):
        self.episodios_por_lote = tamano
        self.raiz = raiz
        self._hechos = set(hechos)
        self._cabe = cabe or (lambda n: True)
        self._preguntas = 0
        self.registrados: list = []
        self.progresos: list = []

    def hecho(self, lote_id):
        return lote_id in self._hechos

    def queda_tiempo(self, estimado):
        self._preguntas += 1
        return self._cabe(self._preguntas)

    def registrar_lote(self, lote_id, numero, total, informe, segundos):
        self.registrados.append((lote_id, numero, total, informe))

    def progreso(self, estado):
        self.progresos.append(estado)


def _ingesta(tmp_path, control=None, job_id="job-padre"):
    return ingest_cli.run_ingest(
        FUENTE, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA,
        review_proposals_dir=tmp_path / "propuestas", job_id=job_id, lotes=control)


def _ep(i, texto):
    return SimpleNamespace(episode_id="e%d" % i, sequence=i, text=texto,
                           content_hash={"value": "h%d-%s" % (i, texto)})


def _fr(eid):
    return SimpleNamespace(episode_id=eid)


# ---------------------------------------------------------------------------
# 1. Particion
# ---------------------------------------------------------------------------
def test_partir_hace_fragmentos_contiguos_de_n_episodios_con_texto():
    base = SourceRun(source_id="s")
    base.episodes = [_ep(1, "a"), _ep(2, ""), _ep(3, "b"), _ep(4, "c"), _ep(5, "  ")]
    base.fragments = [_fr("e1"), _fr("e3"), _fr("e4"), _fr("huerfano")]
    lotes = por_lotes.partir(base, 2)
    assert [[e.episode_id for e in l.episodios] for l in lotes] == [
        ["e1", "e2", "e3"], ["e4", "e5"]], "FRAGMENTOS NO CONTIGUOS O MAL CORTADOS"
    todas = [f for l in lotes for f in l.fragmentos]
    assert len(todas) == len(base.fragments), "SE PERDIO UNA EVIDENCIA"
    assert lotes[0].fragmentos[0].episode_id == "huerfano"


def test_la_huella_es_determinista_y_cambia_con_el_contenido():
    base = SourceRun(source_id="s")
    base.episodes = [_ep(1, "a"), _ep(2, "b")]
    uno = por_lotes.partir(base, 1)
    dos = por_lotes.partir(base, 1)
    assert [por_lotes.id_de_lote("r", l) for l in uno] == \
        [por_lotes.id_de_lote("r", l) for l in dos]
    base.episodes = [_ep(1, "a"), _ep(2, "OTRO")]
    tres = por_lotes.partir(base, 1)
    assert por_lotes.id_de_lote("r", tres[0]) == por_lotes.id_de_lote("r", uno[0])
    assert por_lotes.id_de_lote("r", tres[1]) != por_lotes.id_de_lote("r", uno[1])


def test_el_tamano_del_fragmento_se_lee_del_entorno_y_no_se_apaga():
    env = por_lotes.ENV_EPISODIOS_POR_LOTE
    assert por_lotes.episodios_por_lote({env: "8"}) == 8
    for malo in ("", "0", "-1", "mucho", "1000"):
        assert por_lotes.episodios_por_lote({env: malo}) == \
            por_lotes.DEFECTO_EPISODIOS_POR_LOTE


def test_el_texto_de_ocr_va_por_el_mismo_carril_semantico_y_de_evidencia():
    """Una pagina escaneada (o una imagen) leida por OCR es un episodio
    `OCR_TEXT`: el extractor semantico la acepta por su TEXTO, igual que un
    parrafo de un PDF con texto, y el motor coteja su evidencia igual."""
    from knowledge_v3.engine.evidence import TEXTUAL_MODALITIES
    from knowledge_v3.extraction.semantic import SemanticEpisodeExtractor

    assert {"OCR_TEXT"} <= TEXTUAL_MODALITIES  # pertenencia a un conjunto, no un mensaje
    pagina = SimpleNamespace(text="Sela Marrec vive en Vado Alto.", modality="OCR_TEXT",
                             table=None)
    assert SemanticEpisodeExtractor.supports(None, pagina) is True


def test_se_cuentan_los_episodios_que_el_prompt_recortaria():
    from knowledge_v3.extraction.ontology_prompt import DEFAULT_MAX_CHARS

    eps = [_ep(1, "x" * (DEFAULT_MAX_CHARS + 1)), _ep(2, "corto")]
    assert por_lotes.recortados_para_el_modelo(eps) == 1


# ---------------------------------------------------------------------------
# 2. Agregado
# ---------------------------------------------------------------------------
def test_el_agregado_suma_y_solo_conserva_una_ausencia_si_todos_la_declaran():
    a = {"totals": {"mentions": 2, "decisions_by_outcome": {"REVIEW": 1}},
         "carencias": [{"code": "SIN_MENCIONES"}, {"code": "SIN_ESCRITURA"}],
         "cola_de_revision": {"job_id": "l1", "propuestas": 2, "proposal_ids": ["p1", "p2"],
                              "paquete": "a.json", "workspace": "ws"},
         "origen_de_las_propuestas": [{"proveedor": "ollama", "modelo": "m",
                                       "extractor": "x", "menciones": 1, "claims": 2}]}
    b = {"totals": {"mentions": 3, "decisions_by_outcome": {"REVIEW": 2, "ABSTAIN": 1}},
         "carencias": [{"code": "SIN_ESCRITURA"}],
         "cola_de_revision": {"job_id": "l2", "propuestas": 1, "proposal_ids": ["p2", "p3"],
                              "paquete": "b.json", "workspace": "ws"},
         "origen_de_las_propuestas": [{"proveedor": "ollama", "modelo": "m",
                                       "extractor": "x", "menciones": 4, "claims": 0}]}
    agregado = por_lotes.agregar([a, b], raiz="r")
    assert agregado["totals"] == {"mentions": 5,
                                  "decisions_by_outcome": {"REVIEW": 3, "ABSTAIN": 1}}
    codigos = [c["code"] for c in agregado["carencias"]]
    assert "SIN_MENCIONES" not in codigos, "UNA PORTADA SIN MENCIONES TACHO EL DOCUMENTO"
    assert "SIN_ESCRITURA" in codigos
    cola = agregado["cola_de_revision"]
    assert cola["propuestas"] == 3 and cola["proposal_ids"] == ["p1", "p2", "p3"]
    assert cola["job_ids"] == ["l1", "l2"] and cola["job_id"] == "r"
    assert agregado["origen_de_las_propuestas"] == [
        {"proveedor": "ollama", "modelo": "m", "extractor": "x", "menciones": 5, "claims": 2}]


def test_el_agregado_suma_el_consumo_del_modelo_y_los_descartes():
    from knowledge_v3.extraction.uso import uso_vacio

    def informe(n, fin):
        return {"totals": {}, "uso_del_modelo": {
            **uso_vacio(), "llamadas": n, "contextos": {"16384": n}, "fin": {fin: n}},
            "diagnosticos_por_codigo": {"QUOTE_NOT_FOUND": n}}

    agregado = por_lotes.agregar([informe(2, "stop"), informe(1, "length")], raiz="r")
    uso = agregado["uso_del_modelo"]
    assert uso["llamadas"] == 3 and uso["contextos"] == {"16384": 3}
    assert uso["fin"] == {"stop": 2, "length": 1}
    assert agregado["diagnosticos_por_codigo"] == {"QUOTE_NOT_FOUND": 3}
    assert "uso_del_modelo" not in por_lotes.agregar([{"totals": {}}], raiz="r")


def test_el_agregado_sin_ninguna_cola_dice_none_y_no_cero():
    assert por_lotes.agregar([{"totals": {}}], raiz="r")["cola_de_revision"] is None


# ---------------------------------------------------------------------------
# 3. La cadena real por fragmentos
# ---------------------------------------------------------------------------
def test_cada_fragmento_se_entrega_con_su_identidad_y_su_paquete(tmp_path):
    clasica = _ingesta(tmp_path / "clasica")
    control = _Control(2)
    agregado = _ingesta(tmp_path / "lotes", control)

    total = agregado["por_lotes"]["total"]
    assert total > 1, "la fuente de ejemplo deberia dar varios fragmentos con N=2"
    assert len(control.registrados) == total, "UN FRAGMENTO NO SE ENTREGO"
    ids = [r[0] for r in control.registrados]
    assert len(set(ids)) == total and all(i.startswith("raiz-x-l") for i in ids)
    for lote_id, _n, _t, informe in control.registrados:
        cola = informe.get("cola_de_revision")
        assert cola is not None and cola["job_id"] == lote_id, (
            "EL PAQUETE DEL FRAGMENTO NO LLEVA SU IDENTIDAD: %s" % cola)
    assert agregado["totals"]["episodes"] == clasica["totals"]["episodes"], (
        "EPISODIOS PERDIDOS AL PARTIR")
    assert agregado["por_lotes"]["estado"] == "COMPLETO"
    ultimo = control.progresos[-1]
    assert ultimo["estado"] == "COMPLETO"
    assert ultimo["fragmentos"] == {"hechos": total, "total": total, "en_este_intento": total}
    assert ultimo["episodios"]["hechos"] == ultimo["episodios"]["total"]


def test_reanudar_salta_los_fragmentos_hechos(tmp_path):
    primero = _Control(2)
    _ingesta(tmp_path / "a", primero)
    hecho = primero.registrados[0][0]
    segundo = _Control(2, hechos={hecho})
    agregado = _ingesta(tmp_path / "b", segundo)
    assert hecho not in [r[0] for r in segundo.registrados], "SE REHIZO UN FRAGMENTO HECHO"
    assert len(segundo.registrados) == len(primero.registrados) - 1
    assert agregado["por_lotes"]["hechos_antes"] == 1


def test_sin_plazo_para_otro_fragmento_se_para_limpio(tmp_path):
    control = _Control(2, cabe=lambda n: False)
    agregado = _ingesta(tmp_path, control)
    assert len(control.registrados) == 1, "SE EMPEZO UN FRAGMENTO SIN PLAZO"
    assert agregado["por_lotes"]["estado"] == "PARCIAL"
    assert agregado["por_lotes"]["pendientes"] == agregado["por_lotes"]["total"] - 1
    assert control.progresos[-1]["estado"] == "PARCIAL"


def test_un_solo_fragmento_es_la_corrida_de_siempre(tmp_path):
    clasica = _ingesta(tmp_path / "clasica")
    control = _Control(64)
    unico = _ingesta(tmp_path / "unico", control)
    assert control.registrados == [], "UN DOCUMENTO DE UN FRAGMENTO CREO FILAS EXTRA"
    assert "por_lotes" not in unico
    assert unico["totals"] == clasica["totals"]
    assert unico["cola_de_revision"]["job_id"] == "job-padre"


# ---------------------------------------------------------------------------
# 4. El control sobre la cola real
# ---------------------------------------------------------------------------
def _cola(tmp_path):
    ruta = str(tmp_path / "jobs.db")
    job_store.init_db(ruta)
    padre = job_store.create_job("ws", job_type="ingest_v3",
                                 payload={"source_path": "/x/fuente.md",
                                          "source_title": "Fuente"}, db_path=ruta)
    return ruta, padre


def _control_real(ruta, padre, reloj=None):
    kw = {"reloj": reloj} if reloj else {}
    return progreso.ControlDeLaCola(
        cola=ruta, job_id=padre, raiz=padre, workspace="ws",
        payload={"source_path": "/x/fuente.md", "source_title": "Fuente"},
        plazo_s=7200, episodios_por_lote=4,
        resultado_de_un_lote=lambda inf, lid, n, t: {"ok": True, "visibilidad": {}},
        proveedor="ollama", modelo="qwen2.5:7b", **kw)


def test_el_fragmento_nace_terminado_y_es_su_marca_de_hecho(tmp_path):
    ruta, padre = _cola(tmp_path)
    control = _control_real(ruta, padre)
    lote_id = padre + "-l0001-abcdef0123"
    assert control.hecho(lote_id) is False
    control.registrar_lote(lote_id, 1, 3, {}, 12.5)
    fila = job_store.get_job(lote_id, db_path=ruta)
    assert fila["status"] == "complete" and fila["finished_at"], (
        "LA ACEPTACION AUTOMATICA NO VERIA EL FRAGMENTO: %s" % fila)
    assert fila["job_type"] == "ingest_v3" and fila["workspace"] == "ws"
    payload = json.loads(fila["payload_json"])
    assert payload["lote_de"] == padre and payload["lote"] == 1 and payload["lotes"] == 3
    assert json.loads(fila["result_json"])["fragmento"]["numero"] == 1
    assert "fragmento 1/3" in fila["source_title"]
    assert control.hecho(lote_id) is True
    with pytest.raises(sqlite3.IntegrityError):
        control.registrar_lote(lote_id, 1, 3, {}, 1.0)  # nunca se sobrescribe
    assert progreso.fragmentos_registrados(ruta, padre) == 1


def test_el_progreso_v1_lleva_lo_aplicado_segun_el_acta(tmp_path, monkeypatch):
    ruta, padre = _cola(tmp_path)
    acta = tmp_path / "review.sqlite3"
    con = sqlite3.connect(str(acta))
    con.execute("CREATE TABLE aceptacion_corridas (workspace TEXT, job_id TEXT, "
                "politica TEXT, estado TEXT, resumen_json TEXT, reclamada_at TEXT, "
                "procesada_at TEXT)")
    con.execute("INSERT INTO aceptacion_corridas VALUES ('ws', 'l1', 'p', 'aplicada', ?, "
                "'t', 't')", (json.dumps({"altas": ["e1", "e2"], "afirmaciones_escritas": 5,
                                          "revisar": 1}),))
    con.commit()
    con.close()
    monkeypatch.setenv("S9K_V3_REVIEW_DATABASE_PATH", str(acta))
    control = _control_real(ruta, padre)
    control.progreso({"estado": "EN_CURSO", "fragmentos": {"hechos": 1, "total": 4},
                      "entidades": {"propuestas": 3}, "relaciones": {"propuestas": 9},
                      "lote_ids": ["l1", "l2"]})
    fila = job_store.get_job(padre, db_path=ruta)
    doc = json.loads(fila["progress_json"])
    assert doc["version"] == 1 and doc["estado"] == "EN_CURSO"
    assert doc["entidades"] == {"propuestas": 3, "aplicadas": 2}
    assert doc["relaciones"] == {"propuestas": 9, "aplicadas": 5, "en_revision": 1}
    assert doc["proveedor"] == "ollama" and doc["modelo"] == "qwen2.5:7b"
    assert fila["progress"] == pytest.approx(0.25)


def test_sin_acta_legible_lo_aplicado_es_desconocido_no_cero(tmp_path, monkeypatch):
    ruta, padre = _cola(tmp_path)
    monkeypatch.setenv("S9K_V3_REVIEW_DATABASE_PATH", str(tmp_path / "no-existe.sqlite3"))
    control = _control_real(ruta, padre)
    control.progreso({"estado": "EN_CURSO", "fragmentos": {"hechos": 0, "total": 2},
                      "lote_ids": ["l1"]})
    doc = json.loads(job_store.get_job(padre, db_path=ruta)["progress_json"])
    assert doc["entidades"]["aplicadas"] is None and doc["relaciones"]["aplicadas"] is None


def test_queda_tiempo_reserva_el_margen_final(tmp_path):
    ruta, padre = _cola(tmp_path)
    t = {"v": 0.0}
    control = _control_real(ruta, padre, reloj=lambda: t["v"])
    # 7200 s - margen (360 s) = 6840 s utiles.
    assert control.queda_tiempo(None) is True
    t["v"] = 6000.0
    assert control.queda_tiempo(600.0) is True
    assert control.queda_tiempo(700.0) is False, "SE EMPEZARIA UN FRAGMENTO QUE NO CABE"


# ---------------------------------------------------------------------------
# 5. Worker, continuacion y cola de un juego
# ---------------------------------------------------------------------------
def test_el_worker_entrega_la_cola_solo_a_quien_la_declara(monkeypatch):
    vistos = {}

    def con_cola(payload, *, job_id=None, cola=None):
        vistos["con"] = (job_id, cola)
        return {}

    def sin_cola(payload, *, job_id=None):
        vistos["sin"] = job_id
        return {}

    monkeypatch.setitem(worker.HANDLERS, "_con_cola", con_cola)
    monkeypatch.setitem(worker.HANDLERS, "_sin_cola", sin_cola)
    worker.dispatch({"job_type": "_con_cola", "job_id": "j1"}, db_path="/q/jobs.db")
    worker.dispatch({"job_type": "_sin_cola", "job_id": "j2"}, db_path="/q/jobs.db")
    assert vistos == {"con": ("j1", "/q/jobs.db"), "sin": "j2"}


def test_la_continuacion_lleva_la_raiz_y_respeta_su_tope(tmp_path, monkeypatch):
    ruta, padre = _cola(tmp_path)
    payload = {"source_path": "/x/fuente.md", "workspace": "ws"}
    siguiente = ingest_v3._encolar_continuacion(ruta, "ws", payload, padre)
    fila = job_store.get_job(siguiente, db_path=ruta)
    assert fila["status"] == "pending" and fila["job_type"] == "ingest_v3"
    datos = json.loads(fila["payload_json"])
    assert datos["raiz"] == padre and datos["continuacion"] == 1
    monkeypatch.setenv(ingest_v3.ENV_MAX_CONTINUACIONES, "2")
    assert ingest_v3._encolar_continuacion(
        ruta, "ws", {**payload, "continuacion": 2}, padre) is None, "BUCLE SIN TOPE"
    assert ingest_v3._raiz({"raiz": padre}, "otro") == padre
    assert ingest_v3._raiz({}, "otro") == "otro"


def _fuente(nombre, *, ws="ws", partida=None, regla="juego"):
    return SimpleNamespace(
        titulo=nombre, ruta=Path("/boveda/%s/%s.md" % (ws, nombre)),
        perfil=None, catalogo=None,
        ambito=SimpleNamespace(workspace=ws, partida_id=partida, regla=regla,
                               visibility="player"))


def test_la_cola_de_un_juego_solo_encola_lo_nuevo_con_el_payload_del_panel():
    fuentes = [_fuente("nueva"), _fuente("vieja"), _fuente("ajena", ws="otro"),
               _fuente("de-partida", partida="p1"), _fuente("cancelada")]
    trabajos = [
        {"job_type": "ingest_v3", "status": "complete",
         "payload_json": json.dumps({"source_path": "/boveda/ws/vieja.md",
                                     cola_de_juego.CLAVE_VERSION:
                                         cola_de_juego.version_de_procesado()})},
        {"job_type": "ingest_v3", "status": "cancelled",
         "payload_json": json.dumps({"source_path": "/boveda/ws/cancelada.md"})},
    ]
    plan = cola_de_juego.planificar(fuentes, trabajos, workspace="ws", plano_regla="plano")
    encoladas = [t for t, _p in plan.encolar]
    assert encoladas == ["nueva", "cancelada"]
    assert dict(plan.omitidas) == {"vieja": cola_de_juego.YA_INGERIDA,
                                   "de-partida": cola_de_juego.PARTIDA_SIN_SESION}
    payload = dict(plan.encolar)["nueva"]
    assert payload["profile_path"] is None and payload["workspace"] == "ws"
    assert payload["visibility"] == "player" and "known_from_session" not in payload
    con_sesion = cola_de_juego.planificar(fuentes, [], workspace="ws", partida="p1",
                                          sesion=3, plano_regla="plano")
    assert [t for t, _p in con_sesion.encolar] == ["de-partida"]
    assert dict(con_sesion.encolar)["de-partida"]["known_from_session"] == 3


def test_la_tabla_de_trabajos_gana_progress_json_por_migracion(tmp_path):
    ruta = str(tmp_path / "vieja.db")
    con = sqlite3.connect(ruta)
    con.execute("CREATE TABLE jobs (job_id TEXT PRIMARY KEY, workspace TEXT NOT NULL, "
                "source_kind TEXT NOT NULL, source_url TEXT, source_path TEXT, "
                "status TEXT NOT NULL DEFAULT 'pending', created_at TEXT NOT NULL, "
                "updated_at TEXT NOT NULL, requires_metadata INTEGER NOT NULL DEFAULT 0)")
    con.commit()
    con.close()
    job_store.init_db(ruta)
    con = sqlite3.connect(ruta)
    columnas = {r[1] for r in con.execute("PRAGMA table_info(jobs)")}
    con.close()
    assert "progress_json" in columnas
