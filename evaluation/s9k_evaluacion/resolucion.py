"""Resolución automática de las discrepancias entre anotadores (Equipo B, orden del 20-12-2026 §8).

Separa los **errores objetivos**, que una regla resuelve con el texto, la cita, la posición
o la coherencia, de las **discrepancias interpretativas**. Ninguna decisión de este módulo es
revisión humana, y cada una queda registrada con su regla (`RESOLUCION_AUTOMATICA.md`).

Las discrepancias interpretativas no se deciden a favor de ningún anotador. El hecho de la
primera anotación queda **no adjudicado** (`peso: "menor"` y `pendientes: ["no_adjudicado"]`),
es decir, fuera del cómputo de recobrado, con su motivo, hasta que una persona lo adjudique si
se quiere recuperar. El gold se puede congelar sin esperar a esa revisión. Una persona solo es
imprescindible si, sin decidir el caso, una categoría queda por debajo del mínimo de muestra.

Reglas:

- **R1, valor equivalente.** El mismo número con o sin unidad, también con el número en letra
  («ocho leguas» = 8). No es una contradicción y se mantiene el literal de la primera anotación.
- **R2, literal único.** De dos valores, solo uno aparece literalmente en el texto de las citas.
  Prevalece ese.
- **R4, duplicado en la primera anotación.** Las entidades de la primera anotación que la segunda
  agrupa tienen el mismo nombre normalizado y no se declaran homónimas. Se fusionan.
- **R5, tipo disputado.** El tipo no se puede verificar en el texto y los dos anotadores
  independientes lo dan distinto. Se aceptan los dos (`tipos_aceptados`). Es tolerancia ante dos
  anotaciones independientes: no decide la verdad ni cambia ningún umbral.
- **R6, interpretativa.** El resto de contradicciones (identidad, polaridad, modalidad, dirección,
  valor con ambos literales u orden). Queda no adjudicada.
- **R7, aviso heurístico.** Un hecho que solo tiene la primera anotación y lleva un aviso de
  polaridad. Queda no adjudicado.
- **R8, bajo acuerdo.** En los documentos marcados de bajo acuerdo (el diagrama), un hecho que
  solo vio la primera anotación queda no adjudicado. Se exceptúa la entidad que la segunda anotó
  sobre el mismo tramo de texto (R8a, solape de menciones): el desacuerdo era de granularidad.
- **R9, transcripción dudosa.** Una lectura dudosa que solo afecta a un nombre: las alternativas
  pasan a alias. Si afecta a un valor o a una fecha, los hechos que dependen de ella quedan no
  adjudicados.
"""
from __future__ import annotations

import copy
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from .normalizacion import contiene_secuencia, norm, numero, solapan

VERSION_RESOLUCION = "1.0.0"
NO_ADJUDICADO = "no_adjudicado"

_UNIDADES = {"cero": 0, "un": 1, "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6,
             "siete": 7, "ocho": 8, "nueve": 9, "diez": 10, "once": 11, "doce": 12, "trece": 13, "catorce": 14,
             "quince": 15, "dieciseis": 16, "diecisiete": 17, "dieciocho": 18, "diecinueve": 19, "veinte": 20,
             "veintiuno": 21, "veintidos": 22, "veintitres": 23, "veinticuatro": 24, "veinticinco": 25,
             "veintiseis": 26, "veintisiete": 27, "veintiocho": 28, "veintinueve": 29}
_DECENAS = {"treinta": 30, "cuarenta": 40, "cincuenta": 50, "sesenta": 60, "setenta": 70, "ochenta": 80,
            "noventa": 90}
_CENTENAS = {"cien": 100, "ciento": 100, "doscientos": 200, "doscientas": 200, "trescientos": 300,
             "trescientas": 300, "cuatrocientos": 400, "cuatrocientas": 400, "quinientos": 500, "quinientas": 500,
             "seiscientos": 600, "seiscientas": 600, "setecientos": 700, "setecientas": 700,
             "ochocientos": 800, "ochocientas": 800, "novecientos": 900, "novecientas": 900}


def _plano(t: str) -> list[str]:
    t = "".join(c for c in unicodedata.normalize("NFKD", t) if not unicodedata.combining(c)).casefold()
    return re.findall(r"[a-z0-9.,]+", t)


def cantidad(valor: Any) -> tuple[float, str] | None:
    """(número, unidad normalizada) de «8», «8 leguas», «ocho leguas», «mil quinientos»; None si no empieza por número."""
    n = numero(valor)
    if n is not None:
        return n, ""
    if valor is None or isinstance(valor, (bool, dict, list)):
        return None
    toks = _plano(str(valor))
    if not toks:
        return None
    n0 = numero(toks[0])
    if n0 is not None:
        return n0, " ".join(toks[1:])
    total, actual, usados = 0, 0, 0
    for i, w in enumerate(toks):
        if w in _UNIDADES:
            actual += _UNIDADES[w]
        elif w in _DECENAS:
            actual += _DECENAS[w]
        elif w in _CENTENAS:
            actual += _CENTENAS[w]
        elif w == "mil":
            total += (actual or 1) * 1000
            actual = 0
        elif w == "y" and usados:
            continue
        else:
            break
        usados = i + 1
    if not usados:
        return None
    return float(total + actual), " ".join(toks[usados:])


def valores_equivalentes(a: Any, b: Any, unidad_a: str | None = None, unidad_b: str | None = None) -> bool:
    """R1: el mismo número; la unidad, si las dos la dan, también."""
    ca, cb = cantidad(a), cantidad(b)
    if ca is None or cb is None or abs(ca[0] - cb[0]) > 1e-9:
        return False
    ua, ub = norm(" ".join(x for x in (ca[1], unidad_a or "") if x)), norm(" ".join(x for x in (cb[1], unidad_b or "") if x))
    return not ua or not ub or ua == ub or contiene_secuencia(ua, ub) or contiene_secuencia(ub, ua)


def literal_en(texto: str, valor: Any) -> bool:
    return valor is not None and str(valor).strip() != "" and contiene_secuencia(texto, str(valor))


@dataclass
class Registro:
    regla: str
    clase: str
    categoria: str
    vault_id: str
    descripcion: str
    resultado: str                 # objetivo | interpretativo
    accion: str
    afectados: list[str] = field(default_factory=list)

    def informe(self) -> dict:
        return dict(self.__dict__)


def _tramo(x: dict | None) -> tuple[int, int] | None:
    ev = (x or {}).get("evidencia") or x or {}
    i, f = ev.get("inicio"), ev.get("fin")
    return (i, f) if isinstance(i, int) and isinstance(f, int) else None


class Resolutor:
    """Aplica las reglas a un gold candidato (salida de `adjudicacion.aplicar`) y sus casos."""

    def __init__(self, gold: dict, alineacion: dict, texto: str, bajo_acuerdo: bool = False) -> None:
        self.g = copy.deepcopy(gold)
        self.ent_map = dict(alineacion.get("entidades") or {})
        self.texto = texto
        self.bajo_acuerdo = bajo_acuerdo
        self.registro: list[Registro] = []

    # ------------------------------------------------------------------ acceso al gold
    def _docs(self):
        return self.g["documentos"]

    def entidad(self, eid: str) -> dict | None:
        return next((e for d in self._docs() for e in d["entidades"] if e["id"] == eid), None)

    def _excluir(self, x: dict, motivo: str) -> str:
        x["peso"] = "menor"
        if "antes" not in x:           # la cronología no tiene `pendientes`: su motivo queda en el registro
            x["pendientes"] = sorted(set(x.get("pendientes") or []) | {NO_ADJUDICADO})
        if "antes" in x:
            return f"{x['antes']}<{x['despues']}"
        return x.get("id") or f"{x.get('sujeto')}|{x.get('predicado') or x.get('atributo')}|{x.get('objeto') or x.get('valor')}"

    def _reg(self, regla, caso, resultado, accion, afectados=()):
        self.registro.append(Registro(regla, caso.clase, caso.categoria, caso.vault_id, caso.descripcion,
                                      resultado, accion, list(afectados)))

    # ------------------------------------------------------------------ reglas
    def resolver(self, caso) -> None:
        c, d = caso, caso.datos
        if c.clase == "contradiccion" and c.categoria == "entidades":
            if d.get("marca") == "tipo_incompatible":
                t1, t2 = d["pares"]
                af = []
                for grupo in d["entidades"]:
                    for gid in grupo:
                        e = self.entidad(gid)
                        if e is not None:
                            e["tipos_aceptados"] = sorted({*(e.get("tipos_aceptados") or []), t1, t2} - {e.get("tipo")})
                            af.append(gid)
                self._reg("R5", c, "objetivo", f"tipos aceptados {t1!r} y {t2!r}", af)
                return
            ids = [x for x in d.get("a1") or [] if self.entidad(x) is not None]
            ents = [self.entidad(x) for x in ids]
            nombres = {norm(e["nombre"]) for e in ents}
            homon = any(set(e.get("homonimos_distintos") or []) & set(ids) for e in ents)
            if len(ents) > 1 and len(nombres) == 1 and not homon:
                self._fusionar(ids)
                self._reg("R4", c, "objetivo", f"fusión de duplicados en «{ents[0]['nombre']}»", ids)
                return
            af = [self._excluir(e, "identidad disputada entre anotadores") for e in ents]
            self._reg("R6", c, "interpretativo", "no adjudicado", af)
            return
        if c.clase == "contradiccion" and c.categoria == "relaciones":
            r2 = d["a2"]
            par = {self.ent_map.get(r2["sujeto"]), self.ent_map.get(r2.get("objeto"))}
            af = [self._excluir(r, "polaridad, modalidad o dirección disputada")
                  for x in self._docs() for r in x["relaciones"]
                  if r.get("objeto") is not None and {r["sujeto"], r["objeto"]} == par]
            self._reg("R6", c, "interpretativo", "no adjudicado" if af else "sin hecho de la primera anotación", af)
            return
        if c.clase == "contradiccion" and c.categoria == "atributos":
            a1, a2 = d["a1"], d["a2"]
            if valores_equivalentes(a1.get("valor"), a2.get("valor"), a1.get("unidad"), a2.get("unidad")):
                self._reg("R1", c, "objetivo", f"mismo valor; se mantiene {a1.get('valor')!r}")
                return
            tramos = [t for t in (_tramo(a1), _tramo(a2)) if t]
            ventana = " ".join(self.texto[i:f] for i, f in tramos)
            l1, l2 = literal_en(ventana, a1.get("valor")), literal_en(ventana, a2.get("valor"))
            obj = self._atributo(a1)
            if l1 and not l2:
                self._reg("R2", c, "objetivo", f"literal único {a1.get('valor')!r}")
                return
            if l2 and not l1 and obj is not None:
                obj["valor"] = a2.get("valor")
                if _tramo(a2):
                    obj["evidencia"] = copy.deepcopy(a2["evidencia"])
                self._reg("R2", c, "objetivo", f"literal único {a2.get('valor')!r} (corrige la primera anotación)")
                return
            af = [self._excluir(obj, "valor disputado")] if obj is not None else []
            self._reg("R6", c, "interpretativo", "no adjudicado", af)
            return
        if c.clase == "contradiccion" and c.categoria == "cronologia":
            a, b = d["par"]
            af = [self._excluir(x, "orden disputado") for y in self._docs() for x in y["cronologia"]
                  if (x["antes"], x["despues"]) in ((b, a), (a, b))]
            self._reg("R6", c, "interpretativo", "no adjudicado", af)
            return
        if c.clase == "solo_anotador_1" and self.bajo_acuerdo:
            self._bajo_acuerdo(c)
            return
        # El resto (solo_anotador_1/2, equivalentes, valores no literales) ya lo resolvió `aplicar` por regla.

    def _bajo_acuerdo(self, c) -> None:
        d = c.datos
        if c.categoria == "entidades":
            e = self.entidad(d["a1"])
            if e is None:
                return
            otros = [(m["inicio"], m["fin"]) for y in self._docs() for x in y["entidades"]
                     if x["id"] != e["id"] and "solo_anotador_2" in (x.get("pendientes") or [])
                     for m in x.get("menciones") or []]
            if any(solapan((m["inicio"], m["fin"]), t) > 0 for m in e.get("menciones") or [] for t in otros):
                self._reg("R8a", c, "objetivo", "confirmada por solape de menciones con la segunda anotación", [e["id"]])
                return
            self._reg("R8", c, "interpretativo", "no adjudicado (bajo acuerdo)", [self._excluir(e, "bajo acuerdo entre anotadores")])
            return
        x = None
        if c.categoria == "relaciones":
            r1 = d["a1"]
            x = next((r for y in self._docs() for r in y["relaciones"] if (r["sujeto"], r["predicado"], r.get("objeto"))
                      == (r1["sujeto"], r1["predicado"], r1.get("objeto"))), None)
        elif c.categoria == "atributos":
            partes = (str(d["a1"]).split("|") + ["", "", "", ""])[:4]
            x = next((a for y in self._docs() for a in y["atributos"]
                      if a["sujeto"] == partes[1] and norm(a["atributo"]) == partes[2]), None)
        elif c.categoria == "eventos":
            x = next((e for y in self._docs() for e in y["eventos"] if e["id"] == d["a1"]), None)
        elif c.categoria == "cronologia":
            a, b = d["par"]
            x = next((p for y in self._docs() for p in y["cronologia"] if (p["antes"], p["despues"]) == (a, b)), None)
        af = [self._excluir(x, "bajo acuerdo entre anotadores")] if x is not None else []
        self._reg("R8", c, "interpretativo", "no adjudicado (bajo acuerdo)", af)

    def _atributo(self, a1: dict) -> dict | None:
        for y in self._docs():
            for a in y["atributos"]:
                if a["sujeto"] == a1["sujeto"] and norm(a["atributo"]) == norm(a1["atributo"]) \
                        and norm(str(a["valor"])) == norm(str(a1["valor"])):
                    return a
            for r in y["relaciones"]:
                if r["sujeto"] == a1["sujeto"] and norm(r["predicado"]) == norm(a1["atributo"]) \
                        and norm(str(r.get("valor"))) == norm(str(a1["valor"])):
                    return r
        return None

    def _fusionar(self, ids: list[str]) -> None:
        keep, resto = ids[0], set(ids[1:])
        base = self.entidad(keep)
        for y in self._docs():
            for e in list(y["entidades"]):
                if e["id"] in resto:
                    base["menciones"] += e.get("menciones") or []
                    base["alias"] = sorted(set(base.get("alias") or []) | set(e.get("alias") or []))
                    y["entidades"].remove(e)
            for r in y["relaciones"]:
                r["sujeto"] = keep if r["sujeto"] in resto else r["sujeto"]
                if r.get("objeto") in resto:
                    r["objeto"] = keep
            for a in y["atributos"]:
                a["sujeto"] = keep if a["sujeto"] in resto else a["sujeto"]
            for ev in y["eventos"]:
                ev["participantes"] = list(dict.fromkeys(keep if p in resto else p for p in ev.get("participantes") or []))
                if ev.get("lugar") in resto:
                    ev["lugar"] = keep
        unicas = {(m["inicio"], m["fin"]): m for m in base["menciones"]}       # sin menciones repetidas
        base["menciones"] = [unicas[k] for k in sorted(unicas)]

    # ------------------------------------------------------------------ fuera de los casos
    def excluir_relacion_con_aviso(self, sujeto: str, predicado: str, objeto: str | None, descripcion: str) -> None:
        af = [self._excluir(r, "aviso de polaridad sin segunda anotación") for y in self._docs() for r in y["relaciones"]
              if (r["sujeto"], r["predicado"], r.get("objeto")) == (sujeto, predicado, objeto)]
        self.registro.append(Registro("R7", "aviso_polaridad", "relaciones", self.g["vault_id"], descripcion,
                                      "interpretativo", "no adjudicado", af))

    def transcripcion(self, caso_t: dict, solo_nombre: bool) -> None:
        """R9: `caso_t` es un caso de `ocr.casos_transcripcion` con resolución `revision_humana`."""
        i, f = caso_t["inicio"], caso_t["fin"]
        desc = f"lectura dudosa {caso_t['id']}"
        if solo_nombre:
            af = []
            for y in self._docs():
                for e in y["entidades"]:
                    if any(solapan((m["inicio"], m["fin"]), (i, f)) > 0 for m in e.get("menciones") or []):
                        nombres = []
                        for m in e["menciones"]:
                            if solapan((m["inicio"], m["fin"]), (i, f)) > 0:
                                for alt in caso_t["alternativas"]:
                                    nombres.append(m["texto"][: i - m["inicio"]] + alt + m["texto"][f - m["inicio"]:])
                        e["alias"] = sorted(set(e.get("alias") or []) | set(nombres))
                        af.append(e["id"])
            self.registro.append(Registro("R9", "transcripcion", "entidades", self.g["vault_id"], desc,
                                          "objetivo", "alternativas como alias", af))
            return
        af = []
        for y in self._docs():
            for col in ("relaciones", "atributos", "eventos"):
                for x in y[col]:
                    t = _tramo(x)
                    lect = caso_t["lectura"]
                    usa = bool(t and solapan(t, (i, f)) > 0) or any(
                        contiene_secuencia(str(x.get(k) or ""), lect) for k in ("tiempo", "valor", "tiempo_normalizado"))
                    if usa:
                        af.append(self._excluir(x, "depende de una lectura dudosa de la transcripción"))
        self.registro.append(Registro("R9", "transcripcion", "hechos", self.g["vault_id"], desc,
                                      "interpretativo", "no adjudicado", af))
