#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Calibrador de la ACEPTACION AUTOMATICA: lo que la politica NO puede hacer.

Uso (desde un arbol LIMPIO; las mutaciones se revierten con `git checkout --`):

    python3 scripts/calibracion/mutaciones_aceptacion_automatica.py

Cada mutacion reintroduce UNO de los defectos que la politica tiene prohibidos
--APLICAR LO RESERVADO, APLICAR LO INCIERTO, APLICAR SIN PROCEDENCIA, decidir
SIN AUDITORIA-- y exige que la suite falle con el PREFIJO propio de la causa
(`ACEPTACION <CAUSA>:`), no con un `repr` de pytest. Dos controles nulos (tocar
un comentario) tienen que seguir VERDES: si no, el instrumento no sirve. Salida
0 = todas las mutaciones cazadas con su prefijo.

TECHO: mide la politica pura y el servicio del visor sin grafo. El efecto en un
Neo4j real (lo aceptado queda escrito con visibilidad `player`, procedencia y
vuelta atras) lo mide `viewer/tests/test_panel_apply_desde_la_ui.py` en el paso
de cobertura Neo4j real del visor; este calibrador no lo repite.
"""
from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

POLITICA = "data-engine/app/knowledge_v3/aceptacion.py"
SELLADO = "data-engine/app/knowledge_v3/review_plan.py"
ALMACEN = "viewer/app/services/v3_review_store.py"
SERVICIO = "viewer/app/services/v3_aceptacion.py"
TEST = "data-engine/app/tests/test_aceptacion_automatica_politica.py"
TEST_VISOR = "viewer/tests/test_aceptacion_automatica.py"


@dataclass(frozen=True)
class Mutacion:
    nombre: str
    fichero: str
    viejo: str
    nuevo: str
    suites: tuple
    #: Prefijos aceptables: el fallo tiene que contener AL MENOS UNO. `None` = control nulo.
    prefijos: tuple | None


CONTROL_NULO = Mutacion(
    "CONTROL NULO (politica): tocar un comentario no cambia nada",
    POLITICA,
    "#: Visibilidades que se incorporan solas (docs/89 §3), con la visibilidad de la",
    "#: Visibilidades que se incorporan solas (comentario tocado), con la visibilidad de la",
    (TEST,), None)

CONTROL_NULO_VISOR = Mutacion(
    "CONTROL NULO (visor): tocar un comentario no cambia nada",
    SERVICIO,
    "            # NI UNA ESCRITURA: ni decisiones ni marca. Se reintentara cuando",
    "            # NI UNA ESCRITURA (comentario tocado). Se reintentara cuando",
    (TEST_VISOR,), None)

MUTACIONES = [
    Mutacion("APLICA LO RESERVADO: la visibilidad no se mira",
             POLITICA, "    if visibilidad not in VISIBILIDADES_AUTOMATICAS:",
             "    if False:",
             (TEST,), ("ACEPTACION RESERVADO:",)),
    Mutacion("APLICA LO SECRETO: `secret` cuenta como automatica",
             POLITICA, 'VISIBILIDADES_AUTOMATICAS = frozenset({"player", "reference", "narrator"})',
             'VISIBILIDADES_AUTOMATICAS = frozenset({"player", "reference", "narrator", '
             '"secret"})',
             (TEST,), ("ACEPTACION RESERVADO:",)),
    Mutacion("APLICA SIN VISIBILIDAD: lo no declarado cuenta como automatico",
             POLITICA, 'VISIBILIDADES_AUTOMATICAS = frozenset({"player", "reference", "narrator"})',
             'VISIBILIDADES_AUTOMATICAS = frozenset({"player", "reference", "narrator", '
             'None, ""})',
             (TEST,), ("ACEPTACION RESERVADO:",)),
    Mutacion("APLICA RESERVADO MAS ABIERTO: no se compara con la tabla de la ruta",
             POLITICA, "    elif visibilidad != visibilidad_de_la_ruta:",
             "    elif False:",
             (TEST,), ("ACEPTACION RESERVADO:",)),
    Mutacion("APLICA RESERVADO MAS ABIERTO: el visor da por verificada una ruta distinta",
             SERVICIO,
             "    if not isinstance(ruta, str) or not ruta or not (declarada == ruta == aplicada):",
             "    if not isinstance(ruta, str) or not ruta:",
             (TEST_VISOR,), ("ACEPTACION RESERVADO:",)),
    Mutacion("APLICA LO INCIERTO: lo no asertivo se acepta",
             POLITICA, '    if str(decision.get("epistemic_status") or UNKNOWN) != "ASSERTED":',
             "    if False:",
             (TEST,), ("ACEPTACION INCIERTO:",)),
    Mutacion("APLICA LO INCIERTO: se acepta sin evidencia literal verificada",
             POLITICA, "    if MOTIVO_EVIDENCIA_VERIFICADA not in codigos:",
             "    if False:",
             (TEST,), ("ACEPTACION INCIERTO:",)),
    Mutacion("APLICA LO INCIERTO: se acepta por debajo del suelo de confianza",
             POLITICA, '    if not _confianza(decision.get("confidence"), HARD_CONFIDENCE_FLOOR):',
             "    if False:",
             (TEST,), ("ACEPTACION INCIERTO:",)),
    Mutacion("C7 SIN LIMITE: lo de un proveedor externo entra como lo del modelo local",
             POLITICA, "    if MOTIVO_EXTERNO in presentes:", "    if False:",
             (TEST,), ("ACEPTACION EXTERNO:",)),
    Mutacion("C7 SIN LIMITE: un alta provisional dudosa cuenta como limpia",
             POLITICA, "            and motivos <= MOTIVOS_DE_ALTA_LIMPIA\n", "",
             (TEST,), ("ACEPTACION PROVISIONAL:",)),
    Mutacion("C7 SIN LIMITE: dos hechos que se contradicen en la corrida entran",
             POLITICA, "            if pid in enfrentadas:", "            if False:",
             (TEST,), ("ACEPTACION CONTRADICCION:",)),
    Mutacion("SIN PROCEDENCIA: se acepta sin cita, fragmento o fuente",
             POLITICA, "    if not _procedencia_completa(propuesta, decision, bloque):",
             "    if False:",
             (TEST,), ("ACEPTACION PROCEDENCIA:",)),
    Mutacion("SIN AUDITORIA: el plan de la politica se firma como revision humana",
             SELLADO, "                    if hubo_persona or not hubo_politica else []",
             "                    if True else []",
             (TEST,), ("ACEPTACION AUDITORIA:",)),
    Mutacion("SIN AUDITORIA: el plan de la politica no lleva su eslabon",
             SELLADO, "                    if hubo_politica else []",
             "                    if False else []",
             (TEST,), ("ACEPTACION AUDITORIA:",)),
    Mutacion("SIN AUDITORIA: encender o apagar la politica no deja rastro",
             ALMACEN,
             "            self._audit(connection, self.AMBITO_POLITICA, {\n"
             '                "event": ("AUTO_ACCEPTANCE_POLICY_ENABLED" if activa',
             "            (lambda *_a: None)(connection, self.AMBITO_POLITICA, {\n"
             '                "event": ("AUTO_ACCEPTANCE_POLICY_ENABLED" if activa',
             (TEST_VISOR,), ("ACEPTACION AUDITORIA:",)),
    Mutacion("SIN AUDITORIA: la corrida procesada no deja acta en la cadena",
             ALMACEN,
             "            self._audit(connection, workspace, {\n"
             '                "event": "AUTO_ACCEPTANCE_RUN",',
             "            (lambda *_a: None)(connection, workspace, {\n"
             '                "event": "AUTO_ACCEPTANCE_RUN",',
             (TEST_VISOR,), ("ACEPTACION AUDITORIA:",)),
    Mutacion("APLICA LO RESERVADO: el servicio aprueba todo lo que no se descarta",
             SERVICIO, "            elif clasificacion.veredicto == politica.DESCARTAR:\n"
                       '                veredicto = "REJECT"\n'
                       "            else:\n"
                       "                continue",
             "            elif clasificacion.veredicto == politica.DESCARTAR:\n"
             '                veredicto = "REJECT"\n'
             "            else:\n"
             '                veredicto = "APPROVE"',
             (TEST_VISOR,), ("ACEPTACION RESERVADO:",)),
]


def _leer(ruta: str) -> str:
    return (REPO / ruta).read_text(encoding="utf-8")


def _limpio() -> bool:
    r = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--untracked-files=no"],
                       capture_output=True, text=True, check=True)
    return not r.stdout.strip()


def _correr(suites: tuple) -> tuple:
    r = subprocess.run(
        [sys.executable, "-m", "pytest", *suites, "-q", "-p", "no:randomly", "--no-header",
         "-p", "no:cacheprovider"],
        cwd=str(REPO), capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def _con_mutacion(m: Mutacion) -> tuple:
    original = _leer(m.fichero)
    if original.count(m.viejo) != 1:
        return 2, "ANCLA PERDIDA O AMBIGUA: el texto a mutar aparece %d veces en %s (debe ser 1)" % (
            original.count(m.viejo), m.fichero)
    (REPO / m.fichero).write_text(original.replace(m.viejo, m.nuevo, 1), encoding="utf-8")
    try:
        return _correr(m.suites)
    finally:
        subprocess.run(["git", "-C", str(REPO), "checkout", "--", m.fichero], check=True)
        if _leer(m.fichero) != original:
            raise SystemExit("RESTAURACION FALLIDA en %s: revisa el arbol a mano" % m.fichero)


def main() -> int:
    if not _limpio():
        print("ARBOL SUCIO: commitea antes (las mutaciones se revierten con git checkout --).")
        return 2
    for control in (CONTROL_NULO, CONTROL_NULO_VISOR):
        rc, salida = _con_mutacion(control)
        if rc != 0:
            print("CONTROL NULO ROJO (%s): el instrumento no sirve.\n%s" % (
                control.fichero, salida[-2000:]))
            return 2
        print("control nulo verde: %s" % control.fichero)
    fallos = 0
    for m in MUTACIONES:
        rc, salida = _con_mutacion(m)
        cazada = rc not in (0, 2) and any(p in salida for p in m.prefijos)
        print("%s  %s" % ("CAZADA " if cazada else "ESCAPA ", m.nombre))
        if not cazada:
            fallos += 1
            print("   rc=%s, esperado alguno de %s\n%s" % (rc, m.prefijos, salida[-1200:]))
    print("\n%d mutaciones, %d escapan" % (len(MUTACIONES), fallos))
    return 1 if fallos else 0


if __name__ == "__main__":
    raise SystemExit(main())
