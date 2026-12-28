"""Recuento del corpus frente al mínimo de H1 y hoja de revisión humana de un gold (sin modelos ni servicios).

- `recuento`: hechos gold obligatorios en alcance por ámbito y categoría (las definiciones del comparador), con lo
  que falta para el mínimo de CRITERIOS §4.1. Un fragmento repetido en otra bóveda (variante «por obra») cuenta
  una sola vez (PLAN_DE_PRUEBAS §3: el mismo documento no cuenta dos veces).
- `casos`: una fila por caso que la persona acepta, corrige o rechaza. El orden sigue lo que pesa cada caso en la
  medida: primero la declaración de exhaustividad de cada fragmento (sin ella no hay recobrado); después cada hecho
  obligatorio por su peso, 1/n de su categoría en su ámbito (lo que cambia la tasa si el caso es erróneo; en una
  identidad, sus pares entre el total de pares); después los negativos estructurados y, al final, lo `menor`.

La hoja contiene citas de documentos: se escribe solo fuera del repositorio.
"""
from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from itertools import combinations
from pathlib import Path
from typing import Iterable

from .comparador import CATEGORIAS, MINIMO_H1
from .gold import indexar, validar_esquema

VERSION = "1.0.0"
# Segundos estimados por caso (lectura de la propuesta y la cita, y decisión). La exhaustividad incluye leer el
# fragmento entero buscando hechos que falten. Son estimaciones declaradas, no medidas.
SEGUNDOS = {"exhaustividad": 240, "entidad": 10, "identidad": 15, "relacion": 25, "atributo": 25, "evento": 30,
            "cronologia": 15, "negativo": 20}
BANDAS = {0: "P0 exhaustividad del fragmento", 1: "P1 categoría bajo el mínimo o caso de mucho peso",
          2: "P2 hecho obligatorio", 3: "P3 negativo estructurado", 4: "P4 menor (no cuenta como FN)"}


def _clave_doc(d: dict) -> tuple:
    f = d.get("fragmento") or {}
    return d["sha256"], f.get("inicio"), f.get("fin")


def _sin_pasaje(d: dict) -> dict:
    """La anotación sin el identificador de fragmento, que cambia con la bóveda aunque el texto sea el mismo."""
    return {k: v for k, v in d.items() if k != "pasaje"}


def sin_duplicados(golds: Iterable[tuple[str, dict]]) -> tuple[list[tuple[str, dict]], list[dict]]:
    """Quita los fragmentos ya presentes en un gold anterior (orden de entrada). Devuelve los golds restantes y
    la lista de duplicados, indicando si su anotación es idéntica a la del primero (entonces la decisión humana
    sobre el primero vale también para el duplicado; si no lo es, hay que revisarlo aparte)."""
    vistos: dict[tuple, tuple[str, dict]] = {}
    salida, duplicados = [], []
    for nombre, g in golds:
        docs = []
        for d in g["documentos"]:
            k = _clave_doc(d)
            if k in vistos:
                duplicados.append({"gold": nombre, "documento": d["documento"], "inicio": k[1], "fin": k[2],
                                   "igual_a": vistos[k][0], "anotacion_identica": _sin_pasaje(d) == _sin_pasaje(vistos[k][1])})
            else:
                vistos[k] = (nombre, d); docs.append(d)
        if docs:
            salida.append((nombre, dict(g, documentos=docs)))
    return salida, duplicados


def _pares(x, e) -> int:
    ms = sorted({(s, i, f) for s, i, f in e.menciones if x.en_alcance(s, i)})
    return len(list(combinations(ms, 2)))


def n_por_categoria(g: dict) -> dict[str, int]:
    x = indexar(g)
    ents = [e for e in x.entidades.values() if e.obligatorio and e.en_alcance]
    return {"entidades": len(ents), "relaciones": sum(r.obligatorio and r.en_alcance for r in x.relaciones),
            "identidades": sum(_pares(x, e) for e in ents),
            "atributos": sum(a.obligatorio and a.en_alcance for a in x.atributos),
            "eventos": sum(e.obligatorio and e.en_alcance for e in x.eventos.values()),
            "cronologia": sum(ob for _, _, ob in x.cronologia)}


def recuento(golds: list[tuple[str, dict]], minimo: int = MINIMO_H1) -> dict:
    unicos, duplicados = sin_duplicados(golds)
    por_ambito: dict[str, dict[str, int]] = defaultdict(lambda: dict.fromkeys(CATEGORIAS, 0))
    fragmentos: dict[str, int] = defaultdict(int)
    for _, g in unicos:
        amb = g.get("ambito") or "sin ámbito"
        fragmentos[amb] += len(g["documentos"])
        for c, n in n_por_categoria(g).items():
            por_ambito[amb][c] += n
    total = {c: sum(v[c] for v in por_ambito.values()) for c in CATEGORIAS}
    faltan = {a: {c: max(0, minimo - v[c]) for c in CATEGORIAS} for a, v in por_ambito.items()}
    return {"minimo": minimo, "por_ambito": {a: dict(v) for a, v in sorted(por_ambito.items())}, "total": total,
            "fragmentos": dict(fragmentos), "faltan_por_ambito": dict(sorted(faltan.items())),
            "faltan_total": {c: max(0, minimo - total[c]) for c in CATEGORIAS}, "duplicados_excluidos": duplicados}


def _nombre(ents: dict, i: str | None) -> str:
    return ents[i]["nombre"] if i in ents else str(i)


def _cita(x: dict) -> str:
    return ((x.get("evidencia") or {}).get("cita") or "").replace("\n", " ")


def casos(nombre: str, g: dict, n_ambito: dict[str, int], minimo: int = MINIMO_H1,
          indices: list[int] | None = None) -> list[dict]:
    """Casos de un gold (ya sin duplicados), con su peso. `n_ambito`: n por categoría del ámbito del gold.
    `indices`: posición de cada documento en el gold ORIGINAL (los ids de caso la usan, para el importador)."""
    x = indexar(g)
    filas = []
    ents = {e["id"]: e for d in g["documentos"] for e in d["entidades"]}

    def fila(cat, sub, d, k, propuesta, cita, obligatorio, peso):
        banda = 1 if obligatorio and (n_ambito.get(cat, 0) < minimo or peso >= 1 / minimo) else 2 if obligatorio else 4
        filas.append({"id": f"{g['vault_id']}#{k}", "banda": banda, "peso": round(peso, 4), "categoria": sub,
                      "boveda": g["vault_id"], "ambito": g.get("ambito"), "documento": d["documento"],
                      "fragmento": f"{_clave_doc(d)[1]}-{_clave_doc(d)[2]}", "propuesta": propuesta, "cita": cita,
                      "segundos": SEGUNDOS[sub]})

    for di, d in enumerate(g["documentos"]):
        ix = indices[di] if indices else di
        ob = lambda z: z.get("peso", "obligatorio") == "obligatorio"   # noqa: E731
        filas.append({"id": f"{g['vault_id']}#d{ix}:exhaustividad", "banda": 0, "peso": 1.0,
                      "categoria": "exhaustividad", "boveda": g["vault_id"], "ambito": g.get("ambito"),
                      "documento": d["documento"], "fragmento": f"{_clave_doc(d)[1]}-{_clave_doc(d)[2]}",
                      "propuesta": "El gold recoge TODOS los hechos de este fragmento (si falta alguno, escríbalo).",
                      "cita": "", "segundos": SEGUNDOS["exhaustividad"]})
        for i, e in enumerate(d["entidades"]):
            al = f"; alias: {', '.join(e['alias'])}" if e.get("alias") else ""
            fila("entidades", "entidad", d, f"d{ix}:e{i}", f"«{e['nombre']}» es una entidad de tipo {e['tipo']}{al}",
                 _cita(e), ob(e), 1 / max(1, n_ambito.get("entidades", 0)))
            ge = x.entidades.get(e["id"])
            if ge is not None and ob(e) and len({(m.get("inicio"), m.get("fin")) for m in e.get("menciones") or []}) > 1:
                ms = " | ".join(m.get("texto") or "" for m in e["menciones"])
                fila("identidades", "identidad", d, f"d{ix}:m{i}", f"Todas estas menciones son «{e['nombre']}»: {ms}",
                     "", True, _pares(x, ge) / max(1, n_ambito.get("identidades", 0)))
        for i, r in enumerate(d["relaciones"]):
            literal = r.get("objeto") is None or r.get("valor") is not None
            cat, sub = ("atributos", "atributo") if literal else ("relaciones", "relacion")
            destino = r.get("valor") if literal else _nombre(ents, r.get("objeto"))
            marcas = [m for m in ("NEGADA" if r.get("polaridad") == "negativa" else "",
                                  f"modalidad: {r['modalidad']}" if r.get("modalidad") not in (None, "afirmada") else "",
                                  f"atribución: {json.dumps(r['atribucion'], ensure_ascii=False)}" if r.get("atribucion") else "",
                                  f"tiempo: {r['tiempo']}" if r.get("tiempo") else "") if m]
            fila(cat, sub, d, f"d{ix}:r{i}", f"{_nombre(ents, r['sujeto'])} — {r['predicado']} → {destino}"
                 + (f" [{'; '.join(marcas)}]" if marcas else ""), _cita(r), ob(r), 1 / max(1, n_ambito.get(cat, 0)))
        for i, a in enumerate(d["atributos"]):
            fila("atributos", "atributo", d, f"d{ix}:a{i}",
                 f"{_nombre(ents, a['sujeto'])}: {a['atributo']} = {a['valor']}{' ' + a['unidad'] if a.get('unidad') else ''}",
                 _cita(a), ob(a), 1 / max(1, n_ambito.get("atributos", 0)))
        evs = {e["id"]: e for e in d["eventos"]}
        for i, e in enumerate(d["eventos"]):
            fila("eventos", "evento", d, f"d{ix}:v{i}",
                 f"Evento: {e['descripcion']}; participantes: {', '.join(_nombre(ents, p) for p in e['participantes'])}"
                 f"; lugar: {_nombre(ents, e['lugar']) if e.get('lugar') else '—'}; tiempo: {e.get('tiempo') or '—'}",
                 _cita(e), ob(e), 1 / max(1, n_ambito.get("eventos", 0)))
        for i, c in enumerate(d["cronologia"]):
            a, b = evs.get(c["antes"], {}), evs.get(c["despues"], {})
            fila("cronologia", "cronologia", d, f"d{ix}:c{i}",
                 f"«{a.get('descripcion', c['antes'])}» ocurre ANTES que «{b.get('descripcion', c['despues'])}»",
                 c.get("base") or "", ob(c), 1 / max(1, n_ambito.get("cronologia", 0)))
        for i, n in enumerate(d.get("negativos") or []):
            filas.append({"id": f"{g['vault_id']}#d{ix}:n{i}", "banda": 3, "peso": 0.0, "categoria": "negativo",
                          "boveda": g["vault_id"], "ambito": g.get("ambito"), "documento": d["documento"],
                          "fragmento": f"{_clave_doc(d)[1]}-{_clave_doc(d)[2]}",
                          "propuesta": f"Verdadero negativo ({n['tipo']}): {n['descripcion']}. Sería un error: {n['salida_erronea']}",
                          "cita": _cita(n), "segundos": SEGUNDOS["negativo"]})
    return filas


def ordenar(filas: list[dict]) -> list[dict]:
    filas = sorted(filas, key=lambda f: (f["banda"], -f["peso"], f["id"]))
    acum = 0
    for k, f in enumerate(filas, 1):
        acum += f["segundos"]; f["orden"] = k; f["minutos_acumulados"] = round(acum / 60, 1)
    return filas


def _fuera_del_repo(salida: Path) -> None:
    raiz = Path(__file__).resolve().parents[2]
    s = salida.resolve()
    if s == raiz or raiz in s.parents:
        raise SystemExit(f"la hoja debe quedar fuera del repositorio (contiene citas de documentos): {salida}")


COLUMNAS = ["orden", "id", "banda", "peso", "minutos_acumulados", "ambito", "boveda", "documento", "fragmento",
            "categoria", "propuesta", "cita", "decision", "correccion", "nota"]


def todos_los_casos(golds: list[tuple[str, dict]], minimo: int = MINIMO_H1) -> tuple[list[dict], dict, list[dict]]:
    """Los casos de la hoja, en su orden; con el recuento y los duplicados. Lo usan la hoja y el importador."""
    rec = recuento(golds, minimo)
    unicos, duplicados = sin_duplicados(golds)
    # Un duplicado con anotación distinta se revisa aparte (no cuenta dos veces, pero su gold es otro).
    distintos = {(d["gold"], d["documento"], d["inicio"], d["fin"]) for d in duplicados if not d["anotacion_identica"]}
    for nombre, g in golds:
        docs = [d for d in g["documentos"] if (nombre, d["documento"], *_clave_doc(d)[1:]) in distintos]
        if docs:
            unicos.append((nombre, dict(g, documentos=docs)))
    originales = dict(golds)

    def indices(nombre, g):
        docs = originales[nombre]["documentos"]
        return [next(k for k, o in enumerate(docs) if o is d) for d in g["documentos"]]
    filas = ordenar([f for nombre, g in unicos
                     for f in casos(nombre, g, rec["por_ambito"].get(g.get("ambito") or "sin ámbito", {}), minimo,
                                    indices(nombre, g))])
    return filas, rec, duplicados


def escribir(salida: Path, golds: list[tuple[str, dict]], textos: dict[tuple, str], minimo: int = MINIMO_H1) -> dict:
    _fuera_del_repo(salida)
    filas, rec, duplicados = todos_los_casos(golds, minimo)
    salida.mkdir(parents=True, exist_ok=True)
    with open(salida / "hoja.csv", "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNAS, extrasaction="ignore")
        w.writeheader()
        for f in filas:
            w.writerow({**f, "banda": BANDAS[f["banda"]], "decision": "", "correccion": "", "nota": ""})
    minutos = {BANDAS[b]: round(sum(f["segundos"] for f in filas if f["banda"] <= b) / 60) for b in BANDAS}
    L = [f"# Hoja de revisión humana del gold (versión {VERSION})", "",
         "Para cada caso: **A** aceptar · **C** corregir (escriba la corrección) · **R** rechazar. Rellene las columnas "
         "`decision`, `correccion` y `nota` de `hoja.csv` (se abre con una hoja de cálculo). Este documento solo sirve "
         "para leer los fragmentos. Los casos van ordenados por lo que pesan en la medida: puede parar en cualquier "
         "punto, y lo revisado queda registrado.", "",
         "Tiempo estimado acumulado hasta el final de cada banda: " + "; ".join(f"{k}: {v} min" for k, v in minutos.items()), "",
         "No es una revisión automática: nada de esta hoja está decidido por un modelo.", ""]
    for d in duplicados:
        if d["anotacion_identica"]:
            L.append(f"- La decisión sobre {d['igual_a']} ({d['documento']}, {d['inicio']}-{d['fin']}) vale también "
                     f"para {d['gold']}: su anotación es la misma.")
    L.append("")
    por_frag: dict[tuple, list[dict]] = defaultdict(list)
    for f in filas:
        por_frag[(f["boveda"], f["documento"], f["fragmento"])].append(f)
    for (bov, doc, frag), fs in sorted(por_frag.items(), key=lambda kv: min(f["orden"] for f in kv[1])):
        texto = textos.get((bov, doc, frag)) or textos.get((doc, frag)) or "(texto del fragmento no disponible)"
        L += [f"## {bov} · {doc} · caracteres {frag}", "", "> " + texto.replace("\n", "\n> "), ""]
        L += [f"- **{f['orden']}** `{f['id']}` ({f['categoria']}, {BANDAS[f['banda']][:2]}): {f['propuesta']}"
              + (f" — cita: «{f['cita']}»" if f["cita"] else "") for f in sorted(fs, key=lambda f: f["orden"])]
        L.append("")
    (salida / "HOJA_REVISION.md").write_text("\n".join(L), encoding="utf-8")
    resumen = {"version": VERSION, "casos": len(filas),
               "duplicados_cubiertos_por_la_misma_decision": [d for d in duplicados if d["anotacion_identica"]], "por_banda": {BANDAS[b]: sum(f["banda"] == b for f in filas) for b in BANDAS},
               "minutos_acumulados_por_banda": minutos, "recuento": rec}
    (salida / "resumen.json").write_text(json.dumps(resumen, ensure_ascii=False, indent=1), encoding="utf-8")
    return resumen


def candidatos(destino: list[tuple[str, dict]], fuente: list[tuple[str, dict]], minimo: int = MINIMO_H1) -> list[dict]:
    """Eventos y cronología obligatorios de OTRO gold (`fuente`) que caen dentro de los fragmentos del gold
    `destino`, como casos para que la persona decida si se incorporan. No modifica ningún gold.
    Un evento se sitúa por el inicio de su evidencia; un par de cronología, si sus dos eventos caen dentro."""
    rec = recuento(destino, minimo)
    unicos, _ = sin_duplicados(destino)
    filas = []
    for nombre, g in unicos:
        n_amb = rec["por_ambito"].get(g.get("ambito") or "sin ámbito", {})
        for ix, d in enumerate(g["documentos"]):
            sha, ini, fin = _clave_doc(d)
            dentro = lambda p: p is not None and (ini is None or ini <= p) and (fin is None or p < fin)   # noqa: E731
            propios = [(e["id"], (e.get("evidencia") or {}).get("inicio"), (e.get("evidencia") or {}).get("fin"))
                       for e in d["eventos"]]
            for fnombre, fg in fuente:
                ents = {e["id"]: e for x in fg["documentos"] for e in x["entidades"]}
                for fd in fg["documentos"]:
                    if fd["sha256"] != sha:
                        continue
                    pos, desc = {}, {}
                    for k, e in enumerate(fd["eventos"]):
                        ev = e.get("evidencia") or {}
                        pos[e["id"]], desc[e["id"]] = ev.get("inicio"), e["descripcion"]
                        if e.get("peso", "obligatorio") != "obligatorio" or not dentro(ev.get("inicio")):
                            continue
                        solape = [i for i, a, b in propios if a is not None and b is not None and ev.get("fin") is not None
                                  and a < ev["fin"] and ev["inicio"] < b]
                        filas.append({"id": f"cand:{g['vault_id']}#d{ix}:{fg['vault_id']}:v{k}", "banda": 1,
                                      "peso": round(1 / max(1, n_amb.get("eventos", 0)), 4), "categoria": "evento",
                                      "boveda": g["vault_id"], "ambito": g.get("ambito"), "documento": d["documento"],
                                      "fragmento": f"{ini}-{fin}", "segundos": SEGUNDOS["evento"],
                                      "propuesta": f"AÑADIR evento: {e['descripcion']}; participantes: "
                                                   f"{', '.join(_nombre(ents, p) for p in e.get('participantes') or [])}; "
                                                   f"lugar: {_nombre(ents, e['lugar']) if e.get('lugar') else '—'}; "
                                                   f"tiempo: {e.get('tiempo') or '—'}",
                                      "cita": _cita(e), "nota_previa": f"solapa con {solape}" if solape else ""})
                    for k, c in enumerate(fd["cronologia"]):
                        if c.get("peso", "obligatorio") != "obligatorio" or not (dentro(pos.get(c["antes"])) and dentro(pos.get(c["despues"]))):
                            continue
                        filas.append({"id": f"cand:{g['vault_id']}#d{ix}:{fg['vault_id']}:c{k}", "banda": 1,
                                      "peso": round(1 / max(1, n_amb.get("cronologia", 0)), 4), "categoria": "cronologia",
                                      "boveda": g["vault_id"], "ambito": g.get("ambito"), "documento": d["documento"],
                                      "fragmento": f"{ini}-{fin}", "segundos": SEGUNDOS["cronologia"],
                                      "propuesta": f"AÑADIR: «{desc[c['antes']]}» ocurre ANTES que «{desc[c['despues']]}»",
                                      "cita": c.get("base") or "", "nota_previa": ""})
    return ordenar(filas)


def escribir_candidatos(salida: Path, destino, fuente, textos: dict[tuple, str], minimo: int = MINIMO_H1) -> dict:
    _fuera_del_repo(salida)
    filas = candidatos(destino, fuente, minimo)
    salida.mkdir(parents=True, exist_ok=True)
    with open(salida / "hoja.csv", "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNAS, extrasaction="ignore")
        w.writeheader()
        for f in filas:
            w.writerow({**f, "banda": BANDAS[f["banda"]], "decision": "", "correccion": "", "nota": f["nota_previa"]})
    L = [f"# Hoja de candidatos para AÑADIR al gold (versión {VERSION})", "",
         "Hechos que anotó OTRO gold dentro de estos fragmentos y que el gold actual no recoge o recoge de otra forma. "
         "**A** añadir · **C** añadir corregido (escriba cómo) · **R** no añadir. Nada se incorpora sin su decisión. "
         "La columna `nota` avisa si solapa con un evento que ya está en el gold.", "",
         f"{len(filas)} casos; unos {round(sum(f['segundos'] for f in filas) / 60)} minutos.", ""]
    por_frag: dict[tuple, list[dict]] = defaultdict(list)
    for f in filas:
        por_frag[(f["boveda"], f["documento"], f["fragmento"])].append(f)
    for (bov, doc, frag), fs in sorted(por_frag.items()):
        texto = textos.get((bov, doc, frag)) or textos.get((doc, frag)) or "(texto del fragmento no disponible)"
        L += [f"## {bov} · {doc} · caracteres {frag}", "", "> " + texto.replace("\n", "\n> "), ""]
        L += [f"- **{f['orden']}** `{f['id']}`: {f['propuesta']}" + (f" — cita: «{f['cita']}»" if f["cita"] else "")
              + (f" — ({f['nota_previa']})" if f["nota_previa"] else "") for f in sorted(fs, key=lambda f: f["orden"])]
        L.append("")
    (salida / "HOJA_CANDIDATOS.md").write_text("\n".join(L), encoding="utf-8")
    resumen = {"version": VERSION, "casos": len(filas),
               "por_categoria_y_ambito": {f"{a}/{c}": sum(1 for f in filas if f["ambito"] == a and f["categoria"] == c)
                                          for a in sorted({f["ambito"] for f in filas}) for c in ("evento", "cronologia")},
               "minutos": round(sum(f["segundos"] for f in filas) / 60)}
    (salida / "resumen.json").write_text(json.dumps(resumen, ensure_ascii=False, indent=1), encoding="utf-8")
    return resumen


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="s9k_evaluacion.hoja_revision")
    ap.add_argument("--gold-dir", type=Path, required=True, help="directorio con *.gold.json (no se recorre en profundidad)")
    ap.add_argument("--fragmentos", type=Path, nargs="*", default=[], help="SourceChunk (json o jsonl) con el texto")
    ap.add_argument("--minimo", type=int, default=MINIMO_H1)
    ap.add_argument("--candidatos-de", type=Path, default=None,
                    help="otro directorio de gold: hoja de eventos y cronología candidatos (no modifica ningún gold)")
    ap.add_argument("--salida", type=Path, required=True)
    a = ap.parse_args(argv)
    if "reservado" in str(a.gold_dir.resolve()):
        raise SystemExit("el material reservado no se usa con esta herramienta")
    golds = []
    for r in sorted(a.gold_dir.glob("*.gold.json")):
        g = json.loads(r.read_text(encoding="utf-8"))
        err = validar_esquema(g)
        if err:
            raise SystemExit(f"gold inválido ({r.name}): {err[:3]}")
        golds.append((r.name, g))
    textos: dict[tuple, str] = {}
    for r in a.fragmentos:
        bruto = r.read_text(encoding="utf-8")
        datos = [json.loads(x) for x in bruto.splitlines() if x.strip()] if r.suffix == ".jsonl" else json.loads(bruto)
        for c in datos if isinstance(datos, list) else [datos]:
            doc = c["source_ref"]["vault_path"]
            textos[(c["vault_id"], doc, f"{c['char_start']}-{c['char_end']}")] = c["text"]
            textos.setdefault((doc, f"{c['char_start']}-{c['char_end']}"), c["text"])
    if a.candidatos_de is not None:
        if "reservado" in str(a.candidatos_de.resolve()):
            raise SystemExit("el material reservado no se usa con esta herramienta")
        fuente = [(r.name, json.loads(r.read_text(encoding="utf-8"))) for r in sorted(a.candidatos_de.glob("*.gold.json"))]
        r = escribir_candidatos(a.salida, golds, fuente, textos, a.minimo)
        print(f"candidatos: {a.salida / 'hoja.csv'} ({r['casos']} casos; unos {r['minutos']} min)")
        return 0
    r = escribir(a.salida, golds, textos, a.minimo)
    print(f"hoja: {a.salida / 'hoja.csv'} ({r['casos']} casos; minutos por banda {r['minutos_acumulados_por_banda']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
