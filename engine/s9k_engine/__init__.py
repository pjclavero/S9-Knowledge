"""Motor de conocimiento de S9-Knowledge (Equipo A, B02.4, DO-12).

Stanza + LangExtract (+ Sentence Transformers dentro de la búsqueda de
candidatos de B) detrás de `KnowledgeEngine.process(chunks, context)`.
"""
from .engine import ConfiguracionMotor, MotorIntegrado, crear_motor

__all__ = ["ConfiguracionMotor", "MotorIntegrado", "crear_motor"]
