# -*- coding: utf-8 -*-
"""J-1 · Reintentar, cancelar e ignorar un trabajo: las REGLAS y la DETENCION.

Lo que se afirma aqui es lo que comparten la consola y la web, porque las dos
pasan por `jobs.acciones`:

* REGLAS DE ESTADO. Reintentar: fallido, cancelado o ignorado. Cancelar:
  pendiente o en curso. Ignorar: pendiente, fallido, omitido o pendiente de
  datos. Cualquier otro estado se rechaza con su codigo y SIN escribir.
* FALLO PERMANENTE. Un fallo que el handler declara permanente no se reintenta
  sin la confirmacion expresa (`forzar`); con ella, si.
* LA CANCELACION DE UN TRABAJO EN CURSO DETIENE SU PROCESO. Se mide sobre
  `limites.ejecutar_aislado` (el hijo real de la ingesta) y sobre el worker
  real (`process_one`): el pid del hijo deja de existir, el trabajo queda
  `cancelled` y no se escribe ni `failed` ni `complete` encima.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from jobs import acciones, job_store, limites, worker
from jobs.handlers.ingest_v3 import PERMANENTES


@pytest.fixture
def db(tmp_path) -> str:
    ruta = str(tmp_path / "jobs.db")
    job_store.init_db(ruta)
    return ruta


def _estado(db: str, job_id: str) -> str:
    return job_store.get_job(job_id, db_path=db)["status"]


def _fallado(db: str, *, job_type: str = "echo", codigo: str | None = None) -> str:
    job_id = job_store.create_job("leyenda", job_type=job_type, db_path=db,
                                  max_attempts=1)
    assert job_store.claim_next_job("w1", db_path=db)["job_id"] == job_id
    assert job_store.mark_failed(job_id, f"{codigo or 'X'}: frase", retry=False,
                                 db_path=db, error_code=codigo)
    assert _estado(db, job_id) == "failed"
    return job_id


def _pid_vivo(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # pragma: no cover - otro usuario con el mismo pid
        return True
    return True


# ===========================================================================
# 1. Reglas de estado
# ===========================================================================

def test_reintentar_un_fallido_lo_devuelve_a_la_cola_desde_cero(db):
    job_id = _fallado(db)
    hecho = acciones.ejecutar("reintentar", job_id, db_path=db)
    assert hecho["code"] == "JOB_RETRIED" and hecho["previo"] == "failed"
    job = job_store.get_job(job_id, db_path=db)
    assert (job["status"], job["attempts"], job["error_code"], job["error_message"]) == (
        "pending", 0, None, None)
    assert job["locked_by"] is None and job["finished_at"] is None


@pytest.mark.parametrize("estado", ["pending", "running", "complete"])
def test_reintentar_fuera_de_estado_se_rechaza_sin_escribir(db, estado):
    job_id = job_store.create_job("leyenda", job_type="echo", db_path=db)
    if estado != "pending":
        job_store.claim_next_job("w1", db_path=db)
    if estado == "complete":
        job_store.mark_complete(job_id, result={}, db_path=db)
    antes = job_store.get_job(job_id, db_path=db)
    with pytest.raises(acciones.AccionRechazada) as exc:
        acciones.ejecutar("reintentar", job_id, db_path=db)
    assert exc.value.code == "JOB_RETRY_NOT_ALLOWED"
    assert exc.value.estado == estado
    assert job_store.get_job(job_id, db_path=db) == antes


def test_cancelar_un_pendiente_lo_saca_de_la_cola(db):
    job_id = job_store.create_job("leyenda", job_type="echo", db_path=db)
    assert acciones.ejecutar("cancelar", job_id, db_path=db)["code"] == "JOB_CANCELLED_BY_OPERATOR"
    assert _estado(db, job_id) == "cancelled"
    assert job_store.claim_next_job("w1", db_path=db) is None


def test_cancelar_uno_en_curso_suelta_el_cerrojo_y_lo_dice(db):
    job_id = job_store.create_job("leyenda", job_type="echo", db_path=db)
    job_store.claim_next_job("w1", db_path=db)
    assert job_store.sigue_siendo_de(job_id, "w1", db_path=db)
    hecho = acciones.ejecutar("cancelar", job_id, db_path=db)
    assert hecho["code"] == "JOB_CANCEL_STOPPING" and hecho["previo"] == "running"
    job = job_store.get_job(job_id, db_path=db)
    assert (job["status"], job["locked_by"]) == ("cancelled", None)
    assert not job_store.sigue_siendo_de(job_id, "w1", db_path=db)
    # Y el cierre tardio del worker ya no lo pisa.
    assert not job_store.mark_complete(job_id, result={}, db_path=db, locked_by="w1")
    assert _estado(db, job_id) == "cancelled"


@pytest.mark.parametrize("terminal", ["failed", "complete"])
def test_cancelar_algo_terminado_se_rechaza(db, terminal):
    if terminal == "failed":
        job_id = _fallado(db)
    else:
        job_id = job_store.create_job("leyenda", job_type="echo", db_path=db)
        job_store.claim_next_job("w1", db_path=db)
        job_store.mark_complete(job_id, result={}, db_path=db)
    with pytest.raises(acciones.AccionRechazada) as exc:
        acciones.ejecutar("cancelar", job_id, db_path=db)
    assert exc.value.code == "JOB_CANCEL_NOT_ALLOWED"
    assert _estado(db, job_id) == terminal


def test_ignorar_un_fallido_conserva_el_error_y_no_vuelve_a_la_cola(db):
    job_id = _fallado(db, codigo="UN_CODIGO")
    assert acciones.ejecutar("ignorar", job_id, db_path=db)["code"] == "JOB_IGNORED"
    job = job_store.get_job(job_id, db_path=db)
    assert job["status"] == "ignored"
    assert job["error_code"] == "UN_CODIGO", "ignorar BORRO el motivo del fallo"
    assert job_store.claim_next_job("w1", db_path=db) is None


def test_ignorar_uno_en_curso_se_rechaza(db):
    job_id = job_store.create_job("leyenda", job_type="echo", db_path=db)
    job_store.claim_next_job("w1", db_path=db)
    with pytest.raises(acciones.AccionRechazada) as exc:
        acciones.ejecutar("ignorar", job_id, db_path=db)
    assert exc.value.code == "JOB_IGNORE_NOT_ALLOWED"
    assert job_store.sigue_siendo_de(job_id, "w1", db_path=db)


def test_un_ignorado_o_cancelado_se_puede_reintentar(db):
    a = _fallado(db)
    acciones.ejecutar("ignorar", a, db_path=db)
    b = job_store.create_job("leyenda", job_type="echo", db_path=db)
    acciones.ejecutar("cancelar", b, db_path=db)
    for job_id in (a, b):
        assert acciones.ejecutar("reintentar", job_id, db_path=db)["code"] == "JOB_RETRIED"
        assert _estado(db, job_id) == "pending"


def test_un_trabajo_que_no_existe_se_dice(db):
    with pytest.raises(acciones.AccionRechazada) as exc:
        acciones.ejecutar("cancelar", "no-existe", db_path=db)
    assert exc.value.code == "JOB_NOT_FOUND"


def test_la_regla_se_aplica_al_estado_de_AHORA_no_al_leido(db):
    """Carrera: entre leer y escribir, el estado cambio. No se escribe."""
    job_id = job_store.create_job("leyenda", job_type="echo", db_path=db)
    hecho = job_store.transicion_manual(job_id, "ignorar", {"failed"}, db_path=db)
    assert hecho == {"ok": False, "previo": "pending"}
    assert _estado(db, job_id) == "pending"


# ===========================================================================
# 2. Fallo permanente: solo con confirmacion expresa
# ===========================================================================

def test_un_fallo_permanente_no_se_reintenta_sin_confirmacion(db):
    codigo = sorted(PERMANENTES)[0]
    job_id = _fallado(db, job_type="ingest_v3", codigo=codigo)
    assert acciones.disponibles(job_store.get_job(job_id, db_path=db))["permanente"]
    with pytest.raises(acciones.AccionRechazada) as exc:
        acciones.ejecutar("reintentar", job_id, db_path=db)
    assert exc.value.code == "JOB_RETRY_PERMANENT"
    assert _estado(db, job_id) == "failed"
    # Con la confirmacion expresa, si.
    assert acciones.ejecutar("reintentar", job_id, db_path=db, forzar=True)["code"] == "JOB_RETRIED"
    assert _estado(db, job_id) == "pending"


def test_un_fallo_transitorio_se_reintenta_sin_mas(db):
    job_id = _fallado(db, job_type="ingest_v3", codigo="GRAPH_OBSERVATION_UNAVAILABLE")
    assert "GRAPH_OBSERVATION_UNAVAILABLE" not in PERMANENTES
    assert not acciones.disponibles(job_store.get_job(job_id, db_path=db))["permanente"]
    assert acciones.ejecutar("reintentar", job_id, db_path=db)["code"] == "JOB_RETRIED"


def test_sin_declaracion_legible_se_trata_como_permanente(db, monkeypatch):
    """Falla CERRADO: si no se puede saber, se pide la confirmacion."""
    job_id = _fallado(db, job_type="ingest_v3", codigo="CUALQUIERA")
    monkeypatch.setattr(acciones, "codigos_permanentes", lambda _t: None)
    with pytest.raises(acciones.AccionRechazada) as exc:
        acciones.ejecutar("reintentar", job_id, db_path=db)
    assert exc.value.code == "JOB_RETRY_PERMANENT"


# ===========================================================================
# 3. La consola usa la MISMA logica
# ===========================================================================

def test_la_consola_aplica_las_mismas_reglas(db, capsys):
    from cli import jobs as cli_jobs

    codigo = sorted(PERMANENTES)[0]
    job_id = _fallado(db, job_type="ingest_v3", codigo=codigo)
    assert cli_jobs.main(["--db", db, "retry", "--id", job_id]) == 1
    assert "JOB_RETRY_PERMANENT" in capsys.readouterr().err
    assert _estado(db, job_id) == "failed"
    assert cli_jobs.main(["--db", db, "retry", "--id", job_id, "--forzar"]) == 0
    assert "JOB_RETRIED" in capsys.readouterr().out
    assert cli_jobs.main(["--db", db, "ignore", "--id", job_id]) == 0
    assert _estado(db, job_id) == "ignored"
    assert cli_jobs.main(["--db", db, "cancel", "--id", job_id]) == 1
    assert "JOB_CANCEL_NOT_ALLOWED" in capsys.readouterr().err


# ===========================================================================
# 4. Cancelar uno EN CURSO detiene su proceso de verdad
# ===========================================================================

#: El plazo del trabajo de prueba. Muy por encima de lo que tarda en verse una
#: cancelacion (un tramo de espera + la vigilancia del worker, ~2 s): si la
#: prueba tarda la MITAD del plazo, es que la cancelacion no detuvo nada y se
#: espero al plazo.
PLAZO = 45


def _duerme_y_anota_pid(ruta: str):
    def _hijo():
        Path(ruta).write_text(str(os.getpid()), encoding="utf-8")
        time.sleep(PLAZO * 3)
        return {"no": "deberia llegar"}
    return _hijo


def _espera_fichero(ruta: Path, segundos: float = 20.0) -> int:
    limite = time.monotonic() + segundos
    while time.monotonic() < limite:
        if ruta.exists() and ruta.read_text(encoding="utf-8").strip():
            return int(ruta.read_text(encoding="utf-8"))
        time.sleep(0.05)
    raise AssertionError(f"el hijo no llego a arrancar ({ruta})")


def test_ejecutar_aislado_detiene_al_hijo_cuando_cancelan(tmp_path):
    marca = tmp_path / "pid"
    evento = threading.Event()
    limites.registrar_cancelacion(evento)
    try:
        def _cancelar_cuando_arranque():
            _espera_fichero(marca)
            evento.set()

        hilo = threading.Thread(target=_cancelar_cuando_arranque, daemon=True)
        hilo.start()
        inicio = time.monotonic()
        with pytest.raises(limites.TrabajoCancelado):
            limites.ejecutar_aislado(_duerme_y_anota_pid(str(marca)),
                                     segundos=PLAZO, memoria_mb=256)
        tardo = time.monotonic() - inicio
    finally:
        limites.registrar_cancelacion(None)
    pid = int(marca.read_text(encoding="utf-8"))
    assert not _pid_vivo(pid), f"el proceso {pid} del trabajo SIGUE VIVO tras cancelar"
    assert tardo < PLAZO / 2, f"la cancelacion tardo {tardo:.1f}s: no detuvo, espero al plazo"


def test_sin_cancelacion_el_plazo_sigue_mandando(tmp_path):
    """La espera por tramos no cambia el plazo: sin cancelar, TiempoAgotado."""
    limites.registrar_cancelacion(threading.Event())
    try:
        with pytest.raises(limites.TiempoAgotado):
            limites.ejecutar_aislado(_duerme_y_anota_pid(str(tmp_path / "pid")),
                                     segundos=2, memoria_mb=256)
    finally:
        limites.registrar_cancelacion(None)


def test_el_worker_detiene_el_proceso_de_un_trabajo_cancelado(db, tmp_path, monkeypatch):
    """De punta a punta: worker real, cancelacion por `jobs.acciones`."""
    marca = tmp_path / "pid"

    def _handler(payload: dict) -> dict:
        return limites.ejecutar_aislado(_duerme_y_anota_pid(str(marca)),
                                        segundos=PLAZO, memoria_mb=256)

    monkeypatch.setitem(worker.HANDLERS, "j1_dormir", _handler)
    monkeypatch.setattr(worker._Latido, "VIGILANCIA_SEGUNDOS", 0.2)
    job_id = job_store.create_job("leyenda", job_type="j1_dormir", db_path=db)

    resultado: dict = {}

    def _correr():
        inicio = time.monotonic()
        resultado["procesado"] = worker.process_one("w-j1", None, None, db)
        resultado["tardo"] = time.monotonic() - inicio

    hilo = threading.Thread(target=_correr, daemon=True)
    hilo.start()
    pid = _espera_fichero(marca)
    assert _pid_vivo(pid)
    assert _estado(db, job_id) == "running"
    assert acciones.ejecutar("cancelar", job_id, db_path=db)["code"] == "JOB_CANCEL_STOPPING"
    hilo.join(60)
    assert not hilo.is_alive(), "el worker NO volvio tras cancelar: el trabajo sigue corriendo"
    assert resultado["procesado"] is True
    assert resultado["tardo"] < PLAZO / 2, (
        f"el worker tardo {resultado['tardo']:.1f}s: la cancelacion NO detuvo el proceso, espero al plazo")
    assert not _pid_vivo(pid), f"el proceso {pid} del trabajo SIGUE VIVO tras cancelar"
    job = job_store.get_job(job_id, db_path=db)
    assert job["status"] == "cancelled", "el worker escribio un desenlace encima de la cancelacion"
    assert job["attempts"] == 0, "la cancelacion gasto un intento como si fuera un fallo"
