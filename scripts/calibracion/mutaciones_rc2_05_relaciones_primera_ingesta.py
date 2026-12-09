#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Calibrador de RC2-05: la primera ingesta proyecta las relaciones aprobadas.

Uso (desde un arbol LIMPIO; las mutaciones se revierten con `git checkout --`):

    python3 scripts/calibracion/mutaciones_rc2_05_relaciones_primera_ingesta.py

Cada mutacion revierte UNA garantia de la correccion y exige que la suite falle con el
PREFIJO propio de la causa (primera linea del mensaje del assert), no con un `repr` de
pytest. Un control nulo (tocar un comentario) tiene que seguir VERDE: si no, el instrumento
no sirve. Salida 0 = todas las mutaciones cazadas con su prefijo.

TECHO: la suite mide el plan sellado y su ejecucion contra un doble transaccional del writer,
no contra Neo4j (el caso real lo ejecuta el paso de CI de cobertura Neo4j real).
"""
from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

PLAN = "data-engine/app/knowledge_v3/review_plan.py"
EXECUTOR = "data-engine/app/knowledge_v3/writer/executor.py"
WRITER = "data-engine/app/knowledge_v3/writer/writer.py"
TEST = "data-engine/app/tests/test_rc2_05_relaciones_primera_ingesta.py"
VISOR_APPLY = "viewer/app/services/v3_apply.py"
VISOR_STORE = "viewer/app/services/v3_review_store.py"
VISOR_ROUTER = "viewer/app/routers/chassis_operations.py"
VISOR_FRASES = "viewer/app/panel_errors.py"
TEST_VISOR = "viewer/tests/test_rc2_05_visor_omisiones.py"


@dataclass(frozen=True)
class Mutacion:
    nombre: str
    fichero: str
    viejo: str
    nuevo: str
    suites: tuple
    #: Prefijos aceptables: el fallo tiene que contener AL MENOS UNO. `None` = control nulo.
    prefijos: tuple | None
    #: Reemplazos ADICIONALES (viejo, nuevo) en el mismo fichero, cada uno con ancla unica.
    extra: tuple = ()


CONTROL_NULO = Mutacion(
    "CONTROL NULO: tocar un comentario no cambia nada",
    PLAN,
    "# El sujeto lo crea este plan: no hay estado previo que esperar.",
    "# El sujeto lo crea este plan (comentario tocado por el calibrador).",
    (TEST,), None)

CONTROL_NULO_EXECUTOR = Mutacion(
    "CONTROL NULO (executor.py): tocar un comentario no cambia nada",
    EXECUTOR,
    "# Las entidades que ESTA ejecucion ha creado hasta aqui: es lo",
    "# Las entidades que ESTA ejecucion ha creado hasta aqui (comentario tocado): es lo",
    (TEST,), None)

CONTROL_NULO_VISOR = Mutacion(
    "CONTROL NULO (visor): tocar un comentario no cambia nada",
    VISOR_APPLY,
    "#: Un hecho NEGADO no proyecta arista y NO es una relacion aprobada que se",
    "#: Un hecho NEGADO no proyecta arista (comentario tocado) y NO es una relacion aprobada que se",
    (TEST_VISOR,), None)

_ABORTO_VIEJO = (
    "            outcome = execute_plan(driver, view, exec_ctx)\n"
    "        except WriterError as exc:\n"
    "            return self._finish(OUTCOME_ABORTED,"
)
_ABORTO_NUEVO = _ABORTO_VIEJO.replace("OUTCOME_ABORTED", "OUTCOME_APPLIED")

MUTACIONES = [
    Mutacion("se proyecta sin comprobar la aprobacion: toda alta DECLARADA ancla la arista",
             PLAN, "    en_plan = frozenset(altas_incluidas)",
             "    en_plan = frozenset(contexto.get(ALTAS_KEY) or ())",
             (TEST,), ("RC2-05 SIN APROBACION:",)),
    Mutacion("se proyecta con el alta rechazada: toda alta APROBADA ancla, la deje fuera el plan o no",
             PLAN, "    en_plan = frozenset(altas_incluidas)",
             '    en_plan = frozenset(str(a.get("entity_id")) for a in approved_entities)',
             (TEST,), ("RC2-05 ALTA RECHAZADA:",)),
    Mutacion("se resuelve por NOMBRE en vez de por la identidad del alta del plan",
             PLAN, "    objeto_nuevo = objeto in altas_del_plan",
             '    objeto_nuevo = (contexto.get(ALTAS_KEY, {}).get(objeto) or {}).get("name") in {'
             '(contexto.get(ALTAS_KEY, {}).get(a) or {}).get("name") for a in altas_del_plan}',
             (TEST,), ("RC2-05 IDENTIDAD:",)),
    Mutacion("el reintento ya no reconoce lo aplicado y lo vuelve a ejecutar",
             EXECUTOR, "                if not created:", "                if False and not created:",
             (TEST,), ("RC2-05 REINTENTO:",)),
    Mutacion("el reintento DUPLICA: ni reconoce lo aplicado ni comprueba que el nodo ya existe",
             EXECUTOR, "                if not created:", "                if False and not created:",
             (TEST,), ("RC2-05 REINTENTO DUPLICA:",),
             extra=(
                 ("        _assert_absent(tx, op, ws, entity_id, is_assertion=False)", "        pass"),
                 ("        _assert_absent(tx, op, ws, assertion_id, is_assertion=True)", "        pass"),
             )),
    Mutacion("el fallo parcial se reporta como exito",
             WRITER, _ABORTO_VIEJO, _ABORTO_NUEVO,
             (TEST,), ("RC2-05 EXITO FALSO:",)),
    Mutacion("se cruza de ambito: un alta que la corrida no declara tambien se crea",
             PLAN, "        declarada = declaradas.get(entity_id)",
             "        declarada = declaradas.get(entity_id) or {}",
             (TEST,), ("RC2-05 AMBITO:",)),
    Mutacion("H3: un alta que salio no-op vuelve a anclar una arista nueva sin control optimista",
             EXECUTOR, "            if target not in creadas_aqui:", "            if False:",
             (TEST,), ("RC2-05 ANCLA NO CREADA AQUI:",)),
    Mutacion("H13: un extremo nuevo cuya alta no entra vuelve a decirse `sin ancla`",
             PLAN, "        if any(a is None and e in declaradas for e, a in existentes):",
             "        if False:",
             (TEST,), ("RC2-05 CODIGO DISTINCION:",)),
    Mutacion("H13: la falta de ancla se dice siempre como alta que no entra",
             PLAN, "        if any(a is None and e in declaradas for e, a in existentes):",
             "        if any(a is None for e, a in existentes):",
             (TEST,), ("RC2-05 CODIGO DISTINCION:",)),
    Mutacion("H13: el sujeto que ya existe pierde su control optimista si el objeto es nuevo",
             PLAN, "    if sujeto_nuevo:\n        # El sujeto lo crea este plan",
             "    if sujeto_nuevo or objeto_nuevo:\n        # El sujeto lo crea este plan",
             # Lo caza ANTES el validador del contrato congelado (un PROJECT_RELATION sobre algo
             # existente sin version/hash esperados no sella): es la misma causa, dicha por una
             # barrera mas profunda, y se acepta su mensaje ademas del prefijo propio.
             (TEST,), ("RC2-05 CONTROL OPTIMISTA:", "modifica algo existente sin expected_version")),
    Mutacion("H13: el plan sin altas deja de ser identico (estado esperado siempre WOULD_CREATE)",
             PLAN, '"WOULD_CREATE" if (sujeto_nuevo or objeto_nuevo) else "WOULD_UPDATE"',
             '"WOULD_CREATE"',
             (TEST,), ("RC2-05 PLAN MOVIDO:",)),
    Mutacion("H3: `creadas_aqui` cuenta tambien las altas que salieron no-op",
             EXECUTOR,
             '                    a.target_id for a in pending if a.operation_type == "CREATE_ENTITY"',
             '                    o.get("target_entity_id") for o in view.mutation_operations'
             ' if o["operation_type"] == "CREATE_ENTITY"',
             (TEST,), ("RC2-05 ANCLA NO CREADA AQUI:",)),
    Mutacion("N3: un hecho negado se cuenta como relacion aprobada que no se anade",
             VISOR_APPLY, '        if fila.get("code") == CODIGO_HECHO_NEGADO:', "        if False:",
             (TEST_VISOR,), ("RC2-05 N3 NEGADO:",)),
    Mutacion("N3: la omision deja de identificar el predicado de la relacion",
             VISOR_APPLY, '        "predicado": str(cuerpo.get("predicate") or ""),',
             '        "predicado": "",',
             (TEST_VISOR,), ("RC2-05 N3 RELACION:",)),
    Mutacion("H7: el apply con relaciones fuera deja de dejar su nota",
             VISOR_APPLY, '    if sin_proyectar and "APPLY_RELATIONS_NOT_PROJECTED" not in notas:',
             "    if False:",
             (TEST_VISOR,), ("RC2-05 H7 NOTA:",)),
    Mutacion("N3: el evento de auditoria no distingue aplicado con omisiones",
             VISOR_STORE, '                    evento["projections_omitted"] = len(omitidas)',
             "                    pass",
             (TEST_VISOR,), ("RC2-05 N3 AUDITORIA:",)),
    Mutacion("N6: un almacen anterior ya no migra la columna nueva",
             VISOR_STORE, '        ("sealed_plans", "projections_omitted_json", "TEXT"),', "",
             (TEST_VISOR,), ("RC2-05 MIGRACION:",)),
    Mutacion("N4: EXEC_TARGET_ALREADY_EXISTS vuelve a salir como rechazo generico",
             VISOR_APPLY, '    "EXEC_TARGET_ALREADY_EXISTS": "APPLY_REJECTED_YA_EXISTE",', "",
             (TEST_VISOR,), ("RC2-05 N4 RECHAZO:",)),
    Mutacion("N4: el plan superseded por entidad existente deja de decirlo",
             VISOR_APPLY, "            if isinstance(notas, list) and nota in notas:",
             "            if False:",
             (TEST_VISOR,), ("RC2-05 N4 SUPERSEDED:",)),
    Mutacion("N4: la pantalla vuelve a ofrecer preparar de nuevo lo que aborta igual",
             VISOR_APPLY, "        if self.causa_superseded == CAUSA_QUE_BLOQUEA:",
             "        if False:",
             (TEST_VISOR,), ("RC2-05 N8 BLOQUEO:",)),
    Mutacion("N8: el bloqueo del boton pasa a la afirmacion repetida (que SI se puede reintentar)",
             VISOR_APPLY, 'CAUSA_QUE_BLOQUEA = "PLAN_SUPERSEDED_YA_EXISTE"',
             'CAUSA_QUE_BLOQUEA = "PLAN_SUPERSEDED_AFIRMACION_YA_EXISTE"',
             (TEST_VISOR,), ("RC2-05 N8 BLOQUEO:",)),
    Mutacion("N8: una afirmacion repetida se trata como cualquier otro rechazo (sin su causa)",
             VISOR_APPLY,
             '        elif codigo == "EXEC_TARGET_ALREADY_EXISTS" and tipo == "CREATE_ASSERTION":',
             "        elif False:",
             (TEST_VISOR,), ("RC2-05 N8 CLASE:",)),
    Mutacion("N8: cambiar una decision ya no levanta el bloqueo del boton",
             VISOR_APPLY, "            if decisiones_cambiaron(ultimo, decision_ids):",
             "            if False:",
             (TEST_VISOR,), ("RC2-05 N8 LEVANTA:",)),
    Mutacion("N8: la pantalla deja de decir CUAL propuesta choco",
             VISOR_APPLY, '                    if culpable and str(p.get("proposal_id")) == culpable:',
             "                    if False:",
             (TEST_VISOR,), ("RC2-05 N8 CULPABLE:",)),
    Mutacion("N8: la propuesta culpable deja de identificarse por la decision del motor",
             VISOR_APPLY,
             '            if isinstance(decision, dict) and decision.get("decision_id") == decision_id:',
             "            if False:",
             (TEST_VISOR,), ("RC2-05 N8 CULPABLE:",)),
    Mutacion("N9: el ancla no creada aqui vuelve a explicarse como un alta repetida",
             VISOR_APPLY,
             '    "EXEC_ANCHOR_NOT_CREATED_HERE": "APPLY_REJECTED_ANCLA_YA_APLICADA",',
             '    "EXEC_ANCHOR_NOT_CREATED_HERE": "APPLY_REJECTED_YA_EXISTE",',
             (TEST_VISOR,), ("RC2-05 N9 ANCLA:",)),
    Mutacion("N8: el texto de la afirmacion repetida vuelve a mandar a quien administra",
             VISOR_FRASES,
             '        "escrito nada. Rechaza esa propuesta y vuelve a preparar lo demas.",',
             '        "escrito nada. Avisa a quien administra el servicio.",',
             (TEST_VISOR,), ("RC2-05 N8 TEXTO:",)),
    Mutacion("N11: aparece un camino con nombre de revocar un alta",
             VISOR_STORE,
             "    def entity_altas_aprobadas(self, *, workspace: str, job_id: str) -> list[dict[str, Any]]:",
             "    def revocar_alta(self):\n        return None\n\n"
             "    def entity_altas_aprobadas(self, *, workspace: str, job_id: str) -> list[dict[str, Any]]:",
             (TEST_VISOR,), ("RC2-05 IRREVOCABLE:",)),
    Mutacion("N3: el acuse de exito parcial se pinta como exito pleno",
             VISOR_ROUTER, '            return {"tipo": "aviso" if codigo in ACUSES_DE_AVISO else "ok",',
             '            return {"tipo": "ok",',
             (TEST_VISOR,), ("RC2-05 N3 TIPO:",)),
    Mutacion("H7: el sellado deja de persistir las relaciones omitidas",
             VISOR_APPLY, "                    if omisiones else None", "                    if False else None",
             (TEST_VISOR,), ("RC2-05 OMISION MUDA:",)),
    Mutacion("H14: el acuse deja de distinguir la causa `alta que no entra`",
             VISOR_ROUTER, '                if codigos == {"PROJECTION_ALTA_NOT_IN_PLAN"}',
             "                if False",
             (TEST_VISOR,), ("RC2-05 ACUSE GENERICO:",)),
    Mutacion("N2: el acuse vuelve a aconsejar aprobar sin advertir del alta que ya existe",
             VISOR_ROUTER,
             '"conocimiento por otra ingesta anterior, NO la apruebes aquí: darla de "',
             '"conocimiento por otra ingesta anterior, apruébala aquí: darla de "',
             (TEST_VISOR,), ("RC2-05 ACUSE GENERICO:",)),
    Mutacion("N4: el log deja de decir que operacion choco con lo que ya existia",
             VISOR_APPLY,
             '        if codigo in CONFLICTOS_DE_ENTIDAD and isinstance(detalle.get("operation_id"), str):',
             "        if False:",
             (TEST_VISOR,), ("RC2-05 N4 LOG:",)),
    Mutacion("la arista deja de ir por detras de su alta",
             PLAN, "    if ancladas_en_plan:", "    if False:",
             (TEST,), ("RC2-05 ORDEN:",)),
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
    mutado = original
    for viejo, nuevo in ((m.viejo, m.nuevo), *m.extra):
        if mutado.count(viejo) != 1:
            return 2, "ANCLA PERDIDA O AMBIGUA: el texto a mutar aparece %d veces en %s (debe ser 1)" % (
                mutado.count(viejo), m.fichero)
        mutado = mutado.replace(viejo, nuevo, 1)
    (REPO / m.fichero).write_text(mutado, encoding="utf-8")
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
    for control in (CONTROL_NULO, CONTROL_NULO_EXECUTOR, CONTROL_NULO_VISOR):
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
