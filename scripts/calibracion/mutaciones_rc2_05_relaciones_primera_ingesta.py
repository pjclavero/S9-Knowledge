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

#301 (prefijo `RC2-05B`): el sellado lee el grafo. Los mutantes del motor corren el modulo
del motor entero; los del visor, la prueba concreta que tiene que ponerse roja (`_v`), porque
el modulo del visor ingiere varias veces por el panel. Lo que solo enrojece contra Neo4j real
(ambito evaluado por el servidor, sesion de lectura que no escribe, carrera real, notas y acuse
del APPLY parcial) NO esta aqui: lo sostienen los casos gateados de la CI.
"""
from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

PLAN = "data-engine/app/knowledge_v3/review_plan.py"
CYPHER = "data-engine/app/knowledge_v3/writer/cypher.py"
EXECUTOR = "data-engine/app/knowledge_v3/writer/executor.py"
WRITER = "data-engine/app/knowledge_v3/writer/writer.py"
TEST = "data-engine/app/tests/test_rc2_05_relaciones_primera_ingesta.py"
VISOR_APPLY = "viewer/app/services/v3_apply.py"
VISOR_STORE = "viewer/app/services/v3_review_store.py"
VISOR_ROUTER = "viewer/app/routers/chassis_operations.py"
VISOR_FRASES = "viewer/app/panel_errors.py"
TEST_VISOR = "viewer/tests/test_rc2_05_visor_omisiones.py"


def _v(prueba: str) -> str:
    """UNA prueba del modulo del visor (#301). La suite entera ingiere varias
    veces por el panel; acotar al caso que tiene que ponerse rojo mantiene el
    calibrador dentro del tiempo del job sin aflojar la exigencia del prefijo."""
    return f"{TEST_VISOR}::{prueba}"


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
    # #301: el alta que ya existia YA NO bloquea preparar (preparar lee el grafo
    # y es el remedio). El mutante devuelve el bloqueo a todo `superseded`.
    Mutacion("#301: tras un alta que ya existia vuelve el bloqueo de preparar",
             VISOR_APPLY,
             '        return self.estado in ("sin_plan", "superseded") and self.aprobadas > 0',
             '        return self.estado in ("sin_plan",) and self.aprobadas > 0',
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
    Mutacion("N2/#301: el acuse deja de decir que pasa con un alta que ya existe y su accion",
             VISOR_ROUTER,
             '"vez: esa misma pantalla te ofrecerá «Usar la entidad que ya existe». Lo demás "',
             '"vez. Lo demás "',
             (TEST_VISOR,), ("RC2-05 ACUSE GENERICO:",)),
    Mutacion("N4: el log deja de decir que operacion choco con lo que ya existia",
             VISOR_APPLY,
             '        if codigo in CONFLICTOS_DE_ENTIDAD and isinstance(detalle.get("operation_id"), str):',
             "        if False:",
             (TEST_VISOR,), ("RC2-05 N4 LOG:",)),
    Mutacion("la arista deja de ir por detras de su alta",
             PLAN, "    if ancladas_en_plan:", "    if False:",
             (TEST,), ("RC2-05 ORDEN:",)),

    # -------------------------------------------------------------------
    # #301: el sellado lee el grafo (entidades que ya existen, varias
    # fuentes, relaciones sobre lo creado, carreras, resultados veraces)
    # -------------------------------------------------------------------
    Mutacion("#301: el sellado ignora lo que leyo del grafo (vuelve a crear lo que ya esta)",
             PLAN, "    observado = observed_entities is not None",
             "    observado = False",
             (TEST,), ("RC2-05B ALTA EXISTENTE:",)),
    Mutacion("#301: un alta que ya existe se vuelve a crear",
             PLAN, "        if existente is not None:", "        if False:",
             (TEST,), ("RC2-05B ALTA EXISTENTE:",)),
    Mutacion("#301: OTRA corrida cuenta como consentimiento para enlazar",
             PLAN, "        consentida = origen == ORIGIN_THIS_RUN or enlazada",
             "        consentida = True",
             (TEST,), ("RC2-05B CONSENTIMIENTO:",)),
    Mutacion("#301: lo que creo ESTA corrida no se reconoce como suyo (N1)",
             PLAN,
             "        origen = ORIGIN_THIS_RUN if escrito_por and escrito_por in propias else ORIGIN_ELSEWHERE",
             "        origen = ORIGIN_ELSEWHERE",
             (TEST,), ("RC2-05B N1:",)),
    Mutacion("#301: lo creado por esta corrida no se ancla en lo leido al sellar",
             PLAN,
             "            anclas[entity_id] = {\n"
             '                "version": vista.get("version"),',
             "            anclas[entity_id] = {\n"
             '                "version": 0,',
             (TEST,), ("RC2-05B VERSION AL SELLAR:",)),
    Mutacion("#301 (ronda 2): se refresca lo observado al ingerir y se pierde la deriva",
             PLAN,
             '        if entity_id in anclas and not anclas[entity_id].get("pending_creation"):\n'
             "            continue",
             '        if entity_id in anclas and not anclas[entity_id].get("pending_creation"):\n'
             '            anclas[entity_id]["version"] = observacion[entity_id].get("version")\n'
             "            continue",
             (TEST,), ("RC2-05B DERIVA:",)),
    Mutacion("#301: los bloqueos de lo leido no se miran al proyectar",
             PLAN, "        if bloqueos and extremo in bloqueos:", "        if False:",
             (TEST,), ("RC2-05B CONSENTIMIENTO:",)),
    Mutacion("#301: la lectura del sellado deja de acotar por ambito (Cypher)",
             CYPHER, "        f\"WHERE n.entity_id IN $ids AND {_visible_predicate('n', partida_id)} \"",
             '        "WHERE n.entity_id IN $ids "',
             (TEST,), ("RC2-05B AMBITO CYPHER:",)),
    Mutacion("#301: la carrera entre dos APPLY se dice como fallo del grafo (al crear)",
             EXECUTOR,
             "    if exc.code == codes.EXEC_DRIVER_FAILURE and _es_restriccion_violada(exc):",
             "    if False:",
             (TEST,), ("RC2-05B CARRERA:",)),
    Mutacion("#301: la carrera entre dos APPLY se dice como fallo del grafo (al confirmar)",
             EXECUTOR, "                if _es_restriccion_violada(exc):", "                if False:",
             (TEST,), ("RC2-05B CARRERA:",)),
    Mutacion("#301: si el grafo no contesta al leer, se sella igual",
             VISOR_APPLY,
             '            raise ApplyError("SEAL_GRAPH_UNAVAILABLE", "leer: " + type(exc).__name__) from exc',
             "            return {}",
             (_v("test_301_si_el_grafo_no_contesta_no_se_sella_y_se_dice"),), ("RC2-05B GRAFO CAIDO:",)),
    Mutacion("#301: si no se puede abrir la conexion, se sella igual",
             VISOR_APPLY,
             '            raise ApplyError("SEAL_GRAPH_UNAVAILABLE", "abrir: " + type(exc).__name__) from exc',
             "            return {}",
             (_v("test_301_si_el_grafo_no_contesta_no_se_sella_y_se_dice"),), ("RC2-05B GRAFO CAIDO:",)),
    Mutacion("#301: el visor no vuelve a comprobar el ambito de lo leido",
             VISOR_APPLY,
             '            if fila.get("workspace") != workspace or fila.get("partida_id") not in permitidas:',
             "            if False:",
             (_v("test_301_lo_que_esta_fuera_del_ambito_no_se_revela_al_sellar"),), ("RC2-05B ORACULO:",)),
    Mutacion("#301: la lectura del sellado se abre en modo escritura",
             VISOR_APPLY, 'ACCESO_LECTURA = "READ"', 'ACCESO_LECTURA = "WRITE"',
             (_v("test_301_el_sellado_lee_una_vez_en_modo_lectura_y_con_su_consulta"),), ("RC2-05B SOLO LECTURA:",)),
    Mutacion("#301: el visor no le pasa al sellado los enlaces aprobados",
             VISOR_APPLY, "                linked_entities=enlaces,",
             "                linked_entities=[],",
             (_v("test_301_un_alta_que_ya_existe_se_dice_y_se_resuelve_con_la_accion_real"),), ("RC2-05B ENLACE:",)),
    Mutacion("#301: el visor no le pasa al sellado los planes de esta corrida",
             VISOR_APPLY, "                own_plan_hashes=propios,",
             "                own_plan_hashes=[],",
             (_v("test_301_lo_que_creo_esta_misma_ingesta_se_reconoce_al_preparar_de_nuevo"),), ("RC2-05B N1:",)),
    Mutacion("#301: se aprueba usar una entidad que el sellado no vio",
             VISOR_APPLY, '        if elegida is None:\n            raise ApplyError("ENLACE_DESCONOCIDO")',
             '        if False:\n            raise ApplyError("ENLACE_DESCONOCIDO")',
             (_v("test_301_el_enlace_solo_acepta_lo_que_el_sellado_vio"),), ("RC2-05B ENLACE:",)),
    Mutacion("#301: aprobar un enlace no invalida lo preparado",
             VISOR_STORE,
             "                (workspace, job_id, entity_id, approved_by, approved_at),\n"
             "            )\n"
             "            cursor = connection.execute(\n"
             '                """UPDATE sealed_plans SET state=?\n'
             '                   WHERE workspace=? AND job_id=? AND state=?""",\n'
             "                (self.ESTADO_SUPERSEDIDO, workspace, job_id, self.ESTADO_SELLADO),",
             "                (workspace, job_id, entity_id, approved_by, approved_at),\n"
             "            )\n"
             "            cursor = connection.execute(\n"
             '                """UPDATE sealed_plans SET state=?\n'
             '                   WHERE workspace=? AND job_id=? AND state=?""",\n'
             "                (self.ESTADO_SELLADO, workspace, job_id, self.ESTADO_SELLADO),",
             (_v("test_301_aprobar_un_enlace_invalida_lo_preparado_queda_auditado_y_el_sellado_lo_vigila"),), ("RC2-05B GUARDA ENLACES:",)),
    Mutacion("#301: el sellado no vigila que los enlaces no cambien mientras se compone",
             VISOR_STORE, "            if expected_link_ids is not None:", "            if False:",
             (_v("test_301_aprobar_un_enlace_invalida_lo_preparado_queda_auditado_y_el_sellado_lo_vigila"),), ("RC2-05B GUARDA ENLACES:",)),
    Mutacion("#301: la auditoria del sellado calla lo que ya existia",
             VISOR_STORE, '            if existentes:\n                evento["existing_entities"]',
             '            if False:\n                evento["existing_entities"]',
             (_v("test_301_la_auditoria_dice_que_ya_existia_y_que_altas_no_entraron"),), ("RC2-05B AUDITORIA:",)),
    Mutacion("#301: la auditoria del APPLY calla las altas que no entraron",
             VISOR_STORE, '                    evento["altas_omitted"] = altas',
             "                    pass",
             (_v("test_301_la_auditoria_dice_que_ya_existia_y_que_altas_no_entraron"),), ("RC2-05B AUDITORIA:",)),
    Mutacion("#301: tras aplicar no se ofrece preparar lo nuevo (N1)",
             VISOR_APPLY, "            return self.ampliable and self.aprobadas > 0",
             "            return False",
             (_v("test_301_aplicado_con_una_decision_nueva_vuelve_a_ofrecer_preparar"),), ("RC2-05B AMPLIABLE:",)),
    Mutacion("#301: lo aprobado despues de aplicar no se detecta como nuevo",
             VISOR_APPLY,
             "    return bool(\n        {str(d) for d in decisiones if d} - set(insumos.get(\"decisiones\") or ())",
             "    return False and bool(\n        {str(d) for d in decisiones if d} - set(insumos.get(\"decisiones\") or ())",
             (_v("test_301_aplicado_con_una_decision_nueva_vuelve_a_ofrecer_preparar"),), ("RC2-05B AMPLIABLE:",)),
    Mutacion("#301: el acuse no distingue que lo que falta es aprobar el enlace",
             VISOR_ROUTER,
             "        if (faltan_altas or faltan_aristas) and causas <= CODIGOS_DE_ENLACE_PENDIENTE:",
             "        if False:",
             (_v("test_301_un_alta_que_ya_existe_se_dice_y_se_resuelve_con_la_accion_real"),), ("RC2-05B ALTA EXISTENTE:",)),

    # #301 (ronda 2): el bucle, el limite de tiempo y el ambito de los enlaces.
    Mutacion("#301 (ronda 2): la pantalla vuelve a ofrecer preparar lo que choca con algo invisible",
             VISOR_APPLY, "        if self.causa_superseded == CAUSA_QUE_BLOQUEA:",
             "        if False:",
             (_v("test_301_un_alta_que_choca_con_algo_que_preparar_no_ve_bloquea_y_dice_el_remedio"),),
             ("RC2-05B BUCLE:",)),
    Mutacion("#301 (ronda 2): el servidor vuelve a sellar lo que choca con algo invisible",
             VISOR_APPLY, "            and causa_de_superseded(anterior) == CAUSA_QUE_BLOQUEA",
             "            and False",
             (_v("test_301_un_alta_que_choca_con_algo_que_preparar_no_ve_bloquea_y_dice_el_remedio"),),
             ("RC2-05B BUCLE:",)),
    Mutacion("#301 (ronda 2): tras el aborto se da por visible lo que preparar no veria",
             VISOR_APPLY, "        return str(entity_id) in vistas", "        return True",
             (_v("test_301_tras_el_aborto_se_mira_si_preparar_veria_la_entidad"),),
             ("RC2-05B BUCLE:",)),
    Mutacion("#301 (ronda 2): la lectura del sellado va sin limite de tiempo",
             VISOR_APPLY,
             "            limitada = _consulta_con_limite(consulta.cypher, _limite_de_lectura())",
             "            limitada = consulta.cypher",
             (_v("test_301_el_sellado_lee_una_vez_en_modo_lectura_y_con_su_consulta"),),
             ("RC2-05B LIMITE:",)),
    Mutacion("#301 (ronda 2): las entidades existentes no se acotan por ambito",
             VISOR_APPLY, "                and permitido.allows(propuesta)", "                and True",
             (_v("test_301_las_entidades_existentes_se_acotan_por_ambito"),), ("RC2-05B AMBITO:",)),
    Mutacion("#301 (ronda 2): el recuento de pendientes de enlace no se acota por ambito",
             VISOR_APPLY,
             "                1 for e in self.existentes(workspace=workspace, job_id=job_id, scope=scope)",
             "                1 for e in self.existentes(workspace=workspace, job_id=job_id, scope=None)",
             (_v("test_301_las_entidades_existentes_se_acotan_por_ambito"),), ("RC2-05B AMBITO:",)),
    Mutacion("#301 (ronda 2): se aprueba usar como ajena una entidad de esta ingesta",
             VISOR_APPLY, '             and e["origen"] == "otra"),', "             and True),",
             (_v("test_301_solo_se_enlaza_lo_de_otro_origen_y_al_alcance"),), ("RC2-05B ENLACE:",)),

    # #301 con VARIOS JUEGOS (M-1): el juego de la lectura del sellado, el
    # alcance del gestor en las acciones del panel y la regla N-4 en el enlace.
    # Lo que solo se ve con dos juegos en un Neo4j real (la entidad de otro
    # juego ni se ofrece ni se enlaza; el sellado de B no lee A) lo sostienen
    # los casos `test_rc2_05b_varios_juegos_*` del paso de cobertura Neo4j real.
    Mutacion("#301 varios juegos: la lectura del sellado acepta el juego que diga lo aprobado",
             VISOR_APPLY, "        if juego is not None and workspace != juego:",
             "        if False:",
             (_v("test_301_varios_juegos_el_sellado_lee_solo_el_juego_de_la_corrida"),),
             ("RC2-05B VARIOS JUEGOS:",)),
    Mutacion("#301 varios juegos: el sellado no le dice a la lectura cual es el juego de la corrida",
             VISOR_APPLY,
             "            review_plan_mod.observation_request(aprobadas, job_id, altas_aprobadas),\n"
             "            juego=workspace,\n",
             "            review_plan_mod.observation_request(aprobadas, job_id, altas_aprobadas),\n",
             (_v("test_301_varios_juegos_el_sellado_lee_solo_el_juego_de_la_corrida"),),
             ("RC2-05B VARIOS JUEGOS:",)),
    Mutacion("#301 varios juegos: las acciones del panel no exigen el alcance del gestor",
             VISOR_ROUTER, "    if not _al_alcance_del_gestor(\n",
             "    if False and not _al_alcance_del_gestor(\n",
             (_v("test_301_varios_juegos_un_gestor_fuera_de_su_juego_recibe_403"),),
             ("RC2-05B VARIOS JUEGOS:",)),
    Mutacion("#301 varios juegos: usar una entidad existente se salta la regla N-4",
             VISOR_ROUTER, "    if not juegos.admite_sellar_y_aplicar(workspace):\n",
             "    if False:\n",
             (_v("test_301_varios_juegos_el_enlace_pasa_por_la_regla_n4"),),
             ("RC2-05B VARIOS JUEGOS:",)),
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
