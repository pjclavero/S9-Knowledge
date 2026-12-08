# -*- coding: utf-8 -*-
"""Sesión abierta a través de un reinicio, y configuración inicial por pantalla.

Contrato RC-3: 7.M3 (sesión abierta en pantalla y ``restart`` del visor),
14.M2a (navegador tras reiniciar la máquina), 1.M1 (pantalla ``/setup/admin``
sin aviso de certificado) y 7.B1 (primer administrador creado en el navegador).

Ninguna necesita Neo4j, pero todas necesitan algo que esta batería NO hace:

* 7.M3 / 14.M2a: alguien reinicia el visor o la máquina ENTRE dos tandas.
  ``S9K_RC_NAV_FASE_PERSISTENCIA=sembrar`` deja una sesión abierta y guarda su
  cookie (0600, fuera del repo); tras el reinicio, ``=comprobar`` la carga en
  un contexto nuevo. Criterio del contrato (el de 7.23j): o la sesión sigue
  válida, o pide entrar y la entrada funciona; nunca un 5xx ni un bucle. Las
  dos ramas son las que el contrato admite, y la evidencia dice cuál ocurrió.
  Lo que la prueba NO puede ver es el reinicio: lo DECLARA quien lo hizo, con
  ``S9K_RC_NAV_REINICIO_UTC`` (``AAAA-MM-DDTHH:MM:SSZ``), y tiene que caer entre
  la siembra y la comprobación; sin esa declaración la fase queda BLOCKED. La
  siembra está ligada a la corrida, a la instalación y a un plazo, y usa una
  cuenta propia (``persistencia``) que ninguna otra prueba toca.
* 1.M1 / 7.B1: la instalación tiene que estar SIN primer administrador
  (capacidad ``setup_abierto``). El alta crea el administrador con la cuenta
  ``admin`` del fichero de credenciales.

Fuera de su fase o sin su capacidad quedan BLOCKED, no verdes.
"""
from __future__ import annotations

import calendar
import json
import time

import pytest

from soporte import EstadoNoValido, cadena_de_redirecciones, iniciar_sesion, ir, ruta_de, texto_visible

pytestmark = [pytest.mark.sin_grafo]


def _fase(cfg, fase: str) -> None:
    if cfg.fase_persistencia != fase:
        pytest.skip(
            f"BLOCKED[fase]: la sesión a través de un reinicio se mide en dos tandas con el reinicio "
            f"en medio; ésta es «{fase}» y la tanda pidió «{cfg.fase_persistencia or 'ninguna'}»"
        )


@pytest.mark.cubre("extra.fase_persistencia")
def test_persistencia_1_dejar_una_sesion_abierta(contexto, cfg, evidencia, redactor, estado_de):
    _fase(cfg, "sembrar")
    estado = estado_de("persistencia")
    try:
        estado.iniciar()
    except EstadoNoValido as exc:
        pytest.skip(f"BLOCKED[corrida]: {exc}")
    ctx = contexto("persistencia")
    pagina = ctx.new_page()
    r = iniciar_sesion(pagina, cfg, cfg.cuenta("persistencia"))
    assert r.status == 302, f"PERSISTENCIA[sembrar]: la cuenta no entra (POST {r.status})"
    ir(pagina, cfg, "/account")
    evidencia.paso(pagina, "sesión abierta antes del reinicio")
    assert ruta_de(pagina) == "/account", "PERSISTENCIA[sembrar]: la sesión no abre /account"
    guardado = ctx.storage_state()
    redactor.registrar_cookies(guardado.get("cookies", []))
    estado.registrar("sembrar", estado=guardado, sembrado_en=time.time())


@pytest.mark.cubre("7.M3", "14.M2a", "REG-15")
def test_persistencia_2_la_sesion_tras_el_reinicio(contexto, cfg, evidencia, redactor, estado_de):
    _fase(cfg, "comprobar")
    estado = estado_de("persistencia")
    try:
        datos = estado.exigir("sembrar")["datos"]
    except EstadoNoValido as exc:
        pytest.skip(f"BLOCKED[estado]: no hay una sesión sembrada en esta corrida: {exc}")
    # El reinicio no se ve desde un navegador: lo declara quien lo hizo.
    try:
        reinicio = calendar.timegm(time.strptime(cfg.reinicio_utc, "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        pytest.skip(
            "BLOCKED[config]: declara en S9K_RC_NAV_REINICIO_UTC (AAAA-MM-DDTHH:MM:SSZ) cuándo se "
            "reinició el visor o la máquina; sin eso no consta que hubiera reinicio entre las dos tandas"
        )
    ahora = time.time()
    if not datos["sembrado_en"] < reinicio <= ahora:
        pytest.skip(
            "BLOCKED[medida]: el reinicio declarado no cae entre la siembra y esta comprobación: "
            "no se estaría midiendo una sesión a través de un reinicio"
        )
    redactor.registrar_cookies(datos["estado"].get("cookies", []))
    ctx = contexto("persistencia", estado=datos["estado"])
    pagina = ctx.new_page()
    respuesta = ir(pagina, cfg, "/account")
    cadena = cadena_de_redirecciones(respuesta)
    evidencia.paso(pagina, "primera pantalla tras el reinicio", estado=respuesta.status)
    sigue = ruta_de(pagina) == "/account"
    evidencia.dato("desenlace", {
        "segundos_desde_la_siembra": round(ahora - datos["sembrado_en"]),
        "segundos_desde_el_reinicio_declarado": round(ahora - reinicio),
        "cadena": cadena,
        "rama": "la sesión sigue válida" if sigue else "pide entrar",
    })
    assert all(codigo < 500 for codigo, _ in cadena), f"PERSISTENCIA: error del servidor tras el reinicio: {cadena}"
    assert len(cadena) <= 2, f"PERSISTENCIA: la primera pantalla encadena redirecciones (bucle): {cadena}"
    if not sigue:
        assert ruta_de(pagina) == "/login", (
            f"PERSISTENCIA: la sesión no vale y tampoco se pide entrar: se acabó en {ruta_de(pagina)}"
        )
        r = iniciar_sesion(pagina, cfg, cfg.cuenta("persistencia"))
        evidencia.paso(pagina, "vuelve a entrar tras el reinicio", estado=r.status)
        assert r.status == 302 and ruta_de(pagina) == "/", (
            f"PERSISTENCIA: tras el reinicio no se puede volver a entrar (POST {r.status}, {ruta_de(pagina)})"
        )
    # Con sesión (la de antes o la nueva), el producto se sirve.
    for destino in ("/", "/jobs"):
        r = ir(pagina, cfg, destino)
        assert r.status == 200 and ruta_de(pagina) == destino, (
            f"PERSISTENCIA: tras el reinicio {destino} respondió {r.status} ({ruta_de(pagina)})"
        )
    evidencia.paso(pagina, "navegando tras el reinicio")
    estado.borrar()


@pytest.mark.mide_tls
@pytest.mark.cubre("1.M1", "REG-15")
@pytest.mark.requiere("setup_abierto")
def test_la_configuracion_inicial_se_sirve_por_https_verificado(pagina_anonima, cfg, evidencia, tls):
    """«Sin aviso de certificado»: la cadena que sirve la instalación verifica
    contra la CA declarada (handshake estricto previo) y el navegador, que sólo
    acepta la clave de esa cadena, carga la pantalla sin error de TLS."""
    respuesta = ir(pagina_anonima, cfg, "/setup/admin")
    evidencia.paso(pagina_anonima, "configuración inicial", estado=respuesta.status)
    evidencia.dato("tls", {"protocolo": tls["protocolo"], "caduca": tls["caduca"]})
    assert respuesta.status == 200, f"SETUP: /setup/admin respondió {respuesta.status} con la instalación sin administrador"
    assert pagina_anonima.url.startswith("https://"), "SETUP: la pantalla no se sirvió por https"
    for campo in ("#username", "#password"):
        assert pagina_anonima.locator(campo).count() == 1, f"SETUP: falta el campo {campo}"
    # Y el formulario de entrada conduce aquí: no hay credencial que acertar.
    respuesta = ir(pagina_anonima, cfg, "/login")
    assert ruta_de(pagina_anonima) == "/setup/admin", (
        f"SETUP: sin administrador, /login llevó a {ruta_de(pagina_anonima)}"
    )


@pytest.mark.cubre("7.B1", "REG-15")
@pytest.mark.requiere("setup_abierto")
def test_el_primer_administrador_se_crea_en_el_navegador(contexto, cfg, evidencia):
    cuenta = cfg.cuenta("admin")
    ctx = contexto("alta-del-primer-administrador")
    pagina = ctx.new_page()
    ir(pagina, cfg, "/setup/admin")
    pagina.fill("#username", cuenta["username"])
    pagina.fill("#display_name", "Primer administrador (navegador)")
    pagina.fill("#password", cuenta["password"])
    evidencia.paso(pagina, "formulario de alta")
    with pagina.expect_navigation():
        pagina.click("form button[type=submit]")
    evidencia.paso(pagina, "tras el alta")
    assert ruta_de(pagina) == "/login" and "bootstrap_ok" in pagina.url, (
        f"ALTA: el alta no llevó al formulario de entrada con su acuse: {pagina.url} · {texto_visible(pagina)[:200]}"
    )
    assert pagina.locator("[role=status]").count() == 1, "ALTA: el formulario de entrada no acusa el alta"
    r = iniciar_sesion(pagina, cfg, cuenta)
    evidencia.paso(pagina, "el administrador entra", estado=r.status)
    assert r.status == 302 and ruta_de(pagina) == "/", f"ALTA: el administrador recién creado no entra (POST {r.status})"
    assert pagina.locator("header.topbar .role-badge").inner_text().strip() == "admin", "ALTA: la cuenta creada no es admin"
    # La configuración inicial queda cerrada (N9).
    respuesta = ir(pagina, cfg, "/setup/admin")
    assert respuesta.status == 404, f"ALTA: tras el alta /setup/admin respondió {respuesta.status}, se esperaba 404"


# ---------------------------------------------------------------------------
# 12.M5 / 12.08.6 — el alta por pantalla cuando la cookie no vuelve
# ---------------------------------------------------------------------------

@pytest.mark.cubre("12.M5", "12.08.6", "REG-15")
@pytest.mark.requiere("setup_roto")
def test_el_alta_por_pantalla_se_rechaza_una_y_otra_vez_si_la_cookie_no_vuelve(contexto, cfg, evidencia):
    """N5 (HTTP plano con ``Secure``) y N8 (proxy que descarta la cookie): el
    alta devuelve 403 siempre, la pantalla nunca llega al formulario de
    entrada y no se crea ningún administrador. La dirección por la que se
    sirve ese montaje temporal va en ``S9K_RC_NAV_URL_SETUP_ROTO``."""
    if not cfg.url_setup_roto:
        pytest.skip("BLOCKED[config]: declara S9K_RC_NAV_URL_SETUP_ROTO (dirección del montaje temporal)")
    cuenta = cfg.cuenta("admin")
    ctx = contexto("alta-rota")
    pagina = ctx.new_page()
    estados = []
    for intento in (1, 2, 3):
        pagina.goto(cfg.url_setup_roto + "/setup/admin", wait_until="domcontentloaded")
        pagina.fill("#username", cuenta["username"])
        pagina.fill("#password", cuenta["password"])
        with pagina.expect_navigation() as nav:
            pagina.click("form button[type=submit]")
        estados.append(nav.value.status if nav.value else None)
        evidencia.paso(pagina, f"alta intento {intento}", estado=estados[-1])
        assert ruta_de(pagina) != "/login", f"ALTA_ROTA: el intento {intento} llegó al formulario de entrada"
    evidencia.dato("estados", estados)
    assert estados == [403, 403, 403], f"ALTA_ROTA: se esperaba 403 repetido y se obtuvo {estados}"
    respuesta = pagina.goto(cfg.url_setup_roto + "/setup/admin", wait_until="domcontentloaded")
    assert respuesta.status == 200, (
        f"ALTA_ROTA: tras los rechazos la configuración inicial responde {respuesta.status}: se creó un administrador"
    )


# ---------------------------------------------------------------------------
# 2.M3 / 14.M2a — los mismos elementos que antes (upgrade, reinicio)
# ---------------------------------------------------------------------------

@pytest.mark.cubre("2.M3", "14.M2a", "REG-15")
@pytest.mark.requiere("elementos_esperados")
def test_las_pantallas_muestran_los_elementos_esperados(pagina_como, cfg, evidencia):
    """``S9K_RC_NAV_ELEMENTOS`` es un JSON ``{"/ruta": ["texto", ...]}`` con lo
    que se sembró antes del upgrade o del reinicio y debe seguir viéndose."""
    try:
        with open(cfg.elementos, encoding="utf-8") as f:
            esperados = json.load(f)
    except (OSError, ValueError) as exc:
        pytest.skip(f"BLOCKED[config]: S9K_RC_NAV_ELEMENTOS no es un JSON legible ({type(exc).__name__})")
    # Una lista vacía no mide nada: no puede salir en verde.
    if not isinstance(esperados, dict) or not esperados or not all(
            isinstance(textos, list) and textos and all(isinstance(t, str) and t.strip() for t in textos)
            for textos in esperados.values()):
        pytest.skip(
            "BLOCKED[config]: S9K_RC_NAV_ELEMENTOS tiene que ser {\"/ruta\": [\"texto\", …]} con al menos "
            "una ruta y al menos un texto no vacío por ruta"
        )
    pagina = pagina_como("admin")
    faltan = []
    for ruta, textos in esperados.items():
        respuesta = ir(pagina, cfg, ruta)
        evidencia.paso(pagina, f"elementos en {ruta}", estado=respuesta.status)
        if respuesta.status != 200 or ruta_de(pagina) == "/login":
            faltan.append(f"{ruta}: respondió {respuesta.status} ({ruta_de(pagina)})")
            continue
        cuerpo = texto_visible(pagina)
        faltan += [f"{ruta}: falta «{t}»" for t in textos if t not in cuerpo]
    evidencia.dato("faltan", faltan)
    assert not faltan, "ELEMENTOS: " + "; ".join(faltan)
