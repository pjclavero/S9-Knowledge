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
    # 1.2.0: ámbitos, temporalidad, visibilidad y revelaciones
    AISLAMIENTO_AMBITO = "AISLAMIENTO_AMBITO"
    TIEMPO_SIN_EXPRESION_ORIGINAL = "TIEMPO_SIN_EXPRESION_ORIGINAL"
    TIEMPO_DE_INGESTA = "TIEMPO_DE_INGESTA"
    VISIBILIDAD_AMPLIADA = "VISIBILIDAD_AMPLIADA"
    EQUIVALENCIA_EXPUESTA = "EQUIVALENCIA_EXPUESTA"
    EQUIVALENCIA_NO_COMPROBABLE = "EQUIVALENCIA_NO_COMPROBABLE"
    CONTEXTO_NO_COMPROBABLE = "CONTEXTO_NO_COMPROBABLE"
    REVELACION_INDEBIDA = "REVELACION_INDEBIDA"
    CLASIFICACION_INVALIDA = "CLASIFICACION_INVALIDA"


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
    CodigoError.AISLAMIENTO_AMBITO: "El objeto pertenece a un ámbito ajeno a la cadena de ámbitos del lote (p. ej. una partida hermana).",
    CodigoError.TIEMPO_SIN_EXPRESION_ORIGINAL: "Una temporalidad con precisión conocida no conserva la expresión original de la fuente.",
    CodigoError.TIEMPO_DE_INGESTA: "La fecha del mundo coincide con la de ingesta y no figura en la expresión original.",
    CodigoError.VISIBILIDAD_AMPLIADA: "La restricción propuesta es menos restrictiva que su fuente o incomparable con ella.",
    CodigoError.EQUIVALENCIA_EXPUESTA: "Una fusión sustentada solo por evidencias más restrictivas revelaría una equivalencia oculta; debe proponerse como equivalencia.",
    CodigoError.EQUIVALENCIA_NO_COMPROBABLE: "Una fusión del motor afecta a una entidad cuyo nivel de visibilidad no consta en el lote (p. ej. ya publicada); el escritor la comprueba con el nivel publicado (fusion_revela_equivalencia).",
    CodigoError.CONTEXTO_NO_COMPROBABLE: "El contexto previo de un fragmento no tiene ámbito o nivel comprobables (fragmento previo no proporcionado o sin declarar); el escritor lo resuelve antes de publicar.",
    CodigoError.REVELACION_INDEBIDA: "El motor no concede revelaciones: una propuesta no puede estar aceptada ni dirigirse a un usuario.",
    CodigoError.CLASIFICACION_INVALIDA: "Clasificación no admitida: el motor propone «denegado» o una restricción del modelo sin evidencias.",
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
