"""Proveedor generativo simulado para `comprobacion --simulado` (sin Qwen ni red).

NO es un extractor ni produce conocimiento: sirve para recorrer la ruta real
(B → motor de A → lote) y medir el tamaño de las peticiones antes de gastar
inferencia. Respuestas deterministas y prudentes:

- pasada de entidades (instrucción con la clase `entidad`): devuelve como
  `entidad` los nombres que el motor ya le pasa en el contexto («Menciones
  detectadas…») y que aparecen literalmente en el texto; tipo «entidad simulada»;
- cualquier otra pasada de LangExtract: ninguna extracción;
- verificación (petición con esquema JSON): `parcial` para soporte e
  `insuficiente` para identidad, de modo que **nada** queda aceptado.

Usa el formato de respuesta de LangExtract 1.7.2 (bloque ```json con la clave
`extractions`). Los tokens se estiman (caracteres / 3) y el tiempo es cero.
"""
from __future__ import annotations

import json
import math
import re

from s9k_contrato.comun import ModelRef, Usage
from s9k_contrato.proveedores import Capability, FinishReason, GenerationRequest, GenerationResult, ProviderConfig

CARACTERES_POR_TOKEN = 3.0
_PREGUNTA = re.compile(r"\nQ: (.*)\nA:\s*$", re.S)


def _tokens(texto: str) -> int:
    return math.ceil(len(texto) / CARACTERES_POR_TOKEN)


class GenerativoSimulado:
    """`GenerativeModel` local y determinista. No abre conexiones."""

    def __init__(self, proveedor: ProviderConfig, capability: Capability = Capability.generacion) -> None:
        self.proveedor = proveedor
        self.capability = capability
        self.ultimo_error: str | None = None
        self.ultima_metrica = None

    def _respuesta_langextract(self, prompt: str) -> str:
        extracciones = []
        m = _PREGUNTA.search(prompt)
        pregunta = m.group(1) if m else ""
        if "`entidad`" in prompt:
            for linea in prompt.splitlines():
                if linea.startswith("Menciones detectadas"):
                    for nombre in linea.split(":", 1)[1].split(";"):
                        n = nombre.strip()
                        if n and n in pregunta:
                            extracciones.append({"entidad": n, "entidad_attributes": {"tipo_es": "entidad simulada"}})
        return "```json\n" + json.dumps({"extractions": extracciones}, ensure_ascii=False) + "\n```"

    @staticmethod
    def _respuesta_verificacion(prompt: str) -> dict:
        try:
            elementos = json.loads(prompt).get("elementos", [])
        except (json.JSONDecodeError, AttributeError):
            elementos = []
        identidad = any("citas_candidata" in e for e in elementos if isinstance(e, dict))
        veredicto = "insuficiente" if identidad else "parcial"
        return {"resultados": [{"id": str(e.get("id")), "veredicto": veredicto, "nota": "simulado"}
                               for e in elementos if isinstance(e, dict)]}

    def generate(self, request: GenerationRequest) -> GenerationResult:
        if request.json_schema is not None:
            parsed = self._respuesta_verificacion(request.prompt)
            texto = json.dumps(parsed, ensure_ascii=False)
        else:
            parsed, texto = None, self._respuesta_langextract(request.prompt)
        entrada = (request.system or "") + request.prompt
        return GenerationResult(text=texto, parsed=parsed, finish_reason=FinishReason.stop,
                                model=ModelRef(provider_id=self.proveedor.provider_id, capability=self.capability.value,
                                               model="simulado", context_tokens=self.proveedor.params.get("num_ctx")),
                                usage=Usage(calls=1, prompt_tokens=_tokens(entrada), completion_tokens=_tokens(texto)))
