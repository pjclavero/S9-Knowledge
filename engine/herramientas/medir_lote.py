"""Tamaño del lote del motor (B02.4) con textos inventados y proveedores simulados: sin inferencia ni red.

Para cada número de fragmentos (por defecto 10, 100 y 500), cada uno en su documento y con las mismas personas y
lugares repetidos, corre el motor real (`MotorIntegrado.process`) con un generador que devuelve las entidades y los
hechos de ese fragmento y un verificador que lo sustenta todo y da «misma» a las identidades. Mide los bytes del lote
en JSON, las evidencias por entidad, el tiempo y el pico de memoria (tracemalloc), y el crecimiento por fragmento
entre el tamaño menor y el mayor (> 1,5 = más que lineal).

Uso (desde la raíz del repositorio):
    python engine/herramientas/medir_lote.py [--fragmentos 10 100 500] [--frases 3] [--restringidos 4] [--ambito]

Con `--ambito` (revisión de 6794b5bc: coste de los enlaces): la primera mitad de los fragmentos se publica (como en
`tests/test_audiencias.py`, con el nivel de cada cita) y la segunda se procesa con ámbito y la búsqueda simulada que
aplica el alcance como B, así que hay consultas de otros lectores y enlaces. Se mide esa segunda mitad: consultas a la
búsqueda, elementos y peticiones de identidad, y lo extra frente a la misma mitad sin ámbito (sin consultas extra).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import Counter
import tracemalloc
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(RAIZ / "engine"), str(RAIZ / "contracts"), str(RAIZ / "engine" / "tests")]

PERSONAS = ["Aldo Ferro", "Bruno Sala", "Carlos Vega", "Dario Luz", "Elena Mar", "Fabio Roca", "Gema Sol",
            "Hugo Pardo", "Irene Valdés", "Julia Nieto", "Lucas Brea", "Marta Lobo"]
LUGARES = ["Torre Alta", "Villa Roca", "Puerto Gris", "Isla Rota", "Monte Claro", "Vado Hondo"]
VERBOS = ["atacó", "defendió", "visitó", "abandonó"]
NAR = {"pol": "+", "mod": "hecho", "atr": "narrador"}


def _fragmentos(n: int, frases: int, restringidos: int = 0, ambito=None):
    """Fragmento i: `frases` oraciones «Persona verbo Lugar.» sin repetir nombre dentro del fragmento."""
    from fabricas import VAULT, documento_stanza, fragmento
    from s9k_contrato.ids import derive_id, sha256_de
    chunks, docs, hechos = [], {}, {}
    for i in range(n):
        filas = [(PERSONAS[(i + k) % len(PERSONAS)], VERBOS[(i + k) % len(VERBOS)], LUGARES[(i + k) % len(LUGARES)])
                 for k in range(frases)]
        texto = " ".join(f"{p} {v} {l}." for p, v, l in filas)
        base = fragmento(texto).model_dump()
        ch = type(fragmento(texto)).model_validate({
            **base, "visibilidad_documental": "personaje" if restringidos and i % restringidos == 0 else "general", "document_id": derive_id("doc", VAULT, f"medida-{i}"),
            "chunk_id": derive_id("chk", VAULT, f"medida-{i}", "0"), "source_hash": sha256_de(f"medida-{i}".encode()),
            **({"ambito": ambito.model_dump()} if ambito is not None else {})})
        chunks.append(ch)
        docs[ch.chunk_id] = documento_stanza(texto, entidades=[(x, t) for p, _, l in filas for x, t in
                                                              ((p, "PER"), (l, "LOC"))], verbos=set(VERBOS))
        hechos[texto] = filas
    return chunks, docs, hechos


def medir(n: int, frases: int, restringidos: int = 0) -> dict:
    from fabricas import AnalizadorFalso, GeneradorFalso, VerificadorFalso, contexto, respuesta_le, resultado
    from s9k_engine import MotorIntegrado
    chunks, docs, hechos = _fragmentos(n, frases, restringidos)

    def generar(req):
        filas = next(f for t, f in hechos.items() if t in req.prompt)
        ext = []
        for p, v, l in filas:
            ext += [("entidad", p, {"tipo": "persona"}), ("entidad", l, {"tipo": "ciudad"}),
                    ("afirmacion", f"{p} {v} {l}", {"s": p, "p": v, "o": l, **NAR})]
        return resultado(respuesta_le(ext))

    from fabricas import BusquedaFalsa
    tracemalloc.start()
    t0 = time.perf_counter()
    motor = MotorIntegrado(analizador=AnalizadorFalso(docs))
    ver, busqueda = VerificadorFalso(identidad=lambda e: "misma"), BusquedaFalsa()
    lote = motor.process(chunks, contexto(GeneradorFalso(generar), ver, busqueda, plazo=1e9))
    segundos = time.perf_counter() - t0
    _, pico = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    js = lote.model_dump_json()
    ents = [e for e in lote.entities if not e.is_event]
    por_entidad = [len(e.evidence_ids) for e in ents] or [0]
    return {"fragmentos": n, "procesados": len(lote.chunk_ids_processed), "pendientes": len(lote.chunk_ids_pending),
            "entidades": len(ents), "afirmaciones": len(lote.claims), "evidencias": len(lote.evidences),
            "bytes": len(js.encode()), "bytes_por_fragmento": round(len(js.encode()) / n, 1),
            "evidencias_por_entidad": {"media": round(statistics.mean(por_entidad), 2), "max": max(por_entidad)},
            "segundos": round(segundos, 3), "segundos_por_fragmento": round(segundos / n, 4),
            "memoria_pico_mib": round(pico / 2 ** 20, 1),
            # Con documentos restringidos (de personaje): vistas de lectores y preguntas por audiencia (cota: del
            # orden de las piezas nuevas de cada vista entre cinco, no K·G).
            "identidad_por_audiencia": motor.diagnostico.get("identidad_por_audiencia"),
            # Coste en IA de la identidad: elementos preguntados al verificador de identidad (y peticiones), y
            # consultas a la búsqueda.
            "identidad_elementos": sum(len(json.loads(r.prompt).get("elementos", [])) for r in ver.peticiones
                                       if "verificador de identidad" in (r.system or "")),
            "identidad_peticiones": sum(1 for r in ver.peticiones if "verificador de identidad" in (r.system or "")),
            "consultas_busqueda": len(busqueda.perfiles)}


def medir_enlaces(n: int, frases: int, restringidos: int) -> dict:
    """La segunda mitad con ámbito, sobre lo publicado de la primera (ver el docstring del módulo)."""
    import dataclasses
    from fabricas import AnalizadorFalso, GeneradorFalso, VerificadorFalso, contexto, respuesta_le, resultado
    from s9k_engine import MotorIntegrado
    from test_audiencias import P1, Busqueda, publicadas_de
    chunks, docs, hechos = _fragmentos(n, frases, restringidos, ambito=P1)

    def generar(req):
        filas = next(f for t, f in hechos.items() if t in req.prompt)
        ext = []
        for p, v, l in filas:
            ext += [("entidad", p, {"tipo": "persona"}), ("entidad", l, {"tipo": "ciudad"}),
                    ("afirmacion", f"{p} {v} {l}", {"s": p, "p": v, "o": l, **NAR})]
        return resultado(respuesta_le(ext))
    # Los fragmentos llevan el ámbito del contexto (el contrato rechaza otro: AISLAMIENTO_AMBITO); la misma segunda
    # mitad sin ámbito, para lo extra, sale de los mismos fragmentos sin él (mismos ids).
    sin_amb, _, _ = _fragmentos(n, frases, restringidos)
    uno, dos, dos_sin = chunks[: n // 2], chunks[n // 2:], sin_amb[n // 2:]
    lote1 = MotorIntegrado(analizador=AnalizadorFalso(docs)).process(
        uno, dataclasses.replace(contexto(GeneradorFalso(generar), VerificadorFalso(identidad=lambda e: "misma"),
                                          plazo=1e9), ambito=P1))
    cands, niveles_ev = publicadas_de(lote1, {c.chunk_id: c for c in chunks})

    def una(con_ambito: bool) -> dict:
        ver, b = VerificadorFalso(identidad=lambda e: "misma"), Busqueda(cands, niveles_ev)
        ctx = contexto(GeneradorFalso(generar), ver, b, plazo=1e9)
        if con_ambito:
            ctx = dataclasses.replace(ctx, ambito=P1)
        t0 = time.perf_counter()
        MotorIntegrado(analizador=AnalizadorFalso(docs)).process(dos if con_ambito else dos_sin, ctx)
        ident = [r for r in ver.peticiones if "verificador de identidad" in (r.system or "")]
        return {"consultas_busqueda": len(b.consultas),
                "consultas_por_nivel": dict(sorted(Counter(str(c[3]) for c in b.consultas).items())),
                "identidad_elementos": sum(len(json.loads(r.prompt).get("elementos", [])) for r in ident),
                "identidad_peticiones": len(ident), "segundos": round(time.perf_counter() - t0, 3)}
    con, sin = una(True), una(False)
    return {"fragmentos": n, "publicadas": len(cands), "segunda_mitad": len(dos), "con_ambito": con,
            "sin_ambito": sin, "extra_por_enlaces": {k: round(con[k] - sin[k], 3) for k in con
                                                     if k != "consultas_por_nivel"}}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--fragmentos", type=int, nargs="+", default=[10, 100, 500])
    ap.add_argument("--frases", type=int, default=3, help="oraciones por fragmento (máximo 6)")
    ap.add_argument("--restringidos", type=int, default=0,
                    help="uno de cada N fragmentos es de personaje (su propio documento); 0 = ninguno")
    ap.add_argument("--ambito", action="store_true", help="coste de los enlaces: segunda mitad con ámbito")
    a = ap.parse_args(argv)
    if not 1 <= a.frases <= len(LUGARES):
        ap.error("--frases entre 1 y 6")
    if a.ambito:
        print(json.dumps({"enlaces": [medir_enlaces(n, a.frases, a.restringidos) for n in sorted(a.fragmentos)]},
                         ensure_ascii=False, indent=1))
        return 0
    filas = []
    for n in sorted(a.fragmentos):
        fila = medir(n, a.frases, a.restringidos)
        if a.restringidos:
            # Lo EXTRA por los documentos restringidos: el mismo lote con todo general.
            sin = medir(n, a.frases, 0)
            fila["extra_por_restringidos"] = {k: fila[k] - sin[k] for k in (
                "identidad_elementos", "identidad_peticiones", "consultas_busqueda")}
            fila["extra_por_restringidos"]["segundos"] = round(fila["segundos"] - sin["segundos"], 3)
        filas.append(fila)
    out = {"medidas": filas}
    if len(filas) >= 2 and filas[0]["fragmentos"] < filas[-1]["fragmentos"]:
        out["crecimiento_por_fragmento"] = {
            k: round(filas[-1][k] / filas[0][k], 2) if filas[0][k] else None
            for k in ("bytes_por_fragmento", "segundos_por_fragmento")}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
