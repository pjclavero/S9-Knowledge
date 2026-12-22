"""Informe de medición de una selección de fragmentos (p. ej., la parte B de diciembre).

Uso (todo fuera del repositorio: gold, resultados e informe):

    cd evaluation && PYTHONPATH=.:../contracts:../integration python -m s9k_evaluacion.informe_medicion \\
        --gold-dir <dir con *.gold.json (solo esos)> --resultados <dir del motor> [...] [--lote L.json ...] \\
        [--fragmentos fragmentos.jsonl ...] [--asignar BOVEDA_LOTE=BOVEDA_GOLD[,BOVEDA_GOLD...] ...] \\
        --salida <dir fuera del repo>

`--resultados` acepta el directorio de la comprobación del motor (`01_fragmentos.jsonl` y `lote_fase*.json`).
`--fragmentos` declara la selección prevista (JSONL o JSON de `SourceChunk`): con ella se comprueba que el motor
emitió los mismos identificadores de fragmento.

Qué hace, sin inferencia y sin servicios:
1. Carga el gold con el esquema actual (`gold.cargar`, con validación).
2. Asigna cada lote a su gold (misma bóveda; si no, `--asignar`; varias bóvedas gold se combinan con ids prefijados).
3. RESTRINGE el gold a los fragmentos que el motor procesó de verdad: un fragmento gold entra solo si los
   fragmentos procesados del mismo documento cubren su rango. Lo demás se lista como hueco, sin FN.
4. Compara con `comparador.comparar` (mínimo 15 por categoría: por debajo, «no evaluable»).
5. Añade lo que el comparador no resume: información correcta descartada (encontrada en E1 y ausente en E4),
   pérdidas por anclaje (contrafactual con anclaje marcado como verificado, solo E2), etiquetas y umbrales.

Cada cifra lleva su referencia: «provisional (gold de desarrollo sin revisión humana)» o «con referencia validada».
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from s9k_contrato.conocimiento import ClaimStatus, KnowledgeBatch, es_publicable
from s9k_contrato.fuente import SourceChunk

from .comparador import CATEGORIAS, ETAPAS, MINIMO_H1, PRECISION_AUTOACEPTADO, UMBRALES, comparar
from .gold import cargar, indexar, validar_esquema

PROVISIONAL = "provisional (gold de desarrollo sin revisión humana)"
VALIDADA = "con referencia validada"
AVISO_H1 = ("Esta selección de fragmentos de desarrollo NO sirve para superar H1: el gold no tiene revisión "
            "humana, el material es de calibración (visible para el Equipo A) y la muestra no alcanza el mínimo "
            "por categoría. Las cifras son de diagnóstico.")
HOLGURA = 2   # caracteres de separación (saltos de línea) tolerados entre fragmentos consecutivos
FALTANTES = {"entidades": ("entidad_faltante", "gold"), "relaciones": ("relacion_faltante", "gold"),
             "atributos": ("atributo_faltante", "gold"), "eventos": ("evento_faltante", "gold"),
             "cronologia": ("cronologia_faltante", None)}


# --------------------------------------------------------------------------- entrada
def _sha(h: str) -> str:
    return h.removeprefix("sha256:")


def leer_chunks(rutas: Iterable[Path]) -> list[SourceChunk]:
    out = []
    for r in rutas:
        texto = Path(r).read_text(encoding="utf-8")
        if Path(r).suffix == ".jsonl":
            datos = [json.loads(x) for x in texto.splitlines() if x.strip()]
        else:
            d = json.loads(texto)
            datos = d if isinstance(d, list) else [d]
        out += [SourceChunk.model_validate(x) for x in datos]
    return out


def leer_resultados(dirs: Iterable[Path], lotes_sueltos: Iterable[Path]) -> tuple[list[KnowledgeBatch], list[SourceChunk]]:
    lotes, chunks = [], []
    for d in dirs:
        d = Path(d)
        if (d / "01_fragmentos.jsonl").exists():
            chunks += leer_chunks([d / "01_fragmentos.jsonl"])
        lotes += [KnowledgeBatch.model_validate_json(f.read_text(encoding="utf-8"))
                  for f in sorted(d.glob("lote_fase*.json"))]
    lotes += [KnowledgeBatch.model_validate_json(Path(f).read_text(encoding="utf-8")) for f in lotes_sueltos]
    return lotes, chunks


# --------------------------------------------------------------------------- cobertura
def _cubre(tramos: list[tuple[int, int]], ini: int, fin: int) -> bool:
    pos = ini
    for a, b in sorted(tramos):
        if a > pos + HOLGURA:
            break
        pos = max(pos, b)
        if pos >= fin:
            return True
    return pos >= fin


def _rango_gold(fr: dict) -> list[tuple[int, int]] | None:
    if fr.get("tramos") is not None:
        return [(int(a), int(b)) for a, b in fr["tramos"]]
    if fr.get("inicio") is None or fr.get("fin") is None:
        return None
    return [(fr["inicio"], fr["fin"])]


def cobertura(gold: dict, procesados: list[SourceChunk]) -> list[dict]:
    """Estado de cada fragmento del gold frente a los fragmentos procesados del mismo documento."""
    por_doc = defaultdict(list)
    for c in procesados:
        por_doc[_sha(c.source_hash)].append((c.char_start, c.char_end))
    out = []
    for i, d in enumerate(gold["documentos"]):
        tr = por_doc.get(d["sha256"], [])
        rango = _rango_gold(d["fragmento"])
        if not tr:
            estado = "no procesado"
        elif rango is None:
            estado = "parcial"   # fragmento sin límites: no se puede afirmar que el motor lo cubrió
        elif all(_cubre(tr, a, b) for a, b in rango):
            estado = "evaluado"
        elif any(not (b2 <= a or a2 >= b) for a, b in rango for a2, b2 in tr):
            estado = "parcial"
        else:
            estado = "no procesado"
        out.append({"gold": gold["vault_id"], "indice": i, "documento_sha256": d["sha256"],
                    "inicio": d["fragmento"].get("inicio"), "fin": d["fragmento"].get("fin"), "estado": estado})
    return out


def referencias_sueltas(gold: dict) -> list[dict]:
    """Sujetos, objetos, participantes y lugares del gold que no declara ningún fragmento conservado: el hecho
    no puede emparejarse (FN inevitable) y el gold debe declarar la entidad también en ese fragmento."""
    ids = {e["id"] for d in gold["documentos"] for e in [*d["entidades"], *d["eventos"]]}
    out = []
    for d in gold["documentos"]:
        refs = [("relacion", r["sujeto"]) for r in d["relaciones"]] + [
            ("relacion", r["objeto"]) for r in d["relaciones"] if r.get("objeto") and r.get("valor") is None] + [
            ("atributo", a["sujeto"]) for a in d["atributos"]] + [
            ("evento", p) for ev in d["eventos"] for p in [*(ev.get("participantes") or []), ev.get("lugar")] if p]
        for tipo, ref in refs:
            if ref not in ids:
                out.append({"en": tipo, "referencia": ref, "documento_sha256": d["sha256"],
                            "inicio": d["fragmento"].get("inicio")})
    return out


_CLAVES_ID = {"id", "sujeto", "objeto", "participantes", "lugar", "antes", "despues", "homonimos_distintos",
              "entity_id", "hablante"}


def _prefijar(d: Any, ids: set[str], pref: str, clave: str | None = None) -> Any:
    if isinstance(d, dict):
        return {k: _prefijar(v, ids, pref, k) for k, v in d.items()}
    if isinstance(d, list):
        if clave == "salida_erronea":
            return [pref + x if isinstance(x, str) and x in ids and i in (0, 2) else x for i, x in enumerate(d)]
        return [_prefijar(x, ids, pref, clave) for x in d]
    if isinstance(d, str) and clave in _CLAVES_ID and d in ids:
        return pref + d
    return d


def combinar(golds: list[dict], vault: str) -> dict:
    """Un gold para una bóveda de lote que abarca varias bóvedas gold. Los ids se prefijan con la bóveda
    gold de origen para no fusionar entidades de golds distintos. La revisión humana exige la de todos."""
    if len(golds) == 1:
        g = copy.deepcopy(golds[0])
        g["vault_id"] = vault
        return g
    docs, revisado = [], True
    for g in golds:
        ids = {e["id"] for d in g["documentos"] for e in d["entidades"]} | {
            e["id"] for d in g["documentos"] for e in d["eventos"]}
        docs += [_prefijar(d, ids, f"{g['vault_id']}/") for d in g["documentos"]]
        revisado &= indexar(g).revisado
    base = copy.deepcopy(golds[0])
    base.update(vault_id=vault, documentos=docs, cronologia_entre_documentos=[])
    if not revisado:
        base["procedencia"] = {**base.get("procedencia", {}), "revisiones": []}
    return base


# --------------------------------------------------------------------------- informe
def _referencia(golds) -> str:
    return VALIDADA if golds and all(g.revisado for g in golds) else PROVISIONAL


def _faltantes(inf: dict, etapa: str, cat: str) -> set[str]:
    err, campo = FALTANTES[cat]
    out = set()
    for v, b in inf["por_boveda"].items():
        for e in b["etapas"][etapa][cat].get("errores", []):
            if e["error"] == err:
                out.add(f"{v}|{e[campo]}" if campo else f"{v}|{e['antes']}<{e['despues']}")
    return out


def _cifras(inf: dict, cat: str, etapa: str, ref: str) -> dict:
    d = dict(inf["metricas"][etapa][cat].get("conjunto", {}))
    d.pop("errores", None)
    extraidas = d.get("tp_prediccion", 0) + d.get("fp", 0)
    return {"n": d.get("n_gold", 0), "esperadas": d.get("n_gold", 0), "extraidas_en_alcance": extraidas,
            "correctas": d.get("tp_prediccion", 0), "encontradas_del_gold": d.get("tp", 0), "fp": d.get("fp", 0),
            "fn": d.get("fn", 0), "fuera_de_alcance": d.get("fuera_de_alcance", 0),
            "precision": d.get("precision"), "recobrado": d.get("recobrado"), "f1": d.get("f1"),
            "estado": d.get("estado"), "motivo": d.get("motivo"), "referencia": ref}


def _anclaje_forzado(lotes: list[KnowledgeBatch]) -> list[KnowledgeBatch]:
    out = []
    for b in lotes:
        d = b.model_dump(mode="json")
        for e in d["evidences"]:
            e["anchor_verified"] = True
        out.append(KnowledgeBatch.model_validate(d))
    return out


def _objetos(b: KnowledgeBatch):
    yield from (("entidad", e.entity_id, e.decision, e.evidence_ids) for e in b.entities if not e.is_event)
    yield from (("afirmacion", c.claim_id, c.decision, c.evidence_ids) for c in b.claims)
    yield from (("evento", x.event_id, x.decision, x.evidence_ids) for x in b.events)


def _etiquetas(lotes: list[KnowledgeBatch]) -> dict:
    from .comprobaciones import parece_no_castellano

    tipos = Counter(e.entity_type.label_es for b in lotes for e in b.entities)
    preds = Counter(c.predicate.label_es for b in lotes for c in b.claims)
    roles = Counter(p.role.label_es for b in lotes for x in b.events for p in x.participants)
    sospechosas = sorted({x for x in [*tipos, *preds, *roles] if parece_no_castellano(x)})
    return {"tipos_de_entidad": len(tipos), "predicados": len(preds), "roles": len(roles),
            "etiquetas_sospechosas_todas_las_etapas": sospechosas,
            "nota": "heurística léxica de CA-01; CA-01 solo juzga lo publicable"}


def medir(gold_rutas: list[Path], lotes: list[KnowledgeBatch], chunks: list[SourceChunk],
          seleccion: list[SourceChunk], asignar: dict[str, list[str]], minimo: int = MINIMO_H1) -> dict:
    gold_crudo = {}
    errores_esquema = {}
    for r in gold_rutas:
        g = json.loads(Path(r).read_text(encoding="utf-8"))
        e = validar_esquema(g)
        if e:
            errores_esquema[Path(r).name] = e[:10]
        gold_crudo[g["vault_id"]] = g
    if errores_esquema:
        raise ValueError(f"gold que no carga con el esquema actual: {errores_esquema}")
    cargar(gold_rutas)   # misma carga que el comparador (esquema + índice)

    todos = {c.chunk_id: c for c in [*seleccion, *chunks]}
    huecos: list[dict] = []
    # ---- fragmentos procesados por bóveda del lote
    procesados: dict[str, list[SourceChunk]] = defaultdict(list)
    fragmentos_lote = []
    for b in lotes:
        for cid in b.chunk_ids_processed:
            c = todos.get(cid)
            if c is None:
                huecos.append({"tipo": "fragmento_procesado_sin_texto", "lote": b.batch_id, "chunk_id": cid})
            else:
                procesados[b.vault_id].append(c)
        fragmentos_lote.append({"lote": b.batch_id, "boveda": b.vault_id, "outcome": b.outcome.value,
                                "procesados": len(b.chunk_ids_processed), "pendientes": len(b.chunk_ids_pending),
                                "fallidos": len(b.chunk_ids_failed)})

    # ---- identificadores frente a la selección prevista
    ids_motor = {cid for b in lotes for cid in [*b.chunk_ids_processed, *b.chunk_ids_pending, *b.chunk_ids_failed]}
    sel = {c.chunk_id: c for c in seleccion}
    rango_motor = {(_sha(todos[c].source_hash), todos[c].char_start, todos[c].char_end): c for c in ids_motor if c in todos}
    comprobacion_ids = {
        "seleccion": len(sel), "emitidos_por_el_motor": len(ids_motor),
        "coinciden": sorted(set(sel) & ids_motor),
        "seleccion_sin_procesar": sorted(c for c in set(sel) - ids_motor
                                         if (_sha(sel[c].source_hash), sel[c].char_start, sel[c].char_end) not in rango_motor),
        "mismo_rango_otro_id": sorted({c: rango_motor[(_sha(sel[c].source_hash), sel[c].char_start, sel[c].char_end)]
                                       for c in set(sel) - ids_motor
                                       if (_sha(sel[c].source_hash), sel[c].char_start, sel[c].char_end) in rango_motor}.items()),
        "procesados_fuera_de_la_seleccion": sorted(ids_motor - set(sel)) if sel else [],
    }
    for c in comprobacion_ids["seleccion_sin_procesar"]:
        huecos.append({"tipo": "fragmento_de_la_seleccion_sin_procesar", "chunk_id": c})
    for c, otro in comprobacion_ids["mismo_rango_otro_id"]:
        huecos.append({"tipo": "identificador_distinto", "seleccion": c, "motor": otro})

    # ---- asignación lote -> gold(s), restringida a lo procesado
    golds_eval, cobert, asignacion = [], [], {}
    for vault, cs in sorted(procesados.items()):
        if vault in asignar:
            fuentes = asignar[vault]
        elif vault in gold_crudo:
            fuentes = [vault]
        else:
            shas = {_sha(c.source_hash) for c in cs}
            fuentes = sorted({v for v, g in gold_crudo.items() for d in g["documentos"] if d["sha256"] in shas})
            if len(fuentes) > 1:
                raise ValueError(f"la bóveda {vault!r} corresponde a varios golds {fuentes}: use --asignar")
        if not fuentes:
            huecos.append({"tipo": "boveda_sin_gold", "boveda": vault})
            continue
        restringidos = []
        for v in fuentes:
            g = copy.deepcopy(gold_crudo[v])
            est = cobertura(g, cs)
            cobert += est
            g["documentos"] = [d for d, e in zip(g["documentos"], est) if e["estado"] == "evaluado"]
            if g["documentos"]:
                restringidos.append(g)
        for g in restringidos:
            for x in referencias_sueltas(g):
                huecos.append({"tipo": "gold_referencia_a_entidad_no_declarada_en_lo_evaluado", "gold": g["vault_id"], **x})
        if not restringidos:
            huecos.append({"tipo": "boveda_sin_fragmentos_gold_procesados", "boveda": vault})
            continue
        golds_eval.append(indexar(combinar(restringidos, vault)))
        asignacion[vault] = vault
    usados = {v for vs in asignar.values() for v in vs} | set(procesados)
    for v, g in sorted(gold_crudo.items()):
        if v not in usados and not any(x["gold"] == v for x in cobert):
            cobert += [{**x, "estado": "no procesado"} for x in cobertura(g, [])]
    for x in cobert:
        if x["estado"] != "evaluado":
            huecos.append({"tipo": f"fragmento_gold_{x['estado'].replace(' ', '_')}", **x})
    # Fragmentos procesados sin gold.
    gold_rangos = defaultdict(list)
    for g in gold_crudo.values():
        for d in g["documentos"]:
            gold_rangos[d["sha256"]] += _rango_gold(d["fragmento"]) or []
    for vault, cs in procesados.items():
        for c in cs:
            if not any(not (b <= c.char_start or a >= c.char_end) for a, b in gold_rangos.get(_sha(c.source_hash), [])):
                huecos.append({"tipo": "fragmento_procesado_sin_gold", "boveda": vault, "chunk_id": c.chunk_id})

    # ---- textos para recomprobar citas (CA-02): reconstruidos desde los fragmentos
    # Fuera de los fragmentos queda «\0»: una cita que caiga ahí no coincide (no se da por buena).
    buffers: dict[str, list[str]] = {}
    for c in todos.values():
        if len(c.text) != c.char_end - c.char_start:
            continue   # fragmento con mapa de desplazamientos (OCR): no se reconstruye
        buf = buffers.setdefault(_sha(c.source_hash), [])
        buf.extend("\0" * (c.char_end - len(buf)))
        buf[c.char_start:c.char_end] = list(c.text)
    textos = {sha: "".join(buf) for sha, buf in buffers.items()}
    chunks_lotes = [c for c in todos.values() if c.chunk_id in ids_motor or c.chunk_id in sel]

    lotes_eval = [b for b in lotes if b.vault_id in asignacion]
    inf = comparar(golds_eval, lotes_eval, chunks=chunks_lotes, textos=textos, asignacion=asignacion, minimo=minimo)
    inf_anclaje = comparar(golds_eval, _anclaje_forzado(lotes_eval), chunks=chunks_lotes, textos=textos,
                           asignacion=asignacion, minimo=minimo)
    ref = _referencia(golds_eval)
    for x in fragmentos_lote:
        x["violaciones_validar_lote"] = inf["condiciones"]["violaciones_validar_lote"].get(x["lote"], [])

    categorias = {}
    for cat in CATEGORIAS:
        categorias[cat] = {"E1_extraido": _cifras(inf, cat, "E1", ref), "E4_publicado": _cifras(inf, cat, "E4", ref)}
    descartada = {}
    for cat in FALTANTES:
        f = {e: _faltantes(inf, e, cat) for e in ETAPAS}
        descartada[cat] = {"n": len(f["E4"] - f["E1"]), "perdida_en_E2_no_sustentada_o_sin_anclaje": sorted(f["E2"] - f["E1"]),
                           "perdida_en_E3_no_autoaceptada": sorted(f["E3"] - f["E2"]),
                           "perdida_en_E4_no_publicable_o_lote_invalido": sorted(f["E4"] - f["E3"] - f["E1"]),
                           "ausente_en_E4": sorted(f["E4"] - f["E1"]), "referencia": ref}
    anclaje_obj = Counter()
    for b in lotes_eval:
        ev = {e.evidence_id: e for e in b.evidences}
        for tipo, _i, dec, evs in _objetos(b):
            if dec.status == ClaimStatus.sustentado and not (evs and all(x in ev and ev[x].anchor_verified for x in evs)):
                anclaje_obj[tipo] += 1
    perdidas_anclaje = {"objetos_sustentados_sin_anclaje_verificado": dict(anclaje_obj), "referencia": ref,
                        "hechos_gold_perdidos_en_E2": {
                            cat: inf_anclaje["metricas"]["E2"][cat].get("conjunto", {}).get("tp", 0)
                            - inf["metricas"]["E2"][cat].get("conjunto", {}).get("tp", 0) for cat in CATEGORIAS},
                        "nota": "contrafactual: misma comparación con todas las evidencias marcadas como ancladas"}
    estados = Counter((d.status.value, bool(d.auto_accepted), es_publicable(d))
                      for b in lotes_eval for _tipo, _id, d, _evs in _objetos(b))
    inventada = {
        "negativos_del_gold_violados": {e: sum(1 for m in inf["marcas"] if m["tipo"] == "negativo_violado"
                                               and m.get("etapa") == e) for e in ETAPAS},
        "aceptadas_sin_pareja_en_el_gold_E3": len(inf["condiciones"]["CA-03"]["aceptadas_sin_pareja_gold"]),
        "CA-03": inf["condiciones"]["CA-03"]["estado"], "referencia": ref,
        "nota": "un negativo violado es invención demostrada; una aceptada sin pareja la adjudica una persona"}
    umbrales = {}
    for cat in CATEGORIAS:
        d = inf["metricas"]["E4"][cat].get("conjunto", {})
        umbrales[cat] = {"precision_minima": UMBRALES[cat][0], "recobrado_minimo": UMBRALES[cat][1],
                         "precision": d.get("precision"), "recobrado": d.get("recobrado"), "n": d.get("n_gold", 0),
                         "estado": d.get("estado"), "referencia": ref}
    auto = inf["metricas"]["E3"]["aceptado_automaticamente"].get("conjunto", {})
    umbrales["aceptado_automaticamente"] = {"precision_minima": PRECISION_AUTOACEPTADO, "precision": auto.get("precision"),
                                            "n": auto.get("n_gold", 0), "estado": auto.get("estado"),
                                            "cobertura_final": auto.get("cobertura_final"), "referencia": ref}
    ca = {k: {"estado": v.get("estado"), "n": v.get("n")} for k, v in inf["condiciones"].items()
          if k.startswith("CA-") and isinstance(v, dict)}

    return {
        "aviso_h1": AVISO_H1,
        "referencia": ref,
        "minimo_por_categoria": minimo,
        "gold": {"ficheros": sorted(Path(r).name for r in gold_rutas), "carga_con_esquema_actual": True,
                 "evaluados": {g.vault_id: inf["gold"][g.vault_id]["referencia"] for g in golds_eval}},
        "1_documentos_y_fragmentos": {
            "lotes": fragmentos_lote,
            "documentos_procesados": len({_sha(c.source_hash) for cs in procesados.values() for c in cs}),
            "fragmentos_procesados": sum(len(cs) for cs in procesados.values()),
            "fragmentos_gold": cobert, "identificadores": comprobacion_ids},
        "2_5_categorias": categorias,
        "6_precision_recobrado_f1": {e: {cat: _cifras(inf, cat, e, ref) for cat in CATEGORIAS} for e in ETAPAS},
        "7_informacion_inventada": inventada,
        "8_informacion_correcta_descartada": {"por_categoria": descartada,
                                              "objetos_por_estado": [{"estado": s, "auto": a, "publicable": p, "n": n}
                                                                     for (s, a, p), n in sorted(estados.items())]},
        "9_perdidas_por_anclaje": perdidas_anclaje,
        "10_castellano": {"CA-01": inf["condiciones"]["CA-01"], **_etiquetas(lotes_eval)},
        "11_umbrales_criterios": {"E4": umbrales, "condiciones": ca,
                                  "fuente": "docs/CRITERIOS_DE_ACEPTACION.md §1-§3 (umbrales sin cambios)"},
        "huecos": huecos,
        "comparador": inf,
    }


# --------------------------------------------------------------------------- salida
def _p(x) -> str:
    return "—" if x is None else f"{x:.3f}"


def markdown(r: dict) -> str:
    L = ["# Informe de medición (parte B)", "", f"> **{r['aviso_h1']}**", "",
         f"Referencia de todas las cifras: **{r['referencia']}**. Mínimo por categoría: {r['minimo_por_categoria']} "
         "(por debajo, «no evaluable»).", ""]
    d = r["1_documentos_y_fragmentos"]
    L += ["## 1. Documentos y fragmentos", "",
          f"Documentos procesados: {d['documentos_procesados']}; fragmentos procesados: {d['fragmentos_procesados']}.", "",
          "| Gold | Documento | Inicio | Fin | Estado |", "|---|---|---:|---:|---|"]
    L += [f"| {x['gold']} | {x['documento_sha256'][:12]} | {x['inicio']} | {x['fin']} | {x['estado']} |"
          for x in d["fragmentos_gold"]]
    ids = d["identificadores"]
    L += ["", f"Identificadores: selección {ids['seleccion']}, emitidos {ids['emitidos_por_el_motor']}, "
          f"coinciden {len(ids['coinciden'])}, mismo rango con otro id {len(ids['mismo_rango_otro_id'])}, "
          f"selección sin procesar {len(ids['seleccion_sin_procesar'])}.", "",
          "## 2-6. Categorías (E1 = todo lo extraído; E4 = publicado)", "",
          "| Categoría | Etapa | n | Extraídas | Correctas | FN | P | R | F1 | Estado | Referencia |",
          "|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|"]
    for cat, et in r["2_5_categorias"].items():
        for e, c in et.items():
            L.append(f"| {cat} | {e} | {c['n']} | {c['extraidas_en_alcance']} | {c['correctas']} | {c['fn']} | "
                     f"{_p(c['precision'])} | {_p(c['recobrado'])} | {_p(c['f1'])} | {c['estado'] or ''} | {c['referencia']} |")
    inv = r["7_informacion_inventada"]
    L += ["", "## 7. Información inventada", "",
          f"Negativos del gold violados por etapa: {inv['negativos_del_gold_violados']}; aceptadas sin pareja (E3): "
          f"{inv['aceptadas_sin_pareja_en_el_gold_E3']}; CA-03: {inv['CA-03']}. Referencia: {inv['referencia']}.", "",
          "## 8. Información correcta descartada (en E1, ausente en E4)", ""]
    L += [f"- {cat}: {v['n']} ({v['referencia']})" for cat, v in r["8_informacion_correcta_descartada"]["por_categoria"].items()]
    a = r["9_perdidas_por_anclaje"]
    L += ["", "## 9. Pérdidas por anclaje", "",
          f"Objetos sustentados sin anclaje verificado: {a['objetos_sustentados_sin_anclaje_verificado']}; "
          f"hechos del gold perdidos en E2: {a['hechos_gold_perdidos_en_E2']} ({a['referencia']}).", "",
          "## 10. Castellano", "", f"CA-01: {r['10_castellano']['CA-01']['estado']}; etiquetas sospechosas: "
          f"{r['10_castellano']['etiquetas_sospechosas_todas_las_etapas']}.", "",
          "## 11. Umbrales de CRITERIOS_DE_ACEPTACION.md (E4)", "",
          "| Categoría | P mín. | R mín. | P | R | n | Estado | Referencia |", "|---|---:|---:|---:|---:|---:|---|---|"]
    for cat, u in r["11_umbrales_criterios"]["E4"].items():
        L.append(f"| {cat} | {u['precision_minima']} | {u.get('recobrado_minimo', '—')} | {_p(u['precision'])} | "
                 f"{_p(u.get('recobrado'))} | {u['n']} | {u['estado'] or ''} | {u['referencia']} |")
    L += ["", f"Condiciones: {r['11_umbrales_criterios']['condiciones']}", "", "## Huecos", ""]
    L += [f"- {h['tipo']}: " + ", ".join(f"{k}={v}" for k, v in h.items() if k != "tipo") for h in r["huecos"]] or ["- ninguno"]
    return "\n".join(L) + "\n"


def _fuera_del_repo(salida: Path) -> None:
    raiz = Path(__file__).resolve().parents[2]
    s = salida.resolve()
    if s == raiz or raiz in s.parents:
        raise SystemExit(f"la salida debe quedar fuera del repositorio (contiene citas de documentos): {salida}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="s9k_evaluacion.informe_medicion")
    ap.add_argument("--gold-dir", type=Path, required=True)
    ap.add_argument("--resultados", type=Path, nargs="*", default=[])
    ap.add_argument("--lote", type=Path, nargs="*", default=[])
    ap.add_argument("--fragmentos", type=Path, nargs="*", default=[], help="selección prevista (SourceChunk)")
    ap.add_argument("--asignar", nargs="*", default=[], metavar="BOVEDA_LOTE=GOLD[,GOLD]")
    ap.add_argument("--minimo", type=int, default=MINIMO_H1)
    ap.add_argument("--salida", type=Path, required=True)
    a = ap.parse_args(argv)
    _fuera_del_repo(a.salida)
    lotes, chunks = leer_resultados(a.resultados, a.lote)
    if not lotes:
        raise SystemExit("no hay lotes: indique --resultados o --lote")
    asignar = {k: v.split(",") for k, v in (x.split("=", 1) for x in a.asignar)}
    r = medir(sorted(a.gold_dir.glob("*.gold.json")), lotes, chunks, leer_chunks(a.fragmentos), asignar, a.minimo)
    a.salida.mkdir(parents=True, exist_ok=True)
    (a.salida / "informe.json").write_text(json.dumps(r, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (a.salida / "informe.md").write_text(markdown(r), encoding="utf-8")
    sys.stdout.write(f"informe: {a.salida / 'informe.md'} (referencia: {r['referencia']}; huecos: {len(r['huecos'])})\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
