"""Llamadas y tiempo del ejecutor de medición con Ollama SIMULADO (B02.4). Sin inferencia y sin red; solo datos
sintéticos: los fragmentos se fabrican con nombres y frases inventados.

Corre el ejecutor real (`medicion/comparar_variantes.py`) sobre N fragmentos sintéticos y devuelve, para cada tope
de segundos, cuántos fragmentos quedan procesados y pendientes, cuántas llamadas de extracción y de verificación
hace y el presupuesto usado. Dos modelos de tiempo:
- fijo: `--extraccion-s` y `--verificacion-s` por llamada (los casos de 100/400/900 s de la revisión);
- estimado (por defecto): generación = tokens de entrada/29 + caracteres del fragmento/5,6 s; verificación = 0,078 s
  por carácter del fragmento citado (constantes del estimador del caso alto de B02.4).

Uso (desde la raíz del repositorio):
    python engine/herramientas/simular_llamadas.py [--fragmentos 13] [--caracteres 1500] [--max-segundos 5400 20000]
                                                   [--extraccion-s 500 --verificacion-s 100] [--alias] [--agrupar]
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(RAIZ / "engine"), str(RAIZ / "contracts"), str(RAIZ / "engine" / "medicion"),
                str(RAIZ / "engine" / "tests")]

PERSONAS = ["Aldo Ferro", "Bruno Sala", "Carlos Vega", "Dario Luz", "Elena Mar", "Fabio Roca", "Gema Sol",
            "Hugo Pardo", "Irene Valdés", "Julia Nieto", "Lucas Brea", "Marta Lobo"]
LUGARES = ["Torre Alta", "Villa Roca", "Puerto Gris", "Isla Rota", "Monte Claro", "Vado Hondo"]
VERBOS = ["atacó", "defendió", "visitó", "abandonó"]
CPT, PRE, GEN, VER = 5996 / 1990, 29.0, 5.6, 116 / 1488      # caracteres por token; s por token y por carácter
PATRON = re.compile(r"([A-ZÁÉÍÓÚ]\w+ [A-ZÁÉÍÓÚ]\w+) (" + "|".join(VERBOS) + r") ([A-ZÁÉÍÓÚ]\w+ [A-ZÁÉÍÓÚ]\w+)\.")


def fragmentos(n: int, caracteres: int):
    from fabricas import fragmento
    out, ini = [], 0
    for i in range(n):
        frases, k = [], 0
        while sum(len(f) + 1 for f in frases) < caracteres:
            p, v, l = PERSONAS[(i + k) % len(PERSONAS)], VERBOS[k % len(VERBOS)], LUGARES[(i * 3 + k) % len(LUGARES)]
            frases.append(f"{p} {v} {l}.")
            k += 1
        t = " ".join(frases)
        out.append(fragmento(t, seq=i, inicio=ini))
        ini += len(t) + 1
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fragmentos", type=int, default=13)
    ap.add_argument("--caracteres", type=int, default=1500, help="longitud aproximada de cada fragmento")
    ap.add_argument("--max-segundos", type=int, nargs="+", default=[5400, 20000])
    ap.add_argument("--extraccion-s", type=float, default=None, help="tiempo fijo por llamada de extracción")
    ap.add_argument("--verificacion-s", type=float, default=None, help="tiempo fijo por llamada de verificación")
    ap.add_argument("--alias", action="store_true", help="una fila de alias por par de nombres consecutivos")
    ap.add_argument("--agrupar", action="store_true", help="--agrupar boveda (una llamada por bóveda)")
    a = ap.parse_args(argv)

    import comparar_variantes as CV
    from fabricas import AnalizadorFalso
    from s9k_engine.engine import MotorIntegrado
    chs = fragmentos(a.fragmentos, a.caracteres)
    cnt = {"gen": 0, "ver": 0}

    def pedir(self, cuerpo):
        p = cuerpo["messages"][-1]["content"]
        if cuerpo.get("format"):
            cnt["ver"] += 1
            d = json.loads(p)
            citas = list((d.get("citas") or {}).values())
            c0 = next((c for c in chs if citas and str(citas[0])[:40] in c.text), None)
            s = a.verificacion_s if a.verificacion_s is not None else VER * len(c0.text if c0 else chs[0].text)
            ident = "distinta" in json.dumps(cuerpo["format"])
            txt = json.dumps({e["id"]: "misma" if ident else "sustenta" for e in d["elementos"]})
            ent, sal = len(p) / CPT, 40
        else:
            cnt["gen"] += 1
            c = next((c for c in chs if c.text in p), max(chs, key=lambda c: sum(w in p for w in set(c.text.split()))))
            hechos = PATRON.findall(c.text)
            nombres = list(dict.fromkeys(x for h in hechos for x in (h[0], h[2])))
            filas = [{"entidad": x, "entidad_": {"tipo": "persona" if x in PERSONAS else "lugar"}} for x in nombres]
            if a.alias:
                ps = [x for x in nombres if x in PERSONAS]
                for x, y in zip(ps, ps[1:]):
                    i, j = c.text.find(x), c.text.find(y)
                    if 0 <= i < j and j + len(y) - i < 200:
                        filas.append({"alias": c.text[i:j + len(y)], "alias_": {"nombre": x, "alias": y, "ta": "apodo"}})
            for s_, v, o in dict.fromkeys(hechos):
                filas.append({"afirmacion": f"{s_} {v} {o}", "afirmacion_": {"s": s_, "p": v, "o": o, "f": "+ hecho narrador"}})
            txt = "```json\n" + json.dumps({"extractions": filas}, ensure_ascii=False) + "\n```"
            ent, sal = len(p) / CPT, len(c.text) * 1.0
            s = a.extraccion_s if a.extraccion_s is not None else ent / PRE + sal / GEN
        return {"message": {"content": txt}, "done_reason": "stop", "eval_count": int(sal),
                "prompt_eval_count": int(ent), "eval_duration": s * 1e9, "prompt_eval_duration": 0,
                "load_duration": 0}

    previos = (CV.Ollama._pedir, CV.CargaUnica.comprobar, dict(os.environ))
    CV.Ollama._pedir = pedir
    CV.CargaUnica.comprobar = lambda s: None
    os.environ["S9K_OLLAMA_URL"] = "http://ollama.invalid"
    os.environ.pop("S9K_IA_GUARDA_CMD", None)
    resultados = []
    try:
        _simular(a, CV, chs, cnt, resultados, MotorIntegrado, AnalizadorFalso)
    finally:
        CV.Ollama._pedir, CV.CargaUnica.comprobar = previos[0], previos[1]
        os.environ.clear()
        os.environ.update(previos[2])
    print(json.dumps({"fragmentos": a.fragmentos, "caracteres": a.caracteres, "alias": a.alias,
                      "extraccion_s": a.extraccion_s, "verificacion_s": a.verificacion_s,
                      "resultados": resultados}, ensure_ascii=False, indent=1))
    return 0


def _simular(a, CV, chs, cnt, resultados, MotorIntegrado, AnalizadorFalso) -> None:
    with tempfile.TemporaryDirectory(prefix="sim-") as tmp:
        conj = Path(tmp) / "conjunto"
        conj.mkdir()
        (conj / "fragmentos.jsonl").write_text("\n".join(c.model_dump_json() for c in chs))
        (conj / "analisis.json").write_text(json.dumps(
            {chs[0].document_id: MotorIntegrado(analizador=AnalizadorFalso({})).analizar(chs)}))
        for max_s in a.max_segundos:
            cnt.update(gen=0, ver=0)
            sal = Path(tmp) / f"s{max_s}"
            with contextlib.redirect_stdout(sys.stderr):     # el ejecutor imprime su resumen por documento
                rc = CV.main(["--conjunto", str(conj), "--salida", str(sal), "--max-segundos", str(max_s), "--max-tokens",
                              "120000", "--carga-unica", *(["--agrupar", "boveda"] if a.agrupar else [])])
            r = json.loads((sal / "resumen.json").read_text())
            docs = r["documentos"]
            resultados.append({"max_segundos": max_s, "rc": rc, "pares_completos": r["pares_completos"],
                               "procesados": [d.get("ER", {}).get("procesados") for d in docs],
                               "pendientes": [d.get("ER", {}).get("pendientes") for d in docs],
                               "aceptadas": [d.get("ER", {}).get("aceptadas") for d in docs],
                               "llamadas_extraccion": cnt["gen"], "llamadas_verificacion": cnt["ver"],
                               "presupuesto": r["presupuesto"]})


if __name__ == "__main__":
    sys.exit(main())
