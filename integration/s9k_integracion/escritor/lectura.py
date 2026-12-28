"""Del estado publicado a los DTO con los que se decide la visibilidad (para la regla
automática del escritor y para la lectura de B07).

- `contexto_lector` construye la cadena de ámbitos y sus niveles SIEMPRE desde el catálogo: no
  admite que se los den.
- `estado_elemento` lleva solo concesiones efectivas (`publicacion.concesiones_efectivas`).
- `apoyos_para` calcula qué evidencias sustentan una afirmación para ESE lector: las que el motor
  verificó juntas solo cuentan si las ve todas.
"""
from __future__ import annotations

import json
from typing import Callable, Container, Iterable, Mapping

from pydantic import ValidationError

from s9k_contrato.comun import AMBITOS_PARTICULARES, ElementoRef, Etiqueta, NivelAmbito, NivelVisibilidad, TipoElemento
from s9k_contrato.errores import CodigoError as C
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import (
    Concesion,
    ProcedenciaRevelacion,
    Revelacion,
    RevocacionConcesion,
    TipoBeneficiario,
    concesion_id,
    concesiones_efectivas,
)
from s9k_contrato.web import (
    AccesoBoveda,
    ApoyoEvidencia,
    ContextoLector,
    DecisionVisibilidad,
    EstadoElemento,
    Permiso,
    TopeSesion,
    decidir_visibilidad,
    mostrar_afirmacion,
)

from . import modelo as M
from .citas import DE_LA_REGLA, cerrado_por_alguien, cita_a_la_vista, encima_de
from .contexto import CIERRE_COPIADO, ETIQUETA_DE, SIN_VERLO, NoAplicable, ambito_ref, clave_elemento, ref_de
from .estado import Borrador, Registro
from .fundidas import cierres, sigue_aparte
from .niveles import (
    DE_UN_APOYO,
    Apoyo,
    a_su_manera,
    abre,
    apoyos_vistos,
    cerrado_siendo_una,
    como_el_que_lo_absorbio,
    como_la_ve,
    con_el_nivel_de,
    con_las_suyas,
    con_su_id,
    hasta_donde_abre,
    la_que_se_ensena,
    lo_dicho,
    lo_que_la_dice,
    los_que_abre,
    los_que_lee,
    palabras,
    rango,
    se_apoya,
    sostenida_para,
    su_acontecimiento,
    sus_apoyos,
)
from .ocultacion import libre
from .resolucion import ANULADA, RETIRADA, con_unidas, seguir


_RETIRADAS = ("retractada", ANULADA)


def cadena_del_catalogo(b: Borrador, ambito_id: str) -> tuple[list[str], dict[str, NivelAmbito]]:
    """Ancestros del ámbito (sin él) y nivel de cada uno, según el catálogo."""
    a = ambito_ref(b, ambito_id)
    if a is None:
        raise NoAplicable(C.AISLAMIENTO_AMBITO, "el ámbito no está registrado en el catálogo", ambito_id)
    niveles = {ambito_id: a.nivel}
    for i in a.cadena:
        padre = ambito_ref(b, i)
        if padre is None:
            raise NoAplicable(C.AISLAMIENTO_AMBITO, "la cadena del catálogo está rota", i)
        niveles[i] = padre.nivel
    return list(a.cadena), niveles


def contexto_lector(b: Borrador, ambito_activo_id: str, *, usuario_id: str | None, acceso_boveda: AccesoBoveda,
                    pertenencias: Iterable[str] = (), personaje_activo_id: str | None = None,
                    topes: Mapping[str, TopeSesion] | None = None, sesion_pedida: Mapping[str, int] | None = None,
                    permisos_por_ambito: Mapping[str, set[Permiso]] | None = None) -> ContextoLector:
    cadena, niveles = cadena_del_catalogo(b, ambito_activo_id)
    return ContextoLector(usuario_id=usuario_id, vault_id=b.vault_id, acceso_boveda=acceso_boveda,
                          pertenencias=list(pertenencias), ambito_activo_id=ambito_activo_id, cadena_ambitos=cadena,
                          niveles_ambito=niveles, personaje_activo_id=personaje_activo_id, topes=dict(topes or {}),
                          sesion_pedida=dict(sesion_pedida or {}), permisos_por_ambito=dict(permisos_por_ambito or {}))


def efectivas(b: Borrador, registros: Iterable[Registro]) -> list[Concesion]:
    """Concesiones efectivas entre las dadas, con toda la historia que las puede anular."""
    concesiones = [Concesion.model_validate_json(r["contenido"]) for r in registros]
    if not concesiones:
        return []
    ids = sorted({c.revelacion_id for c in concesiones})
    b.precargar(M.REVELACION, ids)
    propias = [r for r in (b.nodo(M.REVELACION, i) for i in ids) if r is not None]
    todas = {r["id"]: r for r in [*propias, *b.buscar(M.REVELACION, "base_id", {r["base_id"] for r in propias}),
                                  *b.buscar(M.REVELACION, "revoca_a", ids)]}
    revocaciones = [M.huella("revocacion", c.concesion_id) for c in concesiones]
    b.precargar(M.REVOCACION, revocaciones)
    rv = [RevocacionConcesion.model_validate_json(r["contenido"])
          for r in (b.nodo(M.REVOCACION, i) for i in revocaciones) if r is not None]
    # Dos series aparte (`revelaciones._identidad`) pueden decir lo mismo con otros registros: sus generaciones no se mezclan.
    serie_de = {i: r["base_id"] if r.get("aparte") else None for i, r in todas.items()}
    series: dict[str | None, list[Revelacion]] = {}
    for r in todas.values():                                 # lo que revoca a una va con ella
        series.setdefault(serie_de.get(r.get("revoca_a") or r["id"]), []).append(revelacion_de(r))
    suyas: dict[str | None, list[Concesion]] = {}
    for c in concesiones:
        suyas.setdefault(serie_de.get(c.revelacion_id), []).append(c)
    revocadas = {x.concesion_id: x for x in rv}
    vivas = {c.concesion_id for serie, cs in suyas.items() for c in concesiones_efectivas(
        cs, [revocadas[c.concesion_id] for c in cs if c.concesion_id in revocadas], revelaciones=series.get(serie, []))}
    return [c for c in concesiones if c.concesion_id in vivas]


def revelacion_de(r: Registro) -> Revelacion:
    """El estado vigente/corregida/revocada es del registro, y también el id (`revelaciones._identidad`); el resto no cambia nunca."""
    return Revelacion.model_validate_json(r["contenido"]).model_copy(update={"estado": r["estado"], "revelacion_id": r["id"]})


def la_abre(concesion: Registro, r: Registro) -> bool:
    """¿Es de ese registro la concesión del elemento? Dos registros pueden decir el mismo nombre, y quien lo reveló quizá solo veía uno. Si se
    pregunta por uno de sus apoyos, ¿no es más cerrado que lo que sostenía la pieza al revelarla?"""
    if concesion.get("registros") is not None and r["id"] not in concesion["registros"]:
        return False
    return DE_UN_APOYO not in r or abre(dict(x.split() for x in concesion.get("niveles") or ()).get(r["id"]), r[DE_UN_APOYO])


def abierta_por(b: Borrador, concesion: Registro, r: Registro) -> bool:
    """La suya o, de un lugar o una fecha, la de su acontecimiento: abre con él lo que no sea más cerrado que lo que se reveló, salvo que
    alguien haya decidido sobre ese lugar o esa fecha en concreto, o sobre los mismos de otro con el que era uno."""
    if concesion["elemento_clave"] == r["elemento_clave"]:
        return la_abre(concesion, r)
    base = su_acontecimiento(b, r) if libre(r) and not cierres(b, r) else None
    return base is not None and concesion["elemento_clave"] == base["elemento_clave"] and la_abre(
        concesion, {**base, DE_UN_APOYO: r.get(DE_UN_APOYO, r["nivel"])})


def concesiones_que_valen(b: Borrador, r: Registro, *, de: Container[str] | None = None) -> list[Concesion]:
    """ÚNICO sitio que dice qué concesiones abren hoy ese registro: las que siguen en pie (`efectivas`), son de él (`abierta_por`: de un lugar o
    una fecha, también la de su acontecimiento, tal como se guardó) y, si solo las dio la regla automática, no van contra lo que cerró una
    persona: ni la pieza por su nombre (`la_cerro_alguien`) ni las citas que la sostienen (`_le_queda_una_cita`). Lo que reveló una persona no
    se mira. `de`: solo las de esos beneficiarios (sus ids). Vale con lo que carga la web. `r`: el registro publicado, entero; con solo el id no
    basta. Si lo que hay en `b` son copias con otro nivel, tienen que llevar el suyo en `citas.NIVEL_DE_VERDAD`: si no, «denegado» parecería lo
    que cerró una persona."""
    base = su_acontecimiento(b, r)
    claves = [r["elemento_clave"], *([base["elemento_clave"]] if base is not None else [])]
    concesiones = efectivas(b, [c for c in b.buscar(M.CONCESION, "elemento_clave", claves)
                                if abierta_por(b, c, r) and (de is None or c["beneficiario_id"] in de)])
    de_la_regla = {c.concesion_id for c in concesiones if concedida_en(b, c) == DE_LA_REGLA}
    if not de_la_regla:
        return concesiones
    if la_cerro_alguien(b, r):
        return [c for c in concesiones if c.concesion_id not in de_la_regla]
    return [c for c in concesiones if c.concesion_id not in de_la_regla or _la_sostiene_aun(b, r, c)]


#: Lo que, si lo concedió la regla, deja de leerse cuando una persona cierra todas las citas que lo sostienen. Una entidad, no: se cierra a ella.
DE_SUS_CITAS = M.SE_ABREN


def _la_sostiene_aun(b: Borrador, r: Registro, c: Concesion) -> bool:
    if ETIQUETA_DE.get(c.elemento.tipo) not in DE_SUS_CITAS:
        return True
    abre_hasta = dict(x.split() for x in (b.nodo(M.CONCESION, c.concesion_id) or {}).get("niveles") or ())
    orden, es_personaje = c.desde_sesion_orden, c.beneficiario.tipo == TipoBeneficiario.personaje
    if orden is not None:                                    # con todo lo que ha llegado a saber desde entonces
        orden = max([orden, *(s["orden"] for s in b.buscar(M.SESION, "ambito_id", [c.ambito_id]))])
    ctx = perspectiva(b, c.ambito_id, None if es_personaje else c.beneficiario.id, c.beneficiario.id if es_personaje else None, orden)
    base = su_acontecimiento(b, r)
    hasta = abre_hasta.get(r["id"]) or (abre_hasta.get(base["id"]) if base is not None else None)
    return _le_queda_una_cita(b, r, hasta, lambda i: visible(b, M.EVIDENCIA, i, ctx))


def _le_queda_una_cita(b: Borrador, r: Registro, hasta: str | None, ve_cita: Callable[[str], bool]) -> bool:
    """Si una persona cerró alguna cita de las que lo sostienen (ella, su fragmento o su documento), ¿queda alguna fuente cuyas citas vea? Si no
    cerró ninguna, no hace falta. `hasta`: hasta dónde abre la concesión; lo que una fuente dice más cerrado no lo sostiene."""
    dichas = [(ids, propio) for ids, propio in lo_que_la_dice(b, r) if ids]
    suyas = [ids for ids, propio in dichas if hasta is None or propio is None or abre(hasta, [propio.value])] or [ids for ids, _ in dichas]

    def cerrada(i: str) -> bool:
        e = b.nodo(M.EVIDENCIA, i)
        return e is not None and any(map(cerrado_por_alguien, (e, *(x for _, x in encima_de(b, e)))))
    return not any(cerrada(i) for ids in suyas for i in ids) or any(all(map(ve_cita, ids)) for ids in suyas)


def perspectiva(b: Borrador, ambito_id: str, usuario: str | None, personaje: str | None, orden: int | None) -> ContextoLector:
    """La de alguien que juega en ese ámbito: lo que puede leer hasta esa sesión. `orden`: None, si no depende de ninguna."""
    cadena, niveles = cadena_del_catalogo(b, ambito_id)
    tope = TopeSesion(estado="no_aplica") if orden is None else TopeSesion(estado="valor", valor=orden)
    return contexto_lector(b, ambito_id, usuario_id=usuario or derive_id("usr", b.vault_id, "regla", personaje or ""),
                           acceso_boveda=AccesoBoveda.miembro, personaje_activo_id=personaje, topes={ambito_id: tope},
                           pertenencias=[i for i in (*cadena, ambito_id) if niveles[i] in AMBITOS_PARTICULARES])


def estado_de(b: Borrador, r: Registro) -> EstadoElemento:
    ambito, ref = ambito_ref(b, r["ambito_id"]), ref_de(r)
    return EstadoElemento(
        elemento=ref, vault_id=b.vault_id, ambito_id=r["ambito_id"],
        nivel_ambito=ambito.nivel if ambito else None, nivel=NivelVisibilidad(r["nivel"]),
        concesiones=[c if c.elemento == ref else c.model_copy(update={      # la de su acontecimiento, como si fuera suya
            "elemento": ref, "concesion_id": concesion_id(c.revelacion_id, ref, c.beneficiario)}) for c in concesiones_que_valen(b, r)],
        eje_sesiones=r["ambito_id"] if b.buscar(M.SESION, "ambito_id", [r["ambito_id"]]) else None,
        niveles_origen=r.get("niveles_origen"))


def la_cerro_alguien(b: Borrador, r: Registro) -> bool:
    """¿Cerró una persona esta pieza por su nombre? También si cerró otra que hoy es la misma (un hecho o una equivalencia de los que una es
    parte, si no se quedó aparte) o la entidad de la que habla, antes de que se fundiera con otra. Lo que está cerrado así no lo concede la
    regla automática, y lo que ya concedió deja de leerse; lo que reveló una persona, no (`citas`). De que se cierren solo las citas
    que la sostienen se ocupa `_le_queda_una_cita`. De un acontecimiento, también lo que se cerró nombrando a otro con el que era uno; y de un
    lugar o una fecha sobre los que nadie ha decidido, lo que se cerró de su acontecimiento."""
    etiqueta = ETIQUETA_DE.get(ref_de(r).tipo)
    suya = (b.nodo(etiqueta, r["id"]) if etiqueta else None) or r      # `r` puede ser una copia con el nivel de uno de sus apoyos
    mismas: dict[str, Registro] = {}
    quedan = [suya]
    while quedan:
        x = quedan.pop()
        if x["id"] in mismas:
            continue
        mismas[x["id"]] = x
        if etiqueta == M.AFIRMACION:
            quedan += [u for u in b.buscar(M.AFIRMACION, "unida_a", [x["id"]]) if u["estado"] == "unida" and not u.get("union_aparte")]
            if x["estado"] == "unida" and not x.get("union_aparte"):
                quedan.append(b.nodo(M.AFIRMACION, x["unida_a"]))                                      # type: ignore[arg-type]
        elif etiqueta == M.EQUIVALENCIA:
            quedan += [q for q, camino in con_las_suyas(b, x) if not any(p.get("union_aparte") for p in camino)]
    if etiqueta == M.EVENTO:
        base = su_acontecimiento(b, suya) if libre(suya) else None
        if cerrado_siendo_una(b, suya) or (base is not None and la_cerro_alguien(b, base)):
            return True
    absorbidas = [b.nodo(M.ENTIDAD, i.split()[0]) for x in mismas.values() for i in x.get("fundida_con") or []]
    return any(map(cerrado_por_alguien, mismas.values())) or any(
        e is not None and e["estado"] == "fusionada" and cerrado_por_alguien(e) for e in absorbidas)


def registros_del_elemento(b: Borrador, e: ElementoRef) -> list[Registro]:
    """Registros vigentes de un elemento (un nombre o una descripción puede tener uno por ámbito)."""
    etiqueta = ETIQUETA_DE.get(e.tipo)
    if etiqueta is None:
        return []
    if etiqueta in (M.NOMBRE, M.DESCRIPCION):
        rs = b.buscar(etiqueta, "elemento_clave", [clave_elemento(e)])
    else:
        r = b.nodo(etiqueta, e.id)
        rs = [r] if r is not None else []
    return [r for r in rs if r["estado"] in ("vigente", "reemplazada")]


def registros_propuestos(b: Borrador, p: Registro, e: ElementoRef) -> list[Registro]:
    """Los de un elemento de una propuesta. Varias descripciones comparten id de contrato: solo la que dio la fuente que lo propone."""
    rs = registros_del_elemento(b, e)
    return [r for r in rs if r["id"] in p["registros"]] if e.tipo == TipoElemento.descripcion and p.get("registros") is not None else rs


def avisos_para(b: Borrador, ctx: ContextoLector) -> list[Registro]:
    """Avisos de clasificación pendientes. Un aviso revela que existe otra fuente: solo lo ve quien puede
    clasificar y ver LOS DOS niveles, con la regla de la cuarentena de `decidir_visibilidad`, y además alcanza el
    ámbito de esa fuente: quien dirige otra partida no se entera. Y con las citas que ve de esa fuente: si desde entonces se le han
    cerrado todas, tampoco el aviso."""
    N = NivelVisibilidad
    res = []
    for a in b.buscar(M.AVISO, "ambito_id", ctx.cadena()):
        de_que = [b.nodo(e, i)["estado"] for e, ids in ((M.EVIDENCIA, a["evidencias"]), (M.FRAGMENTO, a.get("elementos"))) for i in ids or []]
        if de_que and all(estado == RETIRADA for estado in de_que):
            continue
        if a["clase"] == SIN_VERLO and not all(             # habla de piezas concretas: además, hay que verlas
                (r := b.nodo(*x.split())) is not None and decidir_visibilidad(estado_de(b, r), ctx).visible for x in a["afectados"]):
            continue
        # Dice los dos lugares, o las dos fechas: hay que ver los dos, con el nivel que tengan hoy.
        if a["clase"] == "contradiccion" and not all(_ve_evento(b, b.nodo(M.EVENTO, i), ctx) for i in a["registros"]):      # type: ignore[arg-type]
            continue
        if a.get("junto_a") and not _veia_el_otro(b, a["junto_a"], ctx):
            continue
        if a["clase"] == CIERRE_COPIADO and not _ve_lo_copiado(b, a, ctx):
            continue
        ambito = ambito_ref(b, a["ambito_id"])
        estado = EstadoElemento(elemento=ref_de(a), vault_id=b.vault_id, ambito_id=a["ambito_id"],
                                nivel_ambito=ambito.nivel if ambito else None, nivel=N.pendiente_clasificacion,
                                niveles_origen=[N(a["nivel_publicado"]), N(a["nivel_fuente"])])
        if a["estado"] == "pendiente" and a["ambito_fuente"] in ctx.cadena() and decidir_visibilidad(estado, ctx).visible:
            citas = _citas_del_aviso(b, a, ctx)
            if citas or not a["evidencias"]:
                res.append({**a, "evidencias": citas})
    return res


def _veia_el_otro(b: Borrador, junto_a: str, ctx: ContextoLector) -> bool:
    """El aviso dice que dos hechos son el mismo: también hay que ver, como estaba y con alguna de sus fuentes, el que la orden cerró o
    retiró. Las del que se quedó aparte cuelgan hoy de él, pero quien solo ve esas no sabe que lo diga nadie más."""
    ident, nivel = junto_a.split()
    r = {**b.nodo(M.AFIRMACION, ident), "nivel": nivel, "niveles_origen": [nivel]}                    # type: ignore[dict-item]
    return r["estado"] != ANULADA and _alcanza_una_fuente(b, r, ctx) and (
        concedida(b, r, ctx) or any(not a.aparte for a in _vistos(b, r, ctx)))


def _citas_del_aviso(b: Borrador, a: Registro, ctx: ContextoLector) -> list[str]:
    """Si dice de dónde sale lo que se sabe de una pieza, las que ve de ella; si dos datos se contradicen, las del que propone."""
    if a["clase"] not in ("nivel", "contradiccion"):
        return a["evidencias"]
    etiqueta = ETIQUETA_DE[TipoElemento(a["elemento_clave"].split("|")[0])]
    r = b.nodo(M.EVENTO, a["registros"][1]) if a["clase"] == "contradiccion" else (
        b.nodo(etiqueta, a.get("registro_id")) if etiqueta in M.CON_APOYOS else None)
    suyas = None if r is None else set(evidencias_para(b, r, ctx))
    return [i for i in a["evidencias"] if (visible(b, M.EVIDENCIA, i, ctx) if suyas is None else i in suyas)]


def de_version(fragmento: Registro, source_hash: str, revision: int | None) -> bool:
    """Una versión es su contenido Y su revisión: un documento que vuelve a un contenido anterior (A→B→A) es otra
    versión, y lo leído de la primera no la completa. Sin revisión (cita de un lote 1.1.0 sin fragmentos), el contenido."""
    return fragmento["source_hash"] == source_hash and fragmento.get("revision_documento") in (None, revision)


def version_completa(b: Borrador, documento: Registro) -> bool:
    """¿Están confirmados todos los fragmentos de la versión publicada del documento?"""
    total = documento.get("fragmentos_total")
    confirmados = {f.get("secuencia") for f in b.buscar(M.FRAGMENTO, "document_id", [documento["id"]])
                   if f["confirmado"] and de_version(f, documento["source_hash"], documento["revision"])}
    return bool(total) and len(confirmados) >= total


def sostenida(b: Borrador, apoyos: Iterable[Registro]) -> bool:
    """¿Algún apoyo es de la versión publicada de su documento, o de la última si es más restrictiva (que cuenta como
    otra fuente y no retira nada)?"""
    def vale(a: Registro) -> bool:
        d = b.nodo(M.DOCUMENTO, a["document_id"])
        if d is None:
            return True
        if d["estado"] == RETIRADA or a["source_hash"] not in (d["source_hash"], d.get("ultimo_hash")):
            return False
        f = b.nodo(M.FRAGMENTO, b.nodo(M.EVIDENCIA, a["evidencia_id"])["chunk_id"])      # type: ignore[index]
        return de_version(f, d["source_hash"], d["revision"]) or (                        # type: ignore[arg-type]
            bool(d.get("ultimo_hash")) and de_version(f, d["ultimo_hash"], d["ultima_revision"]))   # type: ignore[arg-type]
    # Los últimos, primero: casi siempre basta con uno, y es el que ya se tiene leído.
    return any(vale(a) for a in sorted(apoyos, key=lambda a: a.get("revision") or 0, reverse=True))


def estado_para(b: Borrador, afirmacion_id: str, ctx: ContextoLector) -> str:
    """`vigente` o `reemplazada` según las citas que ve ESTE lector: si a lo que conoce solo lo mantiene
    vigente una fuente que no ve, mostrarlo vigente delataría esa fuente. Lo mismo con `unida`: quien conserva una
    afirmación por su concesión no se entera de que otra la absorbió."""
    r = b.nodo(M.AFIRMACION, afirmacion_id)
    unida = r["estado"] == "unida"
    if (seguir(b, r) if unida else r)["estado"] != "vigente":
        return seguir(b, r)["estado"]
    vistos = {a.registro for a in _vistos(b, r, ctx)}
    suyos = [a for a in sus_apoyos(b, r) if a["id"] in vistos]
    if not suyos or sostenida(b, suyos):
        return "vigente"
    documentos = [b.nodo(M.DOCUMENTO, a["document_id"]) for a in suyos]
    completa = any(version_completa(b, d) and afirmacion_id not in (d.get("en_revision") or []) for d in documentos)
    return "reemplazada" if completa else "vigente"


def visible(b: Borrador, etiqueta: str, ident: str, ctx: ContextoLector) -> bool:
    """¿Se le devuelve ese registro a este lector? Una entidad, solo si ve además alguno de sus nombres: sin él, el
    registro solo le diría que otra fuente u otra partida habla de algo que no conoce."""
    return _alcanza(b, etiqueta, ident, ctx) and (
        etiqueta != M.ENTIDAD or any(_alcanza(b, M.NOMBRE, n["id"], ctx) for n in b.buscar(M.NOMBRE, "titular_id", [ident])))


def concedida(b: Borrador, r: Registro, ctx: ContextoLector) -> bool:
    """¿Se lo reveló alguien? Con sesión o sin ella, y aunque además alcance la pieza por su nivel: lo revelado no exige ver sus citas."""
    estado = estado_de(b, r)
    return bool(estado.concesiones) and decidir_visibilidad(estado, ctx).visible and decidir_visibilidad(
        estado.model_copy(update={"nivel": NivelVisibilidad.usuario}), ctx).visible        # ese solo lo abre una concesión


def _concesiones_de(b: Borrador, r: Registro, lectores: Iterable[ContextoLector]) -> list[Concesion]:
    """Las que, cada una por sí sola, se la abren a alguno de ellos."""
    estado, lectores = estado_de(b, r).model_copy(update={"nivel": NivelVisibilidad.usuario}), list(lectores)      # ese solo lo abre ella
    return [c for c in estado.concesiones
            if any(decidir_visibilidad(estado.model_copy(update={"concesiones": [c]}), x).visible for x in lectores)]


def revelada_en(b: Borrador, r: Registro, lectores: Iterable[ContextoLector]) -> int | None:
    """La revisión en que una persona se lo reveló a alguno de ellos, la última vez (`citas.cita_a_la_vista`)."""
    return max((concedida_en(b, c) for c in _concesiones_de(b, r, lectores)), default=None)


def concedida_en(b: Borrador, c: Concesion) -> int:
    """La última vez que una persona ordenó esa revelación: al concederla o al repetirla (`revelaciones.aplicar`). 0, si no consta;
    `DE_LA_REGLA`, si solo la concedió la regla automática."""
    de, suya = b.nodo(M.REVELACION, c.revelacion_id) or {}, b.nodo(M.CONCESION, c.concesion_id) or {}
    if de.get("repetida_en"):
        return de["repetida_en"]
    return DE_LA_REGLA if de.get("procedencia") == ProcedenciaRevelacion.regla_sesion_compartida.value else suya.get("revision") or 0


def documento_de_la_cita(b: Borrador, evidencia_id: str, ctx: ContextoLector) -> Registro | None:
    """El documento de una cita que ve este lector, si también ve el documento. None: la cita se enseña sin título, ruta, página, número de
    páginas, posición ni enlace, y sin decir que falta algo: no debe saber que el documento tiene partes que no ve."""
    e = b.nodo(M.EVIDENCIA, evidencia_id)
    if e is None or not visible(b, M.EVIDENCIA, evidencia_id, ctx) or not visible(b, M.DOCUMENTO, e["document_id"], ctx):
        return None
    return b.nodo(M.DOCUMENTO, e["document_id"])


def solo_por_revelado(b: Borrador, etiqueta: str, r: Registro, ctx: ContextoLector) -> bool:
    """¿La lee, y únicamente porque se la revelaron: ni por su nivel, ni por ninguna cita que vea?"""
    lee = ver_afirmacion(b, r["id"], ctx).visible if etiqueta == M.AFIRMACION else visible(b, etiqueta, r["id"], ctx)
    if not lee or not concedida(b, r, ctx):
        return False
    # Si es parte de otro, también lo cierra lo que se decidió de aquel.
    por_si = all(decidir_visibilidad(estado_de(b, x).model_copy(update={"concesiones": []}), ctx).visible
                 for x in (r, *(como_el_que_lo_absorbio(b, r) if etiqueta == M.AFIRMACION else ())))
    return not por_si or (se_apoya(b, r) and not evidencias_para(b, r, ctx))


def _alcanza(b: Borrador, etiqueta: str, ident: str, ctx: ContextoLector) -> bool:
    """Sin mirar si la entidad tiene nombre: para no quitarle a nadie lo que dicen SUS fuentes de una que ya no lo tiene."""
    r = b.nodo(etiqueta, ident)
    if r is None or r["estado"] not in ("vigente", "reemplazada"):
        return False
    if etiqueta == M.EVIDENCIA:
        return cita_a_la_vista(b, r, lambda x: decidir_visibilidad(estado_de(b, x), ctx).visible, lambda e: revelada_en(b, e, [ctx]))
    decision = decidir_visibilidad(estado_de(b, r), ctx)
    revelado = concedida(b, r, ctx)
    if etiqueta in M.CON_APOYOS:
        if not all(_alcanza(b, M.ENTIDAD, i, ctx) for i in r.get("entidades") or ()):
            return False
        if not revelado:                                     # la ve quien ve alguno de sus apoyos, con sus citas
            return sostenida_para(b, r, lambda x: decidir_visibilidad(estado_de(b, x), ctx).visible, lambda i: visible(b, M.EVIDENCIA, i, ctx))
    # De un nombre no basta ver la cita que queda: tiene que ver lo que dice con ella.
    return decision.visible and con_fuente(b, r, lambda e: e["id"] in evidencias_para(b, r, ctx) if r.get("aportes") else visible(
        b, M.EVIDENCIA, e["id"], ctx), revelado=revelado)


def _veria(b: Borrador, r: Registro, ctx: ContextoLector) -> bool:
    """¿Vería esa equivalencia o ese hecho, si no lo hubieran retirado?"""
    return r["estado"] not in (ANULADA, "unida") and _alcanza_una_fuente(b, r, ctx)


def _alcanza_una_fuente(b: Borrador, r: Registro, ctx: ContextoLector) -> bool:
    de = r["entidades"] if "entidades" in r else [i for i in r["referidos"] if b.nodo(M.ENTIDAD, i) is not None]
    return all(_alcanza(b, M.ENTIDAD, i, ctx) for i in de) and (concedida(b, r, ctx) or sostenida_para(
        b, r, lambda x: decidir_visibilidad(estado_de(b, x), ctx).visible, lambda i: visible(b, M.EVIDENCIA, i, ctx)))


def _ve_lo_copiado(b: Borrador, a: Registro, ctx: ContextoLector) -> bool:
    """La pieza que quedó cerrada o retirada por lo que se decidió sobre otra: la vería, aunque se retirara o se denegara. Denegada, con el
    nivel que dice el aviso: el que tenía, o el que se le puso a la otra siendo una. Y sigue siendo así."""
    etiqueta = ETIQUETA_DE[TipoElemento(a["elemento_clave"].split("|")[0])]
    r = b.nodo(etiqueta, a["registro_id"])
    if etiqueta != M.EVENTO and r["nivel"] == NivelVisibilidad.denegado.value:                        # type: ignore[index]
        r = {**r, "nivel": a["nivel_publicado"], "niveles_origen": [a["nivel_publicado"]]}            # type: ignore[dict-item]
    if etiqueta in (M.EQUIVALENCIA, M.AFIRMACION):
        return _veria(b, r, ctx)                                                                      # type: ignore[arg-type]
    if etiqueta == M.EVENTO:
        return _ve_evento(b, r, ctx) and any(                                                         # type: ignore[arg-type]
            c.orden == a["correccion_id"] and sigue_aparte(b, r, c) for c in cierres(b, r))           # type: ignore[arg-type]
    return r["estado"] in ("vigente", "retractada") and decidir_visibilidad(estado_de(b, r), ctx).visible and any(      # type: ignore[index,arg-type]
        _alcanza(b, M.NOMBRE, n["id"], ctx) for n in b.buscar(M.NOMBRE, "titular_id", [r["id"]]))      # type: ignore[index]


def con_fuente(b: Borrador, r: Registro, ve: Callable[[Registro], bool], *, revelado: bool = False) -> bool:
    """Si alguna de sus citas es de una fuente retirada, hace falta ver otra: que siguiera a la vista sin ninguna
    delataría que lo dice una fuente que este lector no ve. Lo revelado se ve mientras le quede alguna fuente."""
    citas = [e for i in r.get("evidencias") or [] if (e := b.nodo(M.EVIDENCIA, i)) is not None]
    quedan = [e for e in citas if e["estado"] != RETIRADA]
    return len(quedan) == len(citas) or (bool(quedan) and revelado) or any(ve(e) for e in quedan)


def evidencias_para(b: Borrador, r: Registro, ctx: ContextoLector) -> list[str]:
    """Citas de un elemento que ve este lector: la lista completa delataría cuántas fuentes no ve."""
    citas = dict.fromkeys(i for a in _vistos(b, r, ctx) for i in a.citas)
    return sorted(citas) if se_apoya(b, r) else list(citas)


def descripciones_para(b: Borrador, entidad_id: str, ctx: ContextoLector) -> list[Registro]:
    """Todas las que ve este lector, primero la que se le enseña donde solo cabe una."""
    quedan, res = [r for r in b.buscar(M.DESCRIPCION, "titular_id", [entidad_id]) if visible(b, M.DESCRIPCION, r["id"], ctx)], []
    def la_ve(r: Registro) -> Registro | None:
        return como_la_ve(b, r, lambda x: decidir_visibilidad(estado_de(b, x), ctx).visible, lambda i: visible(b, M.EVIDENCIA, i, ctx))
    while (r := la_que_se_ensena(quedan, ctx.cadena(), la_ve)) is not None:
        quedan.remove(r)
        res.append(r)
    return res


#: Lo que se da en lugar de un tipo que este lector no puede conocer.
TIPO_NEUTRO = Etiqueta(code="entidad", label_es="entidad")


def tipo_visible(entidad: Registro, ve: Callable[[str], bool]) -> Etiqueta:
    """El tipo («organización criminal») dice tanto como un hecho. El lote no declara de qué cita sale, así que hace falta ver
    TODAS las que traía la entidad en alguno de los lotes que se lo dieron. El que puso una persona se da con la entidad."""
    apoyos = [a.split() for a in entidad.get("tipo_apoyos") or [" ".join(entidad.get("evidencias") or [])]]
    if entidad.get("tipo_humano") or any(citas and all(ve(i) for i in citas) for citas in apoyos):
        return Etiqueta(code=entidad["tipo_codigo"], label_es=entidad["tipo_es"])
    return TIPO_NEUTRO


def tipo_para(b: Borrador, entidad: Registro, ctx: ContextoLector) -> Etiqueta:
    return tipo_visible(entidad, lambda i: visible(b, M.EVIDENCIA, i, ctx))


def nombres_para(b: Borrador, titular_id: str, ctx: ContextoLector) -> list[Registro]:
    """Nombres visibles, el preferido primero. `preferido` se decide ENTRE LOS VISIBLES: que el único nombre que ve
    un lector no fuera el preferido delataría que hay otro."""
    cadena = ctx.cadena()
    rs = [r for r in b.buscar(M.NOMBRE, "titular_id", [titular_id]) if visible(b, M.NOMBRE, r["id"], ctx)]
    rs.sort(key=lambda r: (not r.get("preferido"), -cadena.index(r["ambito_id"]), r["clase"] != "nombre", r["texto"], r["id"]))
    return [{**r, "preferido": n == 0, "evidencias": evidencias_para(b, r, ctx)} for n, r in enumerate(rs)]


def eventos_para(b: Borrador, entidad_id: str, ctx: ContextoLector) -> list[Registro]:
    """El evento y, aparte, su lugar y su fecha, cada uno por las fuentes que lo dicen y sin lo que remita a algo que este lector no
    ve. Si dos fuentes no coinciden, los dos."""
    return [{**r, "evidencias": evidencias_para(b, r, ctx)} for r in b.buscar(M.EVENTO, "entidad_id", [entidad_id])
            if _ve_evento(b, r, ctx)]


def _ve_evento(b: Borrador, r: Registro, ctx: ContextoLector) -> bool:
    def ve(i: str) -> bool:
        return ver_afirmacion(b, i, ctx).visible if b.nodo(M.AFIRMACION, i) is not None else _alcanza(b, M.ENTIDAD, i, ctx)
    return visible(b, M.EVENTO, r["id"], ctx) and all(ve(i) for i in r["referidos"])


def _vistos(b: Borrador, r: Registro, ctx: ContextoLector) -> list[Apoyo]:
    return apoyos_vistos(b, r, lambda x: decidir_visibilidad(estado_de(b, x), ctx).visible, lambda i: visible(b, M.EVIDENCIA, i, ctx))


def palabras_reveladas(b: Borrador, r: Registro, lectores: Iterable[ContextoLector]) -> str | None:
    """Con qué palabras se le reveló a alguno de ellos ese hecho, según lo que hoy dice el hecho (alguien puede haberlo editado o fundido sus
    entidades). Si se le reveló varias veces, las de la fuente menos cerrada de las que se abrieron. None: no se le reveló, o no consta con
    cuáles."""
    dichas = []
    for c in _concesiones_de(b, r, lectores):
        n = b.nodo(M.CONCESION, c.concesion_id) or {}
        if n.get("palabras"):
            abierto = dict(x.split() for x in n.get("niveles") or ()).get(r["id"])
            dichas.append((rango(abierto or NivelVisibilidad.denegado.value), n["palabras"]))
    if not dichas:
        return None
    try:
        return con_su_id(a_su_manera(min(dichas)[1], json.loads(r["contenido"]), r["ambito_id"], r.get("nota_de")), r["id"])
    except ValidationError:                                  # hoy ya no se puede decir así: como si no constaran
        return None


def texto_para(b: Borrador, afirmacion_id: str, ctx: ContextoLector) -> str | None:
    """ÚNICA función que dice con qué palabras se le enseña un hecho a este lector: su contenido (`Claim`), dicho por una fuente que ve;
    primero, las palabras que puso una persona en alguna de esas. Si se le reveló y no ve ninguna de sus citas, las que se guardaron entonces.
    None: no consta ninguna que pueda leer (se reveló con una versión anterior del escritor), y no se le enseña texto: hay que volver a
    revelarlo. Las de la pieza (`contenido`, `predicado_es`) nunca: pueden ser de una fuente que no ve."""
    r = b.nodo(M.AFIRMACION, afirmacion_id)
    suyos = los_que_lee(b, r, lambda x: decidir_visibilidad(estado_de(b, x), ctx).visible,           # type: ignore[arg-type]
                        lambda i: visible(b, M.EVIDENCIA, i, ctx))
    contenido = palabras(b, r, suyos) or palabras_reveladas(b, r, [ctx])                             # type: ignore[arg-type]
    return con_su_id(contenido, afirmacion_id) if contenido is not None else None


def apoyos_para(b: Borrador, afirmacion_id: str, ctx: ContextoLector, vistos: Iterable[Apoyo] | None = None) -> list[ApoyoEvidencia]:
    """Apoyos de una afirmación (o, si está `unida_a` otra, los de su origen). Solo la sustentan los que ve enteros (`niveles`)."""
    r = b.nodo(M.AFIRMACION, afirmacion_id)
    if r is None:
        return []
    enteros = {a.registro for a in (_vistos(b, r, ctx) if vistos is None else vistos)}
    res = []
    for a in sus_apoyos(b, r):
        res.append(ApoyoEvidencia(evidence_id=a["evidencia_id"], estado=estado_de(b, b.nodo(M.EVIDENCIA, a["evidencia_id"])),
                                  anclada=a["anclada"],
                                  sustenta=a["sustenta"] and a["id"] in enteros))
    return res


def esta_retirada(b: Borrador, r: Registro) -> bool:
    """¿Se retiró, ella o aquella de la que hoy es parte? Dicen lo mismo, y lo que se retira o se deniega de una no se lee por la otra, tampoco
    si se reveló. Si se quedó aparte, solo si quien lo decidió lo veía: consta por su id (`fundidas.anotar`)."""
    while r["estado"] == "unida" and not r.get("union_aparte"):
        r = b.nodo(M.AFIRMACION, r["unida_a"])                                                        # type: ignore[assignment]
        if r["nivel"] == NivelVisibilidad.denegado.value and not libre(r):
            return True
    if r["estado"] == "unida":
        return any(c.directa and c.nivel in (None, NivelVisibilidad.denegado) for c in cierres(b, r))
    return r["estado"] in _RETIRADAS


def ver_afirmacion(b: Borrador, afirmacion_id: str, ctx: ContextoLector) -> DecisionVisibilidad:
    """`mostrar_afirmacion` con el estado publicado: la usa B07 para cada afirmación."""
    r = b.nodo(M.AFIRMACION, afirmacion_id)
    if r is None or esta_retirada(b, r):
        return DecisionVisibilidad(visible=False, motivo="no_publicada")

    def entidad(i: str | None) -> EstadoElemento | None:
        x = b.nodo(M.ENTIDAD, i)
        return estado_de(b, x) if x is not None and x["estado"] == "vigente" else None

    sujeto, objeto = entidad(r["sujeto_id"]), entidad(r.get("objeto_id"))
    if sujeto is None or (r.get("objeto_id") and objeto is None):
        return DecisionVisibilidad(visible=False, motivo="extremo_no_publicado")
    referidos: dict[str, EstadoElemento | None] = {}
    for i in set(r["referidos"]) - {r["sujeto_id"], r.get("objeto_id")}:
        af = b.nodo(M.AFIRMACION, i)
        referidos[i] = estado_de(b, con_el_nivel_de(af, _vistos(b, af, ctx)) or af) \
            if af is not None and af["estado"] not in _RETIRADAS else entidad(i)
    vistos = _vistos(b, r, ctx)                              # con el nivel de la fuente que ve; el de la pieza puede ser el de otra
    return mostrar_afirmacion(estado_de(b, con_el_nivel_de(r, vistos) or r), sujeto, objeto, apoyos_para(b, afirmacion_id, ctx, vistos), ctx,
                              referidos=referidos)


def afirmacion_para(b: Borrador, afirmacion_id: str, ctx: ContextoLector) -> str | None:
    """La afirmación con que este lector ve lo publicado como `afirmacion_id`: la que la absorbió o, si no la ve, la
    suya por concesión."""
    r = b.nodo(M.AFIRMACION, afirmacion_id)
    return next((i for i in (seguir(b, r)["id"], afirmacion_id) if ver_afirmacion(b, i, ctx).visible), None) if r else None


def participantes_para(b: Borrador, evento_id: str, ctx: ContextoLector) -> list[Registro]:
    """Participantes de un evento visible: hace falta ver a la entidad, la afirmación y, de alguna fuente que la coloque en el evento, el
    apoyo con el que lo dice (`niveles.lo_dicho`): que se vea su cita no basta. Con las palabras de esas. Uno por entidad, papel y
    afirmación."""
    res: dict[tuple[str, str, str], Registro] = {}
    for p in b.buscar(M.PARTICIPACION, "evento_id", [evento_id]):
        que = afirmacion_para(b, p["afirmacion_id"], ctx)
        if que is None or not _alcanza(b, M.ENTIDAD, p["entidad_id"], ctx):
            continue
        citas, rol = lo_dicho(p, [_vistos(b, b.nodo(M.AFIRMACION, que), ctx)])                         # type: ignore[arg-type]
        if not citas:
            continue
        clave = (p["entidad_id"], p["rol_codigo"], que)
        previas, roles = (res[clave]["evidencias"], [res[clave]["rol_es"]]) if clave in res else ([], [])
        res[clave] = {**p, "afirmacion_id": que, "evidencias": sorted({*previas, *citas}), "rol_es": min([*roles, rol or p["rol_codigo"]]),
                      "dicho_por": None}
    return [res[k] for k in sorted(res)]


def contradicciones_para(b: Borrador, afirmacion_id: str, ctx: ContextoLector) -> list[Registro]:
    """Las de una afirmación visible, solo si se ven TODAS las contrapuestas y, de alguna fuente que las contraponga, los apoyos con los que
    dice cada una. Con las palabras de esa."""
    res = []
    for r in b.buscar(M.CONTRADICCION, "afirmaciones", con_unidas(b, [afirmacion_id])):
        ids = [i for x in r["afirmaciones"] if (i := afirmacion_para(b, x, ctx)) is not None]
        if len(ids) < len(r["afirmaciones"]) or len(set(ids)) < 2:
            continue
        citas, nota = lo_dicho(r, [_vistos(b, b.nodo(M.AFIRMACION, i), ctx) for i in ids])             # type: ignore[arg-type]
        if citas:
            res.append({**r, "afirmaciones": sorted(set(ids)), "evidencias": citas, "nota_es": nota, "dicho_por": None})
    return res


def cierre_visible(b: Borrador, elementos: Iterable[ElementoRef], ctx: ContextoLector) -> bool:
    """§5.6.3, condición 6: todo lo necesario para mostrar los elementos (extremos, un nombre de cada
    entidad y una evidencia que sustente) YA es visible para este lector o está entre los elementos.
    Nada se añade a la revelación: si falta algo, no se aplica."""
    elementos = list(elementos)
    incluidos = {clave_elemento(e) for e in elementos}
    T = TipoElemento

    def ve(r: Registro | None) -> bool:
        return r is not None and r["estado"] in ("vigente", "reemplazada") and (
            r["elemento_clave"] in incluidos or decidir_visibilidad(estado_de(b, r), ctx).visible) and \
            con_fuente(b, r, lambda e: visible(b, M.EVIDENCIA, e["id"], ctx))

    def ve_cita(i: str) -> bool:
        """También la que se va a conceder: la regla no abre lo que una persona cerró encima de ella (`citas`)."""
        e = b.nodo(M.EVIDENCIA, i)
        if e is None or e["elemento_clave"] not in incluidos:
            return visible(b, M.EVIDENCIA, i, ctx)
        return ve(e) and cita_a_la_vista(
            b, e, lambda x: x["elemento_clave"] in incluidos or decidir_visibilidad(estado_de(b, x), ctx).visible,
            lambda x: DE_LA_REGLA if (n := revelada_en(b, x, [ctx])) is None else n)

    def ve_entidad(i: str) -> bool:
        return ve(b.nodo(M.ENTIDAD, i)) and any(ve(n) for n in b.buscar(M.NOMBRE, "titular_id", [i]))

    def ve_referido(i: str) -> bool:
        af = b.nodo(M.AFIRMACION, i)
        return ve(af) if af is not None else ve_entidad(i)

    for e in elementos:
        if ETIQUETA_DE.get(e.tipo) in DE_SUS_CITAS and not any(
                _le_queda_una_cita(b, r, hasta_donde_abre(b, r), ve_cita) for r in registros_del_elemento(b, e)):
            return False                                     # la concesión no valdría (`concesiones_que_valen`)
        if e.tipo == T.afirmacion:
            r = b.nodo(M.AFIRMACION, e.id)
            if r is None or not all(ve_referido(i) for i in r["referidos"]):
                return False
            # La cita tiene que ser de lo que se va a abrir: la de una fuente más cerrada que el hecho no se revela con él.
            suyos = {a.registro for a in los_que_abre(b, r, hasta_donde_abre(b, r))}
            apoyos = [a for a in b.buscar(M.APOYO, "afirmacion_id", [e.id]) if a["id"] in suyos]
            if not any(a["anclada"] and a["sustenta"] and all(map(ve_cita, a["evidencias_conjuntas"]))
                       for a in apoyos):
                return False
        elif e.tipo == T.entidad:
            if not any(ve(n) for n in b.buscar(M.NOMBRE, "titular_id", [e.id])):
                return False
        elif e.tipo in (T.nombre, T.alias, T.descripcion):
            if not all(ve(b.nodo(M.ENTIDAD, r["titular_id"])) for r in registros_del_elemento(b, e)):
                return False
        elif e.tipo == T.evento:
            r = b.nodo(M.EVENTO, e.id)
            if r is None or not all(ve_referido(i) for i in r["referidos"]):
                return False
        elif e.tipo == T.equivalencia_identidad:
            r = b.nodo(M.EQUIVALENCIA, e.id)
            if r is None or not all(ve_entidad(i) for i in r["entidades"]):
                return False
        elif e.tipo != T.evidencia or not ve_cita(e.id):
            return False
    return True
