# -*- coding: utf-8 -*-
"""Encargo D (docs/v3/30 §D) — almacén de proveedores, credenciales y prueba de conexión.

D1, D2, D3, D10 y D12 de la tabla del encargo, más las opciones de recursos de
Ollama que tienen que llegar DE VERDAD al servidor (`num_ctx`, `num_thread`,
`keep_alive`). Sin red externa: cada «servidor» es un `http.server` real en
127.0.0.1 levantado por la propia prueba, y las peticiones se leen tal y como
llegan al socket (cabeceras y cuerpo), no como las construye el cliente.

La clave maestra se inyecta por `env` (un dict), nunca por argv ni por fichero
compartido.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

_APP_DIR = Path(__file__).resolve().parents[1]
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

from knowledge_v3 import proveedores_ia as pia  # noqa: E402
from knowledge_v3.extraction.provider_port import ProviderRequest  # noqa: E402
from knowledge_v3.providers import cadena as cad  # noqa: E402
from knowledge_v3.providers.policy import Tier  # noqa: E402

ENV = {pia.ENV_CLAVE_MAESTRA: "clave-maestra-de-laboratorio-" + "k" * 40}
CLAVE = "nvapi-LABORATORIO-NO-ES-REAL-0123456789-3f7a"
PISTA = "nvapi-…3f7a"


# ---------------------------------------------------------------------------
# Un servidor HTTP REAL, local, que apunta lo que le llega
# ---------------------------------------------------------------------------
class _Servidor:
    def __init__(self, rutas: dict):
        self.rutas = rutas
        self.peticiones: list = []
        servidor = self

        class _Manejador(BaseHTTPRequestHandler):
            def _responder(self):
                largo = int(self.headers.get("Content-Length") or 0)
                cuerpo = self.rfile.read(largo).decode("utf-8") if largo else ""
                servidor.peticiones.append({
                    "metodo": self.command, "ruta": self.path,
                    "auth": self.headers.get("Authorization"), "cuerpo": cuerpo,
                })
                estado, datos = servidor.rutas.get(self.path, (404, {"error": "no existe"}))
                crudo = json.dumps(datos).encode("utf-8")
                self.send_response(estado)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(crudo)))
                self.end_headers()
                self.wfile.write(crudo)

            do_GET = _responder
            do_POST = _responder

            def log_message(self, *args):  # noqa: D401 - silencio
                return None

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Manejador)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.hilo = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.hilo.start()

    def rutas_pedidas(self) -> list:
        return [p["ruta"] for p in self.peticiones]

    def cerrar(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def servidor():
    abiertos: list = []

    def _crear(rutas: dict) -> _Servidor:
        s = _Servidor(rutas)
        abiertos.append(s)
        return s

    yield _crear
    for s in abiertos:
        s.cerrar()


def _almacen(tmp_path) -> pia.AlmacenProveedores:
    ruta = tmp_path / "proveedores" / "review.sqlite3"
    ruta.parent.mkdir(parents=True, exist_ok=True)
    sqlite3.connect(str(ruta)).close()  # existe, como lo deja el instalador
    return pia.AlmacenProveedores(ruta, declarada=True)


def _remoto(nombre="Remoto", endpoint="https://servicio.example.invalid/v1", **extra) -> dict:
    datos = {"nombre": nombre, "tipo": pia.TIPO_NVIDIA, "endpoint": endpoint,
             "modelo": "meta/llama-3.3-70b-instruct", "visibilidades": ["player", "reference"]}
    datos.update(extra)
    return datos


# ===========================================================================
# D1 · alta: persiste y la credencial va cifrada en reposo
# ===========================================================================

def test_D1_alta_persiste_y_la_credencial_va_cifrada_en_reposo(tmp_path):
    alm = _almacen(tmp_path)
    pid = alm.guardar_proveedor(_remoto(), credencial=CLAVE, env=ENV)

    cfg = alm.leer()
    p = cfg.proveedor(pid)
    assert p is not None and p.nombre == "Remoto" and p.tipo == pia.TIPO_NVIDIA, cfg
    crudo = alm.ruta.read_bytes()
    assert CLAVE.encode("utf-8") not in crudo, "CREDENCIAL EN CLARO en la base de datos"
    assert p.credencial_cifrada and p.credencial_cifrada.startswith("v1."), p.credencial_cifrada
    assert CLAVE not in p.credencial_cifrada
    # Y se recupera sólo con la clave maestra correcta.
    assert pia.descifrar_credencial(p, env=ENV) == CLAVE
    otra = {pia.ENV_CLAVE_MAESTRA: "otra-clave-maestra-distinta-" + "z" * 40}
    with pytest.raises(pia.ErrorDeProveedores) as info:
        pia.descifrar_credencial(p, env=otra)
    assert CLAVE not in str(info.value) and p.credencial_cifrada not in str(info.value)


def test_D1_sin_clave_maestra_no_se_guarda_ninguna_credencial(tmp_path):
    alm = _almacen(tmp_path)
    sin_clave = {pia.ENV_FICHERO_CLAVE: str(tmp_path / "no-existe.key")}
    with pytest.raises(pia.ClaveMaestraAusente):
        alm.guardar_proveedor(_remoto(), credencial=CLAVE, env=sin_clave)
    assert alm.leer().proveedores == (), "se guardo un proveedor a medias sin poder cifrar"


# ===========================================================================
# D2 · lectura: enmascarada, nunca completa
# ===========================================================================

def test_D2_la_lectura_solo_trae_la_pista(tmp_path):
    alm = _almacen(tmp_path)
    pid = alm.guardar_proveedor(_remoto(), credencial=CLAVE, env=ENV)
    p = alm.leer().proveedor(pid)
    assert p.pista == PISTA, p.pista
    assert CLAVE not in repr(p), "la credencial aparece en el repr del proveedor"
    assert p.credencial_cifrada not in repr(p), "el cifrado aparece en el repr del proveedor"
    assert pia.enmascarar("corta") == "••••"


# ===========================================================================
# D3 · un error de proveedor no filtra la credencial (mensaje ni log)
# ===========================================================================

def test_D3_error_del_proveedor_sin_credencial_en_el_mensaje_ni_en_el_log(
        tmp_path, servidor, caplog):
    caplog.set_level(logging.DEBUG)
    s = servidor({"/v1/models": (401, {"error": "bad key"}),
                  "/v1/chat/completions": (500, {"error": "boom"})})
    alm = _almacen(tmp_path)
    pid = alm.guardar_proveedor(_remoto(endpoint=s.url + "/v1"), credencial=CLAVE, env=ENV)
    p = alm.leer().proveedor(pid)

    prueba = pia.probar_conexion(p, env=ENV, tiempo_s=5)
    assert prueba.ok is False and prueba.codigo_http == 401, prueba
    assert CLAVE not in prueba.mensaje

    # La cadena contra el mismo servidor (500): error claro y sin la clave.
    cfg = pia.ConfiguracionIA(proveedores=(p,), asignaciones=(
        pia.Asignacion("extraccion", pid, 0),), externos_permitidos=True, origen="almacen")
    res = cad.resolver(cfg, "extraccion", visibilidad="player")
    cadena = cad.PuertoEnCadena(res, lambda c: cad.puerto_real(c, techo_s=5, env=ENV))
    with pytest.raises(cad.ProviderUnavailable) as info:
        cadena.complete_json(ProviderRequest(system="s", prompt="texto publico"))
    assert CLAVE not in str(info.value)
    assert CLAVE not in caplog.text, "LA CREDENCIAL SE ESCRIBIO EN EL LOG"
    # Llegó al servidor, sí: en la cabecera y en ningún otro sitio.
    assert any(x["auth"] == "Bearer " + CLAVE for x in s.peticiones), s.peticiones
    assert all(CLAVE not in x["cuerpo"] for x in s.peticiones)


# ===========================================================================
# D10 · BD vacía: siembra desde el entorno de arranque, una sola vez
# ===========================================================================

def test_D10_bd_vacia_siembra_desde_el_entorno_y_despues_manda_la_web(tmp_path):
    alm = _almacen(tmp_path)
    entorno = dict(ENV, S9K_OLLAMA_URL="http://ollama.example.invalid:11434",
                   S9K_OLLAMA_MODEL="modelo-local", S9K_OLLAMA_TIMEOUT="45",
                   S9K_NVIDIA_API_KEY=CLAVE, S9K_NVIDIA_ENABLED="true")
    assert alm.sembrar_si_vacio(entorno) is True
    cfg = alm.leer()
    assert cfg.origen == "almacen"
    ollama = cfg.proveedor(pia.ID_SEMILLA_OLLAMA)
    nvidia = cfg.proveedor(pia.ID_SEMILLA_NVIDIA)
    assert ollama.endpoint == "http://ollama.example.invalid:11434"
    assert ollama.modelo == "modelo-local" and ollama.opcion("tiempo_max_s") == 45
    assert nvidia.remoto and nvidia.pista == PISTA and nvidia.uso == pia.USO_ALTERNATIVA
    assert CLAVE.encode("utf-8") not in alm.ruta.read_bytes()
    assert [p.proveedor_id for p, _m in cfg.de_funcion("extraccion")] == [
        pia.ID_SEMILLA_OLLAMA, pia.ID_SEMILLA_NVIDIA]
    # Una vez configurado, el entorno ya no manda: la web desactiva y no se resiembra.
    alm.activar(pia.ID_SEMILLA_OLLAMA, False)
    assert alm.sembrar_si_vacio(entorno) is False, (
        "SE RESEMBRO desde el entorno un almacen ya configurado en la web")
    assert alm.leer().proveedor(pia.ID_SEMILLA_OLLAMA).activo is False


def test_D10_el_worker_toma_la_configuracion_del_almacen_y_no_del_entorno(tmp_path):
    alm = _almacen(tmp_path)
    pid = alm.guardar_proveedor({"nombre": "Local web", "tipo": pia.TIPO_OLLAMA,
                                 "endpoint": "http://local.example.invalid:11434",
                                 "modelo": "elegido-en-la-web"}, env=ENV)
    alm.asignar_funcion("extraccion", [(pid, None)])
    entorno = dict(ENV, S9K_OLLAMA_URL="http://otro.example.invalid:11434",
                   S9K_OLLAMA_MODEL="el-del-fichero")
    cfg, usado = pia.configuracion_para_el_worker(entorno, alm)
    assert usado is alm
    assert [(p.nombre, m) for p, m in cfg.de_funcion("extraccion")] == [
        ("Local web", "elegido-en-la-web")], "el worker siguio leyendo worker.env"


# ===========================================================================
# D12 · prueba de conexión real: código, latencia, modelo; sin la clave
# ===========================================================================

def test_D12_ollama_se_prueba_con_api_tags_sin_cargar_el_modelo(tmp_path, servidor):
    s = servidor({"/api/tags": (200, {"models": [{"name": "qwen2.5:7b"}]})})
    p = pia.Proveedor(proveedor_id="p1", nombre="Local", tipo=pia.TIPO_OLLAMA,
                      endpoint=s.url, modelo="qwen2.5:7b")
    r = pia.probar_conexion(p, tiempo_s=5)
    assert r.ok is True and r.codigo_http == 200 and r.modelo_existe is True, r
    assert r.latencia_ms >= 0
    assert s.rutas_pedidas() == ["/api/tags"], (
        "la prueba de Ollama pidio algo mas que la lista (podria cargar el modelo): %s"
        % s.rutas_pedidas())


def test_D12_remoto_listado_pero_no_disponible_se_ve_y_sin_filtrar_la_clave(
        tmp_path, servidor):
    s = servidor({
        "/v1/models": (200, {"data": [{"id": "meta/llama-3.3-70b-instruct"}]}),
        "/v1/chat/completions": (404, {"detail": "Function 'x': Not found for account"}),
    })
    alm = _almacen(tmp_path)
    pid = alm.guardar_proveedor(_remoto(endpoint=s.url + "/v1"), credencial=CLAVE, env=ENV)
    r = pia.probar_conexion(alm.leer().proveedor(pid), env=ENV, tiempo_s=5)
    assert r.codigo_http == 200 and r.modelo_existe is True, r
    assert r.codigo_respuesta == 404 and r.ok is False, (
        "un modelo LISTADO se dio por disponible: %s" % (r,))
    assert CLAVE not in r.mensaje
    # La llamada mínima lleva un texto FIJO: nada de ningún documento.
    chat = [x for x in s.peticiones if x["ruta"] == "/v1/chat/completions"]
    assert len(chat) == 1 and json.loads(chat[0]["cuerpo"])["max_tokens"] == 8, chat


# ===========================================================================
# Opciones de recursos de Ollama: llegan de verdad al servidor
# ===========================================================================

def test_las_opciones_de_recursos_de_ollama_llegan_al_servidor(servidor):
    s = servidor({"/api/generate": (200, {"response": "{\"ok\": true}", "model": "m",
                                          "done": True})})
    p = pia.Proveedor(proveedor_id="p1", nombre="Local", tipo=pia.TIPO_OLLAMA,
                      endpoint=s.url, modelo="m",
                      opciones={"num_ctx": 8192, "num_thread": 6, "keep_alive": "45m"})
    puerto = cad.puerto_real(cad.Candidato(p, "m", Tier.OLLAMA), techo_s=10)
    puerto.complete_json(ProviderRequest(system="s", prompt="hola"))
    enviados = [json.loads(x["cuerpo"]) for x in s.peticiones if x["ruta"] == "/api/generate"]
    assert enviados, s.peticiones
    cuerpo = enviados[0]
    assert cuerpo["options"]["num_ctx"] == 8192, cuerpo
    assert cuerpo["options"]["num_thread"] == 6, cuerpo
    assert cuerpo["keep_alive"] == "45m", cuerpo


def test_los_defectos_de_ollama_tambien_se_envian(servidor):
    s = servidor({"/api/generate": (200, {"response": "{\"ok\": true}", "model": "m",
                                          "done": True})})
    p = pia.Proveedor(proveedor_id="p1", nombre="Local", tipo=pia.TIPO_OLLAMA,
                      endpoint=s.url, modelo="m")
    puerto = cad.puerto_real(cad.Candidato(p, "m", Tier.OLLAMA), techo_s=10)
    puerto.complete_json(ProviderRequest(system="s", prompt="hola"))
    cuerpo = json.loads(s.peticiones[0]["cuerpo"])
    assert cuerpo["options"]["num_ctx"] == 16384, cuerpo
    assert "num_thread" not in cuerpo["options"], cuerpo
    assert cuerpo["keep_alive"] == "30m", cuerpo


# ===========================================================================
# Tope de visibilidad de un remoto: regla del código, no una casilla
# ===========================================================================

def test_un_remoto_no_guarda_visibilidades_reservadas_aunque_lleguen_marcadas(tmp_path):
    alm = _almacen(tmp_path)
    pid = alm.guardar_proveedor(
        _remoto(visibilidades=["player", "narrator", "secret"]), credencial=CLAVE, env=ENV)
    p = alm.leer().proveedor(pid)
    assert p.opciones["visibilidades"] == ["player"], p.opciones
    a_mano = pia.Proveedor(proveedor_id="x", nombre="x", tipo=pia.TIPO_OPENAI,
                           endpoint="https://x.example.invalid", modelo="m",
                           opciones={"visibilidades": list(pia.VISIBILIDADES)})
    assert a_mano.visibilidades_admitidas() == frozenset({"player", "reference"})


def test_la_direccion_no_admite_usuario_ni_parametros(tmp_path):
    alm = _almacen(tmp_path)
    with pytest.raises(pia.DatoInvalido):
        alm.guardar_proveedor(_remoto(endpoint="https://u:p@x.example.invalid/v1"), env=ENV)
    with pytest.raises(pia.DatoInvalido):
        alm.guardar_proveedor(_remoto(endpoint="ftp://x.example.invalid"), env=ENV)
