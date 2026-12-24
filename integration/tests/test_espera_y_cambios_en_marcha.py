"""Revisión de 2cdfb2c2 (M1, M2 y M4): un servidor local caído hace esperar al trabajo sin repetir sin fin y
atendiendo pausa y cancelación; los cambios de la web llegan a un worker en marcha; un hilo sin bóveda declarada
falla cerrado. Solo servidores simulados locales y textos inventados; ninguna clave ni llamada real."""
from __future__ import annotations

import socket
import threading
import time

import pytest

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.proveedores import FinishReason, GenerationRequest

from s9k_integracion import generacion
from s9k_integracion.errores import EnvioNoPermitido, es_pasajero
from s9k_integracion.generacion import MAX_INTENTOS_CAIDO, ServidorLocalCaido, SinConexion, SinRuta
from s9k_integracion.uso import boveda_en_curso, con_uso
from s9k_integracion.worker import hash_fichero

from boveda_prueba import BOVEDA
from test_administracion_proveedores import GENERATIVAS, NO, YO, _chat, _listo, adm  # noqa: F401
from test_cola_worker import EscritorDoble, MotorDoble, _worker, entorno  # noqa: F401
from test_generacion_proveedores import _gen, _req, _resp

TEXTO = "Texto inventado: la molinera guarda la llave del granero."


def _puerto_cerrado() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    puerto = s.getsockname()[1]
    s.close()
    return puerto


def _publico():
    return GenerationRequest(prompt=TEXTO, max_tokens=8, privacy=PrivacyClass.publico)


# ------------------------------------------------------------------ M1: espera acotada y atenta
@pytest.mark.parametrize("caso", ["5xx", "sin_conexion"])
def test_un_local_caido_se_intenta_unas_pocas_veces_y_se_declara_pasajero(ollama, monkeypatch, caso):
    monkeypatch.setattr(generacion, "PAUSAS_ETIQUETAS_S", (0, 0))
    if caso == "5xx":
        for _ in range(MAX_INTENTOS_CAIDO):
            ollama.programar({"error": "caído"}, estado=503)
        g = _gen(ollama.url)
    else:
        g = _gen(f"http://127.0.0.1:{_puerto_cerrado()}")
    g.pausa_sin_conexion_s = 0
    with pytest.raises(ServidorLocalCaido) as e:
        g.generate(_req())
    assert es_pasajero(e.value) and f"tras {MAX_INTENTOS_CAIDO} intento" in str(e.value)
    if caso == "5xx":
        assert len(ollama.peticiones) == MAX_INTENTOS_CAIDO          # ni una más: el resto lo decide la cola
        ollama.programar(_resp())                                    # vuelve: la siguiente petición sale bien
        assert g.generate(_req()).finish_reason == FinishReason.stop


def test_sin_ruta_y_sin_conexion_se_declaran_pasajeras():
    assert es_pasajero(SinRuta("Ollama inalcanzable (gaierror)")) and es_pasajero(SinConexion("x"))


def test_mientras_espera_atiende_la_pausa_sin_agotar_los_intentos(ollama):
    for _ in range(MAX_INTENTOS_CAIDO):
        ollama.programar({"error": "caído"}, estado=503)
    g = _gen(ollama.url)
    g.pausa_sin_conexion_s = 30
    t0 = time.monotonic()
    with con_uso(quien="w1", vault_id=BOVEDA, interrumpir=lambda: "en_pausa"), pytest.raises(ServidorLocalCaido) as e:
        g.generate(_req())
    assert time.monotonic() - t0 < 10 and len(ollama.peticiones) == 1 and "en_pausa" in str(e.value)


def test_el_worker_cede_si_lo_pausan_y_cancela_si_lo_cancelan_mientras_espera(entorno, ollama):  # noqa: F811
    """Con el motor esperando a un local caído: la pausa devuelve el trabajo a la cola sin gastar reintentos; la
    cancelación lo cancela (no lo aplaza)."""
    raiz, cola, job, _, _ = entorno
    for _ in range(MAX_INTENTOS_CAIDO):
        ollama.programar({"error": "caído"}, estado=503)
    g = _gen(ollama.url)
    g.pausa_sin_conexion_s = 30

    def pausa_y_llama(n):
        cola.pausar(autor="operador", motivo="mantenimiento", vault_id="boveda-a")
        g.generate(_req())
    t0 = time.monotonic()
    assert _worker(raiz, cola, MotorDoble(pausa_y_llama), EscritorDoble()).una_vuelta() == "pendiente"
    t = cola.trabajo(job)
    assert time.monotonic() - t0 < 20 and len(ollama.peticiones) == 1
    assert (t["estado"], t["reintentos"], t["requiere_decision"]) == ("pendiente", 0, 0)   # cedido, no aplazado
    cola.quitar_pausa(autor="operador", motivo="hecho", vault_id="boveda-a")

    def cancela_y_cae(n):
        cola.pedir_cancelacion(job)
        raise SinConexion("Ollama inalcanzable (ConnectionRefusedError)")
    assert _worker(raiz, cola, MotorDoble(cancela_y_cae), EscritorDoble()).una_vuelta() == "cancelado"
    assert cola.trabajo(job)["reintentos"] == 0


# ------------------------------------------------------------------ M2: cambios de la web con el worker en marcha
def test_un_externo_quitado_de_la_seleccion_no_recibe_nada_mas_ni_en_el_trabajo_en_curso(adm, ollama):  # noqa: F811
    _listo(adm, ollama.url)
    adm.seleccionar(YO, {f: ["ext"] for f in GENERATIVAS})
    vivo = adm.construir(evaluacion=NO).generation               # el conjunto del trabajo en curso
    with con_uso(quien="w1", vault_id=BOVEDA):
        ollama.programar(_chat())
        assert vivo.generate(_publico()).finish_reason == FinishReason.stop
        adm.seleccionar(YO, {f: [] for f in GENERATIVAS})        # la web lo quita de la selección
        with pytest.raises(EnvioNoPermitido):
            vivo.generate(_publico())
    assert len(ollama.peticiones) == 1
    assert adm.uso(limite=1)[0]["codigo"] == "proveedor_quitado_de_la_seleccion"


def test_el_worker_reconstruye_el_conjunto_entre_trabajos_si_cambio_la_configuracion(adm, ollama, entorno):  # noqa: F811
    raiz, cola, _, _, doc = entorno
    for n in ("b", "c"):
        otro = doc.with_name(f"{n}.txt")
        otro.write_text(f"Texto inventado {n}: el barquero cobra una moneda.", encoding="utf-8")
        cola.encolar("boveda-a", "BovedaA", f"notas/{n}.txt", hash_fichero(otro))
    _listo(adm, ollama.url)
    adm.seleccionar(YO, {f: ["ext"] for f in GENERATIVAS})
    motor = MotorDoble()
    w = _worker(raiz, cola, motor, EscritorDoble(), administracion=adm)
    w.una_vuelta()
    primero = motor.contextos[-1].providers
    w.una_vuelta()
    assert motor.contextos[-1].providers is primero               # sin cambios: el mismo conjunto
    adm.retirar_boveda(YO, "ext", BOVEDA)                         # un cambio hecho en la web
    w.una_vuelta()
    assert motor.contextos[-1].providers is not primero


# ------------------------------------------------------------------ M4: sin pila del proceso
def test_un_hilo_sin_boveda_declarada_falla_cerrado(adm, ollama):  # noqa: F811
    _listo(adm, ollama.url)
    adm.seleccionar(YO, {f: ["ext"] for f in GENERATIVAS})
    vivo = adm.construir(evaluacion=NO).generation
    vistas, errores = [], []

    def en_hilo():
        vistas.append(boveda_en_curso())
        try:
            vivo.generate(_publico())
        except EnvioNoPermitido as exc:
            errores.append(exc)
    with con_uso(quien="w1", vault_id=BOVEDA):
        h = threading.Thread(target=en_hilo)
        h.start()
        h.join(30)
    assert vistas == [None] and len(errores) == 1 and ollama.peticiones == []
    assert adm.uso(limite=1)[0]["codigo"] == "sin_boveda_declarada"
