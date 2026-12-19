# -*- coding: utf-8 -*-
"""Carril D · progreso real de un trabajo en la web (`app.jobs_progreso`).

Lo que se fija:

  1. el bloque `progreso` del worker se lee de la columna, de `result.progreso`
     o de `result.resumen.progreso`, en ese orden;
  2. lo que falta sale `None` («—» en pantalla), nunca un cero inventado;
  3. sólo números, nombres con forma de nombre y CÓDIGOS de error: el texto
     libre (rutas, trazas) no cruza;
  4. `redact_job` lo entrega también a quien no es administración, sin
     entregarle el `result` crudo;
  5. la ficha lo pinta, con «—» para lo ausente y enlace al reintento (J-1)
     cuando el trabajo se interrumpió.
"""
from __future__ import annotations

import json
from pathlib import Path

import jinja2
import pytest

from app import jobs_client
from app.jobs_progreso import progreso_del_trabajo

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "templates"

RUTA_SECRETA = "/srv/privado/credencial.key"


def _job(**kw):
    base = {"job_id": "job-1", "workspace": "leyenda", "status": "running",
            "type": "ingest_text"}
    base.update(kw)
    return base


# --- 1. fuentes del bloque --------------------------------------------------

def test_lee_el_bloque_de_result_progreso():
    pr = progreso_del_trabajo(_job(result={"progreso": {
        "fragmentos_hechos": 3, "fragmentos_total": 12,
        "entidades_aplicadas": 4, "relaciones_aplicadas": 2, "en_revision": 5,
        "proveedor": "Ollama local", "modelo": "qwen2.5:7b",
        "segundos_por_fragmento": 7.456,
    }}))
    assert pr["fragmentos_hechos"] == 3 and pr["fragmentos_total"] == 12
    assert pr["porcentaje"] == 25
    assert pr["entidades_aplicadas"] == 4 and pr["relaciones_aplicadas"] == 2
    assert pr["en_revision"] == 5
    assert pr["proveedor"] == "Ollama local" and pr["modelo"] == "qwen2.5:7b"
    assert pr["segundos_por_fragmento"] == 7.46
    assert pr["en_curso"] is True and pr["hay_datos"] is True


def test_la_columna_progreso_manda_sobre_el_result():
    pr = progreso_del_trabajo(_job(
        progreso=json.dumps({"fragmentos_hechos": 9, "fragmentos_total": 10}),
        result={"progreso": {"fragmentos_hechos": 1, "fragmentos_total": 10}}))
    assert pr["fragmentos_hechos"] == 9


def test_lee_result_resumen_progreso_y_el_json_crudo():
    job = _job(result_json=json.dumps(
        {"resumen": {"progreso": {"fragmentos_total": 4}, "en_revision": 2}}))
    pr = progreso_del_trabajo(job)
    assert pr["fragmentos_total"] == 4
    assert pr["en_revision"] == 2  # respaldo: veredicto REVIEW del acuse


# --- 2. ausencia ≠ cero -----------------------------------------------------

def test_sin_bloque_todo_es_none_y_no_hay_porcentaje_inventado():
    pr = progreso_del_trabajo(_job(status="pending", progress=0.0))
    for clave in ("fragmentos_hechos", "fragmentos_total", "entidades_propuestas",
                  "entidades_aplicadas", "relaciones_propuestas",
                  "relaciones_aplicadas", "en_revision", "proveedor", "modelo",
                  "segundos_por_fragmento", "porcentaje"):
        assert pr[clave] is None, clave
    assert pr["errores"] == []
    assert pr["hay_datos"] is False


def test_respaldos_de_la_cola_provider_model_y_progress():
    pr = progreso_del_trabajo(_job(provider="nvidia_nim", model="meta/llama-3.3-70b-instruct",
                                   progress=0.5))
    assert pr["proveedor"] == "nvidia_nim"
    assert pr["modelo"] == "meta/llama-3.3-70b-instruct"
    assert pr["porcentaje"] == 50


def test_total_cero_no_divide():
    pr = progreso_del_trabajo(_job(result={"progreso": {
        "fragmentos_hechos": 0, "fragmentos_total": 0}}))
    assert pr["porcentaje"] is None
    assert pr["fragmentos_hechos"] == 0


# --- 3. forma, no texto libre -----------------------------------------------

def test_valores_raros_no_se_pintan():
    pr = progreso_del_trabajo(_job(result={"progreso": {
        "fragmentos_hechos": -1, "fragmentos_total": "muchos",
        "entidades_aplicadas": True, "segundos_por_fragmento": "nan",
        "proveedor": "../" + RUTA_SECRETA, "modelo": RUTA_SECRETA,
    }}))
    assert pr["fragmentos_hechos"] is None
    assert pr["fragmentos_total"] is None
    assert pr["entidades_aplicadas"] is None
    assert pr["segundos_por_fragmento"] is None
    assert pr["proveedor"] is None and pr["modelo"] is None


def test_de_los_errores_solo_pasan_codigos():
    pr = progreso_del_trabajo(_job(status="failed", result={
        "progreso": {"errores": ["OLLAMA_NO_DISPONIBLE",
                                 {"code": "FRAGMENTO_FALLIDO", "detail": RUTA_SECRETA},
                                 "Traceback: " + RUTA_SECRETA]},
        "carencias": ["SIN_GLOSARIO", "OLLAMA_NO_DISPONIBLE"],
    }))
    assert pr["errores"] == ["OLLAMA_NO_DISPONIBLE", "FRAGMENTO_FALLIDO", "SIN_GLOSARIO"]
    assert RUTA_SECRETA not in json.dumps(pr)
    assert pr["interrumpido"] is True and pr["en_curso"] is False


# --- 4. viaja a todos los roles, el result crudo no -------------------------

class _Ambito:
    def __init__(self, admin: bool):
        self.sees_operational_detail = admin


@pytest.mark.parametrize("admin", [False, True])
def test_redact_job_entrega_el_progreso_curado(admin):
    job = _job(result={"progreso": {"fragmentos_hechos": 2, "fragmentos_total": 8},
                       "detalle": RUTA_SECRETA})
    out = jobs_client.redact_job(job, _Ambito(admin))
    assert out["progreso"]["fragmentos_hechos"] == 2
    assert out["progreso"]["porcentaje"] == 25
    if not admin:
        assert "result" not in out
        assert RUTA_SECRETA not in json.dumps(out, default=str)


def test_progreso_esta_en_la_lista_blanca_publica():
    assert "progreso" in jobs_client._PUBLIC_JOB_FIELDS
    assert "result" not in jobs_client._PUBLIC_JOB_FIELDS


# --- 5. la ficha --------------------------------------------------------------

def _pinta(job, acciones=None) -> str:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(str(TEMPLATES)),
                             autoescape=True)
    return env.get_template("_progreso_trabajo.html").render(job=job, acciones=acciones)


def test_la_ficha_pinta_guiones_para_lo_ausente_y_marca_en_curso():
    job = jobs_client.redact_job(_job(), _Ambito(False))
    html = _pinta(job)
    assert 'data-en-curso="si"' in html
    assert 'data-progreso-campo="fragmentos_total">—<' in html
    assert 'data-progreso-campo="proveedor">—<' in html
    assert 'data-role="trabajo-interrumpido"' not in html


def test_la_ficha_ofrece_el_reintento_j1_si_se_interrumpio():
    job = jobs_client.redact_job(_job(status="failed", error_code="INGEST_FAILED"),
                                 _Ambito(True))
    html = _pinta(job, acciones={"reintentar": True})
    assert 'data-role="trabajo-interrumpido"' in html
    assert 'href="#acciones-trabajo"' in html
    sin_permiso = _pinta(job, acciones=None)
    assert 'data-role="enlace-reintentar"' not in sin_permiso


def test_el_ancla_del_reintento_existe_en_las_acciones_j1():
    acciones = (TEMPLATES / "chassis" / "operations_trabajo.html").read_text(encoding="utf-8")
    assert 'id="acciones-trabajo"' in acciones


def test_el_refresco_solo_usa_textcontent():
    js = (TEMPLATES.parent / "static" / "js" / "jobs-progreso.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js
    assert "/api/jobs/" in js


# --- 6. integración: lo que publica el worker (carril B) es lo que se ve -------
#
# El worker escribe la columna `jobs.progress_json` con el formato v1 ANIDADO
# de `data-engine/app/jobs/progreso.py`. Estas pruebas no copian ese formato a
# mano: usan el propio `ControlDeLaCola` del worker sobre una cola real, y lo
# que sale de `get_job` es lo que lee la web.

def _modulos_del_worker():
    job_store = jobs_client._load_job_store()
    assert job_store is not None, "data-engine/app no es importable desde el visor"
    from jobs import progreso as progreso_worker  # noqa: PLC0415

    return job_store, progreso_worker


def _estado_de_por_lotes(hechos, total):
    """La forma exacta que `por_lotes._publicar` entrega a `control.progreso`."""
    return {
        "estado": "EN_CURSO", "raiz": "job-raiz",
        "fragmentos": {"hechos": hechos, "total": total, "en_este_intento": hechos},
        "episodios": {"hechos": 6, "total": 20, "recortados_para_el_modelo": 0},
        "entidades": {"propuestas": 11, "en_revision_de_identidad": 1},
        "relaciones": {"propuestas": 17},
        "segundos_por_fragmento": {"ultimo": 41.2, "medio": 38.75},
        "ultimo_fragmento": "job-raiz-l0003", "lote_ids": ["job-raiz-l0001"],
    }


def _control(progreso_worker, cola, job_id):
    return progreso_worker.ControlDeLaCola(
        cola=cola, job_id=job_id, raiz=job_id, workspace="leyenda",
        payload={"source_path": "fuente.md"}, plazo_s=7200,
        episodios_por_lote=4, resultado_de_un_lote=lambda *a: {},
        proveedor="ollama", modelo="qwen2.5:7b")


def _cola_con_un_trabajo(tmp_path, job_store):
    cola = str(tmp_path / "jobs.db")
    job_store.init_db(cola)
    job_id = job_store.create_job("leyenda", job_type="ingest_v3",
                                  payload={"source_path": "fuente.md"}, db_path=cola)
    return cola, job_id


def test_la_web_lee_la_columna_progress_json_que_escribe_el_worker(tmp_path, monkeypatch):
    job_store, progreso_worker = _modulos_del_worker()
    cola, job_id = _cola_con_un_trabajo(tmp_path, job_store)
    monkeypatch.setattr(progreso_worker, "aplicado_en_el_acta", lambda ws, ids: {
        "entidades": 4, "relaciones": 9, "en_revision": 2, "procesados": 1})

    _control(progreso_worker, cola, job_id).progreso(_estado_de_por_lotes(3, 12))

    fila = job_store.get_job(job_id, db_path=cola)
    assert fila.get("progress_json"), "el worker no publicó progress_json"
    pr = progreso_del_trabajo(jobs_client.serialize_job(fila))
    assert pr["fragmentos_hechos"] == 3 and pr["fragmentos_total"] == 12
    assert pr["porcentaje"] == 25
    assert pr["entidades_propuestas"] == 11 and pr["entidades_aplicadas"] == 4
    assert pr["relaciones_propuestas"] == 17 and pr["relaciones_aplicadas"] == 9
    assert pr["en_revision"] == 3  # 2 del acta + 1 alta en revisión de identidad
    assert pr["proveedor"] == "ollama" and pr["modelo"] == "qwen2.5:7b"
    assert pr["segundos_por_fragmento"] == 38.75
    assert pr["hay_datos"] is True

    # Y llega igual a quien no es administración, sin la columna cruda.
    publico = jobs_client.redact_job(jobs_client.serialize_job(fila), _Ambito(False))
    assert publico["progreso"]["fragmentos_hechos"] == 3
    assert "progress_json" not in publico


def test_acta_ilegible_sigue_siendo_desconocido_no_cero(tmp_path, monkeypatch):
    job_store, progreso_worker = _modulos_del_worker()
    cola, job_id = _cola_con_un_trabajo(tmp_path, job_store)
    monkeypatch.setattr(progreso_worker, "aplicado_en_el_acta", lambda ws, ids: None)

    _control(progreso_worker, cola, job_id).progreso(_estado_de_por_lotes(1, 4))

    pr = progreso_del_trabajo(job_store.get_job(job_id, db_path=cola))
    assert pr["fragmentos_hechos"] == 1 and pr["porcentaje"] == 25
    assert pr["entidades_aplicadas"] is None
    assert pr["relaciones_aplicadas"] is None
    assert pr["en_revision"] == 1  # sólo lo que sí se sabe (identidad)


def test_la_columna_progress_json_manda_sobre_el_result():
    v1 = {"version": 1, "fragmentos": {"hechos": 7, "total": 7},
          "entidades": {}, "relaciones": {}}
    pr = progreso_del_trabajo(_job(
        status="complete", progress_json=json.dumps(v1),
        result={"progreso": {"fragmentos_hechos": 1, "fragmentos_total": 7}}))
    assert pr["fragmentos_hechos"] == 7 and pr["porcentaje"] == 100


def test_el_result_progreso_v1_del_handler_tambien_se_aplana():
    v1 = {"version": 1, "fragmentos": {"hechos": 2, "total": 5},
          "relaciones": {"propuestas": 3, "aplicadas": 3, "en_revision": 0},
          "segundos_por_fragmento": {"ultimo": 12.0, "medio": None}}
    pr = progreso_del_trabajo(_job(status="complete", result={"progreso": v1}))
    assert pr["fragmentos_hechos"] == 2 and pr["fragmentos_total"] == 5
    assert pr["relaciones_aplicadas"] == 3 and pr["en_revision"] == 0
    assert pr["segundos_por_fragmento"] == 12.0


# --- 6. consumo del modelo --------------------------------------------------

def test_la_ficha_pinta_el_consumo_del_modelo_sin_texto_libre():
    job = jobs_client.redact_job(_job(status="completed", result={"resumen": {
        "uso_del_modelo": {
            "llamadas": 3, "tokens_prompt_evaluados": 9000, "tokens_generados": 700,
            "contextos": {"16384": 3}, "carga_ms": 41000, "prompt_eval_ms": 120400,
            "eval_ms": 60000, "errores": {"TIMEOUT": 1, RUTA_SECRETA: 2},
            "recortes": {"entidades_del_documento_omitidas": 4,
                         "respuestas_cortadas": 2, "partes_perdidas": 1}},
        "diagnosticos_por_codigo": {"QUOTE_NOT_FOUND": 2}}}), _Ambito(False))
    html = _pinta(job)
    for clave, valor in (("modelo_llamadas", "3"), ("modelo_contexto", "16384 ×3"),
                         ("modelo_tokens_prompt", "9000"), ("modelo_segundos_prompt", "120"),
                         ("modelo_errores", "TIMEOUT ×1"), ("modelo_entidades_omitidas", "4"),
                         ("modelo_respuestas_cortadas", "2"), ("modelo_partes_perdidas", "1"),
                         ("modelo_texto_recortado", "0"),
                         ("diagnosticos", "QUOTE_NOT_FOUND ×2")):
        assert f'data-progreso-campo="{clave}">{valor}<' in html, clave
    assert RUTA_SECRETA not in html


def test_la_ficha_pinta_la_espera_a_la_carga_del_modelo():
    job = jobs_client.redact_job(_job(status="completed", result={"resumen": {
        "uso_del_modelo": {"llamadas": 2, "errores": {"MODELO_EN_CARGA": 1},
                           "esperas_de_carga": 2, "espera_de_carga_ms": 1_500_400}}}),
        _Ambito(False))
    html = _pinta(job)
    for clave, valor in (("modelo_esperas_de_carga", "2"),
                         ("modelo_segundos_esperando_carga", "1500"),
                         ("modelo_errores", "MODELO_EN_CARGA ×1")):
        assert f'data-progreso-campo="{clave}">{valor}<' in html, clave


def test_sin_consumo_declarado_la_ficha_pinta_guiones():
    html = _pinta(jobs_client.redact_job(_job(), _Ambito(False)))
    assert 'data-progreso-campo="modelo_llamadas">—<' in html
