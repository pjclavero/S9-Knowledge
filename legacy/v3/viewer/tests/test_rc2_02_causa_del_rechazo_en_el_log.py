# -*- coding: utf-8 -*-
"""RC2-02 · N5: la causa del rechazo del writer llega al LOG del visor.

Cuando al escritor le falta `SHOW CONSTRAINT`, el `Rejection` trae en `detail`
el `error_code` y la operacion denegada. El visor solo propagaba los codigos,
asi que la causa no llegaba ni a su log. `v3_apply._causas_de_rechazo` la
extrae con un vocabulario CERRADO y la linea `apply rechazado ...` la escribe.

Lo que estos testigos NO afirman: que la PANTALLA muestre la causa (no la
muestra: `APPLY_REJECTED_ESQUEMA` no distingue) ni que la linea de log se
escriba en una corrida real del panel (eso se lee en el codigo; no hay aqui un
recorrido del panel con un writer sin `SHOW CONSTRAINT`; el cableado de la
linea se comprueba por AST).
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
_RAIZ_MOTOR = str(REPO / "data-engine" / "app")
if _RAIZ_MOTOR not in sys.path:
    sys.path.insert(0, _RAIZ_MOTOR)

from knowledge_v3.writer import codes, schema  # noqa: E402
from knowledge_v3.writer.errors import Rejection  # noqa: E402

from app.services import v3_apply  # noqa: E402

TEXTO_DEL_SERVIDOR = "Permission denied: texto crudo del servidor"


def _rechazo_sin_show():
    return Rejection(
        code=codes.EXEC_SCHEMA_CONSTRAINTS_MISSING,
        message=f"el servidor denego SHOW CONSTRAINTS ({TEXTO_DEL_SERVIDOR})",
        detail={
            "error_code": schema.SCHEMA_PRIVILEGE_MISSING,
            "operacion_denegada": schema.OP_SHOW_CONSTRAINTS,
            "privilegio_habitual": schema.PRIVILEGE_SHOW_CONSTRAINT,
            "error": TEXTO_DEL_SERVIDOR,
        },
    )


def test_la_causa_de_privilegio_se_extrae_con_codigo_y_operacion():
    causas = v3_apply._causas_de_rechazo([_rechazo_sin_show()])
    esperado = (f"{codes.EXEC_SCHEMA_CONSTRAINTS_MISSING}/"
                f"{schema.SCHEMA_PRIVILEGE_MISSING}/{schema.OP_SHOW_CONSTRAINTS}")
    assert causas == [esperado], f"CAUSA PERDIDA: el visor no extrae la causa: {causas}"


def test_la_causa_no_arrastra_texto_del_servidor_ni_otros_campos():
    causas = v3_apply._causas_de_rechazo([_rechazo_sin_show()])
    assert not any(TEXTO_DEL_SERVIDOR in c for c in causas), (
        f"FUGA: la causa del log arrastra texto del servidor: {causas}"
    )


def test_la_linea_de_log_del_rechazo_lleva_las_causas():
    """Cableado, por AST (no por texto): la llamada `log.error("apply rechazado
    ...")` recibe un argumento que usa `causas`, y `causas` sale de
    `_causas_de_rechazo(...)`. No ejecuta el APPLY: eso no lo afirma."""
    import ast

    arbol = ast.parse((REPO / "viewer" / "app" / "services" / "v3_apply.py")
                      .read_text(encoding="utf-8"))
    llamadas = [
        n for n in ast.walk(arbol)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
        and n.func.attr == "error" and n.args
        and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)
        and n.args[0].value.startswith("apply rechazado")
    ]
    assert len(llamadas) == 1, f"se esperaba UNA linea `apply rechazado`: {len(llamadas)}"
    usa_causas = any(
        isinstance(sub, ast.Name) and sub.id == "causas"
        for arg in llamadas[0].args[1:] for sub in ast.walk(arg)
    )
    assert usa_causas, "CAUSA NO CABLEADA: la linea de log del rechazo no recibe `causas`"
    asignaciones = [
        n for n in ast.walk(arbol)
        if isinstance(n, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "causas" for t in n.targets)
        and isinstance(n.value, ast.Call) and isinstance(n.value.func, ast.Name)
        and n.value.func.id == "_causas_de_rechazo"
    ]
    assert asignaciones, "CAUSA NO CABLEADA: `causas` no sale de `_causas_de_rechazo`"


def test_un_rechazo_sin_causa_catalogada_no_inventa_una():
    otros = [
        Rejection(code=codes.EXEC_DRIVER_FAILURE, message="x", detail={}),
        Rejection(code=codes.EXEC_SCHEMA_CONSTRAINTS_MISSING, message="x",
                  detail={"error_code": "OTRA_COSA", "operacion_denegada": "SHOW CONSTRAINTS"}),
        Rejection(code=codes.EXEC_SCHEMA_CONSTRAINTS_MISSING, message="x",
                  detail={"error_code": schema.SCHEMA_PRIVILEGE_MISSING,
                          "operacion_denegada": "DROP DATABASE neo4j"}),
    ]
    causas = v3_apply._causas_de_rechazo(otros)
    assert causas == [], f"el visor inventa causas fuera del catalogo: {causas}"
    assert v3_apply._causas_de_rechazo(None) == []
