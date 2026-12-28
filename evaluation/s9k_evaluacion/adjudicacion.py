"""Resolución automática de discrepancias entre anotadores y paquete de revisión humana mínimo.

Entrada: la primera anotación (ya verificada y con las correcciones objetivas),
recortada a la ventana de muestra, la segunda anotación independiente y la
medida de `acuerdo.medir`. Cada discrepancia se clasifica así:

- ``contradiccion``: los dos anotadores afirman cosas incompatibles sobre el
  mismo hecho (polaridad, modalidad, dirección, valor de un mismo atributo,
  orden temporal invertido, identidad de menciones, tipo incompatible) o uno
  publica lo que el otro marca como negativo. **No se resuelve sola: va a la
  persona.**
- ``equivalente_por_evidencia``: mismo sujeto, objeto, dirección, polaridad y
  modalidad sobre una evidencia que se solapa, con otra redacción del
  predicado. La redacción del anotador 2 se añade a los equivalentes (queda registrado).
- ``valor_no_literal_de_a2``: mismo atributo con un valor que en el anotador 1
  es literal de la cita y en el 2 no (traducción o paráfrasis). La guía exige el
  literal: se mantiene el del anotador 1.
- ``solo_anotador_2``: un hecho anclado que la primera anotación omitió, sin
  contradicción. Se incorpora como ``menor``: cuenta como acierto si el motor lo
  da y no como fallo si no lo da. Así la omisión del gold no castiga la
  precisión del motor ni infla el recobrado exigido.
- ``solo_anotador_1``: un hecho que el segundo anotador no vio, sin
  contradicción. Se mantiene como estaba.

Nada de esto es revisión humana. Lo resuelto automáticamente entra en la
muestra aleatoria que revisa la persona (PLAN_DE_PRUEBAS §4.2), junto con las
coincidencias.
"""
from __future__ import annotations

import copy
import random
from dataclasses import dataclass, field

from s9k_contrato.ids import derive_id

from .normalizacion import INVERSA, contiene_secuencia, norm, numero, solapan

PREFIJO_A2 = "a2-"
CLASES = ("contradiccion", "valor_no_literal_de_a2", "equivalente_por_evidencia", "solo_anotador_2", "solo_anotador_1")


@dataclass
class Caso:
    clase: str
    categoria: str
    vault_id: str
    descripcion: str
    pregunta: str = ""
    opciones: tuple[str, ...] = ()
    citas: list[tuple[int, int]] = field(default_factory=list)   # tramos del texto de referencia
    datos: dict = field(default_factory=dict)

    def informe(self) -> dict:
        return {"clase": self.clase, "categoria": self.categoria, "vault_id": self.vault_id,
                "descripcion": self.descripcion, "pregunta": self.pregunta, "opciones": list(self.opciones),
                "citas": [list(c) for c in self.citas], "datos": self.datos}


def _indice_a2(g2: dict) -> dict:
    v = g2["vault_id"]
    idx: dict[str, dict] = {"rel": {}, "atr": {}, "ent": {}, "ev": {}}
    for di, d in enumerate(g2["documentos"]):
        for ri, r in enumerate(d["relaciones"]):
            idx["rel"][derive_id("clm", v, f"{di}:r{ri}")] = r
        for ai, a in enumerate(d["atributos"]):
            idx["atr"][derive_id("clm", v, f"{di}:a{ai}")] = a
        for e in d["entidades"]:
            idx["ent"][derive_id("ent", v, e["id"])] = e
        for e in d["eventos"]:
            idx["ev"][derive_id("ent", v, "evento:" + e["id"])] = e
    return idx


def _tramo(x: dict | None) -> tuple[int, int] | None:
    ev = (x or {}).get("evidencia") or {}
    return None if ev.get("inicio") is None else (ev["inicio"], ev["fin"])


def _t(*xs) -> list[tuple[int, int]]:
    return [t for t in xs if t]


def _mismo_valor(a, b) -> bool:
    na, nb = numero(a), numero(b)
    if na is not None and nb is not None:
        return abs(na - nb) < 1e-9
    return norm(str(a)) == norm(str(b)) or contiene_secuencia(str(a), str(b)) or contiene_secuencia(str(b), str(a))


def _todos_pares(g: dict) -> set[tuple[str, str]]:
    from .comparador import _clausura
    return _clausura({(c["antes"], c["despues"]) for d in g["documentos"] for c in d["cronologia"]})


def clasificar(g1w: dict, g2: dict, medida: dict) -> tuple[list[Caso], dict]:
    """Discrepancias clasificadas y alineación A2 -> A1 (ids de entidad y de evento)."""
    v = g1w["vault_id"]
    idx = _indice_a2(g2)
    ent_map = {idx["ent"][k]["id"]: g for k, g in medida["alineacion_entidades"].items()
               if k in idx["ent"] and g is not None}
    ev_map = {idx["ev"][k]["id"]: g for k, g in medida["alineacion_eventos"].items()
              if k in idx["ev"] and g is not None}
    rel1 = [r for d in g1w["documentos"] for r in d["relaciones"]
            if r.get("objeto") is not None and r.get("valor") is None]
    atr1 = [a for d in g1w["documentos"] for a in d["atributos"]] + [
        {"sujeto": r["sujeto"], "atributo": r["predicado"], "valor": r.get("valor"), "evidencia": r.get("evidencia")}
        for d in g1w["documentos"] for r in d["relaciones"] if r.get("objeto") is None or r.get("valor") is not None]
    ent1 = {e["id"]: e for d in g1w["documentos"] for e in d["entidades"]}
    ev1 = {e["id"]: e for d in g1w["documentos"] for e in d["eventos"]}
    ev1.update({"a2:" + e["id"]: e for d in g2["documentos"] for e in d["eventos"]})
    casos: list[Caso] = []
    tipos: dict[tuple[str, str], list[dict]] = {}
    cat = medida["categorias"]

    # ---- identidad y tipo (marcas del comparador)
    for m in medida["marcas"]:
        if m["tipo"] not in ("fusion_incorrecta", "identidad_incorrecta", "homonimo_ambiguo", "tipo_incompatible"):
            continue
        e2 = idx["ent"].get(m.get("entidad"), {})
        golds = m.get("gold") or m.get("por_menciones") or []
        golds = golds if isinstance(golds, list) else [golds]
        tramos = [(x["inicio"], x["fin"]) for x in (e2.get("menciones") or [])[:2]]
        for gid in golds[:2]:
            tramos += [(x["inicio"], x["fin"]) for x in ((ent1.get(gid) or {}).get("menciones") or [])[:1]]
        if m["tipo"] == "tipo_incompatible":
            # Se agrupan por par de tipos: una sola decisión de compatibilidad para todas sus entidades.
            tipos.setdefault((str(m.get("tipo_gold")), str(m.get("tipo_predicho"))), []).append(
                {"nombre": e2.get("nombre"), "tramos": tramos[:1], "a1": golds})
            continue
        else:
            desc = (f"Identidad: el anotador 2 agrupa en «{e2.get('nombre')}» menciones que el anotador 1 asigna a: "
                    + ", ".join(f"«{(ent1.get(g) or {}).get('nombre', g)}»" for g in golds))
            preg, ops = "¿Son la misma entidad?", ("sí, una sola entidad", "no, son entidades distintas")
        casos.append(Caso("contradiccion", "entidades", v, desc, preg, ops, tramos,
                          {"marca": m["tipo"], "a2": e2.get("id"), "a1": golds}))

    for (t1, t2), ents in sorted(tipos.items()):
        nombres = ", ".join(f"«{x['nombre']}»" for x in ents)
        casos.append(Caso("contradiccion", "entidades", v,
                          f"Tipo: el anotador 1 usa {t1!r} y el anotador 2 {t2!r} para {len(ents)} entidad(es): {nombres}",
                          f"¿Se aceptan {t1!r} y {t2!r} como tipos compatibles para estas entidades?",
                          (f"sí, compatibles", f"no: vale {t1!r}", f"no: vale {t2!r}"),
                          [t for x in ents[:3] for t in x["tramos"]], {"marca": "tipo_incompatible", "pares": [t1, t2],
                                                                       "entidades": [x["a1"] for x in ents]}))

    # ---- relaciones
    for err in cat["relaciones"].get("errores", []):
        if err["error"] == "relacion_sin_pareja" and err["id"] in idx["rel"]:
            r2 = idx["rel"][err["id"]]
            marcas = set(err.get("marcas") or [])
            s1, o1 = ent_map.get(r2["sujeto"]), ent_map.get(r2.get("objeto"))
            t2 = _tramo(r2)
            if marcas & {"polaridad_incorrecta", "modalidad_incorrecta", "relacion_invertida", "negativo_violado"}:
                otros = [r for r in rel1 if {r["sujeto"], r["objeto"]} == {s1, o1}]
                desc = (f"A2: {r2['sujeto']} —{r2['predicado']}→ {r2['objeto']} ({r2.get('polaridad')}, "
                        f"{r2.get('modalidad')}). A1: " + ("; ".join(
                            f"{r['sujeto']} —{r['predicado']}→ {r['objeto']} ({r.get('polaridad')}, {r.get('modalidad')})"
                            for r in otros[:3]) or "lo marca como negativo"))
                casos.append(Caso("contradiccion", "relaciones", v, desc, "¿Qué lectura sustenta la cita?",
                                  ("la del anotador 1", "la del anotador 2", "ninguna"),
                                  _t(t2, *[_tramo(r) for r in otros[:2]]), {"marcas": sorted(marcas), "a2": r2}))
                continue
            mismos = [r for r in rel1 if (r["sujeto"], r["objeto"]) == (s1, o1)
                      and r.get("polaridad") == r2.get("polaridad")
                      and (r.get("modalidad") == "afirmada") == (r2.get("modalidad") == "afirmada")
                      and t2 and _tramo(r) and solapan(t2, _tramo(r)) > 0]
            if mismos:
                casos.append(Caso("equivalente_por_evidencia", "relaciones", v,
                                  f"«{r2['predicado']}» como equivalente de «{mismos[0]['predicado']}» "
                                  f"({mismos[0]['sujeto']} → {mismos[0]['objeto']})",
                                  "¿Es otra redacción del mismo hecho?", ("sí", "no"), _t(t2),
                                  {"a1": mismos[0], "a2": r2}))
            else:
                casos.append(Caso("solo_anotador_2", "relaciones", v,
                                  f"{r2['sujeto']} —{r2['predicado']}→ {r2['objeto']} ({r2.get('polaridad')}, {r2.get('modalidad')})",
                                  "¿La cita sustenta este hecho?", ("sí", "no"), _t(t2), {"a2": r2}))
        elif err["error"] == "relacion_faltante":
            r1 = next((r for r in rel1 if f"R|{r['sujeto']}|{norm(r['predicado'])}|{r['objeto']}|{r.get('polaridad')}"
                       == err["gold"]), None)
            if r1:
                casos.append(Caso("solo_anotador_1", "relaciones", v,
                                  f"{r1['sujeto']} —{r1['predicado']}→ {r1['objeto']} ({r1.get('polaridad')}, {r1.get('modalidad')})",
                                  "¿La cita sustenta este hecho?", ("sí", "no"), _t(_tramo(r1)), {"a1": r1}))

    # ---- atributos (las relaciones con valor también llegan aquí)
    for err in cat["atributos"].get("errores", []):
        if err["error"] == "atributo_sin_pareja":
            if err["id"] in idx["atr"]:
                a2 = idx["atr"][err["id"]]
            elif err["id"] in idx["rel"]:
                r2 = idx["rel"][err["id"]]
                a2 = {"sujeto": r2["sujeto"], "atributo": r2["predicado"], "valor": r2.get("valor"),
                      "unidad": r2.get("unidad"), "peso": r2["peso"], "evidencia": r2.get("evidencia"), "pendientes": []}
            else:
                continue
            s1 = ent_map.get(a2["sujeto"])
            choque = [a for a in atr1 if a["sujeto"] == s1 and (
                norm(a["atributo"]) == norm(a2["atributo"]) or contiene_secuencia(a["atributo"], a2["atributo"])
                or contiene_secuencia(a2["atributo"], a["atributo"]))]
            literal = lambda a: norm(str(a["valor"])) in norm(((a.get("evidencia") or {}).get("cita")) or "")
            if choque and all(not _mismo_valor(a["valor"], a2["valor"]) for a in choque) \
                    and any(literal(a) for a in choque) and not literal(a2):
                # La guía exige el valor literal del texto: el del anotador 1 lo es y el del 2 no (traducción o
                # paráfrasis). Se resuelve por regla objetiva; no hay contradicción sobre el hecho.
                casos.append(Caso("valor_no_literal_de_a2", "atributos", v,
                                  f"{s1}.{a2['atributo']}: se mantiene el literal {choque[0]['valor']!r} frente a {a2['valor']!r}",
                                  "¿Es el mismo valor dicho de otra forma?", ("sí", "no"),
                                  _t(_tramo(a2), _tramo(choque[0])), {"a1": choque[0], "a2": a2}))
            elif choque and all(not _mismo_valor(a["valor"], a2["valor"]) for a in choque):
                casos.append(Caso("contradiccion", "atributos", v,
                                  f"{s1}.{a2['atributo']}: A1 = {choque[0]['valor']!r}, A2 = {a2['valor']!r}",
                                  "¿Qué valor da el texto?", (str(choque[0]["valor"]), str(a2["valor"]), "ambos"),
                                  _t(_tramo(a2), _tramo(choque[0])), {"a1": choque[0], "a2": a2}))
            else:
                casos.append(Caso("solo_anotador_2", "atributos", v, f"{a2['sujeto']}.{a2['atributo']} = {a2['valor']!r}",
                                  "¿La cita sustenta este atributo?", ("sí", "no"), _t(_tramo(a2)), {"a2": a2}))
        elif err["error"] == "atributo_faltante":
            _, s, nombre, _valor = (err["gold"].split("|") + ["", "", "", ""])[:4]
            a1 = next((a for a in atr1 if a["sujeto"] == s and norm(a["atributo"]) == nombre), None)
            casos.append(Caso("solo_anotador_1", "atributos", v,
                              f"{s}.{a1['atributo'] if a1 else nombre} = {a1['valor'] if a1 else _valor!r}",
                              "¿La cita sustenta este atributo?", ("sí", "no"), _t(_tramo(a1)), {"a1": err["gold"]}))

    # ---- entidades y eventos unilaterales
    for err in cat["entidades"].get("errores", []):
        if err["error"] == "entidad_sin_pareja" and err["id"] in idx["ent"]:
            e2 = idx["ent"][err["id"]]
            casos.append(Caso("solo_anotador_2", "entidades", v, f"{e2['nombre']} ({e2.get('tipo')})",
                              "¿Es una entidad que el texto nombra?", ("sí", "no"),
                              [(m["inicio"], m["fin"]) for m in (e2.get("menciones") or [])[:1]], {"a2": e2}))
        elif err["error"] == "entidad_faltante":
            e1 = ent1.get(err["gold"], {})
            casos.append(Caso("solo_anotador_1", "entidades", v, f"{e1.get('nombre')} ({e1.get('tipo')})",
                              "¿Es una entidad que el texto nombra?", ("sí", "no"),
                              [(m["inicio"], m["fin"]) for m in (e1.get("menciones") or [])[:1]], {"a1": err["gold"]}))
    for err in cat["eventos"].get("errores", []):
        if err["error"] == "evento_sin_pareja" and err["id"] in idx["ev"]:
            e2 = idx["ev"][err["id"]]
            casos.append(Caso("solo_anotador_2", "eventos", v, e2["descripcion"], "¿El texto narra este evento?",
                              ("sí", "no"), _t(_tramo(e2)), {"a2": e2}))
        elif err["error"] == "evento_faltante":
            e1 = ev1.get(err["gold"], {})
            casos.append(Caso("solo_anotador_1", "eventos", v, e1.get("descripcion", err["gold"]),
                              "¿El texto narra este evento?", ("sí", "no"), _t(_tramo(e1)), {"a1": err["gold"]}))

    # ---- cronología
    cr = cat["cronologia"]
    cierre1 = _todos_pares(g1w)
    for p in cr.get("solo_en_2", []):
        a, b = p.split(" < ")
        clase = "contradiccion" if (b, a) in cierre1 else "solo_anotador_2"
        casos.append(Caso(clase, "cronologia", v, f"«{(ev1.get(a) or {}).get('descripcion', a)}» antes que "
                          f"«{(ev1.get(b) or {}).get('descripcion', b)}» (anotador 2)",
                          "¿El texto deja claro este orden?", ("sí", "no", "es al revés"),
                          _t(_tramo(ev1.get(a)), _tramo(ev1.get(b))), {"par": [a, b]}))
    for p in cr.get("solo_en_1", []):
        a, b = p.split(" < ")
        casos.append(Caso("solo_anotador_1", "cronologia", v, f"«{(ev1.get(a) or {}).get('descripcion', a)}» antes que "
                          f"«{(ev1.get(b) or {}).get('descripcion', b)}» (anotador 1)",
                          "¿El texto deja claro este orden?", ("sí", "no", "es al revés"),
                          _t(_tramo(ev1.get(a)), _tramo(ev1.get(b))), {"par": [a, b]}))
    return casos, {"entidades": ent_map, "eventos": ev_map}


def aplicar(g1: dict, casos: list[Caso], alineacion: dict) -> tuple[dict, list[dict]]:
    """Gold candidato: equivalentes añadidos y hechos de A2 sin contradicción como `menor`.

    Las contradicciones NO se tocan (quedan para la persona). Devuelve (gold, registro)."""
    g = copy.deepcopy(g1)
    reg: list[dict] = []
    ent_map = dict(alineacion["entidades"])
    ev_map = dict(alineacion["eventos"])
    existentes = {e["id"] for d in g["documentos"] for e in d["entidades"]}

    def destino(pos: int | None) -> dict:
        for d in g["documentos"]:
            f = d["fragmento"]
            if pos is not None and (f.get("inicio") or 0) <= pos < (f.get("fin") or 10 ** 12):
                return d
        return g["documentos"][0]

    def eid(i2: str | None) -> str | None:
        return None if i2 is None else ent_map.get(i2, PREFIJO_A2 + i2)

    def marcar(x: dict) -> dict:
        x["peso"] = "menor"
        x["pendientes"] = sorted(set(x.get("pendientes") or []) | {"solo_anotador_2"})
        return x

    for c in casos:
        if c.clase == "solo_anotador_2" and c.categoria == "entidades":
            e = marcar(copy.deepcopy(c.datos["a2"]))
            e["id"] = PREFIJO_A2 + e["id"]
            e["homonimos_distintos"] = []
            if e["id"] not in existentes:
                destino(e["menciones"][0]["inicio"] if e.get("menciones") else None)["entidades"].append(e)
                existentes.add(e["id"]); ent_map[c.datos["a2"]["id"]] = e["id"]
                reg.append({"accion": "entidad_menor_de_a2", "id": e["id"]})
    for c in casos:
        if c.clase == "equivalente_por_evidencia":
            a1, a2 = c.datos["a1"], c.datos["a2"]
            for d in g["documentos"]:
                for r in d["relaciones"]:
                    if (r["sujeto"], r["predicado"], r["objeto"], r.get("polaridad")) != \
                            (a1["sujeto"], a1["predicado"], a1["objeto"], a1.get("polaridad")):
                        continue
                    for q in [a2["predicado"]] + [q for q in a2.get("equivalentes") or [] if not q.endswith(INVERSA)]:
                        if norm(q) not in {norm(x) for x in [r["predicado"], *r["equivalentes"]]}:
                            r["equivalentes"].append(q)
                            reg.append({"accion": "equivalente_anadido", "relacion": c.descripcion, "equivalente": q})
        elif c.clase == "solo_anotador_2" and c.categoria in ("relaciones", "atributos", "eventos"):
            x = marcar(copy.deepcopy(c.datos["a2"]))
            if c.categoria == "eventos":
                x["id"] = PREFIJO_A2 + x["id"]
                x["participantes"] = [eid(p) for p in x.get("participantes") or []]
                x["lugar"] = eid(x.get("lugar"))
                ev_map[c.datos["a2"]["id"]] = x["id"]
                referidos = x["participantes"] + ([x["lugar"]] if x["lugar"] else [])
            else:
                x["sujeto"] = eid(x["sujeto"])
                if c.categoria == "relaciones":
                    x["objeto"] = eid(x.get("objeto"))
                referidos = [x["sujeto"]] + ([x["objeto"]] if c.categoria == "relaciones" and x.get("objeto") else [])
            if all(r in existentes for r in referidos):
                t = _tramo(x)
                destino(t[0] if t else None)[c.categoria].append(x)
                reg.append({"accion": f"{c.categoria}_menor_de_a2", "hecho": c.descripcion})
            else:
                reg.append({"accion": "omitido_referencia_no_resuelta", "hecho": c.descripcion})
    ids_ev = {e["id"] for d in g["documentos"] for e in d["eventos"]}
    for c in casos:
        if c.clase == "solo_anotador_2" and c.categoria == "cronologia":
            a, b = (ev_map.get(x[3:]) if x.startswith("a2:") else x for x in c.datos["par"])
            if a in ids_ev and b in ids_ev:
                destino(None)["cronologia"].append({"antes": a, "despues": b, "base": "orden narrativo", "peso": "menor"})
                reg.append({"accion": "cronologia_menor_de_a2", "par": [a, b]})
    return g, reg


def muestra_humana(casos: list[Caso], por_estrato: int, semilla: int = 20261219) -> list[Caso]:
    """Todas las contradicciones y una muestra aleatoria del resto, estratificada por (ámbito, clase)."""
    fijos = [c for c in casos if c.clase == "contradiccion"]
    resto: dict[tuple[str, str], list[Caso]] = {}
    for c in casos:
        if c.clase != "contradiccion":
            resto.setdefault((c.datos.get("ambito", ""), c.clase), []).append(c)
    rng = random.Random(semilla)
    elegidos = []
    for k in sorted(resto):
        grupo = sorted(resto[k], key=lambda c: (c.categoria, c.descripcion))
        elegidos += rng.sample(grupo, min(por_estrato, len(grupo)))
    return fijos + elegidos
