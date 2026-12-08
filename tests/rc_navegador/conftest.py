# -*- coding: utf-8 -*-
"""Fixtures y reglas de la batería de navegador contra una instalación real.

Reglas que este fichero IMPONE (no son convenciones):

1. Toda prueba declara si necesita Neo4j: exactamente uno de los marcadores
   ``sin_grafo`` / ``necesita_grafo``. Y declara qué cubre del contrato con
   ``cubre(...)``. Sin eso la colección falla.
2. Una prueba cuya capacidad no está declarada en ``S9K_RC_NAV_CAPACIDADES``
   NO se ejecuta y NO cuenta como verde: queda ``PENDING`` (falta el grafo) o
   ``BLOCKED`` (falta configuración, estado, corrida, medida o
   infraestructura), con su motivo, en ``resultado.json``.
3. **El código de salida dice si se midió todo.** 0 sólo si todo lo
   seleccionado se ejecutó y pasó; 1 si algo falló; 75 si nada falló pero algo
   quedó sin ejecutar; 76 si una prueba se saltó sin motivo declarado; 77 si la
   evidencia llevaba un secreto; 78 si lo juzgado no coincide con lo
   seleccionado. Un 0 de pytest no basta: aquí se sobrescribe.
4. Un fallo de infraestructura (el navegador no arranca, la instalación no
   responde, la cadena TLS no verifica) es ``BLOCKED[infra]``, no un fallo del
   producto.
5. Nada de lo que se guarda lleva cookies ni contraseñas. Al terminar se
   recorre TODA la salida buscando los secretos conocidos, en todas sus formas.
6. La cadena TLS se verifica de verdad con la CA declarada antes de abrir el
   navegador, y a Chromium se le da la huella de la clave de esa cadena.

SOBRE EL MARCADO EN EJECUCIÓN. Este ``conftest`` marca con ``skip``, durante la
colección, las pruebas cuya capacidad no declara la instalación. El gate de
inventario de suites (control A6) prohíbe eso en todo el repositorio; este
fichero tiene una EXCEPCIÓN NOMINAL declarada en
``.github/scripts/check_suite_inventory.py``, válida sólo mientras este
directorio no lo recorra ningún job de CI ni esté en ``testpaths``. La
condición está escrita en cada test (``necesita_grafo``, ``requiere(...)``) y
lo no ejecutado nunca da código 0 (regla 3).
"""
from __future__ import annotations

import importlib.metadata
import json
import os
import platform
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, Iterator, Optional

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import soporte  # noqa: E402
from soporte import (  # noqa: E402
    CAPACIDADES,
    Config,
    ConfiguracionInvalida,
    Estado,
    Evidencia,
    InfraestructuraNoDisponible,
    Redactor,
    cargar_config,
    iniciar_sesion,
    ir,
    verificar_tls,
)

from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright  # noqa: E402

VENTANA = {"width": 1280, "height": 900}

#: La traza de Playwright se guarda redactada. Quien prefiera no guardar
#: ninguna (el ejecutor de la RC lo pide así) la apaga con esta variable.
_CON_TRAZA = os.environ.get(soporte.PREFIJO + "SIN_TRAZA", "").strip() not in ("1", "true")

_CLAVE_CONFIG = pytest.StashKey[Config]()
_CLAVE_RESULTADOS = pytest.StashKey[dict]()
_CLAVE_REDACTOR = pytest.StashKey[Redactor]()
_CLAVE_SELECCION = pytest.StashKey[list]()


# ---------------------------------------------------------------------------
# Arranque: configuración o nada
# ---------------------------------------------------------------------------

def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--paso", action="store", default="",
        help="ejecuta sólo las pruebas que cubren ese paso del contrato (marcador cubre)",
    )


def _retirar_resultado_previo() -> None:
    """Lo primero de todo, antes de validar nada: un ``resultado.json`` de una
    tanda anterior no puede sobrevivir a una tanda que muere al configurarse."""
    salida = os.environ.get(soporte.PREFIJO + "SALIDA", "").strip()
    if not salida:
        return
    for nombre in ("resultado.json", "resultado.md"):
        try:
            (Path(salida) / nombre).unlink()
        except OSError:
            pass


def pytest_configure(config: pytest.Config) -> None:
    _retirar_resultado_previo()
    try:
        cfg = cargar_config()
    except ConfiguracionInvalida as exc:
        raise pytest.UsageError(f"batería de navegador: {exc}") from None
    cfg.salida.mkdir(parents=True, exist_ok=True)
    os.chmod(cfg.salida, 0o700)
    redactor = Redactor()
    for cuenta in cfg.credenciales.values():
        redactor.registrar(cuenta["password"])
    config.stash[_CLAVE_CONFIG] = cfg
    config.stash[_CLAVE_REDACTOR] = redactor
    config.stash[_CLAVE_RESULTADOS] = {}


def _marcas(item: pytest.Item, nombre: str) -> list[str]:
    valores: list[str] = []
    for marca in item.iter_markers(name=nombre):
        valores.extend(str(a) for a in marca.args)
    return list(dict.fromkeys(valores))


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    cfg = config.stash[_CLAVE_CONFIG]
    errores = []
    paso = config.getoption("--paso")
    if paso:
        elegidas = [i for i in items if paso in _marcas(i, "cubre")]
        config.hook.pytest_deselected(items=[i for i in items if i not in elegidas])
        items[:] = elegidas
    config.stash[_CLAVE_SELECCION] = [item.nodeid for item in items]
    for item in items:
        sin = item.get_closest_marker("sin_grafo") is not None
        con = item.get_closest_marker("necesita_grafo") is not None
        if sin == con:
            errores.append(f"{item.nodeid}: declara exactamente uno de sin_grafo / necesita_grafo")
        if not _marcas(item, "cubre"):
            errores.append(f"{item.nodeid}: falta el marcador cubre(...)")
        requeridas = _marcas(item, "requiere")
        desconocidas = [c for c in requeridas if c not in CAPACIDADES]
        if desconocidas:
            errores.append(f"{item.nodeid}: requiere capacidades desconocidas {desconocidas}")
            continue
        # Se dicen TODAS las carencias, no sólo la primera: que falte el grafo
        # no puede tapar que además falte configuración.
        faltan = [c for c in requeridas if c not in cfg.capacidades]
        detalle = "; ".join(f"{c} = {CAPACIDADES[c]}" for c in faltan)
        motivo = ""
        if con and "grafo" not in cfg.capacidades:
            motivo = "PENDING[D1]: necesita Neo4j y la instalación no declara la capacidad «grafo»"
            if faltan:
                motivo += f"; además la instalación no declara {detalle}"
        elif faltan:
            motivo = f"BLOCKED[config]: la instalación no declara {detalle}"
        if motivo:
            # Marcado en ejecución, con excepción nominal declarada en el gate
            # de inventario (ver la cabecera de este fichero).
            item.add_marker(pytest.mark.skip(reason=motivo))
    if errores:
        raise pytest.UsageError("batería de navegador mal declarada:\n  " + "\n  ".join(errores))


# ---------------------------------------------------------------------------
# Resultado declarado: PASS / FAIL / PENDING / BLOCKED
# ---------------------------------------------------------------------------

@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call):
    salida = yield
    informe = salida.get_result()
    resultados = item.config.stash[_CLAVE_RESULTADOS]
    fila = resultados.setdefault(item.nodeid, {
        "prueba": item.nodeid,
        "necesita_grafo": item.get_closest_marker("necesita_grafo") is not None,
        "requiere": _marcas(item, "requiere"),
        "cubre": _marcas(item, "cubre"),
        "estado": None,
        "motivo": "",
        "evidencia": "",
    })
    if informe.skipped:
        motivo = ""
        if isinstance(informe.longrepr, tuple) and len(informe.longrepr) == 3:
            motivo = str(informe.longrepr[2])
        motivo = motivo.removeprefix("Skipped: ")
        fila["estado"] = soporte.estado_de_salto(motivo)
        fila["motivo"] = motivo
    elif informe.failed:
        excepcion = call.excinfo.value if call.excinfo is not None else None
        # Infraestructura o configuración: no se llegó a medir, no es un fallo
        # del producto. Salvo el certificado que no verifica en una prueba que
        # mide justo eso (`mide_tls`): ahí es el defecto, y es FAIL.
        clasificada = soporte.clasificar_excepcion(
            excepcion, item.get_closest_marker("mide_tls") is not None)
        if clasificada is not None:
            if fila["estado"] != "FAIL":
                fila["estado"], fila["motivo"] = clasificada
        elif fila["estado"] != "FAIL":
            crash = getattr(informe.longrepr, "reprcrash", None)
            mensaje = crash.message if crash is not None else str(informe.longrepr).strip().splitlines()[-1]
            fila["estado"] = "FAIL"
            fila["motivo"] = f"fallo en la fase «{informe.when}»: " + " ".join(mensaje.split())[:600]
    elif informe.when == "call" and fila["estado"] is None:
        fila["estado"] = "PASS"
    directorio = getattr(item, "_rc_nav_evidencia", None)
    if directorio is not None:
        fila["evidencia"] = str(directorio)


def _version(distribucion: str) -> str:
    try:
        return importlib.metadata.version(distribucion)
    except importlib.metadata.PackageNotFoundError:
        return "desconocida"


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    cfg = session.config.stash.get(_CLAVE_CONFIG, None)
    if cfg is None:
        return
    redactor = session.config.stash[_CLAVE_REDACTOR]
    resultados = session.config.stash[_CLAVE_RESULTADOS]
    seleccionadas = session.config.stash.get(_CLAVE_SELECCION, None)
    filas = [resultados[k] for k in sorted(resultados)]
    recuento: dict[str, int] = {}
    for fila in filas:
        recuento[fila["estado"] or "SIN_ESTADO"] = recuento.get(fila["estado"] or "SIN_ESTADO", 0) + 1
    redactor.repasar(cfg.salida)
    fugas = redactor.fugas(cfg.salida)
    # El motivo de un fallo puede citar texto de la página: se redacta también.
    for fila in filas:
        fila["motivo"] = redactor.texto(fila["motivo"])

    pytest_rc = int(exitstatus)
    juzgadas = sorted(f["prueba"] for f in filas if f["estado"])
    completa = seleccionadas is not None and sorted(seleccionadas) == juzgadas
    rc = pytest_rc
    if pytest_rc in (0, 1):
        # Sólo cuando pytest terminó su recorrido se decide aquí el código; un
        # 2, 3, 4 o 5 de pytest (interrumpido, error interno, uso, sin pruebas)
        # se deja tal cual, que es su causa real.
        rc = soporte.rc_de_la_tanda((f["estado"] or "SIN_ESTADO" for f in filas), len(fugas))
        if not completa and rc in (soporte.RC_PASS, soporte.RC_SIN_MEDIR):
            rc = soporte.RC_INCOMPLETA
    # Qué batería midió. Se lee del `.git` del checkout (sin invocar git) y se
    # contrasta con lo que declare quien lanza. Si no se puede establecer, la
    # tanda no sale con 0: un verde de una batería sin identificar no es evidencia.
    head, origen_del_head = soporte.head_de_la_bateria()
    if not head and rc == soporte.RC_PASS:
        rc = soporte.RC_SIN_MEDIR
    resumen = {
        "generado_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "generado_epoch": time.time(),
        "paso": session.config.getoption("--paso") or "",
        "corrida": cfg.corrida,
        "bateria_head": head or "desconocido",
        "bateria_head_origen": origen_del_head,
        "versiones": {
            "python": platform.python_version(),
            "pytest": pytest.__version__,
            "playwright": _version("playwright"),
        },
        "capacidades_declaradas": sorted(cfg.capacidades),
        "pytest_rc": pytest_rc,
        "rc": rc,
        "seleccionadas": seleccionadas,
        "completa": completa,
        "recuento": recuento,
        "fugas_de_secretos": fugas,
        "pruebas": filas,
    }
    (cfg.salida / "resultado.json").write_text(
        json.dumps(resumen, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lineas = ["| Prueba | Neo4j | Estado | Cubre | Motivo |", "|---|---|---|---|---|"]
    for fila in filas:
        lineas.append("| `{}` | {} | {} | {} | {} |".format(
            fila["prueba"], "sí" if fila["necesita_grafo"] else "no", fila["estado"],
            ", ".join(fila["cubre"]), fila["motivo"].replace("|", "/")[:200],
        ))
    (cfg.salida / "resultado.md").write_text("\n".join(lineas) + "\n", encoding="utf-8")
    informe = session.config.pluginmanager.get_plugin("terminalreporter")
    if informe is not None:
        informe.write_sep("=", "batería de navegador: resultado declarado")
        informe.write_line("RECUENTO " + " ".join(f"{k}={v}" for k, v in sorted(recuento.items())))
        informe.write_line(f"FUGAS_DE_SECRETOS={len(fugas)}")
        for fuga in fugas:
            informe.write_line(f"  FUGA: {fuga}")
        informe.write_line(
            f"RC_BATERIA={rc} (pytest {pytest_rc}; 0 = todo medido y en verde, 1 = fallo, "
            f"75 = sin fallos pero con PENDING/BLOCKED, 76 = salto no declarado, 77 = fuga, 78 = incompleta)"
        )
        informe.write_line(f"BATERIA_HEAD={head or 'desconocido'} ({origen_del_head})")
    session.exitstatus = rc


# ---------------------------------------------------------------------------
# Fixtures de sesión
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def cfg(pytestconfig: pytest.Config) -> Config:
    return pytestconfig.stash[_CLAVE_CONFIG]


@pytest.fixture(scope="session")
def redactor(pytestconfig: pytest.Config) -> Redactor:
    return pytestconfig.stash[_CLAVE_REDACTOR]


@pytest.fixture(scope="session")
def tls(cfg: Config) -> dict:
    """Cadena verificada con la CA declarada. Si no verifica, no se navega."""
    try:
        datos = verificar_tls(cfg)
    except Exception as exc:
        # Certificado que no verifica -> CertificadoNoVerifica (FAIL en las
        # pruebas `mide_tls`, BLOCKED[infra] en las demás); el resto, infraestructura.
        raise soporte.excepcion_de_tls(exc) from None
    (cfg.salida / "tls.json").write_text(
        json.dumps(datos, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    return datos


@pytest.fixture(scope="session")
def playwright_sesion(cfg: Config):
    # El cliente HTTP del propio Playwright (no el navegador) confía en la CA
    # declarada de forma estricta, igual que la verificación previa.
    os.environ["NODE_EXTRA_CA_CERTS"] = str(cfg.ca_file)
    try:
        gestor = sync_playwright()
        p = gestor.start()
    except Exception as exc:
        raise InfraestructuraNoDisponible(
            f"Playwright no arranca ({type(exc).__name__}: {str(exc)[:300]})"
        ) from None
    try:
        yield p
    finally:
        gestor.stop()


def argumentos_de_chromium(tls: dict) -> list[str]:
    """Chromium acepta la cadena cuya clave se verificó con la CA, y sólo ésa."""
    return ["--ignore-certificate-errors-spki-list=" + ",".join(tls["spki_sha256"])]


@pytest.fixture(scope="session")
def navegador(playwright_sesion, tls: dict) -> Iterator[Browser]:
    """UN navegador headless para toda la tanda (una instancia, un worker)."""
    try:
        b = playwright_sesion.chromium.launch(args=argumentos_de_chromium(tls))
    except Exception as exc:
        raise InfraestructuraNoDisponible(
            f"el navegador no arranca; ¿está instalado y con sus bibliotecas? "
            f"({type(exc).__name__}: {str(exc)[:300]})"
        ) from None
    try:
        yield b
    finally:
        b.close()


@pytest.fixture(scope="session")
def estados_de_sesion(navegador: Browser, cfg: Config, redactor: Redactor) -> Callable[[str], dict]:
    """Inicia sesión UNA vez por cuenta compartida y reutiliza sus cookies.

    El producto revoca las sesiones anteriores de un usuario en cada inicio de
    sesión, así que volver a entrar con ``admin`` a mitad de tanda tumbaría la
    sesión de las pruebas que ya la estaban usando.
    """
    cache: dict[str, dict] = {}

    def _estado(clave: str) -> dict:
        if clave not in cache:
            ctx = navegador.new_context(viewport=VENTANA)
            try:
                pagina = ctx.new_page()
                respuesta = iniciar_sesion(pagina, cfg, cfg.cuenta(clave))
                if respuesta.status != 302 or "/login" in pagina.url:
                    raise AssertionError(
                        f"PREPARACIÓN: la cuenta «{clave}» no pudo iniciar sesión "
                        f"(POST /login -> {respuesta.status}, acabó en {soporte.ruta_de(pagina)})"
                    )
                redactor.registrar_cookies(ctx.cookies())
                cache[clave] = ctx.storage_state()
            finally:
                ctx.close()
        return cache[clave]

    return _estado


@pytest.fixture(scope="session")
def instalacion(navegador: Browser, cfg: Config, tls: dict, estados_de_sesion) -> str:
    """Identificador de ESTA instalación, leído de ella: su nombre, la clave del
    certificado que sirve y la fecha de alta de su cuenta más antigua."""
    ctx = navegador.new_context(viewport=VENTANA, storage_state=estados_de_sesion("admin"))
    try:
        pagina = ctx.new_page()
        ir(pagina, cfg, "/admin/users")
        ids = pagina.eval_on_selector_all(
            "table.data-table tbody tr td:first-child",
            "els => els.map(e => parseInt(e.textContent.trim(), 10)).filter(n => !isNaN(n))",
        )
        if not ids:
            raise InfraestructuraNoDisponible(
                "no se pudo leer la identidad de la instalación: la administración no lista usuarios"
            )
        ir(pagina, cfg, f"/admin/users/{min(ids)}")
        linea = pagina.locator("main p", has_text="Creado:")
        alta = linea.first.inner_text().split("Creado:", 1)[1].strip() if linea.count() else ""
        if not alta:
            raise InfraestructuraNoDisponible(
                "no se pudo leer la identidad de la instalación: la ficha de la cuenta más antigua "
                "no dice cuándo se creó"
            )
        return soporte.identidad_de_instalacion(cfg.host, tls["spki_sha256"][0], alta)
    finally:
        ctx.close()


# ---------------------------------------------------------------------------
# Fixtures por prueba
# ---------------------------------------------------------------------------

@pytest.fixture()
def evidencia(request: pytest.FixtureRequest, cfg: Config, redactor: Redactor) -> Evidencia:
    modulo = Path(request.node.fspath).stem
    nombre = request.node.name.replace("[", "-").replace("]", "").replace("/", "_")
    directorio = cfg.salida / modulo / nombre
    request.node._rc_nav_evidencia = directorio
    return Evidencia(directorio, redactor)


@pytest.fixture()
def estado_de(request: pytest.FixtureRequest, cfg: Config) -> Callable[..., Estado]:
    """Estado entre tandas, ligado a la corrida y a la instalación.

    Es una fábrica PEREZOSA: la identidad de la instalación (que exige entrar
    como administrador) sólo se lee cuando una prueba la pide de verdad, es
    decir, después de haber comprobado que le toca ejecutarse.
    """

    def _estado(nombre: str, *, ttl_s: Optional[int] = None) -> Estado:
        return Estado(
            fichero=cfg.estado_dir / f"{nombre}.json",
            corrida=cfg.corrida,
            instalacion=request.getfixturevalue("instalacion"),
            ttl_s=ttl_s if ttl_s is not None else cfg.estado_ttl_s,
        )

    return _estado


@pytest.fixture()
def contexto(navegador: Browser, cfg: Config, redactor: Redactor,
             evidencia: Evidencia) -> Iterator[Callable[..., BrowserContext]]:
    """Fábrica de contextos aislados (cookies separadas), con traza redactada."""
    abiertos: list[tuple[str, BrowserContext]] = []

    def _nuevo(nombre: str = "principal", *, estado: Optional[dict] = None) -> BrowserContext:
        ctx = navegador.new_context(viewport=VENTANA, storage_state=estado)
        ctx.set_default_timeout(20_000)
        ctx.on("response", lambda r: redactor.registrar_set_cookie(r.headers.get("set-cookie")))
        if _CON_TRAZA:
            ctx.tracing.start(screenshots=True, snapshots=True, sources=False)
        abiertos.append((nombre, ctx))
        return ctx

    try:
        yield _nuevo
    finally:
        for nombre, ctx in abiertos:
            try:
                redactor.registrar_cookies(ctx.cookies())
                if not _CON_TRAZA:
                    continue
                with tempfile.TemporaryDirectory(dir=str(cfg.salida)) as tmp:
                    cruda = Path(tmp) / "traza.zip"
                    ctx.tracing.stop(path=str(cruda))
                    redactor.zip(cruda, evidencia.directorio / f"traza-{nombre}.zip")
            finally:
                ctx.close()


def _con_registradores(pagina: Page) -> Page:
    pagina.errores_de_consola = []     # type: ignore[attr-defined]
    pagina.errores_de_pagina = []      # type: ignore[attr-defined]

    def _consola(msg):
        if msg.type != "error":
            return
        url = (msg.location or {}).get("url", "") if isinstance(msg.location, dict) else ""
        pagina.errores_de_consola.append({"texto": msg.text or "", "url": url})  # type: ignore[attr-defined]

    pagina.on("console", _consola)
    pagina.on("pageerror", lambda exc: pagina.errores_de_pagina.append(str(exc)))  # type: ignore[attr-defined]
    return pagina


@pytest.fixture()
def pagina_anonima(contexto) -> Page:
    """Una página sin ninguna cookie: un navegador recién abierto."""
    return _con_registradores(contexto("anonimo").new_page())


@pytest.fixture()
def pagina_como(contexto, estados_de_sesion) -> Callable[[str], Page]:
    """Página con la sesión compartida de una cuenta (admin, revisor, lector…)."""

    def _pagina(clave: str) -> Page:
        return _con_registradores(contexto(clave, estado=estados_de_sesion(clave)).new_page())

    return _pagina
