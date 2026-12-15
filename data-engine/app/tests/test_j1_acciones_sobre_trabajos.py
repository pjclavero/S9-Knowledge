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


def _rechazada(mensaje: str, accion: str, job_id: str, db: str, **kw):
    """La accion TIENE que rechazarse. Si no, el rojo dice POR QUE (con `mensaje`).

    `pytest.raises` solo dice «DID NOT RAISE», que es igual para cualquier
    regla rota: el calibrador no podria distinguir que garantia cayo.
    """
    try:
        acciones.ejecutar(accion, job_id, db_path=db, **kw)
    except acciones.AccionRechazada as exc:
        return exc
    pytest.fail(mensaje)


def _fallado(db: str, *, job_type: str = "echo", codigo: str | None = None) -> str:
    job_id = job_store.create_job("leyenda", job_type=job_type, db_path=db,
                                  max_attempts=1)
    assert job_store.claim_next_job("w1", db_path=db)["job_id"] == job_id
    assert job_store.mark_failed(job_id, f"{codigo or 'X'}: frase", retry=False,
                                 db_path=db, error_code=codigo)
    assert _estado(db, job_id) == "failed"
    return job_id


def _pid_vivo(pid: int) -> bool:
    """¿Sigue vivo? Un zombi (muerto, pendiente de que su padre lo recoja) NO."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # pragma: no cover - otro usuario con el mismo pid
        return True
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as f:
            estado = f.read().rsplit(")", 1)[1].split()[0]
        return estado not in ("Z", "X")
    except (OSError, IndexError):
        return True


def _muere_pronto(pid: int, segundos: float = 15.0) -> bool:
    """El nieto huerfano lo recoge `init`: se le da un margen para que conste."""
    limite = time.monotonic() + segundos
    while time.monotonic() < limite:
        if not _pid_vivo(pid):
            return True
        time.sleep(0.1)
    return False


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
    exc = _rechazada(f"J1-M1: se admitio reintentar un trabajo en estado {estado}",
                     "reintentar", job_id, db)
    assert exc.code == "JOB_RETRY_NOT_ALLOWED"
    assert exc.estado == estado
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
    assert hecho == {"ok": False, "previo": "pending"}, (
        f"J1-M6: la transicion manual escribio sin mirar el estado de AHORA: {hecho}")
    assert _estado(db, job_id) == "pending"


# ===========================================================================
# 2. Fallo permanente: solo con confirmacion expresa
# ===========================================================================

def test_un_fallo_permanente_no_se_reintenta_sin_confirmacion(db):
    codigo = sorted(PERMANENTES)[0]
    job_id = _fallado(db, job_type="ingest_v3", codigo=codigo)
    assert acciones.disponibles(job_store.get_job(job_id, db_path=db))["permanente"]
    exc = _rechazada("J1-M2: un fallo PERMANENTE se reintento sin confirmacion expresa",
                     "reintentar", job_id, db)
    assert exc.code == "JOB_RETRY_PERMANENT"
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
    exc = _rechazada("J1-M3: sin declaracion legible el fallo se trato como transitorio",
                     "reintentar", job_id, db)
    assert exc.code == "JOB_RETRY_PERMANENT"


# ===========================================================================
# 3. La consola usa la MISMA logica
# ===========================================================================

def _codigo_de_consola(salida: str) -> str:
    """El CODIGO que la consola emite, leido por ESTRUCTURA: la salida de una
    accion es exactamente una linea `CODIGO: frase`, y el codigo es el primer
    campo. No se busca una subcadena en el texto: una frase que mencionase otro
    codigo no puede hacer pasar la prueba."""
    lineas = salida.splitlines()
    assert len(lineas) == 1, f"la consola debia emitir UNA linea: {lineas!r}"
    codigo, separador, _frase = lineas[0].partition(": ")
    assert separador, f"la linea no tiene la forma `CODIGO: frase`: {lineas[0]!r}"
    return codigo


def test_la_consola_aplica_las_mismas_reglas(db, capsys):
    from cli import jobs as cli_jobs

    codigo = sorted(PERMANENTES)[0]
    job_id = _fallado(db, job_type="ingest_v3", codigo=codigo)
    rc = cli_jobs.main(["--db", db, "retry", "--id", job_id])
    assert rc == 1, "J1-M2: la consola reintento un fallo PERMANENTE sin confirmacion"
    salida = capsys.readouterr()
    assert _codigo_de_consola(salida.err) == "JOB_RETRY_PERMANENT"
    assert salida.out == ""
    assert _estado(db, job_id) == "failed"
    assert cli_jobs.main(["--db", db, "retry", "--id", job_id, "--forzar"]) == 0
    salida = capsys.readouterr()
    assert _codigo_de_consola(salida.out) == "JOB_RETRIED"
    assert _estado(db, job_id) == "pending"
    assert cli_jobs.main(["--db", db, "ignore", "--id", job_id]) == 0
    capsys.readouterr()
    assert _estado(db, job_id) == "ignored"
    assert cli_jobs.main(["--db", db, "cancel", "--id", job_id]) == 1
    salida = capsys.readouterr()
    assert _codigo_de_consola(salida.err) == "JOB_CANCEL_NOT_ALLOWED"
    assert _estado(db, job_id) == "ignored"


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
        try:
            limites.ejecutar_aislado(_duerme_y_anota_pid(str(marca)),
                                     segundos=PLAZO, memoria_mb=256)
        except limites.TrabajoCancelado:
            pass
        except limites.TiempoAgotado:
            pytest.fail("J1-M4: la cancelacion no se vio hasta agotar el plazo")
        else:
            pytest.fail("J1-M4: el trabajo cancelado termino como si nada")
        tardo = time.monotonic() - inicio
    finally:
        limites.registrar_cancelacion(None)
    pid = int(marca.read_text(encoding="utf-8"))
    assert not _pid_vivo(pid), f"el proceso {pid} del trabajo SIGUE VIVO tras cancelar"
    assert tardo < PLAZO / 2, (
        f"J1-M4: la cancelacion tardo {tardo:.1f}s: no detuvo, espero al plazo")


def test_sin_cancelacion_el_plazo_sigue_mandando(tmp_path):
    """La espera por tramos no cambia el plazo: sin cancelar, TiempoAgotado."""
    limites.registrar_cancelacion(threading.Event())
    try:
        with pytest.raises(limites.TiempoAgotado):
            limites.ejecutar_aislado(_duerme_y_anota_pid(str(tmp_path / "pid")),
                                     segundos=2, memoria_mb=256)
    finally:
        limites.registrar_cancelacion(None)


def _cancelar_al_arrancar(marca: Path) -> threading.Event:
    evento = threading.Event()

    def _cancelar():
        _espera_fichero(marca)
        evento.set()

    threading.Thread(target=_cancelar, daemon=True).start()
    return evento


def test_con_el_manejador_del_worker_el_hijo_muere_por_SIGTERM_sin_esperar_al_SIGKILL(
    tmp_path, monkeypatch
):
    """Como en `worker.py --loop`: el padre tiene un manejador de SIGTERM que solo
    pone una bandera. Heredado por el hijo, el SIGTERM de cancelar no le haria
    nada y habria que esperar a la gracia entera hasta el SIGKILL.

    Con que senal murio se lee del VALOR DE RETORNO de `limites._detener` (que
    devuelve `"SIGTERM"` si el hijo salio dentro de la gracia), no del texto del
    log: la redaccion del log puede cambiar sin que cambie el desenlace."""
    import signal

    desenlaces: list[str] = []
    detener_real = limites._detener

    def _detener_espiado(proceso):
        final = detener_real(proceso)
        desenlaces.append(final)
        return final

    monkeypatch.setattr(limites, "_detener", _detener_espiado)
    bandera = threading.Event()
    anterior = signal.signal(signal.SIGTERM, lambda *_: bandera.set())
    # Gracia ENORME: si el hijo no muere con el SIGTERM, la prueba lo nota.
    monkeypatch.setattr(limites, "GRACIA_AL_DETENER", float(PLAZO))
    marca = tmp_path / "pid"
    limites.registrar_cancelacion(_cancelar_al_arrancar(marca))
    try:
        inicio = time.monotonic()
        with pytest.raises(limites.TrabajoCancelado):
            limites.ejecutar_aislado(_duerme_y_anota_pid(str(marca)),
                                     segundos=PLAZO * 2, memoria_mb=256)
        tardo = time.monotonic() - inicio
    finally:
        limites.registrar_cancelacion(None)
        signal.signal(signal.SIGTERM, anterior)
    assert not bandera.is_set(), "el SIGTERM del hijo llego al proceso del worker"
    assert not _pid_vivo(int(marca.read_text(encoding="utf-8")))
    assert desenlaces == ["SIGTERM"], (
        f"J1-P4-sigterm: el hijo heredo el manejador del worker e ignoro el SIGTERM: "
        f"desenlaces de la detencion = {desenlaces}")
    assert tardo < PLAZO / 2, (
        f"J1-P4-sigterm: cancelar tardo {tardo:.1f}s: el hijo ignoro el SIGTERM y se "
        "espero a la gracia")


def _con_nieto(marca: Path, nieto: Path):
    """Un trabajo que lanza un NIETO (como `tesseract` o `pdftoppm`) y espera."""
    def _hijo():
        import subprocess

        proceso = subprocess.Popen(["sleep", str(PLAZO * 3)])
        nieto.write_text(str(proceso.pid), encoding="utf-8")
        marca.write_text(str(os.getpid()), encoding="utf-8")
        time.sleep(PLAZO * 3)
        return {"no": "deberia llegar"}
    return _hijo


def test_un_nieto_muere_al_cancelar(tmp_path):
    marca, nieto = tmp_path / "pid", tmp_path / "nieto"
    limites.registrar_cancelacion(_cancelar_al_arrancar(marca))
    try:
        with pytest.raises(limites.TrabajoCancelado):
            limites.ejecutar_aislado(_con_nieto(marca, nieto), segundos=PLAZO,
                                     memoria_mb=256)
    finally:
        limites.registrar_cancelacion(None)
    pid_nieto = int(nieto.read_text(encoding="utf-8"))
    assert _muere_pronto(pid_nieto), (
        f"J1-P4-nieto: el nieto {pid_nieto} SIGUE VIVO tras cancelar: no se paro al grupo")


def test_un_nieto_muere_al_vencer_el_plazo(tmp_path):
    marca, nieto = tmp_path / "pid", tmp_path / "nieto"
    limites.registrar_cancelacion(threading.Event())
    try:
        with pytest.raises(limites.TiempoAgotado):
            limites.ejecutar_aislado(_con_nieto(marca, nieto), segundos=3,
                                     memoria_mb=256)
    finally:
        limites.registrar_cancelacion(None)
    pid_nieto = int(nieto.read_text(encoding="utf-8"))
    assert _muere_pronto(pid_nieto), (
        f"J1-P4-nieto: el nieto {pid_nieto} SIGUE VIVO tras vencer el plazo: no se paro "
        "al grupo")


def _con_ocr_colgado(nieto: Path):
    """Un trabajo cuyo hijo lanza un binario del OCR por SU lanzador real
    (`knowledge_v3.multimodal.providers._proceso`, el de `tesseract` y
    `pdftoppm`) y se queda esperando, como un `tesseract` colgado. El binario
    anota su pid (`exec` lo conserva) antes de quedarse dormido."""
    def _hijo():
        from knowledge_v3.multimodal.providers import _proceso

        _proceso.ejecutar(
            ["sh", "-c", 'echo $$ > "$1.tmp" && mv "$1.tmp" "$1" && exec sleep 300',
             "sh", str(nieto)],
            timeout=PLAZO * 10)
        return {"no": "deberia llegar"}
    return _hijo


def _el_ocr_murio(pid: int) -> bool:
    """¿Murio? Si NO, se le mata aqui (que un rojo no deje un `sleep` suelto)."""
    if _muere_pronto(pid):
        return True
    try:
        os.kill(pid, 9)
    except OSError:
        pass
    return False


def test_el_binario_del_ocr_muere_al_cancelar_el_trabajo(tmp_path):
    """Punto 4 de la revision de #309: cancelar mata tambien al nieto del OCR."""
    nieto = tmp_path / "ocr"
    limites.registrar_cancelacion(_cancelar_al_arrancar(nieto))
    try:
        with pytest.raises(limites.TrabajoCancelado):
            limites.ejecutar_aislado(_con_ocr_colgado(nieto), segundos=PLAZO,
                                     memoria_mb=256)
    finally:
        limites.registrar_cancelacion(None)
    pid = _espera_fichero(nieto)
    assert _el_ocr_murio(pid), (
        f"J1-F1-ocr: el binario del OCR {pid} SIGUE VIVO tras cancelar el trabajo: "
        "salio del grupo del hijo y el killpg no lo alcanzo")


def test_el_binario_del_ocr_muere_al_vencer_el_plazo_del_trabajo(tmp_path):
    """Punto 4 de la revision de #309: vencer el plazo mata tambien al nieto del OCR."""
    nieto = tmp_path / "ocr"
    limites.registrar_cancelacion(threading.Event())
    try:
        with pytest.raises(limites.TiempoAgotado):
            limites.ejecutar_aislado(_con_ocr_colgado(nieto), segundos=5,
                                     memoria_mb=256)
    finally:
        limites.registrar_cancelacion(None)
    pid = _espera_fichero(nieto)
    assert _el_ocr_murio(pid), (
        f"J1-F1-ocr: el binario del OCR {pid} SIGUE VIVO tras vencer el plazo del "
        "trabajo: salio del grupo del hijo y el killpg no lo alcanzo")


def _con_nieto_terco(marca: Path, nieto: Path):
    """Un nieto que IGNORA el SIGTERM: solo muere con el SIGKILL al grupo. El hijo
    no avisa (marca) hasta que el nieto ha puesto su manejador."""
    def _hijo():
        import subprocess
        import sys

        listo = nieto.with_suffix(".listo")
        proceso = subprocess.Popen([
            sys.executable, "-c",
            "import signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "open(sys.argv[1], 'w').write('1'); time.sleep(%d)" % (PLAZO * 3),
            str(listo),
        ])
        nieto.write_text(str(proceso.pid), encoding="utf-8")
        limite = time.monotonic() + PLAZO
        while not listo.exists() and time.monotonic() < limite:
            time.sleep(0.05)
        marca.write_text(str(os.getpid()), encoding="utf-8")
        time.sleep(PLAZO * 3)
        return {"no": "deberia llegar"}
    return _hijo


def test_un_nieto_que_ignora_el_SIGTERM_muere_con_el_SIGKILL_al_grupo(tmp_path, monkeypatch):
    """El hijo muere con el SIGTERM; el nieto no. El SIGKILL al GRUPO tiene que
    llegar ANTES de recoger al hijo: recogido, el numero del grupo ya no es
    seguro y la senal no se envia (revision de #309). Si se recoge primero, el
    nieto sobrevive."""
    monkeypatch.setattr(limites, "GRACIA_AL_DETENER", 2.0)
    marca, nieto = tmp_path / "pid", tmp_path / "nieto"
    limites.registrar_cancelacion(_cancelar_al_arrancar(marca))
    try:
        with pytest.raises(limites.TrabajoCancelado):
            limites.ejecutar_aislado(_con_nieto_terco(marca, nieto), segundos=PLAZO,
                                     memoria_mb=256)
    finally:
        limites.registrar_cancelacion(None)
    pid_nieto = int(nieto.read_text(encoding="utf-8"))
    assert _muere_pronto(pid_nieto), (
        f"J1-P4-orden: el nieto {pid_nieto} que ignora SIGTERM SIGUE VIVO: el SIGKILL "
        "al grupo no llego antes de recoger al hijo")


def test_el_grupo_se_mata_antes_de_recoger_al_hijo(tmp_path, monkeypatch):
    """Prueba de ORDEN, sobre las llamadas reales al sistema: ningun `killpg` al
    numero del hijo despues del `waitpid` que lo recoge."""
    eventos: list = []
    killpg_real, waitpid_real = os.killpg, os.waitpid

    def _killpg(pgid, senal):
        eventos.append(("killpg", pgid))
        return killpg_real(pgid, senal)

    def _waitpid(pid, opciones):
        resultado = waitpid_real(pid, opciones)
        if resultado[0]:
            eventos.append(("recogido", resultado[0]))
        return resultado

    monkeypatch.setattr(os, "killpg", _killpg)
    monkeypatch.setattr(os, "waitpid", _waitpid)
    marca, nieto = tmp_path / "pid", tmp_path / "nieto"
    limites.registrar_cancelacion(_cancelar_al_arrancar(marca))
    try:
        with pytest.raises(limites.TrabajoCancelado):
            limites.ejecutar_aislado(_con_nieto(marca, nieto), segundos=PLAZO,
                                     memoria_mb=256)
    finally:
        limites.registrar_cancelacion(None)
    hijo = int(marca.read_text(encoding="utf-8"))
    senales = [i for i, (que, pid) in enumerate(eventos) if que == "killpg" and pid == hijo]
    recogida = [i for i, (que, pid) in enumerate(eventos) if que == "recogido" and pid == hijo]
    assert senales, f"J1-P4-orden: no se envio ninguna senal al grupo: {eventos}"
    assert recogida, f"J1-P4-orden: el hijo no se recogio: {eventos}"
    assert max(senales) < recogida[0], (
        f"J1-P4-orden: killpg al grupo {hijo} DESPUES de recoger al hijo: {eventos}")


def test_sobre_un_hijo_ya_recogido_no_se_envia_ninguna_senal(monkeypatch):
    """Recogido el hijo, su numero puede ser ya de otro grupo: ni `killpg` ni
    `kill`. Y `ProcessLookupError` es «ya no habia nadie», no un error."""
    llamadas: list = []
    monkeypatch.setattr(os, "killpg", lambda *a: llamadas.append(("killpg", a)))
    monkeypatch.setattr(os, "kill", lambda *a: llamadas.append(("kill", a)))

    class _Popen:
        returncode = 0

    class _Proceso:
        pid = 4242
        _popen = _Popen()

    limites._senal_al_grupo(_Proceso(), 9)
    assert llamadas == [], (
        f"J1-P4-recogido: se senalo a un hijo YA recogido (grupo ajeno?): {llamadas}")

    def _no_hay_nadie(*_a):
        raise ProcessLookupError()

    _Proceso._popen = type("_Vivo", (), {"returncode": None})()
    monkeypatch.setattr(os, "killpg", _no_hay_nadie)
    limites._senal_al_grupo(_Proceso(), 9)  # no levanta
    assert llamadas == [], f"J1-P4-recogido: tras ProcessLookupError se probo otra cosa: {llamadas}"


def _pid_muerto() -> int:
    """El pid de un proceso que ya termino y se recogio."""
    import subprocess

    hijo = subprocess.Popen(["true"])
    hijo.wait()
    return hijo.pid


def test_no_queda_ningun_review_tmp_de_un_trabajo_detenido(tmp_path):
    """`review_export` escribe en `.review-<pid>-*.tmp` y lo renombra; un SIGTERM
    no ejecuta su `finally`. Lo retira el padre, por el PID de SU hijo."""
    import tempfile

    propuestas = tmp_path / "propuestas"
    propuestas.mkdir()
    marca = tmp_path / "pid"

    def _deja_un_temporal():
        fd, _ruta = tempfile.mkstemp(prefix=f".review-{os.getpid()}-", suffix=".tmp",
                                     dir=propuestas)
        os.write(fd, b"a medio escribir")
        marca.write_text(str(os.getpid()), encoding="utf-8")
        time.sleep(PLAZO * 3)

    for detener in ("cancelar", "plazo"):
        limites.registrar_cancelacion(
            _cancelar_al_arrancar(marca) if detener == "cancelar" else threading.Event())
        try:
            with pytest.raises((limites.TrabajoCancelado, limites.TiempoAgotado)):
                limites.ejecutar_aislado(
                    _deja_un_temporal, segundos=PLAZO if detener == "cancelar" else 3,
                    memoria_mb=256, temporales=[(propuestas, ".review-{pid}-*.tmp")])
        finally:
            limites.registrar_cancelacion(None)
            marca.unlink(missing_ok=True)
        quedan = sorted(p.name for p in propuestas.glob(".review-*.tmp"))
        assert quedan == [], (
            f"J1-P4-temporales: {detener}: el trabajo detenido dejo temporales a medias: "
            f"{quedan}")


def test_el_temporal_de_otro_exportador_no_se_borra_nunca(tmp_path):
    """Revision de #310 (P3). Otro exportador VIVO escribe en la misma carpeta
    MIENTRAS el hijo corre: su temporal no es de este trabajo y no se toca,
    aunque no estuviera antes de lanzar al hijo. (Con «lo que no estaba antes»
    se borraba.)"""
    propuestas = tmp_path / "propuestas"
    propuestas.mkdir()
    marca = tmp_path / "pid"
    # El "otro exportador" es este mismo proceso de pruebas: vivo, y no es el hijo.
    ajeno = propuestas / f".review-{os.getpid()}-ajeno.tmp"

    def _el_otro_escribe_mientras_tanto():
        ajeno.write_text("de otro exportador", encoding="utf-8")
        marca.write_text(str(os.getpid()), encoding="utf-8")
        time.sleep(PLAZO * 3)

    limites.registrar_cancelacion(_cancelar_al_arrancar(marca))
    try:
        with pytest.raises(limites.TrabajoCancelado):
            limites.ejecutar_aislado(
                _el_otro_escribe_mientras_tanto, segundos=PLAZO, memoria_mb=256,
                temporales=[(propuestas, ".review-{pid}-*.tmp")])
    finally:
        limites.registrar_cancelacion(None)
    assert ajeno.exists(), (
        "J1-P3-temporal-ajeno: se borro el temporal de OTRO exportador vivo")


def test_al_arrancar_se_retiran_los_temporales_de_una_corrida_muerta(tmp_path):
    """Los de un hijo que murio sin que nadie limpiara (el worker cayo con el)
    se retiran al arrancar la siguiente corrida; los de un pid vivo, no."""
    propuestas = tmp_path / "propuestas"
    propuestas.mkdir()
    muerto = propuestas / f".review-{_pid_muerto()}-x.tmp"
    muerto.write_text("de una corrida muerta", encoding="utf-8")
    vivo = propuestas / f".review-{os.getpid()}-x.tmp"
    vivo.write_text("de un exportador vivo", encoding="utf-8")
    sin_pid = propuestas / ".review-sin-pid.tmp"
    sin_pid.write_text("no se sabe de quien es", encoding="utf-8")

    assert limites.ejecutar_aislado(lambda: {"ok": 1}, segundos=PLAZO, memoria_mb=256,
                                    temporales=[(propuestas, ".review-{pid}-*.tmp")]) \
        == {"ok": 1}
    assert not muerto.exists(), (
        "J1-P3-temporal-muerto: el temporal de una corrida muerta sigue ahi")
    assert vivo.exists(), "J1-P3-temporal-ajeno: se borro el temporal de un pid vivo"
    assert sin_pid.exists(), "se borro un temporal sin dueno identificable"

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
        f"J1-M5: el worker tardo {resultado['tardo']:.1f}s: la cancelacion NO detuvo "
        "el proceso, espero al plazo")
    assert not _pid_vivo(pid), f"el proceso {pid} del trabajo SIGUE VIVO tras cancelar"
    job = job_store.get_job(job_id, db_path=db)
    assert job["status"] == "cancelled", "el worker escribio un desenlace encima de la cancelacion"
    assert job["attempts"] == 0, "la cancelacion gasto un intento como si fuera un fallo"
