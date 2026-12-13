# -*- coding: utf-8 -*-
"""G-1 (H-14) · El NUCLEO de la reversion, compartido por el mando y el panel.

`cli_rollback.ejecutar_reversion` es lo que `main` hacia tras la simulacion,
sacado a una funcion para que el panel use EXACTAMENTE la misma pieza. Aqui se
mide, sin Neo4j, lo que no depende del grafo:

* el ORDEN: autorizar -> auditar el intento -> abrir conexion -> (dependientes)
  -> ejecutar. Nada de lo de despues ocurre si falla lo de antes;
* `comprobar_dependientes`: si hay algo de otro apply apoyado en lo que se
  borraria, NO se ejecuta `execute_rollback` y el desenlace lo dice, con la
  lista; el rc sale de la tabla unica y no es 0;
* el mando de consola NO cambia: no pide dependientes.

Lo que si depende del grafo (que el grafo vuelva a S0 y que un dependiente real
bloquee) esta en `test_g1_deshacer_neo4j_real.py`.
"""
from __future__ import annotations

import pytest

from knowledge_v3.writer import cli_rollback, exit_codes
from knowledge_v3.writer.rollback import RollbackDocument, RollbackInstruction

WS = "ws-g1"
ENV = {"S9K_ALLOW_REAL_INGEST": "1", "S9K_WRITER_WORKSPACE": WS}


class _Sink:
    def __init__(self, disponible: bool = True):
        self.disponible = disponible
        self.registros: list = []

    def available(self) -> bool:
        return self.disponible

    def append(self, record) -> None:
        self.registros.append(record.to_dict())


class _Sesion:
    def __init__(self, filas_por_consulta):
        self.filas = list(filas_por_consulta)
        self.consultas: list = []

    def run(self, cypher, params=None):
        self.consultas.append((cypher, dict(params or {})))
        return self.filas.pop(0) if self.filas else []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Driver:
    def __init__(self, sesion):
        self.sesion = sesion
        self.cerrado = False

    def session(self):
        return self.sesion

    def close(self):
        self.cerrado = True


def _documento() -> RollbackDocument:
    return RollbackDocument(
        workspace=WS, snapshot_id="snap", plan_hash="hash",
        instructions=[
            RollbackInstruction(
                operation_id="op-2", action="DELETE_NODE", target_id="assertion:a1",
                detail={"label": "V3Assertion", "idempotency_key": "k-2",
                        "workspace": WS, "partida_id": None}),
            RollbackInstruction(
                operation_id="op-1", action="DELETE_NODE", target_id="entity:nueva",
                detail={"label": "V3Entity", "created_id": "entity:nueva",
                        "idempotency_key": "k-1", "workspace": WS, "partida_id": None}),
        ],
    )


def _fabrica(driver, llamadas: list):
    def fabrica():
        llamadas.append("fabrica")

        def abrir():
            llamadas.append("abrir")
            return driver
        return abrir
    return fabrica


@pytest.fixture
def ejecutado(monkeypatch):
    """Espia de `execute_rollback`: si se llama, se sabe."""
    llamadas: list = []

    def _espia(session, doc, annotate=True):  # noqa: ARG001
        llamadas.append(doc)
        raise AssertionError("execute_rollback NO debia llamarse en este caso")

    monkeypatch.setattr(cli_rollback, "execute_rollback", _espia)
    return llamadas


def test_con_dependientes_no_se_borra_nada_y_se_dice_que_son(ejecutado):
    ajena = {"otro": "assertion:ajena", "predicado": "MIEMBRO_DE",
             "sujeto": "entity:nueva", "objeto": "entity:vieja"}
    sesion = _Sesion([[], [ajena]])  # aristas: ninguna; afirmaciones: una
    driver = _Driver(sesion)
    sink = _Sink()
    llamadas: list = []
    acta = cli_rollback.ejecutar_reversion(
        _documento(), workspace=WS, operator="panel:admin", audit_sink=sink,
        env=dict(ENV), fabrica=_fabrica(driver, llamadas), comprobar_dependientes=True,
    )
    assert ejecutado == [], "con dependientes se llego a ejecutar la reversion"
    assert acta["ok"] is False
    assert acta["outcome"] == cli_rollback.OUTCOME_BLOCKED_DEPENDENTS
    assert acta["dependents"] == [{
        "clase": "afirmacion", "entidad": "entity:nueva", "predicado": "MIEMBRO_DE",
        "sujeto": "entity:nueva", "objeto": "entity:vieja", "otro": "assertion:ajena",
    }]
    assert acta["_rc"] != 0
    assert acta["_rc"] == exit_codes.exit_code_for_rollback("BLOCKED_DEPENDENTS")
    assert "report" not in acta, "un bloqueo no puede presentar informe de borrado"
    # El rastro: el INTENTO y el BLOQUEO, en ese orden.
    assert [r["outcome"] for r in sink.registros] == ["ATTEMPTED", "BLOCKED_DEPENDENTS"]
    assert sink.registros[1]["detail"] == {"dependents": 1}
    assert driver.cerrado


def test_los_dependientes_solo_miran_entidades_que_esta_reversion_borraria():
    sesion = _Sesion([[], []])
    hallados = cli_rollback.dependientes(sesion, _documento())
    assert hallados == []
    # Dos consultas, las dos de la UNICA entidad del documento, con las claves
    # PROPIAS como exclusion (lo de este apply no es dependiente de si mismo).
    assert len(sesion.consultas) == 2, sesion.consultas
    for cypher, params in sesion.consultas:
        assert params["id"] == "entity:nueva"
        assert params["ws"] == WS
        assert params["claves"] == ["k-1", "k-2"]
        assert "$claves" in cypher
    assert "-[r]-(m)" in sesion.consultas[0][0]
    assert "subject_entity_id = $id OR m.object_entity_id = $id" in sesion.consultas[1][0]


def test_una_arista_ajena_tambien_bloquea():
    arista = {"predicado": "ALIADO_DE", "saliente": False,
              "otro": "entity:vieja", "nombre_otro": "Vieja"}
    hallados = cli_rollback.dependientes(_Sesion([[arista], []]), _documento())
    assert hallados == [{
        "clase": "relacion", "entidad": "entity:nueva", "predicado": "ALIADO_DE",
        "saliente": False, "otro": "entity:vieja", "nombre_otro": "Vieja",
    }]


def test_sin_permiso_de_escritura_no_se_abre_ni_la_conexion(ejecutado):
    llamadas: list = []
    acta = cli_rollback.ejecutar_reversion(
        _documento(), workspace=WS, operator="panel:admin", audit_sink=_Sink(),
        env={}, fabrica=_fabrica(_Driver(_Sesion([])), llamadas),
        comprobar_dependientes=True,
    )
    assert acta["ok"] is False and acta["outcome"] == "BLOCKED"
    assert llamadas == [], "sin autorizacion se llego a resolver la conexion"
    assert acta["_rc"] != 0


def test_sin_auditoria_no_se_borra(ejecutado):
    llamadas: list = []
    acta = cli_rollback.ejecutar_reversion(
        _documento(), workspace=WS, operator="panel:admin",
        audit_sink=_Sink(disponible=False), env=dict(ENV),
        fabrica=_fabrica(_Driver(_Sesion([])), llamadas), comprobar_dependientes=True,
    )
    assert acta["outcome"] == cli_rollback.OUTCOME_NO_AUDIT
    assert llamadas == []


def test_si_el_intento_no_se_puede_registrar_no_se_borra(ejecutado):
    class _SinkQueFalla(_Sink):
        def append(self, record):
            raise RuntimeError("almacen caido")

    llamadas: list = []
    acta = cli_rollback.ejecutar_reversion(
        _documento(), workspace=WS, operator="panel:admin", audit_sink=_SinkQueFalla(),
        env=dict(ENV), fabrica=_fabrica(_Driver(_Sesion([])), llamadas),
        comprobar_dependientes=True,
    )
    assert acta["outcome"] == cli_rollback.OUTCOME_NO_AUDIT
    assert llamadas == [], "sin rastro del intento se llego a abrir la conexion"


def test_sin_operador_valido_no_se_borra(ejecutado):
    llamadas: list = []
    acta = cli_rollback.ejecutar_reversion(
        _documento(), workspace=WS, operator="panel admin con espacios",
        audit_sink=_Sink(), env=dict(ENV),
        fabrica=_fabrica(_Driver(_Sesion([])), llamadas), comprobar_dependientes=True,
    )
    assert acta["ok"] is False
    assert llamadas == []


def test_el_mando_de_consola_no_pide_dependientes(monkeypatch):
    """`comprobar_dependientes` es del panel: el mando hace lo de siempre."""
    vistos: list = []
    monkeypatch.setattr(cli_rollback, "dependientes",
                        lambda runner, doc: vistos.append(doc) or [])

    def _ejecutar(session, doc, annotate=True):  # noqa: ARG001
        raise RuntimeError("corte aqui: basta con saber si se pidieron dependientes")

    monkeypatch.setattr(cli_rollback, "execute_rollback", _ejecutar)
    acta = cli_rollback.ejecutar_reversion(
        _documento(), workspace=WS, operator="pjc", audit_sink=_Sink(), env=dict(ENV),
        fabrica=_fabrica(_Driver(_Sesion([])), []),
    )
    assert vistos == []
    assert acta["outcome"] == cli_rollback.OUTCOME_ERROR


def test_un_documento_guardado_se_relee_igual():
    doc = _documento()
    releido = cli_rollback.document_from_dict(doc.to_dict())
    assert releido.to_dict() == doc.to_dict()
    with pytest.raises(ValueError):
        cli_rollback.document_from_dict({"instructions": []})
