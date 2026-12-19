"""Códigos de error del contrato, con su explicación en castellano.

Un código es estable: los equipos lo usan en registros, recibos y pruebas.
Añadir un código es un cambio MINOR; cambiar el significado de uno, MAJOR.
"""
from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class CodigoError(StrEnum):
    # Estructura
    ESQUEMA_INVALIDO = "ESQUEMA_INVALIDO"
    VERSION_INCOMPATIBLE = "VERSION_INCOMPATIBLE"
    ID_DUPLICADO = "ID_DUPLICADO"
    REFERENCIA_ROTA = "REFERENCIA_ROTA"
    # Aislamiento
    AISLAMIENTO_BOVEDA = "AISLAMIENTO_BOVEDA"
    # Semántica
    PREDICADO_GENERICO = "PREDICADO_GENERICO"
    ETIQUETA_NO_CASTELLANO = "ETIQUETA_NO_CASTELLANO"
    OBJETO_AMBIGUO = "OBJETO_AMBIGUO"
    RESOLUCION_INCOHERENTE = "RESOLUCION_INCOHERENTE"
    # Evidencia
    EVIDENCIA_INSUFICIENTE = "EVIDENCIA_INSUFICIENTE"
    ANCLAJE_INEXACTO = "ANCLAJE_INEXACTO"
    SOPORTE_NO_COMPROBADO = "SOPORTE_NO_COMPROBADO"
    # Estado y cobertura
    ESTADO_INCOHERENTE = "ESTADO_INCOHERENTE"
    ACEPTACION_INDEBIDA = "ACEPTACION_INDEBIDA"
    EXTREMO_NO_PUBLICABLE = "EXTREMO_NO_PUBLICABLE"


MENSAJES_ES: dict[CodigoError, str] = {
    CodigoError.ESQUEMA_INVALIDO: "El objeto no cumple el esquema del contrato.",
    CodigoError.VERSION_INCOMPATIBLE: "La versión del contrato no es compatible con esta implementación.",
    CodigoError.ID_DUPLICADO: "Dos objetos del mismo lote tienen el mismo identificador.",
    CodigoError.REFERENCIA_ROTA: "Se referencia un objeto que no existe en el lote ni está declarado como existente.",
    CodigoError.AISLAMIENTO_BOVEDA: "El objeto pertenece a otra bóveda.",
    CodigoError.PREDICADO_GENERICO: "Predicado genérico que oculta el significado real de la relación.",
    CodigoError.ETIQUETA_NO_CASTELLANO: "Etiqueta visible que no está en castellano.",
    CodigoError.OBJETO_AMBIGUO: "Una afirmación debe tener exactamente una entidad objeto o un valor.",
    CodigoError.RESOLUCION_INCOHERENTE: "El estado de resolución de la mención no concuerda con sus datos.",
    CodigoError.EVIDENCIA_INSUFICIENTE: "Un hecho sustentado necesita al menos una evidencia anclada.",
    CodigoError.ANCLAJE_INEXACTO: "La cita no coincide con el texto del fragmento en esas posiciones.",
    CodigoError.SOPORTE_NO_COMPROBADO: "No consta que la evidencia sustente la afirmación completa.",
    CodigoError.ESTADO_INCOHERENTE: "El estado declarado no concuerda con lo procesado y lo pendiente.",
    CodigoError.ACEPTACION_INDEBIDA: "Aceptación automática de algo que no está sustentado.",
    CodigoError.EXTREMO_NO_PUBLICABLE: "Un hecho publicable apunta a una entidad que no es publicable ni está ya publicada.",
}


class Violacion(BaseModel):
    """Incumplimiento del contrato detectado por un validador."""

    model_config = ConfigDict(extra="forbid")

    code: CodigoError
    path: str
    message_es: str


def violacion(code: CodigoError, path: str, detalle: str = "") -> Violacion:
    texto = MENSAJES_ES[code] + (f" {detalle}" if detalle else "")
    return Violacion(code=code, path=path, message_es=texto)


class ContratoInvalido(ValueError):
    """Excepción con la lista de violaciones encontradas."""

    def __init__(self, violaciones: list[Violacion]):
        self.violaciones = violaciones
        super().__init__("; ".join(f"{v.code}@{v.path}" for v in violaciones))
