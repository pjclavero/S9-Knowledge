#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Enganche con el ejecutor de una RC-E2E: un paso del contrato por invocación.

    <python del venv de la batería> tests/rc_navegador/rc_paso.py --paso <id>
    <python> tests/rc_navegador/rc_paso.py --autoprueba        (sin instalación)

Ejecuta las pruebas cuyo marcador ``cubre(...)`` nombra ese paso (``7.M1``,
``8.M6a``, ``10.M2``…) y sale con:

    0    PASS     TODAS las pruebas seleccionadas se ejecutaron y pasaron
    75   BLOCKED  el paso no se midió entero: ninguna prueba lo cubre; alguna
                  quedó PENDING o BLOCKED; pytest no terminó su recorrido
                  (rc 2, 3, 4, 5 o señal); lo juzgado no coincide con lo
                  seleccionado; el resultado es de otro paso; falta parametrización
    otro FAIL     alguna prueba del paso falló, una prueba se saltó sin motivo
                  declarado, o la evidencia llevaba un secreto

Lo que impide un verde falso (cada punto tiene su caso en ``--autoprueba``):

* Cada invocación escribe en un directorio NUEVO (``bateria-<paso>-<marca>``):
  no puede leer el resultado de otra.
* El código de pytest tiene que ser el de la propia batería (0, 1, 75, 76, 77,
  78). Cualquier otro —incluido el 4 de una configuración inválida— es BLOCKED
  con su causa real, exista o no un ``resultado.json``.
* El resultado tiene que ser de ESTE paso, y las pruebas juzgadas tienen que
  ser exactamente las seleccionadas. Dos de seis en verde no son un PASS.
* PASS exige además que el código de la batería sea 0.

Qué recibe del ejecutor (entorno ``RC_NAV_*``; se invoca con ``env -i``):

    RC_NAV_BASE_URL, RC_NAV_CA_FILE     instalación y CA
    RC_NAV_EVIDENCIA                    directorio donde dejar la evidencia
    RC_NAV_CORRIDA                      identificador de la corrida (sin él, los
                                        pasos con estado quedan BLOCKED)
    RC_NAV_WORKSPACE, RC_NAV_WORKSPACE_AJENO, RC_NAV_SUJETO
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
pytest); si aparece un secreto conocido, el paso sale FAIL.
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

def juzgar(paso: str, pytest_rc: int, datos, ultima_linea: str = "") -> tuple[str, int, str]:
    """(estado, rc, detalle) de un paso a partir de lo que dejó la batería.

    ``datos`` es el ``resultado.json`` de ESTA invocación (o None si no lo hay).
    """
    if pytest_rc not in RC_DE_LA_BATERIA:
        causa = _SIGNIFICADO_DE_PYTEST.get(pytest_rc, "terminó por una señal o con un código no previsto")
        return ("BLOCKED", RC_BLOQUEADO,
                f"pytest no terminó su recorrido (rc {pytest_rc}: {causa}); no hay veredicto. "
                f"Última línea: {ultima_linea[:300]}")
    if not isinstance(datos, dict):
        return ("BLOCKED", RC_BLOQUEADO,
                f"la batería terminó con rc {pytest_rc} sin dejar resultado.json: no hay veredicto")
    if datos.get("paso") != paso:
        return ("BLOCKED", RC_BLOQUEADO,
                f"el resultado es del paso {datos.get('paso')!r}, no de {paso!r}: no se usa")
    if datos.get("pytest_rc") not in (0, 1) or datos.get("rc") != pytest_rc:
        return ("BLOCKED", RC_BLOQUEADO,
                f"el resultado no corresponde a esta ejecución (rc anotado {datos.get('rc')!r}, "
                f"rc obtenido {pytest_rc})")
    pruebas = datos.get("pruebas") if isinstance(datos.get("pruebas"), list) else []
    seleccionadas = datos.get("seleccionadas")
    if datos.get("fugas_de_secretos"):
        return ("FAIL", RC_FAIL, "la evidencia contenía un secreto conocido")
    if not isinstance(seleccionadas, list):
        return ("BLOCKED", RC_BLOQUEADO, "el resultado no dice qué pruebas se seleccionaron: no hay veredicto")
    if not seleccionadas:
        return ("BLOCKED", RC_BLOQUEADO, "ninguna prueba de la batería cubre este paso")
    juzgadas = sorted(p.get("prueba") for p in pruebas if p.get("estado"))
    if sorted(seleccionadas) != juzgadas:
        return ("BLOCKED", RC_BLOQUEADO,
                f"ejecución parcial: {len(seleccionadas)} pruebas seleccionadas y {len(juzgadas)} juzgadas")
    estados = [p["estado"] for p in pruebas]
    malas = [p["prueba"].split("::")[-1] for p in pruebas if p["estado"] not in ("PASS", "PENDING", "BLOCKED")]
    if malas:
        return ("FAIL", RC_FAIL if pytest_rc in (RC_PASS, RC_SIN_MEDIR) else pytest_rc,
                "fallan o se saltaron sin declarar: " + ", ".join(malas))
    if any(e != "PASS" for e in estados):
        motivos = sorted({str(p.get("motivo", ""))[:160] for p in pruebas if p["estado"] != "PASS"})
        return ("BLOCKED", RC_BLOQUEADO,
                f"{estados.count('PASS')} en verde y {len(estados) - estados.count('PASS')} sin ejecutar: "
                + " | ".join(motivos))
    if pytest_rc != RC_PASS:
        return ("BLOCKED", RC_BLOQUEADO,
                f"todas las pruebas figuran en verde pero la batería salió con rc {pytest_rc}: incoherente")
    return ("PASS", RC_PASS, f"{len(estados)} pruebas seleccionadas, ejecutadas y en verde")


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


def _resultado_del_paso(evidencia: Path, paso: str, estado: str, detalle: str, rc: int, extra=None) -> int:
    evidencia.mkdir(parents=True, exist_ok=True)
    cuerpo = {
        "paso": paso,
        "estado": estado,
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
    print(f"NAVEGADOR paso={paso} estado={estado} rc={rc} :: {detalle}")
    return rc


def ejecutar_paso(paso: str, evidencia: Path, entorno: dict, *, lanzador=lanzar_pytest,
                  credenciales_json: str = "", secretos=()) -> int:
    """Un paso, de principio a fin. ``lanzador`` se sustituye en la autoprueba."""
    marca = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + f"-{os.getpid()}"
    salida = evidencia / f"bateria-{paso}-{marca}"
    evidencia.mkdir(parents=True, exist_ok=True)
    try:
        salida.mkdir(mode=0o700)          # NUEVO: si existiera, no se reutiliza
    except FileExistsError:
        return _resultado_del_paso(evidencia, paso, "BLOCKED",
                                   "el directorio de esta invocación ya existía: no se reutiliza", RC_BLOQUEADO)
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
    estado, rc, detalle = juzgar(paso, pytest_rc, datos, ultima)

    pruebas = []
    if isinstance(datos, dict) and isinstance(datos.get("pruebas"), list):
        pruebas = [{"prueba": p.get("prueba"), "estado": p.get("estado"), "motivo": p.get("motivo")}
                   for p in datos["pruebas"]]
        lineas, ultima_captura = [], None
        for p in datos["pruebas"]:
            lineas.append(f"== {p.get('prueba')} :: {p.get('estado')} {p.get('motivo')}")
            directorio = Path(p["evidencia"]) if p.get("evidencia") else None
            if directorio and (directorio / "pasos.json").is_file():
                for registro in json.loads((directorio / "pasos.json").read_text(encoding="utf-8")):
                    if "paso" in registro:
                        lineas.append(f"   {registro['n']:02d} {registro['paso']} · {registro.get('url', '')} · "
                                      f"HTTP {registro.get('estado_http')} · {registro.get('titulo', '')}")
                        if registro.get("captura"):
                            ultima_captura = directorio / registro["captura"]
                    else:
                        lineas.append(f"   {registro['n']:02d} DATO {registro['dato']}: "
                                      f"{json.dumps(registro['valor'], ensure_ascii=False)[:600]}")
        (evidencia / f"{paso}.txt").write_text(redactor.texto("\n".join(lineas)) + "\n", encoding="utf-8")
        if ultima_captura and ultima_captura.is_file():
            shutil.copyfile(ultima_captura, evidencia / f"{paso}.png")

    # Lo que escribió ESTE guion también pasa por el buscador de fugas.
    if redactor.fugas(evidencia):
        estado, rc, detalle = "FAIL", RC_FAIL, "la evidencia del paso contenía un secreto conocido"
    extra = {
        "pytest_rc": pytest_rc,
        "directorio_de_la_bateria": salida.name,
        "pruebas": pruebas,
    }
    if isinstance(datos, dict):
        for clave in ("generado_utc", "corrida", "bateria_head", "versiones", "seleccionadas", "completa"):
            extra[clave] = datos.get(clave)
    return _resultado_del_paso(evidencia, paso, estado, detalle, rc, extra)


def principal(paso: str) -> int:
    evidencia = Path(os.environ.get("RC_NAV_EVIDENCIA") or tempfile.mkdtemp(prefix="rc-nav-"))
    if not RE_PASO.fullmatch(paso):
        print("NAVEGADOR paso inválido: sólo letras, cifras, punto, guion y subrayado (máx. 40)")
        return _resultado_del_paso(evidencia, "paso-invalido", "BLOCKED",
                                   "el identificador de paso recibido no es válido", RC_BLOQUEADO)

    entorno = dict(os.environ)
    entorno.update(_entorno_local())
    for origen, destino in (("RC_NAV_BASE_URL", "BASE_URL"), ("RC_NAV_CA_FILE", "CA_FILE"),
                            ("RC_NAV_WORKSPACE", "WORKSPACE"), ("RC_NAV_WORKSPACE_AJENO", "OTRO_WORKSPACE"),
                            ("RC_NAV_CORRIDA", "CORRIDA")):
        if os.environ.get(origen):
            entorno[PREFIJO + destino] = os.environ[origen]

    ruta_cred = entorno.get(PREFIJO + "CREDENCIALES", "")
    if not ruta_cred:
        return _resultado_del_paso(
            evidencia, paso, "BLOCKED",
            "falta S9K_RC_NAV_CREDENCIALES (en el entorno o en tests/rc_navegador/.entorno-local)", RC_BLOQUEADO)
    try:
        cuentas = soporte.leer_credenciales(Path(ruta_cred))
    except soporte.ConfiguracionInvalida as exc:
        return _resultado_del_paso(evidencia, paso, "BLOCKED", f"credenciales de la batería: {exc}", RC_BLOQUEADO)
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
                f"RC_NAV_CRED_FILE no se puede leer como JSON ({type(exc).__name__})", RC_BLOQUEADO)
        if not usuario or not clave:
            return _resultado_del_paso(evidencia, paso, "BLOCKED",
                                       "RC_NAV_CRED_FILE no trae usuario y contraseña reconocibles", RC_BLOQUEADO)
        cuentas = dict(cuentas)
        cuentas["admin"] = {"username": usuario, "password": clave, "role": "admin"}
        secretos.append(clave)
        credenciales_json = json.dumps({"cuentas": cuentas})

    return ejecutar_paso(paso, evidencia, entorno, credenciales_json=credenciales_json, secretos=secretos)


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
        comprobar("control: una prueba falla -> FAIL", rc == 1 and r["estado"] == "FAIL")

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
        comprobar("un paso con un salto no declarado -> FAIL (ni 0 ni 75)",
                  rc not in (0, 75) and r["estado"] == "FAIL", f"rc={rc}")

        # --- fugas y redacción -----------------------------------------------------------
        comprobar("una fuga pesa más que todo lo demás", soporte.rc_de_la_tanda(["PASS"], fugas=1) == RC_FUGA)
        rc, r = paso_con("fuga", _doble(77, _resultado(verde, rc=77, pytest_rc=0, fugas_de_secretos=["x"])))
        comprobar("un paso cuya evidencia llevaba un secreto -> FAIL", rc not in (0, 75) and r["estado"] == "FAIL")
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
    argumentos = analizador.parse_args()
    if argumentos.autoprueba:
        return autoprueba()
    return principal(argumentos.paso)


if __name__ == "__main__":
    raise SystemExit(main())
