"""Comparación real de las dos modalidades de extracción (ronda 6, orden del propietario §5).

Ejecuta «E+R» (dos llamadas) y «ER» (una llamada con ids de mención) sobre los MISMOS
fragmentos, con el análisis de Stanza ya guardado (fase 2: no se carga Stanza), y graba
los contadores de Ollama de cada llamada. Por documento se ejecutan las dos variantes
seguidas (E+R y luego ER), así que un corte por presupuesto deja pares comparables.

Entrada (`--conjunto DIR`, fuera del repositorio):
  - fragmentos.jsonl: `SourceChunk` (uno por línea);
  - analisis.json: {document_id: salida de `MotorIntegrado.analizar` de ese documento}.
Ollama: URL en la variable `S9K_OLLAMA_URL` (no se pasa por la línea de órdenes ni se versiona).

Presupuesto (obligatorio, lo fija el organizador): `--max-segundos` (inferencia acumulada,
según los contadores de Ollama) y `--max-tokens` (entrada + salida acumuladas). Al
superarse, la llamada siguiente no se hace: el proveedor lanza `PresupuestoAgotado`, el
motor deja el fragmento pendiente y el ejecutor no empieza más documentos.

Salida (`--salida DIR`): por variante y documento, `lote.json` y `llamadas.jsonl`; y
`resumen.json` con totales por variante (llamadas, tokens, segundos, afirmaciones por
estado, aceptadas) para los documentos completados por ambas variantes.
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

VARIANTES = ("E+R", "ER")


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

    def find(self, vault_id, names, limit=10):
        return []

    def find_contextual(self, vault_id, profile, limit=10):
        return []

    def get(self, vault_id, ids):
        return []


@dataclass
class Proveedores:
    generation: object
    verification: object
    embeddings: object = None
    vision: object = None
    reranker: object = None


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
    ap.add_argument("--variantes", default=",".join(VARIANTES), help="variantes separadas por comas (E+R, ER)")
    a = ap.parse_args(argv)
    variantes = [v for v in a.variantes.split(",") if v]
    if not variantes or set(variantes) - set(VARIANTES):
        ap.error(f"variantes válidas: {', '.join(VARIANTES)}")
    url = os.environ["S9K_OLLAMA_URL"]
    chunks = [SourceChunk.model_validate_json(l) for l in (a.conjunto / "fragmentos.jsonl").read_text().splitlines() if l]
    analisis = json.loads((a.conjunto / "analisis.json").read_text())
    docs = list(dict.fromkeys(c.document_id for c in chunks))
    if a.documentos:
        docs = [d for d in docs if d in a.documentos.split(",")]
    a.salida.mkdir(parents=True, exist_ok=True)
    contador = Contador(a.max_segundos, a.max_tokens)
    filas, agotado = [], False
    for doc in docs:
        par = {}
        for v in variantes:
            if agotado:
                break
            reg: list = []
            gen = Ollama(url, a.modelo, a.num_ctx, contador, reg, "generacion")
            ver = Ollama(url, a.modelo, a.num_ctx, contador, reg, "verificacion")
            cs = [c for c in chunks if c.document_id == doc]
            if a.max_fragmentos:
                cs = sorted(cs, key=lambda c: c.sequence)[:a.max_fragmentos]
            vault = cs[0].vault_id
            ctx = EngineContext(vault_id=vault, run_id=derive_id("run", vault, "comparacion", v, doc),
                                job_id=derive_id("job", vault, "comparacion", v, doc),
                                config_snapshot_id=config_id(f"comparacion-{v}"), deadline_seconds=1e6,
                                providers=Proveedores(gen, ver), lookup=SinPublicadas(),
                                settings=EngineSettings(max_output_tokens=a.max_salida, max_context_tokens=a.num_ctx))
            motor = MotorIntegrado(ConfiguracionMotor(modalidad_extraccion=v))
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
                          "pared_s": round(time.monotonic() - t, 1)}
                agotado = contador.s >= a.max_segundos or contador.tokens >= a.max_tokens
                continue
            (d / "lote.json").write_text(json.dumps(lote, ensure_ascii=False, indent=1))
            (d / "llamadas.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in reg))
            par[v] = {**resumen_lote(lote, reg), "pared_s": round(time.monotonic() - t, 1)}
            agotado = any(i["code"] == "presupuesto_agotado" or "presupuesto" in i["message_es"] for i in lote["issues"]) \
                or contador.s >= a.max_segundos or contador.tokens >= a.max_tokens
        n = len([c for c in chunks if c.document_id == doc])
        filas.append({"documento": doc, "fragmentos": min(n, a.max_fragmentos or n), **par})
        print(json.dumps(filas[-1], ensure_ascii=False), flush=True)
        if agotado:
            break
    completos = [f for f in filas if all(v in f and "error" not in f[v] for v in variantes)]
    tot = {v: {k: sum(f[v][k] for f in completos) for k in ("llamadas", "tokens_entrada", "tokens_salida",
                                                            "segundos_inferencia", "aceptadas", "entidades_aceptadas")}
           for v in variantes}
    (a.salida / "resumen.json").write_text(json.dumps(
        {"documentos": filas, "pares_completos": len(completos), "totales_pares_completos": tot,
         "presupuesto": {"max_segundos": a.max_segundos, "max_tokens": a.max_tokens,
                         "usados_s": round(contador.s, 1), "usados_tokens": contador.tokens, "agotado": agotado}},
        ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
