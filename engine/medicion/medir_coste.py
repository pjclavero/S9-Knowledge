"""Medición de coste del motor SIN inferencia (ronda 4 de B02.4).

Dos fases, fuera del CI:

1. `stanza`: analiza con Stanza real (bajo el cerrojo pesado) fragmentos de
   calibración de tres tamaños (~300, ~2000 y ~8000 caracteres) y guarda los
   análisis en un fichero fuera del repositorio. El texto de calibración nunca se
   copia al repositorio.
2. `medir`: ejecuta el motor que haya en `PYTHONPATH` (versión anterior o nueva)
   sobre esos análisis con un proveedor SIMULADO que responde con un contenido
   fijo derivado del propio análisis sintáctico (mismas entidades y los mismos
   hechos en ambas versiones, cada una en su formato de salida) y un verificador
   simulado. `s9k_engine.coste.ContadorProveedor` anota cada llamada y se estima
   el tiempo con las velocidades medidas por B.

El contenido simulado NO es una predicción de lo que extraerá Qwen: fija una
carga de trabajo igual para comparar formatos, número de llamadas y
reutilización de prefijos. La medida real la hace el organizador con B.

Uso:
  S9K_STANZA_DIR=… python medir_coste.py stanza <carpeta_calibracion> <salida.pkl>
  PYTHONPATH=contracts:<engine> python medir_coste.py medir <salida.pkl> [--json res.json]
"""
from __future__ import annotations

import json
import os
import pickle
import sys
from dataclasses import replace
from pathlib import Path

# --------------------------------------------------------------------- muestras
MUESTRAS_2000 = ["cal-01", "cal-05", "cal-09", "cal-10", "cal-13", "cal-15", "cal-16", "cal-17"]
MUESTRAS_300 = ["cal-02", "cal-06", "cal-11", "cal-12", "cal-14", "cal-16"]
MUESTRAS_8000 = [("es", ["cal-13", "cal-14"]), ("fr", ["cal-01", "cal-02"])]


def _cargar(carpeta: Path, nombre: str):
    from s9k_contrato.fuente import SourceChunk
    return [SourceChunk.model_validate(x) for x in json.loads((carpeta / f"{nombre}.json").read_text())]


def _rehacer(ch, texto: str, etiqueta: str, inicio: int = 0, idioma: str | None = None):
    """Fragmento de medición: una bóveda común, ids nuevos y el texto dado (literal del original)."""
    from s9k_contrato.ids import derive_id
    d = ch.model_dump()
    v = "medicion"
    d.update(vault_id=v, chunk_id=derive_id("chk", v, etiqueta), document_id=derive_id("doc", v, etiqueta),
             sequence=0, text=texto, char_start=inicio, char_end=inicio + len(texto),
             offset_map=[{"chunk_start": 0, "chunk_end": len(texto), "page": None}],
             run_id=derive_id("run", v, "r"), job_id=derive_id("job", v, "j"), language=idioma or ch.language)
    d["source_ref"] = {**d["source_ref"], "pages": None} if isinstance(d.get("source_ref"), dict) else d["source_ref"]
    return type(ch).model_validate(d)


def fase_stanza(carpeta: Path, salida: Path) -> None:
    import os
    from s9k_engine.stanza_adapter import AnalizadorStanza
    an = AnalizadorStanza(os.environ["S9K_STANZA_DIR"], hilos=4)
    datos = {"2000": [], "300": [], "8000": []}
    analisis: dict[str, object] = {}
    # 2000 y 8000: cada fragmento original se analiza solo (límite de memoria medido en ronda 2).
    originales: dict[str, list] = {}
    nombres = sorted(set(MUESTRAS_2000 + MUESTRAS_300 + [n for _, ns in MUESTRAS_8000 for n in ns]),
                     key=lambda n: _cargar(carpeta, n)[0].language)
    for n in nombres:
        originales[n] = _cargar(carpeta, n)
        for ch in originales[n]:
            analisis[ch.chunk_id] = an.analizar(ch)
            print(n, ch.sequence, len(ch.text), "ok", flush=True)
    for n in MUESTRAS_2000:
        ch = max(originales[n], key=lambda c: len(c.text))
        datos["2000"].append((ch.model_dump(mode="json"), analisis[ch.chunk_id]))
    for n in MUESTRAS_300:
        ch = originales[n][0]
        r = analisis[ch.chunk_id]
        corte = max((b for a, b in r.frases if b <= 330), default=None)
        if corte is None:
            continue
        datos["300"].append((ch.model_dump(mode="json"), r, corte))
    for idioma, ns in MUESTRAS_8000:
        partes = [(c.model_dump(mode="json"), analisis[c.chunk_id]) for n in ns for c in originales[n]]
        datos["8000"].append((idioma, partes))
    with open(salida, "wb") as f:
        pickle.dump(datos, f)


# --------------------------------------------------------------------- reconstrucción
def _desplazar(r, off: int, cid: str, cadena_pref: str):
    from s9k_engine.stanza_adapter import CeroAnafora, CorefCandidate, MentionCandidate, ResultadoStanza
    sh = lambda t: (t[0] + off, t[1] + off) if t else t                    # noqa: E731
    men = [MentionCandidate(cid, m.inicio + off, m.fin + off, m.texto, set(m.origen), m.tipo_ner, m.tipo_le,
                            (cadena_pref + m.cadena) if m.cadena else None, m.frase, m.pronominal,
                            m.token_multipalabra, sh(m.nucleo), None, [sh(a) for a in m.aposiciones]) for m in r.menciones]
    ceros = [CeroAnafora(cid, cadena_pref + z.cadena, z.frase, z.verbo_inicio + off if z.verbo_inicio is not None else None,
                         z.verbo_fin + off if z.verbo_fin is not None else None, z.origen) for z in r.ceros]
    cad = [CorefCandidate(cadena_pref + c.clave, [(cid, a + off, b + off) for _, a, b in c.menciones], c.representativo,
                          [z for z in ceros if z.cadena == cadena_pref + c.clave]) for c in r.cadenas]
    pal = []
    for p in r.palabras_pos:
        q = replace(p, inicio=p.inicio + off, fin=p.fin + off, nucleo=sh(p.nucleo))
        # La versión anterior de `Palabra` no tiene rasgos: se conservan igualmente para que
        # el contenido simulado sea idéntico en las dos versiones.
        object.__setattr__(q, "feats", getattr(p, "feats", None))
        pal.append(q)
    return ResultadoStanza(menciones=men, cadenas=cad, ceros=ceros, frases=[sh(f) for f in r.frases],
                           palabras_pos=pal, palabras=r.palabras)


def _recortar(r, corte: int, cid: str):
    x = _desplazar(r, 0, cid, "")
    x.menciones = [m for m in x.menciones if m.fin <= corte]
    claves = {m.clave for m in x.menciones}
    for c in x.cadenas:
        c.menciones = [k for k in c.menciones if k in claves]
        c.ceros = [z for z in c.ceros if z.verbo_fin is not None and z.verbo_fin <= corte]
    x.cadenas = [c for c in x.cadenas if c.menciones or c.ceros]
    x.ceros = [z for c in x.cadenas for z in c.ceros]
    x.frases = [f for f in x.frases if f[1] <= corte]
    x.palabras_pos = [p for p in x.palabras_pos if p.fin <= corte]
    return x


def muestras(pkl: Path):
    from s9k_contrato.fuente import SourceChunk
    from s9k_engine.stanza_adapter import ResultadoStanza
    datos = pickle.loads(pkl.read_bytes())
    out = {}
    g = []
    for i, (d, r) in enumerate(datos["2000"]):
        ch = _rehacer(SourceChunk.model_validate(d), d["text"], f"m2000-{i}")
        g.append((ch, _desplazar(r, 0, ch.chunk_id, f"{ch.chunk_id}#")))
    out["2000"] = g
    g = []
    for i, (d, r, corte) in enumerate(datos["300"]):
        ch = _rehacer(SourceChunk.model_validate(d), d["text"][:corte], f"m300-{i}")
        g.append((ch, _recortar(r, corte, ch.chunk_id)))
    out["300"] = g
    g = []
    for i, (idioma, partes) in enumerate(datos["8000"]):
        texto, off, piezas = "", 0, []
        for d, r in partes:
            if off + len(d["text"]) > 8200:
                break
            piezas.append((off, r))
            texto += d["text"]
            off += len(d["text"])
        ch = _rehacer(SourceChunk.model_validate(partes[0][0]), texto, f"m8000-{i}", idioma=idioma)
        tot = ResultadoStanza()
        for j, (o, r) in enumerate(piezas):
            x = _desplazar(r, o, ch.chunk_id, f"{ch.chunk_id}#{j}-")
            tot.menciones += x.menciones
            tot.cadenas += x.cadenas
            tot.ceros += x.ceros
            tot.frases += x.frases
            tot.palabras_pos += x.palabras_pos
        g.append((ch, tot))
    out["8000"] = g
    return out


# --------------------------------------------------------------------- simulación
NOTA = "La cita menciona a ambas entidades y el verbo indica la relación de forma explícita y directa."


class AnalizadorPrecalculado:
    def __init__(self, res):
        self.res = res

    def analizar_ventana(self, chunks):
        return {c.chunk_id: self.res[c.chunk_id] for c in chunks}

    def analizar(self, ch):
        return self.res[ch.chunk_id]


def _rasgo(p, nombre):
    for par in (getattr(p, "feats", None) or "").split("|"):
        k, _, v = par.partition("=")
        if k == nombre:
            return v
    return None


def _contenido(ch, st):
    """Entidades (NER de Stanza) y hechos (verbo con sujeto y objeto nominales en el
    análisis de dependencias) del fragmento: la misma carga para todas las versiones."""
    from s9k_engine.stanza_adapter import tipo_ner
    texto = ch.text
    ents = []
    vistos = set()
    for m in st.menciones:
        if "ner" in m.origen and m.texto not in vistos and tipo_ner(m.tipo_ner or ""):
            vistos.add(m.texto)
            ents.append((m.texto, tipo_ner(m.tipo_ner).label_es))
    ner = [m for m in st.menciones if "ner" in m.origen]
    pal = sorted(st.palabras_pos, key=lambda p: p.inicio)

    def tramo(w):
        for m in ner:
            if m.inicio <= w.inicio and w.fin <= m.fin:
                return m.inicio, m.fin
        return w.inicio, w.fin

    hechos = []
    for v in pal:
        if v.upos != "VERB" and not v.copula:
            continue
        deps = [p for p in pal if p.nucleo == (v.inicio, v.fin) and p is not v]
        suj = [p for p in deps if (p.deprel or "").startswith("nsubj") and p.upos in ("NOUN", "PROPN")]
        if not suj:
            continue
        s = tramo(suj[0])
        neg = [p for p in deps if _rasgo(p, "Polarity") == "Neg"]
        pol = "-" if neg else "+"
        mod = "posible" if _rasgo(v, "Mood") in ("Sub", "Cnd") else "hecho"
        if v.copula:
            hechos.append(dict(s=s, v=(v.inicio, v.fin), p="condición", ext_viejo=(min(s[0], v.inicio), max(s[1], v.fin)),
                               ext_nuevo=(v.inicio, v.fin), pol=pol, mod=mod))
            continue
        objs = [p for p in deps if (p.deprel or "") in ("obj", "iobj", "obl", "obl:arg") and p.upos in ("NOUN", "PROPN")]
        for o in objs[:2]:
            ot = tramo(o)
            caso = [p for p in pal if p.nucleo == (o.inicio, o.fin) and p.deprel == "case" and p.inicio > v.fin]
            pred = texto[v.inicio:v.fin] + (" " + texto[caso[0].inicio:caso[0].fin] if caso else "")
            lit = texto[v.inicio:caso[0].fin] if caso and texto[v.fin:caso[0].inicio].strip() == "" else texto[v.inicio:v.fin]
            ini_n = neg[0].inicio if neg and neg[0].inicio < v.inicio and texto[neg[0].fin:v.inicio].strip() == "" else v.inicio
            hechos.append(dict(s=s, o=ot, p=pred, ext_viejo=(min(s[0], ot[0], v.inicio), max(s[1], ot[1], v.fin)),
                               ext_nuevo=(ini_n, v.inicio + len(lit)), pol=pol, mod=mod, literal=lit == pred))
    return ents, hechos


class GeneradorSimulado:
    def __init__(self, analisis_por_texto):
        self.por_texto = analisis_por_texto

    def generate(self, req):
        from s9k_contrato.comun import ModelRef, Usage
        from s9k_contrato.proveedores import FinishReason, GenerationResult
        p = req.prompt
        viejo = "_attributes" in p
        suf = "_attributes" if viejo else "_"
        pn = " ".join(p.split())          # LangExtract normaliza espacios y saltos del texto que envía
        ch, st = max(((c, s) for t, (c, s) in self.por_texto.items() if " ".join(t.split()) in pn),
                     key=lambda x: len(x[0].text))
        ents, hechos = _contenido(ch, st)
        t = ch.text
        filas = []
        if "Extrae del texto las entidades" in p:
            # e3: todas las entidades; e4: las de NER no se repiten salvo para precisar el
            # tipo (se simula que solo se precisan las de tipo genérico «otra entidad»).
            filas = [{"entidad": n, f"entidad{suf}": {"tipo": tp}} for n, tp in ents
                     if viejo or tp == "otra entidad"]
        else:
            for h in hechos:
                a, b = h["ext_viejo"] if viejo else h["ext_nuevo"]
                at = {"s": t[slice(*h["s"])]}
                if "o" in h:
                    at["o"] = t[slice(*h["o"])]
                else:
                    at["v"] = t[slice(*h["v"])]
                if viejo or not h.get("literal") or "v" in at or h["pol"] == "-" or ch.language != "es":
                    at["p"] = h["p"]
                if viejo:
                    at.update(pol=h["pol"], mod=h["mod"], atr="narrador")
                else:
                    at["f"] = f"{h['pol']} {h['mod']} narrador"
                filas.append({"afirmacion": t[a:b], f"afirmacion{suf}": at})
        cuerpo = "```json\n" + json.dumps({"extractions": filas}, ensure_ascii=False, separators=(",", ":")) + "\n```"
        return GenerationResult(text=cuerpo, finish_reason=FinishReason.stop,
                                model=ModelRef(provider_id="simulado", capability="generacion", model="simulado"),
                                usage=Usage(calls=1))


class VerificadorSimulado:
    def generate(self, req):
        from s9k_contrato.comun import ModelRef, Usage
        from s9k_contrato.proveedores import FinishReason, GenerationResult
        ident = "identidad" in (req.system or "")
        # Identidad: por defecto «misma» (mismo nombre en el mismo texto suele ser la misma
        # entidad); con S9K_MEDIR_IDENTIDAD=insuficiente se mide el peor caso.
        v = os.environ.get("S9K_MEDIR_IDENTIDAD", "misma") if ident else "sustenta"
        ids = [e["id"] for e in json.loads(req.prompt)["elementos"]]
        if '"nota"' in (req.system or ""):
            texto = json.dumps({"resultados": [{"id": i, "veredicto": v, "nota": NOTA} for i in ids]}, ensure_ascii=False)
        else:
            texto = json.dumps({i: v for i in ids}, ensure_ascii=False, separators=(",", ":"))
        return GenerationResult(text=texto, finish_reason=FinishReason.stop,
                                model=ModelRef(provider_id="simulado", capability="verificacion", model="simulado"),
                                usage=Usage(calls=1))


class BusquedaVacia:
    def find(self, vault_id, names, limit=10):
        return []

    def find_contextual(self, vault_id, profile, limit=10):
        return []

    def get(self, vault_id, ids):
        return []


def _fijas() -> dict[str, int]:
    from langextract import prompting
    import s9k_engine.langextract_adapter as la
    import s9k_engine.verification as ve
    suf = getattr(la, "SUFIJO_ATRIBUTOS", "_attributes")
    out = {}
    for etapa, ins in (("E", la.INSTRUCCION_E), ("R", la.INSTRUCCION_R)):
        gen = prompting.QAPromptGenerator(prompting.PromptTemplateStructured(description=ins, examples=la.ejemplos(etapa)),
                                          format_handler=la.FormatoCompacto(use_fences=True, attribute_suffix=suf))
        out[etapa] = len(gen.render("")) - len("Q: \nA: ")
    out["verificacion_soporte"] = len(ve.SISTEMA_SOPORTE)
    out["verificacion_identidad"] = len(ve.SISTEMA_IDENTIDAD)
    return out


def fase_medir(pkl: Path, salida_json: Path | None) -> dict:
    from s9k_contrato.ids import config_id, derive_id
    from s9k_contrato.motor import EngineContext, EngineSettings
    from s9k_engine import MotorIntegrado
    from s9k_engine.coste import ContadorProveedor, estimar
    import s9k_engine.langextract_adapter as la
    from dataclasses import dataclass

    @dataclass
    class Prov:
        generation: object
        verification: object
        embeddings: object = None
        vision: object = None
        reranker: object = None

    res_total = {"version": la.VERSION_INSTRUCCIONES}
    for tam, grupo in muestras(pkl).items():
        por_texto = {c.text: (c, s) for c, s in grupo}
        anterior = [""]
        textos = tuple(c.text for c, _ in grupo)
        fijas = _fijas()
        gen = ContadorProveedor(GeneradorSimulado(por_texto), textos=textos, fijas=fijas, _anterior=anterior)
        ver = ContadorProveedor(VerificadorSimulado(), fijas=fijas, _anterior=anterior)
        motor = MotorIntegrado(analizador=AnalizadorPrecalculado({c.chunk_id: s for c, s in grupo}))
        ctx = EngineContext(vault_id="medicion", run_id=derive_id("run", "medicion", "r"),
                            job_id=derive_id("job", "medicion", "j"), config_snapshot_id=config_id("medicion"),
                            deadline_seconds=1e9, providers=Prov(gen, ver), lookup=BusquedaVacia(),
                            settings=EngineSettings())
        # Un lote por tamaño (como un trabajo con varios fragmentos).
        lote = motor.process([c for c, _ in grupo], ctx)
        llamadas = gen.registro + ver.registro
        car = sum(len(c.text) for c, _ in grupo)
        con = estimar(llamadas, car, cache_prompt=True)
        sin = estimar(llamadas, car, cache_prompt=False)
        hechos = sum(len(_contenido(c, s)[1]) for c, s in grupo)
        ents = sum(len(_contenido(c, s)[0]) for c, s in grupo)
        res_total[tam] = dict(fragmentos=len(grupo), caracteres=car, entidades_simuladas=ents, hechos_simulados=hechos,
                              afirmaciones_lote=len(lote.claims), publicables=sum(
                                  1 for c in lote.claims if c.decision.auto_accepted),
                              por_regla=motor.diagnostico.get("verificadas_por_regla", 0),
                              descartes=lote.metrics.discarded_by_reason,
                              con_cache=con, sin_cache=sin)
    if salida_json:
        salida_json.write_text(json.dumps(res_total, ensure_ascii=False, indent=1, default=float))
    return res_total


def tabla(r: dict) -> str:
    filas = [f"versión {r['version']}"]
    for tam in ("300", "2000", "8000"):
        x = r[tam]
        filas.append(f"\n## ~{tam} caracteres: {x['fragmentos']} fragmentos, {x['caracteres']} car., "
                     f"{x['entidades_simuladas']} entidades y {x['hechos_simulados']} hechos simulados; "
                     f"afirmaciones en el lote {x['afirmaciones_lote']}, por regla {x['por_regla']}")
        filas.append("| etapa | llamadas | entrada tok | fija tok | texto tok | prellenado tok (caché) | salida tok | s sin caché | s con caché |")
        for e, d in sorted(x["con_cache"]["etapas"].items()):
            s = x["sin_cache"]["etapas"][e]
            filas.append(f"| {e} | {d['llamadas']:.0f} | {d['entrada_tok']:.0f} | {d['fija_tok']:.0f} | {d['texto_tok']:.0f} | "
                         f"{d['prellenado_tok']:.0f} | {d['salida_tok']:.0f} | {s['segundos']:.0f} | {d['segundos']:.0f} |")
        filas.append(f"| **por 1000 car.** | | | | | | | {x['sin_cache']['segundos_por_1000']:.0f} | "
                     f"{x['con_cache']['segundos_por_1000']:.0f} |")
    return "\n".join(filas)


if __name__ == "__main__":
    if sys.argv[1] == "stanza":
        fase_stanza(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        js = Path(sys.argv[sys.argv.index("--json") + 1]) if "--json" in sys.argv else None
        print(tabla(fase_medir(Path(sys.argv[2]), js)))
