"""Adaptadores nativos de Anthropic y Gemini (desarrollo nuevo; HTTP directo, sin SDK).

Por qué no basta su punto compatible con OpenAI (documentación oficial consultada el 23-12-2026):

- **Anthropic** (platform.claude.com, «OpenAI SDK compatibility»): el propio servicio dice que es para
  probar y comparar, no para producción; rechaza `json_object` con 400 y nunca informa de una negativa
  (`refusal` siempre vacío). La API nativa (`/v1/messages`) da salida con esquema, uso y motivo de fin;
- **Gemini** (aistudio.google.com, «OpenAI compatibility»): en beta; no documenta `response_format` con
  esquema en crudo ni dónde cuenta los tokens de razonamiento, que se cobran. `generateContent` sí.
  Se usa `generateContent` y no la API de interacciones porque esta última guarda por defecto lo enviado.

Solo cambian la forma de la petición y la lectura de la respuesta: la política de privacidad, el límite
de coste, las credenciales, la guarda de secretos y el transporte son los de `externos.py`.

El contrato no tiene un `ProviderKind` para estos servicios: se configuran como `openai_compatible` con
`params.protocolo` = `anthropic` o `gemini` (propuesta: valores propios en `ProviderKind`).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from s9k_contrato.proveedores import FinishReason, GenerationRequest, ProviderConfig

from .errores import ConfiguracionInvalida
from .externos import OpenAICompatibleGenerativo, Respuesta, _dic, _entero

#: Versión del protocolo HTTP de Anthropic (no de un modelo). Se puede cambiar con `params.version_api`.
VERSION_API_ANTHROPIC = "2026-10-21"

#: Restricciones que la salida estructurada de Anthropic rechaza con 400. Se quitan del esquema enviado:
#: quien pide la salida la valida igualmente al recibirla.
_NO_ADMITIDAS = frozenset({"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "maxItems",
                           "uniqueItems", "minProperties", "maxProperties", "contains", "minContains", "maxContains"})


def esquema_cerrado(esquema: Any) -> Any:
    """El mismo esquema con los objetos cerrados y sin las restricciones que el servicio no admite.

    Un objeto de claves libres no se puede expresar: se rechaza antes de enviar (cerrarlo en silencio
    haría que el modelo devolviera siempre `{}`)."""
    if not isinstance(esquema, dict):
        return esquema
    out: dict[str, Any] = {}
    for k, v in esquema.items():
        if k in _NO_ADMITIDAS or (k == "minItems" and v not in (0, 1)):
            continue
        if k in ("properties", "$defs", "definitions"):
            out[k] = {n: esquema_cerrado(s) for n, s in v.items()}
        elif k in ("anyOf", "oneOf", "allOf"):
            out["anyOf" if k == "oneOf" else k] = [esquema_cerrado(s) for s in v]
        elif k == "items":
            out[k] = esquema_cerrado(v)
        else:
            out[k] = v
    tipo = esquema.get("type")
    if tipo == "object" or (isinstance(tipo, list) and "object" in tipo) or "properties" in esquema:
        if esquema.get("additionalProperties", False) is not False or not esquema.get("properties"):
            raise ConfiguracionInvalida("este servicio no admite esquemas con objetos de claves libres")
        out["additionalProperties"] = False
    return out


def _suma(uso: dict[str, Any], principal: str, *anadidos: str) -> int | None:
    """El recuento principal más los añadidos que vengan. Sin el principal, o con uno no válido: sin dato."""
    partes = [_entero(uso.get(principal))] + [_entero(uso[k]) for k in anadidos if uso.get(k) is not None]
    return None if None in partes else sum(partes)


@dataclass
class AnthropicGenerativo(OpenAICompatibleGenerativo):
    """`GenerativeModel` sobre `/messages`. URL base con la versión: `https://…/v1`."""

    def _cabeceras(self, clave: str | None) -> dict[str, str]:
        p = self.proveedor.params
        cab = {**super()._cabeceras(clave), "anthropic-version": str(p.get("version_api") or VERSION_API_ANTHROPIC)}
        if p.get("espacio_trabajo"):
            cab["anthropic-workspace-id"] = str(p["espacio_trabajo"])
        return cab

    def _peticion(self, request: GenerationRequest) -> tuple[str, dict[str, Any]]:
        # La temperatura no se envía: la versión actual de la API la rechaza con 400 en todos los modelos.
        cuerpo: dict[str, Any] = {"model": self.proveedor.model, "max_tokens": self._limite_salida(request),
                                  "messages": [{"role": "user", "content": request.prompt}]}
        if request.system:
            cuerpo["system"] = request.system
        salida: dict[str, Any] = {}
        if request.json_schema is not None and self.proveedor.params.get("formato_json") != "ninguno":
            salida["format"] = {"type": "json_schema", "schema": esquema_cerrado(request.json_schema)}
        if self.proveedor.params.get("esfuerzo"):
            salida["effort"] = self.proveedor.params["esfuerzo"]
        if salida:
            cuerpo["output_config"] = salida
        return "/messages", cuerpo

    def _uso(self, datos: dict[str, Any]) -> tuple[int | None, int | None]:
        u = _dic(datos.get("usage"))
        entrada = _suma(u, "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        return entrada, _entero(u.get("output_tokens"))      # la salida ya incluye el razonamiento

    def _extraer(self, datos: dict[str, Any]) -> Respuesta:
        crudo = datos["stop_reason"]
        texto = "".join(b["text"] for b in datos["content"] if b.get("type") == "text")
        motivo = {"end_turn": FinishReason.stop, "stop_sequence": FinishReason.stop, "max_tokens": FinishReason.length,
                  "model_context_window_exceeded": FinishReason.length}.get(crudo)
        return Respuesta(texto, motivo, crudo, "el modelo se negó a responder" if crudo == "refusal" else None)


@dataclass
class GeminiGenerativo(OpenAICompatibleGenerativo):
    """`GenerativeModel` sobre `models/…:generateContent`. URL base con la versión: `https://…/v1beta`."""

    def _cabeceras(self, clave: str | None) -> dict[str, str]:
        return {"x-goog-api-key": clave} if clave else {}     # en cabecera, nunca en la URL

    def _peticion(self, request: GenerationRequest) -> tuple[str, dict[str, Any]]:
        p = self.proveedor.params
        gen: dict[str, Any] = {"maxOutputTokens": self._limite_salida(request)}
        if p.get("enviar_temperatura", True):
            gen["temperature"] = request.temperature
        if request.json_schema is not None and p.get("formato_json") != "ninguno":
            gen["responseMimeType"] = "application/json"
            gen["responseJsonSchema"] = request.json_schema
        if p.get("esfuerzo"):
            gen["thinkingConfig"] = {"thinkingLevel": str(p["esfuerzo"]).upper()}
        cuerpo: dict[str, Any] = {"contents": [{"role": "user", "parts": [{"text": request.prompt}]}],
                                  "generationConfig": gen}
        if request.system:
            cuerpo["systemInstruction"] = {"parts": [{"text": request.system}]}
        modelo = quote(self.proveedor.model.removeprefix("models/"), safe="")
        return f"/models/{modelo}:generateContent", cuerpo

    def _uso(self, datos: dict[str, Any]) -> tuple[int | None, int | None]:
        u = _dic(datos.get("usageMetadata"))
        return (_suma(u, "promptTokenCount", "toolUsePromptTokenCount"),
                _suma(u, "candidatesTokenCount", "thoughtsTokenCount"))

    def _modelo(self, datos: dict[str, Any]) -> Any:
        return datos.get("modelVersion")

    def _extraer(self, datos: dict[str, Any]) -> Respuesta:
        if _dic(datos.get("promptFeedback")).get("blockReason"):
            return Respuesta("", None, None, "el servicio bloqueó la petición")
        c = datos["candidates"][0]
        crudo = c.get("finishReason")
        partes = _dic(c.get("content")).get("parts") or []
        texto = "".join(x["text"] for x in partes if "text" in x and not x.get("thought"))
        return Respuesta(texto, {"STOP": FinishReason.stop, "MAX_TOKENS": FinishReason.length}.get(crudo), crudo)


GENERATIVOS = {"openai": OpenAICompatibleGenerativo, "anthropic": AnthropicGenerativo, "gemini": GeminiGenerativo}


def protocolo_de(cfg: ProviderConfig) -> str:
    p = cfg.params.get("protocolo", "openai")
    if p not in GENERATIVOS:
        raise ConfiguracionInvalida(f"{cfg.provider_id}: protocolo desconocido (se admite {', '.join(GENERATIVOS)})")
    return p
