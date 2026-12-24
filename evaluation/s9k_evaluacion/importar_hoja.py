"""Importa las decisiones humanas de una hoja de revisión (`hoja_revision.py`) a una versión NUEVA del gold.

Reglas (orden del organizador del 23-12-2026):
- La versión anterior no se toca: se escribe un directorio de gold completo nuevo, fuera del repositorio.
- Se aceptan hojas a medias. Una fila sin decisión no cuenta como revisada.
- Una decisión o corrección ilegible se SEÑALA y no se adivina: el caso queda pendiente y el gold no se valida.
- A (aceptar) → `confirmado`. R (rechazar) → el elemento se retira y se registra como `corregido`.
  C (corregir) → solo si la corrección es `campo=valor; campo=valor` con campos permitidos para la categoría y el
  gold resultante pasa el esquema; se registra como `corregido`.
- Exhaustividad: A confirma. C o R significan que faltan hechos: el fragmento deja de ser exhaustivo (no hay
  recobrado sobre él) y lo escrito queda como pendiente para anotarlo.
- Cada caso decidido queda en `procedencia.revisiones` (revisor humano, alcance `caso:<id>`). El gold solo queda
  validado (`revisado_por_humano`) si TODOS sus casos de las bandas P0-P2 (exhaustividad y hechos obligatorios)
  tienen una decisión aplicada; si no, se añade una revisión `discrepancia_pendiente` con lo que falta.
- La fila debe corresponder al gold: si la propuesta regenerada no coincide con la de la hoja, se señala.
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
from collections import defaultdict
from pathlib import Path

from .comparador import CATEGORIAS, MINIMO_H1
from .gold import revisado_por_humano, validar_esquema
from .hoja_revision import _clave_doc, _fuera_del_repo, n_por_categoria, todos_los_casos

VERSION = "1.0.0"
DECISIONES = {"a": "A", "aceptar": "A", "acepto": "A", "c": "C", "corregir": "C", "r": "R", "rechazar": "R"}
# Campos corregibles por categoría (clave de la fila → clave del gold).
CAMPOS = {
    "entidad": {"nombre", "tipo", "peso"},
    "relacion": {"predicado", "objeto", "valor", "unidad", "polaridad", "modalidad", "tiempo", "peso", "sujeto"},
    "atributo": {"predicado", "atributo", "objeto", "valor", "unidad", "polaridad", "modalidad", "tiempo", "peso", "sujeto"},
    "evento": {"descripcion", "lugar", "tiempo", "peso", "participantes"},
    "cronologia": {"antes", "despues", "peso"},
    "negativo": {"tipo", "descripcion", "salida_erronea"},
}
REFERENCIAS = {"objeto", "sujeto", "lugar", "participantes"}   # deben ser entidades declaradas
EVENTOS_REF = {"antes", "despues"}                              # deben ser eventos declarados


def _localizar(g: dict, caso: str):
    """«d0:r3» → (documento, lista, índice). Mismo esquema de ids que `hoja_revision.casos`."""
    doc, sub = caso.split(":", 1)
    d = g["documentos"][int(doc[1:])]
    if sub == "exhaustividad":
        return d, None, None
    lista = {"e": "entidades", "m": "entidades", "r": "relaciones", "a": "atributos", "v": "eventos",
             "c": "cronologia", "n": "negativos"}[sub[0]]
    return d, lista, int(sub[1:])


def _parsear(texto: str, categoria: str) -> dict | None:
    """`campo=valor; campo=valor` con campos permitidos. Cualquier otra cosa: None (ilegible)."""
    out = {}
    for parte in [p.strip() for p in texto.split(";") if p.strip()]:
        if "=" not in parte:
            return None
        k, v = (x.strip() for x in parte.split("=", 1))
        if k not in CAMPOS.get(categoria, set()) or not v:
            return None
        out[k] = None if v.lower() in ("nulo", "ninguno", "—", "-") else v
    return out or None


def _aplicar(g: dict, d: dict, elem: dict, cambios: dict) -> str | None:
    """Aplica una corrección estructurada. Devuelve el motivo si no se puede (y no cambia nada)."""
    ents = {e["id"] for x in g["documentos"] for e in x["entidades"]}
    evs = {e["id"] for e in d["eventos"]}
    nuevo = copy.deepcopy(elem)
    for k, v in cambios.items():
        if k == "participantes":
            v = [p.strip() for p in (v or "").split(",") if p.strip()]
            if any(p not in ents for p in v):
                return f"participante no declarado: {v}"
        elif k in REFERENCIAS and v is not None and v not in ents:
            return f"{k}: «{v}» no es una entidad declarada"
        elif k in EVENTOS_REF and v not in evs:
            return f"{k}: «{v}» no es un evento del fragmento"
        if k == "predicado" and "atributo" in elem:
            k = "atributo"
        nuevo[k] = v
    elem_original = copy.deepcopy(elem)
    elem.clear(); elem.update(nuevo)
    errores = validar_esquema(g)
    if errores:
        elem.clear(); elem.update(elem_original)
        return f"el gold corregido no pasa el esquema: {errores[:2]}"
    return None


def _referenciada(g: dict, eid: str) -> bool:
    for d in g["documentos"]:
        for r in d["relaciones"]:
            if eid in (r.get("sujeto"), r.get("objeto")):
                return True
        for a in d["atributos"]:
            if a.get("sujeto") == eid:
                return True
        for e in d["eventos"]:
            if eid == e.get("lugar") or eid in (e.get("participantes") or []):
                return True
    return any(eid == x.get("entidad") for x in g.get("identidades_entre_documentos") or [])


def importar(golds: list[tuple[str, dict]], filas_hoja: list[dict], revisor: str, fecha: str,
             minimo: int = MINIMO_H1) -> tuple[list[tuple[str, dict]], dict]:
    casos, _rec, duplicados = todos_los_casos(golds, minimo)
    por_id = {c["id"]: c for c in casos}
    # Un duplicado con la misma anotación recibe las decisiones de su original (mismo caso, otro índice de documento).
    traduccion: dict[str, list[str]] = defaultdict(list)
    idx = {(n, _clave_doc(d)): i for n, g in golds for i, d in enumerate(g["documentos"])}
    for dup in duplicados:
        if dup["anotacion_identica"]:
            orig = next(g for n, g in golds if n == dup["igual_a"])
            dupg = next(g for n, g in golds if n == dup["gold"])
            k = (dup["documento"] and next(_clave_doc(d) for d in dupg["documentos"] if d["documento"] == dup["documento"]
                                           and _clave_doc(d)[1:] == (dup["inicio"], dup["fin"])))
            traduccion[f"{orig['vault_id']}#d{idx[(dup['igual_a'], k)]}"].append(f"{dupg['vault_id']}#d{idx[(dup['gold'], k)]}")

    nuevos = {n: copy.deepcopy(g) for n, g in golds}
    por_vault = {g["vault_id"]: n for n, g in golds}
    senaladas, aplicadas, sin_decision = [], [], 0
    retirar: dict[str, list[tuple[int, str, int]]] = defaultdict(list)
    decididos: dict[str, set[str]] = defaultdict(set)

    for fila in filas_hoja:
        cid = (fila.get("id") or "").strip()
        bruto = (fila.get("decision") or "").strip()
        if not bruto:
            sin_decision += 1
            continue
        caso = por_id.get(cid)
        if caso is None:
            senaladas.append({"id": cid, "motivo": "el caso no existe en este gold"}); continue
        if (fila.get("propuesta") or "") != caso["propuesta"]:
            senaladas.append({"id": cid, "motivo": "la hoja no corresponde a este gold (la propuesta difiere)"}); continue
        dec = DECISIONES.get(bruto.lower())
        if dec is None:
            senaladas.append({"id": cid, "motivo": f"decisión ilegible: «{bruto}»"}); continue
        destinos = [cid] + [t + cid[cid.index(":"):] for p, ts in traduccion.items() if cid.startswith(p + ":") for t in ts]
        for dest in destinos:
            vault, local = dest.split("#", 1)
            g = nuevos[por_vault[vault]]
            d, lista, i = _localizar(g, local)
            cat = caso["categoria"]
            correccion = (fila.get("correccion") or "").strip()
            motivo, nota = None, ""
            if cat == "exhaustividad":
                if dec in ("C", "R"):
                    d["fragmento"]["exhaustivo"] = False
                    d["fragmento"]["muestreo"] = "la revisión humana indica que faltan hechos; pendiente de anotarlos"
                    d["pendientes"] = sorted(set(d.get("pendientes") or []) | {f"faltan hechos (revisión humana): {correccion or 'sin detallar'}"})
                    nota = "faltan hechos: el fragmento deja de ser exhaustivo"
            elif cat == "identidad":
                if dec != "A":
                    motivo = "una identidad corregida o rechazada la separa el Equipo B a mano (no se adivina)"
            elif dec == "R":
                elem = d[lista][i]
                if lista == "entidades" and _referenciada(g, elem["id"]):
                    motivo = "entidad rechazada pero referenciada por otros hechos: hay que decidir esos hechos"
                else:
                    retirar[por_vault[vault]].append((g["documentos"].index(d), lista, i)); nota = "rechazado: se retira"
            elif dec == "C":
                cambios = _parsear(correccion, cat)
                motivo = "corrección ilegible (formato campo=valor; campo=valor con campos permitidos)" if cambios is None \
                    else _aplicar(g, d, d[lista][i], cambios)
                nota = f"corregido: {correccion}"
            if motivo:
                senaladas.append({"id": dest, "decision": dec, "correccion": correccion, "motivo": motivo})
                g["procedencia"]["revisiones"].append({"revisor": {"tipo": "humano", "id": revisor}, "fecha": fecha,
                                                       "decision": "discrepancia_pendiente", "alcance": f"caso:{dest}",
                                                       "nota": motivo})
                continue
            g["procedencia"]["revisiones"].append({"revisor": {"tipo": "humano", "id": revisor}, "fecha": fecha,
                                                   "decision": "confirmado" if dec == "A" else "corregido",
                                                   "alcance": f"caso:{dest}", **({"nota": nota} if nota else {})})
            decididos[vault].add(local)
            aplicadas.append({"id": dest, "decision": dec})

    # Retirar al final y de atrás adelante, para no mover los índices de los demás casos.
    for nombre, quitar in retirar.items():
        g = nuevos[nombre]
        for di, lista, i in sorted(quitar, reverse=True):
            g["documentos"][di][lista].pop(i)

    estado = {}
    for nombre, g in nuevos.items():
        v = g["vault_id"]
        orig = dict(golds)[nombre]
        locales = {c["id"].split("#", 1)[1] for c in casos if c["boveda"] == v and c["banda"] <= 2}
        for p, ts in traduccion.items():
            for t in ts:
                if t.startswith(v + "#"):
                    locales |= {t.split("#", 1)[1] + c["id"][c["id"].index(":"):] for c in casos
                                if c["id"].startswith(p + ":") and c["banda"] <= 2}
        faltan = sorted(locales - decididos[v])
        cambiado = g != orig
        if cambiado:
            if faltan or any(s["id"].startswith(v + "#") for s in senaladas):
                g["procedencia"]["revisiones"].append({
                    "revisor": {"tipo": "humano", "id": revisor}, "fecha": fecha, "decision": "discrepancia_pendiente",
                    "alcance": "gold completo",
                    "nota": f"revisión humana incompleta: {len(faltan)} casos obligatorios sin decidir y "
                            f"{sum(s['id'].startswith(v + '#') for s in senaladas)} señalados"})
            g["version_gold"] = f"{orig.get('version_gold')}+revision-humana-{fecha}"
            g.setdefault("notas", []).append({"nota_es": f"Decisiones humanas importadas de la hoja de revisión "
                                              f"(importar_hoja {VERSION}); versión anterior: {orig.get('version_gold')}."})
            errores = validar_esquema(g)
            if errores:
                raise ValueError(f"{nombre}: el gold importado no pasa el esquema: {errores[:3]}")
        estado[v] = {"version_gold": g.get("version_gold"), "cambiado": cambiado,
                     "casos_obligatorios": len(locales), "decididos": len(locales & decididos[v]), "faltan": len(faltan),
                     "referencia_validada": revisado_por_humano(g), "ambito": g.get("ambito"),
                     "n": n_por_categoria(g)}
    validadas = defaultdict(lambda: dict.fromkeys(CATEGORIAS, 0))
    for v, e in estado.items():
        if e["referencia_validada"]:
            for c in CATEGORIAS:
                validadas[e["ambito"]][c] += e["n"][c]
    informe = {"importador": VERSION, "filas": len(filas_hoja), "sin_decision": sin_decision,
               "aplicadas": len(aplicadas), "senaladas": senaladas, "por_gold": estado,
               "cifras_con_referencia_validada": {a: dict(v) for a, v in validadas.items()},
               "nota": "una bóveda que repite fragmentos de otra (variante «por obra») no suma en los totales del informe"}
    return [(n, nuevos[n]) for n, _ in golds], informe


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="s9k_evaluacion.importar_hoja")
    ap.add_argument("--gold-dir", type=Path, required=True)
    ap.add_argument("--hoja", type=Path, required=True, help="hoja.csv rellenada (decision, correccion, nota)")
    ap.add_argument("--revisor", required=True, help="identificador de la PERSONA que decidió")
    ap.add_argument("--fecha", required=True)
    ap.add_argument("--minimo", type=int, default=MINIMO_H1)
    ap.add_argument("--salida", type=Path, required=True, help="directorio NUEVO para el gold resultante")
    a = ap.parse_args(argv)
    _fuera_del_repo(a.salida)
    if a.salida.resolve() == a.gold_dir.resolve() or (a.salida.exists() and any(a.salida.iterdir())):
        raise SystemExit("la salida debe ser un directorio nuevo: la versión anterior del gold no se toca")
    if "reservado" in str(a.gold_dir.resolve()):
        raise SystemExit("el material reservado no se usa con esta herramienta")
    golds = [(r.name, json.loads(r.read_text(encoding="utf-8"))) for r in sorted(a.gold_dir.glob("*.gold.json"))]
    with open(a.hoja, encoding="utf-8", newline="") as fh:
        filas = list(csv.DictReader(fh))
    nuevos, informe = importar(golds, filas, a.revisor, a.fecha, a.minimo)
    a.salida.mkdir(parents=True)
    for nombre, g in nuevos:
        (a.salida / nombre).write_text(json.dumps(g, ensure_ascii=False, indent=1), encoding="utf-8")
    (a.salida / "importacion.json").write_text(json.dumps(informe, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"importadas {informe['aplicadas']}, señaladas {len(informe['senaladas'])}, sin decisión {informe['sin_decision']}; "
          f"golds validados: {sorted(v for v, e in informe['por_gold'].items() if e['referencia_validada'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
