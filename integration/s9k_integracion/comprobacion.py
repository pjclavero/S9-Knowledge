"""B5: ruta de comprobación `SourceChunk -> motor real de A -> KnowledgeBatch`.

No es un extractor: importa el motor de A (`KnowledgeEngine`) por su nombre de
módulo y le entrega fragmentos, proveedores y lookup de B. No hay escritor ni
Neo4j: el lote se valida con `validar_lote` y se guarda como JSON para el
evaluador. Si el motor de A no está instalado, falla con `MotorNoDisponible`;
nunca lo sustituye por otra cosa.

Uso (configuración fuera del repositorio, sin secretos):

    python -m s9k_integracion.comprobacion --config <fichero.toml> \
        --fichero <documento> --boveda <vault_id> --ruta-relativa <ruta> \
        --idioma es --salida <lote.json>
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from s9k_contrato.comun import PrivacyClass
from s9k_contrato.conocimiento import BatchOutcome, KnowledgeBatch
from s9k_contrato.errores import Violacion
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import config_id, derive_id, sha256_de
from s9k_contrato.motor import EngineContext, EngineSettings, KnowledgeEngine
from s9k_contrato.proveedores import ProviderConfig
from s9k_contrato.validacion import validar_lote

from .busqueda import BusquedaCandidatos
from .documentos import leer_fuente
from .embeddings import ConfigEmbeddings
from .errores import AislamientoBoveda, MotorNoDisponible
from .fragmentacion import fragmentar
from .proveedores import construir_proveedores

MOTOR_POR_DEFECTO = "s9k_engine:crear_motor"


def cargar_motor(especificacion: str = MOTOR_POR_DEFECTO) -> KnowledgeEngine:
    """`modulo:objeto`. Si el objeto es invocable sin argumentos y no es ya un motor, se invoca."""
    modulo, _, nombre = especificacion.partition(":")
    try:
        mod = importlib.import_module(modulo)
    except ImportError as exc:
        raise MotorNoDisponible(f"motor de A no instalado ({modulo}): no hay sustituto") from exc
    obj = getattr(mod, nombre or "crear_motor", None)
    if obj is None:
        raise MotorNoDisponible(f"{modulo} no expone {nombre!r}")
    motor = obj if hasattr(obj, "process") and not isinstance(obj, type) else obj()
    if not hasattr(motor, "process"):
        raise MotorNoDisponible(f"{especificacion} no produce un KnowledgeEngine")
    return motor


@dataclass
class ResultadoComprobacion:
    batch: KnowledgeBatch
    violaciones: list[Violacion]
    contabilidad: list[str]
    segundos: float

    @property
    def valido(self) -> bool:
        return not self.violaciones and not self.contabilidad


def comprobar_contabilidad(batch: KnowledgeBatch, chunks: Sequence[SourceChunk]) -> list[str]:
    """Comprobación propia de B: ningún fragmento se pierde ni se declara completo sin serlo."""
    errores: list[str] = []
    esperados = {c.chunk_id for c in chunks}
    p, q, f = set(batch.chunk_ids_processed), set(batch.chunk_ids_pending), set(batch.chunk_ids_failed)
    if (p & q) or (p & f) or (q & f):
        errores.append("un fragmento figura en más de un estado")
    if p | q | f != esperados:
        errores.append(f"fragmentos no contabilizados: {sorted(esperados - (p | q | f))}; ajenos: {sorted((p | q | f) - esperados)}")
    if batch.outcome in (BatchOutcome.completo, BatchOutcome.completo_sin_hechos) and (q or f):
        errores.append("lote declarado completo con fragmentos pendientes o fallidos")
    return errores


def ejecutar(motor: KnowledgeEngine, chunks: Sequence[SourceChunk], contexto: EngineContext) -> ResultadoComprobacion:
    bovedas = {c.vault_id for c in chunks}
    if bovedas != {contexto.vault_id}:
        raise AislamientoBoveda(f"fragmentos de bóvedas {sorted(bovedas)} para el contexto {contexto.vault_id}")
    t0 = time.monotonic()
    batch = motor.process(list(chunks), contexto)
    dur = time.monotonic() - t0
    if not isinstance(batch, KnowledgeBatch):
        batch = KnowledgeBatch.model_validate(batch)
    viol = validar_lote(batch, {c.chunk_id: c for c in chunks})
    return ResultadoComprobacion(batch, viol, comprobar_contabilidad(batch, chunks), dur)


def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Ruta de comprobación B5 (sin escritor ni Neo4j)")
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--fichero", required=True, type=Path)
    ap.add_argument("--boveda", required=True)
    ap.add_argument("--ruta-relativa", required=True)
    ap.add_argument("--idioma", default="und")
    ap.add_argument("--privacidad", default="privado", choices=[p.value for p in PrivacyClass])
    ap.add_argument("--revision", type=int, default=1)
    ap.add_argument("--salida", required=True, type=Path)
    a = ap.parse_args(argv)

    cfg: dict[str, Any] = tomllib.loads(a.config.read_text(encoding="utf-8"))
    datos = a.fichero.read_bytes()
    source_hash = sha256_de(datos)
    snapshot = config_id(json.dumps(cfg.get("proveedores", []), sort_keys=True),
                         json.dumps(cfg.get("embeddings", {}), sort_keys=True), cfg.get("motor", MOTOR_POR_DEFECTO))
    run_id = derive_id("run", a.boveda, source_hash, snapshot)
    job_id = derive_id("job", a.boveda, run_id)
    doc = leer_fuente(datos, nombre=a.fichero.name)
    chunks = fragmentar(doc, vault_id=a.boveda, vault_path=a.ruta_relativa, source_hash=source_hash,
                        document_revision=a.revision, run_id=run_id, job_id=job_id,
                        config_snapshot_id=snapshot, language=a.idioma,
                        privacy=PrivacyClass(a.privacidad),
                        max_caracteres=int(cfg.get("fragmentacion", {}).get("max_caracteres", 4000)))
    emb_cfg = ConfigEmbeddings(**cfg["embeddings"]) if "embeddings" in cfg else None
    provs = construir_proveedores([ProviderConfig.model_validate(p) for p in cfg.get("proveedores", [])],
                                  endpoints=cfg.get("endpoints", {}), embeddings=emb_cfg)
    lookup = BusquedaCandidatos(provs.embeddings)
    ctx = EngineContext(vault_id=a.boveda, run_id=run_id, job_id=job_id, config_snapshot_id=snapshot,
                        deadline_seconds=float(cfg.get("plazo_s", 7200)), providers=provs, lookup=lookup,
                        settings=EngineSettings.model_validate(cfg.get("motor_ajustes", {})))
    res = ejecutar(cargar_motor(cfg.get("motor", MOTOR_POR_DEFECTO)), chunks, ctx)
    a.salida.write_text(res.batch.model_dump_json(indent=2), encoding="utf-8")
    resumen = {"fragmentos": len(chunks), "paginas_sin_texto": doc.paginas_sin_texto,
               "paginas_ilegibles": doc.paginas_ilegibles, "notas_proveedores": provs.notas,
               "outcome": res.batch.outcome.value, "segundos": round(res.segundos, 3),
               "violaciones": [v.model_dump(mode="json") for v in res.violaciones],
               "contabilidad": res.contabilidad}
    print(json.dumps(resumen, ensure_ascii=False, indent=2))
    return 0 if res.valido else 1


if __name__ == "__main__":
    sys.exit(_main())
