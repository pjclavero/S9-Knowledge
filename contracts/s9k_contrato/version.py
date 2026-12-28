"""Versión del contrato. SemVer: MAJOR rompe compatibilidad; MINOR añade campos opcionales; PATCH corrige una regla sin cambiar campos."""

CONTRACT_VERSION = "1.2.1"
CONTRACT_MAJOR = CONTRACT_VERSION.split(".")[0]

#: Patrón de `schema_version` aceptado por esta implementación (mismo MAJOR).
SCHEMA_VERSION_PATTERN = rf"^{CONTRACT_MAJOR}\.\d+\.\d+$"

#: Versión de la fórmula de `publicacion.clave_logica_afirmacion` (1.2.0). El
#: escritor la persiste junto a cada clave para poder migrarla (PROPUESTA §4.3).
VERSION_CLAVE_LOGICA = 2
