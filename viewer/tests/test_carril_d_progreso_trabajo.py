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
