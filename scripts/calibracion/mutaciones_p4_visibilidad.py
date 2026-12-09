#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Calibrador de P4: la visibilidad de la carpeta y la sesion de revelacion
llegan, sin perderse, desde el alta de la ingesta hasta lo que escribe el writer.

Uso (desde un arbol LIMPIO; las mutaciones se revierten con `git checkout --`):

    python3 scripts/calibracion/mutaciones_p4_visibilidad.py

Cada mutacion reintroduce UNO de los defectos que el paquete cierra --PERDER la
visibilidad en un eslabon, ASCENDERLA (lo desconocido o lo no declarado acaba
mas visible que `secret`), IGNORAR la sesion declarada o DEDUCIRLA de la
carpeta-- y exige que la suite falle con el PREFIJO propio de la causa (`P4
<CAUSA>:`), no con un `repr` de pytest. Dos controles nulos (tocar un
comentario) tienen que seguir VERDES: si no, el instrumento no sirve. Salida 0 =
todas las mutaciones cazadas con su prefijo.

TECHO: mide contra el doble del driver (motor) y contra la app real con un grafo
de mentira (panel). El efecto en un grafo real, leido con la politica real, lo
mide `viewer/tests/test_p4_visibilidad_writer_a_visor_neo4j.py` en el job
«Authz integration (Neo4j efimero)»; este calibrador no lo repite.
"""
from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

PLANNER = "data-engine/app/knowledge_v3/engine/planner.py"
EXECUTOR = "data-engine/app/knowledge_v3/writer/executor.py"
VISIBILIDAD = "data-engine/app/knowledge_v3/writer/visibility.py"
SELLADO = "data-engine/app/knowledge_v3/review_plan.py"
PIPELINE = "data-engine/app/knowledge_v3/pipeline/pipeline.py"
HANDLER = "data-engine/app/jobs/handlers/ingest_v3.py"
PANEL = "viewer/app/routers/chassis_operations.py"
APPLY = "viewer/app/services/v3_apply.py"
INGEST_CLI = "data-engine/app/knowledge_v3/pipeline/ingest_cli.py"
TEST = "data-engine/app/tests/test_p4_visibilidad_de_extremo_a_extremo.py"
TEST_PANEL = "viewer/tests/test_p4_visibilidad_y_sesion_panel.py"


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
    "CONTROL NULO (motor): tocar un comentario no cambia nada",
    PLANNER,
    "    # P4. Y la visibilidad inicial, por la misma razon: entra en la firma de la",
    "    # P4. Y la visibilidad inicial (comentario tocado), por la misma razon: entra en la firma de la",
    (TEST,), None)

CONTROL_NULO_PANEL = Mutacion(
    "CONTROL NULO (panel): tocar un comentario no cambia nada",
    PANEL,
    "    #    La sesión sólo viaja si se declaró (material de partida): el payload",
    "    #    La sesión sólo viaja si se declaró (comentario tocado): el payload",
    (TEST_PANEL,), None)

_SESION_DEL_PANEL = "        known_from_session = int(sesion_cruda)"

MUTACIONES = [
    # --- PERDER la visibilidad, eslabon a eslabon -------------------------
    Mutacion("el panel no pone la visibilidad de la carpeta en el trabajo",
             PANEL, '                "visibility": visibilidad_declarada,',
             '                "visibility": None,',
             (TEST_PANEL,), ("P4 PANEL PIERDE:",)),
    Mutacion("el handler no pasa la visibilidad al nucleo",
             HANDLER,
             '    visibility = _visibilidad_inicial(payload.get("visibility"), fuente, perfil)',
             "    visibility = None",
             (TEST,), ("P4 HANDLER PIERDE:",)),
    Mutacion("el planificador no pone la visibilidad en las operaciones",
             PLANNER, "    operations = _stampar_visibilidad(context, operations)",
             "    operations = list(operations)",
             (TEST,), ("P4 PLAN SIN VISIBILIDAD:",)),
    Mutacion("el sobre de propuestas no conserva la visibilidad",
             PIPELINE,
             "                known_from_session=self.config.known_from_session,\n"
             "                visibility=self.config.visibility,",
             "                known_from_session=self.config.known_from_session,\n"
             "                visibility=None,",
             (TEST,), ("P4 SOBRE PIERDE:",)),
    Mutacion("el sellado de la revision no pone la visibilidad en el plan",
             SELLADO, "    if contexto.get(VISIBILIDAD_KEY) is not None:\n"
                      "        extra[VISIBILIDAD_KEY]",
             "    if False:\n        extra[VISIBILIDAD_KEY]",
             (TEST,), ("P4 SELLADO PIERDE:",)),
    Mutacion("el writer ignora la visibilidad del payload",
             EXECUTOR, '    vis = nivel_inicial((op.get("payload") or {}).get("visibility"))',
             "    vis = None",
             (TEST,), ("P4 WRITER PIERDE:",)),
    # --- ASCENDER la visibilidad --------------------------------------------
    Mutacion("el handler convierte lo desconocido en visible para jugadores",
             HANDLER,
             '                    "como no declarada y se escribira `secret`", valor)\n'
             "        return None",
             '                    "como no declarada y se escribira `secret`", valor)\n'
             '        return "player"',
             (TEST,), ("P4 ASCENSO:",)),
    Mutacion("lo no declarado se escribe visible para jugadores",
             VISIBILIDAD,
             "    if valor is None:\n        return None\n"
             "    if not isinstance(valor, str) or valor not in NIVELES_INICIALES:",
             "    if valor is None:\n"
             "        return KnowledgeVisibilityV1(visibility=VisibilityLevel.PLAYER)\n"
             "    if not isinstance(valor, str) or valor not in NIVELES_INICIALES:",
             (TEST,), ("P4 DEFECTO:",)),
    Mutacion("el writer admite cualquier nivel del contrato, `deny` incluido",
             VISIBILIDAD,
             "    if not isinstance(valor, str) or valor not in NIVELES_INICIALES:\n"
             "        raise VisibilityStampError(",
             "    if not isinstance(valor, str):\n"
             "        raise VisibilityStampError(",
             (TEST,), ("P4 ASCENSO:",)),
    Mutacion("el handler se fia de la visibilidad del trabajo y no mira la ruta",
             HANDLER, "    de_la_ruta = _visibilidad_de_la_ruta(fuente, perfil)",
             "    de_la_ruta = valor",
             (TEST,), ("P4 HANDLER CONFIA:",)),
    Mutacion("PRECEDENCIA: en el motor gana el payload de la operacion a lo declarado",
             PLANNER,
             '        nuevo["payload"] = {**(op.get("payload") or {}), '
             '"visibility": context.visibility}',
             '        nuevo["payload"] = {"visibility": context.visibility, '
             '**(op.get("payload") or {})}',
             (TEST,), ("P4 PRECEDENCIA:",)),
    Mutacion("PRECEDENCIA: en el sellado gana el payload de la operacion a lo declarado",
             SELLADO, '        {**op, "payload": {**(op.get("payload") or {}), **extra}}',
             '        {**op, "payload": {**extra, **(op.get("payload") or {})}}',
             (TEST,), ("P4 PRECEDENCIA:",)),
    Mutacion("PlanContext deja de validar la visibilidad",
             PLANNER, "            if (not isinstance(self.visibility, str)\n"
                      "                    or self.visibility not in NIVELES_INICIALES):",
             "            if False:",
             (TEST,), ("P4 VALIDACION:",)),
    Mutacion("run_ingest deja de validar la visibilidad",
             INGEST_CLI, "    if visibility is not None and (\n"
                         "        not isinstance(visibility, str) or visibility not in "
                         "NIVELES_INICIALES\n    ):",
             "    if False:",
             (TEST,), ("P4 VALIDACION:",)),
    Mutacion("el catalogo plano declara su `secret` por defecto como decision",
             PANEL, "        None if ambito.regla == sources_catalog.AMBITO_PLANO.regla",
             "        ambito.visibility if ambito.regla == sources_catalog.AMBITO_PLANO.regla",
             (TEST_PANEL,), ("P4 PLANO:",)),
    # --- IGNORAR o DEDUCIR la sesion de revelacion ------------------------
    Mutacion("el panel ignora la sesion declarada y pone 0",
             PANEL, _SESION_DEL_PANEL, "        known_from_session = 0",
             (TEST_PANEL,), ("P4 SESION IGNORADA:",)),
    Mutacion("el panel deduce la sesion de la carpeta `sesion-NN`",
             PANEL, _SESION_DEL_PANEL,
             '        known_from_session = int((ambito.sesion_origen or "sesion-00")'
             '.split("-")[1])',
             (TEST_PANEL,), ("P4 SESION IGNORADA:",)),
    Mutacion("el panel encola material de partida sin sesion",
             PANEL, '        if not sesion_cruda:\n'
                    '            return _fallo("PARTIDA_SIN_SESION_DECLARADA")',
             '        if False:\n'
             '            return _fallo("PARTIDA_SIN_SESION_DECLARADA")',
             (TEST_PANEL,), ("P4 SIN SESION:",)),
    Mutacion("el handler ignora la sesion declarada y pasa 0",
             HANDLER, "            known_from_session=known_from_session,\n"
                      "            visibility=visibility,",
             "            known_from_session=0,\n"
             "            visibility=visibility,",
             (TEST,), ("P4 SESION IGNORADA:",)),
    Mutacion("el handler ya no dice que falta la sesion (sale como paquete invalido)",
             HANDLER, '        if nombre == "PipelineError" and '
                      '"PLAN_SESION_NO_DECLARADA" in str(exc):',
             "        if False:",
             (TEST,), ("P4 SIN SESION:",)),
    Mutacion("el handler descarta en silencio una sesion sin partida",
             HANDLER, "    if partida_id is None:\n"
                      '        raise IngestV3Error("SESION_DE_REVELACION_SIN_PARTIDA")',
             "    if False:\n"
             '        raise IngestV3Error("SESION_DE_REVELACION_SIN_PARTIDA")',
             (TEST,), ("P4 SESION SIN PARTIDA:",)),
    # --- P2: YA EXISTE CON OTRA VISIBILIDAD ------------------------------------
    Mutacion("el writer no distingue «ya existe con otra visibilidad»",
             EXECUTOR, "        if isinstance(previa, str) and previa and previa != pedida:",
             "        if False:",
             (TEST,), ("P4 OTRA VISIBILIDAD:",)),
    Mutacion("el apply vuelve a decir «la anadio otra ingesta» cuando es otra visibilidad",
             APPLY, '        if codigo == "EXEC_TARGET_ALREADY_EXISTS" and '
                    'detalle.get("otra_visibilidad") is True:',
             "        if False:",
             (TEST_PANEL,), ("P4 OTRA VISIBILIDAD:",)),
    Mutacion("BUCLE: se ofrece volver a preparar lo que abortara igual",
             APPLY, "        if self.causa_superseded == CAUSA_QUE_BLOQUEA_VISIBILIDAD:",
             "        if False:",
             (TEST_PANEL,), ("P4 BUCLE:",)),
    Mutacion("el sellado de la revision no pone la sesion en el plan de partida",
             SELLADO, '    if contexto.get("partida_id") is not None and '
                      "contexto.get(SESION_KEY) is not None:",
             "    if False:",
             (TEST,), ("P4 SELLADO SIN SESION:",)),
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
    for control in (CONTROL_NULO, CONTROL_NULO_PANEL):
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
