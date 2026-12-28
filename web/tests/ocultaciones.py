"""Documentos que cambian de versión y cosas que una persona oculta después de publicadas."""
from __future__ import annotations

import html
import re

from escritor_fabrica import decision
from mundo import ANA, BRUNO, EVA, P1, P1_, PUERTO, R, V, Destinatario, Lote, corregir, derive_id, elemento, ent, revelacion
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.contexto import ref_de

CANTA = "Nora canta en el puerto cada noche de feria"
SECRETO = "Nora escondió la llave de plata bajo el altar mayor de la ermita"
RETOCADO = "Nora escondió la llave de plata bajo el altar viejo de la ermita"
COMPRA = "Nora compra pan en la plaza vieja"
DAMA, BAILE = ent("la Dama Gris"), ent("el baile")
BUSCA, FUE = "Ana busca a la Dama Gris por los tejados", "El baile de la Dama Gris fue en Puerto"


def oculto(n: int = 417) -> str:
    """Una marca para lo que no se debe ver: no puede salir en ningún texto de la interfaz, así que encontrarla es una fuga."""
    return f"ZQX-OCULTO-{n}"


def ocultos_en(texto: str) -> list[str]:
    """Las marcas que salen en una página o en una respuesta, también si cambian las mayúsculas o los guiones."""
    return re.findall(r"zqx\W*oculto\W*[0-9]+", html.unescape(texto), re.IGNORECASE)


def cuaderno(w, rev, *mas, frases=None):
    """Diario de P1: la segunda versión retoca el pasaje. De cada frase, una afirmación. `mas`: texto que se añade."""
    l = Lote(f"cuaderno{rev}", ambito=P1, nivel="partida", doc="cuaderno", revision=rev)
    frases = [*(frases or [CANTA, SECRETO if rev == 1 else RETOCADO]), *mas]
    citas = [l.frase(f) for f in frases]
    nora = l.entidad("Nora", *citas)
    for n, (f, e) in enumerate(zip(frases, citas)):
        l.afirma(nora, "cuenta", f, e, clave=f"cuaderno-{rev}-{n}")
    w.lote(l)
    return l


def ocultar_pasaje(w, nivel="secreto"):
    cita, = [r for (e, _, _), r in w.almacen.nodos.items() if e == M.EVIDENCIA and r["cita"] == SECRETO]
    corregir(w, "cambiar_visibilidad", [cita["chunk_id"], cita["id"], derive_id("clm", V, "cuaderno-1-1")], {"nivel": nivel}, "el pasaje")


def espera_a_medias(w):
    """Esperan dos fragmentos del cuaderno y uno, con lo suyo, está en un nivel que no abre ningún permiso."""
    cuaderno(w, 1)
    ocultar_pasaje(w)
    cuaderno(w, 2, COMPRA)
    nodos = w.almacen.nodos
    cita, = [r for (e, _, _), r in nodos.items() if e == M.EVIDENCIA and r["cita"] == RETOCADO]
    hechos = [(M.AFIRMACION, r["afirmacion_id"]) for (e, _, _), r in nodos.items() if e == M.APOYO and r["evidencia_id"] == cita["id"]]
    for e, i in [(M.EVIDENCIA, cita["id"]), (M.FRAGMENTO, cita["chunk_id"]), *hechos]:
        nodos[(e, V, i)] = {**nodos[(e, V, i)], "nivel": "denegado"}


def vaiven(w, rev, contenido, objeto):
    """Un documento público que vuelve a un contenido anterior: la misma frase consta en dos versiones."""
    l = Lote(f"vaiven{rev}", doc="vaiven", revision=rev, contenido=contenido)
    l.afirma(l.referir(ANA), "colecciona", objeto, l.frase(f"Ana colecciona {objeto}"), clave=f"vaiven-{rev}")
    w.lote(l)


def dama(w):
    """Una persona y un evento de los que hablan dos citas públicas."""
    l = Lote("dama", doc="dama")
    a, b = l.frase(BUSCA), l.frase(FUE)
    l.afirma(l.referir(ANA), "busca", l.entidad("la Dama Gris", a, b), a, clave="dama")
    papel = l.afirma(DAMA, "abre", l.entidad("el baile", b, is_event=True), b, clave="dama-baile")
    l.eventos.append({"event_id": BAILE, "place_entity_id": l.referir(PUERTO), "evidence_ids": [b], "claim_ids": [papel], "decision": decision(),
                      "participants": [{"entity_id": DAMA, "role": {"code": "anfitriona", "label_es": "anfitriona"}, "claim_id": papel}]})
    w.lote(l)


def sin_nombre(w):
    """Se cierran SOLO los nombres: las citas, las afirmaciones y el evento siguen siendo públicos."""
    dama(w)
    for i, n in ((DAMA, "la Dama Gris"), (BAILE, "el baile")):
        corregir(w, "cambiar_visibilidad", [i], {"nivel": "secreto", "ambito_id": R, "elementos": [elemento("nombre", i, n).model_dump(mode="json")]},
                 f"nombre {n}")


def dos_nombres(w, entretanto=lambda nombre: None, nivel="partida"):
    """El mismo nombre, «Nilo», secreto en la raíz y publicado después en P1. `entretanto`: lo que pasa entre una cosa y otra."""
    l = Lote("rio", doc="rio")
    a = l.frase("Nilo pesca en el río")
    nilo = l.entidad("Nilo", a)
    l.afirma(nilo, "pesca_en", "el río", a, clave="rio")
    w.lote(l)
    nombre = elemento("nombre", nilo, "Nilo")
    corregir(w, "cambiar_visibilidad", [nilo], {"nivel": "secreto", "ambito_id": R, "elementos": [nombre.model_dump(mode="json")]}, "en la raíz")
    entretanto(nombre)
    l = Lote("taberna", ambito=P1, nivel=nivel, doc="taberna")
    a = l.frase("Nilo entra en la taberna")
    l.afirma(l.entidad("Nilo", a), "entra_en", "la taberna", a, clave="taberna")
    w.lote(l)
    return nombre


def abierta_de_una_nota(w, que, veces=2, antes=0):
    """Algo que solo dice la nota personal de alguien, y que se abre a la partida: la nota sigue siendo suya. Devuelve las órdenes.
    `antes`: cuántas veces lo confirma primero como suyo."""
    l = Lote("apunte", ambito=P1, nivel="usuario", sesion=1, doc="apunte")
    e = l.frase("Eva, mi Pelusa, es Bruno")
    if que == "descripcion":
        l.entidad("Eva", e, clave="Eva", description_es="Pelusa de mi vida", description_evidence_ids=[e])
    elif que == "identidad":
        l.opera("equivalencia", [l.referir(EVA), l.referir(BRUNO)], e)
    else:
        l.afirma(l.referir(EVA), "es", "mi Pelusa", e)
    habia, etiqueta = set(w.almacen.nodos), {"descripcion": M.DESCRIPCION, "identidad": M.EQUIVALENCIA, "hecho": M.AFIRMACION}[que]
    w.lote(l)
    clave, = [k for k in w.almacen.nodos if k[0] == etiqueta and k not in habia]
    assert w.almacen.nodos[clave]["nivel"] == "usuario"
    ordenes = []
    for n, nivel in enumerate(["usuario"] * antes + ["partida"] * veces):
        x = ref_de(w.almacen.nodos[clave])
        suyo = {"ambito_id": P1_, "elementos": [x.model_dump(mode="json")]} if que == "descripcion" else {}
        ordenes.append(corregir(w, "cambiar_visibilidad", [x.id], {"nivel": nivel, **suyo}, f"Pelusa es cosa mía, {n}"))
        assert w.almacen.nodos[clave]["nivel"] == nivel
    return ordenes


def identidad_copiada(m, orden: str, datos: dict) -> tuple[str, str]:
    """Dos entidades se funden, alguien retira o cierra lo que se dice de las dos y se deshace la fusión: la que recibe lo mismo no la nombró
    nadie. Da esa y la tercera entidad."""
    l = Lote("casa", ambito=P1, nivel="partida", doc="casa")
    nadia, noa, gala = (l.entidad(n, l.frase(f"{n} vive en la casa")) for n in ("Nadia", "Noa", "Gala"))
    m.lote(l)
    for quien, nombre in ((nadia, "Nadia"), (noa, "Noa")):
        l = Lote(f"dicho-{nombre}", ambito=P1, nivel="partida", doc=f"dicho-{nombre}")
        l.opera("equivalencia", [l.referir(quien), l.referir(gala)], l.frase(f"{nombre} es Gala"))
        m.lote(l)
    fusion = corregir(m, "fusionar", [noa], {"superviviente": nadia, "revela_identidad": True}, "son la misma")
    suyas = lambda: [r for (e, _, _), r in m.almacen.nodos.items() if e == M.EQUIVALENCIA and gala in r["entidades"]]  # noqa: E731
    junta, = (r["id"] for r in suyas() if r["estado"] == "vigente")
    corregir(m, orden, [junta], datos, "no lo son")
    corregir(m, "deshacer", [noa], motivo="ni ellas", undo_of=fusion)
    return next(r["id"] for r in suyas() if r["id"] != junta), gala


EN_1204 = {"precision": "exacta", "calendar": "de Puerto", "start": "1204", "original_text": "1204"}


def siendo_uno(m, evento: bool, fecha: dict = EN_1204) -> tuple[str, str, str]:
    """Dos acontecimientos con su fecha, o dos entidades, de P1 y cada uno en su documento, que se funden. (el que queda, el otro, la fusión)"""
    ids, nombres = [], ("la fiesta", "la verbena") if evento else ("Olga", "Olaya")
    for n in nombres:
        l = Lote(n, ambito=P1, nivel="partida", doc=n)
        x = l.frase(f"En 1204 se habló de {n}")
        ids.append(l.entidad(n, x, is_event=evento))
        if evento:
            l.eventos.append({"event_id": ids[-1], "evidence_ids": [x], "decision": decision(), "time": fecha})
        m.lote(l)
    return *ids, corregir(m, "fusionar", [ids[1]], {"superviviente": ids[0], "revela_identidad": True}, f"{nombres[1]} es {nombres[0]}")


def fecha_de(m, evento: str) -> str:
    return next(r["id"] for (e, _, _), r in m.almacen.nodos.items() if e == M.EVENTO and r.get("detalle_de") == evento)


def cerrado_siendo_uno(m, que: str, fecha: dict = EN_1204, nivel: str = "secreto") -> tuple[str, str, str]:
    """`que`: evento, fecha, entidad o retirada. Se decide nombrando a uno y se separan. (lo que nadie nombró, lo nombrado, la orden)"""
    una, otra, fusion = siendo_uno(m, que in ("evento", "fecha"), fecha)
    nombrada, copia = (fecha_de(m, una), fecha_de(m, otra)) if que == "fecha" else (una, otra)
    donde = {"ambito_id": P1_, "elementos": [{"tipo": "evento", "id": nombrada}]} if que in ("evento", "fecha") else {}
    op, datos = ("retractar", {}) if que == "retirada" else ("cambiar_visibilidad", {"nivel": nivel, **donde})
    orden = corregir(m, op, [nombrada], datos, f"cosa de dos: {que}")
    corregir(m, "deshacer", [otra], motivo=f"no eran lo mismo: {que}", undo_of=fusion)
    return copia, nombrada, orden


def enlaces_iguales(m) -> tuple[str, str]:
    """El mismo par, dicho por un documento de todos y por otro de la partida: son dos enlaces, cada uno con su nivel. (el de todos, el de P1)"""
    l = Lote("faro", doc="faro")
    severo, farero = (l.entidad(n, l.frase(f"{n} vive en el faro")) for n in ("Severo", "el Torrero"))
    m.lote(l)
    for doc, datos in (("farola", {}), ("bitácora", {"ambito": P1, "nivel": "partida"})):
        l = Lote(doc, doc=doc, **datos)
        l.opera("equivalencia", [l.referir(severo), l.referir(farero)], l.frase(f"Severo es el Torrero, según la {doc}"))
        m.lote(l)
    de = {r["ambito_id"]: r["id"] for (e, _, _), r in m.almacen.nodos.items() if e == M.EQUIVALENCIA and {*r["entidades"]} == {severo, farero}}
    return de[R], de[P1_]


def hecho_copiado(m, orden: str, datos: dict, nivel="partida") -> tuple[str, str]:
    """Como `identidad_copiada`, con un hecho que se dice de las dos, cada uno en un documento de ese nivel. Da el que no nombró nadie y la
    orden que lo cerró o lo retiró."""
    l = Lote("patio", ambito=P1, nivel="partida", doc="patio")
    suyos = {n: l.entidad(n, l.frase(f"{n} cruza el patio")) for n in ("Nadia", "Noa")}
    m.lote(l)
    for n, quien in suyos.items():
        l = Lote(f"llave-{n}", ambito=P1, nivel=nivel, doc=f"llave-{n}")
        l.ruta = f"{oculto()}-{n}.txt"
        l.afirma(l.referir(quien), "guarda", oculto(), l.frase(f"{n} guarda {oculto()}"))
        m.lote(l)
    hechos = lambda: {r["sujeto_id"]: r["id"] for (e, _, _), r in m.almacen.nodos.items()  # noqa: E731
                      if e == M.AFIRMACION and r["sujeto_id"] in suyos.values() and r["estado"] != "unida"}
    fusion = corregir(m, "fusionar", [suyos["Noa"]], {"superviviente": suyos["Nadia"], "revela_identidad": True}, "son la misma")
    junto, = hechos().values()
    cierre = corregir(m, orden, [junto], datos, "que no conste")
    corregir(m, "deshacer", [suyos["Noa"]], motivo="no son la misma", undo_of=fusion)
    copia, = (i for i in hechos().values() if i != junto)
    return copia, cierre


def contado(m, reservado: bool = True) -> tuple[str, str, str]:
    """Un hecho que dicen un pregón, donde el motor propone reservarlo a la dirección, y en secreto un recado; y se le revela a Ana en
    la sesión 3: solo por eso lo lee. Sin `reservado` lo lee la partida, también quien clasifica en ella sin dirigirla. Da el documento
    del pregón, el hecho y la revelación."""
    motor = {"nivel": "director", "origen": "indicada_en_texto", "reason_code": "prueba", "reason_es": "lo dice el texto"}
    docs = []
    for doc, nivel, palabras, suyo in (("pregón", "partida", "guarda", motor if reservado else None), ("recado", "secreto", "esconde", None)):
        l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
        hecho = l.afirma(l.referir(EVA), "guarda", "el candil", l.frase(f"Eva {palabras} el candil"), clave="candil", predicate_original=palabras,
                         restriccion_propuesta=suyo)
        m.lote(l)
        docs.append(l.doc)
    r = revelacion(P1, [elemento("afirmacion", hecho)], Destinatario(tipo="personaje", id=ANA), 3)
    m.ok(m.esc.apply_revelation(r))
    return docs[0], hecho, r.revelacion_id


def contado_que_espera(m) -> tuple[str, str]:
    """Lo dice una cita de la primera versión del cuaderno, que espera porque podría decir lo que se reservó a la dirección en la segunda, y un
    apunte de la dirección; y se le revela a Ana. Da el hecho y la revelación."""
    dice = "Nora dejó la plata junto al pozo, según Eva"
    cuaderno(m, 1, frases=[CANTA, dice])
    l = Lote("apunte", ambito=P1, nivel="director", doc="apunte")
    hecho = l.afirma(l.referir(ent("Nora")), "cuenta", dice, l.frase(dice), clave="cuaderno-1-1")
    m.lote(l)
    cuaderno(m, 2)
    trozo, = [r["chunk_id"] for (e, _, _), r in m.almacen.nodos.items() if e == M.EVIDENCIA and r["cita"] == RETOCADO]
    corregir(m, "cambiar_visibilidad", [trozo], {"nivel": "director"}, "el pasaje")
    r = revelacion(P1, [elemento("afirmacion", hecho)], Destinatario(tipo="personaje", id=ANA), 3)
    m.ok(m.esc.apply_revelation(r))
    return hecho, r.revelacion_id


def reservado_por_una_frase(m, doc: str, texto: str, clave: str) -> tuple[str, str]:
    """Un documento secreto entero por una frase suya, con otra a la vista: que Ana vio el pozo. Nadie lo cerró. Da el documento y la cita."""
    l = Lote(doc, doc=doc)
    l.frase(f"Nadie más sabe lo del {doc}", nivel="secreto", citada=False)
    l.afirma(l.referir(ANA), "vio", "el pozo", cita := l.frase(texto), clave=clave)
    m.lote(l)
    return l.doc, cita


def confesion(m) -> tuple[str, str, str]:
    """Un hecho de la partida que solo dice una carta secreta. Da su documento, su cita y él."""
    l = Lote("confesión", ambito=P1, nivel="secreto", doc="confesión")
    cita = l.frase("Eva confiesa que apagó el faro")
    hecho = l.afirma(l.referir(EVA), "apaga", "el faro", cita, clave="faro")
    m.lote(l)
    return l.doc, cita, hecho
