#!/usr/bin/env python3
"""J-1 y G-1 — calibracion de «acciones sobre un trabajo» y «deshacer un apply».

Una garantia no cuenta hasta que hay una prueba capaz de ponerse ROJA POR SU
CAUSA. Cada mutacion reintroduce UN defecto sobre el codigo de este paquete,
una cada vez (localizador estructural: `mutar_en_funcion` acota a la funcion;
`mutar_unico` exige ancla unica en el fichero; ancla ausente o ambigua =
DETECTOR ROTO, nunca un verde), corre sus testigos y comprueba:

  (1) que el testigo cae (PYTEST_RC != 0) y que caen LOS casos esperados;
  (2) que la CAUSA esta en las lineas del FALLO -- las `E   ...` del rastro
      (`AssertionError: ...`, `Failed: ...`) y el motivo de la linea
      `FAILED ... - ...` --, no en cualquier parte de la salida. Y la causa es
      el mensaje PROPIO del testigo (`J1-M7: ...`, `G1-P6-relacion: ...`), no
      un fragmento generico (`== 403`, `DID NOT RAISE`) que cualquier rojo
      podria contener (revision del PR #310, P7);
  (3) que la restauracion es real: arbol tracked limpio tras cada mutacion y,
      al final, todos los testigos enteros otra vez verdes.

TESTIGOS CONTRA NEO4J REAL. M14, M16 y M18 son SEMANTICOS: sus testigos son
pruebas contra un Neo4j efimero (`S9K_WRITER_NEO4J_REAL=1`, Docker), con dos
applies reales. Un testigo real que sale `skipped` es un DETECTOR ROTO, no un
verde: sin grafo no se ha medido nada.

  J-1 (motor)
  M1  reintentar se admite desde `pending`/`running`/`complete`.
  M2  un fallo PERMANENTE se reintenta sin confirmacion expresa.
  M3  sin declaracion legible de permanentes, se trata como transitorio.
  M4  el padre no mira la cancelacion hasta agotar el plazo.
  M5  el latido del worker ve que el trabajo ya no es suyo y NO lo senala.
  M6  la transicion manual deja de mirar el estado de AHORA (carrera).
  M27 el hijo hereda el manejador de SIGTERM del worker (no se restablece).
  M28 se senala al hijo y no a su GRUPO: los nietos sobreviven.
  M29 el padre no retira los `.review-*.tmp` de un hijo detenido.
  M35 el `killpg` llega DESPUES de recoger al hijo (el pgid podria ser ajeno).
  M36 se senala a un hijo ya recogido.
  J-1 (visor)
  M7  la web deja de exigir CSRF.            M8  la API deja de exigir CSRF.
  M9  la API de cancelar no exige admin.     M10 la web de reintentar tampoco.
  M11 cualquier valor de `forzar` confirma.  M12 la ficha calla F4.
  M30 la API no mira el interruptor del panel.
  M31 el CSRF invalido de la web no se audita.
  M32 el rol insuficiente de la web no se audita.
  M33 la accion hecha por la web no queda en la auditoria persistente.
  M34 cancelar un pendiente no mira si una corrida anterior ya publico.
  G-1
  M13 deshacer sin la casilla.               M14 el panel no pide dependientes.
  M15 el nucleo ejecuta aunque haya dependientes.
  M16 la busqueda de afirmaciones dependientes no excluye lo propio.
  M17 un deshacer que no borro nada deja el plan como DESHECHO.
  M18 una arista ajena entre dos entidades propias se oculta (P1).
  M19 se borra fuera de la transaccion de la comprobacion (P2).
  M20 no se toma el cerrojo de las entidades antes de mirar (P2).
  M21 se deshace con un apply en vuelo en el mismo juego (P2).
  M22 se aplica con una reversion en curso en el mismo juego (P2).
  M23 un borrado incierto devuelve el plan a su estado anterior (P3).
  M24 un fallo al confirmar se declara «no se borro nada» (P3).
  M25 un fallo deja la auditoria del writer en ATTEMPTED (P3).
  M26 una reversion huerfana bloquea para siempre (P3).
  M37 ... y bloquea para siempre los applies de su juego (P3).
  Segunda revision de #310:
  M38 la liberacion mira el reloj de arranque y no el latido.
  M39 el desenlace de una reversion se escribe sin su token de reserva.
  M40 un `applying` huerfano cuenta como vivo en la exclusion.
  M41 se retira el `.review-*.tmp` de otro exportador.
  M42 con la auth apagada, cada rechazo anonimo se persiste.
  M44 la transaccion de Neo4j de la reversion, sin tope.
  Punto 4 de la revision de #309 (F-1 sobre J-1/G-1):
  M45 el binario del OCR (`_proceso`) sale del grupo del hijo: cancelar o
      vencer el plazo no lo mata.
  M46 deshacer un apply deja en disco los recortes de region de su trabajo.

Uso: python3 scripts/calibracion/mutaciones_j1_g1_acciones_y_deshacer.py
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from localizadores import (  # noqa: E402
    mutar_en_funcion, mutar_unico, python_sigue_siendo_valido,
)

RAIZ = Path(__file__).resolve().parents[2]

DE_J1 = "data-engine/app/tests/test_j1_acciones_sobre_trabajos.py"
DE_G1 = "data-engine/app/tests/test_g1_reversion_nucleo.py"
WEB = "viewer/tests/test_j1_g1_acciones_desde_la_web.py"
#: Testigos contra Neo4j REAL. Se corren con `S9K_WRITER_NEO4J_REAL=1`.
DE_G1_REAL = "data-engine/app/tests/test_g1_deshacer_neo4j_real.py"
WEB_REAL = ("viewer/tests/test_panel_apply_desde_la_ui.py"
            "::test_deshacer_desde_la_web_se_para_ante_un_dependiente_real")
REALES = frozenset({DE_G1_REAL, WEB_REAL})
#: Ficheros de los testigos reales: un nodo concreto de uno de ellos tambien
#: se corre contra Neo4j real.
_FICHEROS_REALES = frozenset(r.split("::", 1)[0] for r in REALES)


def _es_real(testigo: str) -> bool:
    return testigo.split("::", 1)[0] in _FICHEROS_REALES
TESTIGOS = (DE_J1, DE_G1, WEB, DE_G1_REAL, WEB_REAL)

ACCIONES = "data-engine/app/jobs/acciones.py"
JOB_STORE = "data-engine/app/jobs/job_store.py"
LIMITES = "data-engine/app/jobs/limites.py"
WORKER = "data-engine/app/jobs/worker.py"
CLI_ROLLBACK = "data-engine/app/knowledge_v3/writer/cli_rollback.py"
OPERACIONES = "viewer/app/routers/chassis_operations.py"
API_JOBS = "viewer/app/api/jobs.py"
APPLY = "viewer/app/services/v3_apply.py"
ALMACEN = "viewer/app/services/v3_review_store.py"
JOBS_ACCIONES = "viewer/app/jobs_acciones.py"
AUDITORIA = "viewer/app/auditoria_operaciones.py"
PLANTILLA_TRABAJO = "viewer/app/templates/chassis/operations_trabajo.html"
PROCESO_OCR = "data-engine/app/knowledge_v3/multimodal/providers/_proceso.py"


def _sh(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=RAIZ, capture_output=True, text=True)


def _purgar_pycache() -> None:
    for d in RAIZ.rglob("__pycache__"):
        shutil.rmtree(d, ignore_errors=True)


def _arbol_limpio_tracked() -> bool:
    r = _sh(["git", "status", "--porcelain", "--untracked-files=no"])
    return r.returncode == 0 and r.stdout.strip() == ""


_RE_RESUMEN = re.compile(r"(\d+) (passed|failed|skipped|errors?|xfailed|xpassed)")


def _correr(testigos) -> tuple[int, str, list[str]]:
    """Cada testigo en su propio pytest; rc = el peor. Devuelve tambien los
    testigos REALES que se omitieron (sin grafo no se mide nada)."""
    _purgar_pycache()
    peor, salida, omitidos = 0, "", []
    for testigo in testigos:
        entorno = {**os.environ, "COLUMNS": "4000", "PYTHONDONTWRITEBYTECODE": "1"}
        if _es_real(testigo):
            entorno["S9K_WRITER_NEO4J_REAL"] = "1"
        r = subprocess.run(
            [sys.executable, "-m", "pytest", testigo, "-q", "--no-header",
             "--tb=short", "--color=no", "-rfEs", "-p", "no:randomly",
             "-p", "no:cacheprovider"],
            cwd=RAIZ, capture_output=True, text=True, env=entorno,
        )
        peor = max(peor, r.returncode)
        texto = f"{r.stdout}{r.stderr}"
        if _es_real(testigo):
            cuentas = {tipo: int(n) for n, tipo in _RE_RESUMEN.findall(texto)}
            if cuentas.get("skipped") or not (cuentas.get("passed") or cuentas.get("failed")):
                omitidos.append(testigo)
        salida += f"\n===== {testigo} (PYTEST_RC={r.returncode}) =====\n{texto}"
    return peor, salida, omitidos


def _rojos(salida: str) -> list[str]:
    rojos = set()
    for linea in salida.splitlines():
        if linea.startswith(("FAILED ", "ERROR ")):
            nodo = linea.split(" ", 1)[1].split(" - ", 1)[0].strip()
            rojos.add(nodo.split("::", 1)[-1])
    return sorted(rojos)


def _lineas_de_fallo(salida: str) -> str:
    """SOLO lo que dice POR QUE cayo: las `E   ...` del rastro y el motivo de
    cada `FAILED ... - motivo`. La causa se busca aqui, no en toda la salida
    (un nombre de prueba o un log que pase no puede contar como causa)."""
    lineas = []
    for linea in salida.splitlines():
        if linea.startswith("E "):
            lineas.append(linea[1:].strip())
        elif linea.startswith(("FAILED ", "ERROR ")) and " - " in linea:
            lineas.append(linea.split(" - ", 1)[1])
    return "\n".join(lineas)


def _anular(t, funcion, llamada):
    """Sustituye la llamada `llamada(` por una que no hace nada, dentro de `funcion`."""
    return mutar_en_funcion(t, funcion, llamada, "(lambda *a, **k: None)(")


# --- J-1: motor --------------------------------------------------------------

def _m1(t):
    return mutar_unico(
        t, 'REINTENTAR: frozenset({"failed", "cancelled", "ignored"}),',
        'REINTENTAR: frozenset({"failed", "cancelled", "ignored", "pending", '
        '"running", "complete"}),')


def _m2(t):
    return mutar_en_funcion(
        t, "ejecutar",
        "if accion == REINTENTAR and es_permanente(job) and not forzar:",
        "if accion == REINTENTAR and es_permanente(job) and not forzar and False:")


def _m3(t):
    return mutar_en_funcion(
        t, "es_permanente",
        "if permanentes is None:\n        return True",
        "if permanentes is None:\n        return False")


def _m4(t):
    return mutar_en_funcion(
        t, "ejecutar_aislado",
        "if not _esperar(lector, segundos):",
        "if not lector.poll(segundos):")


def _m5(t):
    return mutar_en_funcion(t, "_bucle", "self.cancelado.set()", "pass")


def _m6(t):
    return mutar_en_funcion(
        t, "transicion_manual",
        "if previo not in set(desde):",
        "if False:")


def _m27(t):
    return mutar_en_funcion(t, "_hijo", "signal.signal(signal.SIGTERM, signal.SIG_DFL)",
                            "pass")


def _m28(t):
    return mutar_en_funcion(t, "_senal_al_grupo", "os.killpg(pid, senal)",
                            "os.kill(pid, senal)")


def _m35(t):
    """killpg DESPUES de recoger al hijo (revision de #309): la gracia se
    espera con `join`, que lo recoge, y el SIGKILL al grupo llega tarde."""
    return mutar_en_funcion(
        t, "_detener",
        "        termino = _esperar_sin_recoger(proceso, GRACIA_AL_DETENER)",
        "        proceso.join(GRACIA_AL_DETENER)\n"
        "        termino = not proceso.is_alive()")


def _m36(t):
    return mutar_en_funcion(t, "_senal_al_grupo", "if _recogido(proceso):", "if False:")


def _m41(t):
    """Se retiran los temporales de CUALQUIERA, no solo los del hijo."""
    return mutar_en_funcion(t, "_limpiar_temporales", "_temporales_de(temporales, pid)",
                            "_temporales_de(temporales, None)")


def _m29(t):
    return mutar_en_funcion(
        t, "ejecutar_aislado", "_limpiar_temporales(temporales, proceso.pid)", "None")


# --- J-1: visor --------------------------------------------------------------

def _m7(t):
    return mutar_en_funcion(
        t, "_accion_sobre_trabajo",
        "_csrf_auditado(request, csrf_token, capacidad, user)", "None")


def _m8(t):
    return mutar_en_funcion(
        t, "_verificar_csrf_de_api",
        "if not validate_csrf(token,",
        "if False and not validate_csrf(token,")


def _m9(t):
    return mutar_en_funcion(
        t, "api_job_cancel", 'user=Depends(_admin_auditado("cancelar")),', "user=None,")


def _m10(t):
    return mutar_en_funcion(
        t, "reintentar_trabajo",
        "user=Depends(_guarda_auditada(CAPACIDAD_REINTENTO)),", "user=None,")


def _m11(t):
    return mutar_en_funcion(
        t, "reintentar_trabajo", 'forzar=(forzar == "si")', "forzar=bool(forzar)")


def _m12(t):
    return mutar_unico(
        t, '<p data-role="aviso-propuestas">{{ aviso_propuestas }}</p>', "")


def _m30(t):
    return mutar_en_funcion(t, "api_job_cancel", '_panel_encendido_o_404("cancelar")',
                            "None")


def _m31(t):
    return _anular(t, "_csrf_auditado", "auditoria_operaciones.denegado(")


def _m32(t):
    return mutar_en_funcion(t, "_guarda_auditada", "if exc.status_code == 403:",
                            "if False:")


def _m42(t):
    """Con la auth apagada, cada rechazo anonimo se persiste."""
    return mutar_en_funcion(t, "denegado", "if not get_auth_settings().S9K_AUTH_ENABLED:",
                            "if False:")


def _m33(t):
    return _anular(t, "_accion_sobre_trabajo", "auditoria_operaciones.registrar(")


def _m34(t):
    return mutar_en_funcion(t, "acuse", "publico = dejo_propuestas(job_id)",
                            "publico = False")


# --- G-1 ---------------------------------------------------------------------

def _m13(t):
    return mutar_en_funcion(t, "deshacer", 'if confirmo != "si":', "if False:")


def _m14(t):
    return mutar_en_funcion(
        t, "revertir", "comprobar_dependientes=True,", "comprobar_dependientes=False,")


def _m15(t):
    return mutar_en_funcion(t, "ejecutar_reversion", "hallados = dependientes(tx, doc)",
                            "dependientes(tx, doc)")


def _m16(t):
    return mutar_en_funcion(
        t, "dependientes",
        '{"id": entidad, "ws": workspace, "claves": claves})]:',
        '{"id": entidad, "ws": workspace, "claves": []})]:')


def _m17(t):
    return mutar_en_funcion(
        t, "record_rollback_result",
        "if ok:\n                destino = self.ESTADO_REVERTIDO",
        "if True:\n                destino = self.ESTADO_REVERTIDO")


def _m18(t):
    return mutar_en_funcion(
        t, "dependientes",
        "\"AND NOT coalesce(r.idempotency_key, '') IN $claves \"",
        "\"AND NOT coalesce(r.idempotency_key, '') IN $claves \"\n"
        "            \"AND NOT coalesce(m.idempotency_key, '') IN $claves \"")


def _m19(t):
    return mutar_en_funcion(
        t, "ejecutar_reversion", "report = execute_rollback(tx, doc, annotate=True)",
        "report = execute_rollback(session, doc, annotate=True)")


def _m20(t):
    return mutar_en_funcion(t, "ejecutar_reversion", "bloquear_entidades(tx, doc)", "None")


def _m21(t):
    return mutar_en_funcion(
        t, "claim_for_rollback",
        "if previo in self.ESTADOS_REVERSIBLES and not aplicando:",
        "if previo in self.ESTADOS_REVERSIBLES:")


def _m22(t):
    return mutar_en_funcion(
        t, "claim_for_apply",
        "self.ESTADO_SELLADO, self.ESTADO_PARCIAL, self.ESTADO_REVIRTIENDO),",
        'self.ESTADO_SELLADO, self.ESTADO_PARCIAL, "estado-que-no-existe"),')


def _m23(t):
    return mutar_en_funcion(
        t, "record_rollback_result",
        'elif ya_borro or acta.get("borrado_incierto"):', "elif ya_borro:")


def _m24(t):
    return mutar_unico(
        t, "FASES_INCIERTAS = frozenset({FASE_CONFIRMANDO, FASE_CONFIRMADA, "
           "FASE_SIN_TRANSACCION})",
        "FASES_INCIERTAS = frozenset({FASE_SIN_TRANSACCION})")


def _m25(t):
    return mutar_en_funcion(
        t, "_fallo_de_ejecucion",
        "_audit(\n            audit_sink,\n            outcome=OUTCOME_ERROR,",
        "(lambda *a, **k: None)(\n            audit_sink,\n            outcome=OUTCOME_ERROR,")


def _m37(t):
    return mutar_en_funcion(t, "claim_for_apply", "if fila_plan is not None:", "if False:")


def _m38(t):
    """La liberacion vuelve a mirar el RELOJ DE ARRANQUE y no el latido."""
    return mutar_en_funcion(
        t, "_liberar_huerfanas_en",
        "\"AND coalesce(latido_at, rollback_claimed_at, '') < ?\")",
        "\"AND coalesce(rollback_claimed_at, '') < ?\")")


def _m39(t):
    """El desenlace se escribe sin mirar el token de la reserva."""
    return mutar_en_funcion(
        t, "record_rollback_result",
        "AND coalesce(reserva_token, '') = ?", "AND ? IS NOT NULL")


def _m40(t):
    """Un `applying` huerfano cuenta como vivo en la exclusion."""
    return mutar_en_funcion(
        t, "_hay_viva_en_estado",
        "\"AND coalesce(latido_at, '') >= ? LIMIT 1\"",
        "\"AND ? IS NOT NULL LIMIT 1\"")


def _m44(t):
    """La transaccion de la reversion, sin tope."""
    return mutar_en_funcion(
        t, "ejecutar_reversion",
        "session.begin_transaction(timeout=plazo_de_transaccion(env))",
        "session.begin_transaction()")


def _m45(t):
    """El binario del OCR sale del grupo del hijo (revision de #309, punto 4)."""
    return mutar_en_funcion(t, "ejecutar", "stdin=subprocess.DEVNULL,",
                            "stdin=subprocess.DEVNULL, process_group=0,")


def _m46(t):
    """Deshacer no retira los recortes de su trabajo (revision de #309, punto 4)."""
    return _anular(t, "revertir", "retirar_recortes_del_trabajo(")


def _m26(t):
    return mutar_en_funcion(
        t, "fila_por_apply_id",
        'if fila is not None and fila.get("state") == almacen.ESTADO_REVIRTIENDO:',
        "if False:")


FICHA = "test_la_ficha_ofrece_solo_lo_que_el_estado_admite"
W = WEB + "::"
J = DE_J1 + "::"
G = DE_G1 + "::"

#: (nombre, fichero mutado, mutador, testigos, rojos esperados, causa en el FALLO)
MUTACIONES = [
    ("M1 — reintentar se admite desde cualquier estado", ACCIONES, _m1, (DE_J1, WEB),
     ["test_reintentar_fuera_de_estado_se_rechaza_sin_escribir[pending]",
      "test_reintentar_fuera_de_estado_se_rechaza_sin_escribir[complete]",
      "test_un_estado_no_admitido_se_rechaza_sin_escribir[reintentar-pending"],
     "J1-M1:"),
    ("M2 — un fallo permanente se reintenta sin confirmar", ACCIONES, _m2, (DE_J1, WEB),
     ["test_un_fallo_permanente_no_se_reintenta_sin_confirmacion",
      "test_la_consola_aplica_las_mismas_reglas",
      "test_un_fallo_permanente_no_se_reintenta_sin_confirmar_y_si_confirmando",
      "test_api_fallo_permanente_solo_con_forzar"],
     "J1-M2:"),
    ("M3 — sin declaracion legible, el fallo se trata como transitorio", ACCIONES, _m3,
     (DE_J1,), ["test_sin_declaracion_legible_se_trata_como_permanente"], "J1-M3:"),
    ("M4 — el padre no mira la cancelacion hasta agotar el plazo", LIMITES, _m4,
     (DE_J1,), ["test_ejecutar_aislado_detiene_al_hijo_cuando_cancelan",
                "test_el_worker_detiene_el_proceso_de_un_trabajo_cancelado"],
     "J1-M4:"),
    ("M5 — el latido ve la cancelacion y no la senala", WORKER, _m5,
     (J + "test_el_worker_detiene_el_proceso_de_un_trabajo_cancelado",),
     ["test_el_worker_detiene_el_proceso_de_un_trabajo_cancelado"], "J1-M5:"),
    ("M6 — la transicion manual no mira el estado de AHORA", JOB_STORE, _m6, (DE_J1,),
     ["test_la_regla_se_aplica_al_estado_de_AHORA_no_al_leido"], "J1-M6:"),
    ("M7 — la web no exige CSRF", OPERACIONES, _m7, (W + "test_sin_csrf_403_y_nada_cambia",),
     ["test_sin_csrf_403_y_nada_cambia[reintentar]",
      "test_sin_csrf_403_y_nada_cambia[cancelar]",
      "test_sin_csrf_403_y_nada_cambia[ignorar]"], "J1-M7:"),
    ("M8 — la API no exige CSRF", API_JOBS, _m8, (W + "test_api_sin_csrf_403",),
     ["test_api_sin_csrf_403[retry]", "test_api_sin_csrf_403[cancel]",
      "test_api_sin_csrf_403[ignore]"], "J1-M8:"),
    ("M9 — la API de cancelar no exige administracion", API_JOBS, _m9,
     (W + "test_api_sin_rol_403_y_anonimo_401",),
     ["test_api_sin_rol_403_y_anonimo_401[cancel]"], "J1-M9:"),
    ("M10 — la web de reintentar no exige administracion", OPERACIONES, _m10,
     (W + "test_sin_rol_de_administracion_403_y_nada_cambia",),
     ["test_sin_rol_de_administracion_403_y_nada_cambia[reintentar]"], "J1-M10:"),
    ("M11 — cualquier `forzar` vale como confirmacion", OPERACIONES, _m11,
     (W + "test_un_fallo_permanente_no_se_reintenta_sin_confirmar_y_si_confirmando",),
     ["test_un_fallo_permanente_no_se_reintenta_sin_confirmar_y_si_confirmando"],
     "J1-M11:"),
    ("M12 — la ficha calla que cancelar no retira propuestas (F4)", PLANTILLA_TRABAJO,
     _m12, (W + FICHA,), [f"{FICHA}[pending", f"{FICHA}[running"], "J1-M12:"),
    ("M13 — deshacer sin la casilla de confirmacion", OPERACIONES, _m13,
     (W + "test_sin_confirmar_no_se_deshace",), ["test_sin_confirmar_no_se_deshace"],
     "G1-M13:"),
    ("M14 — el panel no pide comprobar dependientes (Neo4j real)", APPLY, _m14,
     (WEB_REAL,), ["test_deshacer_desde_la_web_se_para_ante_un_dependiente_real"],
     "G1-M14:"),
    ("M15 — el nucleo revierte aunque haya dependientes", CLI_ROLLBACK, _m15,
     (G + "test_con_dependientes_no_se_borra_nada_y_se_dice_que_son",),
     ["test_con_dependientes_no_se_borra_nada_y_se_dice_que_son"], "G1-M15:"),
    ("M16 — lo propio del apply cuenta como dependiente (Neo4j real)", CLI_ROLLBACK, _m16,
     (DE_G1_REAL,), ["test_lo_propio_de_un_apply_no_es_dependiente_de_si_mismo"],
     "G1-P6-propio:"),
    ("M17 — un deshacer que no borro nada deja el plan DESHECHO", ALMACEN, _m17,
     (W + "test_un_deshacer_imposible_no_borra_y_dice_por_que",),
     ["test_un_deshacer_imposible_no_borra_y_dice_por_que"], "G1-M17:"),
    ("M18 — una arista ajena entre dos entidades propias se oculta (P1, Neo4j real)",
     CLI_ROLLBACK, _m18, (DE_G1_REAL,),
     ["test_dos_applies_reales_B_se_apoya_en_A_bloquea_y_se_deshace_en_orden[relacion]"],
     "G1-P6-relacion:"),
    ("M19 — se borra fuera de la transaccion de la comprobacion (P2)", CLI_ROLLBACK, _m19,
     (G + "test_sin_dependientes_se_comprueba_y_se_borra_en_la_MISMA_transaccion",),
     ["test_sin_dependientes_se_comprueba_y_se_borra_en_la_MISMA_transaccion"],
     "G1-P2-transaccion:"),
    ("M20 — no se toma el cerrojo antes de mirar los dependientes (P2)", CLI_ROLLBACK,
     _m20, (G + "test_con_dependientes_no_se_borra_nada_y_se_dice_que_son",
            DE_G1_REAL + "::test_el_cerrojo_hace_esperar_a_una_arista_ajena_concurrente"),
     ["test_con_dependientes_no_se_borra_nada_y_se_dice_que_son",
      "test_el_cerrojo_hace_esperar_a_una_arista_ajena_concurrente"], "G1-P2-cerrojo"),
    ("M21 — se deshace con un apply en vuelo en el mismo juego (P2)", ALMACEN, _m21,
     (W + "test_no_se_deshace_mientras_hay_un_apply_en_vuelo_en_el_mismo_juego",),
     ["test_no_se_deshace_mientras_hay_un_apply_en_vuelo_en_el_mismo_juego"],
     "J1G1-P2-deshacer-con-apply:"),
    ("M22 — se aplica con una reversion en curso en el mismo juego (P2)", ALMACEN, _m22,
     (W + "test_no_se_aplica_mientras_se_deshace_algo_del_mismo_juego",),
     ["test_no_se_aplica_mientras_se_deshace_algo_del_mismo_juego"],
     "J1G1-P2-apply-con-deshacer:"),
    ("M23 — un borrado incierto devuelve el plan a su estado (P3)", ALMACEN, _m23,
     (W + "test_un_deshacer_de_desenlace_incierto_no_vuelve_a_aplicado_ni_dice_nada_borrado",),
     ["test_un_deshacer_de_desenlace_incierto_no_vuelve_a_aplicado_ni_dice_nada_borrado"],
     "J1G1-P3-incierto:"),
    ("M24 — un fallo al confirmar se declara «no se borro nada» (P3)", CLI_ROLLBACK, _m24,
     (G + "test_un_fallo_al_confirmar_es_incierto_y_se_audita",),
     ["test_un_fallo_al_confirmar_es_incierto_y_se_audita"], "G1-P3-confirmar:"),
    ("M25 — un fallo deja la auditoria del writer en ATTEMPTED (P3)", CLI_ROLLBACK, _m25,
     (G + "test_un_fallo_antes_de_confirmar_no_borra_nada_y_se_audita",),
     ["test_un_fallo_antes_de_confirmar_no_borra_nada_y_se_audita"], "G1-P3-auditoria:"),
    ("M26 — una reversion huerfana bloquea para siempre (P3)", APPLY, _m26,
     (W + "test_una_reversion_huerfana_se_da_por_interrumpida_y_se_puede_reintentar",),
     ["test_una_reversion_huerfana_se_da_por_interrumpida_y_se_puede_reintentar"],
     "J1G1-P3-huerfana:"),
    ("M27 — el hijo hereda el manejador de SIGTERM del worker (P4)", LIMITES, _m27,
     (J + "test_con_el_manejador_del_worker_el_hijo_muere_por_SIGTERM_sin_esperar_al_SIGKILL",),
     ["test_con_el_manejador_del_worker_el_hijo_muere_por_SIGTERM_sin_esperar_al_SIGKILL"],
     "J1-P4-sigterm:"),
    ("M28 — se senala al hijo y no a su grupo: los nietos viven (P4)", LIMITES, _m28,
     (J + "test_un_nieto_muere_al_cancelar", J + "test_un_nieto_muere_al_vencer_el_plazo"),
     ["test_un_nieto_muere_al_cancelar", "test_un_nieto_muere_al_vencer_el_plazo"],
     "J1-P4-nieto:"),
    ("M29 — quedan `.review-*.tmp` de un hijo detenido (P4)", LIMITES, _m29,
     (J + "test_no_queda_ningun_review_tmp_de_un_trabajo_detenido",),
     ["test_no_queda_ningun_review_tmp_de_un_trabajo_detenido"], "J1-P4-temporales:"),
    ("M30 — la API no mira el interruptor del panel (P5)", API_JOBS, _m30,
     (W + "test_api_con_el_panel_apagado_404_y_nada_cambia",),
     ["test_api_con_el_panel_apagado_404_y_nada_cambia[cancel]"],
     "J1G1-P5-interruptor:"),
    ("M31 — el CSRF invalido de la web no se audita (P8)", OPERACIONES, _m31,
     (W + "test_la_auditoria_de_las_acciones_persiste_con_sus_rechazos",),
     ["test_la_auditoria_de_las_acciones_persiste_con_sus_rechazos"],
     "J1G1-P8-rechazos:"),
    ("M32 — el rol insuficiente de la web no se audita (P8)", OPERACIONES, _m32,
     (W + "test_la_auditoria_de_las_acciones_persiste_con_sus_rechazos",),
     ["test_la_auditoria_de_las_acciones_persiste_con_sus_rechazos"],
     "J1G1-P8-rechazos:"),
    ("M33 — la accion por la web no queda en la auditoria persistente (P8)", OPERACIONES,
     _m33, (W + "test_la_auditoria_de_las_acciones_persiste_con_sus_rechazos",),
     ["test_la_auditoria_de_las_acciones_persiste_con_sus_rechazos"],
     "J1G1-P8-persistencia:"),
    ("M34 — cancelar un pendiente no mira si ya publico (P9)", JOBS_ACCIONES, _m34,
     (W + "test_cancelar_un_pendiente_dice_si_una_corrida_anterior_dejo_propuestas",),
     ["test_cancelar_un_pendiente_dice_si_una_corrida_anterior_dejo_propuestas[True",
      "test_cancelar_un_pendiente_dice_si_una_corrida_anterior_dejo_propuestas[None"],
     "J1G1-P9-cancelar:"),
    ("M35 — killpg al grupo DESPUES de recoger al hijo (P4, revision de #309)", LIMITES,
     _m35, (J + "test_un_nieto_que_ignora_el_SIGTERM_muere_con_el_SIGKILL_al_grupo",),
     ["test_un_nieto_que_ignora_el_SIGTERM_muere_con_el_SIGKILL_al_grupo"],
     "J1-P4-orden:"),
    ("M36 — se senala a un hijo ya recogido: el grupo puede ser ajeno (P4)", LIMITES,
     _m36, (J + "test_sobre_un_hijo_ya_recogido_no_se_envia_ninguna_senal",),
     ["test_sobre_un_hijo_ya_recogido_no_se_envia_ninguna_senal"], "J1-P4-recogido:"),
    ("M37 — una reversion huerfana bloquea para siempre los applies del juego (P3)",
     ALMACEN, _m37,
     (W + "test_una_reversion_huerfana_no_bloquea_para_siempre_los_applies_del_juego",),
     ["test_una_reversion_huerfana_no_bloquea_para_siempre_los_applies_del_juego"],
     "J1G1-P3-huerfana-apply:"),
    ("M38 — una reversion se libera por el reloj de arranque, no por su latido (P2)",
     ALMACEN, _m38,
     (W + "test_una_reversion_lenta_que_sigue_latiendo_no_se_libera_nunca",),
     ["test_una_reversion_lenta_que_sigue_latiendo_no_se_libera_nunca"],
     "J1G1-P2-latido:"),
    ("M39 — el desenlace se escribe sin el token de la reserva (P2)", ALMACEN, _m39,
     (W + "test_el_desenlace_tardio_de_una_reserva_liberada_no_pisa_al_siguiente",),
     ["test_el_desenlace_tardio_de_una_reserva_liberada_no_pisa_al_siguiente"],
     "J1G1-P2-token:"),
    ("M40 — un apply huerfano cuenta como vivo en la exclusion (P2)", ALMACEN, _m40,
     (W + "test_un_apply_huerfano_de_otro_plan_no_bloquea_el_deshacer",),
     ["test_un_apply_huerfano_de_otro_plan_no_bloquea_el_deshacer"],
     "J1G1-P2-huerfano-vivo:"),
    ("M41 — se retira el temporal de otro exportador (P3)", LIMITES, _m41,
     (J + "test_el_temporal_de_otro_exportador_no_se_borra_nunca",),
     ["test_el_temporal_de_otro_exportador_no_se_borra_nunca"], "J1-P3-temporal-ajeno:"),
    ("M42 — con la auth apagada cada rechazo anonimo llena la auditoria (P3)", AUDITORIA,
     _m42, (W + "test_con_la_autenticacion_apagada_los_rechazos_no_llenan_la_auditoria",),
     ["test_con_la_autenticacion_apagada_los_rechazos_no_llenan_la_auditoria"],
     "J1G1-P8-auth-apagada:"),
    ("M44 — la transaccion de la reversion sin tope (P2)", CLI_ROLLBACK, _m44,
     (G + "test_la_transaccion_de_la_reversion_tiene_tope",),
     ["test_la_transaccion_de_la_reversion_tiene_tope"], "G1-P2-tope:"),
    ("M45 — el binario del OCR sale del grupo del hijo: sobrevive (punto 4 de #309)",
     PROCESO_OCR, _m45,
     (J + "test_el_binario_del_ocr_muere_al_cancelar_el_trabajo",
      J + "test_el_binario_del_ocr_muere_al_vencer_el_plazo_del_trabajo"),
     ["test_el_binario_del_ocr_muere_al_cancelar_el_trabajo",
      "test_el_binario_del_ocr_muere_al_vencer_el_plazo_del_trabajo"], "J1-F1-ocr:"),
    ("M46 — deshacer deja los recortes de region de su trabajo (punto 4 de #309)",
     APPLY, _m46, (W + "test_deshacer_retira_los_recortes_que_dejo_ese_trabajo",),
     ["test_deshacer_retira_los_recortes_que_dejo_ese_trabajo"], "G1-F2-recortes:"),
]


def _valido(fichero: str, texto: str) -> bool:
    return python_sigue_siendo_valido(texto) if fichero.endswith(".py") else True


def main() -> int:
    if not _arbol_limpio_tracked():
        print("ABORTA: el arbol tracked no esta limpio. Commitea antes de calibrar.")
        return 2
    rc, salida, omitidos = _correr(TESTIGOS)
    if rc != 0 or omitidos:
        print(f"ABORTA: los testigos no estan verdes en la base (PYTEST_RC={rc}, "
              f"testigos reales omitidos={omitidos})")
        print(salida[-6000:])
        return 2
    print(f"BASE: testigos verdes (reales incluidos, sin omitir), PYTEST_RC={rc}\n")

    veredictos = []
    for nombre, fichero, mutador, testigos, esperados, causa in MUTACIONES:
        f = RAIZ / fichero
        original = f.read_text(encoding="utf-8")
        mutado = mutador(original)
        if mutado is None or mutado == original or not _valido(fichero, mutado):
            print(f"### {nombre}\n  DETECTOR ROTO: la mutacion no se pudo aplicar sobre "
                  f"{fichero} (ancla ausente/ambigua o Python invalido).\n")
            veredictos.append((nombre, "DETECTOR ROTO"))
            continue
        f.write_text(mutado, encoding="utf-8")
        try:
            rc_mut, salida_mut, omitidos_mut = _correr(testigos)
        finally:
            f.write_text(original, encoding="utf-8")
        rojos = _rojos(salida_mut)
        faltan = [e for e in esperados if not any(r.startswith(e) for r in rojos)]
        fallo = _lineas_de_fallo(salida_mut)
        causa_ok = causa in fallo
        limpio = _arbol_limpio_tracked()
        print(f"### {nombre}")
        print(f"  fichero            : {fichero}")
        print(f"  PYTEST_RC mutado   : {rc_mut}  (esperado != 0)")
        print(f"  rojos              : {len(rojos)} -> {rojos}")
        print(f"  esperados ausentes : {faltan}")
        print(f"  reales omitidos    : {omitidos_mut}  (esperado [])")
        print(f"  CAUSA en el FALLO  : {causa!r} -> {causa_ok}")
        print(f"  restaurado (tracked limpio): {limpio}")
        ok = bool(rc_mut != 0 and rojos and not faltan and causa_ok and limpio
                  and not omitidos_mut)
        if not ok:
            print("  --- lineas del fallo ---")
            print(fallo[-3000:])
            print(salida_mut[-3000:])
        print(f"  VEREDICTO          : {'CALIBRADA' if ok else 'NO CALIBRADA'}\n")
        veredictos.append((nombre, "CALIBRADA" if ok else "NO CALIBRADA"))

    rc_post, salida_post, omitidos_post = _correr(TESTIGOS)
    limpio = _arbol_limpio_tracked()
    print(f"RESTAURACION: PYTEST_RC={rc_post} (esperado 0), tracked limpio={limpio}, "
          f"reales omitidos={omitidos_post}")
    if rc_post != 0 or not limpio or omitidos_post:
        print(salida_post[-6000:])
        veredictos.append(("restauracion final", "NO RESTAURADO"))

    print("=" * 70)
    for nombre, v in veredictos:
        print(f"  {v:<14} {nombre}")
    return 0 if all(v == "CALIBRADA" for _, v in veredictos) else 1


if __name__ == "__main__":
    sys.exit(main())
