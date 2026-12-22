"""Ejecutor de medición (`medicion/comparar_variantes.py`): guarda por petición, keep_alive y reanudación.

Sin Ollama: `_pedir` se sustituye por un doble que cuenta las peticiones. La guarda es una orden real
(el intérprete de Python), ejecutada sin shell.
"""
from __future__ import annotations

import os
import shlex
import signal
import socket
import sys
import threading
import time
import urllib.error
from types import SimpleNamespace

import pytest

from medicion.comparar_variantes import (Contador, Cortado, Guarda, GuardaDenegada, Ollama, Respuestas,
                                         instalar_corte)


def _orden(codigo: str) -> str:
    return shlex.join([sys.executable, "-c", codigo])


class _Servidor:
    def __init__(self):
        self.cuerpos: list[dict] = []

    def __call__(self, cuerpo):
        self.cuerpos.append(cuerpo)
        texto = f"respuesta {len(self.cuerpos)}"
        return {"message": {"content": texto}, "done_reason": "stop", "prompt_eval_count": 10, "eval_count": 5,
                "prompt_eval_duration": 10**9, "eval_duration": 10**9, "load_duration": 0}


def _proveedor(servidor, **kw):
    p = Ollama("http://ollama.invalid", "modelo", 4096, Contador(1e9, 10**9), [], "generacion", **kw)
    p._pedir = servidor
    return p


_REQ = SimpleNamespace(system="sistema", prompt="texto del fragmento", temperature=0.0, max_tokens=64, json_schema=None)


def test_denegado_no_envia_ninguna_peticion():
    servidor = _Servidor()
    guarda = Guarda(_orden("raise SystemExit(1)"), timeout_s=5, espera_s=0, reintentos=2, dormir=lambda s: None)
    p = _proveedor(servidor, guarda=guarda)
    with pytest.raises(GuardaDenegada):
        p.generate(_REQ)
    with pytest.raises(GuardaDenegada):      # agotada: tampoco la siguiente
        p.generate(_REQ)
    assert servidor.cuerpos == []
    assert guarda.denegaciones == 3 and guarda.agotada


def test_orden_inexistente_es_denegada():
    guarda = Guarda("/orden-que-no-existe-s9k", reintentos=0)
    assert not guarda.permitido()


def test_denegado_y_luego_permitido_continua(tmp_path):
    marca = tmp_path / "permitir"
    codigo = f"import pathlib,sys; sys.exit(0 if pathlib.Path({str(marca)!r}).exists() else 1)"
    esperas = []

    def dormir(s):
        esperas.append(s)
        if len(esperas) == 2:
            marca.write_text("")

    servidor = _Servidor()
    guarda = Guarda(_orden(codigo), timeout_s=5, espera_s=7, reintentos=5, dormir=dormir)
    p = _proveedor(servidor, guarda=guarda, keep_alive="30m")
    r = p.generate(_REQ)
    assert r.text == "respuesta 1" and len(servidor.cuerpos) == 1
    assert guarda.denegaciones == 2 and esperas == [7, 7] and not guarda.agotada
    # la espera no es inferencia: el contador solo suma los segundos que da Ollama
    assert p.contador.s == 2.0
    cuerpo = servidor.cuerpos[0]
    assert cuerpo["keep_alive"] == "30m" and cuerpo["options"]["num_ctx"] == 4096


def test_tiempo_agotado_cuenta_como_denegado():
    guarda = Guarda(_orden("import time; time.sleep(30)"), timeout_s=0.3, espera_s=0, reintentos=0)
    servidor = _Servidor()
    with pytest.raises(GuardaDenegada):
        _proveedor(servidor, guarda=guarda).generate(_REQ)
    assert servidor.cuerpos == [] and guarda.denegaciones == 1


def test_reanudacion_no_repite_las_respuestas_grabadas(tmp_path):
    ruta = tmp_path / "respuestas.jsonl"
    otra = SimpleNamespace(**{**vars(_REQ), "prompt": "otro fragmento"})
    s1 = _Servidor()
    p1 = _proveedor(s1, respuestas=Respuestas(ruta), keep_alive="30m")
    assert [p1.generate(_REQ).text, p1.generate(_REQ).text] == ["respuesta 1", "respuesta 2"]
    # corte a mitad de escritura: la última línea queda truncada y se ignora
    with ruta.open("a") as f:
        f.write('{"clave": "abc", "respu')
    s2 = _Servidor()
    p2 = _proveedor(s2, respuestas=Respuestas(ruta), keep_alive="5m")   # keep_alive no cambia la huella
    textos = [p2.generate(_REQ).text, p2.generate(_REQ).text, p2.generate(otra).text]
    assert textos == ["respuesta 1", "respuesta 2", "respuesta 1"]
    assert [c["messages"][-1]["content"] for c in s2.cuerpos] == ["otro fragmento"]   # solo la que faltaba
    assert [x["reproducida"] for x in p2.registro] == [True, True, False]
    assert p2.contador.tokens == 45   # las reproducidas cuentan en el presupuesto
    assert len(Respuestas(ruta).previas[Respuestas.clave(s2.cuerpos[0] | {})]) == 1


def test_error_de_conexion_es_pausa_y_luego_continua():
    servidor, fallos, esperas = _Servidor(), [], []

    def pedir(cuerpo):
        if len(fallos) < 2:
            fallos.append(1)
            raise urllib.error.URLError(ConnectionRefusedError())
        return servidor(cuerpo)

    guarda = Guarda(None, espera_s=60, reintentos=2, dormir=esperas.append)
    p = _proveedor(servidor, guarda=guarda)
    p._pedir = pedir
    assert p.generate(_REQ).text == "respuesta 1"          # sin excepción: el fragmento no falla
    assert guarda.pausas["ollama_conexion"] == 2 and esperas == [60, 60] and not guarda.agotada
    assert p.contador.s == 2.0                              # la espera no es inferencia
    p._pedir = lambda c: (_ for _ in ()).throw(urllib.error.URLError(ConnectionRefusedError()))
    with pytest.raises(GuardaDenegada):                     # agotadas las pausas seguidas: salida ordenada
        p.generate(SimpleNamespace(**{**vars(_REQ), "prompt": "otro"}))
    assert guarda.agotada and guarda.pausas["ollama_conexion"] == 5


def test_sigterm_cierra_la_peticion_en_curso_y_conserva_lo_grabado(tmp_path):
    """Un servidor que no responde nunca: SIGTERM corta ya la conexión (el servidor ve el cierre) y lo
    grabado antes se conserva."""
    srv = socket.create_server(("127.0.0.1", 0))
    visto = {}

    def servir():
        c, _ = srv.accept()
        c.settimeout(10)
        c.recv(65536)
        visto["peticion"] = time.monotonic()
        try:
            while c.recv(65536):                     # resto de la petición; vacío = el cliente cerró
                pass
            visto["cierre"] = time.monotonic()
        except OSError as e:                         # cierre abrupto del cliente: también es cierre
            visto["cierre"], visto["error"] = time.monotonic(), type(e).__name__
        c.close()

    hilo = threading.Thread(target=servir, daemon=True)
    hilo.start()
    ruta = tmp_path / "respuestas.jsonl"
    s1 = _Servidor()
    previo = _proveedor(s1, respuestas=Respuestas(ruta))
    previo.generate(_REQ)                            # una respuesta ya grabada
    p = Ollama(f"http://127.0.0.1:{srv.getsockname()[1]}", "modelo", 4096, Contador(1e9, 10**9), [], "generacion",
               respuestas=Respuestas(ruta))
    p.timeout_s = 8                                  # con una regresión, la prueba falla en vez de colgarse
    anterior = instalar_corte()
    try:
        threading.Timer(0.5, lambda: os.kill(os.getpid(), signal.SIGTERM)).start()
        with pytest.raises(Cortado):
            p.generate(SimpleNamespace(**{**vars(_REQ), "prompt": "petición lenta"}))
        senal = time.monotonic()
    finally:
        signal.signal(signal.SIGTERM, anterior)
    hilo.join(5)
    srv.close()
    assert "peticion" in visto and visto["cierre"] - visto["peticion"] < 2.0
    assert visto["cierre"] <= senal + 0.5
    assert len(Respuestas(ruta).previas) == 1         # lo grabado sigue, la cortada no se graba


def test_el_corte_no_lo_absorbe_el_motor_ni_una_pausa():
    """`Cortado` atraviesa el motor (no es un fallo de fragmento) y, cortando, ninguna pausa espera."""
    from fabricas import GeneradorFalso, VerificadorFalso, ejecutar, fragmento
    import medicion.comparar_variantes as cv

    def cortar(req):
        raise Cortado("SIGTERM")

    with pytest.raises(Cortado):
        ejecutar([fragmento("Irene Valdés fundó la Compañía Blanca.")], GeneradorFalso(cortar), VerificadorFalso())
    esperas = []
    guarda = Guarda(None, espera_s=60, reintentos=5, dormir=esperas.append)
    cv._CORTANDO.set()
    try:
        with pytest.raises(Cortado):
            guarda.pausa("ollama_conexion")
    finally:
        cv._CORTANDO.clear()
    assert esperas == []
