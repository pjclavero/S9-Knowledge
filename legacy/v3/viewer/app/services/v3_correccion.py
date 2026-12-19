"""Corregir desde la web conocimiento YA APLICADO (carril E).

QUE HACE
--------
Editar el nombre, el tipo o los alias de una entidad; retractar una entidad o
un hecho; fusionar dos entidades del mismo juego; y cambiar la visibilidad de
algo con un `EXPLICIT_VISIBILITY_OVERRIDE` auditado (docs/89 §3). Todo desde
la ficha de la entidad (`/entities/{id}`) y desde la ficha del arbol.

COMO (y lo que NO hace)
-----------------------
No toca Neo4j por su cuenta. Cada correccion:

1. LEE el grafo con una sesion de SOLO LECTURA (`_driver_de_lectura`, la misma
   del sellado), sin escribir nada;
2. CONSTRUYE y SELLA un plan con `knowledge_v3.correction_plan` (decision
   humana, motivo del catalogo cerrado, `expected_version`/`expected_hash`
   observados);
3. lo GUARDA en el almacen de planes por el MISMO `seal_plan` que el plan de
   una corrida, con la guarda B1 de decisiones (`expected_decision_ids`), bajo
   una «corrida» propia `correccion:<hash>`;
4. y, si el despliegue tiene permiso de escritura para el juego, lo APLICA por
   `ReviewApplyService.aplicar` --gate, writer, verificacion de efectos y
   documento de reversion--. Si no lo tiene, queda SELLADO y PENDIENTE, y se
   dice.

Lo aplicado se deshace por la pantalla de G-1 (`/panel/operations/deshacer`),
con el `apply_id` que devuelve esto.
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any, Optional

from app.services.v3_review_store import SealConflict, active_decision_ids

log = logging.getLogger("panel.correccion")

ACCION_EDITAR = "editar"
ACCION_RETRACTAR = "retractar"
ACCION_FUSIONAR = "fusionar"
ACCION_VISIBILIDAD = "visibilidad"
ACCIONES = (ACCION_EDITAR, ACCION_RETRACTAR, ACCION_FUSIONAR, ACCION_VISIBILIDAD)

#: El paquete de procedencia de una correccion que CREA aserciones (fusion):
#: vacio. No trae evidencia nueva --la de los hechos re-anclados ya esta en el
#: grafo--, pero pasarlo hace que el apply ENLACE las aserciones nuevas con
#: esa evidencia existente (`SUPPORTED_BY`, `HAS_SUBJECT`, `HAS_OBJECT`).
PAQUETE_VACIO = {"source_asset": None, "episodes": [], "fragments": []}


class CorreccionError(RuntimeError):
    """Fallo para el operador: SOLO un codigo de `panel_errors.CATALOGO`."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        if detail:
            log.error("correccion: %s | %s", code, detail)


def _motor_de_correccion():
    """`knowledge_v3.correction_plan` por el mismo puente que usa el apply."""
    from app.services import v3_apply  # noqa: PLC0415

    with v3_apply._PUENTE:
        raiz = Path(__file__).resolve().parents[3] / "data-engine" / "app"
        if raiz.is_dir() and str(raiz) not in sys.path:
            sys.path.insert(0, str(raiz))
    from knowledge_v3 import correction_plan  # noqa: PLC0415
    from knowledge_v3.writer import correction_reasons  # noqa: PLC0415
    from knowledge_v3.writer.visibility import NIVELES_INICIALES  # noqa: PLC0415

    return correction_plan, correction_reasons, NIVELES_INICIALES


def catalogo() -> dict:
    """Lo que el formulario ofrece: niveles de visibilidad y motivos de retractar."""
    try:
        _cp, motivos, niveles = _motor_de_correccion()
    except Exception:  # noqa: BLE001 - sin motor no se ofrece nada
        return {"niveles": [], "motivos_retractar": [], "motivo_retractar": None}
    return {
        "niveles": sorted(niveles),
        "motivos_retractar": sorted(motivos.RETRACT_REASONS),
        "motivo_retractar": motivos.DEFAULT_REASON[motivos.ACTION_RETRACT],
    }


class _Lector:
    """`leer(query) -> [dict]` sobre UNA sesion de LECTURA con limite de tiempo."""

    def __init__(self, sesion, limite: float):
        self._sesion = sesion
        self._limite = limite

    def __call__(self, consulta) -> list:
        from app.services.v3_apply import _consulta_con_limite  # noqa: PLC0415

        limitada = _consulta_con_limite(consulta.cypher, self._limite)
        return [dict(f) for f in self._sesion.run(limitada, consulta.params)]


class CorreccionService:
    """Prepara, sella y (si se puede) aplica UNA correccion."""

    def __init__(self, apply_service=None):
        from app.services.v3_apply import ReviewApplyService  # noqa: PLC0415

        self.apply = apply_service or ReviewApplyService()

    # -- construir ------------------------------------------------------------
    def _construir(self, accion: str, workspace: str, datos: dict, ahora: str):
        cp, _motivos, _niveles = _motor_de_correccion()
        from app.services import v3_apply  # noqa: PLC0415

        try:
            driver = v3_apply._driver_de_lectura()
        except Exception as exc:  # noqa: BLE001
            raise CorreccionError("CORRECTION_GRAPH_UNAVAILABLE",
                                  "abrir: " + type(exc).__name__) from exc
        try:
            with driver.session(default_access_mode=v3_apply.ACCESO_LECTURA) as sesion:
                leer = _Lector(sesion, v3_apply._limite_de_lectura())
                return self._con_lector(cp, accion, workspace, datos, ahora, leer)
        except CorreccionError:
            raise
        except cp.CorrectionError as exc:
            raise CorreccionError(exc.code if _conocido(exc.code) else "CORRECTION_FAILED",
                                  exc.message) from exc
        except Exception as exc:  # noqa: BLE001
            raise CorreccionError("CORRECTION_GRAPH_UNAVAILABLE",
                                  "leer: " + type(exc).__name__) from exc
        finally:
            try:
                driver.close()
            except Exception:  # noqa: BLE001
                log.warning("no se pudo cerrar la conexion de lectura de la correccion")

    @staticmethod
    def _con_lector(cp, accion, workspace, datos, ahora, leer):
        if accion == ACCION_RETRACTAR:
            if datos.get("hecho"):
                return cp.build_retract_assertion(
                    leer=leer, workspace=workspace, assertion_id=datos["hecho"],
                    now=ahora, reason=datos.get("motivo") or None)
            return cp.build_retract_entity(
                leer=leer, workspace=workspace, entity_id=datos["entidad"],
                now=ahora, reason=datos.get("motivo") or None)
        if accion == ACCION_EDITAR:
            return cp.build_edit_entity(
                leer=leer, workspace=workspace, entity_id=datos["entidad"], now=ahora,
                name=datos.get("nombre"), entity_type=datos.get("tipo"),
                aliases=datos.get("alias"))
        if accion == ACCION_VISIBILIDAD:
            if datos.get("hecho"):
                return cp.build_visibility_override(
                    leer=leer, workspace=workspace, now=ahora,
                    level=datos.get("nivel") or "", assertion_id=datos["hecho"])
            return cp.build_visibility_override(
                leer=leer, workspace=workspace, now=ahora,
                level=datos.get("nivel") or "", entity_id=datos["entidad"])
        if accion == ACCION_FUSIONAR:
            return cp.build_merge(
                leer=leer, workspace=workspace, absorbed_id=datos["entidad"],
                survivor_id=datos.get("con") or "", now=ahora)
        raise CorreccionError("CORRECTION_UNKNOWN_ACTION")

    # -- sellar -----------------------------------------------------------------
    def _sellar(self, workspace: str, construido, ahora: str) -> dict:
        from app.services.v3_apply import ApplyError  # noqa: PLC0415

        cp, _m, _n = _motor_de_correccion()
        documento = construido.plan_doc
        almacen = self.apply.store  # ApplyError("REVIEW_STORE_UNAVAILABLE")
        try:
            # B1: las decisiones ACTIVAS del juego, leidas AHORA; el almacen las
            # vuelve a derivar dentro de `BEGIN IMMEDIATE` y no sella si
            # alguien decidio entre medias.
            esperadas = active_decision_ids(almacen.decisions(), workspace)
            insumos = {
                "correccion": {
                    "accion": construido.action,
                    "motivo": construido.reason_code,
                    "objetivo": construido.target_id,
                    "resumen": construido.summary,
                },
            }
            return almacen.seal_plan(
                workspace=workspace,
                job_id=construido.job_id,
                plan_id=documento["plan_id"],
                plan_json=json.dumps(documento, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")),
                plan_hash=construido.plan_hash,
                decision_ids=[construido.decision_id],
                proposal_ids=[],
                sealed_at=ahora,
                expected_decision_ids=esperadas,
                provenance_json=(
                    json.dumps(PAQUETE_VACIO, sort_keys=True, separators=(",", ":"))
                    if cp.tiene_afirmaciones_nuevas(documento) else None
                ),
                insumos_json=json.dumps(insumos, ensure_ascii=False, sort_keys=True,
                                        separators=(",", ":")),
            )
        except SealConflict as exc:
            raise CorreccionError("CORRECTION_SEAL_CONFLICT", str(exc)) from exc
        except ApplyError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise CorreccionError("CORRECTION_FAILED", type(exc).__name__) from exc

    # -- la accion completa -------------------------------------------------------
    def corregir(self, *, accion: str, workspace: str, datos: dict, operador: str) -> dict:
        """Prepara, sella y aplica. Devuelve `{aviso, apply_id, job_id, ...}`.

        `ApplyError` (del apply) y `CorreccionError` salen tal cual: el router
        los convierte en su codigo de catalogo.
        """
        from app.services.v3_apply import (  # noqa: PLC0415
            _ahora, permiso_de_aplicar,
        )

        if accion not in ACCIONES:
            raise CorreccionError("CORRECTION_UNKNOWN_ACTION")
        ahora = _ahora()
        construido = self._construir(accion, workspace, datos, ahora)
        self._sellar(workspace, construido, ahora)
        base = {
            "job_id": construido.job_id,
            "accion": construido.action,
            "motivo": construido.reason_code,
            "objetivo": construido.target_id,
            "resumen": dict(construido.summary),
            "apply_id": None,
        }
        if not permiso_de_aplicar(workspace).habilitado:
            return {**base, "aviso": "CORRECTION_PENDING"}
        # El apply es EL DE SIEMPRE: si el grafo se movio desde la lectura
        # (version o hash), el writer aborta el plan entero y `ApplyError`
        # (`APPLY_REJECTED`) sale tal cual, con la fila `superseded`.
        self.apply.aplicar(workspace=workspace, job_id=construido.job_id,
                           operator_id=operador)
        return {**base, "aviso": "CORRECTION_APPLIED",
                "apply_id": self._apply_id(workspace, construido.job_id)}

    def aplicar_pendiente(self, *, workspace: str, job_id: str, operador: str) -> dict:
        """Aplica una correccion que quedo SELLADA sin permiso de escritura."""
        cp, _m, _n = _motor_de_correccion()
        if not cp.es_job_de_correccion(job_id):
            raise CorreccionError("CORRECTION_NOT_PENDING")
        if self.apply.store.sealed_plan(workspace=workspace, job_id=job_id) is None:
            raise CorreccionError("CORRECTION_NOT_PENDING")
        self.apply.aplicar(workspace=workspace, job_id=job_id, operator_id=operador)
        return {"aviso": "CORRECTION_APPLIED", "job_id": job_id,
                "apply_id": self._apply_id(workspace, job_id)}

    def _apply_id(self, workspace: str, job_id: str) -> Optional[str]:
        fila = self.apply.store.last_plan(workspace=workspace, job_id=job_id)
        return (fila or {}).get("apply_id")


def _conocido(code: str) -> bool:
    from app import panel_errors  # noqa: PLC0415

    return code in panel_errors.CATALOGO


def objetivo_de_la_fila(fila: Any) -> Optional[dict]:
    """La correccion que guardo una fila del almacen (`insumos_json`), o None."""
    try:
        crudo = (fila or {}).get("insumos_json")
        datos = json.loads(crudo) if crudo else {}
    except (TypeError, ValueError):
        return None
    correccion = datos.get("correccion") if isinstance(datos, dict) else None
    return correccion if isinstance(correccion, dict) else None


__all__ = [
    "ACCIONES", "ACCION_EDITAR", "ACCION_FUSIONAR", "ACCION_RETRACTAR",
    "ACCION_VISIBILIDAD", "CorreccionError", "CorreccionService", "PAQUETE_VACIO",
    "catalogo", "objetivo_de_la_fila",
]
