# -*- coding: utf-8 -*-
"""El carril SEMANTICO de la ingesta real: Ollama, opcional, acotado y declarado.

QUE CIERRA
----------
El extractor semantico (`knowledge_v3.extraction.semantic`, medido en
`docs/v3/12`) solo estaba cableado en el BENCHMARK (`pipeline.runner`). La
ingesta del producto (`jobs/handlers/ingest_v3.py` -> `run_ingest`) no le
pasaba nunca un cliente, asi que un juego sin glosario daba, medido en el
host, 100 episodios y 0 menciones: el determinista solo conoce el glosario
(D-6).

COMO SE ACTIVA
--------------
Solo si el entorno del worker declara `S9K_OLLAMA_URL` (con, opcionalmente,
`S9K_OLLAMA_MODEL`, `S9K_OLLAMA_TIMEOUT` y `S9K_OLLAMA_RETRIES`, las mismas
variables que ya lee `OllamaConfig.from_env`). Sin la variable no se construye
nada y la corrida es exactamente la de siempre.

POLITICA DE PROVEEDORES (N-1)
-----------------------------
Ollama es el tier `OLLAMA` de `providers/policy.py`: LLM LOCAL, permitido sin
interruptor (el que esta apagado por defecto es el EXTERNO, y este carril no
lo usa nunca). El plazo de cada llamada no supera el que la politica fija para
ese tier (`RoutingPolicy.timeout_for(Tier.OLLAMA)`). Todo lo que el extractor
propone lleva `provider_trace` con proveedor y modelo, y sale con
`force_review`: va a revision humana, nunca a escritura.

QUE PASA SI OLLAMA NO CONTESTA
------------------------------
Ni se cuelga el trabajo ni se publica un cero mudo:

* CIRCUITO. El primer fallo de transporte (caido, sin respuesta en plazo,
  respuesta que no es de Ollama) ABRE el circuito: los episodios siguientes no
  vuelven a llamar. Sin esto, un Ollama caido costaria `timeout x reintentos`
  POR EPISODIO, y cien episodios agotarian el plazo del trabajo entero.
* PRESUPUESTO. Las llamadas tienen un presupuesto de tiempo de PARED que es
  una fraccion del plazo del trabajo (`S9K_INGEST_MAX_SECONDS`); cada llamada
  se acota a lo que quede. Agotado, el circuito se abre y el determinista,
  el motor y la cola de revision siguen con su parte del plazo intacta.
* DECLARADO. Cada episodio sin respuesta deja su diagnostico
  `PROVIDER_UNAVAILABLE`, el informe lo convierte en `OLLAMA_NO_DISPONIBLE` y
  el acuse del panel lo pinta. Este modulo lo dice ademas en
  `declaracion()`.

Todas las llamadas corren DENTRO del proceso hijo de `jobs/limites.py`: el
plazo del trabajo las mata con el resto si algo se escapa a lo de arriba, y la
cancelacion (cooperativa en este worker) descarta su resultado igual que el
de cualquier otra parte de la corrida.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Callable, Optional

from knowledge_v3.extraction import ollama_client as _oc
from knowledge_v3.extraction.ollama_client import (
    OLLAMA_URL_ENV_VAR,
    OllamaClient,
    OllamaConfig,
    OllamaUnavailable,
)
from knowledge_v3.providers.policy import RoutingPolicy, Tier

log = logging.getLogger("jobs.semantica")

#: Fraccion del plazo del trabajo que pueden gastar las llamadas a Ollama. El
#: resto queda para normalizar, el determinista, el motor y la exportacion de la
#: cola: un Ollama lento nunca deja sin terminar la parte que no depende de el.
FRACCION_DEL_PLAZO = 0.5

#: Motivos (codigos) por los que el circuito queda abierto.
SIN_RESPUESTA = "SIN_RESPUESTA"
PRESUPUESTO_AGOTADO = "PRESUPUESTO_AGOTADO"


def _techo_de_la_politica() -> float:
    """El plazo maximo por llamada que la politica fija para el tier OLLAMA."""
    try:
        politica = RoutingPolicy.from_env()
    except (TypeError, ValueError):
        # Una variable del carril EXTERNO mal escrita no apaga este: se usan
        # los plazos por defecto de la politica, que son los mismos.
        politica = RoutingPolicy()
    return float(politica.timeout_for(Tier.OLLAMA))


class CarrilSemantico:
    """El cliente de Ollama de UNA corrida, con circuito y presupuesto."""

    def __init__(
        self,
        config: OllamaConfig,
        *,
        presupuesto_s: float,
        transporte: Optional[Callable[[str, dict, float], dict]] = None,
        reloj: Callable[[], float] = time.monotonic,
        techo_por_llamada_s: Optional[float] = None,
    ) -> None:
        self.config = config
        # El transporte REAL se busca en el modulo al construir, no al
        # importar: es el unico punto que abre un socket.
        self._base = transporte or _oc._urllib_transport
        self._reloj = reloj
        self._limite = reloj() + max(0.0, float(presupuesto_s))
        self._techo = float(techo_por_llamada_s if techo_por_llamada_s is not None
                            else _techo_de_la_politica())
        #: `None` = circuito cerrado (Ollama contesta). Si no, el motivo.
        self.caido: Optional[str] = None
        self.llamadas = 0
        self.cliente = OllamaClient(config=config, transport=self._transporte)

    def _transporte(self, url: str, payload: dict, timeout: float) -> dict:
        if self.caido is not None:
            raise OllamaUnavailable(f"circuito abierto ({self.caido})")
        restante = self._limite - self._reloj()
        if restante <= 0:
            self.caido = PRESUPUESTO_AGOTADO
            log.warning("extractor semantico: presupuesto de tiempo agotado; "
                        "el resto de la fuente sigue solo con el determinista")
            raise OllamaUnavailable("presupuesto de tiempo del extractor semantico agotado")
        self.llamadas += 1
        try:
            return self._base(url, payload, min(float(timeout), self._techo, restante))
        except Exception as exc:  # noqa: BLE001 - cualquier fallo de transporte abre el circuito
            self.caido = SIN_RESPUESTA
            log.warning("extractor semantico: Ollama no contesta (%s); se abre el "
                        "circuito y la corrida sigue con el determinista",
                        type(exc).__name__)
            raise OllamaUnavailable(
                f"sin respuesta de {_oc.redact_url(url)}: {type(exc).__name__}") from None

    def declaracion(self) -> dict:
        """Lo que el acuse publica: quien, con que modelo, y si contesto."""
        return {
            "proveedor": "ollama",
            "politica": "LLM local (tier OLLAMA): permitido; el externo no se usa",
            "modelo": self.config.model,
            "llamadas": self.llamadas,
            "disponible": self.caido is None,
            "motivo": self.caido,
        }


def carril_desde_entorno(*, presupuesto_s: float,
                         env: Optional[dict] = None) -> Optional[CarrilSemantico]:
    """El carril, si el worker declara `S9K_OLLAMA_URL`; si no, `None` (lo de siempre)."""
    entorno = os.environ if env is None else env
    if not str(entorno.get(OLLAMA_URL_ENV_VAR) or "").strip():
        return None
    if env is None:
        config = OllamaConfig.from_env()
    else:
        config = OllamaConfig(
            url=str(env[OLLAMA_URL_ENV_VAR]).strip().rstrip("/"),
            model=str(env.get("S9K_OLLAMA_MODEL") or _oc.DEFAULT_OLLAMA_MODEL),
            timeout=_num(env.get("S9K_OLLAMA_TIMEOUT"), _oc.DEFAULT_TIMEOUT, float),
            retries=_num(env.get("S9K_OLLAMA_RETRIES"), 1, int),
        )
    log.info("extractor semantico activo: ollama, modelo %s, %s", config.model,
             config.safe_url())
    return CarrilSemantico(config, presupuesto_s=presupuesto_s)


def _num(crudo: Any, defecto, tipo):
    try:
        return tipo(crudo) if crudo not in (None, "") else defecto
    except (TypeError, ValueError):
        return defecto


__all__ = [
    "FRACCION_DEL_PLAZO", "PRESUPUESTO_AGOTADO", "SIN_RESPUESTA", "CarrilSemantico",
    "carril_desde_entorno",
]
