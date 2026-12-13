# -*- coding: utf-8 -*-
"""Mando de operador que EJECUTA un documento de rollback.

POR QUE EXISTE
--------------
La libreria sabia revertir (`rollback_provenance.execute_rollback`) y ningun
mando la exponia. Medido por un supervisor independiente usando el producto
como operador: llego hasta el `apply`, la procedencia se creo de verdad, y para
deshacerla tuvo que escribir Python contra la libreria. El unico mando vecino
--`--forget-applied-keys`-- dice literalmente que «no toca el grafo». Es decir:
**el producto aplicaba y no podia revertir por la ruta de operador.**

Esto lo cierra:

    # aplicar (ya existia) -- genera el documento de rollback
    python -m knowledge_v3.writer.cli plan.json ... --apply \\
        --rollback-out rollback.json

    # revertir (esto) -- lo ejecuta de verdad
    S9K_ALLOW_REAL_INGEST=1 S9K_WRITER_WORKSPACE=leyenda \\
    python -m knowledge_v3.writer.cli_rollback rollback.json \\
        --workspace leyenda --operator pjc --execute \\
        --audit-log /var/log/s9k/rollback.jsonl \\
        --neo4j-uri "$S9K_NEO4J_URI" --neo4j-user neo4j \\
        --neo4j-password-file /etc/s9k/neo4j.pass

`--operator` y `--audit-log` son OBLIGATORIOS con `--execute`: la reversion
borra, y sin operador ni rastro no se borra. Ver `authorize`.

LAS MISMAS REGLAS QUE EL APPLY, SIN AFLOJAR NINGUNA
---------------------------------------------------
* **El secreto nunca por `argv`.** Se declara el CAMINO de un fichero 0600
  (o `-` para stdin) y lo lee `driver_neo4j.read_secret`, que comprueba los
  permisos ANTES de leer (y si no sirve, `CLI_SECRET_FILE_UNUSABLE`). No hay
  opcion que acepte la contrasena.
* **Conexion explicita o nada.** Sin URI/usuario/fichero, `--execute` falla
  CERRADO con `CLI_DRIVER_CONFIG_MISSING`; no se degrada a simulacion, que seria
  decirle «ok» a quien pidio borrar.
* **Autorizacion de operador declarada.** Las MISMAS dos declaraciones que el
  APPLY: `S9K_ALLOW_REAL_INGEST=1` y `S9K_WRITER_WORKSPACE` coincidiendo con
  `--workspace`. No es un gate nuevo: son las declaraciones del gate existente,
  exigidas tambien para la operacion inversa (que borra, y por tanto no puede
  pedir menos que la que escribe).
* **Ambito fail-closed.** No se decide aqui: cada instruccion pasa por
  `rollback.scope_clause`, que es la unica definicion del filtro en todo el
  camino de recuperacion. Ambito ausente o malformado -> la instruccion NO se
  ejecuta y sale como no revertida, y el desenlace deja de ser limpio.

EL DESENLACE NO ES UNA FRASE INDEPENDIENTE
------------------------------------------
La linea humana y el codigo de salida se derivan del MISMO objeto
(`RollbackReport`): si quedan RESIDUOS de esta operacion o instrucciones no
reconstruibles, no hay forma de imprimir «revertido» ni de salir con 0. La
regla es literal, y los numeros salen de la tabla UNICA del producto
(`writer.exit_codes`, equipo 4C): este mando ya no tiene tabla propia.

QUE ES UN RESIDUO, Y QUE NO (equipo 6B)
---------------------------------------
    PX       = elementos propiedad del apply X
    SHARED   = elementos de PX que siguen sostenidos por estado vivo
    RESIDUE  = elementos de PX que DEBERIAN haber desaparecido
               y siguen presentes

    rollback limpio  <=>  RESIDUE == vacio

NO es «veo nodos de procedencia -> esta sucio». Una `V3Source` o una
`V3Evidence` compartida PUEDE y DEBE sobrevivir, y se declara en `retained`.
Lo que otro apply dejo en el ambito se ve en `observations` y NO decide este
desenlace. Antes ambas cosas contaban como residuo, asi que un rollback EXACTO
--grafo identico al estado previo-- salia `rc=1` en cuanto la base tenia una
fuente navegable: un runner no podia distinguirlo de uno sucio.

    ROLLED_BACK (nada pendiente)  -> rc = 0  (EXIT_OK)
    DRY_RUN valido                -> rc = 0  (EXIT_OK)
    UNEXPECTED_RESIDUE            -> rc = 1  (EXIT_OUTCOME_NOT_OK)
    NO_OPERATOR                   -> rc = 1  (EXIT_OUTCOME_NOT_OK)
    NO_AUDIT                      -> rc = 1  (EXIT_OUTCOME_NOT_OK)
    BLOCKED (sin autorizacion)    -> rc = 1  (EXIT_OUTCOME_NOT_OK)
    ERROR                         -> rc = 1  (EXIT_OUTCOME_NOT_OK)

Los tres nombres del medio los acordo el equipo 5C, que los dejo previstos en
su tabla antes de que existieran. NO hace falta tocar `exit_codes` para que
salgan mal: `ROLLBACK_OUTCOMES_OK` es lista blanca y falla CERRADO.

`2` (EXIT_USAGE) queda para argparse, igual que en `pipeline.ingest_cli`.

Las versiones previas de este mando usaban `3` para INCOMPLETE y `4` para
BLOCKED. Chocaban con la tabla del producto, donde `3` ya significa «altas sin
aprobar»: se adoptan los numeros de la tabla y NO se renumera nada de ella.
INCOMPLETE y BLOCKED dejan de distinguirse por el `rc`; se distinguen por el
campo `code` del acta, que no ha cambiado.

Ejecutarlo DOS VECES es seguro: la segunda pasada no encuentra nada que borrar,
no inventa un exito falso y no corrompe --las consultas son borrados por clave
durable, que sobre un grafo ya limpio devuelven cero filas.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Callable, Optional

from ..driver_neo4j import (
    ENV_DATABASE,
    ENV_PASSWORD_FILE,
    ENV_URI,
    ENV_USER,
    DriverConfigError,
    build_driver_factory,
    resolve_config,
)
from . import codes, exit_codes
from . import cypher as cypher_mod
from .audit import AuditRecord, JsonlAuditSink
from .gate import ENV_ALLOW_REAL_INGEST, ENV_WRITER_WORKSPACE, _OPERATOR_ID
from .apply_identity import APPLY_ID_FIELD
from .ownership_identity import OWNERSHIP_ID_FIELD
from .rollback import (
    ACTION_DELETE_NODE,
    ACTION_DELETE_RELATIONSHIP,
    ACTION_FORGET_APPLIED,
    RollbackDocument,
    RollbackInstruction,
    scope_clause,
)
from .provenance import REL_HAS_OBJECT, REL_HAS_SUBJECT
from .rollback_provenance import RollbackReport, execute_rollback

#: Desenlaces. Misma familia de nombres que el writer, misma disciplina.
OUTCOME_DRY_RUN = "DRY_RUN"
OUTCOME_ROLLED_BACK = "ROLLED_BACK"
OUTCOME_INCOMPLETE = "INCOMPLETE"
OUTCOME_BLOCKED = "BLOCKED"
OUTCOME_ERROR = "ERROR"

# --- Desenlaces NUEVOS del bloque 5B ---------------------------------------
# Nombres acordados con el equipo 5C, que los dejo previstos en su tabla
# (`exit_codes`, comentario de `RUN_OUTCOMES_OK`) antes de que existieran. Se
# adoptan tal cual para que no vuelva a pasar lo de la tanda anterior, cuando
# dos equipos eligieron codigos distintos para lo mismo y hubo que unificarlos
# en la integracion.
#
# NO hace falta tocar el modulo del 5C para que salgan mal: su
# `exit_code_for_rollback` es una LISTA BLANCA (`ROLLBACK_OUTCOMES_OK`) y falla
# CERRADO, asi que cualquier desenlace que no este en ella sale `!= 0` por
# omision. Se comprueba en las pruebas en vez de darlo por supuesto.

# INTEGRACION tanda 5 -- RESPUESTA A LA PREGUNTA DE 5B (donde viven las frases)
# ---------------------------------------------------------------------------
# Estos tres nombres, y las frases fijas que les corresponden, ya NO se
# definen aqui: viven junto a `ROLLBACK_OUTCOMES_OK` y `exit_code_for_rollback`
# en `writer.exit_codes`, que es donde la tabla de `rc` de la reversion ya
# estaba. Antes el vocabulario del rollback estaba PARTIDO -- `rc` alli,
# nombres y frases aqui --, asi que dar de alta un desenlace obligaba a tocar
# dos ficheros y olvidar uno producia un desenlace con `rc` pero sin frase (o
# al reves). Se importan para que sigan siendo API de este mando: quien hacia
# `cli_rollback.OUTCOME_NO_OPERATOR` lo sigue teniendo, pero hay UN solo sitio
# donde darlos de alta. Ver el bloque de `exit_codes` para el razonamiento.
OUTCOME_NO_OPERATOR = exit_codes.ROLLBACK_NO_OPERATOR
OUTCOME_NO_AUDIT = exit_codes.ROLLBACK_NO_AUDIT
OUTCOME_UNEXPECTED_RESIDUE = exit_codes.ROLLBACK_UNEXPECTED_RESIDUE

# Los `rc` NO se deciden aqui: los da la tabla UNICA del producto
# (`writer.exit_codes`, equipo 4C). Estos nombres se conservan porque son API
# de este mando y hay pruebas que los usan, pero ahora son ALIAS de la tabla,
# no numeros propios. Ver `exit_codes.exit_code_for_rollback` para el mapeo y
# para la consecuencia declarada de unificar (INCOMPLETE y BLOCKED comparten
# `rc`; se distinguen por el campo `code` del acta, que no ha cambiado).
RC_OK = exit_codes.EXIT_OK
RC_ERROR = exit_codes.EXIT_OUTCOME_NOT_OK
RC_INCOMPLETE = exit_codes.EXIT_OUTCOME_NOT_OK
RC_BLOCKED = exit_codes.EXIT_OUTCOME_NOT_OK
# La fila `2` de la tabla (EXIT_USAGE) NO se asigna a mano en este mando: la
# usa argparse por su cuenta ante argumentos invalidos, exactamente igual que
# en `pipeline.ingest_cli`. Asignarla ademas a algun desenlace mezclaria "no
# supiste llamarme" con "no salio bien", que es lo contrario de unificar.


#: G-1. La reversion NO se ejecuta porque algo escrito DESPUES (por otro apply)
#: se apoya en lo que este documento borraria. No esta en
#: `ROLLBACK_OUTCOMES_OK`, asi que sale `rc != 0` por la lista blanca.
OUTCOME_BLOCKED_DEPENDENTS = "BLOCKED_DEPENDENTS"


def load_document(path: str) -> RollbackDocument:
    """Documento de rollback en JSON -> objeto. Sin adivinar nada."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return document_from_dict(raw)


def document_from_dict(raw: Any) -> RollbackDocument:
    """El mismo `load_document`, desde el objeto ya leido (G-1: el panel lo
    guarda en su almacen, no en un fichero). Una sola lectura del formato."""
    if not isinstance(raw, dict):
        raise ValueError("el documento de rollback no es un objeto JSON")
    # Un `informe.json` de la ruta de ingesta trae el documento ANIDADO bajo
    # "rollback". Se acepta esa forma porque es la que el operador tiene en la
    # mano, pero no se adivina mas alla de eso.
    if "instructions" not in raw and isinstance(raw.get("rollback"), dict):
        raw = raw["rollback"]
    faltan = [c for c in ("workspace", "instructions") if c not in raw]
    if faltan:
        raise ValueError(
            f"el documento de rollback no declara {faltan}: no se ejecuta"
        )
    doc = RollbackDocument(
        workspace=str(raw["workspace"]),
        snapshot_id=str(raw.get("snapshot_id") or ""),
        plan_hash=str(raw.get("plan_hash") or ""),
        # Las marcas de la RAIZ se releen. Antes se perdian al recargar: el
        # documento las serializaba y `load_document` no las miraba, asi que
        # un rollback ejecutado desde fichero clasificaba como si el apply no
        # tuviera identidad y caia al radio POR NOMBRE. Se leen las dos, y
        # `None` si no vienen (documentos antiguos), nunca un valor inventado.
        apply_id=raw.get(APPLY_ID_FIELD) or None,
        ownership_id=raw.get(OWNERSHIP_ID_FIELD) or None,
        unrecoverable=list(raw.get("unrecoverable") or []),
    )
    for item in raw["instructions"] or []:
        doc.instructions.append(
            RollbackInstruction(
                operation_id=str(item.get("operation_id") or ""),
                action=str(item.get("action") or ""),
                target_id=item.get("target_id"),
                detail=dict(item.get("detail") or {}),
            )
        )
    return doc


def authorize(
    workspace: str,
    env: Optional[dict[str, str]],
    *,
    operator: Optional[str] = None,
    audit_sink: Optional[Any] = None,
) -> Optional[dict[str, Any]]:
    """Las MISMAS condiciones esenciales del APPLY, exigidas tambien a la inversa.

    PRIMER DEFECTO MEDIDO, Y EL GRAVE
    ---------------------------------
    Con el entorno y el workspace correctos pero SIN `--operator`, la reversion
    se ejecutaba de verdad: 1 relacion, 1 marca y 12 nodos de procedencia
    borrados, y el propio informe decia ``"operator": null``. El mando ni
    siquiera aceptaba `--audit-log`. Un borrado real, anonimo y sin traza.

    Las condiciones del gate del writer --*hay operador*, *forma admisible*,
    *registro de auditoria utilizable*-- no tenian contrapartida aqui. Ahora
    la tienen. **No es un gate nuevo**: son las condiciones que YA existen para
    escribir, aplicadas a la operacion que BORRA, que no puede pedir menos que
    la que escribe. Se reutilizan sus mismos codigos
    (`GATE_OPERATOR_MISSING`, `GATE_OPERATOR_INVALID`, `GATE_AUDIT_UNAVAILABLE`)
    y su misma expresion de forma admisible (`gate._OPERATOR_ID`), a proposito:
    dos definiciones de «operador valido» acabarian divergiendo.

    Devuelve `None` si autoriza, o el informe de bloqueo. No lee `os.environ`
    por su cuenta: el entorno llega desde `main`, igual que en el gate.

    ORDEN: se comprueba TODO esto ANTES de resolver la conexion, leer el
    secreto y tocar el grafo. Fail-closed de verdad es no llegar a abrir la
    sesion, no arrepentirse a mitad.
    """
    environ = env or {}
    if environ.get(ENV_ALLOW_REAL_INGEST) != "1":
        return {
            "code": codes.CLI_ROLLBACK_NOT_AUTHORIZED,
            "error": f"la reversion escribe en el grafo: declara {ENV_ALLOW_REAL_INGEST}=1",
        }
    declarado = environ.get(ENV_WRITER_WORKSPACE)
    if declarado != workspace:
        return {
            "code": codes.CLI_ROLLBACK_NOT_AUTHORIZED,
            "error": f"{ENV_WRITER_WORKSPACE}={declarado!r} no coincide con "
                     f"--workspace={workspace!r}: la doble declaracion no cuadra",
        }
    if not operator:
        return {
            "outcome": OUTCOME_NO_OPERATOR,
            "code": codes.GATE_OPERATOR_MISSING,
            "error": "la reversion BORRA: sin --operator no se borra. Un borrado "
                     "anonimo no es reversible ni auditable",
        }
    if not _OPERATOR_ID.match(operator):
        return {
            "outcome": OUTCOME_NO_OPERATOR,
            "code": codes.GATE_OPERATOR_INVALID,
            "error": "--operator con forma no admisible (misma regla que el "
                     "apply); un identificador que no se puede atribuir no "
                     "sirve de traza",
        }
    if audit_sink is None or not audit_sink.available():
        return {
            "outcome": OUTCOME_NO_AUDIT,
            "code": codes.GATE_AUDIT_UNAVAILABLE,
            "error": "no hay registro de auditoria utilizable: declara "
                     "--audit-log con una ruta escribible. Sin rastro no se borra",
        }
    return None


def _deletion_counters(report: RollbackReport) -> tuple[int, int, int]:
    """`(nodos, aristas, marcas)` REALMENTE borrados. Contadores, no intentos.

    Cada consulta de borrado del camino de reversion devuelve su propio
    recuento --`borrados` para nodos y marcas, `borradas` para aristas-- y
    sobre un grafo que no tiene nada que borrar devuelve CERO, no ninguna
    fila: la agregacion sobre entrada vacia da 0. Ese cero es el dato honesto
    y es el que se lee aqui.

    Los tres contadores se derivan de cosas distintas y se cuentan por
    separado, sin mezclarlos en una suma que oculte cual fue:

    * nodos    -- `DELETE_NODE`, mas la procedencia purgada realmente borrada
                  (`deleted_evidence` / `deleted_episodes` / `deleted_sources`,
                  que son las listas de lo que el `DELETE` se llevo, no de lo
                  que se le pidio).
    * aristas  -- `DELETE_RELATIONSHIP`.
    * marcas   -- `FORGET_APPLIED_OPERATION`.

    `RESTORE_PROPERTIES` NO aparece: restaurar no es borrar, y sumarlo aqui
    haria que `deleted_anything` mintiese en la otra direccion.
    """
    nodos = aristas = marcas = 0
    for entrada in report.executed:
        accion = entrada.get("action")
        filas = entrada.get("result") or []
        if not isinstance(filas, list):
            continue
        cuantos = 0
        for fila in filas:
            if not isinstance(fila, dict):
                continue
            for campo in ("borrados", "borradas"):
                valor = fila.get(campo)
                if isinstance(valor, bool) or not isinstance(valor, (int, float)):
                    continue
                cuantos += int(valor)
        if accion == ACTION_DELETE_NODE:
            nodos += cuantos
        elif accion == ACTION_DELETE_RELATIONSHIP:
            aristas += cuantos
        elif accion == ACTION_FORGET_APPLIED:
            marcas += cuantos
    for purga in report.purges:
        nodos += (
            len(purga.get("deleted_evidence") or [])
            + len(purga.get("deleted_episodes") or [])
            + len(purga.get("deleted_sources") or [])
        )
    return nodos, aristas, marcas


def decide_outcome(report: RollbackReport) -> str:
    """El desenlace de una reversion EJECUTADA, por su semantica, no por un bit.

    LA TABLA, QUE ES EL CONTRATO
    ----------------------------
        not_reconstructible > 0 · residues = 0  -> INCOMPLETE
        not_reconstructible = 0 · residues > 0  -> UNEXPECTED_RESIDUE
        not_reconstructible > 0 · residues > 0  -> UNEXPECTED_RESIDUE
        not_reconstructible = 0 · residues = 0  -> ROLLED_BACK

    POR QUE `INCOMPLETE` ERA VOCABULARIO MUERTO
    -------------------------------------------
    El nombre existia --se definia aqui, `exit_codes` le daba `rc`, tres
    ficheros de prueba lo esperaban-- y NINGUNA linea del producto se lo
    asignaba: la decision era `ROLLED_BACK if report.clean else
    UNEXPECTED_RESIDUE`, o sea un solo bit con dos salidas. Una reversion con
    partes irreversibles y CERO residuos salia `UNEXPECTED_RESIDUE`, que
    afirma lo que el grafo no sostiene: no habia residuo ninguno.

    LOS DOS NO SON EL MISMO HECHO
    -----------------------------
    * `UNEXPECTED_RESIDUE` = se intento revertir algo que DEBIA desaparecer y
      el postestado demuestra que SIGUE AHI. Es un fallo de POSTCONDICION.
    * `INCOMPLETE` = se supo DE ANTEMANO que una o mas partes solicitadas no
      podian revertirse (instruccion no reconstruible). Es un fallo de
      PRECONDICION, y el grafo puede haber quedado impecable.

    Cuando coinciden, manda `UNEXPECTED_RESIDUE`: es el fallo mas fuerte de
    los dos. Lo otro NO se pierde -- `not_reconstructible` viaja en el acta y
    en los `hechos`, y la frase humana lo dice. Un desenlace no puede llevar
    dos nombres; un informe si puede llevar dos hechos.
    """
    if report.residues:
        return OUTCOME_UNEXPECTED_RESIDUE
    if report.not_reconstructible:
        return OUTCOME_INCOMPLETE
    return OUTCOME_ROLLED_BACK


def rollback_facts(
    outcome: str, report: Optional[RollbackReport]
) -> dict[str, Any]:
    """Los HECHOS de los que sale la frase. Booleanos que no admiten matiz.

    Misma disciplina que los `hechos` de `exit_codes.describe_outcome` (equipo
    5C), aplicada al mando de reversion: quien quiera comprobar que el acta no
    miente compara ESTOS campos, no busca subcadenas en la prosa. Contar texto
    da falsos negativos en cuanto alguien reescribe una palabra.

    Y es lo que cierra el DEFECTO 4 de raiz. La contradiccion medida
    --``"human": "...NO es una reversion limpia..."`` junto a ``"clean": true``
    en el mismo documento-- existia porque la frase y el campo se calculaban
    por su cuenta. Ahora los dos salen de aqui: `deleted_anything` y
    `clean` son datos observados del informe, y la prosa es una funcion de
    ellos. Para que vuelvan a contradecirse haria falta que un dato se
    contradijese consigo mismo.
    """
    if report is None:
        return {
            "outcome": outcome,
            "ran": False,
            "deleted_anything": False,
            "deleted_nodes": 0,
            "deleted_relationships": 0,
            "deleted_marks": 0,
            "clean": False,
            "residues": 0,
            "unrecoverable": 0,
            "not_reconstructible": 0,
            "observations": 0,
            "retained": 0,
            "executed": 0,
            "purges": 0,
            "deleted_provenance_nodes": 0,
        }
    borrados = sum(
        len(p.get("deleted_evidence") or []) + len(p.get("deleted_episodes") or [])
        + len(p.get("deleted_sources") or [])
        for p in report.purges
    )
    nodos, aristas, marcas = _deletion_counters(report)
    return {
        "outcome": outcome,
        "ran": True,
        # DEFECTO D4, MEDIDO Y CERRADO AQUI. Esto salia `true` sobre un grafo
        # VACIO: repetir el rollback con la base en 0 nodos devolvia
        # `ok: true`, `executed: 6`, `deleted_anything: true` y la frase «6
        # instrucciones ejecutadas... No queda nada de esa operacion en el
        # grafo». No habia borrado NADA. Era seguro --no hubo borrado
        # indebido-- pero el HECHO estructurado era falso, y es justo el campo
        # del que la prosa se deriva.
        #
        # La causa era `bool(report.executed)`: `executed` cuenta
        # INSTRUCCIONES EJECUTADAS, o sea «se INTENTO borrar», no «se borro».
        # Una instruccion contra un grafo vacio se ejecuta igual y devuelve 0
        # filas borradas.
        #
        # Ahora sale EXCLUSIVAMENTE de contadores reales de las operaciones,
        # que es la regla literal:
        #     deleted_nodes > 0 OR deleted_relationships > 0 OR deleted_marks > 0
        # Nunca de «se intento borrar».
        "deleted_anything": bool(nodos or aristas or marcas),
        "deleted_nodes": nodos,
        "deleted_relationships": aristas,
        "deleted_marks": marcas,
        "clean": report.clean,
        "residues": len(report.residues),
        "unrecoverable": len(report.unrecoverable),
        # El hecho que sostiene `INCOMPLETE`, y que se sigue informando
        # TAMBIEN cuando el desenlace es `UNEXPECTED_RESIDUE`.
        "not_reconstructible": len(report.not_reconstructible),
        # Rarezas del ambito que este apply NO creo. Se informan; NO deciden
        # `clean` ni el `rc`.
        "observations": len(report.observations),
        # SHARED: lo de PX conservado a proposito por seguir sostenido.
        "retained": len(report.retained),
        "executed": len(report.executed),
        "purges": len(report.purges),
        "deleted_provenance_nodes": borrados,
    }


def describe(outcome: str, report: Optional[RollbackReport]) -> str:
    """La linea humana, DERIVADA de los hechos. No puede contradecirlos.

    Una rama por desenlace, y cada rama solo puede decir lo que los hechos
    sostienen. En particular: la palabra «limpia» solo aparece bajo
    `hechos["clean"] is True`, y ese mismo booleano es el que se publica en el
    acta -- no hay dos definiciones que puedan divergir.
    """
    hechos = rollback_facts(outcome, report)

    # Los desenlaces cuya frase NO depende de los hechos salen de la tabla
    # unica, la MISMA que les da el `rc`. Asi el texto y el codigo se derivan
    # del mismo desenlace por construccion, y no por que dos ficheros digan lo
    # mismo. Los que SI dependen de los hechos se redactan abajo desde
    # `hechos`, que es lo que impide que la frase contradiga al grafo.
    fija = exit_codes.describe_rollback_outcome(outcome)
    if fija is not None:
        return fija
    if not hechos["ran"]:
        return "no se ejecuto nada."

    # CADA CIFRA DE LA FRASE SALE DE UN CONTADOR REAL. Antes la frase decia
    # «N instrucciones ejecutadas ... No queda nada de esa operacion en el
    # grafo» sobre un grafo VACIO en el que no se habia borrado nada: las
    # instrucciones se ejecutaron, si, pero borraron cero. La frase se lee como
    # trabajo hecho, y no lo hubo.
    base = (
        f"{hechos['executed']} instrucciones ejecutadas; borrados de verdad: "
        f"{hechos['deleted_nodes']} nodos, "
        f"{hechos['deleted_relationships']} aristas, "
        f"{hechos['deleted_marks']} marcas"
    )
    if not hechos["deleted_anything"]:
        base += " (no se borro NADA: no quedaba nada que borrar)"

    # LA RAMA SE ELIGE POR LOS HECHOS, NO POR EL NOMBRE QUE LLEGA. Es la misma
    # disciplina que ya tenia este modulo --«la frase se DERIVA del informe»--
    # y la razon es concreta: si la rama se eligiera por `outcome`, un
    # `INCOMPLETE` acompanado de un informe CON residuos imprimiria «no queda
    # ningun residuo» con residuos delante. El orden reproduce la tabla de
    # `decide_outcome`, asi que frase y desenlace no pueden divergir.
    if not hechos["residues"] and hechos["not_reconstructible"]:
        # Decir «NO es una reversion limpia: 0 residuos» era afirmar un fallo
        # de postcondicion que el grafo no sostiene. Lo que hubo es otra cosa.
        return (
            f"{base}. Reversion INCOMPLETA: no queda ningun residuo, pero "
            f"{hechos['not_reconstructible']} partes solicitadas NO se podian "
            "revertir (el documento no trae identidad durable con la que "
            "localizarlas). Lo que se pidio revertir no se revirtio entero "
            "(ver 'not_reconstructible')."
        )

    if not hechos["clean"]:
        frase = (
            f"{base}. NO es una reversion limpia: {hechos['residues']} residuos "
            f"de ESTA operacion (creados por ella, no compartidos y todavia "
            f"presentes) y {hechos['unrecoverable']} puntos no revertidos "
            "(ver 'residues' y 'unrecoverable')."
        )
        # Los dos hechos a la vez: el desenlace es el residuo --el fallo de
        # postcondicion manda--, pero lo irreversible NO se calla.
        if hechos["not_reconstructible"]:
            frase += (
                f" Ademas, {hechos['not_reconstructible']} partes solicitadas "
                "no se podian revertir de antemano (ver "
                "'not_reconstructible')."
            )
        return frase

    # Unico camino que puede decir «limpia», y solo bajo el booleano `clean`.
    # LA FRASE NO AFIRMA MAS DE LO QUE `clean` SOSTIENE. En particular ya no
    # dice «no queda nada de esa operacion en el grafo»: eso seria falso
    # cuando algo de esta operacion se conserva por estar COMPARTIDO, que es
    # legitimo y esta medido en `retained`. Lo que `clean` sostiene, y lo
    # unico que se dice, es que no queda RESIDUO.
    detalle = "No queda ningun residuo de esta operacion en el grafo."
    if hechos["retained"]:
        detalle += (
            f" {hechos['retained']} elementos suyos se CONSERVAN a proposito "
            "porque siguen sostenidos por estado vivo (ver 'retained')."
        )
    if hechos["observations"]:
        detalle += (
            f" Aparte, {hechos['observations']} observaciones sobre elementos "
            "que esta operacion NO creo: no afectan a este desenlace "
            "(ver 'observations')."
        )
    return f"{base}. {detalle}"


#: Cuantos dependientes se nombran como mucho. Con uno basta para no borrar; la
#: lista es para que la persona sepa QUE mirar, no un volcado del grafo.
MAX_DEPENDIENTES = 50


def claves_propias(doc: RollbackDocument) -> list[str]:
    """Las `idempotency_key` de lo que ESTE documento escribio (y borraria)."""
    return sorted({
        str(i.detail.get("idempotency_key"))
        for i in doc.instructions
        if i.detail.get("idempotency_key")
    })


def dependientes(runner: Any, doc: RollbackDocument) -> list[dict[str, Any]]:
    """Lo escrito DESPUES por otros applies que se apoya en lo que se borraria.

    G-1 (H-14). SOLO LECTURA. `DELETE_NODE` de una entidad es `DETACH DELETE`:
    se llevaria por delante, sin decirlo, una relacion que OTRO apply colgo de
    ella, y dejaria colgando una afirmacion de otro apply que la nombra. Nada de
    eso es de este apply, asi que no es suyo borrarlo: si hay algo, la
    reversion NO se ejecuta y se dice que es.

    Mira, por cada entidad que este documento borraria:

    * TODA arista que la toque cuya `idempotency_key` no es de este documento,
      sea cual sea el otro extremo (tambien si es otra entidad de este apply);
    * afirmaciones de otro apply que la nombran como sujeto u objeto.

    LIMITE DECLARADO: no ve un cierre de vigencia posterior (UPDATE) sobre una
    afirmacion de este apply; ese caso lo cubre `RESTORE_PROPERTIES`, que el
    camino de reversion ya declara como no automatico.
    """
    claves = claves_propias(doc)
    hallados: list[dict[str, Any]] = []
    for instruccion in doc.instructions:
        if instruccion.action != ACTION_DELETE_NODE:
            continue
        detalle = dict(instruccion.detail)
        if detalle.get("label") != cypher_mod.LABEL_ENTITY:
            continue
        entidad = detalle.get("created_id") or instruccion.target_id
        workspace = detalle.get("workspace")
        if not entidad or not workspace or "partida_id" not in detalle:
            # Sin identidad o sin ambito la propia reversion la deniega
            # (`rollback_query`); aqui no se inventa un filtro.
            continue
        params: dict[str, Any] = {"id": entidad, "ws": workspace, "claves": claves}
        ambito = scope_clause("n", detalle["partida_id"], params,
                              contexto=instruccion.operation_id)
        # TODA arista que toque la entidad y no sea de ESTE documento es de otro:
        # el `DETACH DELETE` se la llevaria. Sin excepciones por el otro
        # extremo: que el otro extremo tambien sea de este apply NO hace propia
        # la arista. Medido (revision del PR #310): con la condicion sobre
        # `m.idempotency_key`, una relacion que el apply B colgo ENTRE dos
        # entidades del apply A quedaba oculta y deshacer A la borraba en
        # silencio. La propiedad es de la ARISTA, por su clave.
        #
        # La UNICA arista propia sin clave es la de procedencia que el writer
        # cuelga de una afirmacion hacia su sujeto u objeto (`HAS_SUBJECT` /
        # `HAS_OBJECT`, `provenance._ensure_relation`, sin `idempotency_key`):
        # su dueno es la afirmacion de la que SALE, y es propia solo si esa
        # afirmacion es de este documento (la reversion la borra con ella).
        # Esto no mira el otro extremo de una relacion: identifica a quien
        # pertenece una arista que no lleva clave, por su tipo y su origen.
        params["procedencia"] = [REL_HAS_SUBJECT, REL_HAS_OBJECT]
        aristas = (
            f"MATCH (n:{cypher_mod.LABEL_ENTITY} {{entity_id: $id, workspace: $ws}})"
            "-[r]-(m) "
            f"WHERE {ambito} "
            "AND NOT coalesce(r.idempotency_key, '') IN $claves "
            "AND NOT (type(r) IN $procedencia AND startNode(r) = m "
            f"AND m:{cypher_mod.LABEL_ASSERTION} "
            "AND coalesce(m.idempotency_key, '') IN $claves) "
            "RETURN type(r) AS predicado, startNode(r) = n AS saliente, "
            "coalesce(m.entity_id, m.assertion_id, m.fragment_id, "
            "m.idempotency_key, head(labels(m))) AS otro, "
            "m.name AS nombre_otro "
            f"LIMIT {MAX_DEPENDIENTES}"
        )
        for fila in [dict(r) for r in runner.run(aristas, params)]:
            hallados.append({
                "clase": "relacion", "entidad": entidad,
                "predicado": fila.get("predicado"),
                "saliente": bool(fila.get("saliente")),
                "otro": fila.get("otro"), "nombre_otro": fila.get("nombre_otro"),
            })
        afirmaciones = (
            f"MATCH (m:{cypher_mod.LABEL_ASSERTION} {{workspace: $ws}}) "
            "WHERE (m.subject_entity_id = $id OR m.object_entity_id = $id) "
            "AND NOT coalesce(m.idempotency_key, '') IN $claves "
            "RETURN m.assertion_id AS otro, m.predicate AS predicado, "
            "m.subject_entity_id AS sujeto, m.object_entity_id AS objeto "
            f"LIMIT {MAX_DEPENDIENTES}"
        )
        for fila in [dict(r) for r in runner.run(
                afirmaciones, {"id": entidad, "ws": workspace, "claves": claves})]:
            hallados.append({
                "clase": "afirmacion", "entidad": entidad,
                "predicado": fila.get("predicado"),
                "sujeto": fila.get("sujeto"), "objeto": fila.get("objeto"),
                "otro": fila.get("otro"),
            })
        if len(hallados) >= MAX_DEPENDIENTES:
            break
    return hallados[:MAX_DEPENDIENTES]


def _entidades_que_se_borrarian(doc: RollbackDocument):
    """`(instruccion, entidad, workspace, partida_id)` de cada entidad que se borra."""
    for instruccion in doc.instructions:
        if instruccion.action != ACTION_DELETE_NODE:
            continue
        detalle = dict(instruccion.detail)
        if detalle.get("label") != cypher_mod.LABEL_ENTITY:
            continue
        entidad = detalle.get("created_id") or instruccion.target_id
        workspace = detalle.get("workspace")
        if not entidad or not workspace or "partida_id" not in detalle:
            continue
        yield instruccion, entidad, workspace, detalle["partida_id"]


def bloquear_entidades(runner: Any, doc: RollbackDocument) -> int:
    """Toma el CERROJO DE ESCRITURA de cada entidad que esta reversion borraria.

    Dentro de la transaccion de la reversion y ANTES de buscar dependientes.
    Crear una arista exige el cerrojo de sus dos extremos, asi que un apply
    concurrente que quisiera colgar una relacion de una de estas entidades
    espera a que la reversion termine; y si la reversion la borra, ese apply
    falla en vez de dejar una arista que nadie ha visto. Se toma con un `SET`
    y un `REMOVE` de una propiedad que no existe: el nodo queda igual.

    Devuelve cuantas entidades se bloquearon.
    """
    total = 0
    for instruccion, entidad, workspace, partida in _entidades_que_se_borrarian(doc):
        params: dict[str, Any] = {"id": entidad, "ws": workspace}
        ambito = scope_clause("n", partida, params, contexto=instruccion.operation_id)
        filas = [dict(r) for r in runner.run(
            f"MATCH (n:{cypher_mod.LABEL_ENTITY} {{entity_id: $id, workspace: $ws}}) "
            f"WHERE {ambito} "
            "SET n._s9k_cerrojo_reversion = true "
            "REMOVE n._s9k_cerrojo_reversion "
            "RETURN count(n) AS bloqueadas",
            params,
        )]
        total += sum(int(f.get("bloqueadas") or 0) for f in filas)
    return total


#: Fases de la ejecucion, para saber que se puede afirmar si algo falla.
FASE_SIN_EMPEZAR = "sin_empezar"          # no se ha tocado el grafo
FASE_EN_TRANSACCION = "en_transaccion"    # dentro de la transaccion, sin confirmar
FASE_CONFIRMANDO = "confirmando"          # se pidio confirmar y no hay respuesta
FASE_CONFIRMADA = "confirmada"
FASE_SIN_TRANSACCION = "sin_transaccion"  # el mando: cada instruccion se confirma sola

#: Fases en las que un fallo NO permite afirmar que no se borro nada.
FASES_INCIERTAS = frozenset({FASE_CONFIRMANDO, FASE_CONFIRMADA, FASE_SIN_TRANSACCION})


def _fallo_de_ejecucion(
    exc: BaseException, fase: str, *, doc: RollbackDocument, operator: Optional[str],
    workspace: str, audit_sink: Optional[Any], code: Optional[str] = None,
) -> dict[str, Any]:
    """El acta de un fallo tecnico, y su linea de auditoria (no se queda en ATTEMPTED).

    LO QUE SE PUEDE AFIRMAR DEPENDE DE LA FASE:

    * sin empezar o dentro de la transaccion sin confirmar: NADA se ha borrado.
      Neo4j deshace la transaccion que no se confirma, tambien si la conexion
      se cae a mitad. `borrado_incierto: False`;
    * confirmando (la confirmacion se envio y no llego respuesta), o el mando
      de consola, que confirma instruccion a instruccion: NO SE SABE cuanto se
      borro. `borrado_incierto: True`, y quien lo recibe no puede pintar «no
      se borro nada» ni volver al estado anterior.
    """
    incierto = fase in FASES_INCIERTAS
    error = f"{type(exc).__name__}: {exc}"
    try:
        _audit(
            audit_sink,
            outcome=OUTCOME_ERROR,
            doc=doc,
            operator=operator,
            workspace=workspace,
            detail={"fase": fase, "borrado_incierto": incierto,
                    "error": type(exc).__name__, **({"code": code} if code else {})},
        )
    except Exception:  # noqa: BLE001 - el desenlace no puede taparse por el registro
        logging.getLogger(__name__).exception(
            "no se pudo registrar el desenlace ERROR de la reversion")
    acta: dict[str, Any] = {
        "ok": False, "outcome": OUTCOME_ERROR,
        "error": str(exc) if code else error,
        "fase": fase,
        "borrado_incierto": incierto,
        "_rc": RC_ERROR,
    }
    if code:
        acta["code"] = code
    hechos = rollback_facts(OUTCOME_ERROR, None)
    if incierto:
        hechos["ran"] = None
        hechos["deleted_anything"] = None
    acta["hechos"] = hechos
    return acta


#: Tope de la transaccion de Neo4j de una reversion del panel (segundos). Una
#: reversion colgada TERMINA (Neo4j la aborta y no se borra nada) en vez de
#: quedarse "viva" sin fin: su latido se para con ella. Configurable; tiene que
#: ser MAYOR que lo que tarda una reversion normal.
ENV_PLAZO_TRANSACCION = "S9K_ROLLBACK_TX_TIMEOUT_S"
PLAZO_TRANSACCION_POR_DEFECTO_S = 600


def plazo_de_transaccion(env: Optional[dict[str, str]] = None) -> float:
    """El tope de la transaccion: ``env`` > entorno del proceso > defecto.

    Un valor ilegible o no positivo NO deja la transaccion sin tope: se usa el
    defecto.
    """
    import os  # noqa: PLC0415

    crudo = (env or {}).get(ENV_PLAZO_TRANSACCION) or os.environ.get(ENV_PLAZO_TRANSACCION)
    try:
        valor = float(crudo) if crudo else float(PLAZO_TRANSACCION_POR_DEFECTO_S)
    except ValueError:
        valor = float(PLAZO_TRANSACCION_POR_DEFECTO_S)
    return valor if valor > 0 else float(PLAZO_TRANSACCION_POR_DEFECTO_S)


def ejecutar_reversion(
    doc: RollbackDocument,
    *,
    workspace: str,
    operator: Optional[str],
    audit_sink: Optional[Any],
    env: Optional[dict[str, str]],
    fabrica: Callable[[], Callable[[], Any]],
    comprobar_dependientes: bool = False,
) -> dict[str, Any]:
    """EL NUCLEO DE LA REVERSION, compartido por este mando y por el panel (G-1).

    Hace exactamente lo que `main` hacia tras la simulacion, en el mismo orden
    y con los mismos codigos: autorizar (`authorize`), auditar el INTENTO antes
    de tocar nada, resolver la conexion, ejecutar (`execute_rollback`), decidir
    el desenlace por los hechos (`decide_outcome`) y auditarlo. Devuelve el
    acta; quien llama la imprime (el mando) o la pinta (el panel). `_rc` es el
    codigo de salida, sacado de la tabla unica.

    `fabrica()` devuelve la fabrica de driver; puede levantar
    `DriverConfigError` (configuracion ausente -> `CLI_DRIVER_CONFIG_MISSING`).
    La fabrica, al abrir, puede levantar `DriverConfigError` otra vez (secreto
    inutilizable -> `CLI_SECRET_FILE_UNUSABLE`). Las dos se resuelven DESPUES
    de autorizar, como antes.

    `comprobar_dependientes` (el panel lo pide; el mando no cambia): antes de
    borrar, `dependientes()` en la MISMA sesion. Si hay algo, no se borra nada
    y el desenlace es `BLOCKED_DEPENDENTS` con la lista.
    """
    bloqueo = authorize(workspace, env, operator=operator, audit_sink=audit_sink)
    if bloqueo is not None:
        # El bloqueo se registra SI hay donde registrarlo. Cuando el bloqueo es
        # precisamente «no hay auditoria», no hay donde: eso no es un agujero,
        # es la razon de no haber borrado nada, y queda en la salida del mando.
        # El desenlace lo trae el propio bloqueo cuando es uno de los nuevos
        # (`NO_OPERATOR` / `NO_AUDIT`); los antiguos siguen siendo `BLOCKED`.
        desenlace = bloqueo.pop("outcome", OUTCOME_BLOCKED)
        _audit(
            audit_sink if (audit_sink is not None and audit_sink.available()) else None,
            outcome=desenlace,
            doc=doc,
            operator=operator,
            workspace=workspace,
            detail={"code": bloqueo.get("code"), "error": bloqueo.get("error")},
        )
        # Sale por la tabla UNICA, que falla CERRADA: `NO_OPERATOR` y
        # `NO_AUDIT` no estan en `ROLLBACK_OUTCOMES_OK`, luego `rc != 0` sin
        # tocar el modulo del 5C. Se comprueba, no se presume.
        return {
            "ok": False,
            "outcome": desenlace,
            **bloqueo,
            "hechos": rollback_facts(desenlace, None),
            "human": describe(desenlace, None),
            "_rc": exit_codes.exit_code_for_rollback(desenlace),
        }

    # INTENTO, antes de abrir la sesion. Si esto no se puede escribir, no se
    # borra: el rastro precede al borrado, no lo persigue. (`Exception` y no
    # solo `OSError`: el registro del panel es una base, no un fichero.)
    try:
        _audit(
            audit_sink,
            outcome="ATTEMPTED",
            doc=doc,
            operator=operator,
            workspace=workspace,
            detail={"instructions": len(doc.instructions)},
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "outcome": OUTCOME_NO_AUDIT,
            "code": codes.GATE_AUDIT_UNAVAILABLE,
            "error": f"no se pudo escribir el registro de auditoria: {exc}",
            "hechos": rollback_facts(OUTCOME_NO_AUDIT, None),
            "human": describe(OUTCOME_NO_AUDIT, None),
            "_rc": exit_codes.exit_code_for_rollback(OUTCOME_NO_AUDIT),
        }

    # Desde aqui, todo fallo deja tambien su DESENLACE en la auditoria: un
    # registro que se queda en ATTEMPTED no dice si se borro algo.
    comun = {"doc": doc, "operator": operator, "workspace": workspace,
             "audit_sink": audit_sink}
    try:
        factory = fabrica()
    except DriverConfigError as exc:
        # Falla CERRADO y sin secreto en el mensaje.
        return _fallo_de_ejecucion(exc, FASE_SIN_EMPEZAR,
                                   code=codes.CLI_DRIVER_CONFIG_MISSING, **comun)

    try:
        driver = factory()
    except DriverConfigError as exc:
        # El fichero del secreto no sirve (ausente, vacio, o legible por el
        # grupo u otros). Codigo ESTABLE: nadie deberia reconocer esto leyendo
        # la redaccion. El mensaje no lleva el secreto, solo el camino.
        return _fallo_de_ejecucion(exc, FASE_SIN_EMPEZAR,
                                   code=codes.CLI_SECRET_FILE_UNUSABLE, **comun)
    except Exception as exc:  # noqa: BLE001 - sin conexion no se revierte nada
        return _fallo_de_ejecucion(exc, FASE_SIN_EMPEZAR, **comun)

    hallados: list[dict[str, Any]] = []
    report: Optional[RollbackReport] = None
    # En que punto se estaba si algo falla. Es lo que decide si se puede
    # AFIRMAR que no se borro nada o si no se sabe (ver `_fallo_de_ejecucion`).
    fase = FASE_SIN_EMPEZAR
    try:
        with driver.session() as session:
            if comprobar_dependientes:
                # G-1 (docs/v3/58 §1 y §4): COMPROBAR Y BORRAR EN UNA SOLA
                # TRANSACCION DE ESCRITURA. Primero el cerrojo de escritura de
                # cada entidad que se borraria (una arista nueva hacia ella
                # tiene que esperar a que esto termine), despues la busqueda de
                # dependientes DENTRO, y solo si no hay ninguno, el borrado. Si
                # aparece una referencia viva, la transaccion se aborta entera.
                # Si algo falla antes de confirmar, Neo4j la deshace: o se
                # borro TODO lo de esta reversion, o NADA.
                tx = session.begin_transaction(timeout=plazo_de_transaccion(env))
                try:
                    fase = FASE_EN_TRANSACCION
                    bloquear_entidades(tx, doc)
                    hallados = dependientes(tx, doc)
                    if hallados:
                        tx.rollback()
                    else:
                        report = execute_rollback(tx, doc, annotate=True)
                        fase = FASE_CONFIRMANDO
                        tx.commit()
                        fase = FASE_CONFIRMADA
                finally:
                    cerrar_tx = getattr(tx, "close", None)
                    if fase in (FASE_EN_TRANSACCION,) and callable(cerrar_tx):
                        try:
                            cerrar_tx()  # sin confirmar: Neo4j la deshace
                        except Exception:  # noqa: BLE001 - lo que manda es el error
                            pass
            else:
                # El mando de consola, como siempre: instruccion a instruccion.
                fase = FASE_SIN_TRANSACCION
                report = execute_rollback(session, doc, annotate=True)
    except Exception as exc:  # noqa: BLE001
        return _fallo_de_ejecucion(exc, fase, doc=doc, operator=operator,
                                   workspace=workspace, audit_sink=audit_sink)
    finally:
        cerrar = getattr(driver, "close", None)
        if callable(cerrar):
            cerrar()

    if hallados:
        _audit(
            audit_sink,
            outcome=OUTCOME_BLOCKED_DEPENDENTS,
            doc=doc,
            operator=operator,
            workspace=workspace,
            detail={"dependents": len(hallados)},
        )
        return {
            "ok": False,
            "outcome": OUTCOME_BLOCKED_DEPENDENTS,
            "workspace": doc.workspace,
            "dependents": hallados,
            "hechos": rollback_facts(OUTCOME_BLOCKED_DEPENDENTS, None),
            "human": (
                f"no se ha borrado nada: {len(hallados)} elementos escritos "
                "despues por otros applies se apoyan en lo que se borraria "
                "(ver 'dependents')."
            ),
            "_rc": exit_codes.exit_code_for_rollback(OUTCOME_BLOCKED_DEPENDENTS),
        }

    # `clean` sigue siendo UNA sola definicion de «limpio» --ni residuos ni
    # puntos no revertidos-- y de ella cuelgan `ok` y el `code`, igual que
    # antes. Lo que ya NO sale de ese unico bit es el NOMBRE del desenlace: un
    # booleano no puede nombrar tres situaciones distintas, y por eso
    # `INCOMPLETE` era inalcanzable. Ver `decide_outcome`.
    limpio = report.clean
    outcome = decide_outcome(report)
    _audit(
        audit_sink,
        outcome=outcome,
        doc=doc,
        operator=operator,
        workspace=workspace,
        detail={
            "executed": len(report.executed),
            "purges": len(report.purges),
            "residues": len(report.residues),
            "unrecoverable": len(report.unrecoverable),
            "not_reconstructible": len(report.not_reconstructible),
            "clean": limpio,
        },
    )
    # El `rc` sale de la tabla unica a partir del MISMO `outcome` que decide la
    # frase humana, que a su vez se deriva del `RollbackReport`. Los tres no
    # pueden divergir porque los tres cuelgan de `limpio`.
    return {
        "ok": limpio,
        "outcome": outcome,
        "code": codes.CLI_ROLLBACK_COMPLETE if limpio else codes.CLI_ROLLBACK_INCOMPLETE,
        "operator": operator,
        "workspace": doc.workspace,
        "report": report.to_dict(),
        "hechos": rollback_facts(outcome, report),
        "human": describe(outcome, report),
        "_rc": exit_codes.exit_code_for_rollback(outcome),
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="knowledge_v3.writer.cli_rollback",
        description="Ejecuta un documento de rollback. Simulacion por defecto.",
    )
    p.add_argument("documento", help="ruta del documento de rollback en JSON")
    p.add_argument("--workspace", required=True,
                   help="workspace autorizado (declaracion 1 de 2; la 2 es "
                        f"{ENV_WRITER_WORKSPACE})")
    p.add_argument("--operator", default=None,
                   help="identificador del operador. OBLIGATORIO con --execute: "
                        "la reversion borra, y sin operador no se borra.")
    p.add_argument("--audit-log", default=None,
                   help="ruta del registro de auditoria JSONL (append-only). "
                        "OBLIGATORIO con --execute: sin rastro utilizable no se "
                        "borra. Misma condicion que el apply.")
    p.add_argument("--execute", action="store_true",
                   help="BORRADO REAL. Sin esto solo se enumera lo que haria.")
    p.add_argument("--doc-out", default=None,
                   help="reescribe el documento con lo NO revertido anotado en "
                        "'unrecoverable', para que diga la verdad al releerlo.")
    p.add_argument("--neo4j-uri", default=None, help=f"URI del servidor ({ENV_URI})")
    p.add_argument("--neo4j-user", default=None, help=f"usuario ({ENV_USER})")
    p.add_argument("--neo4j-password-file", default=None,
                   help=f"CAMINO de un fichero 0600 con la contrasena, o '-' para "
                        f"stdin ({ENV_PASSWORD_FILE}). NUNCA por argv.")
    p.add_argument("--neo4j-database", default=None, help=f"base ({ENV_DATABASE})")
    return p


def _audit(
    sink: Optional[Any],
    *,
    outcome: str,
    doc: RollbackDocument,
    operator: Optional[str],
    workspace: str,
    detail: dict[str, Any],
) -> None:
    """Una linea de auditoria de la REVERSION. Se registra TODO intento.

    Mismo `AuditRecord` y mismo sink append-only que el apply: la operacion que
    borra deja el mismo tipo de rastro que la que escribe. `mode` va como
    ``ROLLBACK`` para que una linea de reversion no se confunda nunca con una
    de escritura al releer el fichero.

    Un fallo al registrar NO se traga en silencio, pero tampoco puede dejar el
    grafo a medias: por eso el registro de INTENTO va ANTES de tocar nada --si
    no se puede escribir, no se borra-- y el de desenlace va despues.
    """
    if sink is None:
        return
    from datetime import datetime, timezone

    sink.append(
        AuditRecord(
            timestamp=datetime.now(timezone.utc).isoformat(),
            outcome=outcome,
            mode="ROLLBACK",
            workspace=workspace,
            operator_id=operator,
            plan_hash=doc.plan_hash or None,
            snapshot_id=doc.snapshot_id or None,
            detail=detail,
        )
    )


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def main(
    argv: Optional[list[str]] = None,
    *,
    driver_factory: Optional[Callable[[], Any]] = None,
    env: Optional[dict[str, str]] = None,
) -> int:
    import os

    args = build_parser().parse_args(argv)
    environ = dict(os.environ) if env is None else dict(env)

    try:
        doc = load_document(args.documento)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        _emit({"ok": False, "outcome": OUTCOME_ERROR, "error": str(exc)})
        return RC_ERROR

    if doc.workspace != args.workspace:
        _emit({
            "ok": False,
            "outcome": OUTCOME_BLOCKED,
            "code": codes.CLI_ROLLBACK_WORKSPACE_MISMATCH,
            "error": f"el documento es del workspace {doc.workspace!r} y autorizaste "
                     f"{args.workspace!r}",
        })
        return RC_BLOCKED

    if not args.execute:
        # Simulacion: no resuelve conexion, no lee secreto, no toca nada.
        _emit({
            "ok": True,
            "outcome": OUTCOME_DRY_RUN,
            "code": codes.CLI_ROLLBACK_DRY_RUN,
            "workspace": doc.workspace,
            "would_execute": [
                {"operation_id": i.operation_id, "action": i.action,
                 "target_id": i.target_id}
                for i in doc.instructions
            ],
            "unrecoverable_declared": list(doc.unrecoverable),
            "human": f"simulacion: {len(doc.instructions)} instrucciones. "
                     "Anade --execute para revertir de verdad.",
        })
        return RC_OK

    # La auditoria se resuelve ANTES de autorizar, porque «hay registro
    # utilizable» es una de las condiciones que autorizan. `available()` es la
    # misma comprobacion que usa el apply: directorio creable y fichero
    # escribible, medido, no supuesto.
    sink = JsonlAuditSink(args.audit_log) if args.audit_log else None

    if driver_factory is not None:
        def fabrica():
            return driver_factory
    else:
        def fabrica():
            return build_driver_factory(
                resolve_config(
                    uri=args.neo4j_uri,
                    user=args.neo4j_user,
                    password_file=args.neo4j_password_file,
                    database=args.neo4j_database,
                    env=environ,
                )
            )

    # G-1: el nucleo es COMPARTIDO con el panel (`ejecutar_reversion`). Este
    # mando conserva su conducta: no pide la comprobacion de dependientes.
    acta = ejecutar_reversion(
        doc,
        workspace=args.workspace,
        operator=args.operator,
        audit_sink=sink,
        env=environ,
        fabrica=fabrica,
    )
    rc = acta.pop("_rc")

    if "report" in acta:
        if args.doc_out:
            Path(args.doc_out).write_text(
                json.dumps(doc.to_dict(), ensure_ascii=False, indent=2, sort_keys=True),
                encoding="utf-8",
            )
        acta["audit_log"] = args.audit_log
    _emit(acta)
    return rc


if __name__ == "__main__":  # pragma: no cover
    # H-1 (ronda 2): CLI que puede crear/escribir estado del servicio -> root se rechaza
    # (rc 4 + comando canonico) ANTES de tocar nada. Gate: test_h06_h08_cli_root.py.
    from ..service_state import reject_root_cli  # noqa: E402
    reject_root_cli('writer-rollback')
    sys.exit(main())
