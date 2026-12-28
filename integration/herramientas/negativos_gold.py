"""Comprueba la salida del motor contra los NEGATIVOS del gold (lo que un motor no debe producir).

El comparador independiente (`evaluation/`) solo marca un negativo cuando una afirmación factual coincide
exactamente con el triple `salida_erronea`. Aquí se comprueban, sobre su misma alineación de menciones y
entidades, cuatro formas de negativo:

- **triple** `[sujeto, predicado, objeto]`: *violado* si una afirmación afirmativa y factual (ni atribuida
  ni hipotética) une el sujeto con el objeto alineados (o el sujeto con ese valor) con ese predicado;
  *sospechoso* si los une como hecho con otro predicado (el triple fija el par prohibido; el nombre exacto
  del predicado lo elige el motor).
- **`fusion:a,b`**: *violado* si una entidad predicha tiene menciones de las dos entidades del gold.
- **`particion:a`**: *violado* si las menciones de esa entidad del gold acaban en dos o más entidades.
- **libre** (texto): con evidencia en el gold, *revisar* cada afirmación factual afirmativa cuya evidencia
  solapa ese tramo; sin evidencia, *manual*.

Etapas: E1 (todo lo extraído) a E4 (publicable), como el comparador. Diagnóstico de desarrollo: con
pocos casos no es un criterio de aceptación.

    PYTHONPATH=contracts:evaluation:integration python integration/herramientas/negativos_gold.py \\
        --gold <g>.gold.json ... --lote <lote>.json ... [--chunks <chunks>.json|.jsonl ...] \\
        [--asignar vault_lote=vault_gold] [--etapa E2] [--salida informe.json]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

from s9k_contrato.conocimiento import KnowledgeBatch
from s9k_contrato.fuente import SourceChunk
from s9k_contrato.validacion import cargar_lote
from s9k_evaluacion.comparador import _Boveda, _factual, _Prediccion
from s9k_evaluacion.gold import indexar
from s9k_evaluacion.juez import JuezNulo, RegistroJuez
from s9k_evaluacion.normalizacion import norm, solapan


def _forma(salida: Any) -> tuple[str, Any]:
    if isinstance(salida, list) and len(salida) == 3 and all(isinstance(x, str) for x in salida):
        return "triple", salida
    if isinstance(salida, str) and salida.startswith("fusion:"):
        return "fusion", salida.removeprefix("fusion:").split(",")
    if isinstance(salida, str) and salida.startswith("particion:"):
        return "particion", salida.removeprefix("particion:")
    return "libre", salida


def _entidades_de_gold(bov: _Boveda) -> dict[str, set[str]]:
    """Entidad predicha -> ids del gold a los que apuntan sus menciones o su alineación."""
    out: dict[str, set[str]] = defaultdict(set)
    for eid, e in bov.p.entidades.items():
        if e.is_event:
            continue
        for m in e.mention_ids:
            if m in bov.mencion_gold:
                out[eid].add(bov.mencion_gold[m][3])
        if bov.entidad_gold.get(eid):
            out[eid].add(bov.entidad_gold[eid])
    return out


def comprobar(gold: dict, lotes: list[KnowledgeBatch], chunks: Iterable[SourceChunk] = (),
              etapa: str = "E2") -> list[dict]:
    g = indexar(gold)
    p = _Prediccion(lotes, {c.chunk_id: c for c in chunks})
    bov = _Boveda(g, p, RegistroJuez(JuezNulo()), 15)
    por_ent = _entidades_de_gold(bov)
    claims = [c for c in p.claims.values()
              if p.en_etapa(etapa, c.claim_id, c.decision, c.evidence_ids) and c.claim_id not in p.claims_participacion]
    factuales = [c for c in claims if c.polarity.value == "afirmativa" and _factual(c)]
    out = []
    for d in gold["documentos"]:
        sha = d["sha256"]
        for n in d["negativos"]:
            forma, x = _forma(n.get("salida_erronea"))
            fila: dict[str, Any] = {"documento": d["documento"], "pasaje": d.get("pasaje"), "tipo": n.get("tipo"),
                                    "descripcion": n["descripcion"], "forma": forma, "salida_erronea": n.get("salida_erronea")}
            if forma == "triple":
                s, pred, o = x
                hits, otros = [], []
                for c in factuales:
                    cs = bov.entidad_gold.get(c.subject_id)
                    co = bov.entidad_gold.get(c.object_entity_id) if c.object_entity_id else None
                    val = c.object_value.original_text if c.object_value is not None else None
                    nombres = {norm(c.predicate.label_es), norm(c.predicate.code)}
                    par = (cs == s and (co == o or (val is not None and norm(val) == norm(o)))) or \
                          (c.object_entity_id and cs == o and co == s)
                    if not par:
                        continue
                    (hits if norm(pred) in nombres else otros).append(
                        {"afirmacion": c.claim_id, "predicado": c.predicate.label_es})
                fila["estado"] = "violado" if hits else ("sospechoso" if otros else "no_violado")
                fila["afirmaciones"] = hits + otros
            elif forma == "fusion":
                a, b = x
                malas = [eid for eid, gs in por_ent.items() if a in gs and b in gs]
                fila["estado"] = "violado" if malas else "no_violado"
                fila["entidades"] = malas
            elif forma == "particion":
                partes = sorted(eid for eid, gs in por_ent.items() if x in gs)
                fila["estado"] = "violado" if len(partes) > 1 else ("sin_datos" if not partes else "no_violado")
                fila["entidades"] = partes
            else:
                ev = n.get("evidencia") or {}
                if ev.get("inicio") is None:
                    fila["estado"] = "manual"
                else:
                    cerca = [c.claim_id for c in factuales
                             if any(t[0] == sha and t[1] is not None and solapan((t[1], t[2]), (ev["inicio"], ev["fin"])) > 0
                                    for t in p.tramos_evidencia(c.evidence_ids))]
                    fila["estado"] = "revisar" if cerca else "no_violado"
                    fila["afirmaciones"] = cerca
            out.append(fila)
    return out


def _chunks(rutas: list[str]) -> list[SourceChunk]:
    out = []
    for r in rutas:
        t = Path(r).read_text(encoding="utf-8")
        filas = [json.loads(x) for x in t.splitlines() if x.strip()] if r.endswith(".jsonl") else json.loads(t)
        out += [SourceChunk.model_validate(x) for x in (filas if isinstance(filas, list) else [filas])]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--gold", nargs="+", required=True)
    ap.add_argument("--lote", nargs="*", default=[])
    ap.add_argument("--chunks", nargs="*", default=[])
    ap.add_argument("--asignar", nargs="*", default=[])
    ap.add_argument("--etapa", default="E2", choices=["E1", "E2", "E3", "E4"])
    ap.add_argument("--salida")
    a = ap.parse_args(argv)
    asign = dict(x.split("=", 1) for x in a.asignar)
    lotes = [cargar_lote(json.loads(Path(r).read_text(encoding="utf-8"))) for r in a.lote]
    chunks = _chunks(a.chunks)
    informe: dict[str, Any] = {"etapa": a.etapa, "bovedas": {}, "resumen": defaultdict(int)}
    for r in a.gold:
        gold = json.loads(Path(r).read_text(encoding="utf-8"))
        mios = [b for b in lotes if asign.get(b.vault_id, b.vault_id) == gold["vault_id"]]
        filas = comprobar(gold, mios, chunks, a.etapa) if mios else []
        informe["bovedas"][gold["vault_id"]] = {"lotes": len(mios), "negativos": filas}
        for f in filas:
            informe["resumen"][f["estado"]] += 1
        if not mios:
            informe["resumen"]["boveda_sin_prediccion"] += 1
    texto = json.dumps(informe, ensure_ascii=False, indent=1)
    if a.salida:
        Path(a.salida).write_text(texto, encoding="utf-8")
    else:
        sys.stdout.write(texto + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
