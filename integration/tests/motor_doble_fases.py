"""Doble del motor de A con la API de fases (`analizar` / `process(..., analisis_precalculado=)`).

Reproduce la FORMA observable del motor 0619b75:
- sin `S9K_STANZA_DIR` no hay analizador;
- `analizar` devuelve un documento con `fragmentos` y `ventanas`;
- con el análisis precalculado no toca el analizador, y un fragmento sin análisis queda pendiente.

Cuenta en un fichero (`S9K_DOBLE_REGISTRO`) las cargas del analizador y los usos del análisis guardado,
para que la prueba lo observe entre procesos.
"""
from __future__ import annotations

import json
import os
import signal
import time
from pathlib import Path

import motor_doble_b5
from motor_doble_b5 import AnalizadorDoble, MotorDoble


def _anotar(clave: str, n: int = 1) -> None:
    ruta = os.environ.get("S9K_DOBLE_REGISTRO")
    if not ruta:
        return
    p = Path(ruta)
    d = json.loads(p.read_text()) if p.exists() else {}
    d[clave] = d.get(clave, 0) + n
    p.write_text(json.dumps(d))


def _interrumpir_si_toca() -> None:
    """Interrupción real (SIGKILL del propio proceso) al empezar el grupo k+1 de la fase 2, una sola vez."""
    marca = os.environ.get("S9K_DOBLE_INTERRUMPIR_MARCA")
    if not marca or Path(marca).exists():
        return
    hechos = int(os.environ.get("_S9K_DOBLE_GRUPOS", "0"))
    if hechos >= int(os.environ.get("S9K_DOBLE_INTERRUMPIR_TRAS", "1")):
        Path(marca).write_text(f"interrumpido pid={os.getpid()}")   # como el vigía de la parte D
        if os.environ.get("S9K_DOBLE_INTERRUMPIR_MODO") == "colgar":   # petición en curso que no termina sola
            time.sleep(120)
        os.kill(os.getpid(), signal.SIGKILL)
    os.environ["_S9K_DOBLE_GRUPOS"] = str(hechos + 1)


class _Config:
    max_caracteres_ventana = 1200
    correferencia = True


class AnalizadorContado(AnalizadorDoble):
    def analizar_ventana(self, chunks):
        _anotar("analisis_stanza", len(chunks))
        return super().analizar_ventana(chunks)

    def liberar(self):
        _anotar("liberaciones")


class MotorFases(MotorDoble):
    def __init__(self, con_stanza: bool) -> None:
        super().__init__()
        self.config = _Config()
        self.analizador = AnalizadorContado() if con_stanza else None
        if con_stanza:
            _anotar("motores_con_stanza")
        self.diagnostico = {"cargas": {}}

    def liberar_modelos(self):
        if self.analizador is not None:
            self.analizador.liberar()

    def analizar(self, chunks):
        lento = os.environ.get("S9K_DOBLE_ANALISIS_LENTO_MARCA")
        hechos = int(os.environ.get("_S9K_DOBLE_ANALIZADOS", "0"))
        if lento and not Path(lento).exists() and hechos >= 1:       # el 2.º grupo se queda analizando
            Path(lento).write_text(str(os.getpid()))
            time.sleep(120)
        os.environ["_S9K_DOBLE_ANALIZADOS"] = str(hechos + 1)
        res = self.analizador.analizar_ventana(chunks)
        return {"vault_id": chunks[0].vault_id, "ventanas": [[c.chunk_id for c in chunks]],
                "fragmentos": {c.chunk_id: {"texto": c.text} for c in chunks if c.chunk_id in res}}

    def process(self, chunks, ctx, analisis_precalculado=None):
        if analisis_precalculado is None:
            if self.analizador is None:      # como A: sin análisis ni Stanza, nada procesado (reintentable)
                return _todo_fallido(chunks, ctx, self)
            return super().process(chunks, ctx)
        _interrumpir_si_toca()
        _anotar("usos_precalculado")
        assert all(c.chunk_id in analisis_precalculado["fragmentos"] for c in chunks)
        real, self.analizador = self.analizador, type("SinStanza", (), {
            "analizar_ventana": lambda _s, cs: {c.chunk_id: type("R", (), {"menciones": [], "cadenas": [], "segundos": 0})()
                                                for c in cs}})()
        try:
            return super().process(chunks, ctx)
        finally:
            self.analizador = real


def _todo_fallido(chunks, ctx, motor):
    from datetime import datetime, timezone

    from s9k_contrato.comun import Issue, Severidad
    from s9k_contrato.conocimiento import BatchMetrics, BatchOutcome, EngineInfo, KnowledgeBatch
    from s9k_contrato.ids import derive_id
    from s9k_contrato.version import CONTRACT_VERSION
    issues = [Issue(issue_id=derive_id("iss", ctx.vault_id, ctx.run_id, "stanza_no_disponible", c.chunk_id),
                    code="stanza_no_disponible", severity=Severidad.error, message_es="sin análisis",
                    chunk_id=c.chunk_id, document_id=c.document_id, retryable=True) for c in chunks]
    return KnowledgeBatch(
        schema_version=CONTRACT_VERSION, batch_id=derive_id("bat", ctx.vault_id, ctx.job_id), vault_id=ctx.vault_id,
        run_id=ctx.run_id, job_id=ctx.job_id, config_snapshot_id=ctx.config_snapshot_id,
        engine=EngineInfo(name=motor.name, version=motor.version), created_at=datetime.now(timezone.utc),
        chunk_ids_failed=[c.chunk_id for c in chunks], issues=issues,
        metrics=BatchMetrics(chunks_received=len(chunks), chunks_processed=0, chunks_pending=0,
                             chunks_failed=len(chunks), wall_seconds=0, mentions=0, entities_new=0, entities_linked=0),
        outcome=BatchOutcome.fallido)


def crear_motor(**_):
    return MotorFases(con_stanza=bool(os.environ.get("S9K_STANZA_DIR")))


assert motor_doble_b5
