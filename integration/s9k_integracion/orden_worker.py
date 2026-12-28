"""Orden del worker de ingesta: `python -m s9k_integracion.orden_worker --config FICHERO (--una-pasada | --continuo)`.

No instala ningún servicio: es la orden que un servicio (B08/B10, con autorización) lanzará. Cada ciclo hace una
pasada del lector de bóvedas (solo lectura) y procesa la cola hasta vaciarla. `--continuo` repite el ciclo
cada `espera_s` hasta recibir SIGTERM o SIGINT, que paran de forma ordenada tras el trabajo en curso.

Configuración (JSON, por fichero; nunca secretos, que viven en el almacén cifrado de credenciales):

    {"raiz": "/montaje/bovedas", "estado": "/var/lib/…/ingesta", "evaluacion": "no-es-evaluacion",
     "motor": "s9k_engine:crear_motor", "proveedores": "/…/proveedores", "escritor_opciones": {},
     "worker_id": "worker-1", "estable_s": 120, "espera_s": 60, "plazo_s": 7200, "latido_s": 30,
     "huerfanos_s": 300, "max_bytes": 536870912, "max_caracteres": 1200}

Opcionales con el valor medido con er9 por defecto: `max_caracteres` 1200, `max_caracteres_ventana` 1200,
`max_salida_tokens` 3072 y `lote_fragmentos` 1 (cada lote cubre ventanas completas y se publica al terminar);
`retener_intermedios_s`, `caducidad_intermedios_s` y `limpieza_cada_s`, la retención de los intermedios.
`espera_analisis_max_s` (1800): tope de la espera del turno de Stanza; después, el trabajo se aplaza con el motivo
del coordinador. Se rechazan al arrancar (código 2): `max_caracteres` o `max_caracteres_ventana` mayores que la
ventana de la reserva de Stanza; con coordinador, un proveedor de Ollama que el coordinador no vería (otra URL que
`S9K_OLLAMA_URL`, otro modelo que `S9K_MODELOS_PRODUCTO`) o con `keep_alive` negativo; y el motor por defecto sin
`S9K_STANZA_DIR`. El worker NO
se lanza bajo `recursos ejecutar`: con `S9K_RECURSOS_DIR` toma él sus reservas por fase (Stanza en un proceso hijo con
`stanza_coref`; el modelo con `fase_llm`), y nunca las dos a la vez.

`evaluacion` es obligatoria (B02.4, H1, H2 o no-es-evaluacion). `motor` es `modulo:objeto` y se carga con
`worker.cargar_motor_llm` (por `recursos.carga_pesada`, familia `llm` y sin Stanza; el análisis de Stanza lo hace un
proceso hijo del worker); `proveedores`, el directorio de la administración de proveedores. El escritor no se
elige por configuración (un fichero no decide qué código se importa): es el de B06, `s9k_integracion.escritor`
(`crear_escritor(**escritor_opciones)`), o el que se inyecte al llamar a `main`/`ejecutar_orden`. Del escritor salen
también la búsqueda sobre lo PUBLICADO para el motor (`escritor.crear_lookup(proveedores)`, obligatoria: sin ella el
motor trabajaría sin ver lo ya publicado), el ámbito y el nivel vigentes de cada documento (`ambito_y_nivel`) y los
renombrados (`cambiar_ruta`). Se cierra SIEMPRE al terminar (`cerrar`), también si
algo falla. La lectura OCR ya hecha se guarda en `estado/reanudacion-ocr` (una continuación no la repite).
Ninguna ruta de estado ni de proveedores puede estar dentro de las bóvedas.

Salida: un JSON en la salida estándar con lo hecho (sucesos, trabajos por estado, decisiones pendientes).
Códigos de salida:
    0  todos los trabajos del ciclo terminaron completos, sin hechos o cancelados (o no había ninguno)
    1  algún trabajo terminó parcial o fallido (el resumen dice cuál y por qué)
    2  uso o configuración inválidos (incluido un secreto en la configuración); no se ha hecho nada
    3  falta una herramienta del sistema obligatoria (pdftotext); no se ha hecho nada
    7  parada de emergencia: el trabajo queda reanudable y pendiente de decisión; no se relanza solo
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
import threading
from collections import Counter
from pathlib import Path
from typing import Any

from .administracion_proveedores import NO_ES_EVALUACION
from .errores import ConfiguracionInvalida, DependenciaSistemaAusente, ParadaFinal, ProveedorNoDisponible
from .politica import EVALUACIONES

SALIDA_OK, SALIDA_INCOMPLETA, SALIDA_CONFIG, SALIDA_DEPENDENCIA, SALIDA_PARADA = 0, 1, 2, 3, 7
CAMPOS = {"raiz", "estado", "evaluacion", "motor", "proveedores", "worker_id", "estable_s", "espera_s",
          "plazo_s", "latido_s", "huerfanos_s", "max_bytes", "max_caracteres", "escritor_opciones",
          "lote_fragmentos", "max_caracteres_ventana", "max_salida_tokens", "retener_intermedios_s",
          "caducidad_intermedios_s", "limpieza_cada_s", "espera_analisis_max_s"}
OBLIGATORIOS = {"raiz", "estado", "evaluacion"}
_SECRETO = re.compile(r"(clave|secret|token|passw|contrase|api[_-]?key|credencial|bearer|auth)", re.IGNORECASE)
INCOMPLETOS = {"parcial", "fallido"}


def _claves(obj: Any, ruta: str = "") -> list[str]:
    if isinstance(obj, dict):
        return [x for k, v in obj.items() for x in [f"{ruta}{k}", *_claves(v, f"{ruta}{k}.")]]
    if isinstance(obj, list):
        return [x for v in obj for x in _claves(v, ruta)]
    return []


def leer_config(ruta: Path) -> dict[str, Any]:
    try:
        cfg = json.loads(Path(ruta).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfiguracionInvalida(f"configuración ilegible: {type(exc).__name__}") from None
    if not isinstance(cfg, dict):
        raise ConfiguracionInvalida("la configuración debe ser un objeto JSON")
    # `max_salida_tokens` es un tope: solo pasa como número y en su sitio; con ese nombre, un texto sigue siendo sospechoso.
    resto = {k: v for k, v in cfg.items() if not (k == "max_salida_tokens" and type(v) is int)}
    secretas = [k for k in _claves(resto) if _SECRETO.search(k)]
    if secretas:   # se nombra la clave, nunca el valor
        raise ConfiguracionInvalida(f"la configuración no admite secretos ({', '.join(secretas)}): "
                                    "van al almacén cifrado de credenciales")
    desconocidos = set(cfg) - CAMPOS
    if desconocidos:
        raise ConfiguracionInvalida(f"campos desconocidos: {', '.join(sorted(desconocidos))}")
    faltan = OBLIGATORIOS - set(cfg)
    if faltan:
        raise ConfiguracionInvalida(f"faltan campos obligatorios: {', '.join(sorted(faltan))}")
    if cfg["evaluacion"] != NO_ES_EVALUACION and cfg["evaluacion"] not in EVALUACIONES:
        raise ConfiguracionInvalida("evaluacion: B02.4, H1, H2 o no-es-evaluacion")
    raiz = Path(cfg["raiz"]).resolve()
    for campo in ("estado", "proveedores"):
        if cfg.get(campo):
            r = Path(cfg[campo]).resolve()
            if r == raiz or raiz in r.parents:
                raise ConfiguracionInvalida(f"{campo}: no puede vivir dentro de las bóvedas (solo lectura)")
    from .worker import MAX_CARACTERES_MEDIDO, VENTANA_MEDIDA, comprobar_ventana
    comprobar_ventana(int(cfg.get("max_caracteres", MAX_CARACTERES_MEDIDO)),
                      int(cfg.get("max_caracteres_ventana", VENTANA_MEDIDA)))
    if not raiz.is_dir():
        raise ConfiguracionInvalida("raiz: no es un directorio montado")
    return cfg


def _escritor_b06(opciones: dict[str, Any]) -> Any:
    try:
        from . import escritor as escritor_b06       # B06 (rama aparte, aún sin fusionar)
    except ImportError:
        raise ConfiguracionInvalida("el escritor de B06 no está integrado en esta rama") from None
    return escritor_b06.crear_escritor(**opciones)


def construir(cfg: dict[str, Any], escritor: Any = None):
    """(lector, worker) desde la configuración. El motor se carga en el primer trabajo, no aquí. Si algo falla
    después de tener el escritor, se cierra antes de propagar el error."""
    escritor = escritor if escritor is not None else _escritor_b06(cfg.get("escritor_opciones", {}))
    try:
        if callable(getattr(escritor, "exigir_esquema", None)):
            escritor.exigir_esquema()                        # antes de leer nada ni llamar al modelo
        return _construir(cfg, escritor)
    except BaseException:
        if callable(getattr(escritor, "cerrar", None)):
            escritor.cerrar()
        raise


def _construir(cfg: dict[str, Any], escritor: Any):
    from .cola import Cola
    from .lector_bovedas import LectorBovedas
    from .worker import Worker

    estado = Path(cfg["estado"])
    crear_lookup = getattr(escritor, "crear_lookup", None)
    if crear_lookup is None:
        raise ConfiguracionInvalida("el escritor no ofrece la búsqueda sobre lo publicado (crear_lookup): "
                                    "el motor no vería lo ya publicado")
    cola = Cola(estado / "cola.db")
    lector = LectorBovedas(cfg["raiz"], estado / "inventario.db", cola, estable_s=float(cfg.get("estable_s", 120)),
                           escritor=escritor)
    administracion = None
    if cfg.get("proveedores"):
        from .administracion_proveedores import AdministracionProveedores
        administracion = AdministracionProveedores(cfg["proveedores"])
    from .worker import MOTOR_POR_DEFECTO, VENTANA_MEDIDA, cargar_motor_llm
    motor = cfg.get("motor") or MOTOR_POR_DEFECTO
    ventana = int(cfg.get("max_caracteres_ventana", VENTANA_MEDIDA))
    # Perezoso y SIN Stanza: el worker es la fase LLM; el análisis de Stanza va en su proceso hijo.
    fabrica = lambda: cargar_motor_llm(motor, ventana)  # noqa: E731
    if motor == MOTOR_POR_DEFECTO and not os.environ.get("S9K_STANZA_DIR"):
        raise ConfiguracionInvalida("S9K_STANZA_DIR no está definida: el análisis lingüístico no tendría Stanza")
    kw = {k: float(cfg[k]) for k in ("plazo_s", "latido_s", "huerfanos_s", "retener_intermedios_s",
                                     "caducidad_intermedios_s", "limpieza_cada_s", "espera_analisis_max_s")
          if k in cfg}
    kw.update({k: int(cfg[k]) for k in ("max_bytes", "max_caracteres", "lote_fragmentos", "max_caracteres_ventana",
                                        "max_salida_tokens") if k in cfg})
    worker = Worker(cola=cola, raiz=Path(cfg["raiz"]), escritor=escritor, crear_lookup=crear_lookup,
                    evaluacion=cfg["evaluacion"], fabrica_motor=fabrica, motor_spec=motor, administracion=administracion,
                    worker_id=str(cfg.get("worker_id", "worker")), dir_reanudacion=estado / "reanudacion-ocr", **kw)
    # Con una parada en pie no se toca ningún proveedor (ni Ollama ni E5): el ciclo revisa las carpetas y sale con 7,
    # y un proveedor mal puesto no tapa la parada con un 2. Los proveedores se comprueban al levantarla.
    if administracion is not None and cola.parada() is None:
        # Al arrancar: sin proveedor activo, con uno que el coordinador no vería o sin el E5 que declara la
        # instalación, código 2 con su motivo (sin traza).
        try:
            worker.conjunto()
        except ProveedorNoDisponible as exc:
            raise ConfiguracionInvalida(f"sin proveedor activo: {exc}; actívese uno en la administración de "
                                        "proveedores: el servicio vuelve a intentarlo solo cada minuto") from None
        except ParadaFinal as exc:
            if not str(exc).startswith("embeddings_no_disponibles"):
                raise
            raise ConfiguracionInvalida(f"{exc}; corríjase S9K_E5_DIR en la instalación: el servicio vuelve a "
                                        "intentarlo solo cada minuto") from None
    return lector, worker


def ciclo(lector, worker, parar: threading.Event) -> dict[str, Any]:
    """Una pasada del lector y la cola hasta vaciarla (o hasta la orden de parar). ParadaFinal se propaga.
    Un trabajo parcial por plazo agotado no es incompleto: su continuación está en la cola y se procesa aquí."""
    from .worker import EN_ESPERA_GUARDA
    inicio = worker.cola.reloj()
    sucesos = lector.pasada()
    estados: Counter = Counter()
    while not parar.is_set():
        r = worker.una_vuelta()          # ParadaFinal: el trabajo ya quedó parcial y pendiente de decisión
        if r is None:
            break
        estados[r] += 1
        if r == EN_ESPERA_GUARDA:        # la guarda deniega: no se reclama nada; el próximo ciclo vuelve a preguntar
            break
    incompletos = []
    for t in worker.cola.trabajos():
        if t["estado"] in INCOMPLETOS and t["terminado"] is not None and t["terminado"] >= inicio:
            inc = json.loads(t["incidencias_json"])
            motivo = inc[-1]["code"] if inc else None
            if motivo != "plazo_agotado":
                incompletos.append({"job_id": t["job_id"], "ruta": t["ruta"], "estado": t["estado"], "motivo": motivo})
    return {"sucesos": dict(Counter(s.tipo for s in sucesos)), "trabajos": dict(estados), "incompletos": incompletos}


def ejecutar_orden(cfg: dict[str, Any], *, continuo: bool, parar: threading.Event | None = None,
                   ciclos_max: int | None = None, escritor: Any = None) -> tuple[int, dict[str, Any]]:
    from .documentos import exigir_pdftotext

    parar = parar or threading.Event()
    resumen: dict[str, Any] = {"modo": "continuo" if continuo else "una_pasada", "evaluacion": cfg["evaluacion"],
                               "ciclos": []}
    try:
        exigir_pdftotext()
    except DependenciaSistemaAusente as exc:
        return SALIDA_DEPENDENCIA, {**resumen, "error": str(exc)}
    lector, worker = construir(cfg, escritor)
    try:
        return _bucle(lector, worker, cfg, continuo, parar, ciclos_max, resumen)
    finally:
        cerrar = getattr(worker.escritor, "cerrar", None)      # siempre, también si algo falla
        if cerrar is not None:
            cerrar()


def _bucle(lector, worker, cfg, continuo, parar, ciclos_max, resumen) -> tuple[int, dict[str, Any]]:
    from .decisiones import Decisiones

    rc, n = SALIDA_OK, 0
    try:
        while True:
            c = ciclo(lector, worker, parar)
            resumen["ciclos"].append(c)
            if c["incompletos"]:
                rc = SALIDA_INCOMPLETA
            n += 1
            if not continuo or parar.is_set() or (ciclos_max is not None and n >= ciclos_max):
                break
            parar.wait(float(cfg.get("espera_s", 60)))
            if parar.is_set():
                break
    except ParadaFinal as exc:
        rc = SALIDA_PARADA
        resumen["parada"] = str(exc)
    resumen["detenido_por_senal"] = parar.is_set()
    resumen["pendientes_de_decision"] = {k: len(v) for k, v in Decisiones(lector, worker.cola).pendientes().items()}
    resumen["salida"] = rc
    return rc, resumen


def main(argv: list[str] | None = None, *, escritor: Any = None) -> int:
    ap = argparse.ArgumentParser(prog="s9k_integracion.orden_worker", description=__doc__.split("\n\n")[0],
                                 epilog="Códigos: 0 ok, 1 trabajos parciales o fallidos, 2 configuración, "
                                        "3 dependencia del sistema, 7 parada de emergencia. Sin secretos en la "
                                        "línea de órdenes ni en la configuración.")
    ap.add_argument("--config", required=True, type=Path, help="fichero JSON de configuración (sin secretos)")
    modo = ap.add_mutually_exclusive_group(required=True)
    modo.add_argument("--una-pasada", action="store_true", help="un ciclo y termina")
    modo.add_argument("--continuo", action="store_true", help="ciclos hasta SIGTERM o SIGINT (parada ordenada)")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return SALIDA_CONFIG if e.code else SALIDA_OK
    try:
        cfg = leer_config(a.config)
    except ConfiguracionInvalida as exc:
        print(json.dumps({"salida": SALIDA_CONFIG, "error": str(exc)}, ensure_ascii=False))
        return SALIDA_CONFIG
    parar = threading.Event()
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: parar.set())
    try:
        rc, resumen = ejecutar_orden(cfg, continuo=a.continuo, parar=parar, escritor=escritor)
    except ConfiguracionInvalida as exc:
        rc, resumen = SALIDA_CONFIG, {"salida": SALIDA_CONFIG, "error": str(exc)}
    print(json.dumps(resumen, ensure_ascii=False, default=str))
    return rc


if __name__ == "__main__":
    sys.exit(main())
