"""Ejecución real del motor con presupuesto (ronda 6; desde la 6d, solo la modalidad ER).

Nació para comparar «E+R» y «ER» sobre los mismos fragmentos; elegida ER (orden del
propietario §5), E+R se retiró del motor y la comparación queda en el historial
(e247856e). Ejecuta el motor con el análisis de Stanza ya guardado (fase 2: no se carga
Stanza) y graba los contadores de Ollama de cada llamada y sus respuestas.

Entrada (`--conjunto DIR`, fuera del repositorio):
  - fragmentos.jsonl: `SourceChunk` (uno por línea);
  - analisis.json: {unidad: salida de `MotorIntegrado.analizar`}; la unidad es el document_id o, con
    `--agrupar boveda`, el vault_id (todos los documentos de la bóveda en una sola llamada a process).
Ollama: URL en la variable `S9K_OLLAMA_URL` (no se pasa por la línea de órdenes ni se versiona).

Presupuesto (obligatorio, lo fija el organizador): `--max-segundos` (inferencia acumulada,
según los contadores de Ollama) y `--max-tokens` (entrada + salida acumuladas). Al
superarse, la llamada siguiente no se hace: el proveedor lanza `PresupuestoAgotado`, el
motor deja el fragmento pendiente y el ejecutor no empieza más documentos.

Salida (`--salida DIR`): por variante y documento, `lote.json` y `llamadas.jsonl`; y
`resumen.json` con totales (llamadas, tokens, segundos, afirmaciones por estado,
aceptadas) de los documentos completados.

Reanudación: cada respuesta de Ollama se graba en `respuestas.jsonl` de la salida en cuanto llega
(con `fsync`), indexada por la huella de la petición. Relanzar con la misma `--salida` (tras un corte,
SIGTERM incluido, o una denegación de la guarda) reproduce las respuestas grabadas sin volver a
pedirlas, en el mismo orden; solo se piden las que faltan. Las reproducidas cuentan en el presupuesto.

Carga única (`--carga-unica`): el ejecutor NUNCA carga el modelo (la carga la hace el operador antes).
Antes de cada petición nueva consulta `/api/ps`: si el modelo no está residente, si su contexto no es
`--num-ctx` (o no se informa, salvo `--contexto-no-informado aceptar`) o si caduca en menos de 60 s,
para sin enviar nada. En este modo un error de conexión, un 5xx o una respuesta cortada son PARADA
FINAL (sin reintento): se conserva lo grabado, se escribe `parada.json` (motivo y hora) y se sale con
`SALIDA_PARADA_FINAL` (5). Relanzar tras una parada final exige `--reanudar-tras-parada` (si no, sale
con `SALIDA_PARADA_PREVIA`, 6). Guarda en este modo (patrones por opción, nunca fijos en el código):
  - salida que casa con `--guarda-emergencia` → parada final inmediata;
  - salida que casa con `--guarda-ambigua`, o tiempo agotado de la guarda → una sola espera; si se
    repite, parada final;
  - cualquier otra denegación → pausa acotada por `--pausa-max-total` (1200 s en total, menos que el
    keep_alive); agotada, parada final.
Tras cada espera se vuelve a comprobar que el modelo sigue residente.

SIGTERM: cierra enseguida la conexión de la petición en curso (sin esperar su respuesta), conserva lo
grabado y termina con `SALIDA_PAUSA` (3), reanudable. El PID del ejecutor queda en `ejecutor.pid` de la
salida mientras se ejecuta (para señalarlo sin buscar por nombre).

Guarda (`S9K_IA_GUARDA_CMD`, del entorno; nunca versionada): antes de CADA petición nueva a Ollama se
ejecuta la orden, sin shell (`shlex.split`) y con `--guarda-timeout` (120 s). Salida 0 = permitido; cualquier
otro código, tiempo agotado u orden inexistente = denegado. Denegado = pausa; un error de conexión con
Ollama (o un 5xx) también es pausa, sin marcar el fragmento como fallido. Tras una pausa se espera
`--guarda-espera` segundos (mínimo 60) y se reintenta, hasta `--guarda-reintentos` pausas seguidas;
agotadas, el ejecutor termina de forma ordenada con el código `SALIDA_GUARDA_AGOTADA` (3), conservando
lo grabado. El tiempo de la orden y el de las esperas no cuentan como inferencia: se registran aparte
(`resumen.json` → `guarda`). `--exigir-guarda`: sin la variable no empieza.

`--keep-alive` (p. ej. `30m`) se envía en todas las peticiones, con el mismo `num_ctx`, para que Ollama
mantenga una sola carga del modelo.

Antes de la primera petición se comprueba que el análisis guardado es aceptable para todos los
fragmentos (esquema, `version_conversion`, configuración lingüística, bóveda e identidad de cada
fragmento); si no, el ejecutor no empieza (`SALIDA_ANALISIS_NO_VALIDO`, 4). Stanza queda prohibida
en el proceso: cualquier intento de importarla falla (fase 2 sin carga silenciosa).
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import hashlib
import re
import os
import shlex
import subprocess
import sys
import time
import traceback
import http.client
import signal
import socket
import threading
import urllib.parse
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from s9k_contrato.comun import ModelRef, Usage
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import config_id, derive_id
from s9k_contrato.motor import EngineContext, EngineSettings
from s9k_contrato.proveedores import FinishReason, GenerationResult

from s9k_engine import ConfiguracionMotor, MotorIntegrado
from s9k_engine import analisis as an_mod

#: Ronda 6d: E+R retirada del motor; la comparación queda en el historial (e247856e).
VARIANTES = ("ER",)


#: Códigos de salida propios (2 es el de argparse: argumentos o `--exigir-guarda` sin guarda).
#: Pausa reanudable (guarda agotada o SIGTERM): relanzar con la misma salida continúa.
SALIDA_PAUSA = 3
SALIDA_GUARDA_AGOTADA = SALIDA_PAUSA
SALIDA_ANALISIS_NO_VALIDO = 4
#: Parada final (modo carga única): no se reanuda sola.
SALIDA_PARADA_FINAL = 5
SALIDA_PARADA_PREVIA = 6
#: Baja (revisión independiente): algún documento terminó en excepción del motor (registrada en su fila y en
#: `error.txt`): la ejecución no es un éxito aunque los demás documentos terminaran.
SALIDA_DOCUMENTOS_CON_EXCEPCION = 7
#: N4 (segunda revisión): el presupuesto se agotó; lo extraído se verificó dentro del tope y lo que no cupo
#: quedó pendiente. Los documentos afectados no cuentan como pares completos.
SALIDA_PRESUPUESTO_AGOTADO = 8
#: V2 (cuarta revisión): sin agotar el presupuesto, algún documento quedó con fragmentos pendientes o fallidos, o
#: con respuestas cortadas (procesados con aviso): la medición no está completa.
SALIDA_DOCUMENTOS_INCOMPLETOS = 9


class ParadaFinal(BaseException):
    """Fin sin reintento (modo carga única). `BaseException`: el motor no la absorbe como fallo de fragmento."""

    def __init__(self, motivo: str, detalle: str = ""):
        super().__init__(f"{motivo}: {detalle}" if detalle else motivo)
        self.motivo, self.detalle = motivo, detalle


def fecha_ollama(texto: str) -> datetime:
    """`expires_at` de Ollama (RFC 3339 con nanosegundos) como datetime con zona."""
    m = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)?", texto.strip())
    if m is None:
        raise ValueError(f"fecha no reconocida: {texto!r}")
    base, frac, zona = m.groups()
    zona = "+00:00" if zona in (None, "Z") else zona
    return datetime.fromisoformat(base + (frac or "")[:7] + zona)


class CargaUnica:
    """El ejecutor nunca carga el modelo: antes de cada petición, `/api/ps` debe mostrarlo residente,
    con el mismo contexto y sin caducar en los próximos `margen_s` segundos."""

    def __init__(self, url: str, modelo: str, num_ctx: int, *, margen_s: float = 60.0,
                 contexto_no_informado: str = "parar", consultar=None, ahora=None):
        self.url, self.modelo, self.num_ctx, self.margen_s = url.rstrip("/"), modelo, num_ctx, margen_s
        self.contexto_no_informado = contexto_no_informado
        self.consultar = consultar or self._consultar_ps
        self.ahora = ahora or (lambda: datetime.now(timezone.utc))
        self.comprobaciones = 0

    def _consultar_ps(self) -> dict:
        u = urllib.parse.urlsplit(self.url)
        clase = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        c = clase(u.hostname, u.port, timeout=10)
        try:
            c.request("GET", u.path + "/api/ps")
            r = c.getresponse()
            datos = r.read()
        finally:
            c.close()
        if r.status != 200:
            raise ValueError(f"/api/ps respondió {r.status}")
        return json.loads(datos)

    def comprobar(self) -> None:
        self.comprobaciones += 1
        try:
            ps = self.consultar()
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise ParadaFinal("ps_no_disponible", type(e).__name__) from None
        m = next((x for x in ps.get("models") or [] if self.modelo in (x.get("name"), x.get("model"))), None)
        if m is None:
            raise ParadaFinal("modelo_no_residente", self.modelo)
        ctx = m.get("context_length")
        if ctx is None:
            if self.contexto_no_informado != "aceptar":
                raise ParadaFinal("contexto_no_informado", "/api/ps no da context_length")
        elif int(ctx) != self.num_ctx:
            raise ParadaFinal("contexto_distinto", f"residente {ctx}, pedido {self.num_ctx}")
        try:
            quedan = (fecha_ollama(m["expires_at"]) - self.ahora()).total_seconds()
        except (KeyError, ValueError, TypeError, AttributeError):
            raise ParadaFinal("caducidad_desconocida", str(m.get("expires_at"))) from None
        if quedan < self.margen_s:
            raise ParadaFinal("caduca_pronto", f"quedan {quedan:.0f} s")


def parada_previa(salida: Path, reanudar: bool) -> dict | None:
    """La parada final anterior, si la hay y no se autoriza reanudar; si se autoriza, se archiva."""
    ruta = salida / "parada.json"
    if not ruta.exists():
        return None
    previa = json.loads(ruta.read_text())
    if not reanudar:
        return previa
    n = len(list(salida.glob("parada-*.json")))
    ruta.rename(salida / f"parada-{n + 1}.json")
    return None


def escribir_parada(salida: Path, e: ParadaFinal, respuestas_grabadas: int) -> dict:
    d = {"motivo": e.motivo, "detalle": e.detalle, "hora": datetime.now(timezone.utc).isoformat(timespec="seconds"),
         "respuestas_grabadas": respuestas_grabadas,
         "reanudar": "relanzar la misma orden con --reanudar-tras-parada"}
    (salida / "parada.json").write_text(json.dumps(d, ensure_ascii=False, indent=1))
    return d


class Cortado(BaseException):
    """SIGTERM: no es un error del fragmento (el motor solo captura `Exception`); sube hasta `main`."""


_EN_CURSO: set = set()
_CERROJO = threading.Lock()
_CORTANDO = threading.Event()


def _cerrar(conexion) -> None:
    s = conexion.sock
    if s is not None:
        try:
            s.shutdown(socket.SHUT_RDWR)   # inmediato aunque queden referencias al socket
        except OSError:
            pass
    conexion.close()


def _al_sigterm(signum, frame):
    _CORTANDO.set()
    with _CERROJO:
        en_curso = list(_EN_CURSO)
    for c in en_curso:                    # la petición en curso se cierra ya, sin esperar su respuesta
        _cerrar(c)
    raise Cortado("SIGTERM")


def instalar_corte():
    """Instala el manejador de SIGTERM; devuelve el anterior."""
    _CORTANDO.clear()
    return signal.signal(signal.SIGTERM, _al_sigterm)


class _ErrorServidor(Exception):
    pass


class _RespuestaCortada(Exception):
    """La respuesta empezó (cabeceras recibidas) pero no llegó entera o no es JSON válido."""


class GuardaDenegada(RuntimeError):
    codigo = "guarda_denegada"
    retryable = True


class Guarda:
    """Permiso por petición: ejecuta la orden (sin shell) y exige salida 0 dentro del tiempo máximo.

    También lleva las pausas: una denegación o un error de conexión con Ollama espera `espera_s` y se
    reintenta; tras `reintentos` pausas seguidas sin éxito, la guarda queda agotada (salida ordenada).
    El tiempo de la orden y el de las esperas se registran aparte de la inferencia."""

    def __init__(self, orden: str | None, timeout_s: float = 120.0, espera_s: float = 60.0, reintentos: int = 60,
                 dormir=time.sleep, *, max_pausa_total_s: float | None = None, emergencia: str | None = None,
                 ambigua: str | None = None, tras_espera=None):
        self.args = shlex.split(orden) if orden else None
        #: Modo carga única (estricto): pausa total acotada, patrones de emergencia (parada inmediata) y
        #: de denegación ambigua (una sola espera; un tiempo agotado de la guarda cuenta igual) y
        #: comprobación tras cada espera.
        self.estricto = max_pausa_total_s is not None
        self.max_pausa_total_s, self.tras_espera = max_pausa_total_s, tras_espera
        self.emergencia = re.compile(emergencia) if emergencia else None
        self.ambigua = re.compile(ambigua) if ambigua else None
        self.orden_denegada_s = self.pausa_s = 0.0
        self.ultimo = "permitido"
        self.ambiguas_seguidas = 0
        self.timeout_s, self.espera_entre_s, self.reintentos, self.dormir = timeout_s, espera_s, reintentos, dormir
        self.consultas = self.seguidas = 0
        self.pausas: Counter = Counter()
        self.espera_s = self.orden_s = 0.0
        self.agotada = False

    @property
    def denegaciones(self) -> int:
        return self.pausas["denegado"]

    def permitido(self) -> bool:
        if self.args is None:
            return True
        self.consultas += 1
        t = time.monotonic()
        try:
            r = subprocess.run(self.args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=self.timeout_s, check=False)
        except subprocess.TimeoutExpired:   # tiempo agotado: denegado (ambiguo en modo estricto)
            self.orden_denegada_s += time.monotonic() - t
            self.ultimo = "ambiguo" if self.estricto else "denegado"
            return False
        except OSError:                     # orden inexistente: denegado
            self.orden_denegada_s += time.monotonic() - t
            self.ultimo = "denegado"
            return False
        finally:
            self.orden_s += time.monotonic() - t
        salida = r.stdout.decode("utf-8", "replace")
        if self.emergencia is not None and self.emergencia.search(salida):
            raise ParadaFinal("emergencia_guarda", salida.strip()[:200])
        if r.returncode == 0:
            self.ultimo = "permitido"
            return True
        self.orden_denegada_s += time.monotonic() - t
        self.ultimo = "ambiguo" if self.ambigua is not None and self.ambigua.search(salida) else "denegado"
        return False

    def pausa(self, motivo: str) -> None:
        """Una pausa (denegado, error de conexión…): espera y vuelve, o agota la guarda y lanza."""
        if _CORTANDO.is_set():
            raise Cortado("SIGTERM")
        self.pausas[motivo] += 1
        self.seguidas += 1
        if self.max_pausa_total_s is not None and \
                self.pausa_s + self.orden_denegada_s + self.espera_entre_s > self.max_pausa_total_s:
            raise ParadaFinal("pausa_agotada", f"{self.pausa_s + self.orden_denegada_s:.0f} s en pausa ({motivo})")
        if self.seguidas > self.reintentos:
            self.agotada = True
            raise GuardaDenegada(f"{self.seguidas} pausas seguidas (última: {motivo})")
        print(f"pausa ({motivo}, {self.seguidas}/{self.reintentos}); espera {self.espera_entre_s:.0f} s",
              file=sys.stderr, flush=True)
        t = time.monotonic()
        self.dormir(self.espera_entre_s)
        self.espera_s += time.monotonic() - t
        self.pausa_s += self.espera_entre_s          # cómputo del tope: espera nominal
        if self.tras_espera is not None:
            self.tras_espera()          # p. ej. que el modelo siga residente

    def esperar_permiso(self) -> None:
        if self.agotada:
            raise GuardaDenegada("guarda agotada: no se hacen más peticiones")
        while not self.permitido():
            if self.ultimo == "ambiguo":
                if self.ambiguas_seguidas >= 1:
                    raise ParadaFinal("guarda_ambigua_persistente", "segunda denegación ambigua seguida")
                self.ambiguas_seguidas += 1
                self.pausa("ambiguo")
            else:
                self.ambiguas_seguidas = 0
                self.pausa("denegado")
        self.ambiguas_seguidas = 0

    def exito(self) -> None:
        self.seguidas = 0

    def resumen(self) -> dict:
        return {"definida": self.args is not None, "consultas": self.consultas, "pausas": dict(self.pausas),
                "orden_s": round(self.orden_s, 1), "orden_denegada_s": round(self.orden_denegada_s, 1),
                "espera_s": round(self.espera_s, 1), "agotada": self.agotada}


class Respuestas:
    """`respuestas.jsonl`: respuestas de Ollama grabadas en cuanto llegan, para reanudar sin repetirlas.

    La clave es la huella de la petición sin `keep_alive`; peticiones idénticas se reproducen en orden."""

    def __init__(self, ruta: Path):
        self.ruta = ruta
        self.previas: dict[str, deque] = defaultdict(deque)
        self.reproducidas = 0
        if ruta.exists():
            texto = ruta.read_text()
            for linea in texto.splitlines():
                try:
                    d = json.loads(linea)
                except json.JSONDecodeError:  # última línea cortada a mitad de escritura
                    continue
                if d.get("invalida"):
                    # T2: el motor declaró inválida la última respuesta grabada de esa petición: no se reproduce.
                    if self.previas.get(d["clave"]):
                        self.previas[d["clave"]].pop()
                    continue
                self.previas[d["clave"]].append(d["respuesta"])
            if texto and not texto.endswith("\n"):
                with ruta.open("a") as f:
                    f.write("\n")

    @staticmethod
    def clave(cuerpo: dict) -> str:
        sin = {k: v for k, v in cuerpo.items() if k != "keep_alive"}
        return hashlib.sha256(json.dumps(sin, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def tomar(self, clave: str) -> dict | None:
        q = self.previas.get(clave)
        if not q:
            return None
        self.reproducidas += 1
        return q.popleft()

    def invalidar(self, clave: str) -> None:
        """T2: marca como inválida la última respuesta grabada de `clave` (se conserva en el fichero, no se reproduce)."""
        self._linea({"clave": clave, "invalida": True})

    def grabar(self, clave: str, respuesta: dict) -> None:
        self._linea({"clave": clave, "respuesta": respuesta})

    def _linea(self, d: dict) -> None:
        # SIGTERM se aplaza hasta que la línea está escrita y sincronizada (nunca una respuesta a medias).
        en_principal = threading.current_thread() is threading.main_thread()
        if en_principal:
            signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
        try:
            with self.ruta.open("a") as f:
                f.write(json.dumps(d, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
        finally:
            if en_principal:
                signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})


class PresupuestoAgotado(RuntimeError):
    codigo = "presupuesto_agotado"
    retryable = True


class Contador:
    def __init__(self, max_s: float, max_tokens: int):
        self.max_s, self.max_tokens = max_s, max_tokens
        self.s, self.tokens = 0.0, 0

    def comprobar(self) -> None:
        if self.s >= self.max_s or self.tokens >= self.max_tokens:
            raise PresupuestoAgotado(f"{self.s:.0f} s / {self.tokens} tokens")


class Ollama:
    """Proveedor mínimo de generación y verificación (`/api/chat`), con registro por llamada."""

    requires_fence_output = True

    def __init__(self, url: str, modelo: str, num_ctx: int, contador: Contador, registro: list, tarea: str,
                 *, keep_alive: str | None = None, guarda: Guarda | None = None, respuestas: Respuestas | None = None,
                 carga: CargaUnica | None = None):
        self.url, self.modelo, self.num_ctx = url.rstrip("/"), modelo, num_ctx
        self.contador, self.registro, self.tarea = contador, registro, tarea
        self.keep_alive, self.guarda, self.respuestas = keep_alive, guarda or Guarda(None), respuestas
        self.timeout_s = 1800.0
        self.carga = carga

    def _pedir(self, cuerpo: dict) -> dict:
        u = urllib.parse.urlsplit(self.url)
        clase = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        conexion = clase(u.hostname, u.port, timeout=self.timeout_s)
        with _CERROJO:
            _EN_CURSO.add(conexion)
        try:
            conexion.request("POST", u.path + "/api/chat", body=json.dumps(cuerpo).encode(),
                             headers={"Content-Type": "application/json"})
            r = conexion.getresponse()
            try:
                datos = r.read()
            except (OSError, http.client.HTTPException) as e:
                raise _RespuestaCortada(type(e).__name__) from None
        finally:
            with _CERROJO:
                _EN_CURSO.discard(conexion)
            _cerrar(conexion)
        if r.status >= 500:
            raise _ErrorServidor(r.status)
        if r.status >= 400:
            raise RuntimeError(f"Ollama respondió {r.status}: {datos[:200]!r}")
        try:
            d = json.loads(datos)
        except ValueError:
            raise _RespuestaCortada("JSON incompleto") from None
        if not isinstance(d, dict) or not isinstance(d.get("message"), dict) or "content" not in d["message"]:
            raise _RespuestaCortada("respuesta sin message.content")
        return d

    def _cuerpo(self, req) -> dict:
        cuerpo = {"model": self.modelo, "stream": False,
                  "options": {"temperature": req.temperature, "num_ctx": self.num_ctx, "num_predict": req.max_tokens},
                  "messages": ([{"role": "system", "content": req.system}] if req.system else [])
                  + [{"role": "user", "content": req.prompt}]}
        if req.json_schema is not None:
            cuerpo["format"] = req.json_schema
        return cuerpo

    def respuesta_invalida(self, req) -> None:
        """T2: el motor no pudo usar la respuesta: no se reproducirá al relanzar (se volverá a preguntar)."""
        if self.respuestas is not None:
            self.respuestas.invalidar(Respuestas.clave(self._cuerpo(req)))

    def generate(self, req):
        cuerpo = self._cuerpo(req)
        clave = Respuestas.clave(cuerpo)
        d = self.respuestas.tomar(clave) if self.respuestas is not None else None
        reproducida = d is not None
        t = time.monotonic()
        if d is None:
            self.contador.comprobar()
            if self.keep_alive:
                cuerpo["keep_alive"] = self.keep_alive
            while d is None:
                self.guarda.esperar_permiso()      # la espera no entra en la inferencia: se registra en la guarda
                if self.carga is not None:
                    self.carga.comprobar()         # nunca cargar: residente, mismo contexto, sin caducar
                t = time.monotonic()
                try:
                    d = self._pedir(cuerpo)
                except _ErrorServidor as e:
                    if self.carga is not None:
                        raise ParadaFinal("ollama_error_servidor", str(e)) from None
                    self.guarda.pausa("ollama_error_servidor")
                except _RespuestaCortada as e:
                    if self.carga is not None:
                        raise ParadaFinal("respuesta_cortada", str(e)) from None
                    self.guarda.pausa("respuesta_cortada")
                except (OSError, http.client.HTTPException) as e:
                    # Ollama inalcanzable: con carga única, parada final (un reintento podría recargar el
                    # modelo); si no, pausa conservando el progreso.
                    if self.carga is not None:
                        raise ParadaFinal("ollama_conexion", type(e).__name__) from None
                    self.guarda.pausa("ollama_conexion")
            self.guarda.exito()
            if self.respuestas is not None:
                self.respuestas.grabar(clave, d)
        pared = time.monotonic() - t
        ns = lambda k: (d.get(k) or 0) / 1e9
        fila = {"tarea": self.tarea, "sistema": (req.system or "")[:40], "entrada_caracteres": len(req.prompt),
                "prompt_eval_count": d.get("prompt_eval_count"), "eval_count": d.get("eval_count"),
                "prompt_eval_s": ns("prompt_eval_duration"), "eval_s": ns("eval_duration"),
                "load_s": ns("load_duration"), "total_s": ns("total_duration"), "pared_s": round(pared, 2),
                "done_reason": d.get("done_reason"), "reproducida": reproducida, "num_predict": req.max_tokens,
                "hilo_principal": threading.current_thread() is threading.main_thread(), "salida": d["message"]["content"]}
        self.registro.append(fila)
        self.contador.s += fila["prompt_eval_s"] + fila["eval_s"]
        self.contador.tokens += (d.get("prompt_eval_count") or 0) + (d.get("eval_count") or 0)
        fin = FinishReason.length if d.get("done_reason") == "length" else FinishReason.stop
        return GenerationResult(text=d["message"]["content"], finish_reason=fin,
                                model=ModelRef(provider_id="ollama", capability=self.tarea, model=self.modelo),
                                usage=Usage(calls=1, prompt_tokens=d.get("prompt_eval_count") or 0,
                                            completion_tokens=d.get("eval_count") or 0,
                                            inference_seconds=fila["prompt_eval_s"] + fila["eval_s"],
                                            cold_load_seconds=fila["load_s"]))


class SinPublicadas:
    """Cada documento se compara aislado: ninguna entidad publicada previa (igual para ambas variantes)."""

    def find(self, vault_id, names, limit=10, *, alcance=None):
        return []

    def find_contextual(self, vault_id, profile, limit=10, *, alcance=None):
        return []

    def get(self, vault_id, ids, *, alcance=None):
        return []


@dataclass
class Proveedores:
    generation: object
    verification: object
    embeddings: object = None
    vision: object = None
    reranker: object = None


def tiempos_lote(llamadas: list, motor: dict, pared: float) -> dict:
    """Desglose del tiempo (s). Carga, prellenado y generación son los que da Ollama por llamada (extracción y
    verificación por separado); identidad y verificación son de pared, medidos por el motor (incluyen sus
    llamadas al modelo; la identidad incluye la verificación de identidad). En ER no hay embeddings: el
    motor no llama a ningún proveedor de embeddings (0, medido como ausencia de llamadas)."""
    def suma(tarea, k):
        return round(sum(x[k] or 0 for x in llamadas if x["tarea"] == tarea), 2)
    return {"carga_s": round(sum(x["load_s"] or 0 for x in llamadas), 2),
            "prellenado_extraccion_s": suma("generacion", "prompt_eval_s"),
            "generacion_extraccion_s": suma("generacion", "eval_s"),
            "prellenado_verificacion_s": suma("verificacion", "prompt_eval_s"),
            "generacion_verificacion_s": suma("verificacion", "eval_s"),
            "extraccion_pared_s": motor.get("extraccion_s", 0.0),
            # Sexta revisión: la verificación de las sondas (fragmentos verificados nada más extraerlos para medir
            # la reserva) va aparte de la extracción; también está dentro de identidad y verificación de pared.
            "sonda_verificacion_pared_s": motor.get("sonda_verificacion_s", 0.0),
            "anclaje_y_verificacion_soporte_pared_s": motor.get("anclaje_s", 0.0),
            "identidad_pared_s": motor.get("identidad_s", 0.0),
            "embeddings_s": 0.0,
            "verificacion_soporte_pared_s": motor.get("verificacion_soporte_s", 0.0),
            "verificacion_identidad_pared_s": motor.get("verificacion_identidad_s", 0.0),
            "motor_total_pared_s": motor.get("total_s", 0.0),
            "total_pared_s": round(pared, 2)}


def resumen_lote(lote: dict, llamadas: list) -> dict:
    estados = Counter(c["decision"]["status"] for c in lote["claims"])
    return {"outcome": lote["outcome"], "llamadas": len(llamadas),
            "llamadas_extraccion": sum(1 for x in llamadas if x["tarea"] == "generacion"),
            "tokens_entrada": sum(x["prompt_eval_count"] or 0 for x in llamadas),
            "tokens_salida": sum(x["eval_count"] or 0 for x in llamadas),
            "segundos_inferencia": round(sum(x["prompt_eval_s"] + x["eval_s"] for x in llamadas), 1),
            "segundos_carga": round(sum(x["load_s"] for x in llamadas), 1),
            "afirmaciones": dict(estados),
            "aceptadas": sum(1 for c in lote["claims"] if c["decision"].get("auto_accepted")),
            "entidades_aceptadas": sum(1 for e in lote["entities"] if e["decision"].get("auto_accepted")),
            "procesados": len(lote["chunk_ids_processed"]),
            "pendientes": len(lote["chunk_ids_pending"]), "fallidos": len(lote["chunk_ids_failed"]),
            # M6 (tercera revisión): procesados con la respuesta cortada (puede faltar conocimiento): aparte.
            "cortados": len({i["chunk_id"] for i in lote["issues"] if i["code"] == "respuesta_cortada"}),
            "filas_perdidas": sum(1 for i in lote["issues"] if i["code"] == "filas_perdidas")}


def comprobar_analisis(analisis: dict, chunks_por_unidad: dict, config: ConfiguracionMotor) -> list[str]:
    """Problemas que impedirían usar el análisis guardado (vacío = aceptable para todos los fragmentos)."""
    problemas = []
    for unidad, cs in chunks_por_unidad.items():
        if unidad not in analisis:
            problemas.append(f"{unidad}: sin análisis")
            continue
        try:
            pre = an_mod.cargar(analisis[unidad])
        except an_mod.AnalisisInvalido as e:
            problemas.append(f"{unidad}: análisis inválido: {e}")
            continue
        motivo = pre.compatible(config.correferencia, config.max_caracteres_ventana)
        if motivo:
            problemas.append(f"{unidad}: incompatible ({motivo})")
        for c in cs:
            if pre.vault_id != c.vault_id:
                problemas.append(f"{c.chunk_id}: análisis de otra bóveda")
            elif pre.resultado(c)[0] is None:
                problemas.append(f"{c.chunk_id}: {pre.resultado(c)[1]}")
    return problemas


def prohibir_stanza() -> None:
    """Fase 2: el análisis viene guardado; cualquier intento de importar Stanza falla (ImportError)."""
    sys.modules["stanza"] = None  # type: ignore[assignment]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--conjunto", required=True, type=Path)
    ap.add_argument("--salida", required=True, type=Path)
    ap.add_argument("--max-segundos", required=True, type=float)
    ap.add_argument("--max-tokens", required=True, type=int)
    ap.add_argument("--modelo", default="qwen2.5:7b")
    ap.add_argument("--num-ctx", type=int, default=8192)
    ap.add_argument("--max-salida", type=int, default=3072)
    ap.add_argument("--reserva-verificacion", type=float, default=300.0,
                    help="segundos de inferencia reservados por fragmento extraído para su verificación, solo hasta "
                         "medir el primero; después, 1,5 × lo medido con un suelo de 30 s (quinta revisión)")
    ap.add_argument("--reserva-verificacion-tokens", type=int, default=4000,
                    help="tokens reservados por fragmento extraído para su verificación (con --max-tokens)")
    ap.add_argument("--documentos", default="", help="ids de documento separados por comas (vacío: todos)")
    ap.add_argument("--max-fragmentos", type=int, default=0,
                    help="solo los N primeros fragmentos de cada documento (0: todos)")
    ap.add_argument("--variantes", default=",".join(VARIANTES), help="modalidad (solo ER)")
    ap.add_argument("--agrupar", choices=("documento", "boveda"), default="documento",
                    help="unidad de proceso: cada documento aislado, o todos los documentos de una bóveda en una sola "
                         "llamada a process (identidades entre documentos). analisis.json se indexa por esa unidad.")
    ap.add_argument("--keep-alive", default=None, help="keep_alive enviado a Ollama en todas las peticiones (p. ej. 30m)")
    ap.add_argument("--exigir-guarda", action="store_true", help="no empezar si S9K_IA_GUARDA_CMD no está definida")
    ap.add_argument("--guarda-timeout", type=float, default=120.0, help="tiempo máximo de la orden de guarda (s)")
    ap.add_argument("--guarda-espera", type=float, default=60.0, help="espera tras una pausa (s, mínimo 60)")
    ap.add_argument("--guarda-reintentos", type=int, default=60, help="pausas seguidas antes de terminar")
    ap.add_argument("--carga-unica", action="store_true",
                    help="nunca cargar el modelo: /api/ps antes de cada petición; errores = parada final")
    ap.add_argument("--reanudar-tras-parada", action="store_true", help="autoriza continuar tras una parada final")
    ap.add_argument("--pausa-max-total", type=float, default=1200.0,
                    help="carga única: segundos totales de pausa por denegación antes de la parada final")
    ap.add_argument("--guarda-emergencia", default=None,
                    help="carga única: expresión regular; si la salida de la guarda casa, parada final inmediata")
    ap.add_argument("--guarda-ambigua", default=None,
                    help="carga única: expresión regular de denegación ambigua (una sola espera; si se repite, "
                         "parada final). Un tiempo agotado de la guarda cuenta igual")
    ap.add_argument("--contexto-no-informado", choices=("parar", "aceptar"), default="parar",
                    help="carga única: qué hacer si /api/ps no informa del contexto del modelo residente")
    a = ap.parse_args(argv)
    if a.guarda_espera < 60:
        ap.error("--guarda-espera: mínimo 60 s entre reintentos")
    orden_guarda = os.environ.get("S9K_IA_GUARDA_CMD") or None
    if a.exigir_guarda and not (orden_guarda and shlex.split(orden_guarda)):
        ap.error("--exigir-guarda: S9K_IA_GUARDA_CMD no está definida")
    variantes = [v for v in a.variantes.split(",") if v]
    if not variantes or set(variantes) - set(VARIANTES):
        ap.error(f"variantes válidas: {', '.join(VARIANTES)}")
    url = os.environ["S9K_OLLAMA_URL"]
    chunks = [SourceChunk.model_validate_json(l) for l in (a.conjunto / "fragmentos.jsonl").read_text().splitlines() if l]
    analisis = json.loads((a.conjunto / "analisis.json").read_text())
    unidad = (lambda c: c.vault_id) if a.agrupar == "boveda" else (lambda c: c.document_id)
    docs = list(dict.fromkeys(unidad(c) for c in chunks))
    if a.documentos:
        docs = [d for d in docs if d in a.documentos.split(",")]
    config = ConfiguracionMotor()
    def fragmentos_de(doc):
        cs = [c for c in chunks if unidad(c) == doc]
        if a.max_fragmentos:
            cs = [c for d_ in dict.fromkeys(c.document_id for c in cs)
                  for c in sorted((c for c in cs if c.document_id == d_), key=lambda c: c.sequence)[:a.max_fragmentos]]
        return cs
    problemas = comprobar_analisis(analisis, {d: fragmentos_de(d) for d in docs}, config)
    if problemas:
        print("análisis guardado no aceptable; no se empieza:\n  " + "\n  ".join(problemas), file=sys.stderr)
        return SALIDA_ANALISIS_NO_VALIDO
    prohibir_stanza()
    a.salida.mkdir(parents=True, exist_ok=True)
    previa = parada_previa(a.salida, a.reanudar_tras_parada)
    if previa is not None:
        print(f"parada final previa ({previa.get('motivo')}, {previa.get('hora')}): no se reanuda sin "
              f"--reanudar-tras-parada", file=sys.stderr)
        return SALIDA_PARADA_PREVIA
    pid = a.salida / "ejecutor.pid"          # para señalarlo sin buscar por nombre; se borra al salir
    pid.write_text(f"{os.getpid()}\n")
    anterior = instalar_corte()
    try:
        return _ejecutar(a, docs, variantes, chunks, analisis, unidad, fragmentos_de, config, url, orden_guarda)
    finally:
        signal.signal(signal.SIGTERM, anterior)
        pid.unlink(missing_ok=True)


def _ejecutar(a, docs, variantes, chunks, analisis, unidad, fragmentos_de, config, url, orden_guarda) -> int:
    carga = CargaUnica(url, a.modelo, a.num_ctx, contexto_no_informado=a.contexto_no_informado) \
        if a.carga_unica else None
    guarda = Guarda(orden_guarda, a.guarda_timeout, a.guarda_espera, a.guarda_reintentos,
                    **(dict(max_pausa_total_s=a.pausa_max_total, emergencia=a.guarda_emergencia,
                            ambigua=a.guarda_ambigua, tras_espera=carga.comprobar) if carga else {}))
    respuestas = Respuestas(a.salida / "respuestas.jsonl")
    contador = Contador(a.max_segundos, a.max_tokens)
    t_inicio = time.monotonic()
    filas, agotado, cortado, parada = [], False, None, None
    try:
        _bucle(a, docs, variantes, chunks, analisis, unidad, fragmentos_de, config, url, guarda, respuestas,
               contador, filas, carga)
    except ParadaFinal as e:
        grabadas = sum(1 for _ in open(respuestas.ruta)) if respuestas.ruta.exists() else 0
        parada = escribir_parada(a.salida, e, grabadas)
        print(f"PARADA FINAL ({e}): lo grabado se conserva; continuar exige --reanudar-tras-parada",
              file=sys.stderr, flush=True)
    except Cortado as e:
        cortado = str(e)
        print(f"cortado ({cortado}): lo grabado se conserva; relanzar con la misma salida continúa",
              file=sys.stderr, flush=True)
    agotado = bool(filas) and filas[-1].pop("_agotado", False)
    # N4: un documento al que no le alcanzó el presupuesto (fragmentos sin extraer o sin verificar) no es un par
    # completo; sus fragmentos procesados sí son medibles y se cuentan aparte.
    completos = [f for f in filas if all(v in f and completo(f[v]) for v in variantes)]
    medibles = {v: sum(f[v].get("procesados", 0) for f in filas if v in f) for v in variantes}
    cortados = {v: sum(f[v].get("cortados", 0) for f in filas if v in f) for v in variantes}
    tot = {v: {k: sum(f[v][k] for f in completos) for k in ("llamadas", "tokens_entrada", "tokens_salida",
                                                            "segundos_inferencia", "aceptadas", "entidades_aceptadas")}
           for v in variantes}
    claves_t = sorted({k for f in filas for v in variantes if v in f for k in f[v].get("tiempos", {})})
    tiempos = {v: {k: round(sum(f[v].get("tiempos", {}).get(k, 0.0) for f in filas if v in f), 2) for k in claves_t}
               for v in variantes}
    (a.salida / "resumen.json").write_text(json.dumps(
        {"documentos": filas, "pares_completos": len(completos), "totales_pares_completos": tot,
         "fragmentos_procesados": medibles, "fragmentos_cortados": cortados,
         "tiempos_totales": tiempos, "pared_total_s": round(time.monotonic() - t_inicio, 1),
         "presupuesto": {"max_segundos": a.max_segundos, "max_tokens": a.max_tokens,
                         "usados_s": round(contador.s, 1), "usados_tokens": contador.tokens, "agotado": agotado},
         "guarda": guarda.resumen(), "keep_alive": a.keep_alive, "num_ctx": a.num_ctx,
         "respuestas_reproducidas": respuestas.reproducidas, "cortado": cortado, "parada": parada,
         "carga_unica": {"comprobaciones_ps": carga.comprobaciones} if carga else None},
        ensure_ascii=False, indent=1))
    return codigo_salida(parada, guarda.agotada or bool(cortado), filas, variantes, agotado)


def codigo_salida(parada, pausa: bool, filas: list[dict], variantes, agotado: bool = False) -> int:
    """Parada final > pausa reanudable > algún documento con excepción del motor > presupuesto agotado > éxito."""
    if parada is not None:
        return SALIDA_PARADA_FINAL
    if pausa:
        return SALIDA_PAUSA
    if any(isinstance(f.get(v), dict) and f[v].get("outcome") == "excepcion" for f in filas for v in variantes):
        return SALIDA_DOCUMENTOS_CON_EXCEPCION
    if agotado or any(isinstance(f.get(v), dict) and f[v].get("agotado") for f in filas for v in variantes):
        return SALIDA_PRESUPUESTO_AGOTADO
    if any(not completo(f[v]) for f in filas for v in variantes if isinstance(f.get(v), dict)):
        return SALIDA_DOCUMENTOS_INCOMPLETOS
    return 0


def completo(r: dict) -> bool:
    """Un documento es par completo solo si terminó sin error ni interrupción, sin agotar el presupuesto, sin
    fragmentos pendientes ni fallidos y sin respuestas cortadas."""
    return ("error" not in r and "interrumpido" not in r and not r.get("agotado") and not r.get("cortados")
            and not r.get("pendientes") and not r.get("fallidos"))


def _bucle(a, docs, variantes, chunks, analisis, unidad, fragmentos_de, config, url, guarda, respuestas, contador,
           filas, carga=None) -> None:
    agotado = False
    mayor_extraccion = 0.0
    for doc in docs:
        par = {}
        for v in variantes:
            if agotado:
                break
            reg: list = []
            comunes = dict(keep_alive=a.keep_alive, guarda=guarda, respuestas=respuestas, carga=carga)
            gen = Ollama(url, a.modelo, a.num_ctx, contador, reg, "generacion", **comunes)
            ver = Ollama(url, a.modelo, a.num_ctx, contador, reg, "verificacion", **comunes)
            cs = fragmentos_de(doc)
            vault = cs[0].vault_id
            # N4: el plazo del motor es lo que queda del presupuesto, medido con el MISMO reloj (segundos de
            # inferencia del contador): el motor deja de extraer a tiempo y verifica lo extraído dentro del tope.
            restante = a.max_segundos - contador.s
            if restante <= config.margen_plazo_s:
                agotado = True
                break
            ctx = EngineContext(vault_id=vault, run_id=derive_id("run", vault, "comparacion", v, doc),
                                job_id=derive_id("job", vault, "comparacion", v, doc),
                                config_snapshot_id=config_id(f"comparacion-{v}"), deadline_seconds=restante,
                                providers=Proveedores(gen, ver), lookup=SinPublicadas(),
                                settings=EngineSettings(max_output_tokens=a.max_salida, max_context_tokens=a.num_ctx))
            motor = MotorIntegrado(dataclasses.replace(config, reserva_verificacion_s=a.reserva_verificacion,
                                                       reserva_verificacion_tokens=a.reserva_verificacion_tokens,
                                                       extraccion_estimada_s=mayor_extraccion))
            t = time.monotonic()
            d = a.salida / v.replace("+", "mas") / doc.split(":")[-1]
            d.mkdir(parents=True, exist_ok=True)
            g0 = (guarda.espera_s, guarda.orden_s)

            def por_documento(reg=reg, g0=g0):
                return {"segundos_inferencia": round(sum(x["prompt_eval_s"] + x["eval_s"] for x in reg), 1),
                        "guarda_espera_s": round(guarda.espera_s - g0[0], 1),
                        "guarda_orden_s": round(guarda.orden_s - g0[1], 1),
                        "tokens_entrada": sum(x["prompt_eval_count"] or 0 for x in reg),
                        "tokens_salida": sum(x["eval_count"] or 0 for x in reg)}
            try:
                lote = json.loads(motor.process(cs, ctx, analisis_precalculado=analisis[doc],
                                                reloj=lambda: contador.s,
                                                tokens_restantes=lambda: a.max_tokens - contador.tokens
                                                ).model_dump_json())
            except (Cortado, ParadaFinal) as e:
                (d / "llamadas.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in reg))
                n = len([c for c in chunks if unidad(c) == doc])
                filas.append({"documento": doc, "fragmentos": min(n, a.max_fragmentos or n),
                              v: {"outcome": "interrumpido", "interrumpido": str(e), "llamadas": len(reg),
                                  **por_documento()}})
                raise
            except Exception as e:  # noqa: BLE001 — un documento que falla se registra y se sigue
                # Las respuestas grabadas se guardan igual: permiten reproducir el fallo sin Qwen.
                (d / "llamadas.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in reg))
                (d / "error.txt").write_text(traceback.format_exc())
                par[v] = {"outcome": "excepcion", "error": f"{type(e).__name__}: {str(e)[:300]}", "llamadas": len(reg),
                          **por_documento(),
                          "pared_s": round(time.monotonic() - t, 1),
                          "tiempos": tiempos_lote(reg, motor.ultimos_tiempos, time.monotonic() - t)}
                agotado = contador.s >= a.max_segundos or contador.tokens >= a.max_tokens or guarda.agotada
                continue
            (d / "lote.json").write_text(json.dumps(lote, ensure_ascii=False, indent=1))
            (d / "llamadas.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in reg))
            # V1 (cuarta revisión): la estimación de una extracción no incluye los reintentos con más salida (M6).
            mayor_extraccion = max([mayor_extraccion] + [x["prompt_eval_s"] + x["eval_s"] for x in reg
                                                         if x["tarea"] == "generacion"
                                                         and x.get("num_predict", a.max_salida) <= a.max_salida])
            par[v] = {**resumen_lote(lote, reg), **por_documento(), "pared_s": round(time.monotonic() - t, 1),
                      "tiempos": tiempos_lote(reg, motor.ultimos_tiempos, time.monotonic() - t)}
            # T3 (tercera revisión): solo por código; el texto de los mensajes no es una interfaz.
            sin_presupuesto = any(i["code"] in ("presupuesto_agotado", "plazo_agotado") for i in lote["issues"])
            if sin_presupuesto:
                par[v]["agotado"] = True
            agotado = sin_presupuesto or contador.s >= a.max_segundos or contador.tokens >= a.max_tokens \
                or guarda.agotada
            if guarda.agotada:
                par[v]["detenido"] = "guarda_denegada"
        n = len([c for c in chunks if unidad(c) == doc])
        filas.append({"documento": doc, "fragmentos": min(n, a.max_fragmentos or n), **par,
                      **({} if par else {"no_iniciado": "presupuesto_agotado"})})
        print(json.dumps(filas[-1], ensure_ascii=False), flush=True)
        if agotado:
            filas[-1]["_agotado"] = True
            break


if __name__ == "__main__":
    raise SystemExit(main())
