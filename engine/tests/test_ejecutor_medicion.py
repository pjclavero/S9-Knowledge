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

    for exc in (Cortado("SIGTERM"), cv.ParadaFinal("ollama_conexion")):
        def cortar(req, exc=exc):
            raise exc

        with pytest.raises(type(exc)):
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


# ------------------------------------------------------------------ carga única (una sola carga de Qwen)
from datetime import datetime, timedelta, timezone  # noqa: E402

from medicion.comparar_variantes import CargaUnica, ParadaFinal, escribir_parada, parada_previa  # noqa: E402

_AHORA = datetime(2026, 12, 23, 3, 50, tzinfo=timezone.utc)


def _ps(nombre="modelo", ctx=4096, quedan_s=1500, sin_ctx=False):
    m = {"name": nombre, "model": nombre,
         "expires_at": (_AHORA + timedelta(seconds=quedan_s)).isoformat().replace("+00:00", ".123456789+00:00")}
    if not sin_ctx:
        m["context_length"] = ctx
    return {"models": [m]}


def _carga(*estados):
    """CargaUnica cuya /api/ps devuelve los estados dados en orden (el último se repite)."""
    cola = list(estados)
    return CargaUnica("http://ollama.invalid", "modelo", 4096, ahora=lambda: _AHORA,
                      consultar=lambda: cola.pop(0) if len(cola) > 1 else cola[0])


@pytest.mark.parametrize("ps,motivo", [
    ({"models": []}, "modelo_no_residente"),
    (_ps(nombre="otro"), "modelo_no_residente"),
    (_ps(ctx=2048), "contexto_distinto"),
    (_ps(sin_ctx=True), "contexto_no_informado"),
    (_ps(quedan_s=30), "caduca_pronto"),
])
def test_carga_unica_no_envia_nada_si_el_modelo_no_esta_listo(ps, motivo):
    servidor = _Servidor()
    p = _proveedor(servidor, carga=_carga(ps))
    with pytest.raises(ParadaFinal) as e:
        p.generate(_REQ)
    assert e.value.motivo == motivo and servidor.cuerpos == []


def test_carga_unica_consulta_ps_antes_de_cada_peticion():
    servidor, carga = _Servidor(), _carga(_ps(), _ps(), {"models": []})
    p = _proveedor(servidor, carga=carga)
    p.generate(_REQ)
    p.generate(SimpleNamespace(**{**vars(_REQ), "prompt": "otro"}))
    assert carga.comprobaciones == 2 and len(servidor.cuerpos) == 2
    with pytest.raises(ParadaFinal):                 # el modelo se descargó: la tercera no se envía
        p.generate(SimpleNamespace(**{**vars(_REQ), "prompt": "tercero"}))
    assert len(servidor.cuerpos) == 2


def _respuesta_cortada_por_socket():
    """Servidor real que anuncia 500 bytes, manda 20 y cierra."""
    srv = socket.create_server(("127.0.0.1", 0))

    def servir():
        c, _ = srv.accept()
        c.recv(65536)
        c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 500\r\n\r\n"
                  b'{"message": {"conte')
        c.close()
        srv.close()
    threading.Thread(target=servir, daemon=True).start()
    return f"http://127.0.0.1:{srv.getsockname()[1]}"


@pytest.mark.parametrize("fallo,motivo", [
    ("conexion", "ollama_conexion"), ("5xx", "ollama_error_servidor"), ("cortada", "respuesta_cortada")])
def test_carga_unica_un_error_es_parada_final_sin_reintento(tmp_path, fallo, motivo):
    esperas, intentos = [], []
    guarda = Guarda(None, espera_s=60, reintentos=5, dormir=esperas.append, max_pausa_total_s=1200)
    if fallo == "cortada":
        p = Ollama(_respuesta_cortada_por_socket(), "modelo", 4096, Contador(1e9, 10**9), [], "generacion",
                   guarda=guarda, carga=_carga(_ps()), respuestas=Respuestas(tmp_path / "r.jsonl"))
        p.timeout_s = 5
    else:
        from medicion.comparar_variantes import _ErrorServidor

        def pedir(cuerpo):
            intentos.append(1)
            raise ConnectionRefusedError() if fallo == "conexion" else _ErrorServidor(503)
        p = _proveedor(_Servidor(), guarda=guarda, carga=_carga(_ps()), respuestas=Respuestas(tmp_path / "r.jsonl"))
        p._pedir = pedir
    with pytest.raises(ParadaFinal) as e:
        p.generate(_REQ)
    assert e.value.motivo == motivo and esperas == [] and len(intentos) <= 1
    assert not (tmp_path / "r.jsonl").exists() or (tmp_path / "r.jsonl").read_text() == ""


def test_tras_parada_final_no_se_reanuda_sin_autorizacion(tmp_path):
    escribir_parada(tmp_path, ParadaFinal("ollama_conexion", "ConnectionRefusedError"), 7)
    previa = parada_previa(tmp_path, reanudar=False)
    assert previa["motivo"] == "ollama_conexion" and previa["respuestas_grabadas"] == 7 and previa["hora"]
    assert parada_previa(tmp_path, reanudar=False) is not None          # sigue bloqueada
    assert parada_previa(tmp_path, reanudar=True) is None                # autorizada: se archiva
    assert not (tmp_path / "parada.json").exists() and (tmp_path / "parada-1.json").exists()
    assert parada_previa(tmp_path, reanudar=False) is None


_EMERG, _AMBIG = r"motivos=\S*bloqueo_manual", r"motivos=sin_respuesta"


def _guarda_estricta(codigo, esperas, carga=None, total=1200, timeout_s=5):
    return Guarda(_orden(codigo), timeout_s=timeout_s, espera_s=60, reintentos=60, dormir=esperas.append,
                  max_pausa_total_s=total, emergencia=_EMERG, ambigua=_AMBIG,
                  tras_espera=carga.comprobar if carga else None)


def _dice(texto, rc=1):
    return f"print({texto!r}); raise SystemExit({rc})"


def test_guarda_emergencia_es_parada_final_inmediata():
    esperas, servidor = [], _Servidor()
    g = _guarda_estricta(_dice("DENEGADO motivos=prodguard,bloqueo_manual"), esperas)
    with pytest.raises(ParadaFinal) as e:
        _proveedor(servidor, guarda=g, carga=_carga(_ps())).generate(_REQ)
    assert e.value.motivo == "emergencia_guarda" and esperas == [] and servidor.cuerpos == []


def test_guarda_ambigua_una_sola_espera_y_tiempo_agotado_igual():
    esperas, servidor = [], _Servidor()
    g = _guarda_estricta(_dice("DENEGADO motivos=sin_respuesta"), esperas)
    with pytest.raises(ParadaFinal) as e:
        _proveedor(servidor, guarda=g, carga=_carga(_ps())).generate(_REQ)
    assert e.value.motivo == "guarda_ambigua_persistente" and esperas == [60] and servidor.cuerpos == []
    esperas2 = []
    g2 = _guarda_estricta("import time; time.sleep(30)", esperas2, timeout_s=0.3)
    with pytest.raises(ParadaFinal) as e:
        _proveedor(servidor, guarda=g2, carga=_carga(_ps())).generate(_REQ)
    assert e.value.motivo == "guarda_ambigua_persistente" and esperas2 == [60]


def test_guarda_denegada_pausa_acotada_y_comprueba_residencia(tmp_path):
    esperas, servidor = [], _Servidor()
    g = _guarda_estricta(_dice("DENEGADO motivos=prodguard"), esperas, total=200)
    with pytest.raises(ParadaFinal) as e:                # 3 esperas de 60 s caben en 200; la cuarta no
        _proveedor(servidor, guarda=g, carga=_carga(_ps())).generate(_REQ)
    assert e.value.motivo == "pausa_agotada" and esperas == [60, 60, 60] and servidor.cuerpos == []
    esperas2 = []
    carga = _carga({"models": []})                      # tras la primera espera ya no está residente
    g2 = _guarda_estricta(_dice("DENEGADO motivos=prodguard"), esperas2, carga=carga)
    with pytest.raises(ParadaFinal) as e:
        _proveedor(servidor, guarda=g2, carga=carga).generate(_REQ)
    assert e.value.motivo == "modelo_no_residente" and esperas2 == [60] and servidor.cuerpos == []
    marca = tmp_path / "permitir"                       # denegado y luego permitido: continúa
    esperas3 = []
    codigo = (f"import pathlib,sys; ok=pathlib.Path({str(marca)!r}).exists(); "
              f"print('PERMITIDO' if ok else 'DENEGADO motivos=prodguard'); sys.exit(0 if ok else 1)")
    g3 = _guarda_estricta(codigo, esperas3)
    g3.dormir = lambda s: (esperas3.append(s), marca.write_text(""))
    assert _proveedor(servidor, guarda=g3, carga=_carga(_ps())).generate(_REQ).text == "respuesta 1"
    assert esperas3 == [60]
