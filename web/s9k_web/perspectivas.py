"""Lo publicado, tal como hay que leerlo al adoptar la perspectiva de otro («ver como»).

No decide qué se ve: solo cambia concesiones, participantes, apoyos y niveles (a «denegado») de la copia que se lee, y la regla única decide después. Lo que
se quita no deja rastro, porque la proyección no llega a saber que estaba."""
from __future__ import annotations

import json
from typing import Collection, Iterable, Sequence

from s9k_contrato.comun import NivelVisibilidad
from s9k_contrato.ids import derive_id
from s9k_contrato.publicacion import Beneficiario, Concesion, TipoBeneficiario, concesion_id
from s9k_contrato.web import ContextoLector, decidir_visibilidad
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.contexto import ETIQUETA_DE, clave_elemento, ref_de
from s9k_integracion.escritor.lectura import (
    abierta_por, concedida_en, efectivas, estado_de, la_abre, palabras_reveladas, registros_del_elemento, texto_para, ver_afirmacion, visible)
from s9k_integracion.escritor.niveles import abre, con_su_id, su_acontecimiento

from .instantanea import Instantanea
from .proyeccion import CALLADAS, Proyeccion


def sin_notas(b: Instantanea, usuario_id: str) -> Instantanea:
    """Sin las notas personales de esa persona: lo de nivel «usuario» solo se le abre a ella. La misma `b` si no tiene ninguna."""
    def nota(r: dict) -> bool:
        return r["beneficiario_id"] == usuario_id and any(
            x["nivel"] == NivelVisibilidad.usuario.value and la_abre(r, x) for x in registros_del_elemento(b, ref_de(r)))
    todas = b.todos(M.CONCESION)
    quedan = [r for r in todas if not nota(r)]
    return b if len(quedan) == len(todas) else b.con({M.CONCESION: quedan})


def clave_lector(ctx: ContextoLector) -> str:
    """Todo lo que decide lo que ve un lector, siempre en el mismo orden."""
    permisos = sorted((a, sorted(p.value for p in ps)) for a, ps in ctx.permisos_por_ambito.items())
    return f"{ctx.model_dump_json(exclude={'permisos_por_ambito'})}{permisos}"


#: Un documento que se quita aquí no cierra las citas que lee quien mira: `otro` lo ve, y cada cita ya se ha mirado por sí misma. (Un fragmento sí las
#: cierra: si quien mira lee la cita solo porque se la revelaron, al ver como otro no le sale.)
_NO_CIERRA = {M.DOCUMENTO: {"nivel_humano": False}}


def sin_lo_ajeno(b: Instantanea, leida: Instantanea, mira: ContextoLector, otro: ContextoLector, dirigidos: Collection[str]) -> Instantanea:
    """`leida`, con «denegado» en lo que vería `otro` y a quien mira no se le muestra (en `b`, lo publicado): para la proyección es como si
    no estuviera. De un hecho que ven los dos, tampoco los apoyos con cuyas palabras no se le dice a quien mira: `otro` puede leer las de una
    fuente que solo se le abrió a él; ni aquellas con que se le reveló, si quien mira no las puede leer. A lo concedido no le hace falta una
    cita a la vista: por eso se pregunta si se le muestra, no si lo alcanza.
    `dirigidos`: ámbitos que dirige quien mira; en los demás no se le dice en qué sesiones no compartidas estuvo. La misma si no hay nada."""
    concedidas: dict[str, list[dict]] = {}
    for c in leida.todos(M.CONCESION):
        concedidas.setdefault(c["elemento_clave"], []).append(c)
    por_nivel: dict[tuple, bool] = {}
    suya = Proyeccion(b, mira)                                # solo calcula lo que se le pregunta

    def ve(ctx: ContextoLector, r: dict) -> bool:
        """Sin concesiones, depende solo del ámbito y del nivel."""
        origen = r.get("niveles_origen")
        k = (ctx is mira, r["ambito_id"], r["nivel"], None if origen is None else tuple(origen))
        if k not in por_nivel:
            por_nivel[k] = decidir_visibilidad(estado_de(b, r).model_copy(update={"concesiones": []}), ctx).visible
        return por_nivel[k]

    def ajeno(etiqueta: str, r: dict) -> bool:
        if etiqueta == M.EVIDENCIA:                          # de una cita no basta su nivel: cuentan su fragmento y quien cerró su documento
            return not suya.muestra(M.EVIDENCIA, b.nodo(M.EVIDENCIA, r["id"])) and visible(leida, M.EVIDENCIA, r["id"], otro)
        claves = [x["elemento_clave"] for x in (r, su_acontecimiento(leida, r)) if x is not None]     # con un evento se abren su lugar y su fecha
        if any(abierta_por(leida, c, r) for k in claves for c in concedidas.get(k, ())):
            # Un hecho que es parte de otro se lee por `ver_afirmacion`; una nota propia sobre algo retirado, solo por su nivel.
            lo_ve = visible(leida, etiqueta, r["id"], otro) or (etiqueta == M.AFIRMACION and ver_afirmacion(leida, r["id"], otro).visible)
            return lo_ve and not suya.muestra(etiqueta, b.nodo(etiqueta, r["id"]))
        return ve(otro, r) and not ve(mira, r)
    cambios: dict[str, list[dict]] = {}
    for etiqueta in set(ETIQUETA_DE.values()):
        todos = leida.todos(etiqueta)
        fuera = {r["id"] for r in todos if ajeno(etiqueta, r)}
        if fuera:
            cambios[etiqueta] = [{**r, "nivel": NivelVisibilidad.denegado.value, **_NO_CIERRA.get(etiqueta, {})} if r["id"] in fuera else r for r in todos]
    leidos = {i for r in b.todos(M.AFIRMACION) for i in suya.con_que_lee(r["id"])}
    apoyos = leida.todos(M.APOYO)
    retirados: dict[str, bool] = {}
    quedan = [a for a in apoyos if a["id"] in leidos or not _se_lee(leida, a, otro, retirados)]
    if len(quedan) < len(apoyos):
        cambios[M.APOYO] = quedan
    calladas = {c["id"] for cs in concedidas.values() for c in _que_no_lee(b, leida, suya, cs, mira, otro)}
    if calladas:
        cambios[M.CONCESION] = [{**c, "palabras": None, CALLADAS: True} if c["id"] in calladas else c for c in leida.todos(M.CONCESION)]
    sesiones = [_sin_participante(r, otro.personaje_activo_id) if r["ambito_id"] not in dirigidos else r for r in leida.todos(M.SESION)]
    if sesiones != leida.todos(M.SESION):
        cambios[M.SESION] = sesiones
    return leida.con(cambios) if cambios else leida


def _que_no_lee(b: Instantanea, leida: Instantanea, suya: Proyeccion, concesiones: list[dict], mira: ContextoLector, otro: ContextoLector) -> list[dict]:
    """De las concesiones de un hecho, aquellas cuyas palabras no puede leer quien mira. Las lee si son las que se le dicen a él o las de una
    fuente que lee, también las que tenía antes de que alguien la editara. De otra fuente, enseñarlas la delataría."""
    dichas = [c for c in concesiones if c.get("palabras")]
    ident = ref_de(concesiones[0]).id
    r = leida.nodo(M.AFIRMACION, ident) if dichas else None
    suyo = texto_para(b, ident, mira) if r is not None and ver_afirmacion(b, ident, mira).visible else None
    if r is None or palabras_reveladas(leida, r, [otro]) in (None, suyo):
        return []
    leidos = suya.con_que_lee(ident)
    suyas = {con_su_id(b.nodo(M.APOYO, i)["contenido"], ident) for i in leidos}
    if any(con_su_id(c["palabras"], ident) not in suyas for c in dichas):
        suyas |= {con_su_id(x, ident) for x in _las_de_antes(b, leidos)}
    return [c for c in dichas if con_su_id(c["palabras"], ident) not in suyas]


def _las_de_antes(b: Instantanea, apoyos: Collection[str]) -> list[str]:
    """Las que han tenido esos apoyos, según las correcciones."""
    return [x for o in (b.todos(M.CORRECCION) if apoyos else ()) for etiqueta, i, props in json.loads(o.get("cambios") or "{}").get("cambios", ())
            if etiqueta == M.APOYO and i in apoyos for x in props.get("contenido", ()) if x]


def _se_lee(leida: Instantanea, apoyo: dict, otro: ContextoLector, retirados: dict[str, bool]) -> bool:
    """¿Puede leerse por algún hecho lo que dice ese apoyo: por el suyo, o por el que lo traía y hoy es parte de ese? De los retirados, no.
    `retirados`: lo ya preguntado, que es lo mismo para cualquiera."""
    for i in {apoyo["afirmacion_id"], apoyo.get("afirmacion_origen_id")} - {None}:
        if i not in retirados:
            retirados[i] = ver_afirmacion(leida, i, otro).motivo == "no_publicada"
        if not retirados[i]:
            return True
    return False


def _sin_participante(r: dict, personaje_id: str | None) -> dict:
    s = json.loads(r["contenido"])
    van = s.get("participantes_autorizados") or []
    return {**r, "contenido": json.dumps({**s, "participantes_autorizados": [i for i in van if i != personaje_id]}, ensure_ascii=False)} \
        if personaje_id in van else r


def _orden(c: Concesion) -> int:
    return -1 if c.desde_sesion_orden is None else c.desde_sesion_orden


def _de_todos(suyas: dict[str, list[Concesion]], quienes: set[str]) -> list[tuple[str, Concesion]]:
    """Las concesiones por las que lo saben todos, con su revelación, desde que lo supo el último."""
    if set(suyas) != quienes:
        return []
    desde = max(min(map(_orden, cs)) for cs in suyas.values())
    a_la_vez = {c.revelacion_id: c for cs in suyas.values() for c in cs if _orden(c) == desde}
    de_todos = [i for i in sorted(a_la_vez) if all(any(c.revelacion_id == i for c in cs) for cs in suyas.values())]
    return [(i, a_la_vez[i]) for i in de_todos or sorted(a_la_vez)[:1]]


def _lo_comun(suyas: dict[str, list[Concesion]], suyos: dict[str, dict], hasta: int) -> list[str] | None:
    """Hasta qué nivel abren TODOS cada registro (`CONCESION.niveles`), con lo que se les concedió hasta esa sesión: a uno se le pudo abrir
    una fuente más cerrada que a otro. Si lo común son varios niveles que no se comparan, el que
    más abre de ellos. Límite: si a todos se les abrieron los dos («director,grupo»), por el otro el grupo lee de menos, nunca de más; y si lo que
    se les abrió estaba sin clasificar, que se guarda por sus citas y no por un nivel, el grupo tampoco lo lee."""
    abren = {q: [(c, dict(x.split() for x in suyos[c.concesion_id].get("niveles") or ())) for c in cs if _orden(c) <= hasta]
             for q, cs in suyas.items()}
    res = []
    for i in sorted({i for cs in abren.values() for _, niveles in cs for i in niveles}):
        de_cada = [[ns[i] for c, ns in cs if i in ns and la_abre(suyos[c.concesion_id], {"id": i})] for cs in abren.values()]
        comunes = [n.value for n in NivelVisibilidad if all(any(abre(h, n.value) for h in hs) for hs in de_cada)]
        if comunes:
            res.append(f"{i} {max(comunes, key=lambda n: sum(abre(n, x) for x in comunes))}")
    return res or None


def _las_comunes(suyas: dict[str, list[Concesion]], suyos: dict[str, dict], hasta: int) -> str | None:
    """Con qué palabras se les reveló a TODOS un hecho, hasta esa sesión. Si a cada uno se le contó con unas, con ninguna."""
    de_cada = [{suyos[c.concesion_id].get("palabras") for c in cs if _orden(c) <= hasta} - {None} for cs in suyas.values()]
    return min(set.intersection(*de_cada), default=None)


def _desde_que_la_tienen(b: Instantanea, suyas: dict[str, list[Concesion]], hasta: int) -> int:
    """La revisión en que se le reveló al último, contando de cada uno la más reciente: lo que alguien cerró después está cerrado para ese, y
    entonces no lo saben todos. Si a alguno solo se lo concedió la regla, como si a todos."""
    return min(max(concedida_en(b, c) for c in cs if _orden(c) <= hasta) for cs in suyas.values())


def de_grupo(b: Instantanea, grupo_id: str, miembros: Iterable[str]) -> tuple[Instantanea, str]:
    """Un grupo no sabe nada por sí mismo: lo que sabe es lo que saben TODOS esos miembros, desde que lo supo el último. Devuelve
    también el id del lector con el que se mira, que no es ninguno de ellos: lo propio de uno solo no sale."""
    quienes, sujeto = set(miembros), derive_id("ent", b.vault_id, "ver-como-grupo", grupo_id)
    beneficiario = Beneficiario(tipo=TipoBeneficiario.personaje, id=sujeto)
    concedido: dict[tuple[str, str], dict[str, list[Concesion]]] = {}
    for c in efectivas(b, [r for r in b.todos(M.CONCESION) if r["beneficiario_id"] in quienes]):
        concedido.setdefault((clave_elemento(c.elemento), c.ambito_id), {}).setdefault(c.beneficiario.id, []).append(c)
    comunes = []
    for suyas in concedido.values():
        suyos = {c.concesion_id: b.nodo(M.CONCESION, c.concesion_id) for cs in suyas.values() for c in cs}
        # El mismo nombre puede constar en varios registros y saber cada uno el suyo: se mira registro a registro. None: los demás.
        abre: dict[str, tuple[Concesion, set[str] | None]] = {}
        for uno in [None, *sorted({i for r in suyos.values() for i in r.get("registros") or ()})]:
            valen = {q: ds for q, cs in suyas.items() if (ds := [c for c in cs if la_abre(suyos[c.concesion_id], {"id": uno})])}
            for i, c in _de_todos(valen, quienes):
                ya = abre.get(i, (c, set()))[1]
                abre[i] = c, None if uno is None or ya is None else ya | {uno}
        for i, (c, registros) in abre.items():
            nueva = c.model_copy(update={"beneficiario": beneficiario, "concesion_id": concesion_id(i, c.elemento, beneficiario)})
            comunes.append({**suyos[c.concesion_id], "niveles": _lo_comun(suyas, suyos, _orden(c)),
                            "palabras": _las_comunes(suyas, suyos, _orden(c)),
                            "revision": _desde_que_la_tienen(b, suyas, _orden(c)),
                            "id": nueva.concesion_id, "beneficiario_id": sujeto, "contenido": nueva.model_dump_json(),
                            "registros": None if registros is None else sorted(registros)})
    # Repetir la de uno, u ordenarla lo que a otro se la concedió la regla, no se la abre a los demás: lo que cuenta de cada uno está en `revision`.
    return b.con({M.CONCESION: comunes, M.REVELACION: [{**r, "repetida_en": None, "procedencia": None} for r in b.todos(M.REVELACION)],
                  M.SESION: [_con_participante(r, quienes, sujeto) for r in b.todos(M.SESION)]}), sujeto


def _con_participante(r: dict, quienes: set[str], sujeto: str) -> dict:
    """El grupo estuvo en una sesión si estuvieron todos."""
    s = json.loads(r["contenido"])
    van: Sequence[str] = s.get("participantes_autorizados") or []
    if not quienes or not quienes <= set(van):
        return r
    return {**r, "contenido": json.dumps({**s, "participantes_autorizados": [*van, sujeto]}, ensure_ascii=False)}
