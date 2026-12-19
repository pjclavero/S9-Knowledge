"""Doble mínimo del motor de A para probar la ruta B5 (no extrae nada).

Por fragmento: una llamada al proveedor de generación y una consulta contextual
al lookup, como hace el motor real; si la llamada falla, el fragmento va a
fallidos. Nunca produce conocimiento.
"""
from __future__ import annotations

from datetime import datetime, timezone

from s9k_contrato.conocimiento import BatchMetrics, BatchOutcome, EngineInfo, KnowledgeBatch
from s9k_contrato.ids import derive_id
from s9k_contrato.motor import EntityProfile
from s9k_contrato.proveedores import FinishReason, GenerationRequest
from s9k_contrato.version import CONTRACT_VERSION


class MotorDoble:
    name, version = "doble-b5", "0"

    def process(self, chunks, ctx):
        hechos, fallidos = [], []
        for c in chunks:
            try:
                r = ctx.providers.generation.generate(GenerationRequest(prompt=c.text, max_tokens=64, privacy=c.privacy))
                ok = r.finish_reason == FinishReason.stop
            except Exception:
                ok = False
            ctx.lookup.find_contextual(ctx.vault_id, EntityProfile(name="Ana", privacy=c.privacy))
            (hechos if ok else fallidos).append(c.chunk_id)
        outcome = (BatchOutcome.completo_sin_hechos if not fallidos
                   else BatchOutcome.fallido if not hechos else BatchOutcome.parcial)
        return KnowledgeBatch(
            schema_version=CONTRACT_VERSION, batch_id=derive_id("bat", ctx.vault_id, ctx.job_id), vault_id=ctx.vault_id,
            run_id=ctx.run_id, job_id=ctx.job_id, config_snapshot_id=ctx.config_snapshot_id,
            engine=EngineInfo(name=self.name, version=self.version), created_at=datetime.now(timezone.utc),
            chunk_ids_processed=hechos, chunk_ids_failed=fallidos,
            metrics=BatchMetrics(chunks_received=len(chunks), chunks_processed=len(hechos), chunks_pending=0,
                                 chunks_failed=len(fallidos), wall_seconds=0, mentions=0, entities_new=0, entities_linked=0),
            outcome=outcome)


def crear_motor(**_):
    return MotorDoble()
