# -*- coding: utf-8 -*-
"""Encargo D — el resolver, la cadena con recambio y la derivación por carga.

D4-D9 y D11 de docs/v3/30 §D, y lo que pidió el operador después:

* la derivación es PREVENTIVA: con presión de memoria o de disco, modelo en
  frío con presión, cola larga, latencia alta o un trabajo enorme, lo público
  va al siguiente proveedor permitido ANTES de llamar al local (no solo cuando
  el local agota el tiempo), y vuelve al local cuando la señal baja
  (histéresis);
* lo reservado NUNCA sale: ni como recambio, ni bajo carga, ni sin locales;
  espera y, si la carga no baja, falla con su código;
* un remoto con la política de externos apagada no se usa;
* un proveedor «solo bajo carga» no se usa sin carga;
* un timeout del local con contenido público sí deriva.

D4-D6 van contra un servidor HTTP REAL local (500, 429 y 404 de «modelo no
habilitado») con el conector remoto que ya existía; el resto, con puertos
dobles que apuntan quién recibió cada petición.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

_APP_DIR = Path(__file__).resolve().parents[1]
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

from jobs import semantica  # noqa: E402
from knowledge_v3 import proveedores_ia as pia  # noqa: E402
from knowledge_v3.extraction.provider_port import (  # noqa: E402
    ProviderReply,
    ProviderRequest,
    ProviderUnavailable,
)
from knowledge_v3.providers import cadena as cad  # noqa: E402
from knowledge_v3.providers import carga  # noqa: E402

ENV = {pia.ENV_CLAVE_MAESTRA: "clave-maestra-de-laboratorio-" + "k" * 40}
CLAVE = "nvapi-LABORATORIO-NO-ES-REAL-0123456789-3f7a"
PETICION = ProviderRequest(system="sistema", prompt="texto del documento")

#: Umbrales con los que NADA cuenta como carga salvo lo que cada prueba inyecta.
TRANQUILO = carga.Senales(psi_memoria=0.5, psi_io=1.0, memoria_disponible_mb=8000,
                          latencia_s=1.0, cola=0, modelo_cargado=True, paginas=1)
#: psi IO 40 %: lo medido en el anfitrión cuando paginaba (docs/v3/17).
PRESION_IO = carga.Senales(psi_memoria=0.5, psi_io=40.0, memoria_disponible_mb=8000,
                           latencia_s=1.0, cola=0, modelo_cargado=True, paginas=1)


# ---------------------------------------------------------------------------
# Andamiaje
# ---------------------------------------------------------------------------
def _prov(pid, *, tipo=pia.TIPO_OLLAMA, uso=pia.USO_SIEMPRE, activo=True, saturado=False,
          credencial=True, visibilidades=None, max_kb=None, endpoint="http://127.0.0.1:9"):
    opciones = {"uso": uso}
    if visibilidades is not None:
        opciones["visibilidades"] = visibilidades
    if max_kb:
        opciones["max_kb"] = max_kb
    remoto = tipo not in pia.TIPOS_LOCALES
    return pia.Proveedor(
        proveedor_id=pid, nombre=pid, tipo=tipo, endpoint=endpoint, modelo="modelo-" + pid,
        activo=activo, saturado=saturado, opciones=opciones,
        credencial_cifrada=(pia.cifrar(CLAVE, pid, env=ENV) if remoto and credencial
                            else None))


def _cfg(*proveedores, externos=True):
    return pia.ConfiguracionIA(
        proveedores=tuple(proveedores),
        asignaciones=tuple(pia.Asignacion("extraccion", p.proveedor_id, i)
                           for i, p in enumerate(proveedores)),
        externos_permitidos=externos, origen="almacen")


class _Puerto:
    def __init__(self, nombre, registro, falla=None):
        self.nombre, self.registro, self.falla = nombre, registro, falla

    def complete_json(self, request):
        self.registro.append(self.nombre)
        if self.falla:
            raise ProviderUnavailable(self.falla)
        return ProviderReply(payload={"de": self.nombre}, model="m", provider="x",
                             latency_ms=1)


def _fabrica(registro, fallan=()):
    return lambda c: _Puerto(c.nombre, registro, "caido" if c.nombre in fallan else None)


def _monitor(senales):
    return carga.MonitorDeCarga(umbrales=dict(pia.UMBRALES_POR_DEFECTO),
                                medir=lambda: senales, intervalo_s=0)


def _intentar(cadena):
    """`None` si la cadena contestó; el texto del error si no.

    Las pruebas miran PRIMERO a quién llegó la petición y DESPUÉS el desenlace:
    un defecto que manda algo adonde no debe y además «funciona» tiene que
    ponerse rojo por lo que mandó, no por un `DID NOT RAISE` sin causa.
    """
    try:
        cadena.complete_json(PETICION)
    except ProviderUnavailable as exc:
        return str(exc)
    return None


def _cadena(cfg, visibilidad, registro, *, fallan=(), senales=TRANQUILO, espera=0.0,
            dormidas=None):
    res = cad.resolver(cfg, "extraccion", visibilidad=visibilidad)
    return cad.PuertoEnCadena(
        res, _fabrica(registro, fallan), monitor=_monitor(senales),
        espera_reservado_s=espera, intervalo_espera_s=10,
        dormir=(dormidas.append if dormidas is not None else (lambda s: None)))


# ---------------------------------------------------------------------------
# Servidor HTTP real (D4-D6)
# ---------------------------------------------------------------------------
_OK_CHAT = {"choices": [{"message": {"content": "{\"ok\": true}"}, "finish_reason": "stop"}],
            "model": "m", "usage": {}}


class _Servidor:
    def __init__(self, rutas: dict):
        self.rutas = rutas
        self.pedidas: list = []
        servidor = self

        class _Manejador(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                largo = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(largo)
                servidor.pedidas.append(self.path)
                estado, datos = servidor.rutas.get(self.path, (404, {"error": "no existe"}))
                crudo = json.dumps(datos).encode("utf-8")
                self.send_response(estado)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(crudo)))
                self.end_headers()
                self.wfile.write(crudo)

            def log_message(self, *args):
                return None

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Manejador)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def cerrar(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _recambio_real(estado_primero: int, cuerpo_primero: dict) -> list:
    s = _Servidor({"/a/chat/completions": (estado_primero, cuerpo_primero),
                   "/b/chat/completions": (200, _OK_CHAT)})
    try:
        a = _prov("primero", tipo=pia.TIPO_OPENAI, endpoint=s.url + "/a")
        b = _prov("segundo", tipo=pia.TIPO_OPENAI, endpoint=s.url + "/b")
        res = cad.resolver(_cfg(a, b), "extraccion", visibilidad="player")
        cadena = cad.PuertoEnCadena(
            res, lambda c: cad.puerto_real(c, techo_s=10, env=ENV),
            monitor=_monitor(TRANQUILO))
        reply = cadena.complete_json(PETICION)
        assert reply.payload == {"ok": True}, reply
        assert cadena.decisiones[("segundo", cad.TRAS_FALLO)] == 1, cadena.decisiones
        return list(s.pedidas)
    finally:
        s.cerrar()


# ===========================================================================
# D4-D6 · recambio ante fallo, por HTTP real
# ===========================================================================

def test_D4_el_primero_da_500_y_se_usa_el_segundo():
    pedidas = _recambio_real(500, {"error": "interno"})
    assert pedidas[0] == "/a/chat/completions" and pedidas[-1] == "/b/chat/completions"


def test_D5_el_primero_da_429_y_se_usa_el_segundo():
    pedidas = _recambio_real(429, {"error": "demasiadas"})
    assert pedidas[0] == "/a/chat/completions" and pedidas[-1] == "/b/chat/completions"


def test_D6_el_primero_da_404_de_modelo_no_habilitado_y_se_usa_el_segundo():
    pedidas = _recambio_real(404, {"detail": "Function 'x': Not found for account"})
    assert pedidas[0] == "/a/chat/completions" and pedidas[-1] == "/b/chat/completions"


# ===========================================================================
# D7 · todos caídos: error claro, nunca un resultado vacío
# ===========================================================================

def test_D7_todos_caidos_es_un_error_claro_y_no_un_vacio():
    registro: list = []
    cadena = _cadena(_cfg(_prov("l1"), _prov("l2")), "player", registro,
                     fallan=("l1", "l2"))
    # El codigo se comprueba por CONDUCTA (la decision registrada, que es lo que
    # el acuse publica), no por la redaccion del mensaje; que se probaron los
    # dos lo dice `registro`.
    with pytest.raises(ProviderUnavailable):
        cadena.complete_json(PETICION)
    assert cadena.decisiones[("ninguno", "TODOS_LOS_PROVEEDORES_FALLARON")] == 1
    assert registro == ["l1", "l2"]
    # UN FALLO AISLADO NO ABRE NINGUN CIRCUITO: la siguiente peticion vuelve a
    # probar los dos. Solo `UMBRAL_DE_FALLOS_SEGUIDOS` seguidos los abren.
    assert cadena.caido is None
    for _ in range(cad.UMBRAL_DE_FALLOS_SEGUIDOS - 1):
        with pytest.raises(ProviderUnavailable):
            cadena.complete_json(PETICION)
    assert registro == ["l1", "l2"] * cad.UMBRAL_DE_FALLOS_SEGUIDOS
    assert cadena.caido is not None
    # Y con el circuito abierto, la siguiente llamada falla sin llamar a nadie.
    with pytest.raises(ProviderUnavailable):
        cadena.complete_json(PETICION)
    assert registro == ["l1", "l2"] * cad.UMBRAL_DE_FALLOS_SEGUIDOS


def test_un_exito_pone_a_cero_los_fallos_seguidos_del_proveedor():
    registro: list = []
    fallos = {"n": 0}

    class _Intermitente:
        def complete_json(self, request):
            registro.append("l1")
            fallos["n"] += 1
            if fallos["n"] % 3:  # falla, falla, contesta, falla, falla, contesta
                raise ProviderUnavailable("timeout")
            return ProviderReply(payload={}, model="m", provider="x", latency_ms=1)

    cadena = cad.PuertoEnCadena(
        cad.resolver(_cfg(_prov("l1")), "extraccion", visibilidad="player"),
        lambda c: _Intermitente(), monitor=_monitor(TRANQUILO))
    for _ in range(2):
        for _ in range(2):
            with pytest.raises(ProviderUnavailable):
                cadena.complete_json(PETICION)
        cadena.complete_json(PETICION)
    assert cadena.caido is None and len(registro) == 6, (
        "FALLOS NO SEGUIDOS ABRIERON EL CIRCUITO: %s" % registro)


def test_solo_ollama_la_carga_no_bloquea_lo_reservado(tmp_path):
    """Sin ningun externo dado de alta no hay espera ni fallo por carga."""
    alm = _almacen_con(tmp_path, [
        {"nombre": "Local", "tipo": pia.TIPO_OLLAMA,
         "endpoint": "http://local.example.invalid:11434", "modelo": "m"},
    ], externos=False)
    registro: list = []
    dormidas: list = []
    carril = semantica.carril_para_la_ingesta(
        presupuesto_s=600, visibilidad="narrator", env=ENV, almacen=alm,
        medir=lambda: PRESION_IO, fabrica=_fabrica(registro), dormir=dormidas.append)
    assert carril is not None
    assert dormidas == [], "ESPERA PREVENTIVA sin ningun externo: %s" % dormidas
    motivos = [d["motivo"] for d in alm.decisiones()]
    assert not any(cad.CODIGO_BAJO_CARGA_RESERVADO in m for m in motivos), motivos


def test_solo_ollama_la_cadena_bajo_presion_llama_al_local():
    registro: list = []
    cadena = cad.PuertoEnCadena(
        cad.resolver(_cfg(_prov("local"), externos=False), "extraccion",
                     visibilidad="secret"),
        _fabrica(registro), monitor=_monitor(PRESION_IO), espera_reservado_s=60,
        intervalo_espera_s=10, dormir=lambda s: pytest.fail("espero sin externo"),
        bloqueo_por_carga=False)
    cadena.complete_json(PETICION)
    assert registro == ["local"]
    assert semantica.hay_externo_configurado(
        _cfg(_prov("local"), _prov("r", tipo=pia.TIPO_NVIDIA))) is True
    assert semantica.hay_externo_configurado(_cfg(_prov("local"))) is False
    assert semantica.hay_externo_configurado(
        _cfg(_prov("local"), _prov("r", tipo=pia.TIPO_NVIDIA, activo=False))) is False


# ===========================================================================
# D8 · orden de preferencia, respetado y determinista
# ===========================================================================

def test_D8_el_orden_es_el_de_la_web_y_los_locales_van_antes_que_los_remotos():
    remoto = _prov("remoto", tipo=pia.TIPO_NVIDIA)
    cfg = _cfg(remoto, _prov("l2"), _prov("l1"))
    primera = cad.resolver(cfg, "extraccion", visibilidad="player")
    segunda = cad.resolver(cfg, "extraccion", visibilidad="player")
    assert [c.nombre for c in primera.candidatos] == ["l2", "l1", "remoto"], (
        "ORDEN NO RESPETADO: %s" % [c.nombre for c in primera.candidatos])
    assert [c.nombre for c in primera.candidatos] == [c.nombre for c in segunda.candidatos]
    registro: list = []
    _cadena(cfg, "player", registro).complete_json(PETICION)
    assert registro == ["l2"]


# ===========================================================================
# D9 · un proveedor inactivo no se usa nunca
# ===========================================================================

def test_D9_un_inactivo_no_se_usa_ni_como_recambio():
    registro: list = []
    cfg = _cfg(_prov("apagado", activo=False), _prov("l1"))
    cadena = _cadena(cfg, "player", registro, fallan=("l1",))
    error = _intentar(cadena)
    assert "apagado" not in registro, "PROVEEDOR INACTIVO USADO: %s" % registro
    assert error is not None
    assert ("apagado", cad.INACTIVO) in cadena.resolucion.descartes


# ===========================================================================
# D11 · lo reservado nunca sale a un remoto (ni como recambio, ni sin locales)
# ===========================================================================

def test_D11_reservado_con_el_local_caido_no_sale_al_remoto():
    for visibilidad in (None, "secret", "narrator"):
        registro: list = []
        cfg = _cfg(_prov("local"), _prov("remoto", tipo=pia.TIPO_NVIDIA,
                                          visibilidades=list(pia.VISIBILIDADES)))
        cadena = _cadena(cfg, visibilidad, registro, fallan=("local",))
        error = _intentar(cadena)
        assert "remoto" not in registro, (
            "CONTENIDO RESERVADO (%r) ENVIADO A UN REMOTO" % visibilidad)
        assert error is not None
        assert ("remoto", cad.PRIVADO_SE_QUEDA) in cadena.resolucion.descartes


def test_D11_reservado_sin_ningun_local_falla_con_su_codigo(tmp_path):
    alm = _almacen_con(tmp_path, [{"nombre": "Remoto", "tipo": pia.TIPO_NVIDIA,
                                   "endpoint": "https://x.example.invalid/v1",
                                   "modelo": "m", "visibilidades": ["player"]}],
                       externos=True)
    registro: list = []
    with pytest.raises(cad.SinProveedorLocal) as info:
        semantica.carril_para_la_ingesta(
            presupuesto_s=60, visibilidad=None, env=ENV, almacen=alm,
            medir=lambda: TRANQUILO, fabrica=_fabrica(registro), dormir=lambda s: None)
    assert info.value.codigo == "IA_RESERVADO_SIN_PROVEEDOR_LOCAL"
    assert registro == []


# ===========================================================================
# Política de externos apagada: ningún remoto, ni con el local caído
# ===========================================================================

def test_con_la_politica_de_externos_apagada_no_se_usa_el_remoto():
    registro: list = []
    cfg = _cfg(_prov("local"), _prov("remoto", tipo=pia.TIPO_NVIDIA), externos=False)
    cadena = _cadena(cfg, "player", registro, fallan=("local",), senales=PRESION_IO)
    error = _intentar(cadena)
    assert "remoto" not in registro, "REMOTO USADO CON LA POLITICA DE EXTERNOS APAGADA"
    assert error is not None
    assert ("remoto", cad.EXTERNO_APAGADO) in cadena.resolucion.descartes


# ===========================================================================
# Recambio por timeout del local con contenido público
# ===========================================================================

def test_un_timeout_del_local_con_contenido_publico_deriva_al_remoto():
    registro: list = []
    cfg = _cfg(_prov("local"), _prov("remoto", tipo=pia.TIPO_NVIDIA))
    cadena = _cadena(cfg, "player", registro, fallan=("local",))
    error = _intentar(cadena)
    assert error is None and "remoto" in registro, (
        "NO SE DERIVO tras el timeout del local: %s / %s" % (registro, error))
    assert registro == ["local", "remoto"]
    assert cadena.decisiones[("remoto", cad.TRAS_FALLO)] == 1, cadena.decisiones


# ===========================================================================
# Derivación PREVENTIVA por carga (no solo reactiva)
# ===========================================================================

def test_con_presion_lo_publico_va_al_remoto_sin_esperar_a_que_falle_el_local():
    registro: list = []
    cfg = _cfg(_prov("local"), _prov("remoto", tipo=pia.TIPO_NVIDIA))
    cadena = _cadena(cfg, "player", registro, senales=PRESION_IO)
    reply = cadena.complete_json(PETICION)
    # Primero la CONDUCTA (a quien se llamo), con su causa en el mensaje; luego
    # el contenido de la respuesta, que es consecuencia de lo anterior.
    assert registro == ["remoto"], (
        "DERIVACION SOLO REACTIVA: con presion de E/S se llamo al local (%s)" % registro)
    assert reply.payload == {"de": "remoto"}
    assert cadena.decisiones[("local", cad.DERIVADO_POR_CARGA)] == 1, cadena.decisiones


def test_sin_presion_lo_publico_se_queda_en_el_local():
    registro: list = []
    cfg = _cfg(_prov("local"), _prov("remoto", tipo=pia.TIPO_NVIDIA))
    _cadena(cfg, "player", registro).complete_json(PETICION)
    assert registro == ["local"]


def test_un_local_marcado_saturado_en_la_web_deriva_lo_publico():
    registro: list = []
    cfg = _cfg(_prov("local", saturado=True), _prov("remoto", tipo=pia.TIPO_NVIDIA))
    cadena = _cadena(cfg, "player", registro)
    cadena.complete_json(PETICION)
    assert registro == ["remoto"]
    assert cadena.decisiones[("local", carga.SATURADO_MANUAL)] == 1, cadena.decisiones


def test_bajo_presion_lo_reservado_espera_y_falla_sin_salir():
    registro: list = []
    dormidas: list = []
    cfg = _cfg(_prov("local"), _prov("remoto", tipo=pia.TIPO_NVIDIA,
                                      visibilidades=list(pia.VISIBILIDADES)))
    cadena = _cadena(cfg, "secret", registro, senales=PRESION_IO, espera=25,
                     dormidas=dormidas)
    error = _intentar(cadena)
    assert registro == [], "CONTENIDO RESERVADO ENVIADO BAJO PRESION: %s" % registro
    assert error is not None and cad.CODIGO_BAJO_CARGA_RESERVADO in error, error
    assert dormidas == [10, 10, 5], "la espera no fue espaciada: %s" % dormidas


def test_bajo_presion_lo_reservado_sigue_en_el_local_si_la_carga_baja_durante_la_espera():
    registro: list = []
    medidas = [PRESION_IO, TRANQUILO]
    monitor = carga.MonitorDeCarga(umbrales=dict(pia.UMBRALES_POR_DEFECTO),
                                   medir=lambda: medidas.pop(0) if len(medidas) > 1
                                   else medidas[0], intervalo_s=1e9)
    cfg = _cfg(_prov("local"), _prov("remoto", tipo=pia.TIPO_NVIDIA))
    cadena = cad.PuertoEnCadena(cad.resolver(cfg, "extraccion", visibilidad="secret"),
                                _fabrica(registro), monitor=monitor,
                                espera_reservado_s=60, intervalo_espera_s=10,
                                dormir=lambda s: None)
    cadena.complete_json(PETICION)
    assert registro == ["local"]


def test_el_carril_de_la_ingesta_hace_esperar_y_fallar_lo_reservado_bajo_presion(tmp_path):
    alm = _almacen_con(tmp_path, [
        {"nombre": "Local", "tipo": pia.TIPO_OLLAMA,
         "endpoint": "http://local.example.invalid:11434", "modelo": "m"},
        {"nombre": "Remoto", "tipo": pia.TIPO_NVIDIA, "endpoint": "https://x.example.invalid/v1",
         "modelo": "m", "visibilidades": ["player", "reference"]},
    ], externos=True)
    registro: list = []
    with pytest.raises(cad.LocalBajoCargaReservado):
        semantica.carril_para_la_ingesta(
            presupuesto_s=600, visibilidad="narrator", env=ENV, almacen=alm,
            medir=lambda: PRESION_IO, fabrica=_fabrica(registro), dormir=lambda s: None)
    assert registro == []
    # La decisión queda registrada y visible en la web.
    motivos = [d["motivo"] for d in alm.decisiones()]
    assert any(cad.CODIGO_BAJO_CARGA_RESERVADO in m for m in motivos), motivos


# ===========================================================================
# «Solo bajo carga» y «solo como alternativa»
# ===========================================================================

def test_un_proveedor_solo_bajo_carga_no_se_usa_sin_carga():
    registro: list = []
    cfg = _cfg(_prov("local"), _prov("rafaga", tipo=pia.TIPO_NVIDIA, uso=pia.USO_BAJO_CARGA))
    cadena = _cadena(cfg, "player", registro, fallan=("local",))
    error = _intentar(cadena)
    assert "rafaga" not in registro, "«SOLO BAJO CARGA» USADO SIN CARGA"
    assert error is not None


def test_un_proveedor_solo_bajo_carga_si_se_usa_con_carga():
    registro: list = []
    cfg = _cfg(_prov("local"), _prov("rafaga", tipo=pia.TIPO_NVIDIA, uso=pia.USO_BAJO_CARGA))
    _cadena(cfg, "player", registro, senales=PRESION_IO).complete_json(PETICION)
    assert registro == ["rafaga"]


def test_una_alternativa_solo_entra_si_los_demas_fallan():
    registro: list = []
    cfg = _cfg(_prov("alt", tipo=pia.TIPO_NVIDIA, uso=pia.USO_ALTERNATIVA),
               _prov("principal", tipo=pia.TIPO_NVIDIA))
    _cadena(cfg, "player", registro).complete_json(PETICION)
    assert registro == ["principal"]
    registro2: list = []
    cadena = _cadena(cfg, "player", registro2, fallan=("principal",))
    cadena.complete_json(PETICION)
    assert registro2 == ["principal", "alt"]
    assert cadena.decisiones[("alt", cad.ALTERNATIVA)] == 1, cadena.decisiones


def test_un_trabajo_mas_grande_que_el_limite_del_proveedor_no_va_a_el():
    cfg = _cfg(_prov("local"), _prov("pequeno", tipo=pia.TIPO_NVIDIA, max_kb=10))
    res = cad.resolver(cfg, "extraccion", visibilidad="player", tamano_bytes=50 * 1024)
    assert [c.nombre for c in res.candidatos] == ["local"]
    assert ("pequeno", cad.DEMASIADO_GRANDE) in res.descartes


# ===========================================================================
# Señales y histéresis
# ===========================================================================

def test_la_presion_de_io_entra_y_la_histeresis_retiene_hasta_bajar_del_retorno():
    u = dict(pia.UMBRALES_POR_DEFECTO)  # psi IO 30, retorno 0.7 -> 21
    assert carga.evaluar(carga.Senales(psi_io=40.0), u).bajo_carga is True
    assert carga.evaluar(carga.Senales(psi_io=25.0), u).bajo_carga is False
    previo = {"bajo_carga": True}
    assert carga.evaluar(carga.Senales(psi_io=25.0), u, previo).bajo_carga is True, (
        "SIN HISTERESIS: con 25 %% (> 21 %%) se salio de la carga")
    assert carga.evaluar(carga.Senales(psi_io=20.0), u, previo).bajo_carga is False


def test_la_memoria_libre_baja_cuenta_como_carga():
    u = dict(pia.UMBRALES_POR_DEFECTO)
    estado = carga.evaluar(carga.Senales(memoria_disponible_mb=500), u)
    assert estado.bajo_carga and carga.MEMORIA_LIBRE in estado.motivos


def test_el_modelo_en_frio_solo_cuenta_con_algo_de_presion():
    u = dict(pia.UMBRALES_POR_DEFECTO)  # memoria 10 %, retorno 0.7 -> 7 %
    con = carga.evaluar(carga.Senales(psi_memoria=8.0, modelo_cargado=False), u)
    sin = carga.evaluar(carga.Senales(psi_memoria=2.0, modelo_cargado=False), u)
    assert con.bajo_carga and carga.MODELO_FRIO in con.motivos
    assert sin.bajo_carga is False


def test_la_cola_y_la_latencia_cuentan_como_carga():
    u = dict(pia.UMBRALES_POR_DEFECTO)
    assert carga.COLA in carga.evaluar(carga.Senales(cola=50), u).motivos
    assert carga.LATENCIA in carga.evaluar(carga.Senales(latencia_s=500.0), u).motivos


def test_un_trabajo_enorme_es_rafaga_segun_el_planificador_y_uno_mediano_no():
    u = dict(pia.UMBRALES_POR_DEFECTO)
    grande = carga.evaluar(carga.Senales(paginas=80), u)
    mediano = carga.evaluar(carga.Senales(paginas=30), u)
    assert grande.rafaga and carga.TAMANO in grande.motivos
    assert mediano.bajo_carga is False


def test_las_senales_se_leen_de_proc(tmp_path):
    (tmp_path / "pressure").mkdir()
    (tmp_path / "pressure" / "io").write_text(
        "some avg10=50.00 avg60=36.50 avg300=10.00 total=1\n"
        "full avg10=1.00 avg60=2.00 avg300=0.00 total=1\n", encoding="ascii")
    (tmp_path / "meminfo").write_text("MemTotal: 8000000 kB\nMemAvailable: 512000 kB\n",
                                      encoding="ascii")
    assert carga.leer_psi("io", tmp_path) == 36.5
    assert carga.leer_psi("memory", tmp_path) is None
    assert carga.leer_memoria_disponible_mb(tmp_path) == 500.0
    estado = carga.evaluar(carga.medidor_del_sistema(raiz_proc=tmp_path)(),
                           dict(pia.UMBRALES_POR_DEFECTO))
    assert carga.PSI_IO in estado.motivos and carga.MEMORIA_LIBRE in estado.motivos


# ---------------------------------------------------------------------------
# Almacén de prueba
# ---------------------------------------------------------------------------
def _almacen_con(tmp_path, proveedores: list, *, externos: bool) -> pia.AlmacenProveedores:
    ruta = tmp_path / "cadena" / "review.sqlite3"
    ruta.parent.mkdir(parents=True, exist_ok=True)
    sqlite3.connect(str(ruta)).close()
    alm = pia.AlmacenProveedores(ruta, declarada=True)
    ids = []
    for datos in proveedores:
        remoto = datos["tipo"] not in pia.TIPOS_LOCALES
        ids.append(alm.guardar_proveedor(dict(datos), credencial=CLAVE if remoto else None,
                                         env=ENV))
    alm.asignar_funcion("extraccion", [(pid, None) for pid in ids])
    alm.fijar_politica(externos, pia.validar_umbrales({}))
    return alm
