"""Carga e índice del gold `s9k-gold/1` (evaluation/esquemas/gold-v1.schema.json).

El gold vive FUERA del repositorio (DT-08); aquí solo se lee. Reglas de
PLAN_DE_PRUEBAS §4.1 que el índice aplica:
- Una entidad se identifica por su `id` en toda la bóveda (une documentos).
- Solo cuentan para recobrado los fragmentos con `exhaustivo: true`.
- Un elemento `menor` no cuenta como FN, pero sí como TP si aparece.
- Una relación sin objeto-entidad y con `valor` se trata como atributo.

Campos OPCIONALES del contrato 1.2.0 (relaciones y atributos): `vigencia`
(TemporalValue con `original_text`), `calificadores` (`{code, entity_id|valor}`),
`postura` y `atribucion` estructurada (`{tipo, hablante}`, con `rumor`). Un gold
sin ellos se indexa exactamente como antes: mismas claves internas, misma
factualidad. Ver COMPARADOR.md («Versiones»).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from s9k_contrato.comun import Calificador, TemporalValue, TypedValue, calificador_canonico, \
    combinar_restrictivo, tiempo_canonico

from .normalizacion import INVERSA, norm

ESQUEMA = Path(__file__).resolve().parent.parent / "esquemas" / "gold-v1.schema.json"


def validar_esquema(gold: dict) -> list[str]:
    """Errores de esquema del gold (requiere jsonschema)."""
    import jsonschema  # dependencia declarada en evaluation/requirements.txt

    esquema = json.loads(ESQUEMA.read_text(encoding="utf-8"))
    val = jsonschema.Draft202012Validator(esquema)
    return [f"{'/'.join(map(str, e.path))}: {e.message}" for e in val.iter_errors(gold)]


@dataclass
class Fragmento:
    sha: str
    inicio: int | None
    fin: int | None
    exhaustivo: bool
    tramos: tuple[tuple[int, int], ...] | None = None   # fragmento no contiguo (reanclaje OCR)

    def contiene(self, pos: int | None) -> bool:
        if pos is None:
            return True
        if self.tramos is not None:
            return any(a <= pos < b for a, b in self.tramos)
        return (self.inicio is None or pos >= self.inicio) and (self.fin is None or pos < self.fin)


@dataclass
class GEntidad:
    id: str
    nombre: str
    tipo: str | None
    nombres: set[str]
    menciones: list[tuple[str, int, int]]  # (sha, inicio, fin)
    obligatorio: bool
    en_alcance: bool
    homonimos: set[str] = field(default_factory=set)
    tipos_aceptados: set[str] = field(default_factory=set)   # R5: tipo disputado entre anotadores
    visibilidad: str | None = None   # nivel anotado en el gold (se puntúa aparte del F1)

    @property
    def tipos(self) -> list[str | None]:
        return [self.tipo, *sorted(self.tipos_aceptados - {self.tipo})]


@dataclass
class GRelacion:
    clave: str
    sujeto: str
    objeto: str
    etiqueta: str              # predicado del gold, tal cual
    predicados: set[str]       # forma directa
    inversos: set[str]         # valen con sujeto/objeto cambiados
    polaridad: str | None
    factual: bool | None       # None = modalidad pendiente
    simetrica: bool
    obligatorio: bool
    en_alcance: bool
    evidencias: list[tuple[str, int | None, int | None]]
    # Contrato 1.2.0 (opcionales; None = el gold no lo anota y no se comprueba).
    vigencia: TemporalValue | None = None
    calificadores: list[Calificador] | None = None
    postura: str | None = None
    # Código de calificador del gold -> códigos que el gold declara equivalentes (decisión de método).
    equivalentes_calificador: dict[str, set[str]] = field(default_factory=dict)
    visibilidad: str | None = None


@dataclass
class GAtributo:
    clave: str
    sujeto: str
    atributo: str
    valor: Any
    unidad: str | None
    obligatorio: bool
    en_alcance: bool
    # Contrato 1.2.0 (opcionales; None = el gold no lo anota y no se comprueba).
    vigencia: TemporalValue | None = None
    calificadores: list[Calificador] | None = None
    postura: str | None = None
    # Comparador 1.1.0 (corrección): una relación con valor y polaridad negativa es un atributo NEGADO
    # («no es X»). Los atributos del gold y las relaciones sin polaridad son afirmativos, como en 1.0.0.
    polaridad: str = "afirmativa"
    equivalentes_calificador: dict[str, set[str]] = field(default_factory=dict)
    visibilidad: str | None = None


@dataclass
class GEvento:
    id: str
    descripcion: str
    participantes: set[str]
    lugar: str | None
    tiempo: str | None
    obligatorio: bool
    en_alcance: bool
    evidencias: list[tuple[str, int | None, int | None]]


@dataclass
class GoldBoveda:
    vault_id: str
    ambito: str | None
    particion: str
    sha_gold: str
    fragmentos: list[Fragmento]
    entidades: dict[str, GEntidad]
    relaciones: list[GRelacion]
    atributos: list[GAtributo]
    eventos: dict[str, GEvento]
    cronologia: list[tuple[str, str, bool]]  # (antes, después, obligatorio) en alcance
    negativos: list[tuple[str, str, str]]    # (sujeto, predicado normalizado, objeto)
    negativos_sin_estructura: int
    exhaustivo: bool
    # Orden del propietario 20-12-2026 §5: un gold sin revisión humana que lo confirme es solo
    # «referencia provisional (no apto para declarar H1)».
    revisado: bool = False

    @property
    def documentos(self) -> set[str]:
        return {f.sha for f in self.fragmentos}

    def en_alcance(self, sha: str | None, pos: int | None) -> bool:
        """¿Una posición cae en un fragmento exhaustivo? Sin posición: sí (conservador)."""
        if sha is None:
            return True
        return any(f.sha == sha and f.exhaustivo and f.contiene(pos) for f in self.fragmentos)


#: Tipos de atribución cuyo contenido no es un hecho establecido (1.2.0 añade `rumor`).
ATRIBUCION_NO_FACTUAL = frozenset({"personaje", "fuente", "rumor"})


def _atribucion_tipo(r: dict) -> str | None:
    """Tipo de una atribución estructurada (1.2.0); el texto libre de v1 no se interpreta."""
    a = r.get("atribucion")
    return a.get("tipo") if isinstance(a, dict) else None


def _factual(modalidad: str | None, r: dict | None = None) -> bool | None:
    """Hecho establecido. Sin campos 1.2.0, la regla v1 (solo `modalidad`). Una atribución a personaje,
    fuente o rumor, o una postura distinta de `afirma`, nunca es un hecho establecido."""
    r = r or {}
    if _atribucion_tipo(r) in ATRIBUCION_NO_FACTUAL or r.get("postura") not in (None, "afirma"):
        return False
    if modalidad is None:
        return None
    return modalidad == "afirmada"


def _vigencia(r: dict) -> TemporalValue | None:
    v = r.get("vigencia")
    return None if v is None else TemporalValue.model_validate(v)


def _equivalentes_calificador(r: dict) -> dict[str, set[str]]:
    """Códigos que el gold declara equivalentes a cada código de calificador (solo el código: la
    entidad, el valor y la unidad siguen comparándose exactos en forma canónica)."""
    return {q["code"]: {norm(x) for x in q["equivalentes"]} - {""}
            for q in r.get("calificadores") or [] if q.get("equivalentes")}


def _visibilidad(r: dict) -> str | None:
    v = r.get("visibilidad")
    return v.get("nivel") if isinstance(v, dict) else None


def _anotar(g, r: dict) -> None:
    """Equivalentes de calificador y visibilidad. Si varias filas del gold dan el mismo hecho con
    niveles distintos, vale el más restrictivo (`combinar_restrictivo`)."""
    if hasattr(g, "equivalentes_calificador"):
        for c, xs in _equivalentes_calificador(r).items():
            g.equivalentes_calificador.setdefault(c, set()).update(xs)
    v = _visibilidad(r)
    if v is not None:
        g.visibilidad = v if g.visibilidad is None else combinar_restrictivo(g.visibilidad, v).value


def _calificadores(r: dict) -> list[Calificador] | None:
    """Calificadores del gold como `Calificador` del contrato (para `calificador_canonico`).

    `entity_id` es un id de entidad DEL GOLD (no un ObjId del contrato): se construye sin validar,
    y el comparador traduce el del lote a su pareja del gold antes de canonizar."""
    qs = r.get("calificadores")
    if qs is None:
        return None
    out = []
    for q in qs:
        valor = None
        if "valor" in q:
            v = q["valor"]
            if q.get("unidad"):
                valor = TypedValue(kind="cantidad", original_text=str(v), number=float(v), unit=q["unidad"])
            elif isinstance(v, (int, float)) and not isinstance(v, bool):
                valor = TypedValue(kind="numero", original_text=str(v), number=float(v))
            else:
                valor = TypedValue(kind="texto", original_text=str(v))
        out.append(Calificador.model_construct(code=q["code"], label_es=q["code"],
                                               entity_id=q.get("entity_id"), value=valor))
    return out


def _sufijo_v12(r: dict) -> str:
    """Parte 1.2.0 de la clave interna: vacía si el gold no anota ningún campo nuevo (clave v1 intacta)."""
    if all(r.get(k) is None for k in ("vigencia", "calificadores", "postura")) and _atribucion_tipo(r) is None:
        return ""
    material = {"vig": tiempo_canonico(_vigencia(r)),
                "q": None if r.get("calificadores") is None else sorted(map(calificador_canonico, _calificadores(r))),
                "st": r.get("postura"), "at": _atribucion_tipo(r)}
    return "|" + json.dumps(material, sort_keys=True, ensure_ascii=False)


def _span(ev: dict | None, sha: str) -> tuple[str, int | None, int | None]:
    ev = ev or {}
    return (sha, ev.get("inicio"), ev.get("fin"))


def indexar(gold: dict, sha_gold: str | None = None) -> GoldBoveda:
    if gold.get("formato") != "s9k-gold/1":
        raise ValueError("el gold no tiene formato s9k-gold/1")
    sha_gold = sha_gold or hashlib.sha256(json.dumps(gold, sort_keys=True).encode()).hexdigest()
    frags: list[Fragmento] = []
    ents: dict[str, GEntidad] = {}
    rels: dict[str, GRelacion] = {}
    atrs: dict[str, GAtributo] = {}
    evs: dict[str, GEvento] = {}
    crono: dict[tuple[str, str], bool] = {}
    negs: list[tuple[str, str, str]] = []
    neg_libres = 0

    for d in gold["documentos"]:
        sha = d["sha256"]
        fr = d["fragmento"]
        tramos = tuple((int(a), int(b)) for a, b in fr["tramos"]) if fr.get("tramos") is not None else None
        frag = Fragmento(sha, fr.get("inicio"), fr.get("fin"), fr.get("exhaustivo") is True, tramos)
        frags.append(frag)
        alc = frag.exhaustivo

        for e in d["entidades"]:
            g = ents.get(e["id"])
            nombres = {norm(e["nombre"]), *map(norm, e.get("alias") or [])}
            mencs = [(sha, m["inicio"], m["fin"]) for m in (e.get("menciones") or [])]
            nombres |= {norm(m["texto"]) for m in (e.get("menciones") or [])}
            if g is None:
                ents[e["id"]] = GEntidad(e["id"], e["nombre"], e.get("tipo"), nombres - {""}, mencs,
                                         e["peso"] == "obligatorio", alc, set(e.get("homonimos_distintos") or []),
                                         set(e.get("tipos_aceptados") or []))
            else:
                g.nombres |= nombres - {""}
                g.menciones += mencs
                g.obligatorio |= e["peso"] == "obligatorio"
                g.en_alcance |= alc
                g.tipo = g.tipo or e.get("tipo")
                g.homonimos |= set(e.get("homonimos_distintos") or [])
                g.tipos_aceptados |= set(e.get("tipos_aceptados") or [])
            _anotar(ents[e["id"]], e)

        for r in d["relaciones"]:
            if r.get("objeto") is None or r.get("valor") is not None:
                # Relación con valor literal: se evalúa como atributo.
                pol_a = "negativa" if r.get("polaridad") == "negativa" else "afirmativa"
                clave = f"A|{r['sujeto']}|{norm(r['predicado'])}|{norm(str(r.get('valor')))}" + _sufijo_v12(r) \
                    + ("|negativa" if pol_a == "negativa" else "")
                a = atrs.setdefault(clave, GAtributo(clave, r["sujeto"], r["predicado"], r.get("valor"),
                                                     r.get("unidad"), False, False, _vigencia(r),
                                                     _calificadores(r), r.get("postura"), pol_a))
                a.obligatorio |= r["peso"] == "obligatorio"
                a.en_alcance |= alc
                _anotar(a, r)
                continue
            directos = {norm(r["predicado"])}
            inversos: set[str] = set()
            for q in r.get("equivalentes") or []:
                (inversos if q.endswith(INVERSA) else directos).add(norm(q.removesuffix(INVERSA)))
            pol = r.get("polaridad")
            clave = f"R|{r['sujeto']}|{norm(r['predicado'])}|{r['objeto']}|{pol}" + _sufijo_v12(r)
            g = rels.get(clave)
            if g is None:
                rels[clave] = GRelacion(clave, r["sujeto"], r["objeto"], r["predicado"], directos - {""}, inversos - {""},
                                        pol, _factual(r.get("modalidad"), r), r.get("simetrica") is True,
                                        r["peso"] == "obligatorio", alc, [_span(r.get("evidencia"), sha)],
                                        _vigencia(r), _calificadores(r), r.get("postura"))
            else:
                g.predicados |= directos
                g.inversos |= inversos
                g.obligatorio |= r["peso"] == "obligatorio"
                g.en_alcance |= alc
                g.evidencias.append(_span(r.get("evidencia"), sha))
            _anotar(rels[clave], r)

        for a in d["atributos"]:
            clave = f"A|{a['sujeto']}|{norm(a['atributo'])}|{norm(str(a['valor']))}" + _sufijo_v12(a)
            g = atrs.setdefault(clave, GAtributo(clave, a["sujeto"], a["atributo"], a["valor"], a.get("unidad"),
                                                 False, False, _vigencia(a), _calificadores(a), a.get("postura")))
            g.obligatorio |= a["peso"] == "obligatorio"
            g.en_alcance |= alc
            _anotar(g, a)

        for ev in d["eventos"]:
            g = evs.get(ev["id"])
            if g is None:
                evs[ev["id"]] = GEvento(ev["id"], ev["descripcion"], set(ev.get("participantes") or []),
                                        ev.get("lugar"), ev.get("tiempo"), ev["peso"] == "obligatorio", alc,
                                        [_span(ev.get("evidencia"), sha)])
            else:
                g.participantes |= set(ev.get("participantes") or [])
                g.obligatorio |= ev["peso"] == "obligatorio"
                g.en_alcance |= alc
                g.evidencias.append(_span(ev.get("evidencia"), sha))

        for c in d["cronologia"]:
            k = (c["antes"], c["despues"])
            crono[k] = crono.get(k, False) or c["peso"] == "obligatorio"

        for n in d["negativos"]:
            s = n.get("salida_erronea")
            if isinstance(s, list) and len(s) == 3 and all(isinstance(x, str) for x in s):
                negs.append((s[0], norm(s[1]), s[2]))
            else:
                neg_libres += 1

    for c in gold.get("cronologia_entre_documentos") or []:
        k = (c["antes"], c["despues"])
        crono[k] = crono.get(k, False) or c["peso"] == "obligatorio"

    cron = [(a, b, ob) for (a, b), ob in crono.items()
            if a in evs and b in evs and evs[a].en_alcance and evs[b].en_alcance]
    return GoldBoveda(gold["vault_id"], gold.get("ambito"), gold["particion"], sha_gold, frags, ents,
                      list(rels.values()), list(atrs.values()), evs, cron, negs, neg_libres,
                      all(f.exhaustivo for f in frags), revisado_por_humano(gold))


def revisado_por_humano(gold: dict) -> bool:
    """¿Apto para declarar H1? Solo si alguna revisión registrada lo confirma o corrige y ninguna deja
    una discrepancia pendiente o lo rechaza (VERIFICACION_Y_ADJUDICACION.md §4.2)."""
    rev = (gold.get("procedencia") or {}).get("revisiones") or []
    dec = {r.get("decision") for r in rev}
    # Corrección declarada (2026-12-23): la confirmación o corrección tiene que venir de una PERSONA
    # (PLAN_DE_PRUEBAS §4.2.2). Antes bastaba un «corregido» de un modelo para dar el gold por validado.
    humanas = {r.get("decision") for r in rev if (r.get("revisor") or {}).get("tipo") == "humano"}
    return bool(humanas & {"confirmado", "corregido"}) and not dec & {"discrepancia_pendiente", "rechazado"}


def cargar(rutas: Iterable[str | Path], validar: bool = True) -> list[GoldBoveda]:
    salida = []
    for r in rutas:
        datos = Path(r).read_bytes()
        gold = json.loads(datos)
        if validar:
            errores = validar_esquema(gold)
            if errores:
                raise ValueError(f"gold inválido ({Path(r).name}): {errores[:5]}")
        salida.append(indexar(gold, hashlib.sha256(datos).hexdigest()))
    return salida
