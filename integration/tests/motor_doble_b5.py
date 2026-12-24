"""Doble mínimo del motor de A para probar la ruta B5 (no extrae nada).

Reproduce la FORMA del motor de A que la comprobación observa: un analizador
con `analizar_ventana` y `carga_segundos`, funciones de módulo
`ejecutar_pasada(etapa, texto, puente, contexto=…)` y `verificar(…, identidad=)`,
y el comportamiento de A ante un fallo del proveedor en la verificación: lo
captura como error genérico no reintentable y cierra el lote como completo.
Nunca produce conocimiento.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

from s9k_contrato.comun import Issue, Severidad
from s9k_contrato.conocimiento import BatchMetrics, BatchOutcome, EngineInfo, KnowledgeBatch
from s9k_contrato.ids import derive_id
from s9k_contrato.motor import EntityProfile
from s9k_contrato.proveedores import FinishReason, GenerationRequest
from s9k_contrato.version import CONTRACT_VERSION

PAUSA_CARGA_S = 0.05
PAUSA_ANALISIS_S = 0.02


class AnalizadorDoble:
    def __init__(self) -> None:
        self.carga_segundos: dict[str, float] = {}

    def analizar_ventana(self, chunks):
        if "es" not in self.carga_segundos:
            t = time.monotonic()
            time.sleep(PAUSA_CARGA_S)
            self.carga_segundos["es"] = time.monotonic() - t
        time.sleep(PAUSA_ANALISIS_S)
        return {c.chunk_id: type("R", (), {"menciones": [], "cadenas": [], "segundos": PAUSA_ANALISIS_S})() for c in chunks}


def ejecutar_pasada(etapa, texto, puente, *, contexto=""):
    r = puente.generate(GenerationRequest(prompt=f"[{etapa}] instrucciones fijas\n{contexto}\nQ: {texto}\nA: ",
                                          max_tokens=64, privacy=puente.privacidad))
    return r.finish_reason == FinishReason.stop


def verificar(elementos, verificador, privacidad, *, identidad=False):
    try:
        verificador.generate(GenerationRequest(system="sistema de verificación", prompt=str(elementos),
                                               max_tokens=32, privacy=privacidad))
    except Exception:
        return ["verificacion_error_proveedor"]      # como A: genérico y no reintentable
    return []


class _Puente:
    def __init__(self, gen, privacidad):
        self.generate, self.privacidad = gen.generate, privacidad


class MotorDoble:
    name, version = "doble-b5", "0"

    def __init__(self) -> None:
        self.analizador = AnalizadorDoble()

    def process(self, chunks, ctx):
        hechos, fallidos, issues = [], [], {}

        def incidencia(code, ch, retryable):
            iid = derive_id("iss", ctx.vault_id, ctx.run_id, code, ch.chunk_id)
            issues[iid] = Issue(issue_id=iid, code=code, severity=Severidad.error, message_es=code.replace("_", " "),
                                chunk_id=ch.chunk_id, document_id=ch.document_id, retryable=retryable)

        res = self.analizador.analizar_ventana(chunks) if chunks else {}
        for c in chunks:
            assert c.chunk_id in res
            p = _Puente(ctx.providers.generation, c.privacy)
            try:
                ok = ejecutar_pasada("E", c.text, p, contexto="Ana") and ejecutar_pasada("R", c.text, p)
            except Exception:
                ok = False
            ctx.lookup.find_contextual(ctx.vault_id, EntityProfile(name="Ana", privacy=c.privacy))
            if not ok:
                fallidos.append(c.chunk_id)
                incidencia("error_proveedor", c, True)
                continue
            for code in verificar([{"id": "x"}], ctx.providers.verification, c.privacy):
                incidencia(code, c, False)
            hechos.append(c.chunk_id)
        outcome = (BatchOutcome.completo_sin_hechos if not fallidos
                   else BatchOutcome.fallido if not hechos else BatchOutcome.parcial)
        return KnowledgeBatch(
            schema_version=CONTRACT_VERSION, batch_id=derive_id("bat", ctx.vault_id, ctx.job_id), vault_id=ctx.vault_id,
            run_id=ctx.run_id, job_id=ctx.job_id, config_snapshot_id=ctx.config_snapshot_id,
            engine=EngineInfo(name=self.name, version=self.version), created_at=datetime.now(timezone.utc),
            chunk_ids_processed=hechos, chunk_ids_failed=fallidos, issues=list(issues.values()),
            ambito=getattr(ctx, "ambito", None),   # 1.2.0: el motor transporta el ámbito del contexto
            metrics=BatchMetrics(chunks_received=len(chunks), chunks_processed=len(hechos), chunks_pending=0,
                                 chunks_failed=len(fallidos), wall_seconds=0, mentions=0, entities_new=0, entities_linked=0),
            outcome=outcome)


def crear_motor(**_):
    return MotorDoble()
