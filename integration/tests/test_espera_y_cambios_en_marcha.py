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
from s9k_integracion.generacion import (FRAGMENTO_NO_PROCESABLE, MAX_INTENTOS_CAIDO, ServidorLocalCaido, SinConexion,
                                        SinRuta)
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
    if caso == "5xx":                                               # el servidor entero da 5xx, también a lo barato
        ollama.fallos_tags = [503] * 50
        g = _gen(ollama.url)
    else:
        g = _gen(f"http://127.0.0.1:{_puerto_cerrado()}")
    g.pausa_sin_conexion_s = 0
    with pytest.raises(ServidorLocalCaido) as e:
        g.generate(_req())
    assert es_pasajero(e.value) and f"tras {MAX_INTENTOS_CAIDO} intento" in str(e.value)
    if caso == "5xx":
        assert ollama.peticiones == []                               # sin el modelo listo no se envía nada
        ollama.fallos_tags = []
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


# ------------------------------------------------------------------ P1: un fragmento que agota el servidor no bloquea
def test_si_el_servidor_responde_falla_solo_el_fragmento_con_incidencia(ollama):
    """Tres 5xx (o plazos) seguidos con el servidor en pie (responde a `/api/tags`): es la petición, no el
    servidor. Falla ese fragmento, con incidencia, y el trabajo sigue; no se aplaza el documento entero."""
    for _ in range(MAX_INTENTOS_CAIDO):
        ollama.programar({"error": "lento"}, estado=503)
    g = _gen(ollama.url)
    g.pausa_sin_conexion_s = 0
    incidencias = []
    with con_uso(quien="w1", vault_id=BOVEDA, incidencias=incidencias):
        r = g.generate(_req())
    assert r.finish_reason == FinishReason.error and g.ultimo_error.startswith(FRAGMENTO_NO_PROCESABLE)
    assert len(ollama.peticiones) == MAX_INTENTOS_CAIDO and [x["code"] for x in incidencias] == [FRAGMENTO_NO_PROCESABLE]


# ------------------------------------------------------------------ P3: local compatible con OpenAI, como Ollama
def _compatible(url):
    from s9k_contrato.proveedores import ProviderConfig
    from s9k_integracion.externos import OpenAICompatibleGenerativo
    cfg = ProviderConfig(provider_id="propio", kind="openai_compatible", local=True, enabled=True,
                         capabilities=["generacion"], model="m")
    return OpenAICompatibleGenerativo(cfg, base_url=url.replace("localhost", "127.0.0.1"), pausa_sin_conexion_s=0)


def test_un_local_compatible_caido_espera_y_uno_que_responde_falla_solo_el_fragmento(ollama):
    with pytest.raises(ServidorLocalCaido) as e:                    # nadie escucha: caída pasajera
        _compatible(f"http://127.0.0.1:{_puerto_cerrado()}/v1").generate(_publico())
    assert es_pasajero(e.value)
    for _ in range(MAX_INTENTOS_CAIDO):
        ollama.programar({"error": "lento"}, estado=503)
    g = _compatible(ollama.url + "/v1")
    r = g.generate(_publico())                                       # responde a lo barato: falla el fragmento
    assert r.finish_reason == FinishReason.error and g.ultimo_error.startswith(FRAGMENTO_NO_PROCESABLE)
    assert len(ollama.peticiones) == MAX_INTENTOS_CAIDO


def test_si_un_local_da_error_y_el_relevo_local_esta_caido_se_espera():
    from s9k_contrato.comun import ModelRef, Usage
    from s9k_contrato.proveedores import GenerationResult, ProviderConfig
    from s9k_integracion.politica import PoliticaSalida
    from s9k_integracion.trazas import Opcion, ProveedorTrazado, Traza

    def cfg(pid):
        return ProviderConfig(provider_id=pid, kind="ollama", local=True, enabled=True, capabilities=["generacion"],
                              model="m", params={"num_ctx": 8192})

    class ConError:
        ultimo_error = "respuesta_invalida: JSON roto"

        def generate(self, req):
            return GenerationResult(text="", finish_reason=FinishReason.error, usage=Usage(calls=1, failures=1),
                                    model=ModelRef(provider_id="a", capability="generacion", model="m"))

    class Caido:
        def generate(self, req):
            raise ServidorLocalCaido("proveedor_no_disponible: tras 3 intento(s)")
    p = ProveedorTrazado("entidades", [Opcion(cfg("a"), ConError()), Opcion(cfg("b"), Caido())],
                         politica=PoliticaSalida(), traza=Traza())
    with pytest.raises(ServidorLocalCaido):
        p.generate(_publico())


# ------------------------------------------------------------------ P2: lo pagado no se vuelve a pagar
def test_una_reanudacion_no_repite_ninguna_peticion_externa_ya_pagada(adm, ollama, entorno, tmp_path):  # noqa: F811
    """Generación externa y verificación local caída: el trabajo se aplaza, pero la respuesta externa ya pagada queda
    guardada (por trabajo y bóveda, solo para quien ejecuta el worker) y la reanudación no la pide otra vez."""
    import stat
    raiz, cola, job, reloj, _ = entorno
    _listo(adm, ollama.url)
    adm.autorizar_boveda(YO, "ext", "boveda-a")
    adm.seleccionar(YO, {f: ["ext"] for f in GENERATIVAS})
    ollama.programar(_chat())
    rean = tmp_path / "reanudacion"
    w = {}

    def motor_llama(n):
        if n <= 2:                                                   # el primer fragmento, en las dos ejecuciones
            assert w["w"].conjunto().generation.generate(_publico()).finish_reason == FinishReason.stop
        if n == 1:
            raise SinConexion("verificador local inalcanzable (ConnectionRefusedError)")
    motor = MotorDoble(motor_llama)
    w["w"] = _worker(raiz, cola, motor, EscritorDoble(), administracion=adm, dir_reanudacion=rean)
    assert w["w"].una_vuelta() == "pendiente" and len(ollama.peticiones) == 1
    (d,) = (rean / "respuestas" / "boveda-a").iterdir()
    assert stat.S_IMODE(d.stat().st_mode) == 0o700 and stat.S_IMODE((rean / "respuestas").stat().st_mode) == 0o700
    assert all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in d.iterdir()) and any(d.iterdir())
    reloj[0] += 3600
    w["w"] = _worker(raiz, cola, motor, EscritorDoble(), administracion=adm, dir_reanudacion=rean)
    w["w"].ejecutar(espera_s=0)
    assert cola.trabajo(job)["estado"] == "completo_sin_hechos" and len(ollama.peticiones) == 1   # ninguna repetida
    assert not d.exists()                                            # terminado: ya no hacen falta
