"""Tipos comunes del contrato (v1 §5.3, §5.4)."""
from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .ids import CONFIG_ID_PATTERN, ID_PATTERN, SHA256_PATTERN, VAULT_ID_PATTERN
from .version import SCHEMA_VERSION_PATTERN

VaultId = Annotated[str, Field(pattern=VAULT_ID_PATTERN, description="Identidad interna y estable de la bóveda; no es el nombre de un juego ni de una obra.")]
ObjId = Annotated[str, Field(pattern=ID_PATTERN, description="<prefijo>:<vault_id>:<hash>; ver ids.py")]
ConfigId = Annotated[str, Field(pattern=CONFIG_ID_PATTERN)]
Sha256 = Annotated[str, Field(pattern=SHA256_PATTERN)]
SchemaVersion = Annotated[str, Field(pattern=SCHEMA_VERSION_PATTERN)]
CodigoSemantico = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,63}$", description="Código estable interno, no visible al usuario.")]


class Modelo(BaseModel):
    """Base de todos los DTO: campos desconocidos prohibidos."""

    model_config = ConfigDict(extra="forbid", use_enum_values=False)


class Etiqueta(Modelo):
    """Tipo o predicado: código estable interno + etiqueta visible en castellano.

    La ontología es abierta: un tipo o predicado nuevo se admite con su código y
    su etiqueta castellana, sin mapearlo a la fuerza a una categoría previa
    (`is_new` = descubierto en esta ejecución).
    """

    code: CodigoSemantico
    label_es: str = Field(min_length=1, max_length=120, description="Texto visible al usuario, en castellano.")
    is_new: bool = False


class PrivacyClass(StrEnum):
    """Clase de privacidad de un documento. `reservado` nunca sale a un proveedor externo.

    Sustituye a `PrivacyClass` y `allows_external_providers` de
    `legacy/v3/data-engine/app/knowledge_v3/contracts/source_asset.py@v3-archivada`:
    la decisión pasa a una sola función, `proveedores.puede_enviar`.
    """

    publico = "publico"
    privado = "privado"
    reservado = "reservado"


class TemporalPrecision(StrEnum):
    exacta = "exacta"
    intervalo = "intervalo"
    aproximada = "aproximada"
    relativa = "relativa"
    desconocida = "desconocida"


class RelacionTemporal(StrEnum):
    antes = "antes"
    despues = "despues"
    durante = "durante"
    simultaneo = "simultaneo"


class TemporalValue(Modelo):
    """Tiempo del mundo o del documento, separado del tiempo de ingesta (v1 §5.3).

    Se conserva tal como lo documenta la fuente: un calendario ficticio o una
    fecha histórica no se convierten. Una novela sin año no recibe la fecha del
    sistema: `precision = desconocida`.
    """

    precision: TemporalPrecision
    calendar: str = Field(default="desconocido", description="'gregoriano', el nombre del calendario del documento o 'desconocido'.")
    start: str | None = Field(default=None, description="Inicio tal como se documenta; ISO 8601 solo si el calendario es gregoriano.")
    end: str | None = None
    original_text: str | None = Field(default=None, description="Expresión temporal literal de la fuente.")
    relative_to_id: ObjId | None = Field(default=None, description="Afirmación o evento de referencia, si es relativa.")
    relation: RelacionTemporal | None = None

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if self.precision == TemporalPrecision.relativa and not (self.relative_to_id and self.relation):
            raise ValueError("una temporalidad relativa necesita relative_to_id y relation")
        if self.precision == TemporalPrecision.desconocida and (self.start or self.end):
            raise ValueError("una temporalidad desconocida no lleva fechas")
        if self.precision == TemporalPrecision.intervalo and not (self.start or self.end):
            raise ValueError("un intervalo necesita start o end")
        return self


class ValueKind(StrEnum):
    texto = "texto"
    numero = "numero"
    cantidad = "cantidad"
    fecha = "fecha"
    booleano = "booleano"
    enumerado = "enumerado"


class TypedValue(Modelo):
    """Valor literal tipado de un atributo. Conserva siempre el texto original."""

    kind: ValueKind
    original_text: str = Field(min_length=1)
    text_es: str | None = Field(default=None, description="Normalización en castellano, si procede; el original no se pierde.")
    number: float | None = None
    unit: str | None = None
    boolean: bool | None = None
    temporal: TemporalValue | None = None

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if self.kind in (ValueKind.numero, ValueKind.cantidad) and self.number is None:
            raise ValueError("un valor numérico necesita number")
        if self.kind == ValueKind.cantidad and not self.unit:
            raise ValueError("una cantidad necesita unit")
        if self.kind == ValueKind.booleano and self.boolean is None:
            raise ValueError("un valor booleano necesita boolean")
        if self.kind == ValueKind.fecha and self.temporal is None:
            raise ValueError("un valor de fecha necesita temporal")
        return self


class Severidad(StrEnum):
    info = "info"
    aviso = "aviso"
    error = "error"


class Issue(Modelo):
    """Incidencia de procesamiento visible en la web (v1 §5.7)."""

    issue_id: ObjId
    code: CodigoSemantico = Field(description="p. ej. 'respuesta_truncada', 'ocr_ilegible', 'plazo_agotado', 'modelo_no_disponible'")
    severity: Severidad
    message_es: str = Field(min_length=1)
    chunk_id: ObjId | None = None
    document_id: ObjId | None = None
    retryable: bool = False


class Usage(Modelo):
    """Consumo de una llamada o de un conjunto de llamadas a IA."""

    calls: int = Field(default=0, ge=0)
    failures: int = Field(default=0, ge=0)
    retries: int = Field(default=0, ge=0)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    inference_seconds: float = Field(default=0, ge=0)
    cold_load_seconds: float = Field(default=0, ge=0, description="Carga en frío del modelo, contabilizada aparte.")
    queue_seconds: float = Field(default=0, ge=0)


class ModelRef(Modelo):
    """Modelo concreto usado (para trazabilidad; no es una dependencia del producto)."""

    provider_id: str
    capability: str
    model: str
    digest: str | None = None
    context_tokens: int | None = Field(default=None, ge=1)
