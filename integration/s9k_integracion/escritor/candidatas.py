"""`CandidateLookup` sobre el conocimiento PUBLICADO (contrato 1.2.0).

No hay otra búsqueda: el orden, la vía textual, la semántica y el filtro de privacidad son los de
`busqueda.BusquedaCandidatos`. Aquí solo se construye, desde el estado persistido, lo que ese
alcance puede ver:

- la cadena de ámbitos sale del CATÁLOGO; la que trae el alcance debe coincidir;
- entidades, nombres, alias, descripciones, evidencias y equivalencias pasan la misma regla
  (`en_alcance`) por SU ámbito y SU nivel publicados. Lo que no la pasa no se carga: no entra en el
  índice ni en los vectores, así que no puede influir en el orden;
- una equivalencia con citas solo se da si este alcance ve alguna: que dos entidades sean la misma ya es un dato;
- una entidad sin ningún nombre visible en el alcance no se ofrece;
- lo fusionado o retirado no se ofrece ni se redirige: redirigir revelaría la fusión.

`nivel_visibilidad` es el nivel PUBLICADO de la entidad, el que usa el escritor para decidir si una
fusión revela la equivalencia; no se rebaja por citas posteriores.

El índice se conserva por (bóveda, alcance) mientras no cambie la revisión publicada.
"""
from __future__ import annotations

import json
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

from s9k_contrato.comun import NivelVisibilidad as N, PrivacyClass
from s9k_contrato.conocimiento import Alias, DecidedBy, Decision, Evidence
from s9k_contrato.errores import CodigoError as C
from s9k_contrato.ids import ambito_raiz
from s9k_contrato.motor import AlcanceConsulta, EntityCandidate

from ..busqueda import Acierto, BusquedaCandidatos, en_alcance
from ..errores import AislamientoBoveda
from . import modelo as M
from .citas import cita_a_la_vista
from .contexto import NoAplicable, ambito_ref, mas_reservada
from .estado import Borrador, Registro
from .lectura import con_fuente, tipo_visible
from .niveles import elegir_descripcion, sostenida_para

MAX_EVIDENCIAS = 20                                          # máximo de `EntityCandidate.evidences`


@dataclass(frozen=True)
class _Clasificado:
    """Lo que `en_alcance` mira de una candidata, para aplicar la misma regla a cada elemento."""

    ambito_id: str
    nivel_visibilidad: N


class CandidatasPublicadas:
    """`almacen`: el mismo puerto del escritor; solo se usa para leer."""

    def __init__(self, almacen: Any, embeddings: Any | None = None, *, puntuacion_minima: float | None = None,
                 filtrar_privacidad: bool = False, indices_en_memoria: int = 8) -> None:
        self._almacen, self._embeddings = almacen, embeddings
        self._opciones = dict(puntuacion_minima=puntuacion_minima, filtrar_privacidad=filtrar_privacidad)
        self._max = indices_en_memoria
        self._indices: OrderedDict[tuple, tuple[int, BusquedaCandidatos]] = OrderedDict()

    # ------------------------------------------------------------- CandidateLookup
    def find(self, vault_id: str, names: Sequence[str], limit: int = 10, *,
             alcance: AlcanceConsulta | None = None) -> list[EntityCandidate]:
        return self._indice(vault_id, alcance).find(vault_id, names, limit, alcance=alcance)

    def get(self, vault_id: str, entity_ids: Sequence[str], *,
            alcance: AlcanceConsulta | None = None) -> list[EntityCandidate]:
        return self._indice(vault_id, alcance).get(vault_id, entity_ids, alcance=alcance)

    def find_contextual(self, vault_id: str, profile: Any, limit: int = 10, *,
                        alcance: AlcanceConsulta | None = None) -> list[EntityCandidate]:
        return [a.candidato for a in self.find_contextual_detallado(vault_id, profile, limit, alcance=alcance)]

    def find_contextual_detallado(self, vault_id: str, profile: Any, limit: int = 10, *,
                                  alcance: AlcanceConsulta | None = None) -> list[Acierto]:
        return self._indice(vault_id, alcance).find_contextual_detallado(vault_id, profile, limit, alcance=alcance)

    # ------------------------------------------------------------- índice
    def _indice(self, vault_id: str, alcance: AlcanceConsulta | None) -> BusquedaCandidatos:
        if alcance is not None and alcance.vault_id != vault_id:
            raise AislamientoBoveda(f"alcance de otra bóveda: {alcance.vault_id}")
        clave = (vault_id, None if alcance is None else (alcance.ambito_id, tuple(alcance.cadena), alcance.nivel_lote))
        guardado = self._indices.get(clave)

        def consultar(tx: Any) -> tuple | None:               # revisión y contenido, de la misma transacción
            b = Borrador(tx)
            boveda = b.nodo(M.BOVEDA, vault_id)
            revision = int(boveda["revision"]) if boveda else 0
            if guardado is not None and guardado[0] == revision:
                return None
            return revision, *_candidatas(b, alcance)
        nuevo = self._almacen.leer_con(vault_id, consultar)
        if nuevo is None:
            self._indices.move_to_end(clave)
            return guardado[1]                               # type: ignore[index]
        revision, candidatas, privacidad = nuevo
        indice = BusquedaCandidatos(self._embeddings, **self._opciones)
        indice.registrar(vault_id, candidatas, privacidad)
        self._indices[clave] = (revision, indice)
        self._indices.move_to_end(clave)
        while len(self._indices) > self._max:
            self._indices.popitem(last=False)
        return indice


# ----------------------------------------------------------------- del estado publicado a las candidatas
def _cadena(b: Borrador, alcance: AlcanceConsulta | None) -> list[str]:
    """Ámbitos consultables, del más general al del lote, según el catálogo."""
    raiz = ambito_raiz(b.vault_id)
    if alcance is None or (alcance.ambito_id == raiz and not alcance.cadena):
        return [raiz]                                        # existe siempre: también antes de la primera publicación
    a = ambito_ref(b, alcance.ambito_id)
    if a is None or list(a.cadena) != list(alcance.cadena):
        raise NoAplicable(C.AISLAMIENTO_AMBITO, "el ámbito del alcance o su cadena no son los del catálogo", alcance.ambito_id)
    return [*a.cadena, a.ambito_id]


def _candidatas(b: Borrador, alcance: AlcanceConsulta | None) -> tuple[list[EntityCandidate], dict[str, PrivacyClass]]:
    cadena = _cadena(b, alcance)
    cercania = {a: n for n, a in enumerate(cadena)}

    def en_su_alcance(r: Registro) -> bool:
        return en_alcance(_Clasificado(r["ambito_id"], N(r["nivel"])), b.vault_id, alcance)                # type: ignore[arg-type]

    def ve_cita(x: str) -> bool:
        e = b.nodo(M.EVIDENCIA, x)
        f = b.nodo(M.FRAGMENTO, e["chunk_id"]) if e is not None and e["estado"] == "vigente" else None
        return f is not None and f["estado"] == "vigente" and cita_a_la_vista(b, e, en_su_alcance, lambda _: None)      # type: ignore[arg-type]

    def ve(r: Registro | None) -> bool:
        return r is not None and r["estado"] == "vigente" and en_su_alcance(r) and con_fuente(b, r, lambda e: ve_cita(e["id"]))

    entidades = {r["id"]: r for r in b.buscar(M.ENTIDAD, "ambito_id", cadena) if ve(r)}
    nombres = _por_titular(r for r in b.buscar(M.NOMBRE, "titular_id", entidades) if ve(r))
    dichas = [r for r in b.buscar(M.DESCRIPCION, "titular_id", entidades) if r["estado"] == "vigente"]
    b.precargar(M.EVIDENCIA, {i for r in [*entidades.values(), *dichas] for i in r.get("evidencias") or []} |
                {i for rs in nombres.values() for r in rs for i in r.get("evidencias") or []})
    b.precargar(M.FRAGMENTO, {e["chunk_id"] for r in [*entidades.values(), *dichas, *(n for ns in nombres.values() for n in ns)]
                              for i in r.get("evidencias") or [] if (e := b.nodo(M.EVIDENCIA, i)) is not None})
    b.precargar(M.DOCUMENTO, {e["document_id"] for r in [*entidades.values(), *dichas, *(n for ns in nombres.values() for n in ns)]
                              for i in r.get("evidencias") or [] if (e := b.nodo(M.EVIDENCIA, i)) is not None})
    ofrecidas = {i for i in entidades if nombres.get(i)}

    descripciones = _por_titular(r for r in dichas if sostenida_para(b, r, en_su_alcance, ve_cita))
    pares = [r for r in b.buscar(M.EQUIVALENCIA, "entidades", ofrecidas) if r["estado"] == "vigente"]
    b.precargar(M.EVIDENCIA, {x for r in pares for x in r.get("evidencias") or []})
    equivalentes = _pares(r for r in pares if sostenida_para(b, r, en_su_alcance, ve_cita))
    # Un bloqueo que el lote no puede ver no se le entrega: el escritor lo aplica igualmente al publicar.
    bloqueadas = _pares(r for r in b.buscar(M.BLOQUEO_FUSION, "entidades", ofrecidas) if ve(r))

    res, privacidad = [], {}
    for i in sorted(ofrecidas):
        r = entidades[i]

        def citas(rs: Iterable[Registro]) -> list[Registro]:
            return [b.nodo(M.EVIDENCIA, x) for x in dict.fromkeys(x for y in rs for x in y.get("evidencias") or []) if ve_cita(x)]   # type: ignore[misc]
        # El nombre preferido es el del ámbito más cercano al lote; los demás visibles, si tienen cita visible, alias.
        suyos = sorted(nombres[i], key=lambda n: (not n.get("preferido"), -cercania.get(n["ambito_id"], -1), n["texto"]))
        principal, textos, alias = suyos[0], {suyos[0]["texto"]}, []
        for n in suyos[1:]:
            pruebas = [e["id"] for e in citas([n])]
            if n["texto"] not in textos and pruebas:
                textos.add(n["texto"])
                alias.append(Alias(text=n["texto"], kind=n["clase"], evidence_ids=pruebas))
        # Primero las citas que prueban el nombre y los alias; después, el resto.
        evidencias = citas([*suyos, r])[:MAX_EVIDENCIAS]
        privacidad |= {e["id"]: mas_reservada(e.get("privacidad")) for e in evidencias}
        # La ficha (nombre, tipo, descripción) es tan privada como la más reservada de las citas de las que sale.
        nivel, ficha = N(r["nivel"]), elegir_descripcion(descripciones.get(i, []), la_mas_general=True)
        privacidad[i] = mas_reservada(*(e.get("privacidad") for e in citas([r, principal, *([ficha] if ficha else [])])))
        res.append(EntityCandidate(
            entity_id=i, preferred_label=principal["texto"], entity_type=tipo_visible(r, ve_cita),
            aliases=alias, description_es=ficha["texto"] if ficha else None, evidences=[_evidencia(e) for e in evidencias],
            blocked_merge_ids=sorted(bloqueadas.get(i, set()) & ofrecidas),
            equivalent_entity_ids=sorted(equivalentes.get(i, set()) & ofrecidas),
            human_confirmed=_confirmada(r), ambito_id=r["ambito_id"], nivel_visibilidad=nivel))
    return res, privacidad


def _por_titular(registros: Iterable[Registro]) -> dict[str, list[Registro]]:
    res: dict[str, list[Registro]] = {}
    for r in registros:
        res.setdefault(r["titular_id"], []).append(r)
    return res


def _pares(registros: Iterable[Registro]) -> dict[str, set[str]]:
    res: dict[str, set[str]] = {}
    for r in registros:
        for i in r["entidades"]:
            res.setdefault(i, set()).update(set(r["entidades"]) - {i})
    return res


def _confirmada(r: Registro) -> bool:
    if r.get("corregida") or r.get("separada_de"):
        return True
    return bool(r.get("decision")) and Decision.model_validate_json(r["decision"]).decided_by != DecidedBy.motor


def _evidencia(e: Registro) -> Evidence:
    return Evidence(evidence_id=e["id"], document_id=e["document_id"], source_hash=e["source_hash"], chunk_id=e["chunk_id"],
                    quote=e["cita"], char_start=e.get("inicio"), char_end=e.get("fin"), page=e.get("pagina"),
                    region_id=e.get("region_id"), bbox=json.loads(e["caja"]) if e.get("caja") else None,
                    anchor_verified=e["anclada"])
