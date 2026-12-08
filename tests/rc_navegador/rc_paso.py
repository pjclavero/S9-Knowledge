#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Enganche con el ejecutor de una RC-E2E: un paso del contrato por invocación.

    <python del venv de la batería> tests/rc_navegador/rc_paso.py --paso <id>
    <python> tests/rc_navegador/rc_paso.py --autoprueba        (sin instalación)

Ejecuta las pruebas cuyo marcador ``cubre(...)`` nombra ese paso (``7.M1``,
``8.M6a``, ``10.M2``…) y sale con UNO de estos tres códigos, y con ninguno más:

    0    PASS     TODAS las pruebas seleccionadas se ejecutaron y pasaron
    1    FAIL     del PRODUCTO: todas las seleccionadas se juzgaron y alguna falló
    75   BLOCKED  el paso no se midió entero, o falló el INSTRUMENTO: ninguna
                  prueba lo cubre; alguna quedó PENDING o BLOCKED; pytest no
                  terminó su recorrido (rc 2, 3, 4, 5 o señal); lo juzgado no
                  coincide con lo seleccionado; el resultado es de otro paso;
                  falta parametrización; una prueba se saltó sin motivo
                  declarado; la evidencia llevaba un secreto; no se pudo
                  establecer el HEAD de la batería; o este guion tuvo un error
                  propio (se envuelve: nunca sale una traza con otro código)

La causa exacta queda en ``<id>.resultado.json`` (campos ``causa`` y
``detalle``). Los códigos 76, 77 y 78 son INTERNOS, entre el ``conftest`` y este
guion: nunca llegan a quien lo invoca.

Lo que impide un verde falso (cada punto tiene su caso en ``--autoprueba``):

* Cada invocación escribe en un directorio NUEVO (``bateria-<paso>-<marca>``):
  no puede leer el resultado de otra.
* El código de pytest tiene que ser el de la propia batería (0, 1, 75, 76, 77,
  78). Cualquier otro —incluido el 4 de una configuración inválida— es BLOCKED
  con su causa real, exista o no un ``resultado.json``.
* El resultado tiene que ser de ESTE paso, y las pruebas juzgadas tienen que
  ser exactamente las seleccionadas. Dos de seis en verde no son un PASS.
* PASS exige además que el código de la batería sea 0.
* FAIL (1) sólo se dice del producto. Un fallo del instrumento —incluida una
  excepción de este guion— es 75, para que nadie lo lea como defecto medido.
* El HEAD de la batería se lee del ``.git`` del checkout sin lanzar ningún
  proceso (funciona con un checkout de root ejecutado por otra cuenta) y se
  contrasta con ``RC_NAV_SHA`` si viene. Si no se puede establecer, o el
  resultado es de otro HEAD, BLOCKED.

Qué recibe del ejecutor (entorno ``RC_NAV_*``; se invoca con ``env -i``):

    RC_NAV_BASE_URL, RC_NAV_CA_FILE     instalación y CA
    RC_NAV_EVIDENCIA                    directorio donde dejar la evidencia
    RC_NAV_CORRIDA                      identificador de la corrida (sin él, los
                                        pasos con estado quedan BLOCKED)
    RC_NAV_WORKSPACE, RC_NAV_WORKSPACE_AJENO, RC_NAV_SUJETO
    RC_NAV_SHA                          (opcional) SHA completo que la batería
                                        debe tener; si no coincide, BLOCKED
    RC_NAV_CRED_FILE                    credencial del administrador de la instalación

Qué pone la batería: sus cuentas de prueba y lo que la instalación tiene. Como
el ejecutor limpia el entorno, eso se lee de un fichero local NO versionado,
``tests/rc_navegador/.entorno-local`` (líneas ``CLAVE=valor``, sólo rutas y
declaraciones, ningún secreto), por ejemplo::

    S9K_RC_NAV_CREDENCIALES=<ruta 0600 fuera del repo>
    S9K_RC_NAV_CAPACIDADES=panel_b,panel_c,boveda
    S9K_RC_NAV_IDLE_MINUTOS=60
    PLAYWRIGHT_BROWSERS_PATH=<directorio donde se instaló el navegador>

(la última hace falta porque el ejecutor cambia ``HOME`` y Playwright busca el
navegador bajo el ``HOME`` de quien lo instaló).

Las cuentas de prueba son las de ``herramientas/usuarios_de_prueba.py``; la
credencial del administrador de la instalación NO se usa salvo que el fichero
local diga ``S9K_RC_NAV_ADMIN_DEL_EJECUTOR=1`` (necesario en 7.B1, donde aún
no existe ninguna cuenta). En ese caso las credenciales combinadas viajan al
proceso de pytest por una tubería heredada: no se escribe ninguna copia en
disco, así que no puede quedar ninguna si el proceso muere.

Qué deja en ``RC_NAV_EVIDENCIA``:

    <id>.resultado.json   {"paso", "estado", "criterio", "detalle", "pruebas", …}
    <id>.png              última captura del paso
    <id>.txt              texto: cada prueba, su estado y sus pasos
    <id>.pytest.txt       salida de pytest, REDACTADA
    bateria-<id>-<marca>/ capturas y HTML por prueba (sin trazas de Playwright)

Todo pasa por la redacción y por el buscador de fugas (también la salida de
pytest); si aparece un secreto conocido, el paso no vale como evidencia:
BLOCKED con causa ``fuga_de_secreto`` (o FAIL, si además falló el producto).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))

import soporte  # noqa: E402  (sólo biblioteca estándar: no importa Playwright)
from soporte import (  # noqa: E402
    RC_FAIL,
    RC_FUGA,
    RC_INCOMPLETA,
    RC_PASS,
    RC_SALTO_NO_DECLARADO,
    RC_SIN_MEDIR,
    Estado,
    EstadoNoValido,
    Redactor,
)

RC_BLOQUEADO = 75
#: Lo ÚNICO que este guion devuelve a quien lo invoca con ``--paso``.
RC_DEL_CONTRATO = (RC_PASS, RC_FAIL, RC_BLOQUEADO)
PREFIJO = soporte.PREFIJO
RE_PASO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}")
#: Códigos con los que la batería termina cuando pytest SÍ hizo su recorrido.
RC_DE_LA_BATERIA = (RC_PASS, RC_FAIL, RC_SIN_MEDIR, RC_SALTO_NO_DECLARADO, RC_FUGA, RC_INCOMPLETA)
_SIGNIFICADO_DE_PYTEST = {
    2: "interrumpido o con errores de colección",
    3: "error interno de pytest",
    4: "error de uso o de configuración",
    5: "no se recolectó ninguna prueba: ninguna cubre este paso",
}


def _entorno_local() -> dict:
    datos = {}
    ruta = AQUI / ".entorno-local"
    if ruta.is_file():
        for linea in ruta.read_text(encoding="utf-8").splitlines():
            linea = linea.strip()
            if linea and not linea.startswith("#") and "=" in linea:
                clave, _, valor = linea.partition("=")
                datos[clave.strip()] = valor.strip()
    return datos


# ---------------------------------------------------------------------------
# El veredicto: función pura, la misma que ejercita la autoprueba
# ---------------------------------------------------------------------------

def juzgar(paso: str, pytest_rc: int, datos, ultima_linea: str = "",
           head: str = "") -> tuple[str, int, str, str]:
    """(estado, rc, detalle, causa) de un paso a partir de lo que dejó la batería.

    ``datos`` es el ``resultado.json`` de ESTA invocación (o None si no lo hay).
    ``head``, si se da, es el HEAD de la batería que estableció este guion: el
    resultado tiene que ser de ese mismo HEAD.

    ``rc`` es siempre 0, 1 o 75. FAIL (1) sólo se dice cuando todas las pruebas
    seleccionadas se juzgaron y alguna FALLÓ: es un veredicto sobre el
    producto. Todo lo demás que no sea verde —incluidos los fallos del propio
    instrumento— es BLOCKED (75), con su ``causa``.
    """
    def bloqueado(causa: str, detalle: str) -> tuple[str, int, str, str]:
        return ("BLOCKED", RC_BLOQUEADO, detalle, causa)

    if pytest_rc not in RC_DE_LA_BATERIA:
        significado = _SIGNIFICADO_DE_PYTEST.get(pytest_rc, "terminó por una señal o con un código no previsto")
        return bloqueado("pytest_no_termino",
                         f"pytest no terminó su recorrido (rc {pytest_rc}: {significado}); no hay veredicto. "
                         f"Última línea: {ultima_linea[:300]}")
    if not isinstance(datos, dict):
        return bloqueado("sin_resultado",
                         f"la batería terminó con rc {pytest_rc} sin dejar resultado.json: no hay veredicto")
    if datos.get("paso") != paso:
        return bloqueado("resultado_de_otro_paso",
                         f"el resultado es del paso {datos.get('paso')!r}, no de {paso!r}: no se usa")
    if datos.get("pytest_rc") not in (0, 1) or datos.get("rc") != pytest_rc:
        return bloqueado("resultado_incoherente",
                         f"el resultado no corresponde a esta ejecución (rc anotado {datos.get('rc')!r}, "
                         f"rc obtenido {pytest_rc})")
    if head and datos.get("bateria_head") != head:
        return bloqueado("head_no_coincide",
                         f"el resultado dice ser de la batería {datos.get('bateria_head')!r} y este guion "
                         f"estableció {head}: no se usa")
    pruebas = datos.get("pruebas") if isinstance(datos.get("pruebas"), list) else []
    seleccionadas = datos.get("seleccionadas")
    if not isinstance(seleccionadas, list):
        return bloqueado("sin_seleccion", "el resultado no dice qué pruebas se seleccionaron: no hay veredicto")
    if not seleccionadas:
        return bloqueado("nadie_cubre", "ninguna prueba de la batería cubre este paso")
    juzgadas = sorted(str(p.get("prueba")) for p in pruebas if p.get("estado"))
    if sorted(str(s) for s in seleccionadas) != juzgadas or pytest_rc == RC_INCOMPLETA:
        return bloqueado("ejecucion_parcial",
                         f"ejecución parcial: {len(seleccionadas)} pruebas seleccionadas y {len(juzgadas)} juzgadas")

    # A partir de aquí TODAS las seleccionadas tienen veredicto.
    def nombres(filas) -> str:
        return ", ".join(str(p.get("prueba")).split("::")[-1] for p in filas)

    juzgables = [p for p in pruebas if p.get("estado")]
    estados = [p["estado"] for p in juzgables]
    fallidas = [p for p in juzgables if p["estado"] == "FAIL"]
    sin_declarar = [p for p in juzgables if p["estado"] not in ("PASS", "FAIL", "PENDING", "BLOCKED")]
    fuga = bool(datos.get("fugas_de_secretos")) or pytest_rc == RC_FUGA
    if fallidas:
        detalle = "fallan: " + nombres(fallidas)
        if sin_declarar:
            detalle += "; además se saltaron sin motivo declarado: " + nombres(sin_declarar)
        if fuga:
            detalle += "; además la evidencia contenía un secreto conocido"
        return ("FAIL", RC_FAIL, detalle, "producto")
    if sin_declarar or pytest_rc == RC_SALTO_NO_DECLARADO:
        return bloqueado("salto_no_declarado",
                         "fallo del instrumento, no del producto: se saltaron sin motivo declarado "
                         "(PENDING[…] / BLOCKED[…]): " + (nombres(sin_declarar) or "la batería salió con 76"))
    if fuga:
        return bloqueado("fuga_de_secreto",
                         "fallo del instrumento, no del producto: la evidencia contenía un secreto "
                         "conocido; no se usa como evidencia")
    if any(e != "PASS" for e in estados):
        motivos = sorted({str(p.get("motivo", ""))[:160] for p in juzgables if p["estado"] != "PASS"})
        return bloqueado("sin_ejecutar",
                         f"{estados.count('PASS')} en verde y {len(estados) - estados.count('PASS')} sin ejecutar: "
                         + " | ".join(motivos))
    if pytest_rc != RC_PASS:
        return bloqueado("rc_incoherente",
                         f"todas las pruebas figuran en verde pero la batería salió con rc {pytest_rc}: incoherente")
    return ("PASS", RC_PASS, f"{len(estados)} pruebas seleccionadas, ejecutadas y en verde", "")


# ---------------------------------------------------------------------------
# Lanzamiento real de la batería
# ---------------------------------------------------------------------------

def lanzar_pytest(paso: str, entorno: dict, credenciales_json: str = "") -> tuple[int, str, str]:
    """Ejecuta la batería para ``paso``. Devuelve (rc, stdout, stderr)."""
    orden = [sys.executable, "-m", "pytest", str(AQUI), "--paso", paso, "-p", "no:randomly", "-q", "--color=no"]
    if not credenciales_json:
        p = subprocess.run(orden, cwd=str(AQUI.parents[1]), env=entorno, capture_output=True, text=True)
        return p.returncode, p.stdout, p.stderr
    # Credenciales combinadas: por una tubería heredada, nunca por un fichero.
    lectura, escritura = os.pipe()
    try:
        os.write(escritura, credenciales_json.encode("utf-8"))
    finally:
        os.close(escritura)
    try:
        entorno = dict(entorno)
        entorno[PREFIJO + "CREDENCIALES_FD"] = str(lectura)
        p = subprocess.run(orden, cwd=str(AQUI.parents[1]), env=entorno, capture_output=True,
                           text=True, pass_fds=(lectura,))
    finally:
        os.close(lectura)
    return p.returncode, p.stdout, p.stderr


def _resultado_del_paso(evidencia: Path, paso: str, estado: str, detalle: str, rc: int, extra=None,
                        causa: str = "") -> int:
    evidencia.mkdir(parents=True, exist_ok=True)
    cuerpo = {
        "paso": paso,
        "estado": estado,
        "causa": causa,
        "criterio": "todas las pruebas de tests/rc_navegador que cubren el paso, seleccionadas, "
                    "ejecutadas y en verde, con el código de salida de la batería a 0",
        "detalle": detalle,
        "sujeto": os.environ.get("RC_NAV_SUJETO", ""),
        "rc": rc,
    }
    cuerpo.update(extra or {})
    (evidencia / f"{paso}.resultado.json").write_text(
        json.dumps(cuerpo, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"NAVEGADOR paso={paso} estado={estado} rc={rc} causa={causa or '-'} :: {detalle}")
    return rc


def ejecutar_paso(paso: str, evidencia: Path, entorno: dict, *, lanzador=lanzar_pytest,
                  credenciales_json: str = "", secretos=(), head: str = "") -> int:
    """Un paso, de principio a fin. ``lanzador`` se sustituye en la autoprueba.

    ``head``: el HEAD de la batería ya establecido; el resultado tiene que ser suyo.
    """
    marca = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + f"-{os.getpid()}"
    salida = evidencia / f"bateria-{paso}-{marca}"
    evidencia.mkdir(parents=True, exist_ok=True)
    try:
        salida.mkdir(mode=0o700)          # NUEVO: si existiera, no se reutiliza
    except FileExistsError:
        return _resultado_del_paso(evidencia, paso, "BLOCKED",
                                   "el directorio de esta invocación ya existía: no se reutiliza", RC_BLOQUEADO,
                                   causa="directorio_reutilizado")
    for rancio in (f"{paso}.resultado.json", f"{paso}.png", f"{paso}.txt", f"{paso}.pytest.txt"):
        (evidencia / rancio).unlink(missing_ok=True)

    entorno = dict(entorno)
    entorno[PREFIJO + "SALIDA"] = str(salida)
    entorno[PREFIJO + "SIN_TRAZA"] = "1"
    pytest_rc, stdout, stderr = lanzador(paso, entorno, credenciales_json)

    redactor = Redactor()
    for secreto in secretos:
        redactor.registrar(secreto)
    (evidencia / f"{paso}.pytest.txt").write_text(
        f"PYTEST_RC={pytest_rc}\n" + redactor.texto(stdout[-20000:] + stderr[-4000:]), encoding="utf-8"
    )
    lineas_utiles = [l for l in (stderr.strip() or stdout.strip()).splitlines() if l.strip()]
    ultima = redactor.texto(lineas_utiles[-1]) if lineas_utiles else "sin salida"

    datos = None
    fichero = salida / "resultado.json"
    if fichero.is_file():
        try:
            datos = json.loads(fichero.read_text(encoding="utf-8"))
        except ValueError:
            datos = None
    estado, rc, detalle, causa = juzgar(paso, pytest_rc, datos, ultima, head)

    pruebas = []
    if isinstance(datos, dict) and isinstance(datos.get("pruebas"), list):
        pruebas = [{"prueba": p.get("prueba"), "estado": p.get("estado"), "motivo": p.get("motivo")}
                   for p in datos["pruebas"]]
        lineas, ultima_captura = [], None
        for p in datos["pruebas"]:
            lineas.append(f"== {p.get('prueba')} :: {p.get('estado')} {p.get('motivo')}")
            directorio = Path(p["evidencia"]) if p.get("evidencia") else None
            if directorio and (directorio / "pasos.json").is_file():
                # El resumen legible no decide nada: si los pasos de una prueba
                # no se pueden leer, se dice y se sigue; el veredicto no cambia.
                try:
                    for registro in json.loads((directorio / "pasos.json").read_text(encoding="utf-8")):
                        if "paso" in registro:
                            lineas.append(f"   {registro['n']:02d} {registro['paso']} · {registro.get('url', '')} · "
                                          f"HTTP {registro.get('estado_http')} · {registro.get('titulo', '')}")
                            if registro.get("captura"):
                                ultima_captura = directorio / registro["captura"]
                        else:
                            lineas.append(f"   {registro['n']:02d} DATO {registro['dato']}: "
                                          f"{json.dumps(registro['valor'], ensure_ascii=False)[:600]}")
                except (OSError, ValueError, KeyError, TypeError):
                    lineas.append("   (los pasos de esta prueba no se pudieron leer)")
        (evidencia / f"{paso}.txt").write_text(redactor.texto("\n".join(lineas)) + "\n", encoding="utf-8")
        if ultima_captura and ultima_captura.is_file():
            shutil.copyfile(ultima_captura, evidencia / f"{paso}.png")

    # Lo que escribió ESTE guion también pasa por el buscador de fugas.
    if redactor.fugas(evidencia):
        if estado == "FAIL":
            detalle += "; además la evidencia del paso contenía un secreto conocido"
        else:
            estado, rc, causa = "BLOCKED", RC_BLOQUEADO, "fuga_de_secreto"
            detalle = ("fallo del instrumento, no del producto: la evidencia del paso contenía un "
                       "secreto conocido; no se usa como evidencia")
    extra = {
        "pytest_rc": pytest_rc,
        "directorio_de_la_bateria": salida.name,
        "pruebas": pruebas,
    }
    if isinstance(datos, dict):
        for clave in ("generado_utc", "corrida", "bateria_head", "versiones", "seleccionadas", "completa"):
            extra[clave] = datos.get(clave)
    if head:
        extra["bateria_head_establecido"] = head
    return _resultado_del_paso(evidencia, paso, estado, detalle, rc, extra, causa=causa)


def con_contrato(paso: str, funcion, evidencia=None) -> int:
    """Ejecuta ``funcion(paso)`` y devuelve SÓLO 0, 1 o 75.

    Una excepción de este guion (evidencia no escribible, un fichero corrupto,
    un error de programación) no es un veredicto sobre el producto: se envuelve
    y sale 75 BLOCKED con causa ``error_del_instrumento``. Sin esto, Python
    saldría con 1 y quien invoca lo leería como FAIL del producto.
    """
    try:
        rc = funcion(paso)
    except Exception as exc:  # noqa: BLE001  (es justo lo que se quiere: todo)
        # Sólo el tipo y el lugar: el texto de una excepción puede citar datos.
        marco = traceback.extract_tb(exc.__traceback__)[-1] if exc.__traceback__ else None
        lugar = f"{Path(marco.filename).name}:{marco.lineno}" if marco else "lugar desconocido"
        detalle = (f"error del propio instrumento ({type(exc).__name__} en {lugar}): no es un veredicto "
                   "sobre el producto y no hay medida")
        if isinstance(exc, OSError) and exc.strerror:
            detalle += f" [{exc.strerror}: {exc.filename}]"
        try:
            destino = Path(evidencia or os.environ.get("RC_NAV_EVIDENCIA") or tempfile.mkdtemp(prefix="rc-nav-"))
            nombre = paso if isinstance(paso, str) and RE_PASO.fullmatch(paso) else "paso-invalido"
            return _resultado_del_paso(destino, nombre, "BLOCKED", detalle, RC_BLOQUEADO,
                                       causa="error_del_instrumento")
        except Exception:  # noqa: BLE001  (ni siquiera se pudo escribir el resultado)
            print(f"NAVEGADOR paso={paso} estado=BLOCKED rc={RC_BLOQUEADO} causa=error_del_instrumento :: "
                  f"{detalle} (y no se pudo escribir el resultado)")
            return RC_BLOQUEADO
    if rc not in RC_DEL_CONTRATO:
        print(f"NAVEGADOR paso={paso} rc interno {rc!r} fuera del contrato (0, 1, 75): se devuelve 75")
        return RC_BLOQUEADO
    return rc


def principal(paso: str) -> int:
    evidencia = Path(os.environ.get("RC_NAV_EVIDENCIA") or tempfile.mkdtemp(prefix="rc-nav-"))
    if not RE_PASO.fullmatch(paso):
        print("NAVEGADOR paso inválido: sólo letras, cifras, punto, guion y subrayado (máx. 40)")
        return _resultado_del_paso(evidencia, "paso-invalido", "BLOCKED",
                                   "el identificador de paso recibido no es válido", RC_BLOQUEADO,
                                   causa="paso_invalido")

    entorno = dict(os.environ)
    entorno.update(_entorno_local())
    # Qué batería va a medir. Sin eso, el resultado no se puede atribuir.
    head, origen_del_head = soporte.head_de_la_bateria(entorno)
    if not head:
        return _resultado_del_paso(
            evidencia, paso, "BLOCKED",
            f"no se puede establecer el HEAD de la batería: {origen_del_head}", RC_BLOQUEADO,
            causa="head_desconocido")
    entorno[PREFIJO + "SHA"] = head
    for origen, destino in (("RC_NAV_BASE_URL", "BASE_URL"), ("RC_NAV_CA_FILE", "CA_FILE"),
                            ("RC_NAV_WORKSPACE", "WORKSPACE"), ("RC_NAV_WORKSPACE_AJENO", "OTRO_WORKSPACE"),
                            ("RC_NAV_CORRIDA", "CORRIDA")):
        if os.environ.get(origen):
            entorno[PREFIJO + destino] = os.environ[origen]

    ruta_cred = entorno.get(PREFIJO + "CREDENCIALES", "")
    if not ruta_cred:
        return _resultado_del_paso(
            evidencia, paso, "BLOCKED",
            "falta S9K_RC_NAV_CREDENCIALES (en el entorno o en tests/rc_navegador/.entorno-local)", RC_BLOQUEADO,
            causa="falta_configuracion")
    try:
        cuentas = soporte.leer_credenciales(Path(ruta_cred))
    except soporte.ConfiguracionInvalida as exc:
        return _resultado_del_paso(evidencia, paso, "BLOCKED", f"credenciales de la batería: {exc}", RC_BLOQUEADO,
                                   causa="falta_configuracion")
    secretos = [c["password"] for c in cuentas.values()]

    credenciales_json = ""
    if entorno.get(PREFIJO + "ADMIN_DEL_EJECUTOR") == "1":
        try:
            dada = json.loads(Path(os.environ.get("RC_NAV_CRED_FILE", "")).read_text(encoding="utf-8"))
            usuario = dada.get("username") or dada.get("usuario") or dada.get("user")
            clave = dada.get("password") or dada.get("clave")
        except (OSError, ValueError, AttributeError) as exc:
            return _resultado_del_paso(
                evidencia, paso, "BLOCKED",
                f"RC_NAV_CRED_FILE no se puede leer como JSON ({type(exc).__name__})", RC_BLOQUEADO,
                causa="falta_configuracion")
        if not usuario or not clave:
            return _resultado_del_paso(evidencia, paso, "BLOCKED",
                                       "RC_NAV_CRED_FILE no trae usuario y contraseña reconocibles", RC_BLOQUEADO,
                                       causa="falta_configuracion")
        cuentas = dict(cuentas)
        cuentas["admin"] = {"username": usuario, "password": clave, "role": "admin"}
        secretos.append(clave)
        credenciales_json = json.dumps({"cuentas": cuentas})

    return ejecutar_paso(paso, evidencia, entorno, credenciales_json=credenciales_json, secretos=secretos,
                         head=head)


# ---------------------------------------------------------------------------
# Autoprueba: el instrumento, contra dobles locales, sin tocar ninguna instalación
# ---------------------------------------------------------------------------

def _fila(nombre: str, estado: str, motivo: str = "") -> dict:
    return {"prueba": f"tests/rc_navegador/test_doble.py::{nombre}", "estado": estado, "motivo": motivo,
            "cubre": [], "necesita_grafo": False, "evidencia": ""}


def _doble(rc: int, resultado=None, salida_estandar: str = "", error: str = ""):
    """Un lanzador falso: hace de pytest. Escribe (o no) un resultado.json en
    el directorio de ESTA invocación y devuelve el código que se le diga."""

    def lanzador(paso: str, entorno: dict, credenciales_json: str = ""):
        if resultado is not None:
            destino = Path(entorno[PREFIJO + "SALIDA"])
            cuerpo = dict(resultado)
            cuerpo.setdefault("paso", paso)
            (destino / "resultado.json").write_text(json.dumps(cuerpo), encoding="utf-8")
        return rc, salida_estandar, error

    return lanzador


def _resultado(filas: list, *, rc: int, pytest_rc: int, seleccionadas=None, **extra) -> dict:
    cuerpo = {
        "pruebas": filas,
        "seleccionadas": [f["prueba"] for f in filas] if seleccionadas is None else seleccionadas,
        "rc": rc, "pytest_rc": pytest_rc, "fugas_de_secretos": [], "completa": True,
    }
    cuerpo.update(extra)
    return cuerpo


def autoprueba() -> int:
    """Comprueba, con dobles, que el instrumento NO da verde donde no debe.

    Cada caso es un verde falso que la revisión del instrumento encontró o
    pidió cubrir. Si alguno deja de cumplirse, este proceso sale distinto de 0
    y el test de CI que lo invoca se pone rojo.
    """
    fallos: list[str] = []
    hechos = 0

    def comprobar(nombre: str, condicion: bool, detalle: str = "") -> None:
        nonlocal hechos
        hechos += 1
        print(f"  {'ok  ' if condicion else 'ROJO'} {nombre}" + (f" :: {detalle}" if detalle and not condicion else ""))
        if not condicion:
            fallos.append(nombre)

    with tempfile.TemporaryDirectory(prefix="rc-nav-autoprueba-") as tmp:
        raiz = Path(tmp)

        def paso_con(nombre: str, lanzador, *, sembrar=None, secretos=()) -> tuple[int, dict]:
            evidencia = raiz / nombre
            evidencia.mkdir()
            if sembrar:
                sembrar(evidencia)
            rc = ejecutar_paso("7.M1", evidencia, {}, lanzador=lanzador, secretos=secretos)
            return rc, json.loads((evidencia / "7.M1.resultado.json").read_text(encoding="utf-8"))

        verde = [_fila("a", "PASS"), _fila("b", "PASS")]

        # --- control positivo: lo que SÍ es un PASS -------------------------
        rc, r = paso_con("verde", _doble(0, _resultado(verde, rc=0, pytest_rc=0)))
        comprobar("control: todo seleccionado, ejecutado y en verde -> 0 PASS", rc == 0 and r["estado"] == "PASS")
        rc, r = paso_con("rojo", _doble(1, _resultado([_fila("a", "PASS"), _fila("b", "FAIL")], rc=1, pytest_rc=1)))
        comprobar("control: una prueba falla -> 1 FAIL, causa «producto»",
                  rc == 1 and r["estado"] == "FAIL" and r["causa"] == "producto", f"rc={rc} {r['causa']}")

        # --- B1: resultado rancio ---------------------------------------------
        def sembrar_rancio(evidencia: Path) -> None:
            vieja = evidencia / "bateria-7.M1-19990101T000000Z-1"
            vieja.mkdir()
            (vieja / "resultado.json").write_text(
                json.dumps(_resultado(verde, rc=0, pytest_rc=0, paso="7.M1")), encoding="utf-8")
            (evidencia / "bateria").mkdir()
            (evidencia / "bateria" / "resultado.json").write_text(
                json.dumps(_resultado(verde, rc=0, pytest_rc=0, paso="7.M1")), encoding="utf-8")
            (evidencia / "7.M1.resultado.json").write_text(
                json.dumps({"paso": "7.M1", "estado": "PASS", "rc": 0}), encoding="utf-8")

        rc, r = paso_con("rancio", _doble(4, None, error="ERROR: batería de navegador: falta la CA"),
                         sembrar=sembrar_rancio)
        comprobar("B1: resultado rancio en verde + pytest muere al configurarse (rc 4) -> 75 BLOCKED",
                  rc == 75 and r["estado"] == "BLOCKED", f"rc={rc} estado={r['estado']}")
        comprobar("B1: el motivo es el real (rc 4 y la línea de pytest), no «ninguna prueba cubre»",
                  "rc 4" in r["detalle"] and "falta la CA" in r["detalle"] and "ninguna prueba" not in r["detalle"],
                  r["detalle"])

        # --- pytest con rc 4 aunque HAYA resultado ------------------------------
        rc, r = paso_con("rc4", _doble(4, _resultado(verde, rc=0, pytest_rc=0)))
        comprobar("pytest rc 4 con un resultado en verde al lado -> 75 BLOCKED", rc == 75 and r["estado"] == "BLOCKED")
        for codigo in (2, 3, 5, -9, 137):
            rc, r = paso_con(f"rc{codigo}", _doble(codigo, _resultado(verde, rc=0, pytest_rc=0)))
            comprobar(f"pytest rc {codigo} -> 75 BLOCKED", rc == 75 and r["estado"] == "BLOCKED")

        # --- B2: ejecución parcial ----------------------------------------------
        seis = [f"tests/rc_navegador/test_doble.py::{n}" for n in "abcdef"]
        rc, r = paso_con("parcial", _doble(0, _resultado(verde, rc=0, pytest_rc=0, seleccionadas=seis)))
        comprobar("B2: 2 de 6 seleccionadas juzgadas, en verde y con rc 0 -> 75 BLOCKED",
                  rc == 75 and r["estado"] == "BLOCKED" and "parcial" in r["detalle"], r["detalle"])
        rc, r = paso_con("parcial3", _doble(3, _resultado(verde, rc=3, pytest_rc=3, seleccionadas=seis)))
        comprobar("B2: ejecución cortada por un error interno -> 75 BLOCKED", rc == 75 and r["estado"] == "BLOCKED")
        rc, r = paso_con("sin-seleccion", _doble(0, {"pruebas": verde, "rc": 0, "pytest_rc": 0, "paso": "7.M1"}))
        comprobar("resultado que no dice qué se seleccionó -> 75 BLOCKED", rc == 75 and r["estado"] == "BLOCKED")
        rc, r = paso_con("otro-paso", _doble(0, _resultado(verde, rc=0, pytest_rc=0, paso="6.M1")))
        comprobar("resultado de OTRO paso -> 75 BLOCKED", rc == 75 and r["estado"] == "BLOCKED")
        rc, r = paso_con("rc-incoherente", _doble(0, _resultado(verde, rc=75, pytest_rc=0)))
        comprobar("rc anotado distinto del obtenido -> 75 BLOCKED", rc == 75 and r["estado"] == "BLOCKED")
        rc, r = paso_con("nadie-cubre", _doble(75, _resultado([], rc=75, pytest_rc=0)))
        comprobar("ninguna prueba cubre el paso -> 75 BLOCKED", rc == 75 and "ninguna prueba" in r["detalle"])

        # --- lo no ejecutado no es verde ------------------------------------------
        mixta = [_fila("a", "PASS"), _fila("b", "BLOCKED", "BLOCKED[config]: la instalación no declara panel_b")]
        comprobar("una tanda con PASS y BLOCKED no puede salir con 0",
                  soporte.rc_de_la_tanda(["PASS", "BLOCKED"]) == RC_SIN_MEDIR
                  and soporte.rc_de_la_tanda(["PASS", "PENDING"]) == RC_SIN_MEDIR
                  and soporte.rc_de_la_tanda(["PASS", "PASS"]) == RC_PASS)
        rc, r = paso_con("mixta", _doble(75, _resultado(mixta, rc=75, pytest_rc=0)))
        comprobar("un paso con parte en verde y parte sin ejecutar -> 75 BLOCKED", rc == 75 and r["estado"] == "BLOCKED")
        rc, r = paso_con("mixta-rc0", _doble(0, _resultado(mixta, rc=0, pytest_rc=0)))
        comprobar("…y también si la batería dijera 0 -> 75 BLOCKED", rc == 75 and r["estado"] == "BLOCKED")

        # --- salto sin prefijo ---------------------------------------------------------
        comprobar("salto sin prefijo -> SALTO_NO_DECLARADO",
                  soporte.estado_de_salto("no me apetece") == "SALTO_NO_DECLARADO"
                  and soporte.estado_de_salto("") == "SALTO_NO_DECLARADO"
                  and soporte.estado_de_salto("BLOCKED[lo que sea]: texto") == "SALTO_NO_DECLARADO"
                  and soporte.estado_de_salto("BLOCKED[config]") == "SALTO_NO_DECLARADO")
        comprobar("los motivos declarados sí se reconocen",
                  soporte.estado_de_salto("PENDING[D1]: necesita Neo4j") == "PENDING"
                  and soporte.estado_de_salto("BLOCKED[estado]: caducado") == "BLOCKED"
                  and soporte.estado_de_salto("BLOCKED[infra]: el navegador no arranca") == "BLOCKED")
        comprobar("una tanda con un salto no declarado sale distinta de 0 y de 75",
                  soporte.rc_de_la_tanda(["PASS", "SALTO_NO_DECLARADO"]) == RC_SALTO_NO_DECLARADO
                  and soporte.rc_de_la_tanda(["PASS", "SIN_ESTADO"]) == RC_SALTO_NO_DECLARADO)
        sin_prefijo = [_fila("a", "PASS"), _fila("b", "SALTO_NO_DECLARADO", "no me apetece")]
        rc, r = paso_con("salto", _doble(76, _resultado(sin_prefijo, rc=76, pytest_rc=0)))
        comprobar("N1: un salto no declarado es fallo del INSTRUMENTO -> 75 BLOCKED, causa salto_no_declarado "
                  "(ni 0, ni 1, ni 76)",
                  rc == 75 and r["estado"] == "BLOCKED" and r["causa"] == "salto_no_declarado",
                  f"rc={rc} estado={r['estado']} causa={r['causa']}")
        con_fallo = [_fila("a", "FAIL", "aserto"), _fila("b", "SALTO_NO_DECLARADO", "no me apetece")]
        rc, r = paso_con("salto-y-fallo", _doble(76, _resultado(con_fallo, rc=76, pytest_rc=1)))
        comprobar("N1: un fallo del producto no se pierde por haber además un salto no declarado -> 1 FAIL",
                  rc == 1 and r["estado"] == "FAIL" and r["causa"] == "producto" and "sin motivo" in r["detalle"],
                  f"rc={rc} {r['detalle']}")

        # --- fugas y redacción -----------------------------------------------------------
        comprobar("una fuga pesa más que todo lo demás", soporte.rc_de_la_tanda(["PASS"], fugas=1) == RC_FUGA)
        rc, r = paso_con("fuga", _doble(77, _resultado(verde, rc=77, pytest_rc=0, fugas_de_secretos=["x"])))
        comprobar("N1: un paso cuya evidencia llevaba un secreto -> 75 BLOCKED, causa fuga_de_secreto (ni 0 ni 77)",
                  rc == 75 and r["estado"] == "BLOCKED" and r["causa"] == "fuga_de_secreto",
                  f"rc={rc} estado={r['estado']} causa={r['causa']}")
        rc, r = paso_con("incompleta", _doble(78, _resultado(verde, rc=78, pytest_rc=0)))
        comprobar("N1: la batería sale con 78 (tanda cortada) -> 75 BLOCKED, causa ejecucion_parcial",
                  rc == 75 and r["estado"] == "BLOCKED" and r["causa"] == "ejecucion_parcial",
                  f"rc={rc} causa={r['causa']}")
        secreto = "clave con/espacios&\"comillas\" ñ"
        rc, r = paso_con("salida", _doble(1, _resultado([_fila("a", "FAIL")], rc=1, pytest_rc=1),
                                          salida_estandar=f"E   assert '{secreto}' not in cuerpo\n"),
                         secretos=[secreto])
        texto = (raiz / "salida" / "7.M1.pytest.txt").read_text(encoding="utf-8")
        comprobar("la salida de pytest se guarda redactada", secreto not in texto and soporte.MARCA in texto)
        red = Redactor()
        red.registrar(secreto)
        carpeta = raiz / "formas"
        carpeta.mkdir()
        from urllib.parse import quote_plus
        (carpeta / "url.txt").write_text("password=" + quote_plus(secreto), encoding="utf-8")
        (carpeta / "json.json").write_text(json.dumps({"v": secreto}), encoding="utf-8")
        comprobar("el buscador de fugas ve las formas URL-codificada y JSON-escapada",
                  len(red.fugas(carpeta)) == 2, str(red.fugas(carpeta)))
        red.repasar(carpeta)
        comprobar("y el repaso final las retira", red.fugas(carpeta) == [])
        red.registrar_csrf_de('<input type="hidden" name="csrf_token" value="testigo-de-prueba-0123456789">')
        comprobar("un testigo CSRF leído de una página pasa a ser secreto conocido",
                  "testigo-de-prueba-0123456789" not in red.texto("csrf visto: testigo-de-prueba-0123456789"))
        comprobar("los datos se redactan antes de serializar",
                  secreto not in json.dumps(red.objeto({"a": [secreto, {"b": secreto}]}), ensure_ascii=False))

        # --- B3: estado entre tandas -------------------------------------------------------
        fichero = raiz / "flujo.json"
        mio = Estado(fichero, corrida="corrida-2", instalacion="inst-A", ttl_s=3600)

        def bloqueado(estado: Estado, *pasos: str) -> bool:
            try:
                estado.exigir(*pasos)
            except EstadoNoValido:
                return True
            return False

        comprobar("estado: sin fichero -> no válido", bloqueado(mio))
        Estado(fichero, corrida="corrida-1", instalacion="inst-A", ttl_s=3600).iniciar(job_id="viejo")
        Estado(fichero, corrida="corrida-1", instalacion="inst-A", ttl_s=3600).registrar("ingesta")
        comprobar("B3: estado de OTRA corrida, con sus pasos en verde -> no válido", bloqueado(mio, "ingesta"))
        comprobar("B3: estado de otra instalación -> no válido",
                  bloqueado(Estado(fichero, corrida="corrida-1", instalacion="inst-B", ttl_s=3600)))
        comprobar("B3: sin corrida declarada -> no válido",
                  bloqueado(Estado(fichero, corrida="", instalacion="inst-A", ttl_s=3600)))
        mio.iniciar()
        comprobar("B3: el primer paso crea el estado VACÍO: quien depende de él no pasa",
                  bloqueado(mio, "ingesta") and mio.leer()["datos"] == {})
        mio.registrar("ingesta", job_id="nuevo")
        comprobar("control: estado de esta corrida con el paso anotado -> válido",
                  not bloqueado(mio, "ingesta") and mio.leer()["datos"]["job_id"] == "nuevo")
        comprobar("B3: un paso posterior que no consta -> no válido", bloqueado(mio, "ingesta", "sellado"))
        caducado = mio.leer()
        caducado["caduca_en"] = time.time() - 1
        fichero.write_text(json.dumps(caducado), encoding="utf-8")
        comprobar("B3: estado caducado -> no válido", bloqueado(mio, "ingesta"))
        fichero.write_text(json.dumps({"job_id": "formato viejo", "sellado": True}), encoding="utf-8")
        comprobar("B3: fichero con el formato antiguo (sin corrida) -> no válido", bloqueado(mio))
        rancio = [_fila("flujo_7b", "BLOCKED", "BLOCKED[estado]: el estado guardado es de otra corrida")]
        rc, r = paso_con("estado-rancio", _doble(75, _resultado(rancio, rc=75, pytest_rc=0)))
        comprobar("B3: un paso bloqueado por estado rancio -> 75 BLOCKED", rc == 75 and r["estado"] == "BLOCKED")

        # --- N1: el contrato con el ejecutor es 0, 1 o 75, y nada más ---------------------------
        def revienta(paso: str) -> int:
            raise KeyError("un fallo de programación del propio guion")

        destino = raiz / "excepcion"
        rc = con_contrato("7.M1", revienta, evidencia=destino)
        r = json.loads((destino / "7.M1.resultado.json").read_text(encoding="utf-8"))
        comprobar("N1: una excepción del propio guion se envuelve -> 75 BLOCKED, causa error_del_instrumento "
                  "(no el 1 que daría la traza)",
                  rc == 75 and r["estado"] == "BLOCKED" and r["causa"] == "error_del_instrumento"
                  and "KeyError" in r["detalle"] and "fallo de programación" not in r["detalle"], f"rc={rc} {r}")
        fichero_en_medio = raiz / "no-es-directorio"
        fichero_en_medio.write_text("x", encoding="utf-8")
        rc = con_contrato("7.M1", revienta, evidencia=fichero_en_medio / "dentro")
        comprobar("N1: …y si ni siquiera se puede escribir el resultado, sigue saliendo 75", rc == 75, f"rc={rc}")
        comprobar("N1: un código interno (76, 77, 78, 2…) nunca llega a quien invoca",
                  all(con_contrato("7.M1", lambda paso, c=c: c, evidencia=destino) == 75
                      for c in (76, 77, 78, 2, -9, None))
                  and [con_contrato("7.M1", lambda paso, c=c: c, evidencia=destino) for c in (0, 1, 75)] == [0, 1, 75])
        vistos = set()
        for nombre in sorted(q.name for q in raiz.iterdir() if q.is_dir()):
            fichero_r = raiz / nombre / "7.M1.resultado.json"
            if fichero_r.is_file():
                vistos.add(json.loads(fichero_r.read_text(encoding="utf-8")).get("rc"))
        comprobar("N1: en TODOS los casos de esta autoprueba el rc escrito es 0, 1 o 75",
                  vistos == {0, 1, 75}, str(sorted(str(v) for v in vistos)))

        # --- N3: certificado que no verifica ---------------------------------------------------
        import ssl
        del_certificado = soporte.excepcion_de_tls(
            ssl.SSLCertVerificationError(1, "certificate verify failed: self-signed certificate"))
        de_la_red = soporte.excepcion_de_tls(ConnectionRefusedError(111, "Connection refused"))
        comprobar("N3: un certificado que no verifica es FAIL en la prueba que mide HTTPS con la CA",
                  isinstance(del_certificado, soporte.CertificadoNoVerifica)
                  and soporte.clasificar_excepcion(del_certificado, True)[0] == "FAIL")
        estado_c, motivo_c = soporte.clasificar_excepcion(del_certificado, False)
        comprobar("N3: …y BLOCKED[infra] en las demás",
                  estado_c == "BLOCKED" and soporte.estado_de_salto(motivo_c) == "BLOCKED"
                  and motivo_c.startswith("BLOCKED[infra]: "), motivo_c)
        comprobar("N3: sin conexión no hay certificado que juzgar: BLOCKED[infra] también en la prueba de HTTPS",
                  not isinstance(de_la_red, soporte.CertificadoNoVerifica)
                  and soporte.clasificar_excepcion(de_la_red, True)[0] == "BLOCKED"
                  and soporte.clasificar_excepcion(de_la_red, True)[1].startswith("BLOCKED[infra]: "))
        comprobar("N3: un aserto corriente no se reclasifica; la configuración inválida es BLOCKED[config]",
                  soporte.clasificar_excepcion(AssertionError("x"), True) is None
                  and soporte.clasificar_excepcion(None, True) is None
                  and soporte.clasificar_excepcion(soporte.ConfiguracionInvalida("falta x"), False)
                  == ("BLOCKED", "BLOCKED[config]: falta x"))

        # --- N4: HEAD de la batería sin lanzar ningún proceso -------------------------------------
        sha_a, sha_b = "a" * 40, "b" * 40

        def checkout(nombre: str, cabeza: str, sueltas=None, empaquetadas: str = "") -> Path:
            base = raiz / "checkouts" / nombre
            (base / ".git").mkdir(parents=True)
            (base / ".git" / "HEAD").write_text(cabeza + "\n", encoding="utf-8")
            for ref, valor in (sueltas or {}).items():
                (base / ".git" / ref).parent.mkdir(parents=True, exist_ok=True)
                (base / ".git" / ref).write_text(valor + "\n", encoding="utf-8")
            if empaquetadas:
                (base / ".git" / "packed-refs").write_text(empaquetadas, encoding="utf-8")
            return base

        separado = checkout("separado", sha_a)
        en_rama = checkout("rama", "ref: refs/heads/x/y", {"refs/heads/x/y": sha_b})
        empaquetado = checkout("empaquetado", "ref: refs/heads/main",
                               empaquetadas=f"# pack-refs with: peeled fully-peeled sorted\n{sha_a} refs/heads/main\n")
        roto = checkout("roto", "ref: refs/heads/no-existe")
        arbol = raiz / "checkouts" / "arbol-de-trabajo"
        arbol.mkdir()
        propio = en_rama / ".git" / "worktrees" / "w"
        propio.mkdir(parents=True)
        (propio / "HEAD").write_text("ref: refs/heads/x/y\n", encoding="utf-8")
        (propio / "commondir").write_text("../..\n", encoding="utf-8")
        (arbol / ".git").write_text(f"gitdir: {propio}\n", encoding="utf-8")
        sin_git = raiz / "checkouts" / "sin-git"
        sin_git.mkdir()
        comprobar("N4: el HEAD se lee del .git sin lanzar ningún proceso (separado, rama, refs empaquetadas, "
                  "árbol de trabajo)",
                  soporte.head_de_la_bateria({}, separado)[0] == sha_a
                  and soporte.head_de_la_bateria({}, en_rama)[0] == sha_b
                  and soporte.head_de_la_bateria({}, empaquetado)[0] == sha_a
                  and soporte.head_de_la_bateria({}, arbol)[0] == sha_b,
                  str([soporte.head_de_la_bateria({}, c) for c in (separado, en_rama, empaquetado, arbol)]))
        comprobar("N4: si no se puede establecer, no se inventa: cadena vacía y su causa",
                  soporte.head_de_la_bateria({}, sin_git)[0] == "" and soporte.head_de_la_bateria({}, roto)[0] == ""
                  and soporte.head_de_la_bateria({}, sin_git)[1] != "")
        comprobar("N4: RC_NAV_SHA se contrasta con lo leído: si no coincide, no hay HEAD",
                  soporte.head_de_la_bateria({"RC_NAV_SHA": sha_a}, separado)[0] == sha_a
                  and soporte.head_de_la_bateria({"RC_NAV_SHA": sha_b}, separado)[0] == ""
                  and soporte.head_de_la_bateria({"RC_NAV_SHA": "abc123"}, separado)[0] == ""
                  and soporte.head_de_la_bateria({"RC_NAV_SHA": sha_b}, sin_git)[0] == sha_b)

        def paso_con_head(nombre: str, lanzador, head: str) -> tuple[int, dict]:
            evidencia = raiz / nombre
            evidencia.mkdir()
            rc = ejecutar_paso("7.M1", evidencia, {}, lanzador=lanzador, head=head)
            return rc, json.loads((evidencia / "7.M1.resultado.json").read_text(encoding="utf-8"))

        rc, r = paso_con_head("head-desconocido",
                              _doble(0, _resultado(verde, rc=0, pytest_rc=0, bateria_head="desconocido")), sha_a)
        comprobar("N4: un resultado en verde con HEAD «desconocido» -> 75 BLOCKED, causa head_no_coincide",
                  rc == 75 and r["estado"] == "BLOCKED" and r["causa"] == "head_no_coincide", f"rc={rc} {r['causa']}")
        rc, r = paso_con_head("head-ajeno", _doble(0, _resultado(verde, rc=0, pytest_rc=0, bateria_head=sha_b)), sha_a)
        comprobar("N4: un resultado en verde de OTRO HEAD -> 75 BLOCKED", rc == 75 and r["causa"] == "head_no_coincide")
        rc, r = paso_con_head("head-propio", _doble(0, _resultado(verde, rc=0, pytest_rc=0, bateria_head=sha_a)), sha_a)
        comprobar("N4 (control): el resultado del HEAD establecido -> 0 PASS, y el HEAD queda en el resultado",
                  rc == 0 and r["estado"] == "PASS" and r["bateria_head"] == sha_a
                  and r["bateria_head_establecido"] == sha_a, f"rc={rc} {r.get('bateria_head')}")

        # --- identificador de paso -----------------------------------------------------------
        comprobar("el identificador de paso se sanea",
                  RE_PASO.fullmatch("8.M6a") is not None and RE_PASO.fullmatch("../../etc/x") is None
                  and RE_PASO.fullmatch("") is None and RE_PASO.fullmatch("a b") is None)

    print(f"AUTOPRUEBA rc_paso: {hechos - len(fallos)}/{hechos} comprobaciones en verde")
    if fallos:
        print("AUTOPRUEBA FALLIDA: " + "; ".join(fallos))
        return 1
    return 0


def main() -> int:
    analizador = argparse.ArgumentParser(description="un paso NAVEGADOR del contrato de la RC-E2E")
    grupo = analizador.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--paso")
    grupo.add_argument("--autoprueba", action="store_true",
                       help="comprueba el propio instrumento con dobles locales; no toca ninguna instalación")
    try:
        argumentos = analizador.parse_args()
    except SystemExit as exc:
        if exc.code in (0, None):      # --help
            raise
        return RC_BLOQUEADO            # argumentos mal dados: no se midió nada
    if argumentos.autoprueba:
        return autoprueba()
    return con_contrato(argumentos.paso, principal)


if __name__ == "__main__":
    raise SystemExit(main())
