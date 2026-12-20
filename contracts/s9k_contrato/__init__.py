"""Contrato técnico común de S9-Knowledge, versión 1 (1.2.0).

Fuente única de los nombres de campo del contrato (docs/CONTRATO.md §1). Los
JSON Schema de `contracts/esquemas/v1/` se generan desde estos modelos.
"""
from .version import CONTRACT_VERSION, VERSION_CLAVE_LOGICA
from .comun import AmbitoRef, ElementoRef, NivelVisibilidad, combinar_restrictivo
from .fuente import SourceChunk
from .conocimiento import KnowledgeBatch
from .ejecucion import JobProgress
from .publicacion import Correction, PublicationReceipt
from .validacion import validar_lote

__all__ = [
    "CONTRACT_VERSION",
    "VERSION_CLAVE_LOGICA",
    "AmbitoRef",
    "ElementoRef",
    "NivelVisibilidad",
    "combinar_restrictivo",
    "SourceChunk",
    "KnowledgeBatch",
    "JobProgress",
    "PublicationReceipt",
    "Correction",
    "validar_lote",
]
