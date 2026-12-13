#!/usr/bin/env python3
"""J-1 y G-1 — calibracion de «acciones sobre un trabajo» y «deshacer un apply».

Una garantia no cuenta hasta que hay una prueba capaz de ponerse ROJA POR SU
CAUSA. Cada mutacion reintroduce UN defecto sobre el codigo NUEVO de este
paquete, una cada vez (localizador estructural: `mutar_en_funcion` acota a la
funcion; `mutar_unico` exige ancla unica en el fichero; ancla ausente o ambigua
= DETECTOR ROTO, nunca un verde), corre sus testigos y comprueba:

  (1) que el testigo cae (PYTEST_RC != 0) y que caen LOS casos esperados;
  (2) que la salida contiene la CAUSA (un fragmento del mensaje del rojo);
  (3) que la restauracion es real: arbol tracked limpio tras cada mutacion y,
      al final, los tres testigos enteros otra vez verdes.

  J-1 (motor: `jobs.acciones`, `jobs.job_store`, `jobs.limites`, `jobs.worker`)
  M1  reintentar se admite desde `pending`/`running`/`complete`.
  M2  un fallo PERMANENTE se reintenta sin confirmacion expresa.
  M3  si no se puede leer que fallos son permanentes, se trata como transitorio
      (falla ABIERTO).
  M4  el padre vuelve a esperar al hijo de una vez (`lector.poll(plazo)`): la
      cancelacion no se mira hasta agotar el plazo.
  M5  el latido del worker ve que el trabajo ya no es suyo y NO lo senala.
  M6  la transicion manual deja de mirar el estado de AHORA (carrera).
  J-1 (visor)
  M7  la web deja de exigir CSRF para reintentar/cancelar/ignorar.
  M8  la API deja de exigir CSRF.
  M9  la API de cancelar deja de exigir administracion.
  M10 la web de reintentar deja de exigir administracion.
  M11 la web toma CUALQUIER valor de `forzar` como confirmacion expresa.
  M12 la ficha deja de decir que cancelar no retira propuestas (F4).
  G-1
  M13 deshacer se ejecuta sin la casilla de confirmacion.
  M14 el panel deja de pedir la comprobacion de dependientes.
  M15 el nucleo ejecuta la reversion AUNQUE haya dependientes.
  M16 la busqueda de dependientes deja de excluir lo propio del documento.
  M17 un deshacer que no borro nada deja el plan como DESHECHO.

TECHO DECLARADO: sin Neo4j. Que la reversion devuelva el grafo a S0 y que un
dependiente REAL la detenga se mide contra Neo4j efimero
(`test_g1_deshacer_neo4j_real.py`, `test_panel_apply_desde_la_ui.py`), no aqui.

Uso: python3 scripts/calibracion/mutaciones_j1_g1_acciones_y_deshacer.py
"""
from __future__ import annotations

import os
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
TESTIGOS = (DE_J1, DE_G1, WEB)

ACCIONES = "data-engine/app/jobs/acciones.py"
JOB_STORE = "data-engine/app/jobs/job_store.py"
LIMITES = "data-engine/app/jobs/limites.py"
WORKER = "data-engine/app/jobs/worker.py"
CLI_ROLLBACK = "data-engine/app/knowledge_v3/writer/cli_rollback.py"
OPERACIONES = "viewer/app/routers/chassis_operations.py"
API_JOBS = "viewer/app/api/jobs.py"
APPLY = "viewer/app/services/v3_apply.py"
ALMACEN = "viewer/app/services/v3_review_store.py"
PLANTILLA_TRABAJO = "viewer/app/templates/chassis/operations_trabajo.html"


def _sh(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=RAIZ, capture_output=True, text=True)


def _purgar_pycache() -> None:
    for d in RAIZ.rglob("__pycache__"):
        shutil.rmtree(d, ignore_errors=True)


def _arbol_limpio_tracked() -> bool:
    r = _sh(["git", "status", "--porcelain", "--untracked-files=no"])
    return r.returncode == 0 and r.stdout.strip() == ""


def _correr(testigos) -> tuple[int, str]:
    """Cada testigo en su propio pytest; rc = el peor. La salida, concatenada."""
    _purgar_pycache()
    peor, salida = 0, ""
    for testigo in testigos:
        r = subprocess.run(
            [sys.executable, "-m", "pytest", testigo, "-q", "--no-header",
             "--tb=short", "--color=no", "-rfE", "-p", "no:randomly",
             "-p", "no:cacheprovider"],
            cwd=RAIZ, capture_output=True, text=True,
            env={**os.environ, "COLUMNS": "4000", "PYTHONDONTWRITEBYTECODE": "1"},
        )
        peor = max(peor, r.returncode)
        salida += f"\n===== {testigo} (PYTEST_RC={r.returncode}) =====\n{r.stdout}{r.stderr}"
    return peor, salida


def _rojos(salida: str) -> list[str]:
    rojos = set()
    for linea in salida.splitlines():
        if linea.startswith(("FAILED ", "ERROR ")):
            nodo = linea.split(" ", 1)[1].split(" - ", 1)[0].strip()
            rojos.add(nodo.split("::", 1)[-1])
    return sorted(rojos)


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


# --- J-1: visor --------------------------------------------------------------

def _m7(t):
    return mutar_en_funcion(
        t, "_accion_sobre_trabajo", "_check_csrf(request, csrf_token)", "pass")


def _m8(t):
    return mutar_en_funcion(
        t, "_verificar_csrf_de_api",
        "if not validate_csrf(token,",
        "if False and not validate_csrf(token,")


def _m9(t):
    return mutar_en_funcion(
        t, "api_job_cancel", "user=Depends(require_api_admin()),", "user=None,")


def _m10(t):
    return mutar_en_funcion(
        t, "reintentar_trabajo", "user=Depends(slot_guard(SLOT)),", "user=None,")


def _m11(t):
    return mutar_en_funcion(
        t, "reintentar_trabajo", 'forzar=(forzar == "si")', "forzar=bool(forzar)")


def _m12(t):
    return mutar_unico(
        t, '<p data-role="aviso-propuestas">{{ aviso_propuestas }}</p>', "")


# --- G-1 ---------------------------------------------------------------------

def _m13(t):
    return mutar_en_funcion(t, "deshacer", 'if confirmo != "si":', "if False:")


def _m14(t):
    return mutar_en_funcion(
        t, "revertir", "comprobar_dependientes=True,", "comprobar_dependientes=False,")


def _m15(t):
    return mutar_en_funcion(t, "ejecutar_reversion", "if not hallados:", "if True:")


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


FICHA = "test_la_ficha_ofrece_solo_lo_que_el_estado_admite"

#: (nombre, fichero mutado, mutador, testigos, rojos esperados, causa en la salida)
MUTACIONES = [
    ("M1 — reintentar se admite desde cualquier estado", ACCIONES, _m1, (DE_J1, WEB),
     ["test_reintentar_fuera_de_estado_se_rechaza_sin_escribir[pending]",
      "test_reintentar_fuera_de_estado_se_rechaza_sin_escribir[complete]",
      "test_un_estado_no_admitido_se_rechaza_sin_escribir[reintentar-pending"],
     "DID NOT RAISE"),
    ("M2 — un fallo permanente se reintenta sin confirmar", ACCIONES, _m2, (DE_J1, WEB),
     ["test_un_fallo_permanente_no_se_reintenta_sin_confirmacion",
      "test_la_consola_aplica_las_mismas_reglas",
      "test_un_fallo_permanente_no_se_reintenta_sin_confirmar_y_si_confirmando",
      "test_api_fallo_permanente_solo_con_forzar"],
     "DID NOT RAISE"),
    ("M3 — sin declaracion legible, el fallo se trata como transitorio", ACCIONES, _m3,
     (DE_J1,), ["test_sin_declaracion_legible_se_trata_como_permanente"],
     "DID NOT RAISE"),
    ("M4 — el padre no mira la cancelacion hasta agotar el plazo", LIMITES, _m4,
     (DE_J1,), ["test_ejecutar_aislado_detiene_al_hijo_cuando_cancelan",
                "test_el_worker_detiene_el_proceso_de_un_trabajo_cancelado"],
     "espero al plazo"),
    ("M5 — el latido ve la cancelacion y no la senala", WORKER, _m5, (DE_J1,),
     ["test_el_worker_detiene_el_proceso_de_un_trabajo_cancelado"],
     "la cancelacion NO detuvo el proceso"),
    ("M6 — la transicion manual no mira el estado de AHORA", JOB_STORE, _m6, (DE_J1,),
     ["test_la_regla_se_aplica_al_estado_de_AHORA_no_al_leido"],
     "'ok': True"),
    ("M7 — la web no exige CSRF", OPERACIONES, _m7, (WEB,),
     ["test_sin_csrf_403_y_nada_cambia[reintentar]",
      "test_sin_csrf_403_y_nada_cambia[cancelar]",
      "test_sin_csrf_403_y_nada_cambia[ignorar]"],
     "== 403"),
    ("M8 — la API no exige CSRF", API_JOBS, _m8, (WEB,),
     ["test_api_sin_csrf_403[retry]", "test_api_sin_csrf_403[cancel]",
      "test_api_sin_csrf_403[ignore]"],
     "== 403"),
    ("M9 — la API de cancelar no exige administracion", API_JOBS, _m9, (WEB,),
     ["test_api_sin_rol_403_y_anonimo_401[cancel]"], "== 403"),
    ("M10 — la web de reintentar no exige administracion", OPERACIONES, _m10, (WEB,),
     ["test_sin_rol_de_administracion_403_y_nada_cambia[reintentar]"], "== 403"),
    ("M11 — cualquier `forzar` vale como confirmacion", OPERACIONES, _m11, (WEB,),
     ["test_un_fallo_permanente_no_se_reintenta_sin_confirmar_y_si_confirmando"],
     "JOB_RETRY_PERMANENT"),
    ("M12 — la ficha calla que cancelar no retira propuestas (F4)", PLANTILLA_TRABAJO,
     _m12, (WEB,), [f"{FICHA}[pending", f"{FICHA}[running"], "aviso-propuestas"),
    ("M13 — deshacer sin la casilla de confirmacion", OPERACIONES, _m13, (WEB,),
     ["test_sin_confirmar_no_se_deshace"], "ROLLBACK_NOT_CONFIRMED"),
    ("M14 — el panel no pide comprobar dependientes", APPLY, _m14, (WEB,),
     ["test_deshacer_limpio_deja_el_plan_deshecho_con_auditoria"],
     "comprobar_dependientes"),
    ("M15 — el nucleo revierte aunque haya dependientes", CLI_ROLLBACK, _m15, (DE_G1,),
     ["test_con_dependientes_no_se_borra_nada_y_se_dice_que_son"],
     "con dependientes se llego a ejecutar la reversion"),
    ("M16 — los dependientes no excluyen lo propio del documento", CLI_ROLLBACK, _m16,
     (DE_G1,), ["test_los_dependientes_solo_miran_entidades_que_esta_reversion_borraria"],
     "claves"),
    ("M17 — un deshacer que no borro nada deja el plan DESHECHO", ALMACEN, _m17, (WEB,),
     ["test_un_deshacer_imposible_no_borra_y_dice_por_que"],
     "nada se borro: el plan sigue aplicado"),
]


def _valido(fichero: str, texto: str) -> bool:
    return python_sigue_siendo_valido(texto) if fichero.endswith(".py") else True


def main() -> int:
    if not _arbol_limpio_tracked():
        print("ABORTA: el arbol tracked no esta limpio. Commitea antes de calibrar.")
        return 2
    rc, salida = _correr(TESTIGOS)
    if rc != 0:
        print(f"ABORTA: los testigos no estan verdes en la base (PYTEST_RC={rc})")
        print(salida[-4000:])
        return 2
    print(f"BASE: testigos verdes, PYTEST_RC={rc}\n")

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
            rc_mut, salida_mut = _correr(testigos)
        finally:
            f.write_text(original, encoding="utf-8")
        rojos = _rojos(salida_mut)
        faltan = [e for e in esperados if not any(r.startswith(e) for r in rojos)]
        causa_ok = causa in salida_mut
        limpio = _arbol_limpio_tracked()
        print(f"### {nombre}")
        print(f"  fichero            : {fichero}")
        print(f"  PYTEST_RC mutado   : {rc_mut}  (esperado != 0)")
        print(f"  rojos              : {len(rojos)} -> {rojos}")
        print(f"  esperados ausentes : {faltan}")
        print(f"  CAUSA en la salida : {causa!r} -> {causa_ok}")
        print(f"  restaurado (tracked limpio): {limpio}")
        ok = bool(rc_mut != 0 and rojos and not faltan and causa_ok and limpio)
        if not ok:
            print(salida_mut[-3000:])
        print(f"  VEREDICTO          : {'CALIBRADA' if ok else 'NO CALIBRADA'}\n")
        veredictos.append((nombre, "CALIBRADA" if ok else "NO CALIBRADA"))

    rc_post, salida_post = _correr(TESTIGOS)
    limpio = _arbol_limpio_tracked()
    print(f"RESTAURACION: PYTEST_RC={rc_post} (esperado 0), tracked limpio={limpio}")
    if rc_post != 0 or not limpio:
        print(salida_post[-4000:])
        veredictos.append(("restauracion final", "NO RESTAURADO"))

    print("=" * 70)
    for nombre, v in veredictos:
        print(f"  {v:<14} {nombre}")
    return 0 if all(v == "CALIBRADA" for _, v in veredictos) else 1


if __name__ == "__main__":
    sys.exit(main())
