"""Cuándo se ve una cita según su fragmento y su documento (`escritor.citas`)."""
from __future__ import annotations

import pytest

from escritor_fabrica import P1, P2, V, Lote, elemento, ent, revelacion, sesion
from s9k_contrato.comun import ElementoRef
from s9k_contrato.ids import derive_id
from s9k_contrato.motor import AlcanceConsulta
from s9k_contrato.publicacion import Destinatario, Revelacion
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.alcance import A_ALGUIEN
from s9k_integracion.escritor.candidatas import CandidatasPublicadas
from s9k_integracion.escritor.citas import NIVEL_DE_VERDAD, cerrado_por_alguien, sin_abrir
from s9k_integracion.escritor.contexto import ref_de
from s9k_integracion.escritor.lectura import concesiones_que_valen, documento_de_la_cita, ver_afirmacion, visible
from s9k_integracion.escritor.revelaciones import generacion_libre
from test_escritor import _activar, corregir, jugador, leer, nodo, nodos, publicar
from test_escritor_ambito import _escritor_en_memoria, mover
from test_escritor_candidatas import Vectores
from test_escritor_orden import DORA, EN_1204, EVA, FIESTA, LECTORES, VERBENA, celebran, tres
from test_escritor_quien import orden, quien_dirige_sin_secretos


def lee(w, cita, personaje=None, lectores=None):
    """(si ve la cita, de qué documento se le dice que es)."""
    def mirar(b):
        ctx = lectores[0] if lectores else jugador(b, P1, personaje, 99)
        return visible(b, M.EVIDENCIA, cita, ctx), (documento_de_la_cita(b, cita, ctx) or {}).get("id")
    return leer(w, mirar)


def revelar(tipo, ident, a, n="1"):
    rev = revelacion(P1, [elemento(tipo, ident)], Destinatario(tipo="personaje" if a.startswith("ent:") else "usuario", id=a), 3, concedida_por="p")
    return orden("revelar", [ident], {"revelacion": rev.model_dump(mode="json")}, n=n)


def da(w, o):
    r = w.apply_correction(o)
    assert r.state == "publicado", r.rejected
    return r


def con_una_cita(w):
    l = Lote("uno", ambito=P1, nivel="partida", doc="uno")
    cita = l.frase("Dora guarda la llave")
    hecho = l.afirma(l.referir(DORA), "guarda", "la llave", cita)
    publicar(w, l)
    return l, cita, hecho


def test_lo_que_dice_una_parte_publica_se_lee_sin_decir_de_que_documento_es_salvo_que_alguien_lo_cierre():
    w = _escritor_en_memoria()
    tres(w)
    l = Lote("uno", ambito=P1, nivel="secreto", doc="uno")
    oculta, publica = l.frase("Dora esconde el anillo"), l.frase("Dora guarda la llave", nivel="partida")
    l.afirma(l.referir(DORA), "esconde", "el anillo", oculta)
    hecho = l.afirma(DORA, "guarda", "la llave", publica)
    publicar(w, l)
    secretos = quien_dirige_sin_secretos(w, *LECTORES["secretos"])
    assert nodo(w, M.DOCUMENTO, l.doc)["nivel"] == "secreto"
    assert (lee(w, publica), lee(w, oculta), lee(w, publica, lectores=secretos)) == ((True, None), (False, None), (True, l.doc))
    # Su fuente ya decía que era secreto, pero que alguien lo cierre nombrándolo es otra cosa: vale para todo él.
    cierra = orden("cambiar_visibilidad", [l.doc], {"nivel": "secreto"})
    da(w, cierra)
    assert lee(w, publica) == (False, None) and lee(w, publica, lectores=secretos) == (True, l.doc)
    assert nodo(w, M.EVIDENCIA, publica)["nivel"] == "secreto"
    assert not leer(w, lambda b: ver_afirmacion(b, hecho, jugador(b, P1, None, 99))).visible
    abre = orden("cambiar_visibilidad", [l.frases[1]["id"], publica], {"nivel": "partida"}, n="abre")      # sin abrir el documento, no basta
    da(w, abre)
    assert nodo(w, M.EVIDENCIA, publica)["nivel"] == "partida" and lee(w, publica) == (False, None)
    da(w, orden("deshacer", [publica], undo_of=abre.correction_id, n="1"))
    da(w, orden("deshacer", [l.doc], undo_of=cierra.correction_id, n="2"))
    assert lee(w, publica) == (True, None)


@pytest.mark.parametrize("en_dos_lotes", [False, True])
@pytest.mark.parametrize("primero", ["secreto", "partida"])
def test_reservar_un_documento_a_quien_dirige_cierra_tambien_su_parte_publica_llegue_en_el_orden_que_llegue(primero, en_dos_lotes):
    w = _escritor_en_memoria()
    tres(w)
    niveles = [primero, "partida" if primero == "secreto" else "secreto"]
    for n in ((0, 1) if en_dos_lotes else (None,)):
        l = Lote(f"lote {n}", ambito=P1, nivel=primero, doc="uno")
        citas = {x: l.frase(f"Dora guarda lo {x}", nivel=x, citada=n in (None, i)) for i, x in enumerate(niveles)}
        for i, x in enumerate(niveles):
            if n in (None, i):
                l.afirma(l.referir(DORA), "guarda", f"lo {x}", citas[x])
        lote, chunks = l.lote(validar=False)
        if n is not None:                                    # de los dos fragmentos, en cada lote solo uno
            suyo = l.frases[n]["id"]
            lote = lote.model_copy(update={"chunk_ids_processed": [suyo],
                                           "metrics": lote.metrics.model_copy(update={"chunks_received": 1, "chunks_processed": 1})})
            chunks = {suyo: chunks[suyo]}
        assert w.publish(lote, chunks).state == "publicado"
    publica = citas["partida"]
    hecho, = (r["id"] for r in nodos(w, M.AFIRMACION, predicado_codigo="guarda") if "lo partida" in r["contenido"])

    def se_leen():
        return lee(w, publica)[0], leer(w, lambda b: ver_afirmacion(b, hecho, jugador(b, P1, None, 99))).visible
    assert se_leen() == (True, True)
    da(w, orden("cambiar_visibilidad", [l.doc], {"nivel": "director"}))
    assert se_leen() == (False, False)


def test_rebajar_un_documento_secreto_no_vuelve_a_cerrar_la_parte_que_alguien_habia_abierto():
    w = _escritor_en_memoria()
    tres(w)
    l = Lote("uno", ambito=P1, nivel="secreto", doc="uno")
    cita = l.frase("Dora guarda la llave")
    l.afirma(l.referir(DORA), "guarda", "la llave", cita)
    publicar(w, l)
    da(w, orden("cambiar_visibilidad", [l.frases[0]["id"], cita], {"nivel": "partida"}, n="abre"))
    assert lee(w, cita)[0]
    da(w, orden("cambiar_visibilidad", [l.doc], {"nivel": "director"}, n="rebaja"))
    assert lee(w, cita)[0]


def test_cerrar_un_documento_con_el_nivel_que_ya_tenia_cierra_tambien_la_parte_que_alguien_habia_abierto():
    """Manda la orden más reciente. Su fuente la daba tan cerrada como él: que era más abierta solo se sabe porque se vuelve a cerrar todo."""
    w = _escritor_en_memoria()
    tres(w)
    l = Lote("uno", ambito=P1, nivel="secreto", doc="uno")
    cita = l.frase("Dora guarda la llave")
    hecho = l.afirma(l.referir(DORA), "guarda", "la llave", cita)
    publicar(w, l)
    da(w, orden("cambiar_visibilidad", [l.frases[0]["id"], cita, hecho], {"nivel": "partida"}, n="abre"))
    assert lee(w, cita)[0]
    da(w, orden("cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="cierra"))
    assert nodo(w, M.FRAGMENTO, l.frases[0]["id"])["nivel"] == nodo(w, M.EVIDENCIA, cita)["nivel"] == "secreto"
    assert not lee(w, cita)[0] and not leer(w, lambda b: ver_afirmacion(b, hecho, jugador(b, P1, None, 99))).visible


def test_abrir_una_cita_no_basta_si_alguien_cerro_su_documento():
    """Ni para quien juega, ni para quien dirige sin ver secretos, ni para el motor."""
    w = _escritor_en_memoria()
    tres(w)
    l = Lote("uno", ambito=P1, nivel="partida", doc="uno")
    zoe = l.entidad("Zoe", cita := l.frase("Zoe guarda la llave"))
    publicar(w, l)
    corregir(w, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="cierra")
    corregir(w, "cambiar_visibilidad", [zoe, l.frases[0]["id"], cita], {"nivel": "partida"}, n="abre")
    corregir(w, "cambiar_visibilidad", [zoe], {"nivel": "partida", "ambito_id": P1.ambito_id, "elementos": [
        elemento("nombre", zoe, "Zoe").model_dump(mode="json")]}, n="nombre")
    dirige = quien_dirige_sin_secretos(w)
    assert nodo(w, M.EVIDENCIA, cita)["nivel"] == "partida"

    def lo_que_ven():
        fichas = CandidatasPublicadas(w.almacen, Vectores()).get(V, [zoe], alcance=AlcanceConsulta.de_ambito(P1, "partida"))
        toca = w.alcance_de(orden("cambiar_visibilidad", [cita], {"nivel": "director"}, n="consulta"), lectores=dirige)
        return lee(w, cita)[0], cita in {e.id for e in toca.elementos}, [e.quote for f in fichas for e in f.evidences]
    assert lo_que_ven() == (False, False, [])
    corregir(w, "cambiar_visibilidad", [l.doc], {"nivel": "partida"}, n="el documento")
    assert lo_que_ven() == (True, True, ["Zoe guarda la llave"])


def test_entre_revelar_la_cita_y_cerrar_su_documento_manda_lo_ultimo():
    w = _escritor_en_memoria()
    bruno, dirige = tres(w), quien_dirige_sin_secretos(w)
    ana = ent("Ana")
    l, cita, _ = con_una_cita(w)
    da(w, revelar("evidencia", cita, bruno))
    cierra = orden("cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="una")
    dicen = {quien: w.alcance_de(cierra, lectores=quien_dirige_sin_secretos(w, *LECTORES[quien])).dejan_de_leer for quien in ("dirige", "nadie")}
    suya = dicha(M.EVIDENCIA, cita)
    assert dicen == {"dirige": {suya: [bruno]}, "nadie": {suya: [A_ALGUIEN]}}
    r = w.apply_correction(cierra, lectores=dirige)
    assert (r.state, r.dejan_de_leer) == ("publicado", {suya: [bruno]}) and lee(w, cita, bruno) == (False, None)
    # Revelarla después se la abre a esa persona, y solo a ella; del documento no se le dice nada.
    r = da(w, revelar("evidencia", cita, ana, n="2"))
    assert r.revelada_aunque_cerrado == {cita: [l.doc]}
    assert [lee(w, cita, x) for x in (ana, bruno, None)] == [(True, None), (False, None), (False, None)]
    # Volver a cerrarlo se la vuelve a cerrar; y deshacer ese cierre es como si no se hubiera dado.
    otra = orden("cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="otra")
    assert da(w, otra).dejan_de_leer == {suya: [ana]} and lee(w, cita, ana) == (False, None)
    da(w, orden("deshacer", [l.doc], undo_of=otra.correction_id))
    assert [lee(w, cita, x)[0] for x in (ana, bruno)] == [True, False]


class ComoLaWeb:
    """Lo que tiene la instantánea con la que lee la web (`s9k_web.instantanea`): nada de listar, y sin lo que no carga."""
    NO_CARGA = {M.RECIBO, M.CLASIFICACION, M.BLOQUEO_FUSION, M.CLAVE_HISTORICA, M.LOTE, M.TEXTO}

    def __init__(self, b):
        self._b, self.vault_id = b, b.vault_id

    def nodo(self, etiqueta, ident):
        assert etiqueta not in self.NO_CARGA
        return self._b.nodo(etiqueta, ident)

    def buscar(self, etiqueta, campo, valores):
        assert etiqueta not in self.NO_CARGA
        return self._b.buscar(etiqueta, campo, valores)

    def precargar(self, etiqueta, ids):
        assert etiqueta not in self.NO_CARGA


def test_quien_solo_lee_lo_publicado_sabe_si_se_ve_la_cita():
    w = _escritor_en_memoria()
    bruno = tres(w)
    l, cita, _ = con_una_cita(w)
    da(w, orden("cambiar_visibilidad", [l.doc], {"nivel": "secreto"}))
    da(w, revelar("evidencia", cita, bruno))
    assert [leer(w, lambda b, x=x: visible(ComoLaWeb(b), M.EVIDENCIA, cita, jugador(b, P1, x, 99))) for x in (bruno, None)] == [True, False]


def test_volver_a_revelar_la_cita_despues_de_cerrar_su_documento_es_otra_orden():
    w = _escritor_en_memoria()
    tres(w)
    ana, secretos = ent("Ana"), quien_dirige_sin_secretos(w, *LECTORES["secretos"])
    l, cita, _ = con_una_cita(w)
    da(w, revelar("evidencia", cita, ana))
    dada, = nodos(w, M.REVELACION)

    def libre():
        a = Destinatario(tipo="personaje", id=ana)
        return leer(w, lambda b: generacion_libre(b, P1.ambito_id, [elemento("evidencia", cita)], a, dada["session_id"], secretos))
    assert libre() == (None, None)
    for n in ("una", "otra"):
        da(w, orden("cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n=n))
        assert lee(w, cita, ana) == (False, None) and libre() == (0, None)
        r = da(w, revelar("evidencia", cita, ana, n=f"tras {n}"))
        assert (r.revelaciones_aplicadas, r.revelada_aunque_cerrado) == (1, {cita: [l.doc]})
        assert lee(w, cita, ana) == (True, None) and libre() == (None, None)
    antes = nodos(w, M.REVELACION)
    assert da(w, revelar("evidencia", cita, ana, n="de más")).revelaciones_aplicadas == 0
    assert nodos(w, M.REVELACION) == antes and len(nodos(w, M.CONCESION)) == 1


@pytest.mark.parametrize("cierra", ["el documento", "el fragmento"])
def test_un_hecho_no_se_lee_por_una_cita_que_no_se_ve(cierra):
    """La cita y el hecho se abrieron después; lo que tiene encima, no."""
    w = _escritor_en_memoria()
    tres(w)
    l, cita, hecho = con_una_cita(w)
    encima, demas = [l.doc, l.frases[0]["id"]][::1 if cierra == "el documento" else -1]
    corregir(w, "cambiar_visibilidad", [encima], {"nivel": "secreto"}, n="cierra")
    corregir(w, "cambiar_visibilidad", [demas, cita, hecho], {"nivel": "partida"}, n="abre")

    def se_lee():
        return leer(w, lambda b: ver_afirmacion(b, hecho, jugador(b, P1, None, 99))).visible
    assert nodo(w, M.EVIDENCIA, cita)["nivel"] == nodo(w, M.AFIRMACION, hecho)["nivel"] == "partida" and not se_lee()
    corregir(w, "cambiar_visibilidad", [encima], {"nivel": "partida"}, n="lo de encima")
    assert se_lee()


def test_confirmar_la_cita_no_se_la_quita_a_quien_se_la_revelaron():
    """La cita y su fragmento son secretos por su fuente. Solo cuenta lo que una persona cierra encima de ella."""
    w = _escritor_en_memoria()
    tres(w)
    ana = ent("Ana")
    l = Lote("uno", ambito=P1, nivel="secreto", doc="uno")
    l.afirma(l.referir(DORA), "guarda", "la llave", cita := l.frase("Dora guarda la llave"))
    publicar(w, l)
    da(w, revelar("evidencia", cita, ana))
    assert lee(w, cita, ana)[0]
    assert da(w, orden("cambiar_visibilidad", [cita], {"nivel": "secreto"}, n="confirma")).dejan_de_leer == {}
    assert lee(w, cita, ana)[0] and da(w, revelar("evidencia", cita, ana, n="de más")).revelaciones_aplicadas == 0
    da(w, orden("cambiar_visibilidad", [l.frases[0]["id"]], {"nivel": "secreto"}, n="el fragmento"))
    assert not lee(w, cita, ana)[0]
    assert da(w, revelar("evidencia", cita, ana, n="otra vez")).revelaciones_aplicadas == 1 and lee(w, cita, ana)[0]


def lo_que_oyen_todos(w, otra_parte=None):
    """Una fuente propone revelar un hecho y su cita a quienes estaban: lo aplica la regla. `otra_parte`: el nivel de otra del documento."""
    l = Lote("oido", ambito=P1, nivel="grupo", sesion=3, doc="oido")
    cita = l.frase("Dora guarda la llave")
    hecho = l.afirma(l.referir(DORA), "guarda", "la llave", cita)
    l.propone([elemento("afirmacion", hecho).model_dump(mode="json"), elemento("evidencia", cita).model_dump(mode="json")],
              {"tipo": "participantes_sesion", "resolution": "resuelta"}, l.frase("Todos lo oyen", nivel="partida"))
    if otra_parte:
        l.frase("Y algo más", nivel=otra_parte, citada=False)
    publicar(w, l)
    return l, cita, hecho


def test_lo_que_concedio_la_regla_deja_de_leerse_si_alguien_cierra_la_cita_y_lo_que_revelo_una_persona_no():
    w = _escritor_en_memoria()
    bruno, ana = tres(w), ent("Ana")
    _, cita, hecho = lo_que_oyen_todos(w)
    _activar(w)
    assert w.registrar_sesion(sesion(P1, 3, [ana, bruno], compartida=True)).state == "publicado"
    dada, = nodos(w, M.REVELACION)
    assert nodos(w, M.CONCESION) and lee(w, cita, bruno)[0]
    r = da(w, orden("cambiar_visibilidad", [cita], {"nivel": "secreto"}, n="cierra"))
    assert r.dejan_de_leer == {dicha(e, i): sorted([ana, bruno]) for e, i in ((M.EVIDENCIA, cita), (M.AFIRMACION, hecho))}
    assert not lee(w, cita, bruno)[0] and not la_lee(w, M.AFIRMACION, hecho, bruno)      # el hecho no tenía otra cita
    # Una persona ordena la misma revelación: ahora sí cuenta, y desde entonces manda el contrato.
    dada = Revelacion.model_validate_json(dada["contenido"])
    misma = revelacion(P1, dada.elementos, dada.destinatario, 3, concedida_por="p")
    assert misma.revelacion_id == dada.revelacion_id
    r = da(w, orden("revelar", [hecho, cita], {"revelacion": misma.model_dump(mode="json")}, n="persona"))
    assert r.revelaciones_aplicadas == 1 and lee(w, cita, bruno)[0] and la_lee(w, M.AFIRMACION, hecho, bruno)
    assert da(w, orden("cambiar_visibilidad", [cita], {"nivel": "director"}, n="otra vez")).dejan_de_leer == {} and lee(w, cita, bruno)[0]
    assert la_lee(w, M.AFIRMACION, hecho, bruno)


def test_la_regla_no_concede_una_cita_que_alguien_cerro_por_su_nombre_aunque_ya_la_vean():
    w = _escritor_en_memoria()
    bruno = tres(w)
    _, cita, _ = lo_que_oyen_todos(w)
    corregir(w, "cambiar_visibilidad", [cita], {"nivel": "grupo"}, n="confirma")
    _activar(w)
    assert w.registrar_sesion(sesion(P1, 3, [ent("Ana"), bruno], compartida=True)).state == "publicado"
    assert not nodos(w, M.CONCESION) and nodos(w, M.PROPUESTA)[0]["motivo_no_aplicada"] == "cierre_incompleto"


# ----------------------------------------------------------------- lo que cierra una persona y lo que concede la regla: cualquier pieza
GRUPO = {"nivel": "grupo", "origen": "indicada_en_texto", "reason_code": "prueba", "reason_es": "lo dice el texto"}
PIEZAS = {"hecho": M.AFIRMACION, "entidad": M.ENTIDAD, "nombre": M.NOMBRE, "equivalencia": M.EQUIVALENCIA, "descripción": M.DESCRIPCION,
          "acontecimiento": M.EVENTO}


def del_grupo(w, que, doc="oido", cuando=None, motor=GRUPO):
    """Una cita a la vista de todos dice algo que es solo del grupo, y propone revelárselo a quienes estaban. Devuelve su etiqueta y su id."""
    l = Lote(doc, ambito=P1, nivel="partida", sesion=3, doc=doc)
    e = l.frase(f"Zoe, a quien llaman la Zurda, canta en la fiesta y es Dora, dice {doc}")
    zoe, fiesta = ent("Zoe"), ent("la fiesta")
    if que == "hecho":
        ref = elemento("afirmacion", l.afirma(l.referir(DORA), "guarda", "la llave", e, restriccion_propuesta=motor))
    elif que == "entidad":
        ref = elemento("entidad", l.entidad("Zoe", e, restriccion_propuesta=GRUPO))
    elif que == "nombre":
        l.entidad("Zoe", e)
        l.ents[zoe]["aliases"] = [{"text": "la Zurda", "kind": "alias", "evidence_ids": [e], "restriccion_propuesta": GRUPO}]
        ref = elemento("alias", zoe, "la Zurda")
    elif que == "equivalencia":
        ref = elemento("equivalencia_identidad", l.opera("equivalencia", [l.referir(DORA), l.referir(EVA)], e))
        l.ops[-1]["restriccion_propuesta"] = GRUPO
    elif que == "descripción":
        l.entidad("Zoe", e, description_es="Canta", description_evidence_ids=[e], restriccion_propuesta=GRUPO)
        ref = ElementoRef(tipo="descripcion", id=zoe, subclave="grupo")
    else:
        l.entidad("la fiesta", e, is_event=True)
        va = l.afirma(l.referir(DORA), "va_a", fiesta, e)
        l.eventos.append({"event_id": fiesta, "evidence_ids": [e], "claim_ids": [va], "decision": l.claims[0]["decision"],
                          "restriccion_propuesta": GRUPO, **({"time": cuando} if cuando else {})})
        ref = elemento("evento", fiesta)
    refs = [ref, *([elemento("entidad", zoe)] if que == "descripción" else [])]      # lo que la restringe restringe también a la entidad
    l.propone([r.model_dump(mode="json") for r in refs], {"tipo": "participantes_sesion", "resolution": "resuelta"}, e)
    publicar(w, l)
    r, = [r for r in nodos(w, PIEZAS[que]) if r["nivel"] == motor["nivel"] and not r.get("detalle_de")]
    return PIEZAS[que], r["id"]


def clasifica(w, etiqueta, ident, nivel, n):
    ref = ref_de(nodo(w, etiqueta, ident))
    return orden("cambiar_visibilidad", [ref.id], {"nivel": nivel, **({} if etiqueta in (M.AFIRMACION, M.ENTIDAD, M.EQUIVALENCIA) else {
        "ambito_id": P1.ambito_id, "elementos": [ref.model_dump(mode="json")]})}, n=n)


def la_lee(w, etiqueta, ident, personaje):
    def mirar(b):
        ctx = jugador(b, P1, personaje, 99)
        return ver_afirmacion(b, ident, ctx).visible if etiqueta == M.AFIRMACION else visible(b, etiqueta, ident, ctx)
    return leer(w, mirar)


def dicha(etiqueta, ident):
    return f"{etiqueta} {ident}"


def comparten(w, bruno):
    """Se registra la sesión: la regla reevalúa lo que espera."""
    assert w.registrar_sesion(sesion(P1, 3, [ent("Ana"), bruno], compartida=True)).state == "publicado"


@pytest.mark.parametrize("nivel", ["grupo", "personaje", "secreto"])
@pytest.mark.parametrize("que", PIEZAS)
def test_la_regla_no_concede_lo_que_alguien_cerro_por_su_nombre(que, nivel):
    """Tampoco si le puso un nivel de los que la regla admite. Si se deshace, sí."""
    w = _escritor_en_memoria()
    bruno = tres(w)
    etiqueta, ident = del_grupo(w, que)
    cierra = clasifica(w, etiqueta, ident, nivel, "cierra")
    da(w, cierra)
    _activar(w)
    comparten(w, bruno)
    assert not nodos(w, M.CONCESION) and nodos(w, M.PROPUESTA)[0]["motivo_no_aplicada"] == (
        "cierre_incompleto" if nivel != "secreto" else "nivel_no_admisible")
    da(w, orden("deshacer", cierra.target_ids, undo_of=cierra.correction_id))
    comparten(w, bruno)
    assert nodos(w, M.CONCESION) and la_lee(w, etiqueta, ident, bruno)


@pytest.mark.parametrize("que", PIEZAS)
def test_lo_que_concedio_la_regla_deja_de_leerse_si_alguien_lo_cierra_y_se_dice(que):
    w = _escritor_en_memoria()
    bruno, ana = tres(w), ent("Ana")
    etiqueta, ident = del_grupo(w, que)
    _activar(w)
    comparten(w, bruno)
    assert la_lee(w, etiqueta, ident, bruno)
    cierra, suya = clasifica(w, etiqueta, ident, "personaje", "cierra"), dicha(etiqueta, ident)
    previsto = w.alcance_de(cierra)
    r = da(w, cierra)
    assert not la_lee(w, etiqueta, ident, bruno)
    assert previsto.dejan_de_leer.get(suya) == r.dejan_de_leer.get(suya) == sorted([ana, bruno])
    assert suya not in previsto.siguen_revelados and suya not in r.siguen_revelados
    # Con una entidad se van sus nombres y sus hechos: consta que es así, sin decir cuáles ni cuántos.
    assert previsto.con_todo_lo_suyo == r.con_todo_lo_suyo == ([suya] if que == "entidad" else [])
    # Devolverla al nivel de su fuente no es cerrarla: vale otra vez lo que concedió la regla.
    da(w, clasifica(w, etiqueta, ident, "grupo", "la devuelve"))
    assert la_lee(w, etiqueta, ident, bruno)


@pytest.mark.parametrize("que", PIEZAS)
def test_lo_que_revelo_una_persona_sigue_leyendose_aunque_se_cierre_y_se_dice(que):
    w = _escritor_en_memoria()
    bruno = tres(w)
    etiqueta, ident = del_grupo(w, que)
    refs = [ref_de(nodo(w, etiqueta, ident)), *([elemento("entidad", ent("Zoe"))] if que == "descripción" else [])]
    rev = revelacion(P1, refs, Destinatario(tipo="personaje", id=bruno), 3, concedida_por="p")
    da(w, orden("revelar", sorted({x.id for x in refs}), {"revelacion": rev.model_dump(mode="json")}))
    cierra, suya = clasifica(w, etiqueta, ident, "secreto", "cierra"), dicha(etiqueta, ident)
    previsto = w.alcance_de(cierra)
    r = da(w, cierra)
    assert la_lee(w, etiqueta, ident, bruno)
    assert previsto.siguen_revelados.get(f"{etiqueta} {ident}") == r.siguen_revelados.get(f"{etiqueta} {ident}") == [bruno]
    assert suya not in previsto.dejan_de_leer and suya not in r.dejan_de_leer


def valen(w, etiqueta, ident, *quienes):
    """A quiénes les abre hoy algo esa pieza, con lo que carga la web."""
    return leer(w, lambda b: {c.beneficiario.id for c in concesiones_que_valen(ComoLaWeb(b), b.nodo(etiqueta, ident), de=quienes or None)})


@pytest.mark.parametrize("cierran", [("la cita", "el documento"), ("el fragmento", "la cita")])
@pytest.mark.parametrize("que", [x for x in PIEZAS if x != "entidad"])
def test_lo_que_concedio_la_regla_se_lee_mientras_quede_una_cita_que_no_cerro_nadie(que, cierran):
    """Lo dicen dos fuentes, a la vista de todos. Cerradas las dos deja de leerse, y se dice; con una, no."""
    w = _escritor_en_memoria()
    bruno, ana = tres(w), ent("Ana")
    for doc in ("oido", "contado"):
        etiqueta, ident = del_grupo(w, que, doc)
    _activar(w)
    comparten(w, bruno)
    suya, dejan = dicha(etiqueta, ident), []
    for doc, cierra in zip(("oido", "contado"), cierran):
        assert la_lee(w, etiqueta, ident, bruno) and valen(w, etiqueta, ident) == {ana, bruno} and valen(w, etiqueta, ident, bruno) == {bruno}
        e, = [e for e in nodos(w, M.EVIDENCIA) if e["cita"].endswith(doc)]
        cual = {"la cita": e["id"], "el fragmento": e["chunk_id"], "el documento": e["document_id"]}[cierra]
        o = orden("cambiar_visibilidad", [cual], {"nivel": "secreto"}, n=doc)
        dejan.append((w.alcance_de(o).dejan_de_leer.get(suya), da(w, o).dejan_de_leer.get(suya)))
    assert dejan == [(None, None), (sorted([ana, bruno]),) * 2]
    assert not la_lee(w, etiqueta, ident, bruno) and valen(w, etiqueta, ident) == set()


@pytest.mark.parametrize("que", [x for x in PIEZAS if x != "entidad"])
def test_la_regla_no_concede_lo_que_solo_sostiene_una_cita_que_alguien_cerro(que):
    w = _escritor_en_memoria()
    bruno = tres(w)
    del_grupo(w, que)
    corregir(w, "cambiar_visibilidad", [nodos(w, M.EVIDENCIA, document_id=derive_id("doc", V, "oido"))[0]["id"]], {"nivel": "grupo"}, n="cierra")
    _activar(w)
    comparten(w, bruno)
    assert not nodos(w, M.CONCESION) and nodos(w, M.PROPUESTA)[0]["motivo_no_aplicada"] == "cierre_incompleto"


@pytest.mark.parametrize("antes", [True, False])
@pytest.mark.parametrize("que", PIEZAS)
def test_bajar_lo_que_alguien_cerro_junto_con_su_documento_no_es_devolverlo_a_su_fuente(que, antes):
    """Lo del grupo se cierra a la dirección, su documento a secreto, y lo primero se pone otra vez en la dirección. `antes`: si se cerró antes
    que su documento. Reabierto el documento, tampoco vuelve; al ponerle el nivel de su fuente, sí."""
    w = _escritor_en_memoria()
    bruno, ana = tres(w), ent("Ana")
    etiqueta, ident = del_grupo(w, que)
    _activar(w)
    comparten(w, bruno)
    e, = nodos(w, M.EVIDENCIA, document_id=derive_id("doc", V, "oido"))
    assert la_lee(w, etiqueta, ident, bruno)
    if antes:
        da(w, clasifica(w, etiqueta, ident, "director", "una"))
    corregir(w, "cambiar_visibilidad", [e["document_id"]], {"nivel": "secreto"}, n="todo")
    da(w, clasifica(w, etiqueta, ident, "director", "otra"))
    assert not la_lee(w, etiqueta, ident, bruno) and valen(w, etiqueta, ident) == set()
    corregir(w, "cambiar_visibilidad", [e["document_id"]], {"nivel": "partida"}, n="abre todo")
    corregir(w, "cambiar_visibilidad", [e["chunk_id"], e["id"]], {"nivel": "partida"}, n="abre la cita")
    assert lee(w, e["id"], bruno)[0] and nodo(w, etiqueta, ident)["nivel"] == "director"
    assert not la_lee(w, etiqueta, ident, bruno) and valen(w, etiqueta, ident) == set()
    da(w, clasifica(w, etiqueta, ident, "grupo", "la devuelve"))
    assert valen(w, etiqueta, ident) == {ana, bruno}


def test_bajar_la_cita_que_alguien_cerro_junto_con_su_documento_tampoco():
    w = _escritor_en_memoria()
    bruno = tres(w)
    l, cita, _ = lo_que_oyen_todos(w)
    _activar(w)
    comparten(w, bruno)
    assert lee(w, cita, bruno)[0]
    for n, (cual, nivel) in enumerate(((cita, "director"), (l.doc, "secreto"), (cita, "director"), (l.doc, "partida"))):
        corregir(w, "cambiar_visibilidad", [cual], {"nivel": nivel}, n=str(n))
    assert not lee(w, cita, bruno)[0] and valen(w, M.EVIDENCIA, cita) == set()


def test_cerrar_lo_que_alguien_abrio_y_bajarlo_despues_no_devuelve_lo_que_concedio_la_regla():
    """Era secreto y alguien lo dejó a la vista de la partida; lo cierra y luego lo pasa a la dirección, que es menos que lo que decía su fuente."""
    w = _escritor_en_memoria()
    bruno = tres(w)
    etiqueta, ident = del_grupo(w, "hecho", motor={**GRUPO, "nivel": "secreto"})
    da(w, clasifica(w, etiqueta, ident, "partida", "abre"))
    _activar(w)
    comparten(w, bruno)
    assert valen(w, etiqueta, ident) == {ent("Ana"), bruno}  # lo concedió la regla
    for nivel in ("secreto", "director"):
        da(w, clasifica(w, etiqueta, ident, nivel, nivel))
        assert not la_lee(w, etiqueta, ident, bruno) and valen(w, etiqueta, ident) == set()


# ----------------------------------------------------------------- el documento sin clasificar o denegado
@pytest.mark.parametrize("como", ["nadie lo clasificó", "sus partes no se comparan", "alguien lo denegó"])
def test_una_cita_no_se_lee_mientras_su_documento_este_sin_clasificar_o_denegado(como):
    """Aunque alguien la abra con su fragmento, o la revele: se avisa, y hay que abrir el documento."""
    w = _escritor_en_memoria()
    bruno = tres(w)
    l = Lote("uno", ambito=P1, nivel="pendiente_clasificacion" if como == "nadie lo clasificó" else "partida", doc="uno")
    hecho = l.afirma(l.referir(DORA), "guarda", "la llave", cita := l.frase("Dora guarda la llave"))
    if como == "sus partes no se comparan":
        for nivel in ("director", "referencia"):
            l.frase(f"Algo de {nivel}", nivel=nivel, citada=False)
    publicar(w, l)
    if como == "alguien lo denegó":
        corregir(w, "cambiar_visibilidad", [l.doc], {"nivel": "denegado"}, n="deniega")

    def se_leen():
        return lee(w, cita, bruno)[0], la_lee(w, M.AFIRMACION, hecho, bruno)
    assert nodo(w, M.DOCUMENTO, l.doc)["nivel"] == ("denegado" if como == "alguien lo denegó" else "pendiente_clasificacion")
    assert se_leen() == (False, False)
    avisa = {dicha(M.EVIDENCIA, cita): [dicha(M.DOCUMENTO, l.doc)]}
    abre = orden("cambiar_visibilidad", [l.frases[0]["id"], cita, hecho], {"nivel": "partida"}, n="abre")
    previsto, r = w.alcance_de(abre), da(w, abre)
    assert previsto.siguen_sin_verse == r.siguen_sin_verse == avisa
    # Lo que se dice con una cita que alguien denegó no se abre por su nombre: se dice qué orden habría que deshacer.
    deniega = {hecho: [derive_id("cor", V, "cambiar_visibilidad", "deniega")]} if como == "alguien lo denegó" else {}
    assert previsto.denegado_por == r.denegado_por == deniega
    assert nodo(w, M.EVIDENCIA, cita)["nivel"] == "partida" and se_leen() == (False, False)
    r = da(w, revelar("evidencia", cita, bruno))
    assert (r.siguen_sin_verse, r.revelada_aunque_cerrado) == (avisa, {}) and not se_leen()[0]
    r = da(w, orden("cambiar_visibilidad", [l.doc], {"nivel": "partida"}, n="el documento"))
    assert r.siguen_sin_verse == {} and se_leen() == (True, not deniega)


def test_la_regla_no_concede_una_cita_de_un_documento_sin_clasificar():
    w = _escritor_en_memoria()
    bruno = tres(w)
    l, *_ = lo_que_oyen_todos(w, otra_parte="referencia")
    assert nodo(w, M.DOCUMENTO, l.doc)["nivel"] == "pendiente_clasificacion"
    _activar(w)
    comparten(w, bruno)
    assert not nodos(w, M.CONCESION) and nodos(w, M.PROPUESTA)[0]["motivo_no_aplicada"] == "cierre_incompleto"


def test_poner_denegado_en_una_copia_para_no_ensenarla_no_es_que_alguien_la_cerrara():
    copia = {"id": "d", "elemento_clave": "documento|d", "nivel": "denegado", "nivel_humano": True, "en_bloque": True, "niveles_origen": ["partida"]}
    assert [(cerrado_por_alguien(x), sin_abrir(x)) for x in (copia, {**copia, NIVEL_DE_VERDAD: "partida"})] == [(True, True), (False, False)]


def test_si_una_persona_repite_lo_que_dio_la_regla_antes_de_que_se_cierre_cuenta_como_suyo():
    w = _escritor_en_memoria()
    bruno = tres(w)
    etiqueta, ident = del_grupo(w, "hecho")
    _activar(w)
    comparten(w, bruno)
    dada = Revelacion.model_validate_json(nodos(w, M.REVELACION)[0]["contenido"])

    def libre():
        return leer(w, lambda b: generacion_libre(b, P1.ambito_id, dada.elementos, dada.destinatario, dada.session_id))
    misma = revelacion(P1, dada.elementos, dada.destinatario, 3, concedida_por="p")
    assert libre() == (0, None)
    assert da(w, orden("revelar", [ident], {"revelacion": misma.model_dump(mode="json")}, n="persona")).revelaciones_aplicadas == 1
    assert nodos(w, M.REVELACION)[0]["repetida_en"] and libre() == (None, None)
    assert da(w, orden("revelar", [ident], {"revelacion": misma.model_dump(mode="json")}, n="de más")).revelaciones_aplicadas == 0
    r = da(w, clasifica(w, etiqueta, ident, "secreto", "cierra"))
    assert la_lee(w, etiqueta, ident, bruno) and r.dejan_de_leer == {} and dicha(etiqueta, ident) in r.siguen_revelados


@pytest.mark.parametrize("cerrado", ["el que queda", "el que se le une"])
def test_lo_que_se_cerro_de_un_hecho_vale_para_el_que_es_el_mismo(cerrado):
    """La regla concedió uno; otro, que alguien cerró, pasa a ser el mismo al fundir sus entidades."""
    w = _escritor_en_memoria()
    bruno, hechos = tres(w), {}
    _, hechos[DORA] = del_grupo(w, "hecho")
    l = Lote("otro", ambito=P1, nivel="grupo", doc="otro")
    l.afirma(l.referir(EVA), "guarda", "la llave", l.frase("Eva guarda la llave"))
    publicar(w, l)
    hechos[EVA], = [r["id"] for r in nodos(w, M.AFIRMACION) if r["id"] != hechos[DORA]]
    _activar(w)
    comparten(w, bruno)
    assert la_lee(w, M.AFIRMACION, hechos[DORA], bruno)
    corregir(w, "cambiar_visibilidad", [hechos[EVA]], {"nivel": "personaje"}, n="cierra")
    assert la_lee(w, M.AFIRMACION, hechos[DORA], bruno)
    queda, se_une = (EVA, DORA) if cerrado == "el que queda" else (DORA, EVA)
    corregir(w, "fusionar", [se_une], {"superviviente": queda, "revela_identidad": True})
    assert not any(la_lee(w, M.AFIRMACION, i, bruno) for i in hechos.values())


def test_lo_que_se_cerro_de_un_acontecimiento_vale_para_el_que_es_uno_con_el():
    w = _escritor_en_memoria()
    bruno = tres(w)
    del_grupo(w, "acontecimiento")
    celebran(w, "otra", "partida", de="la verbena")
    _activar(w)
    comparten(w, bruno)
    corregir(w, "fusionar", [VERBENA], {"superviviente": FIESTA, "revela_identidad": True})
    assert la_lee(w, M.EVENTO, FIESTA, bruno)
    r = da(w, clasifica(w, M.EVENTO, VERBENA, "personaje", "cierra"))
    assert not la_lee(w, M.EVENTO, FIESTA, bruno) and r.dejan_de_leer[f"{M.EVENTO} {FIESTA}"] == sorted([ent("Ana"), bruno])


def test_cerrar_un_acontecimiento_que_concedio_la_regla_cierra_tambien_su_fecha():
    w = _escritor_en_memoria()
    bruno = tres(w)
    etiqueta, ident = del_grupo(w, "acontecimiento", cuando={**EN_1204, "start": "1204", "original_text": "en 1204"})
    fecha, = [r["id"] for r in nodos(w, M.EVENTO) if r.get("detalle_de")]
    _activar(w)
    comparten(w, bruno)
    assert la_lee(w, etiqueta, fecha, bruno)
    da(w, clasifica(w, etiqueta, ident, "personaje", "cierra"))
    assert not la_lee(w, etiqueta, fecha, bruno)


@pytest.mark.parametrize("caso", ["cerrado", "vuelve a cerrarse"])
def test_la_regla_automatica_no_abre_una_cita_de_un_fragmento_que_cerro_una_persona(caso):
    """La propuesta lleva la cita. A ella la abrió alguien después; el fragmento, no, o se deshizo que lo abrieran. Del hecho nadie decide:
    confirmar su nivel sería cerrarlo, y la regla no lo concedería por eso."""
    w = _escritor_en_memoria()
    bruno = tres(w)
    l, cita, _ = lo_que_oyen_todos(w)
    trozo = l.frases[0]["id"]
    corregir(w, "cambiar_visibilidad", [trozo], {"nivel": "personaje"}, n="cierra")
    abre = orden("cambiar_visibilidad", [trozo], {"nivel": "grupo"}, n="abre")
    if caso == "vuelve a cerrarse":
        da(w, abre)
    corregir(w, "cambiar_visibilidad", [cita], {"nivel": "grupo"}, n="la cita")
    _activar(w)
    assert w.registrar_sesion(sesion(P1, 3, [ent("Ana"), bruno], compartida=True)).state == "publicado"
    if caso == "vuelve a cerrarse":
        assert nodos(w, M.CONCESION) and lee(w, cita, bruno) == (True, None)
        da(w, orden("deshacer", [trozo], undo_of=abre.correction_id))
    else:
        assert not nodos(w, M.CONCESION) and nodos(w, M.PROPUESTA)[0]["motivo_no_aplicada"] == "cierre_incompleto"
    assert nodo(w, M.EVIDENCIA, cita)["nivel"] == "grupo" and lee(w, cita, bruno) == (False, None)


def test_que_una_persona_cerrara_el_documento_viaja_con_el():
    w = _escritor_en_memoria()
    l = Lote("uno", ambito=P1, nivel="partida", doc="uno")
    l.entidad("Zoe", cita := l.frase("Zoe guarda la llave"))
    publicar(w, l)
    corregir(w, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, n="cierra")
    mover(w, l, P2)
    corregir(w, "cambiar_visibilidad", [l.frases[0]["id"], cita], {"nivel": "partida"}, n="abre")

    def se_lee():
        return leer(w, lambda b: visible(b, M.EVIDENCIA, cita, jugador(b, P2, None, 99)))
    assert nodo(w, M.EVIDENCIA, cita)["nivel"] == "partida" and not se_lee()
    corregir(w, "cambiar_visibilidad", [l.doc], {"nivel": "partida"}, n="el documento")
    assert se_lee()


@pytest.mark.parametrize("ve_el_fragmento", [False, True])
def test_a_quien_no_ve_el_fragmento_no_se_le_dice_que_esta_cerrado(ve_el_fragmento):
    """Dirige, y le revelaron la cita y el hecho después de cerrar su fragmento: los lee, y no sabe por qué."""
    w = _escritor_en_memoria()
    tres(w)
    l, cita, hecho = con_una_cita(w)
    corregir(w, "cambiar_visibilidad", [l.frases[0]["id"]], {"nivel": "secreto"}, n="cierra")
    for tipo, ident in (("evidencia", cita), ("afirmacion", hecho)):
        da(w, revelar(tipo, ident, derive_id("usr", V, "p"), n=tipo))
    lectores = quien_dirige_sin_secretos(w, *LECTORES["secretos" if ve_el_fragmento else "dirige"])
    corregir(w, "cambiar_visibilidad", [cita], {"nivel": "partida"}, n="abre")
    abre = orden("cambiar_visibilidad", [hecho], {"nivel": "partida"}, n="el hecho")
    assert w.alcance_de(abre, lectores=lectores).abiertas_sin_cita == ({hecho: [cita]} if ve_el_fragmento else {})
