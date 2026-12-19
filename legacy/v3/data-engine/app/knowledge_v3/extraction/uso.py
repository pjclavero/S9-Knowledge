# -*- coding: utf-8 -*-
"""Lo que costo el modelo, resumido: solo numeros y codigos.

Entra el registro por llamada de `EpisodeRun.llamadas` (que sale de
`ollama_client.uso_de_la_respuesta`) y sale un bloque que SE PUEDE SUMAR campo a
campo: el de un fragmento, el de un trabajo y el de varios trabajos tienen la
misma forma. Por eso los contextos y los finales son recuentos, no valores.

    llamadas                 peticiones que SALIERON (reintentos incluidos)
    por_proposito            {"extraction": n, "temporal": n}
    tokens_prompt_evaluados  suma de `prompt_eval_count`. OJO: segun la version
                             de Ollama NO incluye el prefijo servido de cache, asi
                             que un valor bajo es buena senal, no un recorte
    tokens_generados         suma de `eval_count`
    contextos                {"16384": n}: `num_ctx` enviado. Mas de una clave =
                             el contexto ha cambiado y el modelo se ha recargado
    cargas_del_modelo        llamadas cuyo `load_duration` pasa de 1 s
    carga_ms, prompt_eval_ms, eval_ms, latencia_ms
    contexto_lleno           llamadas con prompt + respuesta al limite de `num_ctx`
    fin                      {"stop": n, "length": n}; `length` = respuesta cortada
    errores                  {"TIMEOUT": n, "SIN_RESPUESTA": n, "JSON_INVALIDO": n...};
                             `MODELO_EN_CARGA` = fallo porque el modelo se estaba
                             cargando: se espero a la carga y se repitio
    esperas_de_carga, espera_de_carga_ms   solo si hubo alguna: veces que la
                             corrida espero a que Ollama cargara el modelo, y cuanto
    recortes                 lo que no cupo en el prompt, sumado; y, si la respuesta
                             se corto por longitud, `respuestas_cortadas`
                             (episodios repartidos en dos) y `partes_perdidas`

Nada de aqui lleva texto del documento, direcciones ni nombres de servidor.
"""
from __future__ import annotations

from typing import Any, Iterable

#: Por debajo, `load_duration` es abrir el modelo YA cargado.
UMBRAL_DE_CARGA_MS = 1000

_TIEMPOS = ("carga_ms", "prompt_eval_ms", "eval_ms", "latencia_ms")


def uso_vacio() -> dict:
    return {
        "llamadas": 0, "por_proposito": {}, "tokens_prompt_evaluados": 0,
        "tokens_generados": 0, "contextos": {}, "cargas_del_modelo": 0,
        **{t: 0 for t in _TIEMPOS},
        "contexto_lleno": 0, "fin": {}, "errores": {}, "recortes": {},
    }


def _contar(destino: dict, clave: Any, cuanto: int = 1) -> None:
    if clave not in (None, ""):
        destino[str(clave)] = destino.get(str(clave), 0) + cuanto


def resumir_uso(runs: Iterable[Any]) -> dict:
    """El bloque de una corrida, a partir de sus `EpisodeRun`."""
    salida = uso_vacio()
    for run in runs:
        for nombre, cuanto in (run.recortes or {}).items():
            _contar(salida["recortes"], nombre, int(cuanto))
        if (run.recortes or {}).get("caracteres_del_texto_omitidos"):
            _contar(salida["recortes"], "episodios_con_texto_recortado")
        for llamada in run.llamadas:
            salida["llamadas"] += 1
            _contar(salida["por_proposito"], llamada.get("proposito"))
            _contar(salida["contextos"], llamada.get("num_ctx"))
            _contar(salida["fin"], llamada.get("done_reason"))
            _contar(salida["errores"], llamada.get("error"))
            entrada = int(llamada.get("prompt_eval_count") or 0)
            respuesta = int(llamada.get("eval_count") or 0)
            salida["tokens_prompt_evaluados"] += entrada
            salida["tokens_generados"] += respuesta
            for tiempo in _TIEMPOS:
                salida[tiempo] += int(llamada.get(tiempo) or 0)
            if llamada.get("espera_de_carga_ms") is not None:
                # La corrida espero a que Ollama cargara el modelo (carga en frio).
                salida["esperas_de_carga"] = salida.get("esperas_de_carga", 0) + 1
                salida["espera_de_carga_ms"] = (
                    salida.get("espera_de_carga_ms", 0) + int(llamada["espera_de_carga_ms"]))
            if int(llamada.get("carga_ms") or 0) > UMBRAL_DE_CARGA_MS:
                salida["cargas_del_modelo"] += 1
            contexto = llamada.get("num_ctx")
            if contexto and entrada + respuesta >= int(contexto):
                salida["contexto_lleno"] += 1
    return salida


def sumar_uso(a: dict, b: dict) -> dict:
    """Suma campo a campo dos bloques de `resumir_uso`."""
    salida = dict(a or {})
    for clave, valor in (b or {}).items():
        previo = salida.get(clave)
        if isinstance(valor, dict):
            salida[clave] = sumar_uso(previo if isinstance(previo, dict) else {}, valor)
        else:
            salida[clave] = (previo or 0) + valor
    return salida


__all__ = ["UMBRAL_DE_CARGA_MS", "resumir_uso", "sumar_uso", "uso_vacio"]
