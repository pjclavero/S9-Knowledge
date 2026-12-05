# -*- coding: utf-8 -*-
"""Caducidad de la sesión por inactividad, con el reloj REAL del servidor.

Contrato: E7 (7.M4, «inactividad = NO MEDIDO salvo espera») y la regresión 15.

Qué dice el producto
--------------------
``S9K_SESSION_IDLE_MINUTES`` (entero, en minutos; 60 por defecto; 0 lo
desactiva) fija la inactividad máxima. Es configurable por entorno y se lee al
arrancar el visor. El valor mínimo útil es 1 minuto. Además existe una
caducidad absoluta, ``S9K_SESSION_TTL_HOURS`` (12 por defecto).

Cómo se mide aquí
-----------------
No se toca el reloj del servidor ni la base de sesiones. Se espera de verdad.
Como la espera es larga (el valor de la instalación, que se declara en
``S9K_RC_NAV_IDLE_MINUTOS``), la prueba va en TRES TANDAS CORTAS y entre ellas
no queda ningún navegador abierto:

  sembrar    dos cuentas entran; se guardan sus cookies en un fichero 0600
             fuera del repositorio.
  tocar      hacia la mitad de la espera, SÓLO la cuenta de control navega.
  comprobar  pasado el plazo desde la siembra: la cuenta que se dejó quieta
             ya no tiene sesión; la de control —sembrada a la vez, pero con
             actividad a media espera— sigue dentro.

El control es lo que separa «caducó por inactividad» de «caducó porque pasó
ese tiempo» o «se cayó por otra causa». Las cookies guardadas se cargan en un
contexto nuevo del navegador: equivale a un navegador que se dejó abierto.

El estado entre tandas está ligado a la corrida (``S9K_RC_NAV_CORRIDA``), a la
instalación y a un plazo (el doble de la espera): una siembra de otra corrida,
de otra instalación o caducada deja las fases siguientes BLOCKED. Sin siembra,
sin la espera cumplida o con la medida invalidada, la fase queda BLOCKED —no se
pudo medir—, no FAIL del producto.

Los pasos del contrato (7.30–7.34) los cubre la TERCERA tanda, que es la que
juzga; las dos primeras son su preparación. Cada tanda se pide con
``S9K_RC_NAV_FASE_INACTIVIDAD``. En una tanda normal
(sin fase) estas pruebas quedan BLOCKED con su motivo: no se dan por verdes.
"""
from __future__ import annotations

import time

import pytest

from soporte import EstadoNoValido, fetch_en_pagina, iniciar_sesion, ir, ruta_de

pytestmark = [pytest.mark.sin_grafo]

COOKIE_SESION = "s9k_session"


def _fase(cfg, fase: str) -> None:
    if cfg.fase_inactividad != fase:
        pytest.skip(
            f"BLOCKED[fase]: la caducidad por inactividad se mide en tandas separadas; ésta es la "
            f"fase «{fase}» y la tanda pidió «{cfg.fase_inactividad or 'ninguna'}»"
        )
    if not cfg.idle_minutos or cfg.idle_minutos < 1:
        pytest.skip(
            "BLOCKED[config]: declara en S9K_RC_NAV_IDLE_MINUTOS el valor de S9K_SESSION_IDLE_MINUTES "
            "de la instalación (entero >= 1)"
        )


def _estado(cfg, estado_de):
    return estado_de("inactividad", ttl_s=cfg.idle_minutos * 60 * 2)


def _sembrado(estado, fase: str, *pasos: str) -> dict:
    try:
        return estado.exigir(*pasos)["datos"]
    except EstadoNoValido as exc:
        pytest.skip(f"BLOCKED[estado]: la fase «{fase}» no puede ejecutarse: {exc}")


@pytest.mark.cubre("extra.fase_inactividad")
def test_inactividad_1_sembrar(contexto, cfg, evidencia, redactor, estado_de):
    _fase(cfg, "sembrar")
    estado = _estado(cfg, estado_de)
    try:
        estado.iniciar(idle_minutos=cfg.idle_minutos)
    except EstadoNoValido as exc:
        pytest.skip(f"BLOCKED[corrida]: {exc}")
    datos = {}
    for clave in ("inact_a", "inact_b"):
        ctx = contexto(clave)
        pagina = ctx.new_page()
        r = iniciar_sesion(pagina, cfg, cfg.cuenta(clave))
        assert r.status == 302, f"INACTIVIDAD[sembrar]: la cuenta {clave} no entra (POST {r.status})"
        ir(pagina, cfg, "/account")
        assert ruta_de(pagina) == "/account", f"INACTIVIDAD[sembrar]: {clave} no ve su cuenta"
        evidencia.paso(pagina, f"sembrada {clave}")
        guardado = ctx.storage_state()
        redactor.registrar_cookies(guardado.get("cookies", []))
        datos[clave] = {"estado": guardado, "ultima_actividad": time.time()}
    ahora = time.time()
    estado.registrar("sembrar", sembrado_en=ahora, **datos)
    evidencia.dato("siembra", {"sembrado_utc": time.strftime("%H:%M:%SZ", time.gmtime(ahora)),
                               "idle_minutos": cfg.idle_minutos})


@pytest.mark.cubre("extra.fase_inactividad")
def test_inactividad_2_tocar_el_control(contexto, cfg, evidencia, redactor, estado_de):
    _fase(cfg, "tocar")
    estado = _estado(cfg, estado_de)
    datos = _sembrado(estado, "tocar", "sembrar")
    for clave in ("inact_a", "inact_b"):
        redactor.registrar_cookies(datos[clave]["estado"].get("cookies", []))
    plazo = datos["idle_minutos"] * 60
    transcurrido = time.time() - datos["sembrado_en"]
    evidencia.dato("segundos desde la siembra", round(transcurrido))
    if not 0.25 * plazo <= transcurrido <= 0.85 * plazo:
        pytest.skip(
            f"BLOCKED[medida]: han pasado {transcurrido:.0f} s desde la siembra; el control se toca "
            f"entre el 25 % y el 85 % del plazo ({plazo} s) para que la medida discrimine"
        )
    ctx = contexto("inact_b", estado=datos["inact_b"]["estado"])
    pagina = ctx.new_page()
    respuesta = ir(pagina, cfg, "/account")
    evidencia.paso(pagina, "control con actividad a media espera", estado=respuesta.status)
    if ruta_de(pagina) != "/account":
        pytest.skip(
            "BLOCKED[medida]: la sesión de control ya no vale a media espera (¿otra entrada con esa "
            "cuenta, un reinicio?): la medida no es válida y hay que volver a sembrar"
        )
    estado.registrar("tocar", inact_b={"estado": ctx.storage_state(), "ultima_actividad": time.time()})


@pytest.mark.cubre("7.30", "7.31", "7.32", "7.34", "REG-15")
def test_inactividad_3_la_sesion_quieta_caduca_y_la_activa_no(contexto, cfg, evidencia, redactor, estado_de):
    _fase(cfg, "comprobar")
    estado = _estado(cfg, estado_de)
    datos = _sembrado(estado, "comprobar", "sembrar", "tocar")
    for clave in ("inact_a", "inact_b"):
        redactor.registrar_cookies(datos[clave]["estado"].get("cookies", []))
    plazo = datos["idle_minutos"] * 60
    ahora = time.time()
    quieta = ahora - datos["inact_a"]["ultima_actividad"]
    control_desde_siembra = ahora - datos["sembrado_en"]
    control_desde_toque = ahora - datos["inact_b"]["ultima_actividad"]
    evidencia.dato("tiempos", {
        "plazo_s": plazo,
        "quieta_s": round(quieta),
        "control_desde_la_siembra_s": round(control_desde_siembra),
        "control_desde_su_ultima_actividad_s": round(control_desde_toque),
    })
    if quieta < plazo + 30 or control_desde_siembra < plazo + 30:
        pytest.skip(
            f"BLOCKED[medida]: la sesión quieta lleva {quieta:.0f} s; hay que esperar a que pase "
            f"el plazo ({plazo} s) con margen antes de comprobar"
        )
    if control_desde_toque >= plazo - 60:
        pytest.skip(
            f"BLOCKED[medida]: el control lleva {control_desde_toque:.0f} s sin actividad: también "
            "habría caducado y ya no discrimina; hay que volver a sembrar"
        )

    # El control primero: si él tampoco entra, lo que se ve no es inactividad.
    ctx_b = contexto("inact_b", estado=datos["inact_b"]["estado"])
    pb = ctx_b.new_page()
    respuesta = ir(pb, cfg, "/account")
    evidencia.paso(pb, "control: sigue dentro", estado=respuesta.status)
    if ruta_de(pb) != "/account":
        pytest.skip(
            "BLOCKED[medida]: la sesión de CONTROL (con actividad a media espera) tampoco vale: "
            "lo que se ve no se puede atribuir a la inactividad (reinicio, revocación, caducidad "
            "absoluta); hay que volver a sembrar"
        )

    ctx_a = contexto("inact_a", estado=datos["inact_a"]["estado"])
    assert any(c["name"] == COOKIE_SESION for c in ctx_a.cookies()), (
        "INACTIVIDAD[comprobar]: el navegador ya no tiene la cookie: no se estaría midiendo al servidor"
    )
    pa = ctx_a.new_page()
    respuesta = ir(pa, cfg, "/account")
    evidencia.paso(pa, "quieta: enviada al login", estado=respuesta.status)
    # 7.34: lleva al login y no se ve contenido protegido.
    assert ruta_de(pa) == "/login" and pa.locator("#login-form").count() == 1, (
        f"INACTIVIDAD[comprobar]: tras {quieta:.0f} s sin actividad (plazo {plazo} s) la sesión sigue "
        f"abriendo {ruta_de(pa)}"
    )
    assert pa.locator("header.topbar .role-badge").count() == 0, (
        "INACTIVIDAD[comprobar]: la pantalla tras caducar enseña la barra de una sesión"
    )
    r = fetch_en_pagina(pa, "GET", "/api/status")
    evidencia.dato("api con la sesión caducada", {"estado": r["estado"]})
    assert r["estado"] == 401, f"INACTIVIDAD[comprobar]: la API respondió {r['estado']} con la sesión caducada"

    # Y la cuenta puede volver a entrar: caducó la sesión, no la cuenta.
    r = iniciar_sesion(pa, cfg, cfg.cuenta("inact_a"))
    evidencia.paso(pa, "vuelve a entrar", estado=r.status)
    assert r.status == 302 and ruta_de(pa) == "/", "INACTIVIDAD[comprobar]: tras caducar no se puede volver a entrar"
    estado.borrar()
