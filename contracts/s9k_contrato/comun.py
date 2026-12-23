"""Tipos comunes del contrato (v1 §5.3, §5.4).

1.2.0 (docs/PROPUESTA_CONTRATO_1_2.md): ámbitos de conocimiento, niveles de
visibilidad con su orden parcial, referencias a elementos, temporalidad
ampliada y normalización canónica de valores para la clave lógica.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .ids import CONFIG_ID_PATTERN, ID_PATTERN, SHA256_PATTERN, VAULT_ID_PATTERN, prefijo_de, vault_de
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
    # 1.2.0
    anio = "anio"                        # solo el año; no se completan mes ni día
    periodo = "periodo"                  # periodo nombrado («durante la Tercera Era»)
    duracion = "duracion"                # «durante tres días», sin fechas
    orden_narrativo = "orden_narrativo"  # solo se conoce el orden en el relato
    orden_sesion = "orden_sesion"        # el acontecimiento ocurre durante una sesión de juego


class TipoCalendario(StrEnum):
    """Tipo del calendario de una expresión temporal (1.2.0)."""

    gregoriano = "gregoriano"
    historico_no_gregoriano = "historico_no_gregoriano"
    ficticio = "ficticio"
    desconocido = "desconocido"


class Granularidad(StrEnum):
    """Granularidad de lo escrito (1.2.0). Obligación del motor: nunca más fina que la fuente."""

    instante = "instante"
    dia = "dia"
    mes = "mes"
    estacion = "estacion"
    anio = "anio"
    decada = "decada"
    siglo = "siglo"
    era = "era"
    sesion = "sesion"
    desconocida = "desconocida"


class AnclaRelativa(StrEnum):
    """Respecto a qué se mide una temporalidad relativa (1.2.0)."""

    presente_narrativo = "presente_narrativo"
    presente_sesion = "presente_sesion"
    objeto = "objeto"   # relative_to_id: afirmación o evento de referencia


class Duracion(Modelo):
    """Duración o desplazamiento tal como lo expresa la fuente (1.2.0)."""

    amount: float | None = Field(default=None, ge=0)
    unit: str = Field(min_length=1, description="Unidad literal de la fuente; no se convierte.")
    original_text: str = Field(min_length=1)
    approximate: bool = False


#: Fecha gregoriana con forma ISO 8601 al nivel de año, año-mes o fecha.
_ISO_FECHA = re.compile(r"^-?\d{1,6}(-(0[1-9]|1[0-2])(-(0[1-9]|[12]\d|3[01]))?)?$")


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
    # 1.2.0 — todos opcionales; las reglas nuevas solo afectan a estos campos y
    # a las precisiones nuevas: ningún valor válido en 1.1.0 se rechaza.
    calendar_kind: TipoCalendario | None = Field(default=None, description="None = sin declarar (equivale a desconocido).")
    granularity: Granularidad | None = None
    open_end: bool = Field(default=False, description="Vigencia que sigue abierta («desde 1302»): start sin end.")
    period_entity_id: ObjId | None = Field(default=None, description="Periodo nombrado como entidad.")
    relative_anchor: AnclaRelativa | None = Field(default=None, description="None = regla 1.1.0 (relative_to_id + relation).")
    offset: Duracion | None = Field(default=None, description="Desplazamiento de una relativa («cinco años antes»).")
    duration: Duracion | None = None
    narrative_index: int | None = Field(default=None, ge=0)
    session_id: ObjId | None = Field(default=None, description="Sesión durante la que ocurre el acontecimiento (orden_sesion).")
    session_order: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        P = TemporalPrecision
        if self.precision == P.relativa:
            if self.relative_anchor is None or self.relative_anchor == AnclaRelativa.objeto:
                if not (self.relative_to_id and self.relation):
                    raise ValueError("una temporalidad relativa a un objeto necesita relative_to_id y relation")
            else:
                if not self.relation:
                    raise ValueError("una temporalidad relativa necesita relation")
                if self.relative_to_id:
                    raise ValueError("relative_to_id solo con relative_anchor = objeto")
                if self.relative_anchor == AnclaRelativa.presente_sesion and not self.session_id:
                    raise ValueError("presente_sesion necesita session_id: sin sesión, dos expresiones iguales se confundirían")
        elif self.relative_anchor is not None:
            raise ValueError("relative_anchor solo con precisión relativa")
        if self.offset is not None and self.precision != P.relativa:
            raise ValueError("offset solo con precisión relativa")
        if self.precision == P.desconocida and (self.start or self.end):
            raise ValueError("una temporalidad desconocida no lleva fechas")
        if self.precision == P.intervalo and not (self.start or self.end):
            raise ValueError("un intervalo necesita start o end")
        if self.precision == P.anio and (not self.start or self.end):
            raise ValueError("una precisión de año lleva start y no end")
        if self.precision == P.periodo and not (self.period_entity_id or self.original_text):
            raise ValueError("un periodo necesita period_entity_id u original_text")
        if self.period_entity_id and prefijo_de(self.period_entity_id) != "ent":
            raise ValueError("period_entity_id debe ser una entidad")
        if self.precision == P.duracion and self.duration is None:
            raise ValueError("una duración necesita duration")
        if self.precision == P.orden_narrativo and self.narrative_index is None and not (self.relative_to_id and self.relation):
            raise ValueError("un orden narrativo necesita narrative_index o relative_to_id y relation")
        if (self.session_id is None) != (self.session_order is None):
            raise ValueError("session_id y session_order van juntos")
        if self.session_id and prefijo_de(self.session_id) != "ses":
            raise ValueError("session_id debe ser una sesión")
        if self.precision == P.orden_sesion and self.session_id is None:
            raise ValueError("un orden de sesión necesita session_id y session_order")
        if self.open_end and (not self.start or self.end):
            raise ValueError("open_end exige start y ningún end")
        self._calendario_coherente()
        return self

    def _calendario_coherente(self) -> None:
        """Coherencia entre `calendar` y `calendar_kind` (solo si se declara el tipo)."""
        k = self.calendar_kind
        if k is None:
            return
        nombre = (self.calendar or "").strip().casefold()
        if k == TipoCalendario.gregoriano:
            if nombre != "gregoriano":
                raise ValueError("calendar_kind gregoriano exige calendar = 'gregoriano'")
            for v in (self.start, self.end):
                if v is not None and not _ISO_FECHA.match(v.strip()):
                    raise ValueError(f"fecha gregoriana sin forma ISO 8601: {v!r}")
        elif k == TipoCalendario.desconocido:
            if nombre != "desconocido":
                raise ValueError("calendar_kind desconocido exige calendar = 'desconocido'")
        elif nombre in ("gregoriano", "desconocido", ""):
            raise ValueError("un calendario ficticio o histórico no gregoriano necesita su nombre o código en calendar")


class ValueKind(StrEnum):
    texto = "texto"
    numero = "numero"
    cantidad = "cantidad"
    fecha = "fecha"
    booleano = "booleano"
    enumerado = "enumerado"


class ComparadorValor(StrEnum):
    """Cómo acota la fuente un valor numérico (1.2.0): «al menos 12» no es «12»."""

    igual = "igual"
    al_menos = "al_menos"
    como_maximo = "como_maximo"
    mas_de = "mas_de"
    menos_de = "menos_de"
    aproximado = "aproximado"


class TypedValue(Modelo):
    """Valor literal tipado de un atributo. Conserva siempre el texto original."""

    kind: ValueKind
    original_text: str = Field(min_length=1)
    text_es: str | None = Field(default=None, description="Normalización en castellano, si procede; el original no se pierde.")
    number: float | None = None
    unit: str | None = None
    boolean: bool | None = None
    temporal: TemporalValue | None = None
    comparator: ComparadorValor | None = Field(
        default=None, description="Acotación del número en la fuente (1.2.0). None = sin declarar (equivale a igual).")

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if self.comparator is not None and self.kind not in (ValueKind.numero, ValueKind.cantidad):
            raise ValueError("comparator solo con valores numéricos")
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


# =================================================================== 1.2.0
# Organización, visibilidad, identidad canónica y comparación de periodos.
# Diseño: docs/PROPUESTA_CONTRATO_1_2.md (§3, §4, §5.1).


# ----------------------------------------------------------------- visibilidad
class NivelVisibilidad(StrEnum):
    """Quién puede ver un elemento de conocimiento. Independiente de `PrivacyClass`,
    que solo decide qué puede enviarse a un proveedor de IA."""

    general = "general"
    referencia = "referencia"
    campana = "campana"
    partida = "partida"
    grupo = "grupo"
    personaje = "personaje"
    usuario = "usuario"
    director = "director"
    secreto = "secreto"
    futuro = "futuro"
    pendiente_clasificacion = "pendiente_clasificacion"
    denegado = "denegado"


_N = NivelVisibilidad
#: Aristas «a es menos restrictivo que b» (a < b). El orden parcial es su cierre
#: transitivo. Restringir = reducir la audiencia: lo de la dirección de una
#: partida lo ve un subconjunto de quien ve la partida. Personaje, grupo,
#: usuario y referencia no se comparan con la dirección: su audiencia no está
#: contenida en la otra.
_ARISTAS: frozenset[tuple[NivelVisibilidad, NivelVisibilidad]] = frozenset(
    {(_N.general, _N.campana), (_N.campana, _N.partida), (_N.partida, _N.grupo),
     (_N.grupo, _N.personaje), (_N.general, _N.referencia), (_N.general, _N.usuario),
     (_N.partida, _N.director), (_N.director, _N.futuro), (_N.director, _N.secreto)}
    | {(n, _N.pendiente_clasificacion) for n in _N if n not in (_N.pendiente_clasificacion, _N.denegado)}
    | {(_N.pendiente_clasificacion, _N.denegado)}
)


def _cierre(aristas: frozenset[tuple[NivelVisibilidad, NivelVisibilidad]]) -> frozenset[tuple[NivelVisibilidad, NivelVisibilidad]]:
    menor = set(aristas)
    while True:
        nuevas = {(a, d) for (a, b) in menor for (c, d) in menor if b == c} - menor
        if not nuevas:
            return frozenset(menor)
        menor |= nuevas


#: Pares (a, b) con a estrictamente menos restrictivo que b.
MENOS_RESTRICTIVO: frozenset[tuple[NivelVisibilidad, NivelVisibilidad]] = _cierre(_ARISTAS)

Comparacion = Literal["menor", "igual", "mayor", "incomparable"]


def comparar_restriccion(a: NivelVisibilidad, b: NivelVisibilidad) -> Comparacion:
    """`menor` si a es menos restrictivo que b; `mayor` si lo es más."""
    a, b = NivelVisibilidad(a), NivelVisibilidad(b)
    if a == b:
        return "igual"
    if (a, b) in MENOS_RESTRICTIVO:
        return "menor"
    if (b, a) in MENOS_RESTRICTIVO:
        return "mayor"
    return "incomparable"


def combinar_restrictivo(*niveles: NivelVisibilidad | None) -> NivelVisibilidad:
    """El nivel más restrictivo de todos. Nunca el más permisivo.

    `None` (sin clasificación) cuenta como `pendiente_clasificacion`. Dos niveles
    incomparables dan `pendiente_clasificacion`: hace falta decisión humana. Uso
    interno del escritor; en la salida del motor una propuesta incomparable con
    su fuente es `VISIBILIDAD_AMPLIADA` (validacion.py).
    """
    if not niveles:
        raise ValueError("combinar_restrictivo necesita al menos un nivel")
    actual = NivelVisibilidad.pendiente_clasificacion if niveles[0] is None else NivelVisibilidad(niveles[0])
    for n in niveles[1:]:
        n = NivelVisibilidad.pendiente_clasificacion if n is None else NivelVisibilidad(n)
        c = comparar_restriccion(actual, n)
        if c == "menor":
            actual = n
        elif c == "incomparable":
            # Ninguno de los dos contiene al otro: cuarentena (denegado es
            # comparable con todo, así que aquí nunca interviene).
            actual = NivelVisibilidad.pendiente_clasificacion
    return actual


# ----------------------------------------------------------------- ámbitos
class NivelAmbito(StrEnum):
    """Nivel de un ámbito de conocimiento. Todos opcionales salvo la bóveda."""

    boveda = "boveda"
    mundo = "mundo"
    sistema = "sistema"
    obra = "obra"
    ambientacion = "ambientacion"
    campana = "campana"
    partida = "partida"


#: Ámbitos particulares: sus acontecimientos no se comparten con ámbitos hermanos.
AMBITOS_PARTICULARES = frozenset({NivelAmbito.campana, NivelAmbito.partida})


class AmbitoRef(Modelo):
    """Ámbito de conocimiento con su cadena de ancestros (sin hermanos)."""

    ambito_id: ObjId = Field(description="Prefijo `amb`.")
    nivel: NivelAmbito
    cadena: list[ObjId] = Field(default_factory=list, max_length=8,
                                description="Ancestros desde la raíz, sin el propio.")

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        ids = [self.ambito_id, *self.cadena]
        if any(prefijo_de(i) != "amb" for i in ids):
            raise ValueError("un ámbito y su cadena solo contienen ids de ámbito (amb)")
        if len({vault_de(i) for i in ids}) != 1:
            raise ValueError("AISLAMIENTO_BOVEDA: la cadena de ámbitos mezcla bóvedas")
        if len(set(ids)) != len(ids):
            raise ValueError("un ámbito no puede repetirse en su cadena")
        if self.nivel == NivelAmbito.boveda and self.cadena:
            raise ValueError("el ámbito de bóveda no tiene ancestros")
        if self.nivel != NivelAmbito.boveda and not self.cadena:
            raise ValueError("un ámbito que no es la bóveda necesita su cadena desde la raíz")
        return self

    @property
    def vault_id(self) -> str:
        return vault_de(self.ambito_id)  # type: ignore[return-value]

    @property
    def particular(self) -> bool:
        return self.nivel in AMBITOS_PARTICULARES


# ----------------------------------------------------------------- elementos
class TipoElemento(StrEnum):
    entidad = "entidad"
    nombre = "nombre"
    alias = "alias"
    atributo = "atributo"
    relacion = "relacion"
    evento = "evento"
    participante = "participante"
    equivalencia_identidad = "equivalencia_identidad"
    afirmacion = "afirmacion"
    descripcion = "descripcion"
    evidencia = "evidencia"
    documento = "documento"
    fragmento = "fragmento"
    imagen = "imagen"
    region = "region"


_CON_SUBCLAVE_TEXTO = frozenset({TipoElemento.nombre, TipoElemento.alias})
_SUBCLAVE_TEXTO = re.compile(r"^[0-9a-f]{32}$")


class ElementoRef(Modelo):
    """Elemento al que se aplica una clasificación, una revelación o una concesión."""

    tipo: TipoElemento
    id: ObjId
    subclave: str | None = Field(default=None, description="nombre/alias: subclave_texto(); descripcion: su NivelVisibilidad.")

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if self.tipo in _CON_SUBCLAVE_TEXTO:
            if not (self.subclave and _SUBCLAVE_TEXTO.match(self.subclave)):
                raise ValueError("nombre y alias necesitan subclave = subclave_texto(texto)")
        elif self.tipo == TipoElemento.descripcion:
            if self.subclave not in {n.value for n in NivelVisibilidad}:
                raise ValueError("una descripción necesita como subclave su nivel de visibilidad")
        elif self.subclave is not None:
            raise ValueError(f"el tipo {self.tipo.value} no lleva subclave")
        return self


def subclave_texto(texto: str) -> str:
    """Subclave de un nombre o alias: hash de su forma normalizada (32 hex)."""
    import hashlib

    return hashlib.sha256(normalizar_texto(texto).encode("utf-8")).hexdigest()[:32]


# ----------------------------------------------------------------- atribución y calificadores
class Postura(StrEnum):
    """Postura de quien afirma (1.2.0). Entra en la identidad de la afirmación."""

    afirma = "afirma"
    cree = "cree"
    sospecha = "sospecha"
    rumorea = "rumorea"
    supone = "supone"


#: Tipos de atribución para los que una postura ausente equivale a «afirma».
ATRIBUCION_AFIRMA_POR_DEFECTO = frozenset({"narrador", "documento"})


class Calificador(Modelo):
    """Calificador identitario de una afirmación (cargo «en» un lugar, «como» una función…)."""

    code: CodigoSemantico
    label_es: str = Field(min_length=1, max_length=120)
    entity_id: ObjId | None = None
    value: TypedValue | None = None

    @model_validator(mode="after")
    def _coherente(self) -> Self:
        if (self.entity_id is None) == (self.value is None):
            raise ValueError("un calificador lleva exactamente uno de entity_id o value")
        return self


# ----------------------------------------------------------------- normalización canónica
_EXTREMOS = "".join(sorted(set(" \t\r\n.,;:!?¡¿\"'«»“”‘’()[]{}…-–—")))


#: Signo menos o semirraya que preceden a la primera cifra del texto.
_SIGNO_MENOS = re.compile(r"^([\s\"'«“‘(\[{]*)[\u2212\u2013](?=\d)")


def normalizar_texto(texto: str) -> str:
    """Forma canónica de un texto: NFC, minúsculas por casefold, espacios
    colapsados y sin comillas ni puntuación en los extremos. Conserva tildes y
    orden de palabras; no aplica reglas de ningún idioma.

    El guion se conserva cuando significa algo: signo de un número («-5», también
    escrito «−5» o «–5») o parte de una marca de una o dos letras («B-»). Un texto formado solo por signos se conserva entero:
    «?» y «...» no son el mismo valor."""
    t = unicodedata.normalize("NFC", texto).casefold()
    t = unicodedata.normalize("NFC", " ".join(t.split()))
    t = _SIGNO_MENOS.sub(r"\1-", t)
    nucleo = t.strip(_EXTREMOS)
    if not nucleo:
        return t
    ini = t.index(nucleo)
    fin = ini + len(nucleo)
    if ini and t[ini - 1] == "-" and nucleo[0].isdigit():
        nucleo = "-" + nucleo
    if fin < len(t) and t[fin] == "-" and len(nucleo) <= 2 and nucleo.isalpha():
        nucleo += "-"
    return nucleo


#: Símbolos cuya caja se escribe mal a menudo y no se confunde con otra unidad («Km» = «km»).
_SIMBOLOS_SIN_CAJA = frozenset({"km", "kg", "cm", "ha", "l"})


def unidad_canonica(unidad: str) -> str:
    """Unidad sin convertir. En un símbolo la caja distingue (mW no es MW, M no es
    m); en una palabra, no («Leguas» = «leguas», «Año» = «año»). Símbolo: una o
    dos letras, o tres con alguna mayúscula después de la primera (MHz)."""
    u = unicodedata.normalize("NFC", " ".join(unidad.split())).strip(_EXTREMOS)
    plana = normalizar_texto(unidad)
    simbolo = 0 < len(u) <= 2 or (len(u) == 3 and u[1:] != u[1:].lower() and not u.isupper())
    return u if simbolo and plana not in _SIMBOLOS_SIN_CAJA else plana


_FECHA_NUMERICA = re.compile(r"^(-?)(\d+)((?:-\d{2}){0,2})$")


def fecha_canonica(texto: str) -> str:
    """Extremo de una temporalidad: conserva el signo del año y quita sus ceros
    a la izquierda («0476» = «476», «-0044» = «-44» ≠ «44»)."""
    t = normalizar_texto(texto)
    m = _FECHA_NUMERICA.match(t)
    if not m:
        return t
    return f"{m[1]}{int(m[2])}{m[3]}"


def numero_canonico(x: float) -> str:
    """Número en forma canónica: entero sin `.0`; resto con `repr`. Sin NaN ni infinitos."""
    x = float(x)
    if math.isnan(x) or math.isinf(x):
        raise ValueError("número no finito")
    if x.is_integer() and abs(x) < 1e16:
        return str(int(x))
    return repr(x)


def duracion_canonica(d: Duracion | None) -> dict[str, Any] | None:
    if d is None:
        return None
    out: dict[str, Any] = {"u": unidad_canonica(d.unit), "ap": d.approximate}
    if d.amount is None:
        out["txt"] = normalizar_texto(d.original_text)
    else:
        out["n"] = numero_canonico(d.amount)
    return out


def tiempo_canonico(t: TemporalValue | None) -> dict[str, Any] | None:
    """Identidad de una temporalidad: sus campos estructurados y, solo si no
    hay ninguno, la expresión original normalizada. `text_es` nunca entra."""
    if t is None:
        return None

    def fecha(v: str | None) -> str | None:
        return None if v is None else fecha_canonica(v)

    # Lo que no se declara y su equivalente explícito son la misma identidad.
    ini = fecha(t.start)
    calendario = normalizar_texto(t.calendar) or "desconocido"
    tipo = t.calendar_kind
    if tipo is None and calendario == "gregoriano":
        tipo = TipoCalendario.gregoriano
    elif tipo == TipoCalendario.desconocido:
        tipo = None
    escrita = _FECHA_NUMERICA.match(ini) if ini else None
    implicita = (Granularidad.anio, Granularidad.mes, Granularidad.dia)[len(escrita[3]) // 3] if escrita else None
    granularidad = None if t.granularity in (implicita, Granularidad.desconocida) else t.granularity
    precision = t.precision
    if precision == TemporalPrecision.exacta and implicita == Granularidad.anio and not t.end \
            and not t.open_end and granularidad is None:
        precision = TemporalPrecision.anio
    ancla = t.relative_anchor
    if ancla is None and precision == TemporalPrecision.relativa:
        ancla = AnclaRelativa.objeto

    out: dict[str, Any] = {
        "p": precision.value,
        "ck": tipo.value if tipo else None,
        "c": calendario,
        "s": ini,
        "e": fecha(t.end),
        "oe": t.open_end,
        "g": granularidad.value if granularidad else None,
        "r": t.relation.value if t.relation else None,
        "ra": ancla.value if ancla else None,
        "rid": t.relative_to_id,
        "per": t.period_entity_id,
        "off": duracion_canonica(t.offset),
        "dur": duracion_canonica(t.duration),
        "ni": t.narrative_index,
        "ses": t.session_id,
    }
    estructurado = any(out[k] is not None for k in ("s", "e", "rid", "per", "off", "dur", "ni", "ses"))
    out["txt"] = None if estructurado or t.original_text is None else normalizar_texto(t.original_text)
    return out


def valor_canonico(v: TypedValue) -> dict[str, Any]:
    """Identidad de un valor tipado: tipo + valor normalizado (+ unidad, sin
    convertir, y acotación si la fuente la da)."""
    k = v.kind
    if k in (ValueKind.texto, ValueKind.enumerado):
        return {"k": k.value, "v": normalizar_texto(v.original_text)}
    if k in (ValueKind.numero, ValueKind.cantidad):
        out = {"k": k.value, "v": numero_canonico(v.number)}  # type: ignore[arg-type]
        if v.unit:
            out["u"] = unidad_canonica(v.unit)
        if v.comparator not in (None, ComparadorValor.igual):
            out["cmp"] = v.comparator.value  # type: ignore[union-attr]
        return out
    if k == ValueKind.booleano:
        return {"k": k.value, "v": "true" if v.boolean else "false"}
    if k == ValueKind.fecha:
        return {"k": k.value, "v": tiempo_canonico(v.temporal)}
    raise ValueError(f"tipo de valor sin forma canónica: {k}")


def calificador_canonico(q: Calificador) -> str:
    """Forma canónica (texto JSON ordenable) de un calificador. `label_es` no entra."""
    material = {"c": q.code, "e": q.entity_id, "v": valor_canonico(q.value) if q.value else None}
    return json.dumps(material, sort_keys=True, ensure_ascii=False)


def atribucion_canonica(kind: str | None, speaker_entity_id: str | None,
                        stance: str | None, speaker_text: str | None = None) -> dict[str, Any] | None:
    """Identidad de una atribución, sin `verb_es`.

    Recibe valores simples para no depender de `conocimiento.py`. Una postura
    ausente equivale a `afirma` solo para narrador y documento; para personaje,
    fuente y rumor se queda `None` (no se supone que afirma). La mención literal
    del hablante solo entra si no está resuelto a una entidad.
    """
    if kind is None:
        return None
    kind = str(getattr(kind, "value", kind))
    st = None if stance is None else str(getattr(stance, "value", stance))
    if st is None and kind in ATRIBUCION_AFIRMA_POR_DEFECTO:
        st = Postura.afirma.value
    out = {"k": kind, "e": speaker_entity_id, "st": st}
    if speaker_entity_id is None and speaker_text and speaker_text.strip():
        out["h"] = normalizar_texto(speaker_text)
    return out


# ----------------------------------------------------------------- periodos
ComparacionPeriodo = Literal["solapan", "disjuntos", "indeterminado"]
_PUNTUALES = frozenset({TemporalPrecision.exacta, TemporalPrecision.anio})
_INF = (float("inf"),)


def _clave_fecha(texto: str, gregoriano: bool, extremo: Literal["ini", "fin"]) -> tuple | None:
    t = texto.strip()
    if gregoriano:
        if not _ISO_FECHA.match(t):
            return None
        neg = t.startswith("-")
        partes = [int(p) for p in t.lstrip("-").split("-")]
        partes[0] = -partes[0] if neg else partes[0]
    else:
        if not re.fullmatch(r"-?\d{1,9}", t):
            return None
        partes = [int(t)]
    relleno = (1, 1) if extremo == "ini" else (12, 31)
    return tuple(partes + list(relleno[len(partes) - 1:]))


def _rango(t: TemporalValue) -> tuple[tuple, tuple] | None:
    k = t.calendar_kind
    if k is None or k == TipoCalendario.desconocido:
        return None
    greg = k == TipoCalendario.gregoriano
    if t.precision == TemporalPrecision.intervalo:
        if t.start is None:
            return None
        ini = _clave_fecha(t.start, greg, "ini")
        if t.end is not None:
            fin = _clave_fecha(t.end, greg, "fin")
        elif t.open_end:
            fin = _INF
        else:
            return None   # fin desconocido
    elif t.precision in _PUNTUALES and t.start is not None and t.end is None:
        ini, fin = _clave_fecha(t.start, greg, "ini"), _clave_fecha(t.start, greg, "fin")
    else:
        return None
    if ini is None or fin is None:
        return None
    return ini, fin


def periodos_comparables(a: TemporalValue | None, b: TemporalValue | None) -> ComparacionPeriodo:
    """¿Se solapan dos periodos? Pura y sin conversiones de calendario.

    `indeterminado` si falta alguno, si los calendarios difieren o no son
    comparables sin conversión, si la precisión es aproximada o relativa, o si
    falta un extremo. Una contradicción solo es `incompatibles` con `solapan`.
    """
    if a is None or b is None:
        return "indeterminado"
    if a.calendar_kind != b.calendar_kind or normalizar_texto(a.calendar) != normalizar_texto(b.calendar):
        return "indeterminado"
    ra, rb = _rango(a), _rango(b)
    if ra is None or rb is None:
        return "indeterminado"
    if ra[1] < rb[0] or rb[1] < ra[0]:
        return "disjuntos"
    return "solapan"
