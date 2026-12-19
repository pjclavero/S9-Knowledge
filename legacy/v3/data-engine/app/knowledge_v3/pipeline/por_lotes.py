"""Ingesta POR FRAGMENTOS: la misma cadena, escrita segun avanza (carril B).

POR QUE
-------
Con el extractor semantico local (`qwen2.5:7b`, 100-190 s por episodio, picos
de 589 s) un documento largo no cabe en un trabajo. Antes la corrida era TODO
O NADA: el paquete de revision se exportaba al final, y un trabajo detenido
por plazo no dejaba nada (horas de LLM tiradas). Ahora:

* la fuente se NORMALIZA UNA vez (el OCR no se repite);
* sus episodios se parten en FRAGMENTOS contiguos de `episodios_por_lote`
  episodios con texto (`ENV_EPISODIOS_POR_LOTE`);
* cada fragmento recorre la cadena ENTERA (extraer, resolver, decidir,
  exportar su paquete de revision) con su PROPIA identidad de corrida, y el
  control (`jobs.progreso`) lo deja como un trabajo terminado: la aceptacion
  automatica del visor (`v3_aceptacion`, C1-C6 de `knowledge_v3.aceptacion`)
  lo acepta y lo ESCRIBE en Neo4j mientras el siguiente fragmento se extrae;
* antes de cada fragmento se vuelve a leer el catalogo del GRAFO: lo aceptado
  de uno anterior se enlaza en vez de volver a proponerse;
* si no queda plazo para otro fragmento, la corrida se para LIMPIA (`PARCIAL`)
  y el control la continua en otro trabajo; un fragmento ya hecho (su fila
  existe: la MARCA de hecho) no se rehace al reanudar.

LO QUE NO CAMBIA
----------------
Un documento de UN solo fragmento se corre exactamente como siempre, con la
identidad del trabajo (sin filas extra). La cadena, el motor, las reglas de
aceptacion y el writer son los mismos: este modulo solo decide QUE episodios
entran en cada corrida.

CONTEXTO ENTRE FRAGMENTOS
-------------------------
Las entidades que el extractor semantico ANCLO en fragmentos anteriores del
mismo documento viajan al siguiente (`PipelineConfig.document_context`) y
entran en su prompt como "ENTIDADES YA MENCIONADAS": el modelo reconoce a
quien ya se nombro aunque el fragmento solo diga "el rey" o un nombre
abreviado. Es contexto, no evidencia (todo se sigue anclando al texto del
episodio), y no cruza documentos: la clave es el `source_asset_id`.

LIMITE DECLARADO
----------------
La correferencia DETERMINISTA y el contexto temporal siguen sin cruzar la
frontera de un fragmento (cada uno es una corrida), y un fragmento ya hecho
en un trabajo ANTERIOR no aporta contexto al reanudar (no se re-extrae). Por
eso los fragmentos son CONTIGUOS y de varios episodios, y el tamano es
configurable.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol, Sequence

from .pipeline import KnowledgePipeline, SourceCase, SourceRun

#: Variable del worker: episodios con texto por fragmento (1..64, defecto 2).
#:
#: Eran 4 cuando un episodio era un parrafo. Con episodios de ~3000 caracteres
#: (`multimodal.agrupacion`) dos son ~6000: unos minutos de modelo entre escritura
#: y escritura. Uno solo llegaria antes al arbol, pero la correferencia y el
#: contexto temporal no cruzan la frontera de un fragmento, y cada uno relee el
#: catalogo del grafo y deja su trabajo en la cola.
ENV_EPISODIOS_POR_LOTE = "S9K_INGEST_EPISODIOS_POR_LOTE"
DEFECTO_EPISODIOS_POR_LOTE = 2
MAX_EPISODIOS_POR_LOTE = 64

#: Las carencias que dicen que la COSECHA se quedo corta. En el agregado solo
#: se conservan si TODOS los fragmentos las declaran: que un fragmento de
#: portada no tenga menciones no significa que el documento no las tenga.
CARENCIAS_DE_AUSENCIA = frozenset({
    "SIN_GLOSARIO", "SIN_MENCIONES", "SIN_CLAIMS", "CADENA_DETENIDA", "SIN_PLAN",
    "PLAN_NO_APROBADO", "PLAN_REVISION_SIN_OPERACIONES",
})


def episodios_por_lote(env: Optional[dict] = None) -> int:
    """`S9K_INGEST_EPISODIOS_POR_LOTE`; invalido o fuera de rango = defecto."""
    import os  # noqa: PLC0415

    crudo = (env if env is not None else os.environ).get(ENV_EPISODIOS_POR_LOTE)
    try:
        valor = int(str(crudo).strip()) if crudo is not None else 0
    except ValueError:
        valor = 0
    if 1 <= valor <= MAX_EPISODIOS_POR_LOTE:
        return valor
    return DEFECTO_EPISODIOS_POR_LOTE


class ControlDeLotes(Protocol):
    """Lo que `correr_por_lotes` necesita de quien la llama (`jobs.progreso`)."""

    episodios_por_lote: int
    raiz: str

    def hecho(self, lote_id: str) -> bool:
        """¿Este fragmento ya se termino (en este trabajo o en uno anterior)?"""

    def queda_tiempo(self, estimado_s: Optional[float]) -> bool:
        """¿Cabe otro fragmento que se estima tardara `estimado_s`?"""

    def registrar_lote(self, lote_id: str, numero: int, total: int, informe: dict,
                       segundos: float) -> None:
        """Deja el fragmento terminado como trabajo propio (y su marca)."""

    def progreso(self, estado: dict) -> None:
        """Publica el progreso (formato v1, `jobs.progreso`)."""


@dataclass(frozen=True)
class Lote:
    numero: int
    episodios: tuple
    fragmentos: tuple
    huella: str

    @property
    def con_texto(self) -> int:
        return sum(1 for e in self.episodios if (getattr(e, "text", None) or "").strip())


def _valor_hash(episodio: Any) -> str:
    h = getattr(episodio, "content_hash", None) or {}
    return str(h.get("value") if isinstance(h, dict) else h)


def partir(base: SourceRun, tamano: int) -> list:
    """Episodios contiguos en lotes de `tamano` episodios CON TEXTO.

    Los episodios sin texto viajan con el lote en curso (no cuestan LLM). Cada
    evidencia va con su episodio; una evidencia sin episodio conocido, con el
    primer lote (no se pierde ninguna).
    """
    tamano = max(1, int(tamano))
    grupos: list = []
    actual: list = []
    con_texto = 0
    for episodio in base.episodes:
        actual.append(episodio)
        if (getattr(episodio, "text", None) or "").strip():
            con_texto += 1
        if con_texto >= tamano:
            grupos.append(actual)
            actual, con_texto = [], 0
    if actual or not grupos:
        if grupos and not any((getattr(e, "text", None) or "").strip() for e in actual):
            grupos[-1].extend(actual)  # una cola sin texto no es un lote propio
        else:
            grupos.append(actual)
    de_episodio: dict = {}
    for f in base.fragments:
        de_episodio.setdefault(getattr(f, "episode_id", None), []).append(f)
    conocidos = {getattr(e, "episode_id", None) for e in base.episodes}
    huerfanos = [f for eid, fs in de_episodio.items() if eid not in conocidos for f in fs]
    lotes = []
    for i, grupo in enumerate(grupos, 1):
        frs = [f for e in grupo for f in de_episodio.get(getattr(e, "episode_id", None), ())]
        if i == 1:
            frs = huerfanos + frs
        huella = hashlib.sha256(
            "\n".join("%s:%s" % (getattr(e, "sequence", ""), _valor_hash(e))
                      for e in grupo).encode("utf-8")).hexdigest()[:10]
        lotes.append(Lote(i, tuple(grupo), tuple(frs), huella))
    return lotes


def id_de_lote(raiz: str, lote: Lote) -> str:
    """Identidad DETERMINISTA de un fragmento: raiz + numero + huella.

    Es la marca de hecho: el mismo documento reanudado da los mismos ids; si
    el contenido cambio, la huella cambia y el fragmento se vuelve a hacer.
    """
    return "%s-l%04d-%s" % (raiz, lote.numero, lote.huella)


class _CadenaDeUnLote(KnowledgePipeline):
    """La cadena de siempre, que arranca con los episodios YA normalizados."""

    def __init__(self, config: Any, base: SourceRun, lote: Lote) -> None:
        super().__init__(config)
        self._base = base
        self._lote = lote

    def normalize(self, case: SourceCase, run: SourceRun) -> None:
        base = self._base
        run.asset = base.asset
        run.episodes = list(self._lote.episodios)
        run.fragments = list(self._lote.fragmentos)
        run.normalization_report = dict(base.normalization_report)
        run.source = base.source
        run.page_images = base.page_images


def _acotar_contexto(contexto: dict) -> dict:
    """El contexto de documento, acotado por documento a lo mas reciente."""
    from ..extraction.semantic import MAX_DOCUMENT_MEMORY  # noqa: PLC0415

    return {
        clave: list(lista)[-MAX_DOCUMENT_MEMORY:]
        for clave, lista in (contexto or {}).items()
        if lista
    }


def _con_contexto_de_documento(cfg: Any, contexto: dict) -> Any:
    """`cfg` con el contexto de documento sembrado (si la config lo admite)."""
    import dataclasses  # noqa: PLC0415

    if dataclasses.is_dataclass(cfg) and any(
        f.name == "document_context" for f in dataclasses.fields(cfg)
    ):
        return dataclasses.replace(cfg, document_context=dict(contexto))
    return cfg


def recortados_para_el_modelo(episodios: Sequence[Any]) -> int:
    """Episodios cuyo texto pasa de lo que el prompt semantico envia al modelo.

    `ontology_prompt.render_prompt` recorta cada episodio a `DEFAULT_MAX_CHARS`
    (6000): el resto de ESE episodio no lo ve el LLM (el determinista si). Una
    pagina de OCR es UN episodio, asi que una pagina muy densa puede pasar del
    tope. Se CUENTA y se publica en el progreso, no se calla.
    """
    from ..extraction.ontology_prompt import DEFAULT_MAX_CHARS  # noqa: PLC0415

    return sum(1 for e in episodios if len(getattr(e, "text", None) or "") > DEFAULT_MAX_CHARS)


@dataclass
class _Cuenta:
    """Lo propuesto en ESTE intento, para el progreso."""

    entidades: int = 0
    relaciones: int = 0
    entidades_en_revision: int = 0
    segundos: list = field(default_factory=list)

    def sumar(self, informe: dict, segundos: float) -> None:
        t = informe.get("totals") or {}
        self.entidades += int(t.get("create_entity") or 0)
        self.entidades_en_revision += int(t.get("review_identity") or 0)
        self.relaciones += max(0, int(t.get("claims") or 0) - int(t.get("abstentions") or 0))
        self.segundos.append(float(segundos))


def correr_por_lotes(
    *,
    config: Any,
    case: SourceCase,
    control: ControlDeLotes,
    proposals_dir: Any,
    job_id: Optional[str],
    refrescar: Callable[[], tuple],
    informe: Callable[[Any, Sequence[dict], Any], dict],
    utc_now: Callable[[], str],
    reloj: Callable[[], float] = time.monotonic,
) -> dict:
    """Corre `case` por fragmentos. Devuelve el informe (agregado si hay varios).

    UN fragmento: el informe de siempre, con la identidad del trabajo. VARIOS:
    el agregado de los hechos en ESTE intento, con el bloque `por_lotes`.
    """
    base = SourceRun(source_id=case.source_id)
    KnowledgePipeline(config).normalize(case, base)
    lotes = partir(base, control.episodios_por_lote)
    total = len(lotes)
    raiz = control.raiz or job_id or case.source_id
    recortados = recortados_para_el_modelo(base.episodes)
    cuenta = _Cuenta()
    informes: list = []
    ids: list = []
    ya_hechos = 0
    parcial = False

    hechos_ids: set = set()
    # Lo que el extractor semantico ANCLO en fragmentos anteriores de ESTE
    # documento: viaja al siguiente como contexto (no como evidencia).
    contexto_documento: dict = {}

    def _id(lote: Lote) -> Optional[str]:
        return id_de_lote(raiz, lote) if total > 1 else job_id

    def _publicar(estado: str, ultimo: Optional[str] = None) -> None:
        hechos = ya_hechos + len(informes)
        episodios_hechos = sum(len(l.episodios) for l in lotes if _id(l) in hechos_ids)
        control.progreso({
            "estado": estado,
            "raiz": raiz,
            "fragmentos": {"hechos": hechos, "total": total,
                           "en_este_intento": len(informes)},
            "episodios": {"hechos": episodios_hechos, "total": len(base.episodes),
                          "recortados_para_el_modelo": recortados},
            "entidades": {"propuestas": cuenta.entidades,
                          "en_revision_de_identidad": cuenta.entidades_en_revision},
            "relaciones": {"propuestas": cuenta.relaciones},
            "segundos_por_fragmento": {
                "ultimo": round(cuenta.segundos[-1], 1) if cuenta.segundos else None,
                "medio": (round(sum(cuenta.segundos) / len(cuenta.segundos), 1)
                          if cuenta.segundos else None),
            },
            # Lo que ha costado el modelo en ESTE intento (`extraction.uso`).
            "uso_del_modelo": _sumado(informes, "uso_del_modelo"),
            "ultimo_fragmento": ultimo,
            "lote_ids": [id_de_lote(raiz, l) for l in lotes] if total > 1 else [],
        })

    if total > 1:
        for lote in lotes:
            lid = id_de_lote(raiz, lote)
            if control.hecho(lid):
                hechos_ids.add(lid)
        ya_hechos = len(hechos_ids)
    _publicar("EN_CURSO")

    for lote in lotes:
        lote_id = _id(lote)
        if total > 1 and lote_id in hechos_ids:
            continue
        estimado = max(cuenta.segundos) if cuenta.segundos else None
        if informes and not control.queda_tiempo(estimado):
            parcial = True
            break
        cfg, entidades_snap, vistas, lex = refrescar()
        if contexto_documento:
            cfg = _con_contexto_de_documento(cfg, contexto_documento)
        corrida = {"job_id": lote_id, "source_id": case.source_id,
                   "exported_at": utc_now()} if lote_id else None
        inicio = reloj()
        cadena = _CadenaDeUnLote(cfg, base, lote)
        resultado = cadena.run(
            [case], catalog_entities=entidades_snap,
            review_proposals_dir=proposals_dir, review_run=corrida)
        leer_contexto = getattr(cadena, "document_context", None)
        if callable(leer_contexto):
            contexto_documento = _acotar_contexto(leer_contexto())
        rep = informe(resultado, vistas, lex)
        segundos = reloj() - inicio
        cuenta.sumar(rep, segundos)
        if total == 1:
            informes.append(rep)
            hechos_ids.add(lote_id)
            _publicar("COMPLETO", lote_id)
            return rep
        control.registrar_lote(lote_id, lote.numero, total, rep, segundos)
        hechos_ids.add(lote_id)
        informes.append(_esencial(rep))
        ids.append(lote_id)
        _publicar("EN_CURSO", lote_id)

    estado = "PARCIAL" if (parcial or len(hechos_ids) < total) else "COMPLETO"
    _publicar(estado, ids[-1] if ids else None)
    agregado = agregar(informes, raiz=raiz)
    agregado["por_lotes"] = {
        "raiz": raiz,
        "total": total,
        "hechos": len(hechos_ids),
        "hechos_antes": ya_hechos,
        "en_este_intento": ids,
        "pendientes": total - len(hechos_ids),
        "estado": estado,
        "episodios_por_lote": control.episodios_por_lote,
        "recortados_para_el_modelo": recortados,
    }
    return agregado


#: Lo que se conserva de cada fragmento para el agregado (las listas enteras
#: de menciones, claims y plan no: ya estan en su paquete y en su trabajo).
_CLAVES_ESENCIALES = ("run", "totals", "carencias", "cola_de_revision", "recortes",
                      "normalization_report", "ocr", "origen_de_las_propuestas",
                      "revision", "apply_identity", "uso_del_modelo",
                      "diagnosticos_por_codigo")


def _esencial(informe: dict) -> dict:
    return {k: informe[k] for k in _CLAVES_ESENCIALES if k in informe}


def _sumar(a: Any, b: Any) -> Any:
    if isinstance(a, bool) or isinstance(b, bool):
        return a if b is None else b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a + b
    if isinstance(a, dict) and isinstance(b, dict):
        salida = dict(a)
        for k, v in b.items():
            salida[k] = _sumar(salida[k], v) if k in salida else v
        return salida
    return a if b is None else b


def _sumado(informes: Sequence[dict], clave: str) -> Optional[dict]:
    """El bloque de recuentos `clave`, sumado; `None` si ningun informe lo trae."""
    from ..extraction.uso import sumar_uso  # noqa: PLC0415

    salida: Optional[dict] = None
    for inf in informes:
        if isinstance(inf.get(clave), dict):
            salida = sumar_uso(salida or {}, inf[clave])
    return salida


def agregar(informes: Sequence[dict], *, raiz: str) -> dict:
    """El informe de VARIOS fragmentos, con la forma del de uno.

    * `totals`: sumas (y `decisions_by_outcome` por veredicto);
    * `carencias`: las de AUSENCIA solo si todos los fragmentos las declaran;
      el resto, la union;
    * `cola_de_revision`: propuestas sumadas, ids unidos, `job_ids` de cada
      fragmento; `None` solo si ningun fragmento exporto;
    * `origen_de_las_propuestas`: filas por proveedor/modelo/extractor, sumadas;
    * `uso_del_modelo` y `diagnosticos_por_codigo`: recuentos sumados;
    * lo demas (`run`, `normalization_report`, `ocr`): el del primero, que es
      el de la fuente entera (se normalizo una vez).
    """
    if not informes:
        return {"totals": {}, "carencias": [], "cola_de_revision": None,
                "run": {}, "normalization_report": {}}
    primero = informes[0]
    salida: dict = {k: primero[k] for k in ("run", "normalization_report", "ocr")
                    if k in primero}
    totales: dict = {}
    for inf in informes:
        totales = _sumar(totales, dict(inf.get("totals") or {}))
    salida["totals"] = totales

    por_codigo: dict = {}
    cuantas: dict = {}
    for inf in informes:
        vistos = set()
        for c in inf.get("carencias") or ():
            if not isinstance(c, dict):
                continue
            codigo = str(c.get("code") or "")
            por_codigo.setdefault(codigo, c)
            if codigo not in vistos:
                cuantas[codigo] = cuantas.get(codigo, 0) + 1
                vistos.add(codigo)
    salida["carencias"] = [
        c for codigo, c in por_codigo.items()
        if codigo not in CARENCIAS_DE_AUSENCIA or cuantas.get(codigo) == len(informes)
    ]

    colas = [inf.get("cola_de_revision") for inf in informes
             if isinstance(inf.get("cola_de_revision"), dict)]
    if colas:
        ids: list = []
        for cola in colas:
            for pid in cola.get("proposal_ids") or ():
                if pid not in ids:
                    ids.append(pid)
        salida["cola_de_revision"] = {
            "job_id": raiz,
            "job_ids": [c.get("job_id") for c in colas],
            "propuestas": sum(int(c.get("propuestas") or 0) for c in colas),
            "proposal_ids": ids,
            "paquete": colas[-1].get("paquete"),
            "workspace": colas[0].get("workspace"),
        }
    else:
        salida["cola_de_revision"] = None

    recortes = [inf["recortes"] for inf in informes if isinstance(inf.get("recortes"), dict)]
    if recortes:
        salida["recortes"] = {
            "guardados": sum(int(r.get("guardados") or 0) for r in recortes),
            "fuera_de_tope": sum(int(r.get("fuera_de_tope") or 0) for r in recortes),
        }

    for clave in ("uso_del_modelo", "diagnosticos_por_codigo"):
        sumado = _sumado(informes, clave)
        if sumado is not None:
            salida[clave] = sumado

    filas: dict = {}
    hay_origen = False
    for inf in informes:
        if "origen_de_las_propuestas" not in inf:
            continue
        hay_origen = True
        for fila in inf.get("origen_de_las_propuestas") or ():
            if not isinstance(fila, dict):
                continue
            clave = (fila.get("proveedor"), fila.get("modelo"), fila.get("extractor"))
            filas[clave] = (_sumar(filas[clave], dict(fila)) if clave in filas
                            else dict(fila))
    if hay_origen:
        salida["origen_de_las_propuestas"] = list(filas.values())

    revisiones = [inf["revision"] for inf in informes if isinstance(inf.get("revision"), dict)]
    if revisiones:
        salida["revision"] = {
            "pendientes": [p for r in revisiones for p in (r.get("pendientes") or ())],
            "promociones": [p for r in revisiones for p in (r.get("promociones") or ())],
        }
    return salida


__all__ = [
    "CARENCIAS_DE_AUSENCIA", "ControlDeLotes", "DEFECTO_EPISODIOS_POR_LOTE",
    "ENV_EPISODIOS_POR_LOTE", "Lote", "agregar", "correr_por_lotes",
    "episodios_por_lote", "id_de_lote", "partir", "recortados_para_el_modelo",
]
