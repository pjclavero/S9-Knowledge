"""Versión del contrato. SemVer: MAJOR rompe compatibilidad; MINOR añade campos opcionales."""

CONTRACT_VERSION = "1.0.0"
CONTRACT_MAJOR = CONTRACT_VERSION.split(".")[0]

#: Patrón de `schema_version` aceptado por esta implementación (mismo MAJOR).
SCHEMA_VERSION_PATTERN = rf"^{CONTRACT_MAJOR}\.\d+\.\d+$"
