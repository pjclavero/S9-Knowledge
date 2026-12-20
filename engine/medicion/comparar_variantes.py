"""Ejecución real del motor con presupuesto (ronda 6; desde la 6d, solo la modalidad ER).

Nació para comparar «E+R» y «ER» sobre los mismos fragmentos; elegida ER (orden del
propietario §5), E+R se retiró del motor y la comparación queda en el historial
(e247856e). Ejecuta el motor con el análisis de Stanza ya guardado (fase 2: no se carga
Stanza) y graba los contadores de Ollama de cada llamada y sus respuestas.

Entrada (`--conjunto DIR`, fuera del repositorio):
  - fragmentos.jsonl: `SourceChunk` (uno por línea);
  - analisis.json: {unidad: salida de `MotorIntegrado.analizar`}; la unidad es el document_id o, con
    `--agrupar boveda`, el vault_id (todos los documentos de la bóveda en una sola llamada a process).
Ollama: URL en la variable `S9K_OLLAMA_URL` (no se pasa por la línea de órdenes ni se versiona).

Presupuesto (obligatorio, lo fija el organizador): `--max-segundos` (inferencia acumulada,
según los contadores de Ollama) y `--max-tokens` (entrada + salida acumuladas). Al
superarse, la llamada siguiente no se hace: el proveedor lanza `PresupuestoAgotado`, el
motor deja el fragmento pendiente y el ejecutor no empieza más documentos.

Salida (`--salida DIR`): por variante y documento, `lote.json` y `llamadas.jsonl`; y
`resumen.json` con totales (llamadas, tokens, segundos, afirmaciones por estado,
aceptadas) de los documentos completados.
"""
from __future__ import annotations

import argparse
import json
import os
import time
import traceback
import urllib.request
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from s9k_contrato.comun import ModelRef, Usage
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.ids import config_id, derive_id
from s9k_contrato.motor import EngineContext, EngineSettings
from s9k_contrato.proveedores import FinishReason, GenerationResult

from s9k_engine import ConfiguracionMotor, MotorIntegrado

#: Ronda 6d: E+R retirada del motor; la comparación queda en el historial (e247856e).
VARIANTES = ("ER",)


class PresupuestoAgotado(RuntimeError):
    codigo = "presupuesto_agotado"
    retryable = True


class Contador:
    def __init__(self, max_s: float, max_tokens: int):
        self.max_s, self.max_tokens = max_s, max_tokens
        self.s, self.tokens = 0.0, 0

    def comprobar(self) -> None:
        if self.s >= self.max_s or self.tokens >= self.max_tokens:
            raise PresupuestoAgotado(f"{self.s:.0f} s / {self.tokens} tokens")


class Ollama:
    """Proveedor mínimo de generación y verificación (`/api/chat`), con registro por llamada."""

    requires_fence_output = True

    def __init__(self, url: str, modelo: str, num_ctx: int, contador: Contador, registro: list, tarea: str):
        self.url, self.modelo, self.num_ctx = url.rstrip("/"), modelo, num_ctx
        self.contador, self.registro, self.tarea = contador, registro, tarea

    def generate(self, req):
        self.contador.comprobar()
        cuerpo = {"model": self.modelo, "stream": False,
                  "options": {"temperature": req.temperature, "num_ctx": self.num_ctx, "num_predict": req.max_tokens},
                  "messages": ([{"role": "system", "content": req.system}] if req.system else [])
                  + [{"role": "user", "content": req.prompt}]}
        if req.json_schema is not None:
            cuerpo["format"] = req.json_schema
        t = time.monotonic()
        peticion = urllib.request.Request(self.url + "/api/chat", data=json.dumps(cuerpo).encode(),
                                          headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(peticion, timeout=1800) as r:
            d = json.load(r)
        pared = time.monotonic() - t
        ns = lambda k: (d.get(k) or 0) / 1e9
        fila = {"tarea": self.tarea, "sistema": (req.system or "")[:40], "entrada_caracteres": len(req.prompt),
                "prompt_eval_count": d.get("prompt_eval_count"), "eval_count": d.get("eval_count"),
                "prompt_eval_s": ns("prompt_eval_duration"), "eval_s": ns("eval_duration"),
                "load_s": ns("load_duration"), "total_s": ns("total_duration"), "pared_s": round(pared, 2),
                "done_reason": d.get("done_reason"), "salida": d["message"]["content"]}
        self.registro.append(fila)
        self.contador.s += fila["prompt_eval_s"] + fila["eval_s"]
        self.contador.tokens += (d.get("prompt_eval_count") or 0) + (d.get("eval_count") or 0)
        fin = FinishReason.length if d.get("done_reason") == "length" else FinishReason.stop
        return GenerationResult(text=d["message"]["content"], finish_reason=fin,
                                model=ModelRef(provider_id="ollama", capability=self.tarea, model=self.modelo),
                                usage=Usage(calls=1, prompt_tokens=d.get("prompt_eval_count") or 0,
                                            completion_tokens=d.get("eval_count") or 0,
                                            inference_seconds=fila["prompt_eval_s"] + fila["eval_s"],
                                            cold_load_seconds=fila["load_s"]))


class SinPublicadas:
    """Cada documento se compara aislado: ninguna entidad publicada previa (igual para ambas variantes)."""

    def find(self, vault_id, names, limit=10, *, alcance=None):
        return []

    def find_contextual(self, vault_id, profile, limit=10, *, alcance=None):
        return []

    def get(self, vault_id, ids, *, alcance=None):
        return []


@dataclass
class Proveedores:
    generation: object
    verification: object
    embeddings: object = None
    vision: object = None
    reranker: object = None


def tiempos_lote(llamadas: list, motor: dict, pared: float) -> dict:
    """Desglose del tiempo (s). Carga, prellenado y generación son los que da Ollama por llamada (extracción y
    verificación por separado); identidad y verificación son de pared, medidos por el motor (incluyen sus
    llamadas al modelo; la identidad incluye la verificación de identidad). En ER no hay embeddings: el
    motor no llama a ningún proveedor de embeddings (0, medido como ausencia de llamadas)."""
    def suma(tarea, k):
        return round(sum(x[k] or 0 for x in llamadas if x["tarea"] == tarea), 2)
    return {"carga_s": round(sum(x["load_s"] or 0 for x in llamadas), 2),
            "prellenado_extraccion_s": suma("generacion", "prompt_eval_s"),
            "generacion_extraccion_s": suma("generacion", "eval_s"),
            "prellenado_verificacion_s": suma("verificacion", "prompt_eval_s"),
            "generacion_verificacion_s": suma("verificacion", "eval_s"),
            "extraccion_pared_s": motor.get("extraccion_s", 0.0),
            "anclaje_y_verificacion_soporte_pared_s": motor.get("anclaje_s", 0.0),
            "identidad_pared_s": motor.get("identidad_s", 0.0),
            "embeddings_s": 0.0,
            "verificacion_soporte_pared_s": motor.get("verificacion_soporte_s", 0.0),
            "verificacion_identidad_pared_s": motor.get("verificacion_identidad_s", 0.0),
            "motor_total_pared_s": motor.get("total_s", 0.0),
            "total_pared_s": round(pared, 2)}


def resumen_lote(lote: dict, llamadas: list) -> dict:
    estados = Counter(c["decision"]["status"] for c in lote["claims"])
    return {"outcome": lote["outcome"], "llamadas": len(llamadas),
            "llamadas_extraccion": sum(1 for x in llamadas if x["tarea"] == "generacion"),
            "tokens_entrada": sum(x["prompt_eval_count"] or 0 for x in llamadas),
            "tokens_salida": sum(x["eval_count"] or 0 for x in llamadas),
            "segundos_inferencia": round(sum(x["prompt_eval_s"] + x["eval_s"] for x in llamadas), 1),
            "segundos_carga": round(sum(x["load_s"] for x in llamadas), 1),
            "afirmaciones": dict(estados),
            "aceptadas": sum(1 for c in lote["claims"] if c["decision"].get("auto_accepted")),
            "entidades_aceptadas": sum(1 for e in lote["entities"] if e["decision"].get("auto_accepted")),
            "pendientes": len(lote["chunk_ids_pending"]), "fallidos": len(lote["chunk_ids_failed"])}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--conjunto", required=True, type=Path)
    ap.add_argument("--salida", required=True, type=Path)
    ap.add_argument("--max-segundos", required=True, type=float)
    ap.add_argument("--max-tokens", required=True, type=int)
    ap.add_argument("--modelo", default="qwen2.5:7b")
    ap.add_argument("--num-ctx", type=int, default=8192)
    ap.add_argument("--max-salida", type=int, default=2048)
    ap.add_argument("--documentos", default="", help="ids de documento separados por comas (vacío: todos)")
    ap.add_argument("--max-fragmentos", type=int, default=0,
                    help="solo los N primeros fragmentos de cada documento (0: todos)")
    ap.add_argument("--variantes", default=",".join(VARIANTES), help="modalidad (solo ER)")
    ap.add_argument("--agrupar", choices=("documento", "boveda"), default="documento",
                    help="unidad de proceso: cada documento aislado, o todos los documentos de una bóveda en una sola "
                         "llamada a process (identidades entre documentos). analisis.json se indexa por esa unidad.")
    a = ap.parse_args(argv)
    variantes = [v for v in a.variantes.split(",") if v]
    if not variantes or set(variantes) - set(VARIANTES):
        ap.error(f"variantes válidas: {', '.join(VARIANTES)}")
    url = os.environ["S9K_OLLAMA_URL"]
    chunks = [SourceChunk.model_validate_json(l) for l in (a.conjunto / "fragmentos.jsonl").read_text().splitlines() if l]
    analisis = json.loads((a.conjunto / "analisis.json").read_text())
    unidad = (lambda c: c.vault_id) if a.agrupar == "boveda" else (lambda c: c.document_id)
    docs = list(dict.fromkeys(unidad(c) for c in chunks))
    if a.documentos:
        docs = [d for d in docs if d in a.documentos.split(",")]
    a.salida.mkdir(parents=True, exist_ok=True)
    contador = Contador(a.max_segundos, a.max_tokens)
    t_inicio = time.monotonic()
    filas, agotado = [], False
    for doc in docs:
        par = {}
        for v in variantes:
            if agotado:
                break
            reg: list = []
            gen = Ollama(url, a.modelo, a.num_ctx, contador, reg, "generacion")
            ver = Ollama(url, a.modelo, a.num_ctx, contador, reg, "verificacion")
            cs = [c for c in chunks if unidad(c) == doc]
            if a.max_fragmentos:
                cs = [c for d_ in dict.fromkeys(c.document_id for c in cs)
                      for c in sorted((c for c in cs if c.document_id == d_), key=lambda c: c.sequence)[:a.max_fragmentos]]
            vault = cs[0].vault_id
            ctx = EngineContext(vault_id=vault, run_id=derive_id("run", vault, "comparacion", v, doc),
                                job_id=derive_id("job", vault, "comparacion", v, doc),
                                config_snapshot_id=config_id(f"comparacion-{v}"), deadline_seconds=1e6,
                                providers=Proveedores(gen, ver), lookup=SinPublicadas(),
                                settings=EngineSettings(max_output_tokens=a.max_salida, max_context_tokens=a.num_ctx))
            motor = MotorIntegrado(ConfiguracionMotor())
            t = time.monotonic()
            d = a.salida / v.replace("+", "mas") / doc.split(":")[-1]
            d.mkdir(parents=True, exist_ok=True)
            try:
                lote = json.loads(motor.process(cs, ctx, analisis_precalculado=analisis[doc]).model_dump_json())
            except Exception as e:  # noqa: BLE001 — un documento que falla se registra y se sigue
                # Las respuestas grabadas se guardan igual: permiten reproducir el fallo sin Qwen.
                (d / "llamadas.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in reg))
                (d / "error.txt").write_text(traceback.format_exc())
                par[v] = {"outcome": "excepcion", "error": f"{type(e).__name__}: {str(e)[:300]}", "llamadas": len(reg),
                          "pared_s": round(time.monotonic() - t, 1),
                          "tiempos": tiempos_lote(reg, motor.ultimos_tiempos, time.monotonic() - t)}
                agotado = contador.s >= a.max_segundos or contador.tokens >= a.max_tokens
                continue
            (d / "lote.json").write_text(json.dumps(lote, ensure_ascii=False, indent=1))
            (d / "llamadas.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in reg))
            par[v] = {**resumen_lote(lote, reg), "pared_s": round(time.monotonic() - t, 1),
                      "tiempos": tiempos_lote(reg, motor.ultimos_tiempos, time.monotonic() - t)}
            agotado = any(i["code"] == "presupuesto_agotado" or "presupuesto" in i["message_es"] for i in lote["issues"]) \
                or contador.s >= a.max_segundos or contador.tokens >= a.max_tokens
        n = len([c for c in chunks if unidad(c) == doc])
        filas.append({"documento": doc, "fragmentos": min(n, a.max_fragmentos or n), **par})
        print(json.dumps(filas[-1], ensure_ascii=False), flush=True)
        if agotado:
            break
    completos = [f for f in filas if all(v in f and "error" not in f[v] for v in variantes)]
    tot = {v: {k: sum(f[v][k] for f in completos) for k in ("llamadas", "tokens_entrada", "tokens_salida",
                                                            "segundos_inferencia", "aceptadas", "entidades_aceptadas")}
           for v in variantes}
    claves_t = sorted({k for f in filas for v in variantes if v in f for k in f[v].get("tiempos", {})})
    tiempos = {v: {k: round(sum(f[v].get("tiempos", {}).get(k, 0.0) for f in filas if v in f), 2) for k in claves_t}
               for v in variantes}
    (a.salida / "resumen.json").write_text(json.dumps(
        {"documentos": filas, "pares_completos": len(completos), "totales_pares_completos": tot,
         "tiempos_totales": tiempos, "pared_total_s": round(time.monotonic() - t_inicio, 1),
         "presupuesto": {"max_segundos": a.max_segundos, "max_tokens": a.max_tokens,
                         "usados_s": round(contador.s, 1), "usados_tokens": contador.tokens, "agotado": agotado}},
        ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
