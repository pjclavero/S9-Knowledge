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
    """Sesion falsa. `begin_transaction()` devuelve una transaccion que anota
    lo que se hizo con ella; sus consultas van a la misma lista, en orden."""

    def __init__(self, filas_por_consulta, *, falla_al_confirmar: bool = False):
        self.filas = list(filas_por_consulta)
        self.consultas: list = []
        self.eventos: list = []
        self.falla_al_confirmar = falla_al_confirmar

    def run(self, cypher, params=None):
        self.consultas.append((cypher, dict(params or {})))
        if "_s9k_cerrojo_reversion" in cypher:
            self.eventos.append("cerrojo")
            return [{"bloqueadas": 1}]
        self.eventos.append("consulta")
        return self.filas.pop(0) if self.filas else []

    def begin_transaction(self, timeout=None):
        sesion = self
        self.timeout = timeout

        class _Tx:
            def run(self, cypher, params=None):
                return sesion.run(cypher, params)

            def commit(self):
                sesion.eventos.append("commit")
                if sesion.falla_al_confirmar:
                    raise ConnectionError("la conexion se cayo al confirmar")

            def rollback(self):
                sesion.eventos.append("rollback")

            def close(self):
                sesion.eventos.append("close")

        self.eventos.append("begin")
        return _Tx()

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
    assert ejecutado == [], "G1-M15: con dependientes se llego a ejecutar la reversion"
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
    # UNA transaccion: cerrojo de las entidades, dependientes DENTRO, y se
    # ABORTA (nada que confirmar).
    assert sesion.eventos[:3] == ["begin", "cerrojo", "consulta"], (
        f"G1-P2-cerrojo: los dependientes no se miraron dentro de la transaccion y "
        f"tras el cerrojo: "
        f"{sesion.eventos}")
    assert "rollback" in sesion.eventos and "commit" not in sesion.eventos, (
        f"con dependientes la transaccion no se aborto: {sesion.eventos}")


def _informe_limpio():
    from knowledge_v3.writer.rollback_provenance import RollbackReport

    return RollbackReport()


def test_sin_dependientes_se_comprueba_y_se_borra_en_la_MISMA_transaccion(monkeypatch):
    vistos: list = []

    def _ejecutar(runner, doc, annotate=True):  # noqa: ARG001
        vistos.append(runner)
        return _informe_limpio()

    monkeypatch.setattr(cli_rollback, "execute_rollback", _ejecutar)
    sesion = _Sesion([[], []])
    sink = _Sink()
    acta = cli_rollback.ejecutar_reversion(
        _documento(), workspace=WS, operator="panel:admin", audit_sink=sink,
        env=dict(ENV), fabrica=_fabrica(_Driver(sesion), []), comprobar_dependientes=True,
    )
    assert acta["outcome"] == "ROLLED_BACK", acta
    assert len(vistos) == 1 and vistos[0] is not sesion, (
        "G1-P2-transaccion: el borrado no se hizo en la transaccion de la comprobacion")
    assert sesion.eventos == ["begin", "cerrojo", "consulta", "consulta", "commit"], (
        f"comprobar y borrar no van en UNA transaccion confirmada al final: {sesion.eventos}")


def test_la_transaccion_de_la_reversion_tiene_tope(monkeypatch):
    """Revision de #310: una reversion colgada termina (Neo4j aborta la
    transaccion) y deja de latir; no se queda «viva» sin fin. El tope es
    configurable y un valor invalido no la deja sin tope."""
    monkeypatch.setattr(cli_rollback, "execute_rollback",
                        lambda runner, doc, annotate=True: _informe_limpio())
    for env, esperado in (
        ({}, float(cli_rollback.PLAZO_TRANSACCION_POR_DEFECTO_S)),
        ({cli_rollback.ENV_PLAZO_TRANSACCION: "1200"}, 1200.0),
        ({cli_rollback.ENV_PLAZO_TRANSACCION: "0"},
         float(cli_rollback.PLAZO_TRANSACCION_POR_DEFECTO_S)),
        ({cli_rollback.ENV_PLAZO_TRANSACCION: "basura"},
         float(cli_rollback.PLAZO_TRANSACCION_POR_DEFECTO_S)),
    ):
        monkeypatch.delenv(cli_rollback.ENV_PLAZO_TRANSACCION, raising=False)
        sesion = _Sesion([[], []])
        cli_rollback.ejecutar_reversion(
            _documento(), workspace=WS, operator="panel:admin", audit_sink=_Sink(),
            env={**ENV, **env}, fabrica=_fabrica(_Driver(sesion), []),
            comprobar_dependientes=True,
        )
        assert sesion.timeout == esperado, (
            f"G1-P2-tope: la transaccion de la reversion no lleva tope {esperado}: "
            f"{sesion.timeout!r}")


def test_un_fallo_antes_de_confirmar_no_borra_nada_y_se_audita(monkeypatch):
    def _ejecutar(runner, doc, annotate=True):  # noqa: ARG001
        raise ConnectionError("Neo4j cayo a mitad del borrado")

    monkeypatch.setattr(cli_rollback, "execute_rollback", _ejecutar)
    sesion = _Sesion([[], []])
    sink = _Sink()
    acta = cli_rollback.ejecutar_reversion(
        _documento(), workspace=WS, operator="panel:admin", audit_sink=sink,
        env=dict(ENV), fabrica=_fabrica(_Driver(sesion), []), comprobar_dependientes=True,
    )
    assert acta["outcome"] == cli_rollback.OUTCOME_ERROR
    assert acta["borrado_incierto"] is False, (
        "sin confirmar, Neo4j deshace la transaccion: SI se puede afirmar que nada se borro")
    assert acta["hechos"]["ran"] is False
    assert "commit" not in sesion.eventos
    assert [r["outcome"] for r in sink.registros] == ["ATTEMPTED", "ERROR"], (
        "G1-P3-auditoria: un fallo dejo la auditoria del writer en ATTEMPTED")


def test_un_fallo_al_confirmar_es_incierto_y_se_audita(monkeypatch):
    monkeypatch.setattr(cli_rollback, "execute_rollback",
                        lambda runner, doc, annotate=True: _informe_limpio())
    sesion = _Sesion([[], []], falla_al_confirmar=True)
    sink = _Sink()
    acta = cli_rollback.ejecutar_reversion(
        _documento(), workspace=WS, operator="panel:admin", audit_sink=sink,
        env=dict(ENV), fabrica=_fabrica(_Driver(sesion), []), comprobar_dependientes=True,
    )
    assert acta["outcome"] == cli_rollback.OUTCOME_ERROR
    assert acta["borrado_incierto"] is True, (
        "G1-P3-confirmar: se envio la confirmacion sin respuesta y se afirmo saber")
    assert acta["hechos"]["deleted_anything"] is None
    assert [r["outcome"] for r in sink.registros] == ["ATTEMPTED", "ERROR"]
    assert sink.registros[1]["detail"]["borrado_incierto"] is True


def test_una_arista_ajena_entre_dos_entidades_propias_no_se_excluye():
    """P1 (revision del PR #310): la exclusion es por la clave de la ARISTA.
    Que el otro extremo sea tambien de este apply no la hace propia. La prueba
    semantica, con dos applies reales, esta en `test_g1_deshacer_neo4j_real.py`."""
    sesion = _Sesion([[], []])
    cli_rollback.dependientes(sesion, _documento())
    aristas = sesion.consultas[0][0]
    assert "r.idempotency_key" in aristas
    assert "NOT coalesce(m.idempotency_key, '') IN $claves" not in aristas, (
        "G1-P1-consulta: la busqueda de aristas excluye por la clave del OTRO extremo: "
        "una relacion ajena entre dos entidades propias quedaria oculta")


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
