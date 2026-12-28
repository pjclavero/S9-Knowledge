"""Lo que una persona decide mientras dos entidades, dos hechos o dos acontecimientos son uno.

Nombra a una, pero lo decide sobre las dos: si la CIERRA, vale también para la otra y para lo que se diga después de cualquiera de ellas,
y sigue valiendo si se deshace la fusión. Si la abre, no se extiende: a la otra le toca lo que digan sus fuentes y lo suyo.

Consta en la propia corrección, con aquellas para las que vale (`vale_para`, `decidido_de`), y deja de valer en cuanto se deshace. Un hecho,
por su id y por la clave que tendría dicho de cada una de las entidades que hoy son una: así da igual cuándo llegue cada fuente. De cada
pieza nombrada manda la última decisión que valía para las dos, también si cierra menos que otra de antes; y sobre lo que alguien decida
después nombrando a la otra, ninguna. Que cierre menos solo rebaja lo que la otra tenía ya decidido si al darla rebajaba (`REBAJA`): si lo
que había era aún menos cerrado, la orden cerraba, y no puede acabar abriendo nada. Lo denegado no se rebaja así: se avisa.

Un acontecimiento lo mira al leerse (`niveles.cerrado_siendo_una`). Lo que es parte de otra no se lee por sí mismo: solo hace falta al
volver, o al publicarse después. Se le copia entonces (`poner`), y se le quita si se deshace la orden. A quien la ve se le avisa
(`CIERRE_COPIADO`), para que decida si sigue así.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from itertools import product
from math import prod
from typing import Any, Callable, Iterable

from pydantic import ValidationError

from s9k_contrato.comun import NivelVisibilidad as N, combinar_restrictivo, comparar_restriccion
from s9k_contrato.conocimiento import Claim
from s9k_contrato.publicacion import OrigenClasificacion

from . import modelo as M
from .contexto import CIERRE_COPIADO, Contexto, ambito_ref, canonica, claves_de, lo_del_motor, mas_permisivo, volcar
from .estado import Borrador, Registro
from .ocultacion import expreso, libre
from .resolucion import ANULADA, RECLASIFICADO, referidos_de, seguir

#: Lo que se apunta en lugar del nivel cuando la decisión no cierra, o cuando la entidad se retira.
NO_CIERRA, RETIRADA = "-", "retirada"
#: Lo que se le añade si estaba más cerrado que como lo deja.
REBAJA = "rebaja"
#: De cuántas maneras se apunta un hecho dicho de las entidades que hoy son una con las suyas. Si son más, por de quién habla y qué dice de
#: ella (`_de_quien`): cierra también otros hechos, que quedan con su aviso, pero ninguno se abre; ni se retira, que quizá es otro: se deniega.
TOPE = 1024
#: Lo que cambia en una pieza al copiarle lo que se decidió sobre otra.
_DE_COPIA = ("estado", "motivo_estado", "nivel", "niveles_origen", "nivel_humano", "en_bloque", "nivel_propio", "nivel_abierto", "hereda_de",
             "cautela_de", "cerrada_en")


@dataclass(frozen=True)
class Cierre:
    nombrada: str                                            # la pieza que nombraba la orden
    nivel: N | None                                          # None: la retiró
    orden: str
    directa: bool = False                                    # quien lo ordenó sabía que valía para esta: consta por su id
    rebaja: bool = False


def _entidad(r: Registro) -> str:
    """Aquella de la que es, también si hoy es parte de otra: el acontecimiento tiene el id de la suya."""
    return r.get("detalle_de") or r["id"]


def _clave(r: Registro, de: str | None = None) -> str:
    """Qué es, sea de la entidad que sea: con `de`, la que sería lo mismo en esa. Un lugar o una fecha, por lo que dijo su fuente."""
    de = de or _entidad(r)
    if "ingesta" not in r:
        return f"entidad|{de}"
    if not r.get("detalle_de"):
        return f"evento|{de}"
    dicho = json.loads(r["ingesta"])
    return f"dato|{M.huella(de, dicho['lugar'], volcar(dicho['tiempo']))}"


def _etiqueta(r: Registro) -> str:
    return M.EVENTO if "ingesta" in r else M.AFIRMACION if "sujeto_id" in r else M.ENTIDAD


def anotar(cx: Contexto, r: Registro, que: str, ve: Callable[[str, str], bool]) -> None:
    """Alguien decide sobre esa pieza nombrándola: vale para ella y para la misma de todas las que hoy son una con la suya. `ve`: si
    quien lo decide ve una pieza; lo que se quedó aparte porque no se veía sigue como estaba, salvo que quien decide ahora sí lo vea."""
    if que not in (NO_CIERRA, RETIRADA) and comparar_restriccion(N(r["nivel"]), N(que)) == "mayor":
        que = f"{que} {REBAJA}"
    if _etiqueta(r) != M.AFIRMACION:
        suyas = {(i, _clave(r, i)) for i in cx.con_las_fundidas(_entidad(r))}
    else:
        unidos = con_los_unidos(cx.b, r, ve)
        for u in cx.b.buscar(M.AFIRMACION, "unida_a", unidos) if que != NO_CIERRA else ():
            if u["estado"] == "unida" and u["id"] not in unidos:       # sigue leyéndose: que lo sepa quien ve los dos
                cx.sin_unir.add((M.AFIRMACION, u["id"]))
                cx.junto_a[u["id"]] = f"{r['id']} {r['nivel']}"
        aparte = unidos - con_los_unidos(cx.b, r)
        if que == RETIRADA or que.split()[0] == N.denegado.value:      # estos no se escriben, pero tampoco se leerán
            cx.apartes |= aparte
        elif que != NO_CIERRA:                                         # estos sí, por quien vea lo que cierra: que sepa de cuál le viene
            cx.sin_unir |= {(M.AFIRMACION, i) for i in aparte}
            cx.junto_a |= {i: f"{r['id']} {r['nivel']}" for i in aparte}
        suyas = {(i, f"afirmacion|{i}") for i in unidos | _dicho_de_las_fundidas(cx, r, unidos)}
    for i, clave in sorted(suyas):
        cx.decidido.append(f"{clave} {r['id']} {que}")
        cx.vale_para.add(i)


def _de_otra(b: Borrador, r: Registro, nombrada: str) -> bool:
    return _entidad(b.nodo(M.EVENTO, nombrada)) != _entidad(r)                                        # type: ignore[arg-type]


def con_los_unidos(b: Borrador, r: Registro, ve: Callable[[str, str], bool] = lambda *_: False) -> set[str]:
    """Él y los que son parte de él. Uno que se quedó aparte, solo si `ve` lo dice."""
    res = {r["id"]}
    for u in b.buscar(M.AFIRMACION, "unida_a", [r["id"]]):
        if u["estado"] == "unida" and (not u.get("union_aparte") or ve(M.AFIRMACION, u["id"])):
            res |= con_los_unidos(b, u, ve)
    return res


def la_cerraba(b: Borrador, entidad: str, nombrada: str) -> bool:
    """¿Vale todavía para esa entidad algo que alguien cerró nombrando a la otra?"""
    suyas = [x.split()[2] for c in sorted(b.buscar(M.CORRECCION, "vale_para", [entidad]), key=lambda c: c["revision"]) if c["estado"] == "vigente"
             for x in c["decidido_de"] if x.split()[:2] == [f"entidad|{entidad}", nombrada]]
    return bool(suyas) and suyas[-1] != NO_CIERRA


def con_copia_de(b: Borrador, nombrada: Registro) -> list[Registro]:
    """Las que siguen cerradas o retiradas por lo que alguien decidió nombrando a esa cuando eran una."""
    etiqueta = _etiqueta(nombrada)
    if etiqueta == M.EVENTO:                                 # y su lugar y su fecha
        de = {i for c in b.buscar(M.CORRECCION, "vale_para", _claves(nombrada)) if c["estado"] == "vigente" for i in c["vale_para"]}
        return [r for r in sorted(b.buscar(M.EVENTO, "entidad_id", de), key=lambda r: r["id"])
                if any(c.nombrada == nombrada["id"] and sigue_aparte(b, r, c) for c in cierres(b, r))]
    suyas = {x.split()[0].split("|", 1)[1] for c in b.buscar(M.CORRECCION, "vale_para", _claves(nombrada)) if c["estado"] == "vigente"
             for x in c["decidido_de"] if x.split()[1] == nombrada["id"]}
    rs = {i: r for i in suyas if (r := b.nodo(etiqueta, i)) is not None}
    if etiqueta == M.AFIRMACION:
        rs |= {r["id"]: r for r in b.buscar(etiqueta, "clave_logica", suyas)}
        rs |= {r["id"]: r for r in b.buscar(etiqueta, "referidos", {x.split("@")[1] for x in suyas if "@" in x})}
    return [r for _, r in sorted(rs.items()) if nombrada["id"] in (r.get("copia_de") or [])]


def vuelven_a_ser_una(cx: Contexto, etiqueta: str, ids: Iterable[str]) -> None:
    """Si una se había quedado cerrada por lo que se decidió de otra de esas, ya no hay nada que decidir: es una sola. Si se vuelven a separar,
    el aviso vuelve con la orden que las unió (`tras_deshacer`)."""
    ids = set(ids)
    for i in sorted(ids):
        r = cx.b.nodo(etiqueta, i)
        if r is not None and r.get("copia_de") and set(r["copia_de"]) <= ids:
            cx.resolver_copiado(r)
    for r in cx.b.buscar(M.EVENTO, "entidad_id", ids) if etiqueta == M.ENTIDAD else ():
        cx.resolver_copiado(r, {c.orden for c in cierres(cx.b, r) if not sigue_aparte(cx.b, r, c)})


def _se_lee_aparte(b: Borrador, ident: str) -> bool:
    """¿Es parte de otro, y se quedó aparte él o alguno de aquellos por los que lo es?"""
    r = b.nodo(M.AFIRMACION, ident)
    while r is not None and r["estado"] == "unida" and not r.get("union_aparte"):
        r = b.nodo(M.AFIRMACION, r["unida_a"])
    return r is not None and r["estado"] == "unida"


def _dicho_de_las_fundidas(cx: Contexto, r: Registro, unidos: Iterable[str]) -> set[str]:
    """La clave de ese hecho, y las que tendría dicho de cada una de las entidades que hoy son una con las suyas. También como se decía antes
    de que alguien lo editara: otra fuente puede seguir diciéndolo así."""
    res = {r["clave_logica"]}
    antes = [h["contenido"] for h in cx.b.buscar(M.CLAVE_HISTORICA, "registro_id", unidos) if h["estado"] == "vigente"]
    for c in (Claim.model_validate_json(x) for x in dict.fromkeys([r["contenido"], *antes])):
        otras = [(i, sorted(cx.con_las_fundidas(i))) for i in referidos_de(c) if cx.b.nodo(M.ENTIDAD, i) is not None]
        if prod(len(ids) for _, ids in otras) > TOPE:
            res |= {_de_quien(x, c.predicate.code) for x in cx.con_las_fundidas(c.subject_id)}
            continue
        for cuales in product(*(ids for _, ids in otras)):
            try:
                dicho = canonica(c, {i: x for (i, _), x in zip(otras, cuales) if i != x})
            except ValidationError:                          # el sujeto y el objeto serían la misma
                continue
            res.add(claves_de(dicho, r["ambito_id"], r.get("nota_de"))[0])
    return {x for x in res if x}


def _de_quien(sujeto: str, predicado: str) -> str:
    return f"{predicado}@{sujeto}"


def _claves(r: Registro) -> list[str]:
    """Por dónde se la busca en `vale_para`."""
    if _etiqueta(r) != M.AFIRMACION:
        return [_entidad(r)]
    # La que es parte de otra no tiene clave: valen las que tuvo.
    suyas = r.get("claves_anteriores") or [] if r.get("estado") == "unida" else [r["clave_logica"]] if r.get("clave_logica") else []
    return [r["id"], *suyas, _de_quien(r["sujeto_id"], r["predicado_codigo"])]


def por_mirar(cx: Contexto, claims: Iterable[Claim]) -> set[str]:
    """Para leer de una vez lo que alguien cerró de lo que va a publicarse (con sus claves, que ya tiene quien publica)."""
    return {x for c in claims for x in (c.claim_id, _de_quien(cx.resolver(c.subject_id), c.predicate.code))}


def _cuenta(b: Borrador, r: Registro, nombrada: str) -> bool:
    """Un hecho que se fue con su documento se llevó lo que se decidió de él: lo que otra fuente diga desde entonces es otro. A los que ya se
    les había copiado no se les quita, que sería abrirlos."""
    if _etiqueta(r) == M.EVENTO:
        return _de_otra(b, r, nombrada)
    return _etiqueta(r) == M.ENTIDAD or nombrada in (r.get("copia_de") or []) or (
        b.nodo(M.AFIRMACION, nombrada).get("motivo_estado") != RECLASIFICADO)                          # type: ignore[union-attr]


def cierres(b: Borrador, r: Registro) -> list[Cierre]:
    """ÚNICO punto que dice qué cerró alguien nombrando a otra cuando eran una, y sigue valiendo para esta. Lo que decide una partida sobre
    lo suyo no cierra lo de la campaña."""
    suyas = {c["id"]: c for c in b.buscar(M.CORRECCION, "vale_para", _claves(r)) if c["estado"] == "vigente"}
    if not suyas:
        return []
    etiqueta, propia, ultimas = _etiqueta(r), -1, {}
    claves = {f"afirmacion|{x}" for x in _claves(r)} if etiqueta == M.AFIRMACION else {_clave(r)}
    for c in sorted(suyas.values(), key=lambda c: c["revision"]):
        for suya, nombrada, que, *rebaja in (x.split() for x in c["decidido_de"]):
            if suya in claves and nombrada == r["id"]:
                propia = c["revision"]
            elif suya in claves and _cuenta(b, r, nombrada):
                ya = ultimas.get((nombrada, que == RETIRADA))
                igual = ya is not None and ya[0] is c
                ultimas[nombrada, que == RETIRADA] = (
                    c, que, (igual and ya[2]) or suya.split("|")[1] == r["id"],                      # type: ignore[index]
                    (igual and ya[3]) or "@" not in suya,                                            # type: ignore[index]
                    bool(rebaja) or (ya is not None and ya[1] == que and ya[4]                       # repetirla no deja de rebajar...
                                      and ya[0]["revision"] > propia))                                # ...lo que se decidió antes de este
    ambito = ambito_ref(b, r["ambito_id"])
    cadena = [*ambito.cadena, ambito.ambito_id]                                                       # type: ignore[union-attr]
    return [Cierre(nombrada, N(que) if que != RETIRADA else None if seguro else N.denegado, c["id"], directa, rebaja)
            for (nombrada, _), (c, que, directa, seguro, rebaja) in sorted(ultimas.items(), key=lambda x: x[0])
            if que != NO_CIERRA and c["revision"] > propia and b.nodo(etiqueta, nombrada)["ambito_id"] in cadena]      # type: ignore[index]


def hermanas(cx: Contexto, decidido: Iterable[str], vale_para: Iterable[str]) -> dict[tuple[str, str], list[N]]:
    """Los acontecimientos publicados, y sus lugares y fechas, para los que vale esa decisión sin nombrarlos, y con qué niveles los cierra."""
    de: dict[str, dict[str, str]] = {}
    for clave, nombrada, que, *_ in (x.split() for x in decidido):
        de.setdefault(clave, {})[nombrada] = que
    res = {}
    for r in cx.b.buscar(M.EVENTO, "entidad_id", {cx.resolver(i) for i in vale_para if cx.b.nodo(M.ENTIDAD, i) is not None}):
        otras = [que for i, que in de.get(_clave(r), {}).items() if i != r["id"] and _de_otra(cx.b, r, i)]
        if otras and r["estado"] != ANULADA:
            res[(M.EVENTO, r["id"])] = [N(que) for que in otras if que != NO_CIERRA]
    return res


def lo_de_antes(b: Borrador, r: Registro, otro: Registro) -> N | None:
    """El nivel que alguien había decidido ya para ese hecho antes de la primera orden que vale también para `otro`: es de cuando no eran uno,
    y deshacer esa orden no lo quita. None: ninguno."""
    for c in sorted({c["id"]: c for c in b.buscar(M.CORRECCION, "vale_para", _claves(otro))}.values(), key=lambda c: c["revision"]):
        if c["estado"] == "vigente":
            for _, i, props in json.loads(c["cambios"])["cambios"]:
                if i == r["id"] and {"nivel", "nivel_humano"} & set(props):
                    return N(props.get("nivel", [r["nivel"]])[0]) if props.get("nivel_humano", [True])[0] else None
    return N(r["nivel"])


def _cierra_mas(nivel: N, que: str) -> bool:
    return comparar_restriccion(nivel, N(que)) not in ("menor", "igual")


# ----------------------------------------------------------------- lo que se copia, y su aviso
def _aviso(cx: Contexto, etiqueta: str, r: Registro, ident: str, nivel: str, **mas: Any) -> None:
    ya = cx.b.nodo(M.AVISO, ident)
    if ya is None:
        cx.b.crear(M.AVISO, ident, clase=CIERRE_COPIADO, estado="pendiente", elemento_clave=r["elemento_clave"], registro_id=r["id"],
                   ambito_id=r["ambito_id"], ambito_fuente=r["ambito_id"], nivel_publicado=nivel, nivel_fuente=nivel,
                   evidencias=[], afectados=[f"{etiqueta} {r['id']}"], registrado_en=cx.instante, **mas)
    elif ya["estado"] == ANULADA:
        cx.b.cambiar(M.AVISO, ident, estado="pendiente")


def anotar_copia(cx: Contexto, etiqueta: str, r: Registro, de: Iterable[str], nivel: str, orden: str | None = None) -> None:
    """Ninguna orden nombró esta pieza: queda dicho de cuál le viene y cómo estaba, para poder recuperarla, y un aviso para quien la ve, con
    la orden que la cerró o la retiró."""
    cx.b.cambiar(etiqueta, r["id"], copia_de=sorted({*(r.get("copia_de") or []), *de}), copia_revision=cx.revision + 1,
                 antes_de_copiar=r.get("antes_de_copiar") or volcar({k: r.get(k) for k in _DE_COPIA}))
    _aviso(cx, etiqueta, r, M.huella("aviso", CIERRE_COPIADO, r["id"], str(cx.revision + 1), *([orden] if orden else [])), nivel,
           **({"correccion_id": orden} if orden else {}))


def cerrar_igual(cx: Contexto, etiqueta: str, ident: str, nivel: N, propio: N | str | None) -> None:
    """Como si alguien la hubiera cerrado a ella; no abre nada."""
    motor = lo_del_motor(etiqueta, cx.b.nodo(etiqueta, ident))                                         # type: ignore[arg-type]
    cx.restringir(etiqueta, ident, [nivel], aunque_humano=True)
    cx.recordar_propio(etiqueta, ident, propio)
    cx.b.cambiar(etiqueta, ident, **motor, nivel_humano=True, en_bloque=None, nivel_abierto=None, cerrada_en=None)


def _sustituye(r: Registro, c: Cierre) -> bool:
    """¿Rebajó esa orden, y es posterior a lo que alguien decidió de este hecho y valía ya para los dos? Entonces manda ella: no se abre nada que
    no se leyera así siendo uno. Salvo si está denegado: eso lo levanta quien lo nombre."""
    return r["nivel"] != N.denegado.value and _le_toca(r, c)


def _le_toca(r: Registro, c: Cierre) -> bool:
    """O lo decidió alguien nombrándolo a él, o lo trae del hecho del que se ha separado (`_parte`)."""
    if _etiqueta(r) != M.AFIRMACION or c.nivel is None or not c.rebaja:
        return False
    return c.directa if expreso(r) else libre(r) and bool(r.get("nivel_propio")) and r.get("separada_de") == c.nombrada


def _por_sus_fuentes(b: Borrador, r: Registro) -> Registro:
    """El hecho, como si nadie hubiera decidido sobre él."""
    from .niveles import nivel_de_sus_fuentes                # `niveles` usa este módulo
    r = {**r, "nivel_humano": False, "en_bloque": None, "nivel_propio": None, "nivel_abierto": None}
    nivel = (nivel_de_sus_fuentes(b, r) or N(r["nivel"])).value
    return {**r, "nivel": nivel, "niveles_origen": [nivel]}


def poner(cx: Contexto, etiqueta: str, ident: str, por: str) -> None:
    """Deja a una entidad o a un hecho que no es parte de otro como le toca: como estaba, con lo que se cerró o se retiró siendo uno y sigue
    valiendo."""
    b, r = cx.b, cx.b.nodo(etiqueta, ident)
    if r is not None and r["estado"] == "unida" and r.get("copia_de"):
        _que_no_cierre(cx, r)
    if r is None or not (r["estado"] in ("vigente", "reemplazada") or (r["estado"] == "retractada" and r.get("copia_de"))):
        return
    antes, tocan = r["nivel"], cierres(b, r)
    if r.get("copia_de"):
        era = json.loads(r["antes_de_copiar"])
        sin = _por_sus_fuentes(b, r) if any(_sustituye({**r, **era}, c) for c in tocan) else era
        if (r["copia_de"], r["nivel"], r["estado"] == "retractada") == (
                sorted({c.nombrada for c in tocan}), combinar_restrictivo(N(sin["nivel"]), *(c.nivel for c in tocan if c.nivel)).value,
                any(c.nivel is None for c in tocan)):
            return                                           # sigue igual: no se vuelve a avisar
        r = b.cambiar(etiqueta, ident, **era)
        if etiqueta == M.ENTIDAD:
            b.cambiar(etiqueta, ident, nivel=_con_sus_documentos(cx, r).value)
        else:
            _con_sus_apoyos(cx, r)
        cx.ya_no_es_copia(etiqueta, r)
    if tocan and (manda := next((c for c in tocan if _sustituye(b.nodo(etiqueta, ident), c)), None)) is not None:      # type: ignore[arg-type]
        r = b.nodo(etiqueta, ident)
        anotar_copia(cx, etiqueta, r, [manda.nombrada], manda.nivel.value, manda.orden)              # type: ignore[arg-type,union-attr]
        sin = _por_sus_fuentes(b, r)                                                                 # type: ignore[arg-type]
        b.cambiar(etiqueta, ident, **{k: sin[k] for k in ("nivel", "niveles_origen", "nivel_humano", "en_bloque", "nivel_propio", "nivel_abierto")})
    denegado = b.nodo(etiqueta, ident)["nivel"] == N.denegado.value                                  # type: ignore[index]
    for c in tocan:
        r = b.nodo(etiqueta, ident)                                                                  # type: ignore[assignment]
        if c.nivel is None:
            anotar_copia(cx, etiqueta, r, [c.nombrada], r["nivel"], c.orden)                         # type: ignore[index,arg-type]
            b.cambiar(etiqueta, ident, estado="retractada", motivo_estado="correccion_humana")
        elif denegado and _le_toca(r, c):                                                            # type: ignore[arg-type]
            anotar_copia(cx, etiqueta, r, [c.nombrada], c.nivel.value, c.orden)                      # type: ignore[arg-type]
        # Un hecho que hoy ya es tan cerrado por su fuente, también: que mañana lo diga otra, o se abra su cita, no lo abre.
        elif _cierra_mas(c.nivel, r["nivel"]) or (etiqueta == M.AFIRMACION and libre(r)):            # type: ignore[index,arg-type]
            visto = r["nivel"] if c.nivel == N.denegado else c.nivel.value       # type: ignore[index]  # denegado no lo ve nadie: a quien lo veía
            anotar_copia(cx, etiqueta, r, [c.nombrada], visto, c.orden)                              # type: ignore[arg-type]
            cerrar_igual(cx, etiqueta, ident, c.nivel, c.nivel)
    if b.nodo(etiqueta, ident)["nivel"] != antes:                                                    # type: ignore[index]
        cx.anotar_restauracion(etiqueta, ident, por)


def _con_sus_apoyos(cx: Contexto, r: Registro) -> None:
    from .niveles import asentar                             # `niveles` usa este módulo
    if libre(r):
        asentar(cx, M.AFIRMACION, r["id"], tambien_cerrar=True)
    else:
        cx.b.cambiar(M.AFIRMACION, r["id"], nivel=cx.reabrir(M.AFIRMACION, r, N(r["nivel"])).value)


def _que_no_cierre(cx: Contexto, r: Registro) -> None:
    """Un hecho con una copia volvió a unirse, y la orden de la que venía ya no vale: no cierra a aquel del que es parte. Que se retirara por
    ella se le quita al volver (`poner`)."""
    from .niveles import asentar
    valen = [c for c in cierres(cx.b, r) if c.nombrada in r["copia_de"]]
    if {c.nombrada for c in valen} == set(r["copia_de"]):
        return
    era = json.loads(r["antes_de_copiar"])
    r = cx.b.cambiar(M.AFIRMACION, r["id"], **{k: v for k, v in era.items() if k not in ("estado", "motivo_estado")})
    for c in valen:                                          # las otras siguen valiendo
        if c.nivel is not None:
            cerrar_igual(cx, M.AFIRMACION, r["id"], c.nivel, c.nivel)
    asentar(cx, M.AFIRMACION, seguir(cx.b, r)["id"], tambien_cerrar=True)


def _con_sus_documentos(cx: Contexto, r: Registro) -> N:
    """El nivel que recupera. Si entretanto alguien cerró sus documentos y no le queda ninguno tan a la vista, el del menos cerrado."""
    b, nivel = cx.b, cx.reabrir(M.ENTIDAD, r, N(r["nivel"]))
    docs = [b.nodo(M.DOCUMENTO, d) for d in sorted({b.nodo(M.EVIDENCIA, i)["document_id"] for i in r.get("evidencias") or []})]   # type: ignore[index]
    despues = any(c["revision"] > r["copia_revision"] and c["origen"] == OrigenClasificacion.humano.value
                  for c in b.buscar(M.CLASIFICACION, "elemento_clave", [d["elemento_clave"] for d in docs]))      # type: ignore[index]
    if despues and all(_cierra_mas(N(d["nivel"]), nivel.value) for d in docs):                       # type: ignore[index]
        return combinar_restrictivo(nivel, mas_permisivo(N(d["nivel"]) for d in docs))                # type: ignore[index]
    return nivel


def avisar(cx: Contexto, eventos: Iterable[Registro]) -> None:
    """De los que siguen cerrados por lo que se decidió sobre otro que hoy ya no es el mismo."""
    for r in eventos:
        for c in cierres(cx.b, r) if r["estado"] == "vigente" else ():
            if sigue_aparte(cx.b, r, c) and _cierra_mas(c.nivel, r["nivel"]):                        # type: ignore[arg-type]
                _aviso(cx, M.EVENTO, r, M.huella("aviso", CIERRE_COPIADO, r["id"], c.orden), c.nivel.value, correccion_id=c.orden)      # type: ignore[union-attr]


def sigue_aparte(b: Borrador, r: Registro, c: Cierre) -> bool:
    return b.nodo(M.EVENTO, c.nombrada)["entidad_id"] != r["entidad_id"]                              # type: ignore[index]


def tras_deshacer(cx: Contexto, previa: Registro, vuelven: Iterable[tuple[str, str]], conocidas: Iterable[tuple[str, str]], por: str,
                  separadas: Iterable[str] = ()) -> None:
    """Con la orden ya deshecha. Si unía (`vuelven`: lo que deja de ser parte de otra), lo cerrado mientras valía se queda en las dos, con
    aviso. Si fue ella la que cerró, se quita de todas. `separadas`: las entidades que dejan de ser una."""
    b, de = cx.b, {"entidad": set(), "afirmacion": set()}                                             # type: ignore[var-annotated]
    for x in previa.get("decidido_de") or []:
        clase, i = x.split()[0].split("|")
        if _se_lee_aparte(b, i):
            cx.apartes.add(i)
        if clase in de:
            de[clase].add(i)
    suyas = {(M.ENTIDAD, i) for i in de["entidad"]} | {(M.AFIRMACION, i) for i in de["afirmacion"] if b.nodo(M.AFIRMACION, i) is not None}
    suyas |= {(M.AFIRMACION, r["id"]) for r in b.buscar(M.AFIRMACION, "clave_logica", de["afirmacion"])}
    if de_quien := {i for i in de["afirmacion"] if "@" in i}:
        suyas |= {(M.AFIRMACION, r["id"]) for r in b.buscar(M.AFIRMACION, "referidos", {i.split("@")[1] for i in de_quien})
                  if r["estado"] != ANULADA and _de_quien(r["sujeto_id"], r["predicado_codigo"]) in de_quien}
    suyas |= {(e, i) for e, i in conocidas if e in (M.ENTIDAD, M.AFIRMACION) and (b.nodo(e, i) or {}).get("copia_de")}
    tocadas = suyas | set(vuelven)
    b.buscar(M.CORRECCION, "vale_para", {x for e, i in tocadas if (r := b.nodo(e, i)) is not None for x in _claves(r)})      # de una vez
    for e, i in sorted(tocadas):
        poner(cx, e, i, por)
    for e, i in sorted(conocidas):                           # el que vuelve con ella, si entretanto dejó de haber copia o de valer la orden
        a = b.nodo(e, i) if e == M.AVISO else None
        if a is not None and (a["clase"], a["estado"]) == (CIERRE_COPIADO, "pendiente") and not _queda_copia(b, a):
            b.cambiar(M.AVISO, i, estado="resuelto")
    cx.hermanas = {x: [] for x in hermanas(cx, previa.get("decidido_de") or [], previa.get("vale_para") or [])}
    for a in b.buscar(M.AVISO, "elemento_clave", [b.nodo(*x)["elemento_clave"] for x in cx.hermanas]):      # type: ignore[index]
        if (a["clase"], a["estado"], a.get("correccion_id")) == (CIERRE_COPIADO, "pendiente", previa["id"]):
            b.cambiar(M.AVISO, a["id"], estado=ANULADA)
    avisar(cx, b.buscar(M.EVENTO, "entidad_id", set(separadas)))


def _queda_copia(b: Borrador, a: Registro) -> bool:
    etiqueta, i = a["afectados"][0].split()
    r = b.nodo(etiqueta, i)
    if etiqueta == M.EVENTO:                                 # a este no se le copia nada: lo cierra la orden, mientras valga
        return r is not None and any(c.orden == a.get("correccion_id") for c in cierres(b, r))
    return bool((r or {}).get("copia_de"))


__all__ = ["Cierre", "NO_CIERRA", "REBAJA", "RETIRADA", "anotar", "anotar_copia", "avisar", "cerrar_igual", "cierres", "con_copia_de",
           "con_los_unidos", "hermanas", "la_cerraba", "lo_de_antes", "poner", "por_mirar", "sigue_aparte", "tras_deshacer", "vuelven_a_ser_una"]
