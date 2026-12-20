"""Contador de llamadas y tokens por etapa (ronda 4, orden del propietario del 20-12-2026).

`ContadorProveedor` envuelve un `GenerativeModel` del contrato (generación o
verificación) y registra, por llamada: etapa (E, R, verificación de soporte o
de identidad), caracteres de entrada (sistema + prompt), parte fija de la etapa
(instrucciones y ejemplos), texto del documento, salida y prefijo común con la
llamada anterior (lo que la caché de prompt de Ollama no vuelve a evaluar si las
llamadas son consecutivas en la misma ranura).

`estimar` convierte a tokens y segundos con un modelo lineal: tokens ≈
caracteres / `CARACTERES_POR_TOKEN`; tiempo = entrada no reutilizada /
prellenado + salida / generación. Es una ESTIMACIÓN para comparar diseños, no
una medida: la medida real es `Usage` del proveedor de B.
"""
from __future__ import annotations

import os
from collections import defaultdict
from dataclasses import dataclass, field

#: Velocidades medidas por B (Qwen 2.5 7B Q4 en CPU vía Ollama). Ronda 5: calibradas con la
#: comprobación real del 20-12 (informe de B, R5.4): prellenado en frío ~29,6 tok/s, generación
#: ~5,5 tok/s; ~3,1 caracteres por token (prefijo fijo de E, 1794 caracteres = ~550 tokens
#: reutilizados; de R, 2442 = ~830).
PRELLENADO_TOK_S = 29.6
GENERACION_TOK_S = 5.5
CARACTERES_POR_TOKEN = 3.1


@dataclass
class Llamada:
    etapa: str
    entrada: int
    fija: int
    texto: int
    salida: int
    prefijo_comun: int


def _comun(a: str, b: str) -> int:
    return len(os.path.commonprefix([a, b]))


def etapa_de(system: str | None, prompt: str) -> str:
    from .langextract_adapter import INSTRUCCION_E, INSTRUCCION_R
    from .verification import SISTEMA_IDENTIDAD, SISTEMA_SOPORTE
    if system == SISTEMA_IDENTIDAD or "verificador de identidad" in (system or ""):
        return "verificacion_identidad"
    if system == SISTEMA_SOPORTE or "Eres un verificador" in (system or ""):
        return "verificacion_soporte"
    if prompt.startswith(INSTRUCCION_E[:60]):
        return "E"
    if prompt.startswith(INSTRUCCION_R[:60]):
        return "R"
    return "otra"


@dataclass
class ContadorProveedor:
    """Envoltorio transparente: llama al modelo real o simulado y anota la llamada."""

    modelo: object
    registro: list[Llamada] = field(default_factory=list)
    textos: tuple[str, ...] = ()           # textos de los fragmentos, para separar texto de contexto
    fijas: dict[str, int] = field(default_factory=dict)   # etapa -> caracteres fijos (instrucciones + ejemplos)
    _anterior: list[str] = field(default_factory=lambda: [""])  # compartido entre contadores del mismo servidor

    def generate(self, req):
        entrada = (req.system or "") + "\x00" + req.prompt
        etapa = etapa_de(req.system, req.prompt)
        pn = " ".join(req.prompt.split()) if etapa in ("E", "R") else ""
        texto = max((len(t) for t in self.textos if t and " ".join(t.split()) in pn), default=0)
        fija = self.fijas.get(etapa, len(req.system or ""))
        res = self.modelo.generate(req)
        self.registro.append(Llamada(etapa, len(entrada), fija, texto, len(res.text or ""),
                                     _comun(self._anterior[0], entrada)))
        self._anterior[0] = entrada
        return res


def estimar(llamadas: list[Llamada], caracteres_documento: int, *, cache_prompt: bool = True) -> dict:
    """Tabla por etapa: llamadas, tokens de entrada (fija / variable), salida y segundos."""
    t = lambda c: c / CARACTERES_POR_TOKEN          # noqa: E731
    por = defaultdict(lambda: defaultdict(float))
    for x in llamadas:
        d = por[x.etapa]
        d["llamadas"] += 1
        d["entrada_tok"] += t(x.entrada)
        d["fija_tok"] += t(x.fija)
        d["texto_tok"] += t(x.texto)
        d["salida_tok"] += t(x.salida)
        reutil = x.prefijo_comun if cache_prompt else 0
        d["prellenado_tok"] += t(x.entrada - reutil)
        d["s_prellenado"] += t(x.entrada - reutil) / PRELLENADO_TOK_S
        d["s_generacion"] += t(x.salida) / GENERACION_TOK_S
    tot = defaultdict(float)
    for d in por.values():
        d["segundos"] = d["s_prellenado"] + d["s_generacion"]
        for k, v in d.items():
            tot[k] += v
    k = 1000 / caracteres_documento if caracteres_documento else 0
    return {"etapas": {e: dict(d) for e, d in por.items()}, "total": dict(tot),
            "segundos_por_1000": tot["segundos"] * k, "caracteres": caracteres_documento}
