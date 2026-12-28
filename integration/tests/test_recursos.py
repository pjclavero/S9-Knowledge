"""Coordinador de recursos: admisión por memoria, espera, liberación al fallar o morir, sin inanición,
y proceso único de modelos. Sin modelos: memoria y RSS inyectados; procesos reales solo donde la
garantía es justamente la del sistema operativo (muerte del proceso)."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from s9k_integracion.recursos import TIPOS, Coordinador, EsperaAgotada, PRESUPUESTO, ReservaImposible, inicio_proceso
from s9k_integracion.servicio_modelos import ServicioModelos, pedir

RAIZ = Path(__file__).resolve().parents[2]


class Reloj:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _coord(tmp_path, memoria=10_000, rss=None, **kw):
    mem = {"v": memoria}
    c = Coordinador(tmp_path / "cola", capacidad_mib=kw.pop("capacidad_mib", 5000), margen_mib=kw.pop("margen_mib", 200),
                    intervalo_s=0.01, memoria=lambda: mem["v"], rss=rss or (lambda pids: 0), **kw)
    return c, mem


def _proceso_vivo():
    """Un proceso real que el sistema puede matar: dueño de una reserva."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def test_admision_por_capacidad_y_liberacion(tmp_path):
    c, _ = _coord(tmp_path)
    a = c.solicitar("evaluacion", 3000)
    b = c.solicitar("ocr", 2500)
    assert c.intentar(a) and not c.intentar(b)          # 3000 + 2500 > 5000
    c.liberar(a)
    assert c.intentar(b)


def test_admision_por_memoria_real_y_crecimiento_de_las_vivas(tmp_path):
    rss = {"v": 500}
    c, mem = _coord(tmp_path, memoria=3000, rss=lambda pids: rss["v"])
    a = c.solicitar("ocr", 1000)
    assert c.intentar(a)
    b = c.solicitar("ingesta", 1000)
    # 3000 disponibles − (1000 reservados − 500 usados) − 200 de margen = 2300 ≥ 1000
    assert c.intentar(b)
    c.liberar(b)
    mem["v"] = 1600                                     # 1600 − 500 − 200 = 900 < 1000: espera
    b = c.solicitar("ingesta", 1000)
    assert not c.intentar(b)
    rss["v"] = 1000                                     # la viva ya usa toda su reserva: 1600 − 0 − 200 ≥ 1000
    assert c.intentar(b)


def test_la_cola_espera_y_entra_sola_al_liberarse(tmp_path):
    c, _ = _coord(tmp_path)
    a = c.solicitar("evaluacion", 4000)
    assert c.intentar(a)
    hecho = {}

    def otro():
        with c.reservar("ocr", 2000) as t:
            hecho["t"] = t

    h = threading.Thread(target=otro)
    h.start()
    time.sleep(0.2)
    assert "t" not in hecho and [x["ticket"] for x in c.estado()["cola"]]
    c.liberar(a)
    h.join(5)
    assert "t" in hecho and c.estado()["reservas"] == []


def test_liberacion_si_el_bloque_falla_y_espera_maxima(tmp_path):
    c, _ = _coord(tmp_path)
    with pytest.raises(RuntimeError):
        with c.reservar("evaluacion", 4000):
            raise RuntimeError("fallo del trabajo")
    assert c.estado()["reservas"] == []
    a = c.solicitar("evaluacion", 4000)
    assert c.intentar(a)
    with pytest.raises(EsperaAgotada):
        with c.reservar("ocr", 2000, espera_max_s=0.05):
            pass
    assert c.estado()["cola"] == []                     # la petición caducada no queda en la cola


def test_liberacion_al_morir_el_proceso_duenio(tmp_path):
    c, _ = _coord(tmp_path)
    p = _proceso_vivo()
    try:
        a = c.solicitar("evaluacion", 4000, pid=p.pid)
        assert c.intentar(a)
        b = c.solicitar("ocr", 2000)
        assert not c.intentar(b)
        p.kill()
        p.wait()
        assert c.intentar(b)                            # nadie limpió a mano
    finally:
        p.kill()


def test_peticion_en_cola_de_proceso_muerto_no_bloquea(tmp_path):
    c, _ = _coord(tmp_path)
    p = _proceso_vivo()
    a = c.solicitar("evaluacion", 4000, pid=p.pid)      # primera de la cola
    p.kill()
    p.wait()
    b = c.solicitar("ocr", 4500)
    assert c.intentar(b)
    with pytest.raises(KeyError):
        c.intentar(a)


def test_sin_inanicion(tmp_path):
    reloj = Reloj()
    c, _ = _coord(tmp_path, reloj=reloj, max_adelanto_s=60)
    viva = c.solicitar("ocr", 2000)
    assert c.intentar(viva)
    grande = c.solicitar("evaluacion", 4000)            # no cabe con la viva
    assert not c.intentar(grande)
    peq = c.solicitar("ingesta", 500)                   # puede adelantar: la grande lleva poco
    assert c.intentar(peq)
    c.liberar(peq)
    reloj.t += 61                                       # la grande ya esperó demasiado
    peq2 = c.solicitar("ingesta", 500)
    assert not c.intentar(peq2)                         # nadie la adelanta
    c.liberar(viva)
    assert c.intentar(grande)
    assert c.intentar(peq2)                             # ya no hay a quién adelantar y cabe


def test_reserva_imposible_se_rechaza_al_pedirla(tmp_path):
    c, _ = _coord(tmp_path, capacidad_mib=4000)
    with pytest.raises(ReservaImposible):
        c.solicitar("modelos")


def test_presupuesto_de_la_maquina_cabe_y_las_reservas_con_stanza_tienen_ventana():
    assert sum(v for k, v in PRESUPUESTO.tabla() if k not in ("objetivo", "sin asignar hasta la memoria total")) \
        == PRESUPUESTO.objetivo <= PRESUPUESTO.total
    for tipo in ("modelos", "stanza_coref", "evaluacion", "pruebas_modelos"):
        assert TIPOS[tipo].reserva_mib <= PRESUPUESTO.capacidad and TIPOS[tipo].ventana_max


def test_envoltorio_cli_reserva_y_libera_al_matarlo(tmp_path):
    d = tmp_path / "cola"
    env = dict(os.environ, S9K_RECURSOS_DIR=str(d), PYTHONPATH=os.pathsep.join([str(RAIZ / "contracts"), str(RAIZ / "integration")]))
    marca = tmp_path / "hijo.pid"
    orden = [sys.executable, "-m", "s9k_integracion.recursos", "ejecutar", "--tipo", "pruebas", "--",
             sys.executable, "-c", f"import os,time; open({str(marca)!r},'w').write(str(os.getpid())); time.sleep(60)"]
    p = subprocess.Popen(orden, env=env)
    try:
        for _ in range(200):
            if marca.exists() and marca.read_text():
                break
            time.sleep(0.05)
        hijo = int(marca.read_text())
        estado = json.loads((d / "estado.json").read_text())
        assert [r["tipo"] for r in estado["reservas"]] == ["pruebas"]   # ligera: no espera a la vigilancia
        p.send_signal(signal.SIGKILL)                  # el envoltorio muere sin limpiar
        p.wait()
        for _ in range(100):                           # el hijo muere con él (PDEATHSIG)
            if inicio_proceso(hijo) is None:
                break
            time.sleep(0.05)
        assert inicio_proceso(hijo) is None
        c = Coordinador(d)
        assert c.estado()["reservas"] == []
    finally:
        p.kill()


def test_proceso_de_modelos_carga_una_vez_y_cede_la_memoria(tmp_path):
    c, _ = _coord(tmp_path, capacidad_mib=6000)
    cargas = {"n": 0}

    def fabrica():
        cargas["n"] += 1
        return {"modelo": "doble"}, {"eco": lambda m, p: {"modelo": m["modelo"], "x": p["x"]}}

    s = ServicioModelos(c, fabrica, inactividad_s=30, ceder_s=0.3, tipo="modelos")
    motivo = {}
    h = threading.Thread(target=lambda: motivo.setdefault("m", s.servir()))
    h.start()
    for _ in range(200):
        if s.direccion.exists():
            break
        time.sleep(0.02)
    assert pedir(s.direccion, "eco", x=1)["resultado"] == {"modelo": "doble", "x": 1}
    assert pedir(s.direccion, "eco", x=2)["resultado"]["x"] == 2
    assert pedir(s.direccion, "estado")["cargas"] == 1 and cargas["n"] == 1
    assert pedir(s.direccion, "nada")["ok"] is False        # una petición mala no lo tumba
    assert [r["tipo"] for r in c.estado()["reservas"]] == ["modelos"]
    b = c.solicitar("ocr", 2000)                            # no cabe mientras viva el proceso de modelos
    assert not c.intentar(b)
    h.join(10)
    assert motivo["m"] == "cede" and c.intentar(b)


def test_proceso_de_modelos_del_producto_procesa_con_un_solo_motor(tmp_path):
    """La fábrica del producto: el motor (con Stanza dentro) se crea una vez para varias peticiones."""
    import motor_doble_b5

    from s9k_contrato.ids import config_id, derive_id, sha256_de
    from s9k_integracion import comprobacion
    from s9k_integracion.documentos import leer_fuente
    from s9k_integracion.fragmentacion import fragmentar
    from s9k_integracion.servicio_modelos import fabrica_producto
    from s9k_contrato.fuente import PriorContext
    from s9k_integracion.trazas import Traza

    creados = {"n": 0}
    original = motor_doble_b5.crear_motor

    def contar(**kw):
        creados["n"] += 1
        return original(**kw)

    motor_doble_b5.crear_motor_contado = contar
    args = comprobacion._argumentos(["--boveda", "boveda-a", "--documento", "a.txt=/dev/null", "--simulado",
                                      "--resultados", str(tmp_path / "r")])
    fab = fabrica_producto(lambda: comprobacion._proveedores(args, Traza(), None)[0], motor="motor_doble_b5:crear_motor_contado")
    c, _ = _coord(tmp_path, capacidad_mib=6000)
    s = ServicioModelos(c, fab, inactividad_s=1.0, ceder_s=30)
    h = threading.Thread(target=s.servir)
    h.start()
    for _ in range(200):
        if s.direccion.exists():
            break
        time.sleep(0.02)
    datos = "Roger de Flor nació en Brindisi. Sirvió a Federico.".encode()
    doc = leer_fuente(datos, nombre="a.txt")
    snap = config_id("prueba")
    for n in (1, 2):
        run = derive_id("run", "boveda-a", str(n))
        chunks = fragmentar(doc, vault_id="boveda-a", vault_path="a.txt", source_hash=sha256_de(datos), document_revision=1,
                            run_id=run, job_id=derive_id("job", "boveda-a", str(n)), config_snapshot_id=snap)
        r = pedir(s.direccion, "procesar", boveda="boveda-a", run_id=run, job_id=derive_id("job", "boveda-a", str(n)),
                  config_snapshot_id=snap, chunks=[ch.model_dump(mode="json") for ch in chunks])
        assert r["ok"], r
        assert r["resultado"]["batch"]["vault_id"] == "boveda-a"
        assert r["resultado"]["pendientes_escritor"] == []
    # Un fragmento con contexto previo de otro lote: sin él, el pendiente del escritor vuelve con el
    # resultado (no se pierde); con contexto_previo, no queda ninguno.
    otro = "Bruma es una ciudad del norte.".encode("utf-8")
    previo = fragmentar(leer_fuente(otro, nombre="b.txt"), vault_id="boveda-a", vault_path="b.txt",
                        source_hash=sha256_de(otro), document_revision=1, run_id=run,
                        job_id=derive_id("job", "boveda-a", "b"), config_snapshot_id=snap)[0]
    con_previo = chunks[-1].model_copy(update={"prior_context": PriorContext(previous_chunk_ids=[previo.chunk_id],
                                                                             text=previo.text)})
    pet = dict(boveda="boveda-a", run_id=run, job_id=derive_id("job", "boveda-a", "3"), config_snapshot_id=snap,
               chunks=[con_previo.model_dump(mode="json")])
    sin = pedir(s.direccion, "procesar", **pet)["resultado"]["pendientes_escritor"]
    assert [x["code"] for x in sin] == ["CONTEXTO_NO_COMPROBABLE"]
    con = pedir(s.direccion, "procesar", **pet, contexto_previo=[previo.model_dump(mode="json")])
    assert con["resultado"]["pendientes_escritor"] == [] and con["resultado"]["violaciones"] == []
    assert creados["n"] == 1 and pedir(s.direccion, "estado")["cargas"] == 1
    h.join(10)
    assert c.estado()["reservas"] == []                     # se cerró por inactividad y liberó


def test_ollama_va_por_la_salida_segura_sin_proxies(monkeypatch):
    """`/api/ps` llega al servidor local aunque el entorno declare un proxy (y uno que no existe)."""
    import json as _json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            cuerpo = _json.dumps({"models": [{"name": "m", "size": 1}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        for v in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
            monkeypatch.setenv(v, "http://127.0.0.1:9")
        for v in ("no_proxy", "NO_PROXY"):
            monkeypatch.delenv(v, raising=False)
        from s9k_integracion.recursos import Ollama
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        assert [m["name"] for m in Ollama(url, plazo_s=3, con_guarda=False).cargados()] == ["m"]
        with pytest.raises(Exception, match="red propia"):
            Ollama("http://8.8.8.8:11434", plazo_s=1, con_guarda=False).cargados()    # no es una dirección propia
    finally:
        srv.shutdown()


def test_la_comprobacion_b5_se_declara_b02_4():
    import argparse

    from s9k_integracion import comprobacion
    from s9k_integracion.trazas import Traza
    a = argparse.Namespace(simulado=True, modelo="m", keep_alive="5m", timeout_s=5, hilos=1)
    provs, _ = comprobacion._proveedores(a, Traza(), None)
    assert provs.politica.evaluacion == "B02.4" and provs.politica.modo_evaluacion
