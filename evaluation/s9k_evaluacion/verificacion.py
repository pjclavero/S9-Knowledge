"""Verificación automática del gold contra el documento original (Equipo B, B02.4).

Cada hecho del gold (entidad, relación, atributo, evento, par de cronología,
negativo) se comprueba contra el texto de referencia del documento
(`documentos.leer`, el mismo que recibe el motor) y se clasifica en:

- ``verificado``: toda cita y mención está literalmente en sus posiciones,
  dentro del fragmento, y sus referencias existen;
- ``corregible``: el defecto es objetivo y tiene una única corrección
  (offset desplazado, página equivocada, cita con otros espacios o cortes de
  palabra que la extracción une, tipo en inglés de una lista cerrada). La
  corrección se aplica y queda registrada con el valor antiguo y el nuevo;
- ``requiere_juicio``: no hay corrección objetiva (cita no localizable o con
  varias apariciones equidistantes, referencia inexistente, predicado genérico,
  fuera del fragmento).

Además se emiten **avisos semánticos** (heurísticos, nunca corrigen nada):
polaridad que no casa con una negación explícita de la cita, valor de atributo
o tiempo de evento que no aparece en la cita. Un aviso no es un error
demostrado: se resuelve con la segunda anotación o con la persona.

Sin modelos ni servicios. Determinista.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
from bisect import bisect_left
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from .documentos import TextoReferencia
from .normalizacion import norm, numero

VERSION_VERIFICADOR = "1.0.0"
CATEGORIAS = ("entidades", "relaciones", "atributos", "eventos", "cronologia", "negativos")
CLASES = ("verificado", "corregible", "requiere_juicio")
#: Longitud mínima de una cita para usarla como ancla del desplazamiento local.
ANCLA_MIN = 15

#: Predicados prohibidos por la guía (genéricos: nunca equivalen a nada, PLAN §5.1).
GENERICOS = frozenset(norm(x) for x in (
    "relacionado con", "relacionada con", "asociado a", "asociada a", "vinculado a", "vinculada a",
    "tiene conexión con", "tiene relación con", "pertenece a", "está relacionado con", "related to",
    "associated with", "connected to"))

#: Tipos en inglés de una lista cerrada y su traducción (corrección objetiva de presentación).
TIPOS_EN = {
    "person": "Persona", "character": "Personaje", "location": "Lugar", "place": "Lugar",
    "organization": "Organización", "organisation": "Organización", "faction": "Facción",
    "group": "Grupo", "object": "Objeto", "item": "Objeto", "creature": "Criatura", "concept": "Concepto",
    "event": "Suceso", "city": "Ciudad", "country": "País", "building": "Edificio", "deity": "Deidad",
    "work": "Obra", "book": "Libro", "artifact": "Artefacto", "weapon": "Arma", "title": "Título",
    "family": "Familia", "region": "Región", "animal": "Animal", "species": "Especie",
}

#: Marcas de negación explícita (es, en, fr). Genéricas: no dependen de ninguna obra.
_NEG = re.compile(r"(?<!\w)(no|nunca|jam[aá]s|tampoco|ni|ning[uú]n[oa]?|nadie|nada|sin|not|never|no one|nobody|"
                  r"neither|nor|none|n't|ne|pas|jamais|personne|aucun[e]?|rien)(?!\w)", re.IGNORECASE)


# --------------------------------------------------------------------------- resultado
@dataclass
class Hecho:
    vault_id: str
    documento: str
    categoria: str
    indice: int
    ref: str                      # id o descripción corta (sin cita)
    peso: str | None
    clase: str = "verificado"
    motivos: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)
    correcciones: list[dict] = field(default_factory=list)

    def subir(self, clase: str, motivo: str) -> None:
        if CLASES.index(clase) > CLASES.index(self.clase):
            self.clase = clase
        if motivo not in self.motivos:
            self.motivos.append(motivo)

    def informe(self) -> dict:
        d = {"vault_id": self.vault_id, "documento": self.documento, "categoria": self.categoria,
             "indice": self.indice, "ref": self.ref, "peso": self.peso, "clase": self.clase,
             "motivos": self.motivos}
        if self.avisos:
            d["avisos"] = self.avisos
        if self.correcciones:
            d["correcciones"] = self.correcciones
        return d


# --------------------------------------------------------------------------- anclaje
def _comprimir(s: str) -> tuple[str, list[int]]:
    """Quita los espacios y devuelve el mapa posición comprimida -> posición original."""
    out, mapa = [], []
    for i, c in enumerate(s):
        if not c.isspace():
            out.append(c); mapa.append(i)
    return "".join(out), mapa


_CORTE = re.compile(r"(\w)[-\u00ad]\s+(\w)")


class Ancla:
    """Localiza citas en el texto de referencia."""

    def __init__(self, ref: TextoReferencia) -> None:
        self.ref = ref
        self.t = ref.texto
        self.comp, self.mapa = _comprimir(self.t)

    def exacta(self, cita: str, inicio: int | None, fin: int | None) -> bool:
        return inicio is not None and fin is not None and 0 <= inicio <= fin <= len(self.t) \
            and self.t[inicio:fin] == cita

    def apariciones(self, cita: str, a: int = 0, b: int | None = None) -> list[int]:
        b = len(self.t) if b is None else b
        out, i = [], self.t.find(cita, a)
        while i != -1 and i + len(cita) <= b:
            out.append(i)
            i = self.t.find(cita, i + 1)
        return out

    def apariciones_sin_espacios(self, cita: str, a: int = 0, b: int | None = None) -> list[tuple[int, int]]:
        """Apariciones ignorando espacios y cortes de palabra con guion; tramos en el texto original."""
        b = len(self.t) if b is None else b
        out = []
        for variante in dict.fromkeys((cita, _CORTE.sub(r"\1\2", cita))):
            c, _ = _comprimir(variante)
            if not c:
                continue
            i = self.comp.find(c)
            while i != -1:
                ini, fin = self.mapa[i], self.mapa[i + len(c) - 1] + 1
                if ini >= a and fin <= b and (ini, fin) not in out:
                    out.append((ini, fin))
                i = self.comp.find(c, i + 1)
        return out


@dataclass
class _Desplazamientos:
    """Desplazamiento local (posición nueva − declarada) de citas largas ancladas sin ambigüedad."""

    pos: list[int] = field(default_factory=list)
    delta: list[int] = field(default_factory=list)

    def anadir(self, declarada: int, nueva: int) -> None:
        self.pos.append(declarada); self.delta.append(nueva - declarada)

    def cerrar(self) -> None:
        orden = sorted(zip(self.pos, self.delta))
        self.pos = [p for p, _ in orden]; self.delta = [d for _, d in orden]

    def local(self, declarada: int | None) -> int:
        if declarada is None or not self.pos:
            return 0
        i = bisect_left(self.pos, declarada)
        cands = [j for j in (i - 1, i) if 0 <= j < len(self.pos)]
        j = min(cands, key=lambda k: abs(self.pos[k] - declarada))
        return self.delta[j]


def _anclar(ancla: Ancla, cita: str, inicio: int | None, fin: int | None, frag: tuple[int, int],
            despl: _Desplazamientos) -> tuple[str, str, tuple[int, int, str] | None]:
    """(clase, motivo, (inicio, fin, cita) corregidos o None)."""
    if ancla.exacta(cita, inicio, fin):
        return "verificado", "", None
    a, b = frag
    esperado = None if inicio is None else inicio + despl.local(inicio)
    # 1) Misma cita, otra posición.
    dentro = ancla.apariciones(cita, a, b)
    if esperado is not None and esperado in dentro:
        return "corregible", "offset_desplazado", (esperado, esperado + len(cita), cita)
    if len(dentro) == 1:
        i = dentro[0]
        return "corregible", "offset_desplazado", (i, i + len(cita), cita)
    if len(dentro) > 1:
        if esperado is not None:
            dist = sorted((abs(i - esperado), i) for i in dentro)
            if dist[0][0] < dist[1][0] and (len(cita) >= ANCLA_MIN or dist[0][0] <= 2):
                i = dist[0][1]
                return "corregible", "offset_desplazado", (i, i + len(cita), cita)
        return "requiere_juicio", "cita_con_varias_apariciones", None
    # 2) Misma cita salvo espacios o cortes de palabra.
    tol = ancla.apariciones_sin_espacios(cita, a, b)
    if esperado is not None and len(tol) > 1:
        dist = sorted((abs(i - esperado), (i, f)) for i, f in tol)
        if dist[0][0] < dist[1][0]:
            tol = [dist[0][1]]
    if len(tol) == 1:
        i, f = tol[0]
        return "corregible", "cita_con_espacios_distintos", (i, f, ancla.t[i:f])
    if len(tol) > 1:
        return "requiere_juicio", "cita_con_varias_apariciones", None
    # 3) ¿Está fuera del fragmento?
    if ancla.apariciones(cita) or ancla.apariciones_sin_espacios(cita):
        return "requiere_juicio", "cita_fuera_del_fragmento", None
    return "requiere_juicio", "cita_no_localizable", None


# --------------------------------------------------------------------------- verificación de un gold
def _ref(cat: str, x: dict) -> str:
    if cat in ("entidades", "eventos"):
        return x.get("id", "")
    if cat == "relaciones":
        return f"{x.get('sujeto')} —{x.get('predicado')}→ {x.get('objeto') or x.get('valor')}"
    if cat == "atributos":
        return f"{x.get('sujeto')}.{x.get('atributo')}"
    if cat == "cronologia":
        return f"{x.get('antes')} < {x.get('despues')}"
    return f"{x.get('tipo')}: {x.get('salida_erronea')}"


def _evidencias(cat: str, x: dict) -> list[tuple[str, dict]]:
    ev = x.get("evidencia")
    return [("evidencia", ev)] if isinstance(ev, dict) else []


def _semantica(h: Hecho, cat: str, x: dict, cita: str | None, ids: set[str], eventos: set[str]) -> None:
    if cat == "relaciones":
        for k in ("sujeto", "objeto"):
            v = x.get(k)
            if k == "objeto" and (v is None or x.get("valor") is not None):
                continue
            if v not in ids:
                h.subir("requiere_juicio", f"referencia_inexistente:{k}")
        if norm(x.get("predicado")) in GENERICOS:
            h.subir("requiere_juicio", "predicado_generico")
        if cita:
            neg = bool(_NEG.search(cita))
            if x.get("polaridad") == "afirmativa" and neg:
                h.avisos.append("polaridad_afirmativa_con_negacion_en_la_cita")
            if x.get("polaridad") == "negativa" and not neg:
                h.avisos.append("polaridad_negativa_sin_negacion_en_la_cita")
    elif cat == "atributos":
        if x.get("sujeto") not in ids:
            h.subir("requiere_juicio", "referencia_inexistente:sujeto")
        if cita is not None:
            v = x.get("valor")
            n = numero(v)
            if n is not None:
                numeros = {numero(t) for t in re.findall(r"\d[\d.,\s]*\d|\d", cita)}
                if n not in numeros and not norm(str(v)) in norm(cita):
                    h.avisos.append("valor_no_aparece_en_la_cita")
            elif norm(str(v)) and norm(str(v)) not in norm(cita):
                h.avisos.append("valor_no_aparece_en_la_cita")
    elif cat == "eventos":
        for p in x.get("participantes") or []:
            if p not in ids:
                h.subir("requiere_juicio", "referencia_inexistente:participante")
        if x.get("lugar") and x["lugar"] not in ids:
            h.subir("requiere_juicio", "referencia_inexistente:lugar")
        if x.get("tiempo") and cita is not None and norm(x["tiempo"]) not in norm(cita):
            h.avisos.append("tiempo_no_aparece_en_la_cita")
        if x.get("tiempo_normalizado") and not x.get("tiempo"):
            h.subir("requiere_juicio", "fecha_normalizada_sin_tiempo_en_el_texto")
    elif cat == "cronologia":
        for k in ("antes", "despues"):
            if x.get(k) not in eventos:
                h.subir("requiere_juicio", f"referencia_inexistente:{k}")
    elif cat == "negativos":
        s = x.get("salida_erronea")
        if not (isinstance(s, list) and len(s) == 3):
            h.subir("requiere_juicio", "negativo_sin_estructura")
        elif s[0] not in ids:
            h.subir("requiere_juicio", "referencia_inexistente:negativo")


def verificar(gold: dict, textos: Mapping[str, TextoReferencia]) -> tuple[list[Hecho], dict, list[dict]]:
    """Devuelve (hechos, gold corregido, registro de correcciones). No modifica `gold`."""
    nuevo = copy.deepcopy(gold)
    hechos: list[Hecho] = []
    registro: list[dict] = []
    vid = gold["vault_id"]
    ids_boveda = {e["id"] for d in gold["documentos"] for e in d["entidades"]}
    eventos_boveda = {e["id"] for d in gold["documentos"] for e in d["eventos"]}
    for di, d in enumerate(nuevo["documentos"]):
        ref = textos.get(d["sha256"])
        nombre = d["documento"]
        if ref is None:
            for cat in CATEGORIAS:
                for i, x in enumerate(d[cat]):
                    h = Hecho(vid, nombre, cat, i, _ref(cat, x), x.get("peso"))
                    h.subir("requiere_juicio", "documento_no_disponible_o_hash_distinto")
                    hechos.append(h)
            continue
        ancla = Ancla(ref)
        fr = d["fragmento"]
        frag = (fr.get("inicio") or 0, fr.get("fin") if fr.get("fin") is not None else len(ref.texto))

        # Pasada 1: desplazamientos locales con citas largas y únicas en todo el texto.
        despl = _Desplazamientos()
        exactas = total = 0
        for cat in CATEGORIAS:
            for x in d[cat]:
                for _, ev in _evidencias(cat, x):
                    cita = ev.get("cita")
                    if not cita or ev.get("inicio") is None:
                        continue
                    total += 1
                    if ancla.exacta(cita, ev["inicio"], ev.get("fin")):
                        exactas += 1
                        despl.anadir(ev["inicio"], ev["inicio"])
                    elif len(cita) >= ANCLA_MIN:
                        ap = ancla.apariciones(cita)
                        if len(ap) == 1:
                            despl.anadir(ev["inicio"], ap[0])
                        else:
                            tol = ancla.apariciones_sin_espacios(cita)
                            if len(tol) == 1:
                                despl.anadir(ev["inicio"], tol[0][0])
        despl.cerrar()
        # El fragmento se declaró en las coordenadas de otra extracción: se reancla con el
        # desplazamiento local de sus extremos (corrección objetiva, registrada).
        if total and exactas / total < 0.5 and despl.pos:
            nf = (max(0, frag[0] + despl.local(frag[0])), min(len(ref.texto), frag[1] + despl.local(frag[1])))
            if nf != frag:
                registro.append({"vault_id": vid, "documento": nombre, "ruta": f"documentos[{di}].fragmento",
                                 "motivo": "fragmento_en_coordenadas_de_otra_extraccion",
                                 "antes": {"inicio": frag[0], "fin": frag[1]},
                                 "despues": {"inicio": nf[0], "fin": nf[1]}})
                fr["inicio"], fr["fin"] = nf
                frag = nf

        for cat in CATEGORIAS:
            for i, x in enumerate(d[cat]):
                h = Hecho(vid, nombre, cat, i, _ref(cat, x), x.get("peso"))
                cita_final = None
                for campo, ev in _evidencias(cat, x):
                    cita = ev.get("cita")
                    if not cita:
                        if cat != "negativos":
                            h.subir("requiere_juicio", "sin_cita")
                        continue
                    clase, motivo, corr = _anclar(ancla, cita, ev.get("inicio"), ev.get("fin"), frag, despl)
                    if corr is not None:
                        antes = {k: ev.get(k) for k in ("cita", "inicio", "fin")}
                        ev["inicio"], ev["fin"], ev["cita"] = corr
                        h.correcciones.append({"campo": campo, "motivo": motivo, "antes": antes,
                                               "despues": {"cita": corr[2], "inicio": corr[0], "fin": corr[1]}})
                    if clase != "verificado":
                        h.subir(clase, motivo)
                    cita_final = ev.get("cita")
                    if ev.get("inicio") is not None and clase != "requiere_juicio":
                        pag = ref.pagina(ev["inicio"])
                        if pag is not None and ev.get("pagina") != pag:
                            h.correcciones.append({"campo": campo, "motivo": "pagina_corregida",
                                                   "antes": {"pagina": ev.get("pagina")}, "despues": {"pagina": pag}})
                            ev["pagina"] = pag
                            h.subir("corregible", "pagina_corregida")
                if cat == "entidades":
                    for mi, m in enumerate(x.get("menciones") or []):
                        if ancla.exacta(m["texto"], m["inicio"], m["fin"]):
                            if not (frag[0] <= m["inicio"] and m["fin"] <= frag[1]):
                                h.subir("requiere_juicio", "mencion_fuera_del_fragmento")
                            continue
                        clase, motivo, corr = _anclar(ancla, m["texto"], m["inicio"], m["fin"], frag, despl)
                        if corr is not None:
                            h.correcciones.append({"campo": f"menciones[{mi}]", "motivo": motivo,
                                                   "antes": dict(m), "despues": {"texto": corr[2], "inicio": corr[0],
                                                                                "fin": corr[1]}})
                            m["inicio"], m["fin"], m["texto"] = corr
                        h.subir(clase, "mencion_" + motivo)
                    t = x.get("tipo")
                    if t is None:
                        h.subir("requiere_juicio", "tipo_ausente")
                    elif norm(t) in TIPOS_EN:
                        h.correcciones.append({"campo": "tipo", "motivo": "tipo_en_ingles",
                                               "antes": t, "despues": TIPOS_EN[norm(t)]})
                        x["tipo"] = TIPOS_EN[norm(t)]
                        h.subir("corregible", "tipo_en_ingles")
                    if not x.get("menciones"):
                        h.avisos.append("entidad_sin_menciones_con_posicion")
                _semantica(h, cat, x, cita_final, ids_boveda, eventos_boveda)
                for c in h.correcciones:
                    registro.append({"vault_id": vid, "documento": nombre,
                                     "ruta": f"documentos[{di}].{cat}[{i}].{c['campo']}", "ref": h.ref, **c})
                hechos.append(h)
    return hechos, nuevo, registro


def resumen(hechos: Iterable[Hecho]) -> dict:
    out: dict[str, Any] = {}
    for h in hechos:
        d = out.setdefault(h.vault_id, {}).setdefault(h.categoria, {c: 0 for c in CLASES} | {"con_avisos": 0})
        d[h.clase] += 1
        d["con_avisos"] += bool(h.avisos)
    return out


# --------------------------------------------------------------------------- CLI
def main(argv: list[str] | None = None) -> int:
    from .documentos import leer

    ap = argparse.ArgumentParser(prog="python -m s9k_evaluacion.verificacion",
                                 description="Verifica el gold contra los documentos originales.")
    ap.add_argument("--gold", nargs="+", required=True)
    ap.add_argument("--documentos", nargs="+", required=True, help="ficheros originales (txt, md, pdf)")
    ap.add_argument("--salida", required=True, help="informe JSON (fuera del repositorio)")
    ap.add_argument("--corregido", help="carpeta donde escribir el gold con las correcciones objetivas")
    ap.add_argument("--version", help="version_gold del gold corregido")
    a = ap.parse_args(argv)
    textos = {}
    for r in a.documentos:
        t = leer(r)
        textos[t.sha256] = t
    informe = {"verificador": VERSION_VERIFICADOR, "golds": {}, "hechos": [], "correcciones": []}
    todos = []
    for r in a.gold:
        datos = Path(r).read_bytes()
        gold = json.loads(datos)
        hechos, nuevo, registro = verificar(gold, textos)
        todos += hechos
        informe["hechos"] += [h.informe() for h in hechos]
        informe["correcciones"] += registro
        informe["golds"][gold["vault_id"]] = {"fichero": Path(r).name, "sha256": hashlib.sha256(datos).hexdigest(),
                                              "lector": sorted({textos[d["sha256"]].lector for d in gold["documentos"]
                                                                if d["sha256"] in textos})}
        if a.corregido:
            if a.version:
                nuevo["version_gold"] = a.version
            nuevo.setdefault("notas", []).append({
                "estado": "correcciones automáticas objetivas aplicadas (no es revisión humana)",
                "metodo": f"s9k_evaluacion.verificacion {VERSION_VERIFICADOR}",
                "origen_sha256": hashlib.sha256(datos).hexdigest(), "correcciones": len(registro)})
            destino = Path(a.corregido) / Path(r).name
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.write_text(json.dumps(nuevo, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    informe["resumen"] = resumen(todos)
    Path(a.salida).write_text(json.dumps(informe, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tot = {c: sum(h.clase == c for h in todos) for c in CLASES}
    sys.stdout.write(json.dumps({"hechos": len(todos), **tot, "con_avisos": sum(bool(h.avisos) for h in todos),
                                 "correcciones": len(informe["correcciones"])}) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
