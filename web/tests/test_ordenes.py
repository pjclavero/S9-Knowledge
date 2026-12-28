"""Órdenes administrativas, cola y desaparecidos. Cada prueba protege una garantía (mutaciones O* y T*)."""
from __future__ import annotations

import copy
import json
from collections import Counter
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from escritor_fabrica import decision, grupo, membresia

from mundo import (ANA, BRUNO, CAMPANA, EVA, OBRA, P1, P1_, P2, P2_, PUERTO, R, SOMBRA, T, TREGUA, V, Destinatario, Lote, Mundo, corregir, derive_id, elemento,
                   revelacion)
from ocultaciones import BUSCA, CANTA, COMPRA, DAMA, FUE, RETOCADO, SECRETO, abierta_de_una_nota, confesion, contado, cuaderno, dama, dos_nombres
from ocultaciones import EN_1204, cerrado_siendo_uno, contado_que_espera, enlaces_iguales, fecha_de, hecho_copiado
from ocultaciones import identidad_copiada, ocultar_pasaje, oculto, ocultos_en, reservado_por_una_frase, siendo_uno
from puesto import C_, CASI, CLAVE, Puesto
from s9k_contrato.comun import ElementoRef
from s9k_contrato.ids import ambito_raiz, sesion_id
from s9k_contrato.ejecucion import JobState, Stage
from s9k_contrato.publicacion import Correction, CorrectionOp, PublicationState, Rejection, Sesion
from s9k_contrato.web import Permiso
from s9k_integracion.errores import ErrorIntegracion, RegresoCambiado as RegresoYaEsOtro
from s9k_integracion.escritor import modelo as M
from s9k_integracion.escritor.alcance import ElementoAfectado
from s9k_integracion.escritor.contexto import NoAplicable, ref_de
from s9k_integracion.escritor.lectura import registros_del_elemento
from s9k_integracion.escritor.quien import DE_CONTROL
from s9k_web import AdministracionAccesos, Autenticacion, NoEncontrado, PeticionInvalida, Seleccion, ServicioOrdenes, SinPermiso, textos
from s9k_web.directorio import usuario_de
from s9k_web.proyeccion import Proyeccion, avisos_vivos, sin_permiso_que_los_abra
from s9k_web.vista import declaradas, todas_declaradas
from s9k_web.errores import (AbiertasSinCita, AbiertoEnOtroAmbito, AbrirUnoAUno, AmbitoNoDisponible, AmbitoYaRegistrado, AplicadaEnParte, CierreSinVer,
                             ClasificacionCambiada, DeshacerAntesOtra, DeshacerSinVer, DocumentoMasReservado, ErrorLectura, FaltaDecidir,
                             NoSePuedeCorregir, NoSePuedeDeshacer, SoloLectura,
                             FaltanPiezas, HayMasPorDecidir, NoDisponible, OrdenNoAplicable, OtraParada, RegresoCambiado, SinConfirmar, SinSeleccion,
                             RevelacionNoAdmitida, SiguenRevelados, SoloVistaPrevia,
                             VistaCambiada)


@pytest.fixture
def w(tmp_path):
    return Puesto(tmp_path, Mundo())


def clm(clave):
    return derive_id("clm", V, clave)


def af(clave):
    return elemento("afirmacion", clm(clave))


A_ANA = Destinatario(tipo="personaje", id=ANA)


def ve(w, quien, clave, **sel):
    try:
        return bool(w.abrir(quien, **sel).afirmacion(clm(clave)))
    except NoEncontrado:
        return False


def error(f, *a):
    with pytest.raises(ErrorLectura) as e:
        f(*a)
    return type(e.value), str(e.value), e.value.args


def test_quien_no_tiene_el_permiso_recibe_lo_mismo_exista_o_no_el_objeto(w):
    """El rol se decide antes de mirar el objeto; en un ámbito ajeno, ni eso."""
    o, no = w.ordenes, derive_id("clm", V, "no existe")
    rev = next(r["id"] for r in w.mundo.almacen.nodos.values() if r["id"].startswith("rev:"))
    trozo, cor = (next(r["id"] for (t, _, _), r in w.mundo.almacen.nodos.items() if t == e) for e in (M.FRAGMENTO, M.CORRECCION))
    casos = [(lambda q, a, i: o.clasificar(q, V, a, elemento("afirmacion", i), "general", "m"), clm("conoce-nadie")),
             (lambda q, a, i: o.revelar(q, V, a, [elemento("afirmacion", i)], A_ANA, None, "m"), clm("conoce-nadie")),
             (lambda q, a, i: o.revocar(q, V, a, i, "m"), rev), (lambda q, a, i: o.resolver_aviso(q, V, a, i, "general", "m"), rev),
             (lambda q, a, i: o.resolver_propuesta(q, V, a, i, True, "m"), rev), (lambda q, a, i: o.reanudar_trabajo(q, V, a, i, "m"), rev),
             (lambda q, a, i: o.resolver_desaparecido(q, V, a, i, True, "m"), rev), (lambda q, a, i: o.descartar_trabajo(q, V, a, i, "m"), rev),
             (lambda q, a, i: o.decidir_fragmento(q, V, a, i, {i: "general"}, "m"), trozo),
             (lambda q, a, i: o.que_abre(q, V, a, elemento("afirmacion", i), "secreto"), clm("conoce-nadie")),
             (lambda q, a, i: o.que_cierra(q, V, a, i, "secreto"), rev),
             (lambda q, a, i: o.resolver_regreso(q, V, a, i, "h", True, "m"), rev),
             (lambda q, a, i: o.que_deshace(q, V, a, i), cor), (lambda q, a, i: o.deshacer(q, V, a, i, "m", huella="h"), cor)]
    antes = json.dumps(sorted(map(str, w.mundo.almacen.nodos.items())))
    for f, real in casos:
        for quien, ambito, clase in (("jugador", P1_, SinPermiso), ("administradora", R, SinPermiso), ("directora2", P1_, NoEncontrado),
                                     ("directora", R, SinPermiso), ("ajena", P1_, NoEncontrado)):
            r = error(f, w[quien], ambito, real)
            assert r == error(f, w[quien], ambito, no) and r[0] is clase, (quien, r)
    assert json.dumps(sorted(map(str, w.mundo.almacen.nodos.items()))) == antes
    ultimas = [x for x in w.registro() if x["resultado"] == "denegada"]
    assert ultimas and all(x["vault_id"] is x["ambito_id"] is x["objeto"] is None for x in ultimas)


def test_lo_que_no_ve_quien_tiene_permiso_es_como_si_no_existiera(w):
    """La directora de P1 clasifica en P1, no en la bóveda; y lo de otro ámbito no se toca desde el suyo."""
    o, d = w.ordenes, w["directora"]
    no = error(o.clasificar, d, V, P1_, elemento("afirmacion", clm("no existe")), "general", "m")
    for e in (af("ana-sombra"), af("ana-puerto"), elemento("entidad", SOMBRA), elemento("nombre", ANA, "Ana")):
        assert error(o.clasificar, d, V, P1_, e, "general", "m") == no
    assert error(o.revelar, d, V, P1_, [af("ana-sombra")], A_ANA, None, "m") == no
    assert error(o.revelar, d, V, P1_, [af("eva-puerto")], Destinatario(tipo="personaje", id=SOMBRA), None, "m") == no
    assert error(o.revelar, d, V, P1_, [af("eva-puerto")], A_ANA, sesion_id(V, P2_, 1), "m") == no
    persona = Destinatario(tipo="usuario", id=usuario_de(V, w["jugador"]))       # desde la web se revela a personajes, no a personas
    assert error(o.revelar, d, V, P1_, [af("eva-puerto")], persona, None, "m") == no


def test_clasificar_y_reclasificar(w):
    o, e = w.ordenes, af("rumor")
    assert ve(w, "jugador", "rumor", ambito_id=P1_)
    o.clasificar(w["directora"], V, P1_, e, "secreto", "aún no se sabe")
    assert not ve(w, "jugador", "rumor", ambito_id=P1_) and ve(w, "directora", "rumor", ambito_id=P1_)
    o.clasificar(w["directora"], V, P1_, e, "partida", "ya se sabe")
    assert ve(w, "jugador", "rumor", ambito_id=P1_)
    hechas = [(x["accion"], x["resultado"]) for x in w.registro()[-4:]]
    assert hechas == [("clasificar", "solicitada"), ("clasificar", "hecha")] * 2
    assert error(o.clasificar, w["directora"], V, P1_, e, "pendiente_clasificacion", "m")[0] is PeticionInvalida
    assert error(o.clasificar, w["directora"], V, P1_, e, "general", " ")[0] is PeticionInvalida


def test_resolver_un_aviso_de_clasificacion(w):
    q = w.abrir("general", ambito_id=P1_)
    a = next(x for x in q.avisos() if x.elemento.tipo.value == "afirmacion")
    w.ordenes.resolver_aviso(w["general"], V, a.ambito_id, a.aviso_id, a.nivel_publicado.value, "la primera fuente manda")
    assert a.aviso_id not in {x.aviso_id for x in w.abrir("general", ambito_id=P1_).avisos()}
    assert error(w.ordenes.resolver_aviso, w["general"], V, a.ambito_id, a.aviso_id, "general", "m")[0] is NoEncontrado


def lugares(w, quien, **sel) -> list[str]:
    return [x.lugar for x in w.abrir(quien, **sel).evento(TREGUA).lugares]


def test_un_dato_contradicho_se_da_por_visto_sin_cambiar_lo_publicado(w):
    """Otra fuente sitúa la tregua en otro lugar. Se publican los dos, y el aviso los da con su cita a quien ve ambos; para que se vea uno solo
    se cierra el otro, y esa orden consta en el evento y se deshace."""
    l = Lote("otro lugar", doc="otro lugar")
    e = l.frase("La tregua se firmó en el Valle")
    l.eventos.append({"event_id": l.entidad("la tregua", e, is_event=True), "place_entity_id": l.entidad("el Valle", e), "evidence_ids": [e],
                      "decision": decision()})
    assert w.mundo.esc.publish(*l.lote()).state == "publicado"
    pendientes = lambda: [x for x in w.abrir("general").avisos() if x.clase == "contradiccion"]  # noqa: E731
    a, = pendientes()
    assert [(x.lugar, [c.quote for c in x.evidences]) for x in a.lugares] == [
        ("el Valle", ["La tregua se firmó en el Valle"]), ("Puerto", ["Ana y Bruno firmaron la tregua en 1302"])]
    assert (a.texto_es, a.fechas) == ("la tregua", [])
    assert not w.abrir("directora", ambito_id=P1_).avisos()
    resolver = lambda q, n: w.ordenes.resolver_aviso(w[q], V, R, a.aviso_id, n, "ya lo decía la crónica")  # noqa: E731
    assert error(resolver, "general", "general")[0] is PeticionInvalida and pendientes()
    assert error(resolver, "directora", None)[0] is SinPermiso and pendientes()
    resolver("general", None)
    w.lectura.publicado(V)
    assert not pendientes() and lugares(w, "general") == lugares(w, "jugador") == ["el Valle", "Puerto"]
    suyo, = a.lugares[0].piezas
    assert w.abrir("general").elemento(suyo.elemento)[0].texto_es == "la tregua, lugar: el Valle"
    w.ordenes.clasificar(w["general"], V, R, suyo.elemento, "secreto", "no se sabe si fue allí")
    w.lectura.publicado(V)
    assert lugares(w, "jugador") == ["Puerto"] and lugares(w, "general") == ["el Valle", "Puerto"]
    x, = [x for x in w.abrir("general").historial(elemento("evento", TREGUA)) if x.motivo_es == "no se sabe si fue allí"]
    assert x.deshacible and x.correction_id not in {y.correction_id for y in w.abrir("jugador").historial(elemento("evento", TREGUA))}
    w.ordenes.deshacer(w["general"], V, R, x.correction_id, "sí fue", huella=w.ordenes.que_deshace(w["general"], V, R, x.correction_id).huella)
    w.lectura.publicado(V)
    assert lugares(w, "jugador") == ["el Valle", "Puerto"]


@pytest.mark.parametrize("cual", ["cronica", "otro lugar"])
@pytest.mark.parametrize("nivel, sale", [(None, True), ("secreto", True), ("denegado", False), ("lo cerró alguien", False)])
def test_el_aviso_de_dos_datos_no_sale_si_no_se_puede_leer_la_cita_de_uno_de_los_dos(w, cual, nivel, sale):
    """Sale al que clasifica sin ver lo secreto, y solo si lee las dos citas, que siguen abiertas. De un documento secreto por su fuente, que no
    cerró nadie, la lee sin él, y el aviso no dice de cuál es; de uno denegado, o que cerró una persona, no la
    lee."""
    l = Lote("otro lugar", doc="otro lugar")
    e = l.frase("La tregua se firmó en el Valle")
    l.eventos.append({"event_id": l.entidad("la tregua", e, is_event=True), "place_entity_id": l.entidad("el Valle", e), "evidence_ids": [e],
                      "decision": decision()})
    w.mundo.lote(l)
    doc = derive_id("doc", V, cual)
    nodos = w.mundo.almacen.nodos
    if nivel == "lo cerró alguien":
        pone(w, doc, "secreto", "no lo lee nadie")
        antes, nodos = nodos, w.mundo.almacen.nodos          # cada orden deja otro diccionario: el de antes sigue como estaba
        # Cerrarlo cierra lo suyo. Se deja como estaba todo menos él: solo él impide leer la cita.
        nodos.update({k: r for k, r in antes.items() if k[0] not in (M.DOCUMENTO, M.BOVEDA)})
        assert nodos[(M.DOCUMENTO, V, doc)]["nivel_humano"]
    elif nivel:
        nodos[(M.DOCUMENTO, V, doc)]["nivel"] = nivel
    w.accesos.fijar_permisos(w.raiz, V, w["general"], R, sorted({*CASI} - {"dirigir", "ver_secreto"}), "m")   # dirigir ya da lo secreto
    w.lectura.publicado(V)
    q = w.abrir("general")
    suyos = [x for x in q.avisos() if x.clase == "contradiccion"]
    assert len(suyos) == sale and q._p.ve_registro(M.DOCUMENTO, doc) is (nivel is None)
    assert all((doc in x.model_dump_json()) is (nivel is None) and len(x.evidences) == 2 for x in suyos)


def test_un_dato_de_la_partida_que_no_coincide_con_el_de_la_boveda_se_da_por_visto_en_la_partida(w):
    """El aviso lleva como elemento el de arriba, que en la partida no tiene ningún registro."""
    otro = next(n for n in ("el Valle", "el Cerro", "la Ermita", "el Soto", "la Vega", "el Pinar") if derive_id("ent", V, n) > PUERTO)
    l = Lote("diario otro", ambito=P1, nivel="partida", doc="diario otro")
    e = l.frase(f"La tregua se firmó en {otro}")
    l.eventos.append({"event_id": l.entidad("la tregua", e, is_event=True), "place_entity_id": l.entidad(otro, e), "evidence_ids": [e], "decision": decision()})
    w.mundo.lote(l)
    w.lectura.publicado(V)
    pendientes = lambda: [x for x in w.abrir("directora", ambito_id=P1_).avisos() if x.clase == "contradiccion"]  # noqa: E731
    a, = pendientes()
    assert a.ambito_id == P1_ and w.mundo.almacen.nodos[(M.EVENTO, V, a.elemento.id)]["ambito_id"] == R            # si no, no se prueba nada
    assert {x.lugar for x in a.lugares} == {"Puerto", otro} == {*lugares(w, "jugador", ambito_id=P1_)} and lugares(w, "general") == ["Puerto"]
    w.ordenes.resolver_aviso(w["directora"], V, P1_, a.aviso_id, None, "en la partida es así")
    w.lectura.publicado(V)
    assert not pendientes()


def test_antes_de_abrir_un_evento_se_dice_que_no_se_vera_mientras_su_cita_siga_cerrada(w):
    l = Lote("fiesta", ambito=P1, nivel="secreto", doc="fiesta")
    cita = l.frase("Habrá una fiesta en el molino")
    fiesta = elemento("evento", l.entidad("la fiesta", cita, is_event=True))
    l.eventos.append({"event_id": fiesta.id, "evidence_ids": [cita], "decision": decision()})
    w.mundo.lote(l)
    w.lectura.publicado(V)
    o, d = w.ordenes, w["directora"]
    v = o.que_abre(d, V, P1_, fiesta, "partida")
    x, = v.sin_cita
    assert (x.elemento, [c.evidence_id for c in x.citas]) == (fiesta, [cita]) and o.que_abre(d, V, P1_, fiesta, "secreto").huella is None
    assert error(lambda: o.clasificar(d, V, P1_, fiesta, "partida", "m", vista=""))[0] is VistaCambiada
    assert o.clasificar(d, V, P1_, fiesta, "partida", "m", vista=v.huella).sin_cita == v.sin_cita


# ------------------------------------------------------------- órdenes de varias piezas
def fallar(w, monkeypatch, cual, despues=False):
    """La corrección número `cual` falla, antes o DESPUÉS de publicarse. Devuelve las que se publicaron."""
    real, vistas, hechas = w.mundo.esc.apply_correction, [], []

    def f(c, **kw):
        vistas.append(c)
        if len(vistas) == cual and not despues:
            raise RuntimeError("caída de prueba")
        r = real(c, **kw)
        hechas.append(c)
        if len(vistas) == cual:
            raise RuntimeError("caída de prueba")
        return r
    monkeypatch.setattr(w.mundo.esc, "apply_correction", f)
    return hechas


def en_parte(f):
    with pytest.raises(AplicadaEnParte) as e:
        f()
    return set(e.value.aplicadas), set(e.value.pendientes), e.value.sin_confirmar


def test_un_fragmento_a_medias_dice_que_falta_y_repetir_no_duplica(w, monkeypatch):
    o, d = w.ordenes, w["directora"]
    o.clasificar(d, V, P1_, af("rumor"), "secreto", "m")
    trozo, hechos = ids_del(trozo_de(w, "directora", "diario1", "robó el grano"))
    niveles = {**dict.fromkeys(trozo, "secreto"), hechos[0]: "partida"}
    decidir = lambda: o.decidir_fragmento(d, V, P1_, trozo[0], niveles, "m")  # noqa: E731
    hechas = fallar(w, monkeypatch, 2)
    assert en_parte(decidir) == (set(trozo), set(hechos), [])
    x = w.registro()[-1]
    assert x["resultado"] == "rechazada" and json.loads(x["detalle"])["pendientes"] == 1
    decidir()
    assert [set(c.target_ids) for c in hechas] == [set(trozo), set(hechos)]


# ------------------------------------------------------------- un nombre y aquello en lo que se lee
VIO, TEME, RETRATO = "Eva vio a la dama gris en la ermita", "Nube — teme — a la Dama Gris", "Huye de la Dama Gris"


@pytest.fixture
def con_dama(w):
    """La nombran dos citas públicas, otra de P1, el valor de una afirmación, una descripción y el título de un documento."""
    dama(w.mundo)
    l = Lote("vista", ambito=P1, nivel="partida", doc="vista")
    l.afirma(l.referir(EVA), "vio", "una sombra", l.frase(VIO), clave="vista")
    w.mundo.lote(l)
    l = Lote("nube", doc="la dama gris")
    a = l.frase("Nube la teme")
    l.afirma(l.entidad("Nube", a, description_es=RETRATO, description_evidence_ids=[a]), "teme", "a la Dama Gris", a, clave="nube")
    w.mundo.lote(l)
    w.nombre = elemento("nombre", DAMA, "la Dama Gris")
    w.hay = {x.pieza.texto_es.strip("«»"): x for x in w.ordenes.donde_se_lee(w["general"], V, R, w.nombre, "secreto").piezas}
    w.cerrar = lambda piezas=None: w.ordenes.clasificar(w["general"], V, R, w.nombre, "secreto", "m", piezas=piezas)
    return w


def test_ocultar_un_nombre_obliga_a_decidir_todo_aquello_en_lo_que_se_lee(con_dama):
    w, cerrar = con_dama, con_dama.cerrar
    assert set(w.hay) == {BUSCA, FUE, VIO, TEME, RETRATO} and w.hay[VIO].ambito_id == P1_ and all(x.decidible for x in w.hay.values())
    assert error(w.ordenes.donde_se_lee, w["directora"], V, R, w.nombre, "secreto")[0] is SinPermiso
    todas = {x.clave: "secreto" for x in w.hay.values()}
    visto = lambda: w.abrir("jugador", ambito_id=P1_).exportar().decode()  # noqa: E731
    antes = visto()
    assert all(x in antes for x in (BUSCA, FUE, VIO, "a la Dama Gris", RETRATO))
    for x in w.hay.values():                                                     # con una sola que falte, no se hace nada
        assert error(cerrar, {k: v for k, v in todas.items() if k != x.clave})[0] is FaltanPiezas
    assert error(cerrar, {**todas, derive_id("evd", V, "no existe"): "secreto"})[0] is NoEncontrado and visto() == antes
    r = cerrar({**todas, w.hay[FUE].clave: "general"})
    assert [x.clave for x in r.piezas] == [w.hay[FUE].clave] and textos.NOMBRE_SE_LEE in r.aviso_es
    assert r.titulos and textos.NOMBRE_EN_TITULOS in r.aviso_es and textos.NOMBRE_LIMITES in r.aviso_es
    assert FUE in visto() and not any(x in visto() for x in (BUSCA, VIO, "a la Dama Gris", RETRATO))
    r = cerrar({w.hay[FUE].clave: "secreto"})
    assert not r.piezas and textos.NOMBRE_SE_LEE not in r.aviso_es and "la Dama Gris" not in visto()


def test_el_aviso_es_el_mismo_alcance_o_no_otros_ambitos(con_dama):
    """No dice si hay algo donde no llega: con una nota personal de alguien que lo nombra, la respuesta es la misma que sin ella."""
    w = con_dama
    mirar = lambda: w.ordenes.donde_se_lee(w["general"], V, R, w.nombre, "secreto")  # noqa: E731
    r = mirar()
    suena(w, ambito=P1, nivel="usuario")
    assert mirar() == r and len(r.piezas) == 5 and "Ana sueña" not in r.model_dump_json()
    assert r.aviso_es == f"{textos.NOMBRE_SE_LEE} {textos.NOMBRE_EN_TITULOS} {textos.NOMBRE_LIMITES}"


def test_ocultar_un_nombre_a_medias_se_puede_repetir(con_dama, monkeypatch):
    w = con_dama
    todas, retrato = {x.clave: "secreto" for x in w.hay.values()}, w.hay[RETRATO]
    hechas = fallar(w, monkeypatch, 2)                                            # citas y afirmaciones; descripciones; nombre
    aplicadas, pendientes, dudosas = en_parte(lambda: w.cerrar(todas))
    assert aplicadas == set(todas) - {retrato.clave} and retrato.clave in pendientes and len(pendientes) == 2 and not dudosas
    assert not w.cerrar(todas).piezas
    assert [set(c.target_ids) for c in hechas] == [aplicadas, {retrato.pieza.elemento.id}, {DAMA}]


def test_una_confirmacion_perdida_no_se_da_por_fallo(con_dama, monkeypatch):
    w = con_dama
    hechas = fallar(w, monkeypatch, 1, despues=True)
    assert not w.cerrar({x.clave: "secreto" for x in w.hay.values()}).piezas and len(hechas) == 3


def suena(w, **kw):
    l = Lote("entretanto", doc="entretanto", **kw)
    l.afirma(l.referir(ANA), "suena_con", "algo", l.frase("Ana sueña con la Dama Gris"), clave="entretanto")
    w.mundo.lote(l)


def test_lo_publicado_justo_despues_de_ocultar_un_nombre_se_muestra(con_dama, monkeypatch):
    w, real, veces = con_dama, con_dama.mundo.esc.apply_correction, []

    def f(c, **kw):
        r = real(c, **kw)
        veces.append(c)
        if len(veces) == 3:                                                       # el nombre, que es el último paso
            suena(w)
        return r
    monkeypatch.setattr(w.mundo.esc, "apply_correction", f)
    r = w.cerrar({x.clave: "secreto" for x in w.hay.values()})
    assert [x.pieza.texto_es for x in r.piezas] == ["«Ana sueña con la Dama Gris»"] and textos.NOMBRE_SE_LEE in r.aviso_es


# ------------------------------------------------------------- lo que cambia entre mirar y escribir
def entremedias(w, monkeypatch, hacer, cuando=lambda n: n == 1):
    """`hacer(n)`: lo que hace otra persona justo antes de que llegue al escritor la corrección número n. Devuelve las que manda la web."""
    real, mandadas, dentro = w.mundo.esc.apply_correction, [], []

    def f(c, **kw):
        if dentro:
            return real(c, **kw)
        mandadas.append(c)
        if cuando(len(mandadas)):
            dentro.append(c)
            try:
                hacer(len(mandadas))
            finally:
                dentro.clear()
        return real(c, **kw)
    monkeypatch.setattr(w.mundo.esc, "apply_correction", f)
    return mandadas


def revela(w, quien, ambito, elementos, a, sesion, motivo):
    v = w.ordenes.que_revela(quien, V, ambito, elementos, a, sesion)
    return w.ordenes.revelar(quien, V, ambito, elementos, a, sesion, motivo, huella=v.huella)


def pone(w, ident, nivel, motivo):
    corregir(w.mundo, "cambiar_visibilidad", [ident], {"nivel": nivel}, motivo)


def ida_y_vuelta(w, n=0):
    """Se cierra y se vuelve a abrir: ha cambiado, y se ve igual que antes."""
    pone(w, clm("rumor"), "secreto", f"ida {n}")
    pone(w, clm("rumor"), "partida", f"vuelta {n}")


def orden_sobre_el_rumor(w, cual):
    o, d, doc = w.ordenes, w["directora"], elemento("documento", derive_id("doc", V, "diario1"))
    ida_y_vuelta(w)                                                               # ya hay una decisión de una persona
    if cual == "afirmacion":
        return lambda: o.clasificar(d, V, P1_, af("rumor"), "secreto", "m")
    if cual == "fragmento":
        trozo, hechos = ids_del(trozo_de(w, "directora", "diario1", "robó el grano"))
        return lambda: o.decidir_fragmento(d, V, P1_, trozo[0], dict.fromkeys([*trozo, *hechos], "secreto"), "m")
    if cual == "abrir":
        return lambda: o.clasificar(d, V, P1_, doc, "general", "m")
    huella = o.que_cierra(d, V, P1_, doc.id, "secreto").huella
    return lambda: o.clasificar(d, V, P1_, doc, "secreto", "m", vista=huella)


SOBRE_EL_RUMOR = pytest.mark.parametrize("cual", ["afirmacion", "fragmento", "abrir", "cerrar"])


@SOBRE_EL_RUMOR
def test_si_cambia_lo_que_ve_no_se_aplica_y_se_le_dice(w, monkeypatch, cual):
    orden, tras = orden_sobre_el_rumor(w, cual), []

    def otra(n):
        pone(w, clm("rumor"), "general", "otra persona")
        tras.append(w.lectura.publicado(V).revision)
    mandadas = entremedias(w, monkeypatch, otra)
    assert error(orden)[0] is VistaCambiada and len(mandadas) == 1
    b = w.lectura.publicado(V)
    assert b.revision == tras[0] and b.nodo(M.AFIRMACION, clm("rumor"))["nivel"] == "general"
    x = w.registro()[-1]
    assert x["resultado"] == "rechazada" and json.loads(x["detalle"])["codigos"] == ["VISTA_CAMBIADA"]


@SOBRE_EL_RUMOR
def test_si_lo_que_ve_es_identico_se_reenvia_sin_decirle_nada(w, monkeypatch, cual):
    orden = orden_sobre_el_rumor(w, cual)
    mandadas = entremedias(w, monkeypatch, lambda n: ida_y_vuelta(w, n))
    orden()
    assert len(mandadas) == 2 and mandadas[0].payload["vista"]["revision"] < mandadas[1].payload["vista"]["revision"]
    assert w.registro()[-1]["resultado"] == "hecha"


def test_si_no_deja_de_cambiar_no_se_dice_que_haya_cambiado(w, monkeypatch):
    orden = orden_sobre_el_rumor(w, "afirmacion")
    mandadas = entremedias(w, monkeypatch, lambda n: ida_y_vuelta(w, n), cuando=lambda n: n < 20)
    clase, texto, _ = error(orden)
    assert clase is NoDisponible and "cambiado" not in texto and len(mandadas) == 4 and ve(w, "jugador", "rumor", ambito_id=P1_)


def espera_en_el_cuaderno(w):
    """Se oculta un pasaje; la versión siguiente lo trae retocado y, además, texto nuevo."""
    cuaderno(w.mundo, 1)
    ocultar_pasaje(w.mundo)
    cuaderno(w.mundo, 2, COMPRA)
    a, = [a for a in w.abrir("directora", ambito_id=P1_).avisos() if a.clase == "por_decidir"]
    return a, [e.id for e in (*a.elementos, *a.uno_a_uno)]


def test_lo_que_empieza_a_esperar_entretanto_no_se_decide_con_lo_demas(w, monkeypatch):
    a, vistos = espera_en_el_cuaderno(w)
    otro = "Nora vende flores junto al molino"
    entremedias(w, monkeypatch, lambda n: cuaderno(w.mundo, 3, COMPRA, otro))
    assert error(lambda: w.ordenes.resolver_aviso(w["directora"], V, P1_, a.aviso_id, "partida", "m", vistos=vistos))[0] is VistaCambiada
    visto = w.abrir("jugador", ambito_id=P1_).exportar()
    assert not any(x.encode() in visto for x in (RETOCADO, COMPRA, otro))


def test_un_nombre_que_se_empieza_a_leer_en_otro_sitio_no_se_da_por_oculto(con_dama, monkeypatch):
    w, todas = con_dama, {x.clave: "secreto" for x in con_dama.hay.values()}
    entremedias(w, monkeypatch, lambda n: suena(w))
    aplicadas, pendientes, dudosas = en_parte(lambda: w.cerrar(todas))
    assert aplicadas == set(todas) and len(pendientes) == 1 and not dudosas
    assert {r["nivel"] for r in w.lectura.publicado(V).buscar(M.NOMBRE, "titular_id", [DAMA])} == {"general"}
    assert error(w.cerrar, todas)[0] is FaltanPiezas                              # al repetir, se le enseña


def test_lo_que_no_alcanza_no_le_impide_ocultar_un_nombre_ni_se_le_cuenta(con_dama, monkeypatch):
    w = con_dama
    todas = {x.clave: "secreto" for x in w.hay.values()}
    mandadas = entremedias(w, monkeypatch, lambda n: suena(w, ambito=P1, nivel="usuario"))      # una nota personal: ni quien dirige todo
    r = w.cerrar(todas)
    assert not r.piezas and "Ana sueña" not in r.model_dump_json()
    vistas, ids = [c.payload["vista"] for c in mandadas], [c.correction_id for c in mandadas]
    assert [v["tras"] for v in vistas] == [[], ids[:1], ids[:2]]                  # dos pasos y el nombre: el escritor sabe que no la ve


def test_lo_ya_cerrado_que_otra_persona_reabre_a_medias_no_se_pasa_por_alto(con_dama, monkeypatch):
    w, todas = con_dama, {x.clave: "secreto" for x in con_dama.hay.values()}
    cita = w.hay[BUSCA].pieza.elemento.id
    entremedias(w, monkeypatch, lambda n: pone(w, cita, "general", "otra persona"), cuando=lambda n: n == 3)
    aplicadas, pendientes, _ = en_parte(lambda: w.cerrar(todas))
    assert aplicadas == set(todas) and len(pendientes) == 1 and w.lectura.publicado(V).nodo(M.EVIDENCIA, cita)["nivel"] == "general"


# ------------------------------------------------------------- registro
def test_toda_orden_solicitada_se_cierra_y_dice_por_que(w, monkeypatch):
    o, d = w.ordenes, w["directora"]
    real, crear = w.mundo.esc.apply_correction, w.mundo.esc.crear_ambito

    def perdida(f):
        def g(*a, **k):
            w.mundo.ok(f(*a, **k))                                                # se publicó de verdad
            raise RuntimeError("confirmación perdida")
        return g
    with monkeypatch.context() as x:
        x.setattr(w.mundo.esc, "apply_correction", perdida(real))
        revela(w, d, P1_, [af("conoce-nadie")], A_ANA, sesion_id(V, P1_, 2), "se lo cuenta Eva")    # consta publicada: se da por hecha
    monkeypatch.setattr(w.mundo.esc, "crear_ambito", perdida(crear))
    assert error(o.crear_ambito, w["administradora"], V, R, "campana", "Otra", "m")[0] is SinConfirmar
    fallar(w, monkeypatch, 1)
    with pytest.raises(RuntimeError):                                                # consta que no se aplicó
        o.clasificar(d, V, P1_, af("rumor"), "secreto", "m")
    filas = [(x["accion"], x["resultado"], json.loads(x["detalle"])) for x in w.registro()[-6:]]
    assert [(a, r) for a, r, _ in filas] == [("revelar", "solicitada"), ("revelar", "hecha"), ("crear_ambito", "solicitada"),
                                             ("crear_ambito", "sin_confirmar"), ("clasificar", "solicitada"), ("clasificar", "fallida")]
    assert filas[0][2]["motivo"] == "se lo cuenta Eva" and all(filas[i][2]["orden"] == filas[i + 1][2]["orden"] for i in (0, 2, 4))


def test_un_nombre_se_reconoce_por_palabras_enteras():
    assert textos.nombra("«ÁNA, dijo", "Ana") and textos.nombra("la  Dama\nGris.", "la Dama Gris")
    assert not textos.nombra("Mañana en Anatolia", "Ana")


# ------------------------------------------------------------- fragmentos
def trozo_de(w, quien, doc, frase):
    return next(v for v in w.ordenes.fragmentos(w[quien], V, P1_, derive_id("doc", V, doc)) if frase in v.citas[0].texto_es)


def ids_del(v):
    return [v.fragmento.elemento.id, *(x.elemento.id for x in v.citas)], [x.elemento.id for x in v.afirmaciones]


def test_un_fragmento_se_decide_con_sus_citas_y_afirmaciones(w):
    o, d = w.ordenes, w["directora"]
    v = trozo_de(w, "directora", "diario1", "robó el grano")
    trozo, hechos = ids_del(v)
    assert hechos == [clm("rumor")] and "roba — el grano" in v.afirmaciones[0].texto_es and v.fragmento.nivel.value == "partida"
    decidir = lambda **n: o.decidir_fragmento(d, V, P1_, trozo[0], n["niveles"], "m")  # noqa: E731
    todo = lambda n: dict.fromkeys([*trozo, *hechos], n)  # noqa: E731
    rumor = lambda: ve(w, "jugador", "rumor", ambito_id=P1_)  # noqa: E731
    for niveles, clase in (({trozo[0]: "secreto"}, FaltaDecidir), ({trozo[1]: "secreto"}, PeticionInvalida),
                           ({**todo("secreto"), clm("no existe"): "secreto"}, NoEncontrado), ({**todo("secreto"), clm("ana-sombra"): "secreto"}, NoEncontrado)):
        assert error(lambda: decidir(niveles=niveles))[0] is clase and rumor()
    assert error(o.clasificar, d, V, P1_, elemento("fragmento", trozo[0]), "secreto", "m")[0] is PeticionInvalida
    decidir(niveles=todo("secreto"))
    assert not rumor() and "robó el grano".encode() not in w.abrir("jugador", ambito_id=P1_).exportar()
    decidir(niveles={**todo("secreto"), trozo[0]: "partida"})                   # abrir solo el fragmento no abre lo demás
    assert not rumor() and "robó el grano".encode() not in w.abrir("jugador", ambito_id=P1_).exportar()
    decidir(niveles=todo("partida"))
    assert rumor()


def test_antes_de_abrir_algo_se_dice_que_no_se_vera_mientras_su_cita_siga_cerrada(w):
    """Y qué cita es, si la ve: abierta también, con el fragmento en que se lee, se ve. La carta no hace falta abrirla: es secreta por su fuente, no
    porque alguien la cerrara, y quien juega lee la cita sin saber de dónde es. Al deshacer un cierre que lo devuelve a ese estado, lo mismo."""
    o, d, (doc, cita, hecho) = w.ordenes, w["directora"], confesion(w.mundo)
    w.lectura.publicado(V)
    que = lambda e=af("faro"), n="partida": o.que_abre(d, V, P1_, e, n)  # noqa: E731
    v = que()
    x, = v.sin_cita
    assert (x.elemento.id, [(c.evidence_id, c.decidible) for c in x.citas]) == (hecho, [(cita, True)]) and v.huella
    assert que(n="secreto").sin_cita == que(af("rumor"), "secreto").sin_cita == [] and que(n="secreto").huella is None
    # Una entidad ya se admite: de lo que se cierra dice a quién se le reveló. De un documento lo dice `que_cierra`.
    assert error(que, elemento("documento", doc))[0] is PeticionInvalida
    assert error(o.que_abre, w["jugador"], V, P1_, af("rumor"), "partida")[0] is SinPermiso
    antes = w.lectura.publicado(V).revision
    for vista in ("", "otra"):
        assert error(lambda: o.clasificar(d, V, P1_, af("faro"), "partida", "m", vista=vista))[0] is VistaCambiada
    assert w.lectura.publicado(V).revision == antes
    assert o.clasificar(d, V, P1_, af("faro"), "partida", "m", vista=v.huella).sin_cita == v.sin_cita
    assert not ve(w, "jugador", "faro", ambito_id=P1_) and ve(w, "directora", "faro", ambito_id=P1_)
    cierre = corregir(w.mundo, "cambiar_visibilidad", [hecho], {"nivel": "secreto"}, "mejor no")
    w.lectura.publicado(V)
    assert [y.elemento.id for y in o.que_deshace(d, V, P1_, cierre).sin_cita] == [hecho]
    for i in (cita, w.mundo.almacen.nodos[(M.EVIDENCIA, V, cita)]["chunk_id"]):          # abierta ella, aún la cierra su fragmento
        for dice in (que().sin_cita, o.que_deshace(d, V, P1_, cierre).sin_cita):
            assert [(y.elemento.id, [c.evidence_id for c in y.citas]) for y in dice] == [(hecho, [cita])]
        pone(w, i, "partida", f"que se sepa: {i}")
        w.lectura.publicado(V)
    assert que().sin_cita == o.que_deshace(d, V, P1_, cierre).sin_cita == []
    o.clasificar(d, V, P1_, af("faro"), "partida", "m", vista="")
    q = w.abrir("jugador", ambito_id=P1_)
    assert [(c.quote, c.document_title) for c in q.afirmacion(hecho).evidences] == [("Eva confiesa que apagó el faro", "")] and doc not in q.exportar().decode()


def test_si_un_fragmento_cerrado_tapa_algo_que_se_leia_sale_un_aviso_que_lo_dice(w):
    """En la versión nueva, lo que se leía va en el mismo fragmento que lo que alguien ocultó: deja de constar como vigente. La cita de la versión
    de antes, que nadie ocultó, se sigue leyendo donde estaba."""
    def version(rev, *fragmentos):
        l = Lote(f"paseo{rev}", ambito=P1, nivel="partida", doc="paseo", revision=rev)
        for frases in fragmentos:
            l.frase(" ".join(frases), citada=False)
            for x in frases:
                l.afirma(l.referir(ANA), "cuenta", x, l.cita(x), clave=f"paseo-{x}")
        w.mundo.lote(l)
        return l.frases
    lee = lambda: {a.vista.object_label for a in w.abrir("jugador", ambito_id=P1_)._p.afirmaciones.values()  # noqa: E731
                   if a.vista.state == "vigente" and a.vista.object_label in (CANTA, SECRETO)}

    def citas():
        p = w.abrir("jugador", ambito_id=P1_)._p
        return [r["cita"] for r in p._b.todos(M.EVIDENCIA) if r["cita"] in (CANTA, SECRETO) and p.ve_registro(M.EVIDENCIA, r["id"])]
    trozo = version(1, [CANTA], [SECRETO])[1]["id"]
    pone(w, trozo, "secreto", "que no se sepa")
    w.lectura.publicado(V)
    assert lee() == {CANTA} and citas() == [CANTA] and w.abrir("directora", ambito_id=P1_).avisos() == []
    nuevo = version(2, [CANTA, SECRETO])[0]["id"]
    w.lectura.publicado(V)
    a, = w.abrir("directora", ambito_id=P1_).avisos()
    assert ([x.id for x in a.uno_a_uno], a.elementos, a.ocultacion_es) == ([nuevo], [], textos.DICE_OCULTADO)
    assert lee() == set() and citas() == [CANTA] and w.abrir("jugador", ambito_id=P1_).avisos() == []


def test_antes_de_abrir_algo_se_dice_si_no_se_vera_porque_una_persona_cerro_su_documento(w):
    """La cita y su fragmento están abiertos. Mientras la carta la cierra solo su fuente, no hace falta; si la cierra alguien, sí."""
    o, d, (doc, cita, hecho) = w.ordenes, w["directora"], confesion(w.mundo)
    suyos = (w.mundo.almacen.nodos[(M.EVIDENCIA, V, cita)]["chunk_id"], cita)
    que = lambda: [(x.elemento.id, [c.evidence_id for c in x.citas]) for x in o.que_abre(d, V, P1_, af("faro"), "partida").sin_cita]  # noqa: E731
    for n in (1, 2):
        for i in suyos:
            pone(w, i, "partida", f"esto sí: {n} {i}")
        w.lectura.publicado(V)
        assert que() == ([] if n == 1 else [(hecho, [cita])])
        pone(w, doc, "secreto", f"la carta no la lee nadie: {n}")
    for i in suyos:
        pone(w, i, "partida", f"esto sí: 3 {i}")
    w.lectura.publicado(V)
    with pytest.raises(VistaCambiada):
        o.clasificar(d, V, P1_, af("faro"), "partida", "m", vista="")
    o.clasificar(d, V, P1_, af("faro"), "partida", "m", vista=o.que_abre(d, V, P1_, af("faro"), "partida").huella)
    assert not ve(w, "jugador", "faro", ambito_id=P1_)
    pone(w, doc, "partida", "que se lea")
    w.lectura.publicado(V)
    assert que() == [] and ve(w, "jugador", "faro", ambito_id=P1_)


def se_le_revela_el_rumor(w):
    """A Ana, la cita de que Bruno robó el grano, que es de la partida."""
    cita, = (r["id"] for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.EVIDENCIA and r["cita"] == "Dicen que Bruno robó el grano")
    revela(w, w["directora"], P1_, [elemento("evidencia", cita)], A_ANA, sesion_id(V, P1_, 2), "se lo cuentan")
    return cita, derive_id("doc", V, "diario1")


def test_antes_de_cerrar_un_documento_se_dice_quien_dejara_de_leer_una_cita_que_se_le_revelo(w):
    """El cierre de una persona manda sobre lo que se reveló antes. A quién, solo lo sabe quien dirige donde se hizo."""
    o, d, (cita, doc) = w.ordenes, w["directora"], se_le_revela_el_rumor(w)
    la_lee = lambda: w.abrir("jugador", personaje_id=ANA)._p.ve_registro(M.EVIDENCIA, cita)  # noqa: E731
    dejan = lambda v: [(x.elemento.id, x.quienes) for x in v.dejan_de_leer]  # noqa: E731
    v = o.que_cierra(d, V, P1_, doc, "secreto")
    assert dejan(v) == [(cita, ["Ana"])] and la_lee()
    assert error(lambda: o.clasificar(d, V, P1_, elemento("documento", doc), "secreto", "m", vista=""))[0] is CierreSinVer
    w.accesos.fijar_permisos(w.raiz, V, d, P1_, sorted({*CASI} - {"dirigir"}), "m")
    assert dejan(o.que_cierra(d, V, P1_, doc, "secreto")) == [(cita, [textos.A_ALGUIEN])]
    w.accesos.fijar_permisos(w.raiz, V, d, P1_, CASI, "m")
    v = o.que_cierra(d, V, P1_, doc, "secreto")
    assert dejan(o.clasificar(d, V, P1_, elemento("documento", doc), "secreto", "m", vista=v.huella)) == [(cita, ["Ana"])] and not la_lee()


def test_dejar_de_leer_la_misma_frase_de_dos_documentos_que_no_ve_se_dice_una_vez(w):
    dos = [reservado_por_una_frase(w.mundo, doc, "Ana vio el pozo", "pozo")[1] for doc in ("abrojo", "brezo")]
    w.lectura.publicado(V)

    def dice(quien):
        p = w.abrir(quien, ambito_id=P1_)._p
        cx = SimpleNamespace(p=p, b=p._b, ambito_id=P1_, persona_id=w[quien])
        return [x.quienes for x in w.ordenes._dejan(cx, {f"{M.EVIDENCIA} {dos[0]}": [ANA], f"{M.EVIDENCIA} {dos[1]}": [BRUNO]})]
    assert dice("directora") == [["Ana", "Bruno"]] and sorted(dice("general")) == [["Ana"], ["Bruno"]]


def test_cerrar_la_unica_cita_de_un_hecho_que_concedio_la_regla_dice_quien_dejara_de_leerlo(w):
    o, d, (_, cita, hecho) = w.ordenes, w["directora"], confesion(w.mundo)
    w.lectura.publicado(V)
    revela(w, d, P1_, [af("faro")], A_ANA, sesion_id(V, P1_, 2), "se lo cuentan")
    suya, = (r["revelacion_id"] for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.CONCESION and af("faro").id in r["elemento_clave"])
    lo_lee = lambda: ve(w, "jugador", "faro", personaje_id=ANA)  # noqa: E731
    dejan = lambda v: [(x.elemento.id, x.quienes) for x in v.dejan_de_leer]  # noqa: E731
    que = lambda: o.que_abre(d, V, P1_, elemento("evidencia", cita), "secreto")  # noqa: E731
    assert lo_lee() and dejan(que()) == []                                         # lo que reveló una persona no se le quita
    w.mundo.almacen.nodos[(M.REVELACION, V, suya)]["procedencia"] = "regla_sesion_compartida"
    w.mundo.almacen.nodos[(M.BOVEDA, V, V)]["revision"] += 1
    w.lectura.publicado(V)
    v = que()
    assert lo_lee() and dejan(v) == [(hecho, ["Ana"])]
    assert error(lambda: o.clasificar(d, V, P1_, elemento("evidencia", cita), "secreto", "m", vista=""))[0] is VistaCambiada
    assert dejan(o.clasificar(d, V, P1_, elemento("evidencia", cita), "secreto", "m", vista=v.huella)) == dejan(v) and not lo_lee()


def test_antes_de_denegar_una_entidad_o_una_descripcion_se_dice_quien_dejara_de_leerla(w):
    """Con la entidad van sus nombres y los hechos que hablan de ella."""
    o, d = w.ordenes, w["directora"]
    l = Lote("ermita", ambito=P1, nivel="partida", doc="ermita")
    olga = l.entidad("Olga", x := l.frase("Olga cuida la ermita"), description_es="Ermitaña", description_evidence_ids=[x])
    w.mundo.lote(l)
    w.lectura.publicado(V)
    ella = elemento("entidad", olga)
    suya, = (ref_de(r) for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.DESCRIPCION and r["titular_id"] == olga)
    for e in (ella, suya):
        revela(w, d, P1_, [e], A_ANA, sesion_id(V, P1_, 2), f"se lo cuentan: {e.tipo}")
    assert [(x.elemento, x.quienes) for x in o.que_cambia_descripcion(d, V, P1_, suya, "denegado").dejan_de_leer] == [(suya, ["Ana"])]
    v = o.que_abre(d, V, P1_, ella, "denegado")
    x = next(x for x in v.dejan_de_leer if x.elemento == ella)
    assert (x.texto_es, x.quienes, x.con_todo_lo_suyo) == ("Olga", ["Ana"], True)
    assert o.clasificar(d, V, P1_, ella, "denegado", "m", vista=v.huella).dejan_de_leer == v.dejan_de_leer


def test_antes_de_denegar_un_enlace_se_dice_quien_dejara_de_leerlo(w):
    o, d = w.ordenes, w["directora"]
    l = Lote("ermita", ambito=P1, nivel="partida", doc="ermita")
    olga, gala = (l.entidad(n, l.frase(f"{n} cuida la ermita")) for n in ("Olga", "Gala"))
    l.opera("equivalencia", [olga, gala], l.frase("Olga es Gala"))
    w.mundo.lote(l)
    w.lectura.publicado(V)
    idn, = (r["id"] for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.EQUIVALENCIA and {*r["entidades"]} == {olga, gala})
    enlace = elemento("equivalencia_identidad", idn)
    revela(w, d, P1_, [enlace], A_ANA, sesion_id(V, P1_, 2), "se lo cuentan")
    v = o.que_abre(d, V, P1_, enlace, "denegado")
    assert [(x.elemento, x.quienes) for x in v.dejan_de_leer] == [(enlace, ["Ana"])]
    assert o.clasificar(d, V, P1_, enlace, "denegado", "m", vista=v.huella).dejan_de_leer == v.dejan_de_leer


def test_una_cita_de_un_documento_sin_clasificar_no_se_lee_hasta_clasificarlo_y_se_dice(w):
    """Ni abriéndola ni revelándola. Qué falta se dice si lo ve quien ordena; y el documento le sale en su lista de trabajo."""
    o, d, doc = w.ordenes, w["directora"], derive_id("doc", V, "cartas")
    cita, = (r["id"] for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.EVIDENCIA and r["cita"] == "Bruno conoce la verdad")
    suya, espera = elemento("evidencia", cita), lambda q: doc in {x.document_id for x in w.abrir(q, ambito_id=P1_).sin_clasificar()}
    la_lee = lambda: w.abrir("jugador", personaje_id=ANA)._p.ve_registro(M.EVIDENCIA, cita)  # noqa: E731
    falta = lambda v: [(x.elemento.id, [y.elemento.id for y in x.falta]) for x in v.siguen_sin_verse]  # noqa: E731
    assert w.mundo.almacen.nodos[(M.DOCUMENTO, V, doc)]["nivel"] == "pendiente_clasificacion" and espera("directora") and not espera("jugador")
    v = o.que_abre(d, V, P1_, suya, "partida")
    assert falta(v) == [(cita, [doc])] and v.huella
    assert error(lambda: o.clasificar(d, V, P1_, suya, "partida", "m", vista=""))[0] is VistaCambiada
    assert falta(o.clasificar(d, V, P1_, suya, "partida", "m", vista=v.huella)) == [(cita, [doc])]
    mira = lambda: o.que_revela(d, V, P1_, [suya], A_ANA, sesion_id(V, P1_, 2))  # noqa: E731
    assert falta(mira()) == [(cita, [doc])] and mira().reveladas_aunque_cerrado == [] and not la_lee()
    pone(w, doc, "secreto", "se clasifica, cerrado entero")
    pone(w, w.mundo.almacen.nodos[(M.EVIDENCIA, V, cita)]["chunk_id"], "partida", "su pasaje, sí")
    pone(w, cita, "partida", "la frase, también")
    w.lectura.publicado(V)
    assert not espera("directora") and not la_lee() and falta(mira()) == []
    o.revelar(d, V, P1_, [suya], A_ANA, sesion_id(V, P1_, 2), "m", huella=mira().huella)
    assert la_lee()
    # De un documento que no ve, nada.
    otro, de_otro = reservado_por_una_frase(w.mundo, "abrojo", "Ana vio el pozo", "pozo")
    w.lectura.publicado(V)
    dice = lambda q: w.abrir(q, ambito_id=P1_)._p.sigue_sin_verse(f"{M.EVIDENCIA} {de_otro}", [f"{M.DOCUMENTO} {otro}"])  # noqa: E731
    assert dice("directora") is None and [x.elemento.id for x in dice("general").falta] == [otro]


def test_al_revelar_una_cita_se_dice_que_alguien_cerro_su_documento_si_se_ve(w):
    o, d, (cita, doc) = w.ordenes, w["directora"], se_le_revela_el_rumor(w)
    mira = lambda: o.que_revela(d, V, P1_, [elemento("evidencia", cita)], A_ANA, sesion_id(V, P1_, 2))  # noqa: E731
    assert mira().ya_revelado
    v = o.que_cierra(d, V, P1_, doc, "secreto")
    o.clasificar(d, V, P1_, elemento("documento", doc), "secreto", "m", vista=v.huella)
    v = mira()
    x, = v.reveladas_aunque_cerrado
    assert not v.ya_revelado and x.elemento.id == cita and doc in {y.elemento.id for y in x.cerrados}
    assert o.revelar(d, V, P1_, [elemento("evidencia", cita)], A_ANA, sesion_id(V, P1_, 2), "otra vez", huella=v.huella) == v
    q = w.abrir("jugador", personaje_id=ANA)._p
    assert q.ve_registro(M.EVIDENCIA, cita) and not q.ve_registro(M.DOCUMENTO, doc)
    # Que hay algo cerrado, solo a quien lo ve.
    otro, suya = reservado_por_una_frase(w.mundo, "abrojo", "Ana vio el pozo", "pozo")
    w.lectura.publicado(V)
    dice = lambda quien: len(w.abrir(quien, ambito_id=P1_)._p.reveladas_aunque_cerrado({suya: [otro]}))  # noqa: E731
    assert (dice("directora"), dice("general")) == (0, 1)


def test_lo_que_se_decide_de_una_entidad_dice_a_que_otra_alcanza_si_se_ve(w):
    ids = []
    for n in ("Olga", "Olaya"):
        l = Lote(n, ambito=P1, nivel="partida", doc=n)
        ids.append(l.entidad(n, l.frase(f"En 1204 se habló de {n}")))
        w.mundo.lote(l)
    w.lectura.publicado(V)
    # Desde la raíz, también la que es de una partida que cuelga de ella.
    p = w.abrir("general")._p
    cx = SimpleNamespace(p=p, b=p._b, ambito_id=R, persona_id=w["general"])
    assert [x.texto_es for x in w.ordenes._vale(cx, {f"{M.ENTIDAD} {ids[1]}": "cierra"})] == ["Olaya"]
    corregir(w.mundo, "fusionar", [ids[1]], {"superviviente": ids[0], "revela_identidad": True}, "Olaya es Olga")
    w.lectura.publicado(V)
    o, d, suya = w.ordenes, w["directora"], elemento("entidad", ids[0])
    dice = lambda v: [(x.elemento.id, x.texto_es, x.que) for x in v.vale_tambien]  # noqa: E731
    v = o.que_abre(d, V, P1_, suya, "secreto")
    assert dice(v) == [(ids[1], "Olaya", "cierra")]
    assert error(lambda: o.clasificar(d, V, P1_, suya, "secreto", "m", vista=""))[0] is VistaCambiada
    assert dice(o.clasificar(d, V, P1_, suya, "secreto", "m", vista=v.huella)) == dice(v)
    assert dice(o.que_abre(d, V, P1_, suya, "partida")) == [(ids[1], "Olaya", "deja_de_cerrar")]
    de_otra = lambda quien, i: (x := w.abrir(quien, ambito_id=P1_)._p.tambien_vale(f"{M.ENTIDAD} {i}", "cierra")) and x.texto_es  # noqa: E731
    assert de_otra("directora", SOMBRA) is None and de_otra("general", SOMBRA) == "Sombra" and de_otra("directora", ids[1]) == "Olaya"
    clave = (M.ENTIDAD, V, ids[1])
    for nivel, dicho in (("denegado", None), (w.mundo.almacen.nodos[clave]["nivel"], "Olaya")):      # si no la ve, tampoco su nombre
        w.mundo.almacen.nodos[clave] = {**w.mundo.almacen.nodos[clave], "nivel": nivel}
        w.mundo.almacen.nodos[(M.BOVEDA, V, V)]["revision"] += 1
        w.lectura.publicado(V)
        assert de_otra("directora", ids[1]) == dicho
    for k, r in w.mundo.almacen.nodos.items():                # sin ver cómo se llama, no se le dice que hay otra
        if k[0] == M.NOMBRE and r["texto"] == "Olaya":
            w.mundo.almacen.nodos[k] = {**r, "nivel": "denegado"}
    w.mundo.almacen.nodos[(M.BOVEDA, V, V)]["revision"] += 1
    w.lectura.publicado(V)                                    # sin esto, durante un rato vale la última que se leyó
    assert de_otra("directora", ids[1]) is None


def test_a_que_mas_alcanza_una_orden_no_se_dice_de_lo_que_no_ve_quien_ordena_aunque_lo_diga_el_escritor(w, monkeypatch):
    """La verbena se cerró siendo una con la fiesta, y sigue cerrada. El escritor ya la calla a quien no la ve; si no la callara, tampoco saldría."""
    copia, nombrada, _ = cerrado_siendo_uno(w.mundo, "evento")
    w.lectura.publicado(V)
    mira = lambda: w.ordenes.que_abre(w["directora"], V, P1_, elemento("evento", nombrada), "partida")  # noqa: E731
    assert (copia, "sigue_cerrada") in {(x.elemento.id, x.que) for x in mira().vale_tambien}           # si no, no se prueba nada
    nodos = w.mundo.almacen.nodos
    nodos[(M.DOCUMENTO, V, derive_id("doc", V, "la verbena"))]["nivel"] = "denegado"                   # y su cita, abierta
    nodos[(M.BOVEDA, V, V)]["revision"] += 1
    w.lectura.publicado(V)
    v = mira()
    assert v.vale_tambien == [] and copia not in v.model_dump_json()
    monkeypatch.setattr("s9k_web.ordenes.vale_tambien", lambda hoy: {f"{M.EVENTO} {copia}": "sigue_cerrada"})
    assert mira() == v                                         # ni sale, ni se cuenta, ni cambia la huella


def test_confirmar_el_nivel_de_un_documento_tambien_lo_cierra_y_se_dice_antes(w):
    """La carta es secreta por su fuente, y quien juega lee la cita sin saber de dónde es. Que alguien la confirme en «secreto» se la quita."""
    o, d, (doc, cita, _) = w.ordenes, w["directora"], confesion(w.mundo)
    for i in (w.mundo.almacen.nodos[(M.EVIDENCIA, V, cita)]["chunk_id"], cita):
        pone(w, i, "partida", f"que se sepa: {i}")
    revela(w, d, P1_, [elemento("evidencia", cita)], A_ANA, sesion_id(V, P1_, 2), "se lo cuentan")
    antes, suyo = w.lectura.publicado(V).revision, elemento("documento", doc)
    la_lee = lambda: w.abrir("jugador", ambito_id=P1_)._p.ve_registro(M.EVIDENCIA, cita)  # noqa: E731
    v = o.que_cierra(d, V, P1_, doc, "secreto")
    assert v.confirma and textos.CONFIRMA_DOCUMENTO in v.aviso_es and [(x.elemento.id, x.quienes) for x in v.dejan_de_leer] == [(cita, ["Ana"])]
    for vista in (None, "", "otra"):
        assert error(lambda: o.clasificar(d, V, P1_, suyo, "secreto", "m", vista=vista))[0] is CierreSinVer
    assert w.lectura.publicado(V).revision == antes and la_lee()
    hecho = o.clasificar(d, V, P1_, suyo, "secreto", "m", vista=v.huella)
    assert hecho.confirma and textos.CONFIRMA_DOCUMENTO in hecho.aviso_es and not la_lee()
    assert not o.que_cierra(d, V, P1_, doc, "partida").huella and not o.que_cierra(d, V, P1_, doc, "partida").confirma


def test_abrir_un_documento_solo_en_parte_cierra_lo_que_tenia_mas_abierto_y_se_dice_antes(w):
    """El documento es secreto por una frase suya, con otra a la vista. Pasarlo a «referencia», que no se compara con «secreto», lo abre, y
    cierra la que ya se leía."""
    nivel = "referencia"
    o, g, (doc, cita) = w.ordenes, w["general"], reservado_por_una_frase(w.mundo, "abrojo", "Ana vio el pozo", "pozo")
    antes, suyo = w.lectura.publicado(V).revision, elemento("documento", doc)
    la_lee = lambda: w.abrir("jugador", ambito_id=P1_)._p.ve_registro(M.EVIDENCIA, cita)  # noqa: E731
    v = o.que_cierra(g, V, R, doc, nivel)
    assert la_lee() and not v.confirma and textos.CIERRE_DOCUMENTO in v.aviso_es
    assert (cita, "general", nivel) in {(x.elemento.id, x.nivel_actual.value, x.nivel_nuevo.value) for x in v.cerradas}
    for vista in (None, "", "otra"):
        assert error(lambda: o.clasificar(g, V, R, suyo, nivel, "m", vista=vista))[0] is CierreSinVer
    assert w.lectura.publicado(V).revision == antes and la_lee()
    assert o.clasificar(g, V, R, suyo, nivel, "m", vista=v.huella).cerradas == v.cerradas and not la_lee()
    assert not o.que_cierra(g, V, R, doc, "general").huella                              # del todo, no cierra nada


def test_abrir_un_documento_con_un_nivel_menos_cerrado_solo_cierra_lo_que_alguien_habia_abierto_dentro(w):
    """Si es secreto porque lo dice su fuente, pasarlo a «director» lo abre sin más: lo que ya se leía de él se sigue leyendo. Si lo cerró alguien, sigue
    más cerrado que lo que dio su fuente, y lo que se había abierto dentro vuelve a cerrarse: se dice antes."""
    o, g, (doc, cita) = w.ordenes, w["general"], reservado_por_una_frase(w.mundo, "abrojo", "Ana vio el pozo", "pozo")
    w.lectura.publicado(V)
    nivel_de = lambda: w.mundo.almacen.nodos[(M.EVIDENCIA, V, cita)]["nivel"]  # noqa: E731
    v = o.que_cierra(g, V, R, doc, "director")
    assert (v.huella, v.aviso_es, v.cerradas, nivel_de()) == (None, None, [], "general")
    o.clasificar(g, V, R, elemento("documento", doc), "director", "m")
    assert nivel_de() == "general" and w.abrir("jugador", ambito_id=P1_)._p.ve_registro(M.EVIDENCIA, cita)
    l = Lote("bando", doc="bando")
    l.afirma(l.referir(ANA), "vio", "la noria", cita := l.frase("Ana vio la noria"), clave="noria")
    w.mundo.lote(l)
    pone(w, l.doc, "secreto", "el bando no lo lee nadie")
    for i in (w.mundo.almacen.nodos[(M.EVIDENCIA, V, cita)]["chunk_id"], cita):
        pone(w, i, "general", f"esto sí: {i}")
    w.lectura.publicado(V)
    v = o.que_cierra(g, V, R, l.doc, "director")
    assert not v.confirma and textos.CIERRE_DOCUMENTO in v.aviso_es
    assert (cita, "general", "director") in {(x.elemento.id, x.nivel_actual.value, x.nivel_nuevo.value) for x in v.cerradas}
    assert error(lambda: o.clasificar(g, V, R, elemento("documento", l.doc), "director", "m", vista=""))[0] is CierreSinVer and nivel_de() == "general"
    assert o.clasificar(g, V, R, elemento("documento", l.doc), "director", "m", vista=v.huella).cerradas == v.cerradas and nivel_de() == "director"


def test_si_cambia_algo_de_un_documento_mientras_se_abre_solo_en_parte_hay_que_volver_a_mirar(w, monkeypatch):
    """Lo que se cerraría con él sigue igual; lo que ha cambiado es otro pasaje suyo, que quien ordena veía. «Referencia» y «secreto» no se
    comparan: también así se abre."""
    o, g, (doc, _) = w.ordenes, w["general"], reservado_por_una_frase(w.mundo, "abrojo", "Ana vio el pozo", "pozo")
    w.lectura.publicado(V)
    trozo, = (r["id"] for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.FRAGMENTO and r["document_id"] == doc and r["nivel"] == "secreto")
    v = o.que_cierra(g, V, R, doc, "referencia")
    mandadas = entremedias(w, monkeypatch, lambda n: pone(w, trozo, "denegado", "otra persona"))
    assert error(lambda: o.clasificar(g, V, R, elemento("documento", doc), "referencia", "m", vista=v.huella))[0] is VistaCambiada
    assert len(mandadas) == 1 and w.mundo.almacen.nodos[(M.DOCUMENTO, V, doc)]["nivel"] == "secreto"
    w.lectura.publicado(V)
    assert o.que_cierra(g, V, R, doc, "referencia").huella == v.huella                   # si no, no se prueba nada


def ermita(w):
    """Un documento de P1 del que salen dos entidades con su descripción, su enlace y un acontecimiento. Da el documento y qué registro es cada uno."""
    l, suyas = Lote("ermita", ambito=P1, nivel="partida", doc="ermita"), {}
    for n in ("Olga", "Gala"):
        suyas[n] = l.entidad(n, x := l.frase(f"{n} cuida la ermita"), description_es=f"{n}, ermitaña", description_evidence_ids=[x])
    l.opera("equivalencia", [*suyas.values()], l.frase("Olga es Gala"))
    fiesta = l.entidad("la romería", x := l.frase("La romería fue en la ermita"), is_event=True)
    l.eventos.append({"event_id": fiesta, "place_entity_id": l.entidad("la ermita", x), "evidence_ids": [x], "decision": decision()})
    w.mundo.lote(l)
    rs = [(e, r) for (e, _, _), r in w.mundo.almacen.nodos.items()]
    de = {(M.ENTIDAD, "Olga"): [r for e, r in rs if e == M.ENTIDAD and r["id"] == suyas["Olga"]],
          (M.EVENTO, None): [r for e, r in rs if e == M.EVENTO and r["entidad_id"] == fiesta and not r.get("detalle_de")],
          (M.EQUIVALENCIA, None): [r for e, r in rs if e == M.EQUIVALENCIA and {*r["entidades"]} == {*suyas.values()}],
          **{(t, n): [r for e, r in rs if e == t and r["titular_id"] == i] for t in (M.NOMBRE, M.DESCRIPCION) for n, i in suyas.items()}}
    return l.doc, {k: r for k, (r,) in de.items()}


def otra_persona(w, r, nivel, motivo):
    """Clasifica ese registro."""
    e = ref_de(r)
    con = {"elementos": [e.model_dump(mode="json")], "ambito_id": r["ambito_id"]} if e.tipo in ("nombre", "alias", "descripcion", "evento") else {}
    corregir(w.mundo, "cambiar_visibilidad", [e.id], {"nivel": nivel, **con}, motivo)


@pytest.mark.parametrize("cual", [(M.ENTIDAD, "Olga"), (M.NOMBRE, "Olga"), (M.DESCRIPCION, "Olga"), (M.EVENTO, None), (M.EQUIVALENCIA, None)])
def test_si_cambia_algo_que_se_apoya_en_un_documento_mientras_se_abre_hay_que_volver_a_mirar(w, monkeypatch, cual):
    """No solo sus pasajes, sus citas y los hechos: todo lo que el escritor vuelve a mirar, si quien ordena lo ve."""
    d, (doc, suyos) = w["directora"], ermita(w)
    w.lectura.publicado(V)
    mandadas = entremedias(w, monkeypatch, lambda n: otra_persona(w, suyos[cual], "secreto", "entretanto"))
    assert error(lambda: w.ordenes.clasificar(d, V, P1_, elemento("documento", doc), "general", "m"))[0] is VistaCambiada
    assert len(mandadas) == 1 and w.mundo.almacen.nodos[(M.DOCUMENTO, V, doc)]["nivel"] == "partida"


def test_si_cambia_algo_que_no_ve_y_se_apoya_en_un_documento_mientras_se_abre_no_se_nota(w, monkeypatch):
    d, (doc, suyos) = w["directora"], ermita(w)
    a_la_vista, oculta = suyos[(M.DESCRIPCION, "Olga")], suyos[(M.DESCRIPCION, "Gala")]

    def ida_y_vuelta_de_la_que_ve(n):
        otra_persona(w, a_la_vista, "secreto", f"ida {n}")
        otra_persona(w, a_la_vista, "partida", f"vuelta {n}")

    def entretanto(n):
        ida_y_vuelta_de_la_que_ve(n)                         # para que el escritor avise: ella la ve igual que antes
        otra_persona(w, oculta, "usuario", "entretanto")
    ida_y_vuelta_de_la_que_ve(0)
    otra_persona(w, oculta, "denegado", "que no se lea")
    w.lectura.publicado(V)
    la_ve = lambda r: w.abrir("directora", ambito_id=P1_)._p.ve_registro(M.DESCRIPCION, r["id"])  # noqa: E731
    assert la_ve(a_la_vista) and not la_ve(oculta)
    mandadas = entremedias(w, monkeypatch, entretanto)
    w.ordenes.clasificar(d, V, P1_, elemento("documento", doc), "general", "m")
    assert len(mandadas) == 2 and w.registro()[-1]["resultado"] == "hecha"
    w.lectura.publicado(V)
    assert w.mundo.almacen.nodos[(M.DESCRIPCION, V, oculta["id"])]["nivel"] == "usuario" and not la_ve(oculta)


def test_resolver_el_aviso_de_un_documento_con_el_nivel_publicado_tambien_lo_cierra(w):
    o, d, (doc, _, _) = w.ordenes, w["directora"], confesion(w.mundo)
    r, ident = w.mundo.almacen.nodos[(M.DOCUMENTO, V, doc)], M.huella("aviso", "de prueba")
    base = next(x for (t, _, _), x in w.mundo.almacen.nodos.items() if t == M.REVELACION)
    w.mundo.almacen.nodos[(M.AVISO, V, ident)] = dict(
        id=ident, vault_id=V, elemento_clave=r["elemento_clave"], registro_id=doc, ambito_id=P1_, nivel_publicado="secreto", nivel_fuente="partida",
        evidencias=[], estado="pendiente", clase="nivel", ambito_fuente=P1_, registrado_en=base["registrado_en"])
    w.mundo.almacen.nodos[(M.BOVEDA, V, V)]["revision"] += 1
    assert ident in {a.aviso_id for a in w.abrir("directora", ambito_id=P1_).avisos()}
    resuelve = lambda vista: o.resolver_aviso(d, V, P1_, ident, "secreto", "se queda", vista=vista)  # noqa: E731
    assert error(lambda: resuelve(None))[0] is error(lambda: resuelve("otra"))[0] is CierreSinVer
    assert resuelve(o.que_cierra(d, V, P1_, doc, "secreto").huella).confirma
    assert ident not in {a.aviso_id for a in w.abrir("directora", ambito_id=P1_).avisos()}


def test_antes_de_cerrar_un_fragmento_se_dice_quien_dejara_de_leer_una_cita_que_se_le_revelo(w):
    o, d, (cita, _) = w.ordenes, w["directora"], se_le_revela_el_rumor(w)
    w.lectura.publicado(V)
    trozo, hechos = ids_del(trozo_de(w, "directora", "diario1", "robó el grano"))
    cierra = lambda vista: o.decidir_fragmento(d, V, P1_, trozo[0], dict.fromkeys([*trozo, *hechos], "secreto"), "m", vista=vista)  # noqa: E731
    la_lee = lambda: w.abrir("jugador", personaje_id=ANA)._p.ve_registro(M.EVIDENCIA, cita)  # noqa: E731
    dejan = lambda x: [(y.elemento.id, y.quienes) for y in x.dejan_de_leer]  # noqa: E731
    antes = w.lectura.publicado(V).revision
    for vista in ("", "otra"):
        with pytest.raises(AbiertasSinCita) as x:
            cierra(vista)
        assert dejan(x.value) == [(cita, ["Ana"])] and x.value.huella and x.value.DEJAN in x.value.mensaje_es
    assert w.lectura.publicado(V).revision == antes and la_lee()
    assert dejan(cierra(x.value.huella)) == [(cita, ["Ana"])] and not la_lee()


def test_al_decidir_un_fragmento_no_se_dice_que_otro_documento_que_no_ve_repite_la_frase(w):
    """El nivel del hecho vale para sus dos citas: quien ve los dos documentos lo sabe; quien no, no."""
    texto = "Ana vio el pozo"
    for doc, frases in (("pregón", ()), ("abrojo", ("Nadie más sabe lo del abrojo",))):
        l = Lote(doc, ambito=P1, nivel="partida", doc=doc)
        for x in frases:
            l.frase(x, nivel="secreto", citada=False)
        l.afirma(l.referir(ANA), "vio", "el pozo", l.frase(texto), clave="pozo")
        w.mundo.lote(l)
    w.lectura.publicado(V)
    otras = lambda: [x.otras_fuentes for x in trozo_de(w, "directora", "pregón", texto).afirmaciones]  # noqa: E731
    assert otras() == [True]
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], P1_, ["clasificar"], "m")
    p = w.abrir("directora", ambito_id=P1_)._p
    assert otras() == [False] and len(p._sus_apoyos_vistos(p._b.nodo(M.AFIRMACION, clm("pozo")))) == 2       # las dos citas sí las ve


def test_de_lo_que_sigue_denegado_solo_se_dicen_las_ordenes_que_le_constan_a_quien_ordena(w):
    """La que lo denegó no le consta a nadie: de ella no se dice que exista."""
    _, cita, hecho = confesion(w.mundo)
    suya = corregir(w.mundo, "cambiar_visibilidad", [clm("rumor")], {"nivel": "general"}, "la que sí consta")
    otra = corregir(w.mundo, "cambiar_visibilidad", [cita], {"nivel": "denegado"}, "que no lo lea nadie")
    w.lectura.publicado(V)
    dice = lambda quien, ids: w.abrir(quien, ambito_id=P1_)._p.sin_cita({clm("rumor"): []}, (), {clm("rumor"): ids})[0]  # noqa: E731
    x = dice("directora", [suya, otra, derive_id("cor", V, "no existe")])
    assert [y.correction_id for y in x.denegada_por] == [suya] and x.citas == [] and "que no lo lea nadie" not in x.model_dump_json()
    assert dice("directora", [otra]) == dice("directora", []) and dice("jugador", [suya, otra]) == dice("jugador", [])


def test_al_decidir_un_fragmento_cuenta_lo_que_se_elige_para_sus_citas(w):
    """Cada nivel es una orden aparte: lo que no se verá sale de todas juntas, no de cada una por su lado."""
    o, d, (_, cita, hecho) = w.ordenes, w["directora"], confesion(w.mundo)
    w.lectura.publicado(V)
    trozo = trozo_de(w, "directora", "confesión", "apagó el faro").fragmento.elemento.id
    decide = lambda del_texto, vista="": o.decidir_fragmento(  # noqa: E731
        d, V, P1_, trozo, {trozo: del_texto, cita: del_texto, hecho: "partida"}, "m", vista=vista)
    antes = w.lectura.publicado(V).revision
    with pytest.raises(AbiertasSinCita) as x:
        decide("secreto")
    assert [(y.elemento.id, [c.evidence_id for c in y.citas]) for y in x.value.sin_cita] == [(hecho, [cita])]
    assert w.lectura.publicado(V).revision == antes
    assert decide("secreto", x.value.huella).sin_cita == x.value.sin_cita and not ve(w, "jugador", "faro", ambito_id=P1_)
    pone(w, hecho, "secreto", "otra vez")
    w.lectura.publicado(V)
    assert decide("general").sin_cita == [] and ve(w, "jugador", "faro", ambito_id=P1_)


def test_de_lo_que_no_se_vera_no_se_nombra_ninguna_cita_que_no_vea_quien_ordena(w):
    _, cita, hecho = confesion(w.mundo)
    w.lectura.publicado(V)
    dice = lambda quien, i: w.abrir(quien, ambito_id=P1_)._p.sin_cita({i: [cita]})  # noqa: E731
    x, = dice("jugador", clm("rumor"))
    assert x.elemento.id == clm("rumor") and x.citas == [] and "faro" not in x.model_dump_json()
    assert dice("jugador", hecho) == [] and [c.evidence_id for c in dice("directora", hecho)[0].citas] == [cita]


def test_una_frase_que_esta_en_dos_documentos_que_no_ve_sale_una_vez_al_cerrar_un_nombre(w):
    """Quien cierra «Fidel» lee la frase, y no de dónde es ni que la digan dos. Se cierran las dos con lo que elige."""
    l = Lote("oficios", doc="oficios")
    fidel = l.entidad("Fidel", l.frase("Fidel toca la gaita"))
    w.mundo.lote(l)
    suyos = {}
    for doc in ("abrojo", "brezo"):
        l = Lote(doc, doc=doc)
        l.frase(f"Nadie más sabe lo del {doc}", nivel="secreto", citada=False)
        l.afirma(l.referir(fidel), "teme", "al agua", cita := l.frase("Fidel teme al agua"), clave="agua")
        suyos[l.doc] = cita
        w.mundo.lote(l)
    d = w["directora"]
    w.accesos.fijar_permisos(w.raiz, V, d, R, ["clasificar", "ver_referencia"], "m")
    w.lectura.publicado(V)
    nombre = elemento("nombre", fidel, "Fidel")
    mira = lambda quien: w.ordenes.donde_se_lee(w[quien], V, R, nombre, "referencia")  # noqa: E731
    citas = lambda v: [(x.contexto_es, x.pieza.texto_es) for x in v.piezas if x.pieza.elemento.tipo.value == "evidencia"]  # noqa: E731
    assert len(citas(mira("general"))) == 3 and ("Cita", "«Fidel teme al agua»") not in citas(mira("general"))
    v = mira("directora")
    assert citas(v) == [("Cita", "«Fidel teme al agua»"), ("oficios.txt", "«Fidel toca la gaita»")]      # la del que sí ve, con su título
    assert not [x for x in ("abrojo", "brezo", *suyos) if x in v.model_dump_json()]
    w.ordenes.clasificar(d, V, R, nombre, "referencia", "m", piezas={x.clave: "referencia" for x in v.piezas})
    assert {w.mundo.almacen.nodos[(M.EVIDENCIA, V, i)]["nivel"] for i in suyos.values()} == {"referencia"}


def test_de_una_cita_cerrada_no_se_dice_su_documento_a_quien_no_lo_ve(w):
    """Se abren la cita y su fragmento, y la carta sigue siendo secreta: el identificador de la carta diría que la hay, y cuál."""
    doc, cita, _ = confesion(w.mundo)
    for i in (cita, w.mundo.almacen.nodos[(M.EVIDENCIA, V, cita)]["chunk_id"]):
        pone(w, i, "partida", f"que se sepa: {i}")
    w.lectura.publicado(V)
    dice = lambda quien: w.abrir(quien, ambito_id=P1_)._p.sin_cita({clm("rumor"): [cita]})[0]  # noqa: E731
    suya, = dice("jugador").citas
    assert (suya.evidence_id, suya.document_id, suya.decidible) == (cita, None, False) and doc not in dice("jugador").model_dump_json()
    assert [c.document_id for c in dice("directora").citas] == [doc]


def test_un_pasaje_ocultado_que_se_edita_espera_a_que_alguien_lo_decida(w):
    o, d = w.ordenes, w["directora"]
    cuaderno(w.mundo, 1)
    ocultar_pasaje(w.mundo)
    cuaderno(w.mundo, 2)
    visto = lambda: w.abrir("jugador", ambito_id=P1_).exportar()  # noqa: E731
    assert CANTA.encode() in visto() and RETOCADO.encode() not in visto() and SECRETO.encode() not in visto()
    v = trozo_de(w, "directora", "cuaderno", RETOCADO)
    a = next(a for a in w.abrir("directora", ambito_id=P1_).avisos() if a.clase == "por_decidir")
    assert a.elemento == elemento("documento", v.document_id) and not a.elementos and a.uno_a_uno == [v.fragmento.elemento]
    assert v.fragmento.por_decidir and v.fragmento.dice_ocultado and a.ocultacion_es == textos.DICE_OCULTADO and not w.abrir("jugador", ambito_id=P1_).avisos()
    assert error(o.resolver_aviso, d, V, P1_, a.aviso_id, None, "m")[0] is PeticionInvalida
    trozo, hechos = ids_del(v)
    o.decidir_fragmento(d, V, P1_, trozo[0], dict.fromkeys([*trozo, *hechos], "partida"), "ya no dice lo mismo")
    assert RETOCADO.encode() in visto() and SECRETO.encode() not in visto()
    assert a.aviso_id not in {x.aviso_id for x in w.abrir("directora", ambito_id=P1_).avisos()}
    assert not trozo_de(w, "directora", "cuaderno", RETOCADO).fragmento.por_decidir


def test_de_una_vez_se_abre_el_texto_nuevo_y_no_lo_que_dice_algo_ocultado(w):
    o, d = w.ordenes, w["directora"]
    a, vistos = espera_en_el_cuaderno(w)
    nuevo, retocado = (trozo_de(w, "directora", "cuaderno", f).fragmento.elemento for f in (COMPRA, RETOCADO))
    assert (a.elementos, a.uno_a_uno) == ([nuevo], [retocado]) and a.ocultacion_es == f"{textos.TEXTO_NUEVO_ESPERA} {textos.DICE_OCULTADO}"
    visto = lambda: w.abrir("jugador", ambito_id=P1_).exportar()  # noqa: E731
    resolver = lambda nivel, ids: o.resolver_aviso(d, V, P1_, a.aviso_id, nivel, "ya no dice lo mismo", vistos=ids)  # noqa: E731
    for ids in ((), [nuevo.id], [*vistos, derive_id("chk", V, "otro")]):                  # no se decide lo que no se ha enseñado
        assert error(resolver, "partida", ids)[0] is HayMasPorDecidir
    assert error(resolver, "general", vistos)[0] is DocumentoMasReservado
    assert COMPRA.encode() not in visto() and RETOCADO.encode() not in visto()
    r = resolver("partida", vistos)
    assert r.siguen == [retocado] and textos.SIGUEN_OCULTOS in r.aviso_es
    assert COMPRA.encode() in visto() and RETOCADO.encode() not in visto() and SECRETO.encode() not in visto()
    antes = w.lectura.publicado(V).revision
    clase, texto, _ = error(resolver, "partida", [retocado.id])
    assert clase is AbrirUnoAUno and "uno a uno" in texto and w.lectura.publicado(V).revision == antes
    assert not resolver("secreto", [retocado.id]).siguen                                   # cerrarlo de una vez, sí
    assert not w.abrir("directora", ambito_id=P1_).esperas() and COMPRA.encode() in visto() and RETOCADO.encode() not in visto()


def test_lo_que_espera_se_agrupa_por_documento_y_solo_para_quien_lo_ve(w):
    a, _ = espera_en_el_cuaderno(w)
    e, = w.abrir("directora", ambito_id=P1_).esperas()
    assert (e.document_id, e.ambito_id, e.aviso_id) == (a.elemento.id, P1_, a.aviso_id)
    assert (e.texto_nuevo, e.dice_ocultado) == (a.elementos, a.uno_a_uno) and e.aviso_es == a.ocultacion_es
    assert not w.abrir("jugador", ambito_id=P1_).esperas() and not w.abrir("directora2", ambito_id=P2_).esperas()
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], P1_, sorted({*CASI} - {"dirigir", "ver_secreto"}), "m")
    assert not w.abrir("directora", ambito_id=P1_).esperas()


@pytest.mark.parametrize("abre", [True, False])
def test_una_cita_de_otra_version_que_podria_decirlo_sale_en_su_documento(w, abre):
    cuaderno(w.mundo, 1, frases=[CANTA, "Nora dejó la plata junto al pozo, según Eva"])
    cuaderno(w.mundo, 2)
    corregir(w.mundo, "cambiar_visibilidad", [trozo_de(w, "directora", "cuaderno", RETOCADO).fragmento.elemento.id], {"nivel": "secreto"}, "el pasaje")
    e, = w.abrir("directora", ambito_id=P1_).esperas()
    assert (e.document_id, e.texto_nuevo) == (derive_id("doc", V, "cuaderno"), []) and e.aviso_es == textos.DICE_OCULTADO
    cita, = e.dice_ocultado
    assert cita.tipo.value == "evidencia" and next(v for v in w.ordenes.fragmentos(w["directora"], V, P1_, e.document_id)
                                                   if cita in [x.elemento for x in v.citas]).citas[0].dice_ocultado
    de_una_vez = lambda nivel: w.ordenes.resolver_aviso(w["directora"], V, P1_, e.aviso_id, nivel, "m", vistos=[cita.id])  # noqa: E731
    assert error(de_una_vez, "partida")[0] is AbrirUnoAUno
    if abre:
        w.ordenes.clasificar(w["directora"], V, P1_, cita, "partida", "no es eso")
    else:
        de_una_vez("secreto")
    assert not w.abrir("directora", ambito_id=P1_).esperas()
    assert w.lectura.publicado(V).nodo(M.EVIDENCIA, cita.id)["nivel"] == ("partida" if abre else "secreto")


@pytest.mark.parametrize("nivel, alguien", [("secreto", True), ("denegado", False)])
def test_todo_aviso_pendiente_le_sale_a_alguien_o_lo_sabe_quien_administra(w, nivel, alguien):
    """Lo que publica el escritor y nadie puede decidir no se pierde: quien administra sabe cuántos hay, y nada más."""
    cuaderno(w.mundo, 1)
    ocultar_pasaje(w.mundo, nivel)
    cuaderno(w.mundo, 2, COMPRA)
    l = Lote("otro lugar", doc="otro lugar")
    e = l.frase("La tregua se firmó en el Valle")
    l.eventos.append({"event_id": l.entidad("la tregua", e, is_event=True), "place_entity_id": l.entidad("el Valle", e), "evidence_ids": [e],
                      "decision": decision()})
    assert w.mundo.esc.publish(*l.lote()).state == "publicado"
    b = w.lectura.publicado(V)
    pendientes = {a["id"]: a for a in b.todos(M.AVISO) if a["estado"] == "pendiente" and registros_del_elemento(b, ref_de(a))}
    assert {"por_decidir", "contradiccion", "nivel"} <= {a["clase"] for a in pendientes.values()}
    salen = {a.aviso_id for q in ("general", "directora", "directora2") for x in w.abrir(q).ambitos()
             for a in w.abrir(q, ambito_id=x.ambito_id).avisos()}
    nadie = [a for i, a in pendientes.items() if i not in salen]
    assert any(a["clase"] == "por_decidir" for a in nadie) is not alguien
    sin_nadie = lambda q, amb=R: w.accesos.avisos_sin_nadie(w[q], V, amb)  # noqa: E731
    assert {x.ambito_id: x.avisos for x in sin_nadie("administradora")} == Counter(a["ambito_id"] for a in nadie)
    assert not any(a["id"] in x.model_dump_json() or a["elemento_clave"] in x.model_dump_json() for x in sin_nadie("administradora") for a in nadie)
    assert error(sin_nadie, "jugador")[0] is SinPermiso
    for q, amb in (("general", R), ("directora", P1_)):       # sin quien vea lo secreto, el de P1 no le sale a nadie
        w.accesos.fijar_permisos(w.raiz, V, w[q], amb, sorted({*CASI} - {"dirigir", "ver_secreto"}), "m")
    x, = [x for x in sin_nadie("administradora") if x.ambito_id == P1_]
    assert x.avisos >= 1 and (x.denegados > 0) == (not alguien) and x.con_permisos <= x.avisos + x.documentos - x.denegados
    assert all(textos.SIN_NADIE_CERRADO in x.aviso_es and (textos.SIN_NADIE_CONCEDER in x.aviso_es) == (x.con_permisos > 0)     # lo haya o no
               for x in sin_nadie("administradora"))
    assert P1_ not in {x.ambito_id for x in w.accesos.avisos_sin_nadie(w.raiz, V, P2_)}


def test_un_documento_sin_clasificar_que_no_ve_nadie_lo_sabe_quien_administra(w):
    """Sus citas no las lee quien juega, y a nadie le sale en su lista. Se dice cuántos hay, y nada de ellos."""
    doc = derive_id("doc", V, "cartas")
    mudos = lambda: {x.ambito_id: x for x in w.accesos.avisos_sin_nadie(w["administradora"], V, R) if x.documentos}  # noqa: E731
    w.lectura.publicado(V)
    assert doc in {x.document_id for x in w.abrir("directora", ambito_id=P1_).sin_clasificar()} and P1_ not in mudos()
    for q, amb in (("general", R), ("directora", P1_)):
        w.accesos.fijar_permisos(w.raiz, V, w[q], amb, sorted({*CASI} - {"dirigir", "clasificar"}), "m")
    x = mudos()[P1_]
    suyos = [r for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.DOCUMENTO and r["ambito_id"] == P1_ and r["nivel"] == "pendiente_clasificacion"]
    assert x.documentos == len(suyos) > 0 and textos.SIN_NADIE_DOCUMENTOS in x.aviso_es
    assert doc not in x.model_dump_json() and "cartas" not in x.model_dump_json()

    def documentos_que_se_abren() -> int:
        b = w.lectura.publicado(V)
        return mudos()[P1_].con_permisos - sum(not any(sin_permiso_que_los_abra(b, a)) for a in avisos_vivos(b) if a["ambito_id"] == P1_)
    antes = documentos_que_se_abren()
    w.mundo.almacen.nodos[(M.DOCUMENTO, V, doc)]["niveles_origen"] = ["usuario"]         # sale de algo que solo puede ver una persona
    l = Lote("otra cosa", doc="otra cosa")
    f = l.frase("Tomás vive junto al pozo")
    l.afirma(l.entidad("Tomás", f), "vive_en", "el pozo", f, clave="otra cosa")
    w.mundo.lote(l)
    assert antes - documentos_que_se_abren() == 1 and mudos()[P1_].documentos == x.documentos


@pytest.mark.parametrize("uno, otro, ninguno", [
    (["usuario"], ["usuario", "denegado"], True), (["usuario", "pendiente_clasificacion"], ["usuario", "denegado"], False),
    (["secreto"], ["usuario"], True), (["secreto", "denegado"], ["secreto"], False)])
def test_que_ningun_permiso_abre_un_aviso_se_decide_pieza_a_pieza_como_en_el_contrato(w, uno, otro, ninguno):
    """Si consta que una sale solo de lo que ve una persona, no lo abre nadie. Si no consta del todo de qué sale, quien tenga todos los permisos."""
    l = Lote("otro lugar", doc="otro lugar")
    e = l.frase("La tregua se firmó en el Valle")
    l.eventos.append({"event_id": l.entidad("la tregua", e, is_event=True), "place_entity_id": l.entidad("el Valle", e), "evidence_ids": [e],
                      "decision": decision()})
    antes = {*w.mundo.almacen.nodos}
    w.mundo.lote(l)
    a, = (r for k, r in w.mundo.almacen.nodos.items() if k[0] == M.AVISO and r["clase"] == "contradiccion" and k not in antes)
    for i, origen in zip(a["registros"], (uno, otro), strict=True):
        w.mundo.almacen.nodos[(M.EVENTO, V, i)].update(nivel="pendiente_clasificacion", niveles_origen=origen)
    w.mundo.almacen.nodos[(M.BOVEDA, V, V)]["revision"] += 1
    assert sin_permiso_que_los_abra(w.lectura.publicado(V), a) == (False, ninguno)


# ------------------------------------------------------------- historial y deshacer
def del_rumor(w, quien="directora"):
    return w.abrir(quien, ambito_id=P1_).historial(af("rumor"))


def test_deshacer_ensena_antes_lo_que_cambia_y_queda_en_el_historial(w):
    o, d = w.ordenes, w["directora"]
    assert not del_rumor(w)
    o.clasificar(d, V, P1_, af("rumor"), "secreto", "aún no se sabe")
    x, = del_rumor(w)
    assert (x.op, x.motivo_es, x.undone, x.deshacible) == ("cambiar_visibilidad", "aún no se sabe", False, True)
    assert del_rumor(w, "jugador") == [] == w.abrir("jugador", ambito_id=P1_).historial(af("no existe"))
    v = o.que_deshace(d, V, P1_, x.correction_id)
    assert [(c.elemento, c.nivel_actual.value, c.nivel_nuevo.value) for c in v.abre] == [(af("rumor"), "secreto", "partida")]
    assert not (v.cierra or v.vuelven or v.desaparecen or v.esperan) and v.aviso_es == textos.DESHACE_ABRE
    for h in (None, "otra"):
        assert error(lambda: o.deshacer(d, V, P1_, x.correction_id, "m", huella=h))[0] is DeshacerSinVer
    assert error(lambda: o.deshacer(d, V, P1_, x.correction_id, " ", huella=v.huella))[0] is PeticionInvalida
    assert not ve(w, "jugador", "rumor", ambito_id=P1_)
    assert o.deshacer(d, V, P1_, x.correction_id, "me equivoqué", huella=v.huella) == v
    assert ve(w, "jugador", "rumor", ambito_id=P1_)
    assert [(r["accion"], r["resultado"]) for r in w.registro()[-2:]] == [("deshacer", "solicitada"), ("deshacer", "hecha")]
    assert {(y.op, y.undone, y.deshacible) for y in del_rumor(w)} == {("cambiar_visibilidad", True, False), ("deshacer", False, False)}
    assert error(o.que_deshace, d, V, P1_, x.correction_id)[0] is NoSePuedeDeshacer


_CON_HUELLA = ("editar", "retractar", "fusionar")


def sin_vista(w, monkeypatch):
    """Un escritor que aún no comprueba `vista` en editar, retirar ni fusionar."""
    calcular, aplicar = w.mundo.esc.alcance_de, w.mundo.esc.apply_correction

    def suya(c):
        return c.op.value in _CON_HUELLA and "vista" in c.payload

    def alcance_de(c, **kw):
        if suya(c):
            raise NoAplicable("CORRECCION_NO_APLICABLE", "«vista» no se comprueba aquí")
        return calcular(c, **kw)

    def apply_correction(c, **kw):
        assert not suya(c)
        return aplicar(c, **kw)
    monkeypatch.setattr(w.mundo.esc, "alcance_de", alcance_de)
    monkeypatch.setattr(w.mundo.esc, "apply_correction", apply_correction)


def test_sin_comprobar_lo_que_cambia_entretanto_solo_hay_vista_previa(w, monkeypatch):
    sin_vista(w, monkeypatch)
    o, d, rumor = w.ordenes, w["directora"], clm("rumor")
    antes = str(w.mundo.almacen.nodos)
    for f in (lambda **kw: o.editar_afirmacion(d, V, P1_, rumor, {"polarity": "negativa"}, "m", **kw), lambda **kw: o.retirar(d, V, P1_, rumor, "m", **kw),
              lambda **kw: o.editar_entidad(d, V, P1_, EVA, "m", nombre="Eva la Roja", **kw)):
        assert error(lambda: f(huella="otra"))[0] is VistaCambiada
        assert error(lambda: f(huella=f().huella))[0] is SoloVistaPrevia
    assert str(w.mundo.almacen.nodos) == antes and w.registro()[-1]["resultado"] == "rechazada"


def test_al_confirmar_se_dice_que_revision_se_vio_y_se_reenvia_solo_si_se_ve_lo_mismo(w, monkeypatch):
    o, d, rumor = w.ordenes, w["directora"], clm("rumor")

    def tambien_lo_dice(_):                                                                       # una nota de otra persona, que no ve
        l = Lote("nota", ambito=P1, nivel="usuario", sesion=1, doc="nota")
        l.afirma(l.referir(BRUNO), "roba", "el grano", l.frase("Bruno robó el grano, creo"), modality="hecho",
                 attribution={"kind": "rumor", "stance": "rumorea"})
        w.mundo.lote(l)
    edita = lambda polaridad, **kw: o.editar_afirmacion(d, V, P1_, rumor, {"polarity": polaridad}, "m", **kw)  # noqa: E731
    como_esta = lambda: w.abrir("directora", ambito_id=P1_).afirmacion(rumor).polarity  # noqa: E731
    v = edita("negativa")
    with monkeypatch.context() as x:
        mandadas = entremedias(w, x, tambien_lo_dice)
        assert edita("negativa", huella=v.huella) == v
    assert all(type(c.payload["vista"]["revision"]) is int for c in mandadas) and como_esta() == "negativa"
    v = edita("afirmativa")
    with monkeypatch.context() as x:                                                              # si aun así le dice que algo ha cambiado
        mandadas = rechaza(w, x, "VISTA_CAMBIADA")
        assert edita("afirmativa", huella=v.huella) == v
    assert len(mandadas) == 2 and como_esta() == "afirmativa"
    v = o.retirar(d, V, P1_, rumor, "m")
    with monkeypatch.context() as x:
        mandadas = entremedias(w, x, lambda n: pone(w, rumor, "secreto", "entretanto"))
        assert error(lambda: o.retirar(d, V, P1_, rumor, "m", huella=v.huella))[0] is VistaCambiada
    assert len(mandadas) == 1 and ve(w, "directora", "rumor", ambito_id=P1_)


@pytest.mark.parametrize("dice", ["un candil", "un farol"])
def test_una_nota_personal_no_cambia_lo_que_responde_retirar_ni_fusionar(w, dice):
    """Con las notas de un jugador sobre las dos entidades y sin ellas, lo mismo; también si una dice lo mismo que algo publicado."""
    l = Lote("evita", ambito=P1, nivel="partida", sesion=1, doc="evita")
    e, f = l.frase("Evita silba"), l.frase("Eva lleva un farol")
    otra = l.entidad("Evita", e)
    l.afirma(otra, "silba", "siempre", e, clave="silba")
    l.afirma(l.referir(EVA), "lleva", "un farol", f, clave="farol")
    w.mundo.lote(l)
    o, d = w.ordenes, w["directora"]
    pide = lambda: [o.retirar(d, V, P1_, i, "m") for i in (EVA, otra)] + [  # noqa: E731
        o.fusionar(d, V, P1_, x, [y], "m", revela_identidad=si) for x, y in ((EVA, otra), (otra, EVA)) for si in (False, True)]
    sin_ellas = pide()
    n = Lote("nota", ambito=P1, nivel="usuario", sesion=1, doc="nota")
    n.afirma(n.referir(otra), "lleva", dice, n.frase(f"Evita lleva {dice}"), clave="nota")
    n.afirma(n.referir(EVA), "teme", "a los gatos", n.frase("Eva teme a los gatos"), clave="nota-eva")
    w.mundo.lote(n)
    assert not ve(w, "directora", "nota", ambito_id=P1_)
    con_ellas = pide()
    assert con_ellas == sin_ellas and all(textos.NOTAS_AJENAS in v.aviso_es for v in con_ellas)


def test_la_nota_sobre_algo_retirado_no_se_pierde(w):
    n, autor = Lote("nota", ambito=P1, nivel="usuario", sesion=1, doc="nota"), usuario_de(V, w["jugador"])
    n.afirma(n.referir(EVA), "ha_visto", oculto(), n.frase(f"Eva ha visto {oculto()}"), clave="nota")
    w.mundo.lote(n)
    w.mundo.ok(w.mundo.esc.apply_revelation(revelacion(P1, [af("nota")], Destinatario(tipo="usuario", id=autor), 1)))
    lee = lambda q: w.abrir(q, ambito_id=P1_)  # noqa: E731
    assert ve(w, "jugador", "nota", ambito_id=P1_) and not lee("jugador").notas_sueltas()
    corregir(w.mundo, "retractar", [EVA], motivo="se retira")
    x, = lee("jugador").notas_sueltas()
    assert x.claim_id == clm("nota") and "Eva" in x.texto_es and ocultos_en(x.texto_es) and not ve(w, "jugador", "nota", ambito_id=P1_)
    assert not lee("directora").notas_sueltas() and not ocultos_en(lee("directora").exportar().decode())
    y, = (y for y in lee("directora").correcciones() if y.op == "retractar")
    w.ordenes.deshacer(w["directora"], V, P1_, y.correction_id, "m", huella=w.ordenes.que_deshace(w["directora"], V, P1_, y.correction_id).huella)
    assert ve(w, "jugador", "nota", ambito_id=P1_) and not lee("jugador").notas_sueltas()


def siguen(v):
    """De lo que se cierra o cambia: pieza -> a quién sigue revelado, y con qué revelaciones que podría anular."""
    return {x.elemento.id: [(y.quien_es, [r.revelacion_id for r in y.revelaciones]) for y in x.quienes] for x in v.siguen_revelados}


@pytest.mark.parametrize("como", ["cerrar", "cerrar el documento", "editar", "deshacer", "retirar", "denegar"])
def test_antes_de_confirmar_se_dice_a_quien_sigue_revelado_lo_que_se_cierra_o_se_cambia(w, como):
    """Y al hacerlo. Con la revelación, para anularla. Denegarlo o retirarlo se lo quita a todos: entonces no se dice nada."""
    o, d, (doc, hecho, rev) = w.ordenes, w["directora"], contado(w.mundo)
    if como == "deshacer":                                   # se abre algo cerrado, y deshacerlo lo vuelve a cerrar
        corregir(w.mundo, "cambiar_visibilidad", [hecho], {"nivel": "secreto"}, "que no conste")
        abre = corregir(w.mundo, "cambiar_visibilidad", [hecho], {"nivel": "partida"}, "que conste")
    w.lectura.publicado(V)
    suyo, nivel = af("candil"), "denegado" if como == "denegar" else "secreto"
    mira, hace = {
        "cerrar": (lambda: o.que_abre(d, V, P1_, suyo, nivel), lambda h: o.clasificar(d, V, P1_, suyo, nivel, "m", vista=h or "")),
        "cerrar el documento": (lambda: o.que_cierra(d, V, P1_, doc, nivel),
                                lambda h: o.clasificar(d, V, P1_, elemento("documento", doc), nivel, "m", vista=h or "")),
        "editar": (lambda: o.editar_afirmacion(d, V, P1_, hecho, {"polarity": "negativa"}, "m"),
                   lambda h: o.editar_afirmacion(d, V, P1_, hecho, {"polarity": "negativa"}, "m", huella=h)),
        "deshacer": (lambda: o.que_deshace(d, V, P1_, abre), lambda h: o.deshacer(d, V, P1_, abre, "m", huella=h)),
        "retirar": (lambda: o.retirar(d, V, P1_, hecho, "m"), lambda h: o.retirar(d, V, P1_, hecho, "m", huella=h)),
    }["cerrar" if como == "denegar" else como]
    v, lo_quita = mira(), como in ("retirar", "denegar")
    assert siguen(v) == ({} if lo_quita else {hecho: [("Ana", [rev])]})
    if not lo_quita:
        antes = w.lectura.publicado(V).revision
        assert v.huella and error(lambda: hace("otra"))[0] in (VistaCambiada, CierreSinVer, DeshacerSinVer)
        assert w.lectura.publicado(V).revision == antes
    assert siguen(hace(v.huella)) == siguen(v)
    assert ve(w, "jugador", "candil", personaje_id=ANA) is not lo_quita and not ve(w, "jugador", "candil", ambito_id=P1_)


def test_de_lo_que_sigue_revelado_no_se_ofrece_anular_lo_que_ya_se_anulo(w):
    """Se le reveló, se anuló y se le ha vuelto a revelar. Quien dirige ve las dos en el historial."""
    o, d, (_, hecho, anulada) = w.ordenes, w["directora"], contado(w.mundo)
    w.lectura.publicado(V)
    o.revocar(d, V, P1_, anulada, "no se le contó")
    revela(w, d, P1_, [af("candil")], A_ANA, sesion_id(V, P1_, 3), "ahora sí")
    suyas = {x.revelacion_id: x.estado.value for x in w.abrir("directora", ambito_id=P1_).revelaciones() if hecho in [e.elemento.id for e in x.elementos]}
    viva, = (i for i, estado in suyas.items() if estado == "vigente")
    assert suyas[anulada] == "revocada"                                                                     # si no, no se prueba nada
    assert siguen(o.que_abre(d, V, P1_, af("candil"), "secreto")) == {hecho: [("Ana", [viva])]}


def test_quien_no_dirige_sabe_que_sigue_revelado_pero_no_con_que_ni_a_quien(w):
    """Lo dice el escritor, de lo que ve quien ordena. Anularlo es de quien dirige: a los demás no se les ofrece. Tampoco se les dice que son
    dos, ni si es un personaje o una cuenta."""
    d = w["directora"]
    _, hecho, rev = contado(w.mundo, reservado=False)            # lo reservado a la dirección no lo vería sin dirigir
    otra = revelacion(P1, [af("candil")], Destinatario(tipo="usuario", id=usuario_de(V, w["jugador"])), 3)
    w.mundo.ok(w.mundo.esc.apply_revelation(otra))
    w.lectura.publicado(V)
    dicen = lambda: siguen(w.ordenes.que_abre(d, V, P1_, af("candil"), "secreto"))  # noqa: E731
    assert dicen() == {hecho: [("Ana", [rev]), ("Una persona", [otra.revelacion_id])]}
    w.accesos.fijar_permisos(w.raiz, V, d, P1_, sorted({*CASI} - {"dirigir"}), "m")
    assert dicen() == {hecho: [(textos.A_ALGUIEN, [])]}


def test_quien_dirige_sabe_a_quien_sigue_revelado_aunque_su_tope_sea_anterior_y_de_otra_partida_solo_que_a_alguien(w):
    """Dirigir una partida lleva todas sus sesiones: el tope no le quita nada. De la que no dirige, ni a quién ni con qué se anula."""
    d, l = w["directora"], Lote("farol", doc="farol")
    hecho = l.afirma(l.referir(ANA), "enciende", "el farol", l.frase("Ana enciende el farol"), clave="farol")
    w.mundo.lote(l)
    aqui = revelacion(P1, [af("farol")], Destinatario(tipo="personaje", id=ANA), 3)
    alli = revelacion(P2, [af("farol")], Destinatario(tipo="usuario", id=usuario_de(V, w["directora2"])), 1)
    for x in (aqui, alli):
        w.mundo.ok(w.mundo.esc.apply_revelation(x))
    w.lectura.publicado(V)
    w.accesos.fijar_permisos(w.raiz, V, d, R, ["clasificar"], "m")
    w.accesos.fijar_tope(w.raiz, V, d, P1_, 2, "m")
    dicen = lambda quien: siguen(w.ordenes.que_abre(w[quien], V, R, af("farol"), "secreto"))  # noqa: E731
    assert dicen("directora") == {hecho: [("Ana", [aqui.revelacion_id]), (textos.A_ALGUIEN, [])]}
    assert dicen("general") == {hecho: [("Ana", [aqui.revelacion_id]), ("Una persona", [alli.revelacion_id])]}


def test_desde_el_ambito_general_se_dice_a_que_personaje_de_una_partida_sigue_revelado(w):
    """A Eva solo la conoce la partida, y quien ordena la dirige también."""
    g, l = w["general"], Lote("farol", doc="farol")
    hecho = l.afirma(l.referir(ANA), "enciende", "el farol", l.frase("Ana enciende el farol"), clave="farol")
    w.mundo.lote(l)
    r = revelacion(P1, [af("farol")], Destinatario(tipo="personaje", id=EVA), 3)
    w.mundo.ok(w.mundo.esc.apply_revelation(r))
    w.lectura.publicado(V)
    assert siguen(w.ordenes.que_abre(g, V, R, af("farol"), "secreto")) == {hecho: [("Eva", [r.revelacion_id])]}


def test_al_cerrar_de_una_vez_lo_que_espera_se_dice_antes_a_quien_sigue_revelado(w):
    o, d, (hecho, rev) = w.ordenes, w["directora"], contado_que_espera(w.mundo)
    w.lectura.publicado(V)
    e, = w.abrir("directora", ambito_id=P1_).esperas()
    cierra = lambda vista: o.resolver_aviso(d, V, P1_, e.aviso_id, "secreto", "m", vistos=[x.id for x in e.dice_ocultado], vista=vista)  # noqa: E731
    antes = w.lectura.publicado(V).revision
    for vista in ("", "otra"):
        with pytest.raises(AbiertasSinCita) as x:
            cierra(vista)
        assert siguen(x.value) == {hecho: [("Ana", [rev])]} and x.value.mensaje_es == SiguenRevelados.mensaje_es
    assert w.lectura.publicado(V).revision == antes and w.abrir("directora", ambito_id=P1_).esperas()
    assert siguen(cierra(x.value.huella)) == siguen(x.value) and not w.abrir("directora", ambito_id=P1_).esperas()


def test_al_cerrar_un_acontecimiento_o_su_fecha_se_dice_a_quien_se_le_revelo_el_acontecimiento(w):
    """Con él se revelaron su lugar y su fecha: para quitárselos hay que anular la misma revelación."""
    una, _, _ = siendo_uno(w.mundo, True)
    rev = revelacion(P1, [elemento("evento", una)], Destinatario(tipo="personaje", id=ANA), 3)
    w.mundo.ok(w.mundo.esc.apply_revelation(rev))
    w.lectura.publicado(V)
    dicen = siguen(w.ordenes.que_abre(w["directora"], V, P1_, elemento("evento", una), "secreto"))
    assert una in dicen and all(x == [("Ana", [rev.revelacion_id])] for x in dicen.values())


def test_de_una_entidad_y_su_acontecimiento_se_ofrece_anular_lo_que_se_revelo_de_cada_uno(w):
    """Tienen el mismo id. A Ana se le contó dos veces quién es; a Bruno, que ocurrió. Anuladas las dos, Ana ya no sale."""
    l = Lote("fiesta", ambito=P1, nivel="partida", doc="fiesta")
    cita = l.frase("Hubo una fiesta en el molino")
    ident = l.entidad("la fiesta", cita, is_event=True)
    l.eventos.append({"event_id": ident, "evidence_ids": [cita], "decision": decision()})
    w.mundo.lote(l)
    quien_es, ocurrio = elemento("entidad", ident), elemento("evento", ident)
    for quien, suyos, sesion in ((ANA, [quien_es, elemento("nombre", ident, "la fiesta")], 3), (ANA, [quien_es], 2), (BRUNO, [ocurrio], 3)):
        w.mundo.ok(w.mundo.esc.apply_revelation(revelacion(P1, suyos, Destinatario(tipo="personaje", id=quien), sesion)))
    # La que abre un nombre no consta con el id que se pidió: el escritor pone en él qué registros abrió.
    de = lambda quien: sorted({r["revelacion_id"] for (e, _, _), r in w.mundo.almacen.nodos.items()  # noqa: E731
                               if e == M.CONCESION and r["beneficiario_id"] == quien and ident in r["elemento_clave"]})
    w.lectura.publicado(V)
    o, d = w.ordenes, w["directora"]

    def dicen(v):
        return {x.elemento.tipo.value: [(y.quien_es, [r.revelacion_id for r in y.revelaciones]) for y in x.quienes]
                for x in v.siguen_revelados if x.elemento.tipo.value in ("entidad", "evento")}
    v = o.que_cierra(d, V, P1_, l.doc, "secreto")
    assert len(de(ANA)) == 2 and dicen(v) == {"entidad": [("Ana", de(ANA))], "evento": [("Bruno", de(BRUNO))]}
    for i in de(ANA):
        o.revocar(d, V, P1_, i, "no se le contó")
    v = o.que_cierra(d, V, P1_, l.doc, "secreto")
    assert dicen(v) == {"evento": [("Bruno", de(BRUNO))]}
    assert dicen(o.clasificar(d, V, P1_, elemento("documento", l.doc), "secreto", "m", vista=v.huella)) == dicen(v)


def test_si_se_revela_a_alguien_mas_mientras_se_mira_hay_que_volver_a_mirar(w):
    o, d, _ = w.ordenes, w["directora"], contado(w.mundo)
    w.lectura.publicado(V)
    v = o.que_abre(d, V, P1_, af("candil"), "secreto")
    w.mundo.ok(w.mundo.esc.apply_revelation(revelacion(P1, [af("candil")], Destinatario(tipo="personaje", id=BRUNO), 3)))
    w.lectura.publicado(V)
    assert error(lambda: o.clasificar(d, V, P1_, af("candil"), "secreto", "m", vista=v.huella))[0] is VistaCambiada
    assert [x for x, _ in siguen(o.que_abre(d, V, P1_, af("candil"), "secreto"))[clm("candil")]] == ["Ana", "Bruno"]


def test_editar_y_retirar_ensenan_antes_lo_que_cambia_y_se_deshacen(w):
    o, d, rumor = w.ordenes, w["directora"], clm("rumor")
    edita = lambda quien=d, i=rumor, cambios=None, **kw: o.editar_afirmacion(  # noqa: E731
        quien, V, P1_, i, {"polarity": "negativa"} if cambios is None else cambios, "m", **kw)
    v = edita()
    assert af("rumor") in [c.elemento for c in v.cambian] and w.abrir("directora", ambito_id=P1_).afirmacion(rumor).polarity == "afirmativa"
    assert error(lambda: edita(huella="otra"))[0] is VistaCambiada
    assert edita(huella=v.huella) == v and w.abrir("directora", ambito_id=P1_).afirmacion(rumor).polarity == "negativa"
    x, = del_rumor(w)
    assert (x.op, x.permiso, x.deshacible) == ("editar", "dirigir", True) and x in w.abrir("directora", ambito_id=P1_).correcciones()
    assert not w.abrir("jugador", ambito_id=P1_).correcciones()
    no = error(lambda: edita(cambios={"subject_id": derive_id("ent", V, "no existe")}))
    assert error(lambda: edita(cambios={"subject_id": SOMBRA})) == no and no[0] is NoEncontrado
    for malos in ({}, {"claim_id": rumor}, {"polarity": "otra"}, {"polarity": object()}):
        assert error(lambda: edita(cambios=malos))[0] is PeticionInvalida
    assert error(lambda: edita(quien=w["jugador"]))[0] is SinPermiso
    v = o.retirar(d, V, P1_, rumor, "m")
    assert [c.elemento for c in v.desaparecen] == [af("rumor")] and ve(w, "jugador", "rumor", ambito_id=P1_)
    o.retirar(d, V, P1_, rumor, "m", huella=v.huella)
    assert not ve(w, "directora", "rumor", ambito_id=P1_)
    y = next(y for y in w.abrir("directora", ambito_id=P1_).correcciones() if y.op == "retractar")
    o.deshacer(d, V, P1_, y.correction_id, "m", huella=o.que_deshace(d, V, P1_, y.correction_id).huella)
    assert ve(w, "jugador", "rumor", ambito_id=P1_)


def test_quien_solo_conoce_un_hecho_porque_se_lo_revelaron_no_lo_edita(w):
    """Lo dice una carta secreta de la campaña, que la directora de P1 no ve. Se le dice que no, y nada de la carta."""
    l, sello = Lote("carta", ambito=CAMPANA, nivel="secreto", doc="carta"), clm("sello")
    l.afirma(l.referir(ANA), "custodia", "el sello", l.frase("Ana custodia el sello"), clave="sello")
    w.mundo.lote(l)
    w.mundo.ok(w.mundo.esc.apply_revelation(revelacion(P1, [af("sello")], Destinatario(tipo="usuario", id=usuario_de(V, w["directora"])), 2)))
    w.lectura.publicado(V)
    v = w.abrir("directora", ambito_id=P1_).afirmacion(sello)
    assert v.evidences == []
    clase, texto, _ = error(lambda: w.ordenes.editar_afirmacion(w["directora"], V, P1_, sello, {"polarity": "negativa"}, "m"))
    assert clase is NoSePuedeCorregir and "carta" not in texto and "fuente" not in texto
    assert w.abrir("directora", ambito_id=P1_).afirmacion(sello) == v


@pytest.mark.parametrize("nota", [False, True])
def test_quien_retira_algo_lo_sigue_encontrando_en_correcciones(w, nota):
    """El rumor habla de Bruno, que es de la bóveda: la directora de P1 lo lee y no lo dirige."""
    o, d, rumor = w.ordenes, w["directora"], clm("rumor")
    if nota:                                                                                     # otra persona dice lo mismo en una nota suya
        l = Lote("nota", ambito=P1, nivel="usuario", sesion=1, doc="nota")
        l.afirma(l.referir(BRUNO), "roba", "el grano", l.frase(f"Bruno robó el grano, {oculto()}"), modality="hecho",
                 attribution={"kind": "rumor", "stance": "rumorea"})
        w.mundo.lote(l)
    ve_de = lambda q, amb=P1_: [(x.op, x.reason_es, x.undone) for x in w.abrir(q, ambito_id=amb).auditoria() if x.author == "directora"]  # noqa: E731
    for f in (lambda **kw: o.editar_afirmacion(d, V, P1_, rumor, {"polarity": "negativa"}, "se leyó mal", **kw),
              lambda **kw: o.retirar(d, V, P1_, rumor, "era de otra partida", **kw)):
        f(huella=f().huella)
    assert sorted(ve_de("directora")) == [("editar", "se leyó mal", False), ("retractar", "era de otra partida", False)]
    assert not ve(w, "directora", "rumor", ambito_id=P1_) and not ocultos_en(w.abrir("directora", ambito_id=P1_).exportar().decode())
    assert ve_de("jugador") == [] and ve_de("directora2", P2_) == []
    x = next(x.correction_id for x in w.abrir("directora", ambito_id=P1_).auditoria() if x.op == "retractar")
    w.accesos.fijar_permisos(w.raiz, V, d, P1_, sorted({*CASI} - {"dirigir"}), "m")                # ser quien la dio no basta
    assert ve_de("directora") == [] and error(lambda: o.que_deshace(d, V, P1_, x))[0] in (NoEncontrado, SinPermiso)
    w.accesos.fijar_permisos(w.raiz, V, d, P1_, CASI, "m")
    o.deshacer(d, V, P1_, x, "sí era de esta", huella=o.que_deshace(d, V, P1_, x).huella)
    assert ve(w, "directora", "rumor", ambito_id=P1_) and ("retractar", "era de otra partida", True) in ve_de("directora")


def test_la_correccion_de_algo_reservado_deja_de_verse_al_perder_el_acceso(w):
    """Retirarlo no le baja el nivel. Quien dirige la partida ve lo secreto de ella aunque se le quite ese permiso suelto: lo da dirigir."""
    o, d, rumor = w.ordenes, w["directora"], clm("rumor")
    pone(w, rumor, "secreto", "lo cierra")
    o.retirar(d, V, P1_, rumor, "sobra", huella=o.retirar(d, V, P1_, rumor, "sobra").huella)
    r = w.mundo.almacen.nodos[(M.AFIRMACION, V, rumor)]
    assert (r["estado"], r["nivel"]) == ("retractada", "secreto")
    q = lambda quien="directora": w.abrir(quien, ambito_id=P1_)  # noqa: E731
    motivos = lambda quien="directora": {x.reason_es for x in q(quien).auditoria()}  # noqa: E731
    permisos = lambda *sin: w.accesos.fijar_permisos(w.raiz, V, d, P1_, sorted({*CASI} - {*sin}), "m")  # noqa: E731
    assert {"lo cierra", "sobra"} <= motivos()
    x = next(x.correction_id for x in q().correcciones() if x.motivo_es == "sobra")
    permisos("ver_secreto")
    assert {"lo cierra", "sobra"} <= motivos()
    permisos("dirigir")                                                     # lo secreto exige dirigir: ni que se cambió su nivel
    assert not q().correcciones() and not motivos()
    permisos()
    pone(w, BRUNO, "secreto", "Bruno se cierra")                            # de la bóveda: lo que se retiró hablaba de él
    assert not motivos() and not q().correcciones() and {"lo cierra", "sobra"} <= motivos("general")
    assert error(lambda: o.que_deshace(d, V, P1_, x))[0] is NoEncontrado


def test_quien_solo_clasifica_ve_el_cambio_de_nivel_de_lo_que_ve_y_no_su_motivo(w):
    pone(w, clm("rumor"), "general", "lo abre")
    q = lambda quien="directora": w.abrir(quien, ambito_id=P1_)  # noqa: E731
    suyas = lambda: [(c.op, c.motivo_es) for c in q().correcciones()]  # noqa: E731
    assert suyas() == [("cambiar_visibilidad", "lo abre")] and [x.reason_es for x in q().auditoria()] == ["lo abre"]
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], P1_, sorted({*CASI} - {"dirigir"}), "m")
    assert suyas() == [("cambiar_visibilidad", None)] and not q().auditoria()
    assert not q("jugador").correcciones() and not q("jugador").auditoria()


def test_no_se_corrige_lo_que_afecta_a_algo_que_no_se_ve_o_no_se_dirige(w):
    """La directora de P1 lee lo de la bóveda y no lo dirige; quien dirige la bóveda no ve desde ella lo que las partidas dicen de Bruno."""
    o, d = w.ordenes, w["directora"]
    assert ve(w, "directora", "ana-puerto", ambito_id=P1_)
    for f in (lambda: o.retirar(d, V, P1_, clm("ana-puerto"), "m"), lambda: o.editar_entidad(d, V, P1_, ANA, "m", nombre="Anita"),
              lambda: o.retirar(d, V, P1_, ANA, "m"), lambda: o.fusionar(d, V, P1_, ANA, [BRUNO], "m"),       # tampoco solo decirlo
              lambda: o.fusionar(d, V, P1_, ANA, [BRUNO], "m", revela_identidad=True), lambda: o.retirar(w["general"], V, R, BRUNO, "m"),
              lambda: o.fusionar(w["general"], V, R, ANA, [BRUNO], "m", revela_identidad=True)):
        assert error(f)[0] is NoSePuedeCorregir
    no = error(lambda: o.fusionar(d, V, P1_, EVA, [derive_id("ent", V, "no existe")], "m"))
    assert error(lambda: o.fusionar(d, V, P1_, EVA, [SOMBRA], "m")) == no and no[0] is NoEncontrado
    assert error(lambda: o.fusionar(d, V, P1_, EVA, [EVA], "m"))[0] is PeticionInvalida


def test_fusionar_y_renombrar_en_la_propia_partida(w):
    l = Lote("evita", ambito=P1, nivel="partida", sesion=1, doc="evita")
    e = l.frase("Evita lleva un farol")
    otra = l.entidad("Evita", e)
    l.afirma(otra, "lleva", "un farol", e, clave="farol")
    w.mundo.lote(l)
    w.lectura.publicado(V)                                                   # sin esperar a que caduque lo ya leído
    o, d, q = w.ordenes, w["directora"], lambda: w.abrir("directora", ambito_id=P1_)
    antes, escrito = q().exportar(), w.mundo.almacen.escrituras
    pide = lambda **kw: o.fusionar(d, V, P1_, EVA, [otra], "m", **kw)  # noqa: E731
    v, si = pide(), pide(revela_identidad=True)
    # Nada publicado dice que lo sean: no se fundirían, y se dice sin dar el id de la que aún no existe.
    assert [(set(x.entidades), sorted(x.nombres)) for x in v.no_se_funden] == [({EVA, otra}, ["Eva", "Evita"])] and not v.identidad_revelada
    assert pide() == v and "idn:" not in v.model_dump_json() and not (v.vuelven or v.cambian or v.desaparecen)
    assert textos.FUSION_APARTE in v.aviso_es and textos.FUSION_REVELA not in v.aviso_es
    assert si.identidad_revelada and not si.no_se_funden and si.cambian and textos.FUSION_REVELA in si.aviso_es and si.huella != v.huella
    assert error(lambda: pide(revela_identidad=True, huella=v.huella))[0] is VistaCambiada         # lo uno no confirma lo otro
    assert error(lambda: pide(huella=si.huella))[0] is VistaCambiada
    for no in ("sí", 1, None):
        assert error(lambda: pide(revela_identidad=no))[0] is PeticionInvalida
    for x in (dict(huella=v.huella), dict(huella=si.huella, revela_identidad=True)):                # aún no se ofrece
        assert error(lambda: pide(**x))[0] is SoloVistaPrevia
    assert q().exportar() == antes and w.mundo.almacen.escrituras == escrito
    corregir(w.mundo, "fusionar", [EVA, otra], {"superviviente": EVA, "revela_identidad": True}, "son la misma")
    assert q().etiqueta(otra) is None and q().afirmacion(clm("farol")).subject_id == EVA
    v = o.editar_entidad(d, V, P1_, EVA, "m", nombre="Eva la Roja")
    o.editar_entidad(d, V, P1_, EVA, "m", nombre="Eva la Roja", huella=v.huella)
    assert q().etiqueta(EVA) == "Eva la Roja"


def test_lo_que_se_funde_dice_lo_que_dejaria_de_verse_hasta_clasificarlo(w):
    l = Lote("dos", ambito=P1, nivel="partida", doc="dos")
    zenobia, telma = l.entidad("Zenobia", e := l.frase("Zenobia ríe de noche")), l.entidad("Telma", l.frase("Telma calla"))
    l.afirma(zenobia, "rie", "de noche", e, clave="rie")
    w.mundo.lote(l)
    pone(w, zenobia, "referencia", "no se puede comparar con el de la partida")
    v = w.ordenes.fusionar(w["directora"], V, P1_, telma, [zenobia], "m", revela_identidad=True)
    assert af("rie") in [x.elemento for x in v.sin_clasificar] and textos.QUEDA_SIN_CLASIFICAR in v.aviso_es
    otra = w.ordenes.fusionar(w["directora"], V, P1_, telma, [EVA], "m", revela_identidad=True)
    assert not otra.sin_clasificar and textos.QUEDA_SIN_CLASIFICAR not in otra.aviso_es


def test_de_lo_que_ve_por_una_fuente_no_se_dice_el_nivel_de_la_que_no_ve(w):
    """Ni al cerrar la suya, que la deja con el de la otra, ni al mirarla cuando la suya está sin clasificar."""
    l = Lote("nombres", ambito=P1, nivel="partida", doc="nombres")
    dama_, juglar = l.entidad("la Dama", l.frase("La Dama canta en la plaza")), l.entidad("el Juglar", l.frase("El Juglar toca en la plaza"))
    w.mundo.lote(l)
    for doc, nivel, otra, *frases in (("carta", "partida", dama_, ("Eva es la Dama", None)), ("informe", "secreto", dama_, ("Eva se disfraza de Dama", None)),
                                      ("copla", "partida", juglar, ("Eva toca el laúd", None), ("El Juglar es Eva", "referencia")),
                                      ("acta", "secreto", juglar, ("Eva cobra como Juglar", None))):
        l = Lote(doc, ambito=P1, nivel=nivel, doc=doc)
        l.opera("equivalencia", [l.referir(EVA), l.referir(otra)], *(l.frase(x, **({"nivel": n} if n else {})) for x, n in frases))
        w.mundo.lote(l)
    o, d, carta = w.ordenes, w["directora"], derive_id("doc", V, "carta")
    w.accesos.fijar_permisos(w.raiz, V, d, P1_, ["clasificar", "ver_referencia"], "m")               # quien dirige vería también lo secreto
    w.lectura.publicado(V)

    def niveles(quien):
        q = w.abrir(quien, ambito_id=P1_)
        return {n: q.elemento(elemento("equivalencia_identidad", x.equivalencia_id))[0].nivel for x in q.equivalencias(EVA) for n in x.nombres if n != "Eva"}
    assert niveles("general") == {"la Dama": "partida", "el Juglar": "secreto"}                      # el de la pieza
    assert niveles("directora") == {"la Dama": "partida", "el Juglar": "pendiente_clasificacion"}
    deja = lambda quien: {x.nivel_nuevo for x in o.que_cierra(w[quien], V, P1_, carta, "futuro").cerradas}  # noqa: E731
    assert deja("general") == {"futuro", "secreto"} and deja("directora") == {"futuro"}
    # Una orden que toque la que ve sin clasificar no se le niega porque la pieza venga de otro nivel.
    q = w.abrir("directora", ambito_id=P1_)
    x, = (x for x in q.equivalencias(EVA) if "el Juglar" in x.nombres)
    ve_ = "pendiente_clasificacion"
    tocada = ElementoAfectado(M.EQUIVALENCIA, x.equivalencia_id, (P1_,), (ve_,), nivel_visto_antes=ve_, nivel_visto_despues=ve_)
    assert q._p.ve_afectados(SimpleNamespace(elementos=[tocada], registros={}), Permiso.clasificar)
    assert not q._p.ve_afectados(SimpleNamespace(elementos=[replace(tocada, niveles=(ve_, "secreto"))], registros={}), Permiso.clasificar)


def test_cerrar_una_de_las_fuentes_de_algo_se_ve_y_se_deshace_sin_saber_nada_de_la_otra(w):
    """Una descripción y una identidad las dan dos documentos. Al de «campana», en la raíz, no llega nadie: con ese nivel se queda la pieza al
    cerrar el otro, y ni se le dice a quien lo cierra, ni le quita su orden de la lista, ni le impide deshacerla."""
    o, d = w.ordenes, w["directora"]
    l = Lote("oficios", doc="oficios")
    una, otra = l.entidad("la Mora", l.frase("La Mora vende telas")), l.entidad("la Tejedora", l.frase("La Tejedora trabaja de noche"))
    w.mundo.lote(l)
    for doc in ("misiva", "parte"):
        l = Lote(doc, doc=doc)
        l.entidad("Ana", x := l.frase(f"Ana y Bruno son amigos, dice el {doc}"), description_es="Amiga de Bruno", description_evidence_ids=[x])
        l.opera("equivalencia", [l.referir(una), l.referir(otra)], l.frase(f"La Mora es la Tejedora, dice el {doc}"))
        w.mundo.lote(l)
    misiva = derive_id("doc", V, "misiva")
    corregir(w.mundo, "cambiar_visibilidad", [derive_id("doc", V, "parte")], {"nivel": "campana"}, "cierra el parte")
    permisos = lambda *ps: (w.accesos.fijar_permisos(w.raiz, V, d, R, [*ps], "m"), w.lectura.publicado(V))  # noqa: E731
    permisos("clasificar", "ver_referencia")
    piezas = lambda: {e: r for (e, _, _), r in w.mundo.almacen.nodos.items()  # noqa: E731
                      if (e == M.DESCRIPCION and r["texto"] == "Amiga de Bruno") or (e == M.EQUIVALENCIA and set(r["entidades"]) == {una, otra})}
    niveles = lambda: {e: r["nivel"] for e, r in piezas().items()}  # noqa: E731
    dos = {"descripcion", "equivalencia_identidad"}
    v = o.que_cierra(d, V, R, misiva, "referencia")
    assert {(x.elemento.tipo.value, x.nivel_actual.value, x.nivel_nuevo.value) for x in v.cerradas if x.elemento.tipo.value in dos} == {
        (t, "general", "referencia") for t in dos}
    o.clasificar(d, V, R, elemento("documento", misiva), "referencia", "m", vista=v.huella)
    assert niveles() == {M.DESCRIPCION: "campana", M.EQUIVALENCIA: "campana"}                        # si no, no se prueba nada
    idn, q = piezas()[M.EQUIVALENCIA]["id"], w.abrir("directora", ambito_id=R)
    suya, = (x for x in q.correcciones() if x.author == "directora")
    assert suya.deshacible and suya in q.historial(elemento("equivalencia_identidad", idn))
    permisos("dirigir")
    v = o.retirar(d, V, R, idn, "m")
    assert [(x.elemento.id, x.nivel_actual.value) for x in v.desaparecen] == [(idn, "referencia")] and "campana" not in v.model_dump_json()
    permisos("clasificar", "ver_referencia")
    v = o.que_deshace(d, V, R, suya.correction_id)
    assert {(x.elemento.tipo.value, x.nivel_actual.value, x.nivel_nuevo.value) for x in v.abre if x.elemento.tipo.value in dos} == {
        (t, "referencia", "general") for t in dos} and "campana" not in v.model_dump_json()
    o.deshacer(d, V, R, suya.correction_id, "m", huella=v.huella)
    assert niveles() == {M.DESCRIPCION: "general", M.EQUIVALENCIA: "general"}


def test_donde_se_lee_un_nombre_no_dice_el_nivel_de_una_fuente_que_no_ve(w):
    """La descripción la dan dos documentos. Al de «campana», en la raíz, no llega nadie: su nivel ni se le dice ni decide si está abierta."""
    for doc in ("misiva", "parte"):
        l = Lote(doc, doc=doc)
        l.entidad("Ana", x := l.frase(f"Ana y Bruno son amigos, dice el {doc}"), description_es="Amiga de Bruno", description_evidence_ids=[x])
        w.mundo.lote(l)
    for doc, nivel in (("parte", "campana"), ("misiva", "referencia")):
        corregir(w.mundo, "cambiar_visibilidad", [derive_id("doc", V, doc)], {"nivel": nivel}, f"cierra {doc}")
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], R, ["clasificar", "ver_referencia"], "m")
    w.lectura.publicado(V)
    r, = [r for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.DESCRIPCION and r["texto"] == "Amiga de Bruno"]
    assert r["nivel"] == "campana" and len(r["aportes"]) == 2                                        # si no, no se prueba nada
    lee = lambda n: [x.pieza.nivel for x in w.ordenes.donde_se_lee(w["directora"], V, R, elemento("nombre", BRUNO, "Bruno"), n).piezas  # noqa: E731
                     if x.pieza.texto_es == "Amiga de Bruno"]
    assert lee("denegado") == ["referencia"] and lee("referencia") == []


def test_la_descripcion_que_se_ofrece_clasificar_es_la_que_cambia(w):
    """Dos del mismo nivel se llaman igual en el contrato. Y abrir una sin abrir lo que la sostiene no se la enseña a nadie más."""
    l = Lote("cripta", nivel="secreto", doc="cripta")
    l.entidad("Ana", x := l.frase("Ana baja cada noche a la cripta"), description_es="Guardiana de la cripta", description_evidence_ids=[x])
    w.mundo.lote(l)
    w.lectura.publicado(V)
    lee = lambda quien, a: w.abrir(quien, ambito_id=a).nombres_y_descripciones(ANA)  # noqa: E731
    suya, = [x for x in lee("general", R) if (x.elemento.tipo.value, x.elemento.subclave, x.ambito_id) == ("descripcion", "secreto", R)]
    vio = w.ordenes.que_cambia_descripcion(w["general"], V, R, suya.elemento, "general")
    w.ordenes.clasificar(w["general"], V, R, suya.elemento, "general", "m", vista=vio.huella)
    hoy = {r["texto"]: r["nivel"] for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.DESCRIPCION and r["titular_id"] == ANA}
    assert hoy["Guardiana de la cripta"] != hoy["Heredera de Sombra"] and hoy[suya.texto_es] == "general"
    assert not {"Guardiana de la cripta", "Heredera de Sombra"} & {x.texto_es for x in lee("jugador", P1_)}


def test_antes_de_cerrar_una_descripcion_se_dice_cuales_van_con_ella_y_nada_de_la_que_no_ve(w, monkeypatch):
    o, d = w.ordenes, w["directora"]
    w.accesos.fijar_permisos(w.raiz, V, d, R, ["clasificar"], "m")

    def describe(doc, texto):
        l = Lote(doc, doc=doc)
        l.entidad("Ana", x := l.frase(f"De Ana se cuenta: {texto}"), description_es=texto, description_evidence_ids=[x])
        w.mundo.lote(l)
        w.lectura.publicado(V)
        return x
    niveles = lambda: {r["texto"]: r["nivel"] for (e, _, _), r in w.mundo.almacen.nodos.items()  # noqa: E731
                       if e == M.DESCRIPCION and r["titular_id"] == ANA}
    ofrece = lambda quien: [x for x in w.abrir(quien, ambito_id=R).nombres_y_descripciones(ANA)  # noqa: E731
                            if (x.elemento.tipo.value, x.elemento.subclave) == ("descripcion", "general")]
    describe("barca", "Barquera de Puerto")
    suya, = ofrece("directora")
    que = lambda nivel, quien=d, e=suya.elemento: o.que_cambia_descripcion(quien, V, R, e, nivel).otras  # noqa: E731
    antes = que("referencia")
    assert suya.texto_es == "Barquera de Puerto" and [x.texto_es for x in antes] == ["Vecina de Puerto"] and que("general") == []
    corregir(w.mundo, "cambiar_visibilidad", [describe("soplo", "Cómplice del robo")], {"nivel": "secreto"}, "solo la cita")
    assert que("referencia") == antes and que("general") == [] and ofrece("directora") == [suya]
    assert "Cómplice del robo" in {x.texto_es for x in (*ofrece("general"), *que("denegado", w["general"]))}      # si no, no se prueba nada
    with monkeypatch.context() as x:                                                                 # ni aunque el escritor mirara con más ojos
        real = w.lectura.lectores
        x.setattr(w.lectura, "lectores", lambda b, _: real(b, w["general"]))
        assert que("referencia") == antes
    oculta = niveles()["Cómplice del robo"]
    assert error(lambda: o.clasificar(d, V, R, suya.elemento, "referencia", "m"))[0] is VistaCambiada       # sin haberlo mirado, no
    o.clasificar(d, V, R, suya.elemento, "referencia", "m", vista=o.que_cambia_descripcion(d, V, R, suya.elemento, "referencia").huella)
    hoy = niveles()
    assert (hoy["Barquera de Puerto"], hoy["Vecina de Puerto"], hoy["Cómplice del robo"]) == ("referencia", "referencia", oculta)
    assert error(que, "referencia")[0] is NoEncontrado                                               # ya no ve ninguna
    assert error(que, "referencia", w["jugador"])[0] is SinPermiso
    assert error(que, "referencia", w["general"], elemento("entidad", ANA))[0] is PeticionInvalida


@pytest.mark.parametrize("tercera", ["Barquera de Puerto", "Alfarera de Puerto"])
@pytest.mark.parametrize("fuente, permisos, nivel", [
    ("referencia", ["clasificar", "ver_referencia"], "referencia"), ("secreto", ["clasificar", "dirigir"], "director")])
def test_de_las_descripciones_que_van_con_otra_se_dicen_las_que_vera_cambiar(w, fuente, permisos, nivel, tercera):
    """La de «Amiga» la da además un documento de «campana», al que en la raíz no llega nadie. Que sea menos cerrado no se nota: ni en cuál se
    le enseña (a igual nivel para quien mira, la primera por su texto), ni en cuáles se cierran con ella, que son las que ve más abiertas."""
    o, d = w.ordenes, w["directora"]
    for doc, texto in (("misiva", "Amiga de Bruno"), ("parte", "Amiga de Bruno"), ("barca", tercera)):
        l = Lote(doc, doc=doc)
        l.entidad("Ana", x := l.frase(f"De Ana se cuenta en {doc}: {texto}"), description_es=texto, description_evidence_ids=[x])
        w.mundo.lote(l)
    for doc, suyo in (("parte", "campana"), ("misiva", fuente), ("barca", fuente)):
        corregir(w.mundo, "cambiar_visibilidad", [derive_id("doc", V, doc)], {"nivel": suyo}, f"cierra {doc}")
    w.accesos.fijar_permisos(w.raiz, V, d, R, permisos, "m")

    def ve_ahora():
        w.lectura.publicado(V)
        p = w.abrir("directora", ambito_id=R)._p
        return {r["texto"]: p.nivel_visto(M.DESCRIPCION, r) for r in p._b.todos(M.DESCRIPCION) if p.ve_registro(M.DESCRIPCION, r["id"])}
    antes, suya = ve_ahora(), ElementoRef(tipo="descripcion", id=ANA, subclave="general")
    assert antes["Amiga de Bruno"] == fuente
    v = o.que_cambia_descripcion(d, V, R, suya, nivel)
    assert (v.texto_es, [x.texto_es for x in v.otras]) == (min("Amiga de Bruno", tercera), ["Vecina de Puerto"])
    o.clasificar(d, V, R, suya, nivel, "m", vista=v.huella)
    hoy = ve_ahora()
    assert {x for x in antes if hoy.get(x) != antes[x]} - {v.texto_es} == {"Vecina de Puerto"}


@pytest.mark.parametrize("despues", ["se abre la cita", "se abre su fragmento", "lo dice otra fuente"])
def test_que_algo_era_secreto_por_su_fuente_solo_consta_a_quien_llegaba_a_verlo(w, monkeypatch, despues):
    """Alguien abre una identidad que solo daba una fuente secreta, y después abre la cita o lo cuenta también una fuente pública. Quien no
    ve secretos ve hoy la identidad, y no que hubo que abrirla: con una afirmación tampoco lo sabría. La cita solo se lee con su fragmento
    abierto: que ella ya lo estuviera al dar la orden no basta. Ni que después se confirmó: esa
    segunda orden no cambia ningún nivel, y que entonces no llegara a verla solo lo dice cuándo llegó cada cita."""
    d = w["directora"]
    w.accesos.fijar_permisos(w.raiz, V, d, R, ["clasificar"], "m")
    l = Lote("oficios", doc="oficios")
    una, otra = l.entidad("la Mora", l.frase("La Mora vende telas")), l.entidad("la Tejedora", l.frase("La Tejedora trabaja de noche"))
    w.mundo.lote(l)
    l = Lote("informe", nivel="secreto", doc="informe")
    l.opera("equivalencia", [l.referir(una), l.referir(otra)], cita := l.frase("La Mora es la Tejedora"))
    w.mundo.lote(l)
    idn, = (r["id"] for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.EQUIVALENCIA and set(r["entidades"]) == {una, otra})
    assert w.mundo.almacen.nodos[(M.EQUIVALENCIA, V, idn)]["nivel"] == "secreto"
    if despues == "se abre su fragmento":
        pone(w, cita, "general", "la frase, por ahora, suelta")
    pone(w, idn, "general", "ya se sabe")
    pone(w, idn, "general", "se queda como está")
    if despues != "lo dice otra fuente":
        if despues == "se abre la cita":
            pone(w, cita, "general", "y lo que lo dice")
        pone(w, w.mundo.almacen.nodos[(M.EVIDENCIA, V, cita)]["chunk_id"], "general", "y el pasaje")
    else:
        monkeypatch.setattr(w.mundo.esc, "_reloj", lambda: T + timedelta(minutes=1))
        l = Lote("bando", doc="bando")
        l.opera("equivalencia", [l.referir(una), l.referir(otra)], l.frase("Sépase que la Mora es la Tejedora"))
        w.mundo.lote(l)
    w.lectura.publicado(V)
    suyas = lambda quien: [x.op for x in w.abrir(quien, ambito_id=R).historial(elemento("equivalencia_identidad", idn))]  # noqa: E731
    assert idn in [x.equivalencia_id for x in w.abrir("directora", ambito_id=R).equivalencias(una)]        # si no, no se prueba nada
    assert "cambiar_visibilidad" in suyas("general") and suyas("directora") == []


def test_lo_que_se_veia_al_ordenarlo_consta_aunque_despues_se_cierre_la_cita_por_la_que_se_veia(w, monkeypatch):
    """La identidad era pública por una carta cuando alguien la restringió. Hoy la carta es secreta y se ve por otra fuente, que llegó después:
    lo que cuenta es cómo estaba entonces la carta."""
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], R, ["clasificar", "ver_referencia"], "m")
    l = Lote("oficios", doc="oficios")
    una, otra = l.entidad("la Mora", l.frase("La Mora vende telas")), l.entidad("la Tejedora", l.frase("La Tejedora trabaja de noche"))
    w.mundo.lote(l)
    l = Lote("carta", doc="carta")
    l.opera("equivalencia", [l.referir(una), l.referir(otra)], cita := l.frase("La Mora es la Tejedora"))
    w.mundo.lote(l)
    idn, = (r["id"] for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.EQUIVALENCIA and set(r["entidades"]) == {una, otra})
    pone(w, idn, "referencia", "solo para consulta")
    monkeypatch.setattr(w.mundo.esc, "_reloj", lambda: T + timedelta(minutes=1))
    l = Lote("bando", doc="bando")
    l.opera("equivalencia", [l.referir(una), l.referir(otra)], l.frase("Bajo ambos nombres vive una sola mujer"))
    w.mundo.lote(l)
    pone(w, cita, "secreto", "la carta no la lee nadie")
    w.lectura.publicado(V)
    q = w.abrir("directora", ambito_id=R)
    x, = q.equivalencias(una)
    assert (x.equivalencia_id, [c.quote for c in x.evidences]) == (idn, ["Bajo ambos nombres vive una sola mujer"])      # si no, no se prueba nada
    assert [x.op for x in q.historial(elemento("equivalencia_identidad", idn))] == ["cambiar_visibilidad"]


@pytest.mark.parametrize("orden, datos", [("retractar", {}), ("cambiar_visibilidad", {"nivel": "secreto"})])
def test_una_identidad_que_sigue_igual_por_lo_que_se_decidio_de_otra_le_sale_en_un_aviso_a_quien_la_ve(w, orden, datos):
    copia, _ = identidad_copiada(w.mundo, orden, datos)
    w.lectura.publicado(V)
    suyos = lambda quien: [a for a in w.abrir(quien, ambito_id=P1_).avisos() if a.clase == "cierre_copiado"]  # noqa: E731
    a, = suyos("directora")
    assert [x.elemento.id for x in a.afectados] == [copia] and not suyos("jugador")


def copiados(w, quien) -> list:
    w.lectura.publicado(V)
    return [a for a in w.abrir(quien, ambito_id=P1_).avisos() if a.clase == "cierre_copiado"]


def le_consta(w, quien, tipo, ident) -> bool:
    w.lectura.publicado(V)
    try:
        return bool(w.abrir(quien, ambito_id=P1_).elemento(elemento(tipo, ident)))
    except NoEncontrado:
        return False


TIPO = {"evento": "evento", "fecha": "evento", "entidad": "entidad", "retirada": "entidad"}


@pytest.mark.parametrize("que", [*TIPO])
def test_lo_que_se_cerro_siendo_uno_se_avisa_con_su_nombre_y_su_orden_y_se_quita_de_los_dos_al_deshacerla(w, que):
    copia, nombrada, orden = cerrado_siendo_uno(w.mundo, que)
    a, = copiados(w, "directora")
    assert (a.elemento.id, a.retirada, a.ordenes) == (copia, que == "retirada", [orden]) and not copiados(w, "jugador")
    assert (a.copiado_es, a.texto_es) == {"evento": ("acontecimiento", "la verbena"), "fecha": ("fecha", "la verbena, fecha: 1204")}.get(que, ("entidad", "Olaya"))
    assert not le_consta(w, "jugador", TIPO[que], copia) and not le_consta(w, "jugador", TIPO[que], nombrada)
    o, d = w.ordenes, w["directora"]
    o.deshacer(d, V, P1_, orden, "m", huella=o.que_deshace(d, V, P1_, orden).huella)
    assert not copiados(w, "directora") and le_consta(w, "jugador", TIPO[que], copia) and le_consta(w, "jugador", TIPO[que], nombrada)


@pytest.mark.parametrize("que", ["evento", "fecha", "entidad"])
def test_abrir_despues_de_separarlos_vale_solo_para_el_que_se_nombra(w, que):
    copia, nombrada, _ = cerrado_siendo_uno(w.mundo, que)
    w.lectura.publicado(V)
    w.ordenes.clasificar(w["directora"], V, P1_, elemento(TIPO[que], copia), "partida", "este sí")
    assert not copiados(w, "directora") and le_consta(w, "jugador", TIPO[que], copia) and not le_consta(w, "jugador", TIPO[que], nombrada)


def test_la_orden_por_la_que_algo_sigue_retirado_no_se_ofrece_a_quien_no_puede_deshacerla(w):
    cerrado_siendo_uno(w.mundo, "retirada")
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], P1_, sorted({*CASI} - {"dirigir"}), "m")
    a, = copiados(w, "directora")
    assert (a.texto_es, a.ordenes) == ("Olaya", [])


def test_lo_que_se_cerro_siendo_uno_no_se_avisa_a_quien_no_lee_ninguna_cita_suya(w):
    cerrado_siendo_uno(w.mundo, "evento")
    w.mundo.almacen.nodos[(M.DOCUMENTO, V, derive_id("doc", V, "la verbena"))]["nivel"] = "denegado"      # y su cita, abierta
    assert not copiados(w, "directora")


def en_la_sesion(n: int) -> dict:
    return {"precision": "orden_sesion", "session_id": sesion_id(V, P1_, n), "session_order": n, "original_text": "esa noche"}


def test_lo_que_se_cerro_siendo_uno_no_se_avisa_a_quien_no_alcanza_la_sesion_en_que_fue(w):
    """La cita la lee, y la fecha no le sale en ningún sitio: es una sesión posterior a su tope."""
    copia, _, _ = cerrado_siendo_uno(w.mundo, "fecha", en_la_sesion(9), "referencia")                      # lo secreto, solo quien dirige
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], P1_, sorted({*CASI} - {"dirigir"}), "m")        # y a quien dirige no la para ningún tope
    assert not copiados(w, "directora")
    w.accesos.fijar_tope(w.raiz, V, w["directora"], P1_, 9, "m")
    assert [a.elemento.id for a in copiados(w, "directora")] == [copia]


def test_que_dos_fechas_no_coinciden_no_se_dice_a_quien_no_alcanza_la_sesion_de_una(w):
    for doc, fecha in (("bando", EN_1204), ("carta", en_la_sesion(9))):
        l = Lote(doc, ambito=P1, nivel="partida", doc=doc)
        x = l.frase(f"De la verbena habla también el {doc}")
        l.eventos.append({"event_id": l.entidad("la verbena", x, is_event=True), "evidence_ids": [x], "decision": decision(), "time": fecha})
        w.mundo.lote(l)
    w.lectura.publicado(V)
    aviso, = (r for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.AVISO and r["clase"] == "contradiccion")
    dichas = [json.loads(w.mundo.almacen.nodos[(M.EVENTO, V, i)]["tiempo"])["session_order"] for i in aviso["registros"]]
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], P1_, sorted({*CASI} - {"dirigir"}), "m")        # a quien dirige no la para ningún tope
    assert dichas == [None, 9]                                                               # el aviso es de la primera, que sí alcanza
    suyos = lambda: [a.aviso_id for a in w.abrir("directora", ambito_id=P1_).avisos() if a.clase == "contradiccion"]  # noqa: E731
    assert suyos() == []
    w.accesos.fijar_tope(w.raiz, V, w["directora"], P1_, 9, "m")
    assert suyos() == [aviso["id"]]


def test_si_lo_que_se_cerro_pasa_a_ser_parte_de_otra_cosa_no_queda_un_aviso_que_no_le_sale_a_nadie(w):
    l = Lote("otra más", ambito=P1, nivel="partida", doc="otra más")
    tercera = l.entidad("Olvido", l.frase("En 1204 se habló de Olvido"))
    w.mundo.lote(l)
    cuantos = lambda: sum(x.avisos for x in w.accesos.avisos_sin_nadie(w["administradora"], V, R) if x.ambito_id == P1_)  # noqa: E731
    w.lectura.publicado(V)
    antes = cuantos()
    copia, _, _ = cerrado_siendo_uno(w.mundo, "entidad")
    assert copiados(w, "directora")
    corregir(w.mundo, "fusionar", [copia], {"superviviente": tercera, "revela_identidad": True}, "es Olvido")
    assert not copiados(w, "directora") and cuantos() == antes


@pytest.mark.parametrize("que", ["evento", "entidad"])
def test_si_vuelven_a_ser_uno_no_queda_un_aviso_que_no_le_sale_a_nadie(w, que):
    cuantos = lambda: sum(x.avisos for x in w.accesos.avisos_sin_nadie(w["administradora"], V, R) if x.ambito_id == P1_)  # noqa: E731
    antes = cuantos()
    copia, nombrada, _ = cerrado_siendo_uno(w.mundo, que)
    assert copiados(w, "directora")
    corregir(w.mundo, "fusionar", [copia], {"superviviente": nombrada, "revela_identidad": True}, "pues sí lo eran")
    assert not copiados(w, "directora") and cuantos() == antes


def test_si_un_aviso_vuelve_cuando_ya_son_uno_otra_vez_no_se_cuenta_como_que_no_lo_ve_nadie(w):
    """Se separan, alguien decide del que no se nombró y se vuelven a unir. Deshacer esa decisión devuelve el aviso a como estaba."""
    cuantos = lambda: sum(x.avisos for x in w.accesos.avisos_sin_nadie(w["administradora"], V, R) if x.ambito_id == P1_)  # noqa: E731
    w.lectura.publicado(V)
    antes = cuantos()
    copia, nombrada, _ = cerrado_siendo_uno(w.mundo, "evento")
    pendientes = lambda: [i for (e, _, i), r in w.mundo.almacen.nodos.items()  # noqa: E731
                          if e == M.AVISO and (r["clase"], r["estado"]) == ("cierre_copiado", "pendiente")]
    suyo = pendientes()
    assert len(suyo) == 1 and copiados(w, "directora")
    decide = corregir(w.mundo, "cambiar_visibilidad", [copia], {"nivel": "partida", "ambito_id": P1_, "elementos": [{"tipo": "evento", "id": copia}]}, "este sí")
    assert not pendientes()
    corregir(w.mundo, "fusionar", [copia], {"superviviente": nombrada, "revela_identidad": True}, "pues sí lo eran")
    corregir(w.mundo, "deshacer", [copia], motivo="mejor no", undo_of=decide)
    assert pendientes() == suyo                                                                            # si no, no se prueba nada
    assert not copiados(w, "directora") and cuantos() == antes


@pytest.mark.parametrize("que", ["evento", "fecha"])
def test_antes_de_cerrar_un_acontecimiento_unido_a_otro_se_dice_que_se_cierra_tambien_el_otro(w, que):
    una, otra, _ = siendo_uno(w.mundo, True)
    suya, la_otra = (una, otra) if que == "evento" else (fecha_de(w.mundo, una), fecha_de(w.mundo, otra))
    w.lectura.publicado(V)
    o, d, suyo = w.ordenes, w["directora"], elemento("evento", suya)
    v = o.que_abre(d, V, P1_, suyo, "secreto")
    x, = v.tambien
    assert x.elemento.id == la_otra and "En 1204 se habló de la verbena" in x.texto_es
    assert not o.que_abre(d, V, P1_, suyo, "partida").tambien                                         # sin cerrar nada, nada
    assert error(lambda: o.clasificar(d, V, P1_, suyo, "secreto", "m", vista=""))[0] is VistaCambiada and le_consta(w, "jugador", "evento", la_otra)
    assert o.clasificar(d, V, P1_, suyo, "secreto", "m", vista=v.huella).tambien == v.tambien
    assert not le_consta(w, "jugador", "evento", suya) and not le_consta(w, "jugador", "evento", la_otra)


def test_del_acontecimiento_unido_que_no_ve_quien_ordena_no_se_dice_nada(w):
    """El de la verbena está reservado a la dirección: cerrar el otro a secreto cierra los dos, y solo se le dice a quien lo ve."""
    una, otra, _ = siendo_uno(w.mundo, True)
    pone(w, derive_id("doc", V, "la verbena"), "director", "no lo sabe la mesa")
    w.lectura.publicado(V)
    mira = lambda: w.ordenes.que_abre(w["directora"], V, P1_, elemento("evento", una), "secreto")  # noqa: E731
    assert [x.elemento.id for x in mira().tambien] == [otra]                                          # si no, no se prueba nada
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], P1_, sorted({*CASI} - {"dirigir", "ver_secreto"}), "m")
    v = mira()
    assert v.tambien == [] and v.huella is None and otra not in v.model_dump_json()


def test_si_se_publica_algo_mientras_se_mira_un_acontecimiento_se_vuelve_a_mirar_o_se_dice_que_ha_cambiado(w, monkeypatch):
    """Lo que nombra el escritor puede no estar en lo que ha leído la web."""
    una, _, _ = siendo_uno(w.mundo, True)
    w.lectura.publicado(V)
    o, d, suyo, real, veces = w.ordenes, w["directora"], elemento("evento", una), w.mundo.esc.alcance_de, []
    vio = o.que_abre(d, V, P1_, suyo, "secreto")

    def despues(*a, **kw):
        veces.append(1)
        v = real(*a, **kw)
        return replace(v, revision=v.revision + 1) if len(veces) <= tarde else v
    monkeypatch.setattr(w.mundo.esc, "alcance_de", despues)
    tarde = 1
    assert o.que_abre(d, V, P1_, suyo, "secreto") == vio and len(veces) == 2
    tarde = 99
    assert error(lambda: o.que_abre(d, V, P1_, suyo, "secreto"))[0] is NoDisponible
    assert error(lambda: o.clasificar(d, V, P1_, suyo, "secreto", "m", vista=vio.huella))[0] is VistaCambiada
    assert le_consta(w, "jugador", "evento", una)


def del_copiado(w, orden, datos):
    """(la copia, la orden que cerró o retiró la otra, lo que ve de ellas quien juega)"""
    copia, gala = identidad_copiada(w.mundo, orden, datos)
    w.lectura.publicado(V)
    return copia, derive_id("cor", V, orden, "no lo son"), lambda: {
        x.equivalencia_id for x in w.abrir("jugador", ambito_id=P1_).equivalencias() if gala in x.entidades}


@pytest.mark.parametrize("a_la_vez", [True, False])
@pytest.mark.parametrize("orden, datos", [("retractar", {}), ("cambiar_visibilidad", {"nivel": "secreto"})])
def test_al_deshacer_se_dice_cuales_siguen_igual_y_se_recuperan_entonces_o_despues(w, orden, datos, a_la_vez):
    copia, cor, ve_quien_juega = del_copiado(w, orden, datos)
    o, d = w.ordenes, w["directora"]
    v = o.que_deshace(d, V, P1_, cor)
    x, = v.copias
    assert (x.elemento.id, x.retirada, x.recuperable, x.pedida, x.sigue) == (copia, orden == "retractar", True, False, True)
    assert "Gala" in x.texto_es and copia not in {c.elemento.id for c in (*v.abre, *v.vuelven)} and not ve_quien_juega()
    if not a_la_vez:
        assert [c.sigue for c in o.deshacer(d, V, P1_, cor, "m", huella=v.huella).copias] == [True]
        assert len(ve_quien_juega()) == 1 and copia not in ve_quien_juega()
        suya, = (c for c in w.abrir("directora", ambito_id=P1_).correcciones() if c.correction_id == cor)
        assert (suya.undone, suya.deshacible, suya.copias) == (True, False, [copia])
        v = o.que_deshace(d, V, P1_, cor)                     # ya deshecha y sin pedir nada: dice que queda esa, no que no quede ninguna
        assert v.ya_deshecha and [c.sigue for c in v.copias] == [True] and not (v.abre or v.vuelven)
        assert error(lambda: o.deshacer(d, V, P1_, cor, "m", huella=v.huella))[0] is NoSePuedeDeshacer
    p = o.que_deshace(d, V, P1_, cor, copias=[copia])
    assert [(c.pedida, c.sigue) for c in p.copias] == [(True, False)] and copia in {c.elemento.id for c in (*p.abre, *p.vuelven)}
    antes = ve_quien_juega()
    assert error(lambda: o.deshacer(d, V, P1_, cor, "m", copias=[copia], huella=v.huella))[0] is DeshacerSinVer and ve_quien_juega() == antes
    assert o.deshacer(d, V, P1_, cor, "m", copias=[copia], huella=p.huella) == p
    assert len(ve_quien_juega()) == 2 and copia in ve_quien_juega()
    assert not [a for a in w.abrir("directora", ambito_id=P1_).avisos() if a.clase == "cierre_copiado"]
    assert error(lambda: o.que_deshace(d, V, P1_, cor))[0] is NoSePuedeDeshacer                      # ya no queda ninguna


def test_de_una_que_sigue_retirada_y_no_ve_no_se_dice_nada_al_deshacer(w):
    copia, cor, _ = del_copiado(w, "retractar", {})
    nodo = lambda e, i: w.mundo.almacen.nodos[(e, V, i)]  # noqa: E731
    assert w.ordenes.que_deshace(w["directora"], V, P1_, cor).copias                                  # si no, no se prueba nada
    pone(w, nodo(M.EVIDENCIA, nodo(M.EQUIVALENCIA, copia)["evidencias"][0])["document_id"], "denegado", "no lo lee nadie")
    w.lectura.publicado(V)
    o, d = w.ordenes, w["directora"]
    suya, = (c for c in w.abrir("directora", ambito_id=P1_).correcciones() if c.correction_id == cor)
    v = o.que_deshace(d, V, P1_, cor)
    assert suya.copias == v.copias == [] and copia not in v.model_dump_json()
    assert error(lambda: o.que_deshace(d, V, P1_, cor, copias=[copia])) == error(
        lambda: o.que_deshace(d, V, P1_, cor, copias=[derive_id("idn", V, "no existe")]))
    o.deshacer(d, V, P1_, cor, "m", huella=v.huella)
    assert error(lambda: o.que_deshace(d, V, P1_, cor))[0] is NoSePuedeDeshacer


@pytest.mark.parametrize("orden, datos", [("retractar", {}), ("cambiar_visibilidad", {"nivel": "secreto"})])
def test_la_identidad_que_se_quedo_igual_y_no_le_sale_a_nadie_la_cuenta_quien_administra(w, orden, datos):
    del_copiado(w, orden, datos)
    for q, amb in (("general", R), ("directora", P1_)):
        w.accesos.fijar_permisos(w.raiz, V, w[q], amb, sorted({*CASI} - {"clasificar"}), "m")
    cuantos = lambda: sum(x.avisos for x in w.accesos.avisos_sin_nadie(w["administradora"], V, R) if x.ambito_id == P1_)  # noqa: E731
    antes = cuantos()
    a, = (r["id"] for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.AVISO and r["clase"] == "cierre_copiado")
    w.mundo.esc.resolver_aviso(V, a, autor="x", motivo="m")
    w.lectura.publicado(V)
    assert antes - cuantos() == 1


def test_antes_de_cerrar_o_retirar_un_enlace_se_dice_cuales_dicen_lo_mismo_y_siguen(w):
    de_todos, de_p1 = enlaces_iguales(w.mundo)
    w.lectura.publicado(V)
    o, d, suyo = w.ordenes, w["directora"], elemento("equivalencia_identidad", de_p1)
    ids = lambda v: [(x.elemento.id, x.ambito_id, x.cambia) for x in v.iguales]  # noqa: E731
    cerrar, retirar = o.que_abre(d, V, P1_, suyo, "secreto"), o.retirar(d, V, P1_, de_p1, "m")
    assert ids(cerrar) == ids(retirar) == [(de_todos, R, False)]
    assert ids(o.que_abre(w["general"], V, R, elemento("equivalencia_identidad", de_todos), "secreto")) == [(de_p1, P1_, False)]      # y los de las partidas que ve
    pone(w, de_todos, "secreto", "no lo sabe la mesa")
    w.lectura.publicado(V)
    sin_el = o.que_abre(d, V, P1_, suyo, "secreto")
    assert sin_el.iguales == [] and de_todos not in sin_el.model_dump_json()
    for f in (lambda: o.clasificar(d, V, P1_, suyo, "secreto", "m", vista=cerrar.huella), lambda: o.retirar(d, V, P1_, de_p1, "m", huella=retirar.huella)):
        assert error(f)[0] is VistaCambiada
    assert o.clasificar(d, V, P1_, suyo, "secreto", "m", vista=sin_el.huella).iguales == []
    assert w.mundo.almacen.nodos[(M.EQUIVALENCIA, V, de_p1)]["nivel"] == "secreto"


def test_una_sola_huella_para_los_que_dicen_lo_mismo_y_para_lo_que_no_se_vera(w):
    """Cambia una cosa y luego la otra, y nada más: con lo que se enseñó antes no se hace nada."""
    de_todos, de_p1 = enlaces_iguales(w.mundo)
    nodo = lambda: w.mundo.almacen.nodos[(M.EQUIVALENCIA, V, de_p1)]  # noqa: E731
    cita, = nodo()["evidencias"]
    pone(w, cita, "secreto", "la bitácora no la lee nadie")
    pone(w, de_p1, "secreto", "ni el enlace")                  # su nivel ya no depende de la cita
    o, d, suyo = w.ordenes, w["directora"], elemento("equivalencia_identidad", de_p1)

    def mira():
        w.lectura.publicado(V)
        v = o.que_abre(d, V, P1_, suyo, "partida")
        return v, [x.elemento.id for x in v.iguales], [x.elemento.id for x in v.sin_cita]

    def no_se_hace(vista):
        antes = w.lectura.publicado(V).revision
        assert error(lambda: o.clasificar(d, V, P1_, suyo, "partida", "m", vista=vista))[0] is VistaCambiada
        assert w.lectura.publicado(V).revision == antes and nodo()["nivel"] == "secreto"
    v, *dice = mira()
    assert dice == [[de_todos], [de_p1]]
    no_se_hace("")
    pone(w, de_todos, "secreto", "no lo sabe la mesa")
    sin_el, *dice = mira()
    assert dice == [[], [de_p1]]
    no_se_hace(v.huella)
    pone(w, cita, "partida", "ya se puede leer")
    y_se_vera, *dice = mira()
    assert dice == [[], []]
    no_se_hace(sin_el.huella)
    r = o.clasificar(d, V, P1_, suyo, "partida", "m", vista=y_se_vera.huella)
    assert (r.iguales, r.sin_cita, nodo()["nivel"]) == ([], [], "partida")


@pytest.mark.parametrize("nivel", ["partida", "secreto"])
@pytest.mark.parametrize("orden, datos", [("retractar", {}), ("cambiar_visibilidad", {"nivel": "secreto"})])
def test_un_hecho_que_sigue_igual_por_lo_que_se_decidio_de_otro_le_sale_en_un_aviso_a_quien_lo_ve(w, orden, datos, nivel):
    """Con la orden de la que le viene, si podría deshacerla. A quien clasifica y no lo ve no le sale; si lo ve y no dirige, no se le dice qué
    orden lo retiró. Deshacerla cierra el aviso."""
    copia, cierre = hecho_copiado(w.mundo, orden, datos, nivel)
    ident = lambda a: (a.elemento.id, a.copiado_es, a.retirada, a.ordenes)  # noqa: E731
    suyos = lambda quien: copiados(w, quien)  # noqa: E731
    a, = suyos("directora")
    assert ident(a) == (copia, "hecho", orden == "retractar", [cierre]) and ocultos_en(a.texto_es) and not suyos("jugador")
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], P1_, sorted({*CASI} - {"dirigir", "ver_secreto"}), "m")
    lo_ve = nivel == "partida" and orden == "retractar"
    assert [ident(x) for x in suyos("directora")] == ([(copia, "hecho", True, [])] if lo_ve else [])
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], P1_, CASI, "m")
    corregir(w.mundo, "deshacer", w.mundo.almacen.nodos[(M.CORRECCION, V, cierre)]["objetivos"], motivo="sí que consta", undo_of=cierre)
    assert suyos("directora") == [] and copia in w.abrir("directora", ambito_id=P1_)._p.afirmaciones


def test_un_hecho_que_quedo_denegado_por_lo_que_se_decidio_de_otro_se_avisa_sin_decir_que_es(w):
    copia, _ = hecho_copiado(w.mundo, "cambiar_visibilidad", {"nivel": "denegado"})
    w.lectura.publicado(V)
    suyos = lambda q: [a for a in w.abrir(q, ambito_id=P1_).avisos() if a.clase == "cierre_copiado"]  # noqa: E731
    a, = suyos("directora")
    assert (a.elemento.id, a.copiado_es, a.denegada, a.retirada, a.texto_es) == (copia, "hecho", True, False, textos.DENEGADO)
    assert not ocultos_en(a.model_dump_json()) and not suyos("jugador")
    w.ordenes.resolver_aviso(w["directora"], V, P1_, a.aviso_id, None, "está bien así")
    assert not suyos("directora")


def test_si_se_retira_un_hecho_y_otro_igual_que_no_se_veia_se_sigue_leyendo_se_avisa_a_quien_ve_los_dos(w):
    """Quien fundió a las dos y quien lo retira no ven el de Noa."""
    l = Lote("patio", ambito=P1, nivel="partida", doc="patio")
    nadia, noa = (l.entidad(n, l.frase(f"{n} cruza el patio")) for n in ("Nadia", "Noa"))
    w.mundo.lote(l)
    hechos = []
    for n, quien, nivel in (("Nadia", nadia, "partida"), ("Noa", noa, "secreto")):
        l = Lote(f"llave-{n}", ambito=P1, nivel=nivel, doc=f"llave-{n}")
        hechos.append(l.afirma(l.referir(quien), "guarda", "la llave del patio", l.frase(f"{n} guarda la llave del patio")))
        w.mundo.lote(l)
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], P1_, sorted({*CASI} - {"dirigir", "ver_secreto"}), "m")
    con_los_dos = lambda: {x.elemento.id for x in w.ordenes.retirar(w["general"], V, P1_, hechos[0], "m").desaparecen}  # noqa: E731
    for op, ids, datos in (("fusionar", [noa], {"superviviente": nadia, "revela_identidad": True}), ("retractar", [hechos[0]], {})):
        w.mundo.ok(w.mundo.esc.apply_correction(
            Correction(schema_version="1.2.0", correction_id=derive_id("cor", V, op, "sin verlo"), vault_id=V, op=op, target_ids=ids, payload=datos,
                       reason_es="m", author="directora", created_at=T), lectores=w.lectura.lectores(w.lectura.publicado(V), w["directora"])))
        w.lectura.publicado(V)
        if op == "fusionar":                                 # quien ve los dos retiraría los dos, y se le dice antes
            assert {*hechos} <= con_los_dos()
    suyos = lambda q: [a for a in w.abrir(q, ambito_id=P1_).avisos() if a.clase == "sin_verlo" and a.aparte]  # noqa: E731
    a, = suyos("general")
    assert [x.elemento.id for x in a.afectados] == [hechos[1]] and "la llave del patio" in a.texto_es and a.ocultacion_es == textos.SIGUE_APARTE
    assert hechos[0] not in a.model_dump_json() and not suyos("directora")


def test_si_se_ofrece_otra_descripcion_que_se_llama_igual_no_se_cambia_sin_verla(w):
    """Con ese nivel no se cierra ninguna más, ni antes ni después: lo único que cambia es cuál se clasifica."""
    o, d = w.ordenes, w["directora"]
    w.accesos.fijar_permisos(w.raiz, V, d, R, ["clasificar"], "m")
    suya = ElementoRef(tipo="descripcion", id=ANA, subclave="general")

    def describe(doc, texto):
        l = Lote(doc, doc=doc)
        l.entidad("Ana", x := l.frase(f"De Ana se cuenta: {texto}"), description_es=texto, description_evidence_ids=[x])
        w.mundo.lote(l)
        return x

    def mira():
        w.lectura.publicado(V)
        return o.que_cambia_descripcion(d, V, R, suya, "general")
    vio = mira()
    assert (vio.texto_es, vio.otras) == ("Vecina de Puerto", [])
    corregir(w.mundo, "cambiar_visibilidad", [describe("soplo", "Aliada del ladrón")], {"nivel": "secreto"}, "solo la cita")
    assert mira() == vio                                                                             # la que no ve no se nota
    describe("horno", "Alfarera de Puerto")
    hoy = mira()
    assert (hoy.texto_es, hoy.otras) == ("Alfarera de Puerto", []) and hoy.huella != vio.huella
    antes = str(w.mundo.almacen.nodos)
    assert error(lambda: o.clasificar(d, V, R, suya, "general", "m", vista=vio.huella))[0] is VistaCambiada and str(w.mundo.almacen.nodos) == antes
    o.clasificar(d, V, R, suya, "general", "m", vista=hoy.huella)
    assert [r["texto"] for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.DESCRIPCION and r["titular_id"] == ANA and r["nivel_humano"]
            and r["elemento_clave"].endswith("|general")] == ["Alfarera de Puerto"]


def test_ninguna_orden_de_una_boveda_se_da_sin_decir_desde_donde_ni_desde_una_vista_de_solo_lectura(w):
    """Recorre todas: una nueva tiene que declarar de cuáles es, y las que no son de una bóveda son estas y ninguna más."""
    otras = {ServicioOrdenes: dict.fromkeys(("metricas", "paradas", "levantar_parada", "proveedores", "origenes",
                                               "carpetas_omitidas", "salud"), "sistema"),
             AdministracionAccesos: {"exigir": "interna", "personajes_de": "interna", "quien_juega": "interna",
                                     **dict.fromkeys(("excepcionales", "revocar_excepcional"), "excepcional")},
             Autenticacion: declaradas(Autenticacion)}
    for servicio in (w.ordenes, w.accesos):
        cls = type(servicio)
        todas = declaradas(cls)
        assert {n: c for n, c in todas.items() if c != "boveda"} == otras[cls] and len(todas) > len(otras[cls])
        sin_decirlo = copy.copy(servicio)
        del sin_decirlo._vista                                 # como sale del constructor
        for vista, clase in ((None, SinSeleccion), (Seleccion(ambito_id=P1_, ver_como=ANA), SoloLectura),
                             (Seleccion(personaje_id=ANA), SoloLectura),
                             (Seleccion(ambito_id=P1_, excepcional=True), SoloLectura)):
            o = sin_decirlo if vista is None else sin_decirlo.en(vista)
            for n, c in todas.items():
                if c == "boveda" or (c == "excepcional" and not (vista and vista.excepcional)):
                    assert error(getattr(o, n))[0] is clase, n     # sin argumentos: se niega antes de mirarlos
        assert error(sin_decirlo.en, None)[0] is error(sin_decirlo.en, Seleccion(personaje_id=ANA, ver_como=ANA))[0] is PeticionInvalida
    assert {n for n, c in otras[Autenticacion].items() if c == "sistema"} == {"cuentas", "crear_cuenta", "restablecer_contrasena", "cambiar_cuenta"}
    assert set(otras[Autenticacion].values()) == {"sistema", "cuenta", "interna"}
    with pytest.raises(TypeError):
        todas_declaradas(type("Otras", (), {"nueva": lambda self: None}))


def test_desde_dentro_de_un_acceso_excepcional_solo_se_ven_y_se_cierran_los_propios(w):
    q = w["administradora"]
    propio, ajeno = (w.accesos.abrir_excepcional(x, V, P1_, "m", 600, CLAVE, "x").excepcional_id for x in (q, w.raiz))
    a = w.accesos.en(w.abrir(q, ambito_id=P1_, excepcional=True).seleccion)
    assert {x.excepcional_id for x in w.accesos.excepcionales(q, V, P1_)} == {propio, ajeno}
    assert [x.excepcional_id for x in a.excepcionales(q, V, P1_)] == [propio]
    assert error(a.revocar_excepcional, q, ajeno, "m")[0] is NoEncontrado         # fuera sí podría: administra ese ámbito
    a.revocar_excepcional(q, propio, "ya está")
    assert [x.excepcional_id for x in w.accesos.excepcionales(q, V, P1_)] == [ajeno]
    with pytest.raises(NoEncontrado):
        w.abrir(q, ambito_id=P1_, excepcional=True)
    w.accesos.revocar_excepcional(q, ajeno, "m")


def test_mirando_como_otro_o_con_acceso_excepcional_no_se_da_ninguna_orden(w):
    o, d = w.ordenes, w["directora"]
    w.accesos.abrir_excepcional(w.raiz, V, P1_, "m", 600, CLAVE, "x")
    for quien, q in ((d, w.abrir("directora", ambito_id=P1_, ver_como=ANA)), (w.raiz, w.abrir(w.raiz, ambito_id=P1_, excepcional=True))):
        assert error(lambda: o.en(q.seleccion).clasificar(quien, V, P1_, af("rumor"), "secreto", "m"))[0] is SoloLectura
    # Y el acceso excepcional, por sí solo, no permite ordenar nada.
    assert w.abrir(w.raiz, ambito_id=P1_, excepcional=True)
    for f in (lambda: o.clasificar(w.raiz, V, P1_, af("rumor"), "secreto", "m"), lambda: o.retirar(w.raiz, V, P1_, clm("rumor"), "m")):
        assert error(f)[0] in (NoEncontrado, SinPermiso)
    assert ve(w, "jugador", "rumor", ambito_id=P1_)
    como = w.abrir("directora", ambito_id=P1_, ver_como=ANA)
    assert not como.permisos() and not w.abrir(w.raiz, ambito_id=P1_, excepcional=True).permisos()
    x, = w.accesos.excepcionales(d, V, P1_)
    assert (x.persona_id, x.persona) == (w.raiz, "raíz")


def test_los_permisos_y_el_nivel_de_cada_elemento_son_los_de_quien_mira(w):
    q = lambda quien, a: w.abrir(quien, ambito_id=a)  # noqa: E731
    assert {p.value for p in q("directora", P1_).permisos()} >= set(CASI) and not q("jugador", P1_).permisos()
    assert {p.value for p in q("administradora", R).permisos()} == {"administrar"}
    de = lambda quien, a: {(x.texto_es, x.ambito_id, x.nivel) for x in q(quien, a).nombres_y_descripciones(ANA)}  # noqa: E731
    assert {("Ana", R, "general"), ("Vecina de Puerto", R, "general")} <= de("general", R)
    assert ("Vecina de Puerto", R, None) in de("directora", P1_) and all(n is None for _, _, n in de("jugador", P1_))
    x, = q("directora", P1_).elemento(af("rumor"))
    assert (x.ambito_id, x.nivel) == (P1_, "partida")
    no = error(q("directora", P1_).elemento, af("no existe"))
    assert error(q("directora", P1_).elemento, af("ana-sombra")) == no and no[0] is NoEncontrado
    leida, = q("jugador", P1_).afirmacion(clm("rumor")).evidences
    assert q("jugador", P1_).documentos_de([leida.evidence_id, "no"]) == {leida.evidence_id: q("jugador", P1_).cita(leida.evidence_id).documento.document_id}


def test_una_correccion_que_no_se_ensena_es_como_si_no_existiera(w):
    """Las del mundo de prueba son de la raíz: quien dirige una partida no las ve, tampoco las de citas que sí puede leer."""
    todas = [r["id"] for (t, _, _), r in w.mundo.almacen.nodos.items() if t == M.CORRECCION]
    for quien, amb in (("directora", P1_), ("directora2", P2_)):
        for f in (lambda i: w.ordenes.que_deshace(w[quien], V, amb, i), lambda i: w.ordenes.deshacer(w[quien], V, amb, i, "m", huella="h")):
            no = error(f, derive_id("cor", V, "no existe"))
            assert no[0] is NoEncontrado and len(todas) > 5 and [i for i in todas if error(f, i) != no] == []


def test_deshace_quien_podria_haber_dado_la_orden_y_el_motivo_es_de_quien_dirige(w):
    o, d = w.ordenes, w["directora"]
    o.clasificar(d, V, P1_, af("rumor"), "general", "ya lo sabe todo el mundo")
    x, = del_rumor(w)
    no = error(o.que_deshace, d, V, P1_, derive_id("cor", V, "no existe"))
    w.accesos.fijar_permisos(w.raiz, V, d, P1_, ["clasificar"], "m")
    y, = del_rumor(w)
    assert x.motivo_es and y.motivo_es is None and [c.elemento for c in o.que_deshace(d, V, P1_, x.correction_id).cierra] == [af("rumor")]
    w.accesos.fijar_permisos(w.raiz, V, d, P1_, ["dirigir"], "m")
    assert not del_rumor(w) and error(o.que_deshace, d, V, P1_, x.correction_id) == no and no[0] is NoEncontrado


def test_deshacer_alcanza_a_lo_que_llego_despues(w):
    espera_en_el_cuaderno(w)
    cor, visto = derive_id("cor", V, "cambiar_visibilidad", "el pasaje"), lambda: w.abrir("jugador", ambito_id=P1_).exportar()
    v = w.ordenes.que_deshace(w["directora"], V, P1_, cor)
    assert {textos.cita(x) for x in (RETOCADO, COMPRA)} <= {x.texto_es for x in v.abre} and not v.cierra
    assert not any(x.encode() in visto() for x in (RETOCADO, COMPRA))
    w.ordenes.deshacer(w["directora"], V, P1_, cor, "no hacía falta", huella=v.huella)
    assert all(x.encode() in visto() for x in (RETOCADO, COMPRA)) and not w.abrir("directora", ambito_id=P1_).esperas()


@pytest.mark.parametrize("con_motivo", [False, True])
@pytest.mark.parametrize("que", ["un elemento", "un ámbito", "un nivel", "no se sabe"])
def test_quien_no_ve_todo_lo_afectado_no_deshace_ni_sabe_que_falta(w, monkeypatch, que, con_motivo):
    o, d = w.ordenes, w["directora"]
    o.clasificar(d, V, P1_, af("rumor"), "secreto", "m")
    x, = del_rumor(w)
    real, suya = w.mundo.esc.alcance_de_deshacer, clm("rumor")
    otro = {"un elemento": ElementoAfectado(M.AFIRMACION, clm("ana-sombra"), (R,), ("secreto",)),
            "un ámbito": ElementoAfectado(M.AFIRMACION, suya, (P1_, P2_), ("partida",)),
            "un nivel": ElementoAfectado(M.AFIRMACION, suya, (P1_,), ("denegado", "partida")),
            "no se sabe": ElementoAfectado(M.AFIRMACION, suya, (P1_,), ())}[que]
    monkeypatch.setattr(w.mundo.esc, "alcance_de_deshacer", lambda *a, **k: replace(
        real(*a, **k), elementos=[*real(*a, **k).elementos, otro], codigo="APERTURA_EN_OTRO_AMBITO" if con_motivo else None))
    for f in (lambda: o.que_deshace(d, V, P1_, x.correction_id), lambda: o.deshacer(d, V, P1_, x.correction_id, "m", huella="h")):
        assert error(f) == (NoSePuedeDeshacer, NoSePuedeDeshacer.mensaje_es, (NoSePuedeDeshacer.mensaje_es,))
    assert not ve(w, "jugador", "rumor", ambito_id=P1_)


def rechaza(w, monkeypatch, codigo, veces=1):
    """El escritor rechaza con ese código las primeras `veces`, sin aplicar nada. Devuelve las que se mandan."""
    real, mandadas = w.mundo.esc.apply_correction, []

    def f(c, **kw):
        mandadas.append(c)
        if len(mandadas) > veces:
            return real(c, **kw)
        return real(c.model_copy(update={"op": CorrectionOp.deshacer, "undo_of": derive_id("cor", V, "no existe"), "payload": {}}), **kw).model_copy(update={
            "state": PublicationState.rechazado, "rejected": [Rejection(object_id=SOMBRA, code=codigo, message_es="Sombra lo impide")]})
    monkeypatch.setattr(w.mundo.esc, "apply_correction", f)
    return mandadas


@pytest.mark.parametrize("codigo", ["DESHACER_ANTES_LA_POSTERIOR", "APERTURA_EN_OTRO_AMBITO", "CORRECCION_NO_APLICABLE"])
def test_lo_que_impide_deshacer_no_se_dice_a_quien_no_lo_ve(w, monkeypatch, codigo):
    """Ni que hay una orden posterior, ni que algo está ahora en otro ámbito."""
    o, d = w.ordenes, w["directora"]
    o.clasificar(d, V, P1_, af("rumor"), "secreto", "m")
    x, = del_rumor(w)
    huella, alcance = o.que_deshace(d, V, P1_, x.correction_id).huella, w.mundo.esc.alcance_de_deshacer
    rechaza(w, monkeypatch, codigo)
    assert error(lambda: o.deshacer(d, V, P1_, x.correction_id, "m", huella=huella))[0] is NoSePuedeDeshacer
    assert json.loads(w.registro()[-1]["detalle"])["codigos"] == [codigo]
    monkeypatch.setattr(w.mundo.esc, "alcance_de_deshacer", lambda *a, **k: replace(alcance(*a, **k), codigo=codigo, mensaje_es="Sombra lo impide",
                                                                               deshacer_antes=[derive_id("cor", V, "otra")]))
    assert error(o.que_deshace, d, V, P1_, x.correction_id) == (NoSePuedeDeshacer, NoSePuedeDeshacer.mensaje_es, (NoSePuedeDeshacer.mensaje_es,))
    assert not ve(w, "jugador", "rumor", ambito_id=P1_)


def test_se_dice_que_orden_posterior_hay_que_deshacer_antes(w):
    o, d, doc = w.ordenes, w["directora"], derive_id("doc", V, "cuaderno")
    cuaderno(w.mundo, 1)
    ocultar_pasaje(w.mundo)
    corregir(w.mundo, "cambiar_visibilidad", [doc], {"nivel": "secreto"}, "todo")
    primera, segunda = (derive_id("cor", V, "cambiar_visibilidad", m) for m in ("el pasaje", "todo"))
    with pytest.raises(DeshacerAntesOtra) as e:
        o.que_deshace(d, V, P1_, primera)
    assert e.value.antes == [segunda]
    for i in (segunda, primera):
        o.deshacer(d, V, P1_, i, "m", huella=o.que_deshace(d, V, P1_, i).huella)
    assert SECRETO.encode() in w.abrir("jugador", ambito_id=P1_).exportar()


def test_que_algo_esta_en_otro_ambito_se_dice_solo_a_quien_lo_ve_alli(w):
    o, g, doc = w.ordenes, w["general"], derive_id("doc", V, "vuelo")
    l = Lote("vuelo", ambito=P2, nivel="partida", doc="vuelo")
    a = l.frase("Telmo vuela de noche")
    l.afirma(l.entidad("Telmo", a), "vuela", "de noche", a, clave="vuelo")
    w.mundo.lote(l)
    for n in ("secreto", "partida"):
        o.clasificar(g, V, P2_, af("vuelo"), n, n)
    abre = w.abrir("general", ambito_id=P2_).historial(af("vuelo"))[-1].correction_id
    mover = lambda **k: o.reclasificar_documento(g, V, P2_, doc, P1_, "era de otra partida", **k)  # noqa: E731
    mover(huella_simulada=mover().huella)
    assert error(o.que_deshace, g, V, P2_, abre)[0] is AbiertoEnOtroAmbito
    assert error(o.que_deshace, w["directora2"], V, P2_, abre)[0] is NoSePuedeDeshacer


def test_lo_que_llega_justo_al_deshacer_no_se_abre_sin_haberlo_visto(w, monkeypatch):
    espera_en_el_cuaderno(w)
    cor, otro = derive_id("cor", V, "cambiar_visibilidad", "el pasaje"), "Nora vende flores junto al molino"
    huella = w.ordenes.que_deshace(w["directora"], V, P1_, cor).huella
    mandadas = entremedias(w, monkeypatch, lambda n: cuaderno(w.mundo, 3, COMPRA, otro))
    assert error(lambda: w.ordenes.deshacer(w["directora"], V, P1_, cor, "m", huella=huella))[0] is VistaCambiada and len(mandadas) == 1
    visto = w.abrir("jugador", ambito_id=P1_).exportar()
    assert not any(x.encode() in visto for x in (RETOCADO, COMPRA, otro))


@pytest.mark.parametrize("veces", [1, 20])
def test_si_al_deshacer_ha_cambiado_algo_que_no_se_ve_no_se_dice(w, monkeypatch, veces):
    o, d = w.ordenes, w["directora"]
    o.clasificar(d, V, P1_, af("rumor"), "secreto", "m")
    x, = del_rumor(w)
    huella = o.que_deshace(d, V, P1_, x.correction_id).huella
    mandadas = rechaza(w, monkeypatch, "VISTA_CAMBIADA", veces)
    deshacer = lambda: o.deshacer(d, V, P1_, x.correction_id, "m", huella=huella)  # noqa: E731
    if veces == 1:
        deshacer()
    else:
        assert error(deshacer)[0] is NoDisponible
    assert len(mandadas) == (2 if veces == 1 else 4) and all(type(c.payload["vista"]["revision"]) is int for c in mandadas)
    assert ve(w, "jugador", "rumor", ambito_id=P1_) is (veces == 1)


def test_contar_los_avisos_sin_nadie_no_proyecta_la_boveda_ni_toca_la_cache(w, monkeypatch):
    cuaderno(w.mundo, 1)
    ocultar_pasaje(w.mundo, "denegado")
    cuaderno(w.mundo, 2, COMPRA)
    w.abrir("directora", ambito_id=P1_)
    cache = w.lectura._proyecciones
    guardadas = set(cache._hechas), set(cache._con_algo)

    def no(*a, **k):
        raise AssertionError("proyecta la bóveda")
    monkeypatch.setattr(Proyeccion, "calcular", no)
    monkeypatch.setattr(cache, "de", no)
    assert P1_ in {x.ambito_id for x in w.accesos.avisos_sin_nadie(w["administradora"], V, R)}
    assert (set(cache._hechas), set(cache._con_algo)) == guardadas


def test_cerrar_un_documento_ensena_antes_todo_lo_que_se_cierra(w):
    o, g = w.ordenes, w["general"]
    l = Lote("posada", doc="posada")
    mapa, vive = l.frase("Ana esconde un mapa en la posada"), l.frase("Ana vive en Puerto, según la posadera")
    l.afirma(l.referir(ANA), "esconde", "un mapa", mapa, clave="posada-mapa")
    l.afirma(ANA, "vive_en", l.referir(PUERTO), vive, clave="posada-puerto")               # también lo dice la crónica
    w.mundo.lote(l)
    doc, cita = elemento("documento", l.doc), elemento("evidencia", mapa)
    for n in ("secreto", "general"):                                                     # una persona ya decidió sobre esta cita
        o.clasificar(g, V, R, cita, n, "m")
    revela(w, g, P1_, [af("posada-mapa")], A_ANA, sesion_id(V, P1_, 2), "se lo contaron")
    antes = w.lectura.publicado(V).revision
    r = o.que_cierra(g, V, R, l.doc, "secreto")
    assert {x.texto_es for x in r.cerradas} == {"«Ana esconde un mapa en la posada»", "«Ana vive en Puerto, según la posadera»", "Ana — esconde — un mapa"}
    assert [x.elemento for x in r.sustituidas] == [cita] and [x.elementos[0].elemento.id for x in r.revelaciones] == [clm("posada-mapa")]
    assert all(t in r.aviso_es for t in (textos.CIERRE_DOCUMENTO, textos.REVELADO_SIGUE, textos.SUSTITUYE_DECISIONES))
    assert w.lectura.publicado(V).revision == antes and not o.que_cierra(g, V, R, l.doc, "general").cerradas
    for vista in (None, "otra"):
        assert error(lambda: o.clasificar(g, V, R, doc, "secreto", "m", vista=vista))[0] is CierreSinVer
    assert ve(w, "jugador", "posada-mapa", ambito_id=P1_)
    hecho = o.clasificar(g, V, R, doc, "secreto", "m", vista=r.huella)
    assert hecho.cerradas == r.cerradas and hecho.sustituidas == r.sustituidas and textos.REVELADO_SIGUE in hecho.aviso_es
    assert not ve(w, "jugador", "posada-mapa", ambito_id=P1_) and ve(w, "jugador", "ana-puerto", ambito_id=P1_)
    assert ve(w, "jugador", "posada-mapa", personaje_id=ANA)                             # lo revelado sigue concedido
    assert b"posadera" not in w.abrir("jugador", ambito_id=P1_).exportar()


def test_lo_que_cierra_un_documento_no_cuenta_un_registro_que_no_ve(w, monkeypatch):
    """El nombre es público en la raíz y, en P1, alguien lo hizo secreto: quien no ve secretos no se entera de ese otro."""
    l = Lote("rio", doc="rio")
    a = l.frase("Nilo pesca en el río")
    l.afirma(l.entidad("Nilo", a), "pesca_en", "el río", a, clave="rio")
    w.mundo.lote(l)
    l = Lote("taberna", ambito=P1, nivel="partida", doc="taberna")
    a = l.frase("Nilo entra en la taberna")
    nilo = l.entidad("Nilo", a)
    l.afirma(nilo, "entra_en", "la taberna", a, clave="taberna")
    w.mundo.lote(l)
    nombre = elemento("nombre", nilo, "Nilo")
    corregir(w.mundo, "cambiar_visibilidad", [nilo], {"nivel": "secreto", "ambito_id": P1_, "elementos": [nombre.model_dump(mode="json")]}, "en P1")
    que = lambda: w.ordenes.que_cierra(w["directora"], V, P1_, l.doc, "denegado")  # noqa: E731
    todo = que()
    assert ("nombre", "secreto") in {(x.elemento.tipo.value, x.nivel_actual.value) for x in todo.cerradas} and todo.sustituidas
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], P1_, sorted({*CASI} - {"dirigir", "ver_secreto"}), "m")
    r = que()
    assert {x.elemento.tipo.value for x in r.cerradas} == {"evidencia", "afirmacion"} and not r.sustituidas
    assert "secreto" not in r.model_dump_json() and w.abrir("directora", ambito_id=P1_).ficha(nilo).preferred_label == "Nilo"
    # El escritor responde con lo que se ve desde cualquiera de sus ámbitos; aquí solo cuenta el de la orden. Con más ojos que los suyos, igual.
    real = w.lectura.lectores
    monkeypatch.setattr(w.lectura, "lectores", lambda b, _: real(b, w["general"]))
    assert que() == r


def test_de_una_entidad_y_su_acontecimiento_solo_se_dice_que_cambia_la_decision_que_habia(w):
    """Tienen el mismo id. Alguien decidió sobre el acontecimiento, y no sobre la entidad."""
    l = Lote("fiesta", ambito=P1, nivel="partida", doc="fiesta")
    cita = l.frase("Hubo una fiesta en el molino")
    ident = l.entidad("la fiesta", cita, is_event=True)
    l.eventos.append({"event_id": ident, "evidence_ids": [cita], "decision": decision()})
    w.mundo.lote(l)
    ocurrio, o, d = elemento("evento", ident), w.ordenes, w["directora"]
    for n in ("secreto", "partida"):
        corregir(w.mundo, "cambiar_visibilidad", [ident], {"nivel": n, "ambito_id": P1_, "elementos": [ocurrio.model_dump(mode="json")]}, n)
    w.lectura.publicado(V)
    v = o.que_cierra(d, V, P1_, l.doc, "secreto")
    assert [x.elemento for x in v.sustituidas] == [ocurrio]
    assert o.clasificar(d, V, P1_, elemento("documento", l.doc), "secreto", "m", vista=v.huella).sustituidas == v.sustituidas


def test_una_confirmacion_perdida_tambien_dice_lo_que_sustituye(w, monkeypatch):
    o, d = w.ordenes, w["directora"]
    trozo, hechos = ids_del(trozo_de(w, "directora", "diario1", "robó el grano"))
    o.clasificar(d, V, P1_, elemento("evidencia", trozo[1]), "secreto", "m")
    o.clasificar(d, V, P1_, elemento("evidencia", trozo[1]), "partida", "m")
    doc = derive_id("doc", V, "diario1")
    vista = o.que_cierra(d, V, P1_, doc, "secreto")
    fallar(w, monkeypatch, 1, despues=True)
    r = o.clasificar(d, V, P1_, elemento("documento", doc), "secreto", "m", vista=vista.huella)
    assert trozo[1] in {x.elemento.id for x in r.sustituidas} and w.registro()[-1]["resultado"] == "hecha"


def test_revelar_revocar_y_volver_a_revelar(w, monkeypatch):
    o, d, s = w.ordenes, w["directora"], sesion_id(V, P1_, 2)
    dar = lambda: revela(w, d, P1_, [af("conoce-nadie")], A_ANA, s, "lo oyó")  # noqa: E731
    ana = lambda: ve(w, "jugador", "conoce-nadie", personaje_id=ANA)  # noqa: E731
    assert not ana()
    for _ in range(2):                                        # tres generaciones: cada una cita la revocación previa
        dar()
        assert ana()
        dar()                                                 # repetirla no hace nada
        r = next(r for r in w.abrir("directora", ambito_id=P1_).revelaciones()
                 if r.estado.value == "vigente" and {e.elemento.id for e in r.elementos} == {clm("conoce-nadie")})
        o.revocar(d, V, P1_, r.revelacion_id, "no lo oyó")
        assert not ana()
    with monkeypatch.context() as x:                          # ha cambiado algo, y quien ordena vería lo mismo
        mandadas = rechaza(w, x, "VISTA_CAMBIADA")
        dar()
    assert len(mandadas) == 2 and ana() and not ve(w, "directora", "conoce-nadie", ver_como=BRUNO)


A_BRUNO = Destinatario(tipo="personaje", id=BRUNO)


def test_un_nombre_se_revela_se_revoca_y_se_vuelve_a_revelar(w):
    o, d, nombre = w.ordenes, w["directora"], dos_nombres(w.mundo)
    da = lambda q="directora": revela(w, w[q], P1_, [nombre], A_BRUNO, sesion_id(V, P1_, 2), "m")  # noqa: E731
    suyas = lambda: [r for r in w.abrir("directora", ambito_id=P1_).revelaciones() if nombre in [e.elemento for e in r.elementos]]  # noqa: E731
    for n in range(1, 4):                                     # la segunda y la tercera citan la revocación anterior
        assert not da().ya_revelado and da().ya_revelado and len(suyas()) == n
        assert error(lambda: da("general"))[0] is RevelacionNoAdmitida                            # también en las siguientes generaciones
        viva, = (r for r in suyas() if r.estado.value == "vigente")
        o.revocar(d, V, P1_, viva.revelacion_id, "m")


def test_repetir_una_revelacion_que_no_abrio_todo_lo_que_ve_no_se_da_por_hecha(w):
    """El nombre consta en P1 y, secreto, en la raíz. La directora reveló el que ve; quien ve los dos no puede creer que ya están."""
    nombre, o, g, s = dos_nombres(w.mundo), w.ordenes, w["general"], sesion_id(V, P1_, 2)
    da = lambda q: revela(w, w[q], P1_, [nombre], A_BRUNO, s, "m")  # noqa: E731
    assert not da("directora").ya_revelado and da("directora").ya_revelado
    for f in (lambda: da("general"), lambda: o.revelar(g, V, P1_, [nombre], A_BRUNO, s, "m", huella="h")):
        clase, texto, _ = error(f)
        assert clase is RevelacionNoAdmitida and "Nilo" not in texto
    assert json.loads(w.registro()[-1]["detalle"])["codigos"] == ["REVELACION_INDEBIDA"]
    assert da("directora").ya_revelado                                             # a ella no se le dice nada
    r, = (r for r in w.abrir("general", ambito_id=P1_).revelaciones() if nombre in [e.elemento for e in r.elementos])
    o.revocar(g, V, P1_, r.revelacion_id, "falta algo")
    assert not da("general").ya_revelado and da("general").ya_revelado


def test_la_revelacion_de_un_nombre_que_no_ve_no_sale_aunque_vea_otro_igual(w):
    nombre = dos_nombres(w.mundo, lambda n: revela(w, w["general"], P1_, [n], A_BRUNO, sesion_id(V, P1_, 2), "m"))
    suyas = lambda q: [r for r in w.abrir(q, ambito_id=P1_).revelaciones() if nombre in [e.elemento for e in r.elementos]]  # noqa: E731
    assert w.abrir("directora", ambito_id=P1_).etiqueta(nombre.id) == "Nilo" and len(suyas("general")) == 1 and not suyas("directora")
    da = lambda: revela(w, w["directora"], P1_, [nombre], A_BRUNO, sesion_id(V, P1_, 2), "m")  # noqa: E731
    assert not da().ya_revelado and da().ya_revelado                                # la suya es otra, y no se le dice que ya había una
    suya, = suyas("directora")
    assert len(suyas("general")) == 2
    w.ordenes.revocar(w["directora"], V, P1_, suya.revelacion_id, "m")
    assert sorted(r.estado.value for r in suyas("general")) == ["revocada", "vigente"]             # la ajena no se toca
    assert not da().ya_revelado and sorted(r.estado.value for r in suyas("directora")) == ["revocada", "vigente"]


def test_no_se_revoca_lo_que_no_se_ve_entero(w):
    revela(w, w["general"], P1_, [af("eva-puerto"), af("ana-sombra")], A_ANA, sesion_id(V, P1_, 2), "se lo cuenta todo")
    r, = (r for r in w.abrir("directora", ambito_id=P1_).revelaciones() if [e.elemento for e in r.elementos] == [af("eva-puerto")])
    clase, texto, _ = error(w.ordenes.revocar, w["directora"], V, P1_, r.revelacion_id, "m")
    assert r.nota_es is None and clase is OrdenNoAplicable and "Sombra" not in texto
    assert json.loads(w.registro()[-1]["detalle"])["codigos"] == ["REVELACION_INDEBIDA"]
    w.ordenes.revocar(w["general"], V, P1_, r.revelacion_id, "m")


# ------------------------------------------------------------- lo que no ve quien ordena
def test_al_escritor_se_le_dice_siempre_que_ve_quien_ordena(w, monkeypatch):
    """Con todos los ámbitos que alcanza su cuenta. Sin ninguno no hay orden: nunca se manda sin decirlo."""
    esc, dichos, o, d, rumor = w.mundo.esc, [], w.ordenes, w["directora"], clm("rumor")

    def apunta(n, real):
        def f(*a, **kw):
            dichos.append((n, kw["lectores"]))
            return real(*a, **kw)
        return f
    todas = ("apply_correction", "alcance_de", "alcance_de_deshacer", "registrar_sesion")
    vio = version_de(w, 1)
    sesion_1 = lambda **kw: o.registrar_sesion(d, V, P1_, 1, "La posada", "m", participantes=[ANA], version=vio, **kw)  # noqa: E731
    with monkeypatch.context() as x:
        for n in todas:
            x.setattr(esc, n, apunta(n, getattr(esc, n)))
        o.clasificar(d, V, P1_, af("rumor"), "secreto", "m")
        c, = del_rumor(w)
        o.deshacer(d, V, P1_, c.correction_id, "m", huella=o.que_deshace(d, V, P1_, c.correction_id).huella)
        o.que_cierra(d, V, P1_, derive_id("doc", V, "diario1"), "secreto")
        o.retirar(d, V, P1_, rumor, "m", huella=o.retirar(d, V, P1_, rumor, "m").huella)
        revela(w, d, P1_, [af("conoce-nadie")], A_ANA, sesion_id(V, P1_, 2), "m")
        sesion_1(huella=sesion_1().huella)
    assert {n for n, _ in dichos} == {*todas}
    for _, suyos in dichos:
        assert sorted(x.ambito_activo_id for x in suyos) == sorted([R, C_, P1_, OBRA.ambito_id])
        assert {(x.usuario_id, x.personaje_activo_id) for x in suyos} == {(usuario_de(V, d), None)}
    monkeypatch.setattr(w.lectura, "lectores", lambda *a: [])
    with pytest.raises(RuntimeError):                                        # es un fallo nuestro, no un rechazo del escritor
        o.clasificar(d, V, P1_, elemento("afirmacion", clm("deseo")), "secreto", "m")
    assert ve(w, "jugador", "deseo", ambito_id=P1_) and w.registro()[-1]["resultado"] == "fallida"
    otra = lambda **kw: o.registrar_sesion(d, V, P1_, 1, "Otra", "m", participantes=[ANA], version=version_de(w, 1), **kw)  # noqa: E731
    with pytest.raises(RuntimeError):
        otra(huella=otra().huella)
    assert w.registro()[-1]["resultado"] == "fallida" and "Otra" not in [s.titulo for s in w.abrir("directora", ambito_id=P1_).sesiones()]


def test_lo_que_una_orden_hace_a_algo_que_no_ve_se_le_dice_a_quien_lo_ve_y_no_a_quien_la_da(w):
    o, d, g = w.ordenes, w["directora"], w["general"]
    l = Lote("posta", ambito=P1, nivel="general", doc="posta")
    a, b = l.frase("Nilo lleva cartas a la posta"), l.frase(f"Nilo espía para {oculto()}", nivel="referencia")
    nilo = l.entidad("Nilo", a)
    l.afirma(nilo, "lleva", "cartas", a, clave="cartas")
    l.afirma(nilo, "espia_para", oculto(), b, clave="espia")
    w.mundo.lote(l)
    pone(w, l.doc, "general", "lo abre otra persona")                              # dentro sigue reservado lo suyo
    w.accesos.fijar_permisos(w.raiz, V, d, P1_, ["clasificar"], "m")
    assert ve(w, "directora", "cartas", ambito_id=P1_) and not ve(w, "directora", "espia", ambito_id=P1_)
    doc, cierre = elemento("documento", l.doc), o.que_cierra(d, V, P1_, l.doc, "partida")
    hecho = o.clasificar(d, V, P1_, doc, "partida", "m", vista=cierre.huella)
    assert w.mundo.almacen.nodos[(M.AFIRMACION, V, clm("espia"))]["nivel"] == "pendiente_clasificacion"
    q = w.abrir("directora", ambito_id=P1_)
    assert not any(ocultos_en(x) for x in (cierre.model_dump_json(), hecho.model_dump_json(), q.exportar().decode())) and not q.avisos()
    assert [x.op for x in q.correcciones() if x.author == "directora"] == ["cambiar_visibilidad"]      # que faltara se lo diría
    suyos = lambda: [x for x in w.abrir("general", ambito_id=P1_).avisos() if x.clase == "sin_verlo"]  # noqa: E731
    a, = suyos()
    assert (a.ambito_id, a.nivel_publicado, a.nivel_fuente, a.ocultacion_es) == (P1_, "referencia", "pendiente_clasificacion", textos.ORDEN_SIN_VERLO)
    assert clm("espia") in {x.elemento.id for x in a.afectados} and any(ocultos_en(x.texto_es) for x in a.afectados)
    assert error(o.resolver_aviso, d, V, P1_, a.aviso_id, None, "m")[0] is NoEncontrado
    assert error(o.resolver_aviso, g, V, P1_, a.aviso_id, "partida", "m")[0] is PeticionInvalida and suyos()
    o.resolver_aviso(g, V, P1_, a.aviso_id, None, "está bien así")
    assert not suyos()


def test_lo_que_solo_apunta_el_escritor_de_algo_que_no_ve_no_le_quita_su_orden_de_la_lista(w):
    """El mismo pasaje, en otra versión, ya estaba cerrado a un nivel que nadie ve: al ocultar este, allí solo cambia de quién lo hereda."""
    o, d, nodos = w.ordenes, w["directora"], lambda: w.mundo.almacen.nodos.items()           # otro diccionario tras cada escritura
    nuevo = "Nora escondió la llave de plata bajo el altar nuevo de la ermita"
    cuaderno(w.mundo, 1)
    ocultar_pasaje(w.mundo, "denegado")
    cuaderno(w.mundo, 2)
    cuaderno(w.mundo, 3, frases=[CANTA, nuevo])
    de = lambda texto: next(r for (e, _, _), r in nodos() if e == M.EVIDENCIA and r["cita"] == texto)  # noqa: E731
    corregir(w.mundo, "cambiar_visibilidad", [de(nuevo)["chunk_id"], de(nuevo)["id"], clm("cuaderno-3-1")], {"nivel": "partida"}, "lo abre")
    o.clasificar(d, V, P1_, elemento("evidencia", de(nuevo)["id"]), "secreto", "m")
    suya, = (r for (e, _, _), r in nodos() if e == M.CORRECCION and r["autor"] == "directora")
    apuntes = [set(props) for _, i, props in json.loads(suya["cambios"])["cambios"] if i == de(RETOCADO)["id"]]
    assert de(RETOCADO)["nivel"] == "denegado" and apuntes and apuntes[0] <= DE_CONTROL                # si no, no se prueba nada
    assert not [r for (e, _, _), r in nodos() if e == M.AVISO and r["clase"] == "sin_verlo"]
    q = w.abrir("directora", ambito_id=P1_)
    assert suya["id"] in [x.correction_id for x in q.correcciones()] and RETOCADO.encode() not in q.exportar()
    o.deshacer(d, V, P1_, suya["id"], "m", huella=o.que_deshace(d, V, P1_, suya["id"]).huella)
    assert (de(nuevo)["nivel"], de(RETOCADO)["nivel"]) == ("partida", "denegado")


def test_confirmar_el_nivel_de_un_nombre_que_no_ve_no_sale_en_su_ficha(w):
    """Uno lo cerró su fuente: al confirmarlo solo cambia que lo ha decidido una persona. El otro, una persona: no cambia nada."""
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], R, ["clasificar"], "m")
    que = lambda q: w.abrir(q).historial(elemento("entidad", ANA))  # noqa: E731
    antes = que("directora")
    for alias, cambian in (("la Heredera", 1), ("la Exiliada", 0)):
        cor = corregir(w.mundo, "cambiar_visibilidad", [ANA], {"nivel": "secreto", "ambito_id": R, "elementos": [
            elemento("alias", ANA, alias).model_dump(mode="json")]}, f"confirma {alias}")
        cambios = json.loads(w.mundo.almacen.nodos[(M.CORRECCION, V, cor)]["cambios"])["cambios"]
        assert len(cambios) == cambian and all(set(props) <= DE_CONTROL for *_, props in cambios)      # si no, no se prueba nada
        assert que("directora") == antes and cor in [x.correction_id for x in que("general")]


def test_confirmar_el_nivel_de_un_nombre_deja_de_constar_al_cerrarlo_despues(w):
    """La segunda vez no cambia nada, y su objetivo es la entidad, que se sigue viendo: que hablaba del alias solo lo dice la propia orden."""
    pide = lambda nivel, motivo: corregir(w.mundo, "cambiar_visibilidad", [ANA], {"nivel": nivel, "ambito_id": R, "elementos": [  # noqa: E731
        elemento("alias", ANA, "la Heredera").model_dump(mode="json")]}, motivo)
    primera, segunda = (pide("secreto", f"la Heredera, {n}") for n in ("una vez", "otra vez"))
    assert not json.loads(w.mundo.almacen.nodos[(M.CORRECCION, V, segunda)]["cambios"])["cambios"]              # si no, no se prueba nada
    w.lectura.publicado(V)
    ids = lambda: {x.correction_id for x in w.abrir("general").auditoria()}  # noqa: E731
    assert {primera, segunda} <= ids()
    pide("denegado", "que no lo lea nadie")
    w.lectura.publicado(V)
    assert not {primera, segunda} & ids()


def test_una_orden_guardada_sin_decir_de_que_hablaba_no_sale(w):
    """Las de antes no lo anotaban: puede ser de algo que quien mira no ve, y no consta."""
    antigua, nueva = (corregir(w.mundo, "cambiar_visibilidad", [ANA], {"nivel": "secreto", "ambito_id": R, "elementos": [
        elemento("alias", ANA, alias).model_dump(mode="json")]}, f"confirma {alias}") for alias in ("la Heredera", "la Exiliada"))
    del w.mundo.almacen.nodos[(M.CORRECCION, V, antigua)]["nombradas"]
    q = w.abrir("general")
    for suyas in (q.correcciones(), q.auditoria()):
        ids = {x.correction_id for x in suyas}
        assert nueva in ids and antigua not in ids


def test_el_motivo_de_lo_que_se_decide_de_un_apodo_personal_no_le_llega_a_quien_dirige(w):
    l = Lote("apodo", ambito=P1, nivel="usuario", sesion=1, doc="apodo")
    l.entidad("Eva", (a := l.frase("A Eva la llamo Pelusa")), alias=[("Pelusa", [a])], clave="Eva")
    w.mundo.lote(l)
    antes = w.abrir("directora", ambito_id=P1_).exportar()
    for n in range(2):
        corregir(w.mundo, "cambiar_visibilidad", [EVA], {"nivel": "usuario", "ambito_id": P1_, "elementos": [
            elemento("alias", EVA, "Pelusa").model_dump(mode="json")]}, f"Pelusa es cosa mía, {n}")
        q = w.abrir("directora", ambito_id=P1_)
        assert not [x for x in (*q.historial(elemento("entidad", EVA)), *q.correcciones(), *q.auditoria()) if "Pelusa" in x.model_dump_json()]
        assert b"Pelusa" not in q.exportar() and b"Pelusa" not in antes
    for n in range(2):                                                       # la del nombre que ve, sí, también cuando no cambia nada
        corregir(w.mundo, "cambiar_visibilidad", [EVA], {"nivel": "partida", "ambito_id": P1_, "elementos": [
            elemento("nombre", EVA, "Eva").model_dump(mode="json")]}, f"Eva se llama así, {n}")
        q = w.abrir("directora", ambito_id=P1_)
        for suyas in (q.historial(elemento("entidad", EVA)), q.correcciones()):
            assert [x.motivo_es for x in suyas][-n - 1:] == [f"Eva se llama así, {i}" for i in range(n + 1)]


@pytest.mark.parametrize("que, veces", [("descripcion", 2), ("identidad", 2), ("hecho", 2)])
def test_el_motivo_de_abrir_lo_que_solo_sale_de_una_nota_personal_no_le_llega_a_quien_dirige(w, que, veces):
    """La pieza dice ya «partida», pero lo único que la sostiene sigue siendo de su dueño. La segunda vez no cambia ningún nivel."""
    suyas = abierta_de_una_nota(w.mundo, que, veces)
    q = w.abrir("directora", ambito_id=P1_)
    assert not {*suyas} & {x.correction_id for x in (*q.auditoria(), *q.correcciones())} and b"Pelusa" not in q.exportar()


def test_lo_que_se_ordeno_de_algo_que_despues_se_cerro_y_se_retiro_deja_de_constar(w):
    """Al darse la orden llegaba a verlo, y ella no dice ningún nivel: que hoy no llegue solo lo dice el que tenía al retirarse."""
    hecho = clm("rumor")
    edita = corregir(w.mundo, "editar", [hecho], {"cambios": {"polarity": "negativa"}}, "se leyó mal")

    def consta():
        w.lectura.publicado(V)
        return w.abrir("directora", ambito_id=P1_)._p.correccion(edita) is not None
    assert consta()
    pone(w, hecho, "denegado", "que no lo lea nadie")
    corregir(w.mundo, "retractar", [hecho], None, "era mentira")
    r = w.mundo.almacen.nodos[(M.AFIRMACION, V, hecho)]
    assert (r["estado"], r["nivel"]) == ("retractada", "denegado") and not consta()


def test_quien_edita_un_hecho_que_tambien_dice_una_fuente_que_no_ve_ni_la_lee_ni_nota_que_esta(w):
    """Una de sus dos citas está «denegado»: ni quien dirige la ve. Su orden le consta, se deshace y no reparte las palabras de esa."""
    o, d, hecho, citas = w.ordenes, w["directora"], clm("ganzúa"), []
    for doc, palabras in (("bodega", "escamotea"), ("posada", "custodia")):
        l = Lote(doc, ambito=P1, nivel="partida", doc=doc)
        citas.append(l.frase(f"Ana {palabras} la ganzúa"))
        l.afirma(l.referir(ANA), "guarda", "la ganzúa", citas[-1], clave="ganzúa", predicate_original=palabras)
        w.mundo.lote(l)
    pone(w, citas[0], "denegado", "que no lo lea nadie")
    w.lectura.publicado(V)

    def lee():
        q = w.abrir("directora", ambito_id=P1_)
        a = q.afirmacion(hecho)
        assert b"escamotea" not in q.exportar() and [e.evidence_id for e in a.evidences] == citas[1:]
        return a.polarity, q._p.contenido(hecho)["predicate_original"], a.corrected, [(x.op, x.motivo_es) for x in q.historial(af("ganzúa"))]
    assert lee() == ("afirmativa", "custodia", False, [])
    edita = lambda **kw: o.editar_afirmacion(d, V, P1_, hecho, {"polarity": "negativa"}, "se leyó mal", **kw)  # noqa: E731
    v = edita()
    edita(huella=v.huella)
    assert "escamotea" not in v.model_dump_json() and lee() == ("negativa", "custodia", True, [("editar", "se leyó mal")])
    suyas = [x.correction_id for x in w.abrir("directora", ambito_id=P1_).historial(af("ganzúa"))]
    o.deshacer(d, V, P1_, suyas[0], "estaba bien", huella=o.que_deshace(d, V, P1_, suyas[0]).huella)
    assert lee() == ("afirmativa", "custodia", False, [("editar", "se leyó mal"), ("deshacer", "estaba bien")])


@pytest.mark.parametrize("cerrado", [True, False], ids=["se cierra", "se retira"])
def test_que_un_hecho_se_corrigio_solo_lo_sabe_quien_lee_lo_corregido_o_ve_la_orden(w, cerrado):
    """Quien dirige lo edita viendo solo una de sus dos fuentes. Después se abre la otra, y el documento de la que vio se cierra o se retira: a
    quien juega le llega el hecho cambiado, con las palabras de la que nadie tocó. Si se cierra, quien dirige tampoco lee ya lo que corrigió, ni
    ve una orden que habla de ello; si se retira, sigue siendo suya."""
    o, d, hecho, citas, docs = w.ordenes, w["directora"], clm("ganzúa"), [], []
    for doc in ("bodega", "posada"):
        l = Lote(doc, ambito=P1, nivel="partida", doc=doc)
        citas.append(l.frase(f"Ana guarda la ganzúa en la {doc}"))
        docs.append(l.doc)
        l.afirma(l.referir(ANA), "guarda", "la ganzúa", citas[-1], clave="ganzúa")
        w.mundo.lote(l)
    pone(w, citas[0], "denegado", "que no lo lea nadie")
    w.lectura.publicado(V)
    edita = lambda **kw: o.editar_afirmacion(d, V, P1_, hecho, {"polarity": "negativa"}, "se leyó mal", **kw)  # noqa: E731
    edita(huella=edita().huella)

    def lee(quien):
        w.lectura.publicado(V)
        a = w.abrir(quien, ambito_id=P1_).afirmacion(hecho)
        return a.polarity, {e.evidence_id for e in a.evidences}, a.corrected
    pone(w, citas[0], "partida", "ya se puede leer")
    assert lee("directora") == lee("jugador") == ("negativa", {*citas}, True)
    if cerrado:
        pone(w, docs[1], "denegado", "que no lo lea nadie tampoco")
        pone(w, citas[1], "partida", "la frase, sí")
    else:
        w.mundo.ok(w.mundo.esc.retirar_fuente(V, docs[1], autor="direccion", motivo="ya no vale"))
    assert (lee("directora"), lee("jugador")) == (("negativa", {citas[0]}, not cerrado), ("negativa", {citas[0]}, False))


def test_a_quien_edita_un_hecho_le_consta_aunque_otra_persona_editara_antes_la_fuente_que_no_ve(w):
    """La que no ve ya estaba editada: lo que cambió en ella sin que lo viera lo anota la propia orden."""
    o, d, hecho, citas = w.ordenes, w["directora"], clm("ganzúa"), []
    for doc in ("bodega", "posada"):
        l = Lote(doc, ambito=P1, nivel="partida", doc=doc)
        citas.append(l.frase(f"Ana guarda la ganzúa en la {doc}"))
        l.afirma(l.referir(ANA), "guarda", "la ganzúa", citas[-1], clave="ganzúa")
        w.mundo.lote(l)
    corregir(w.mundo, "editar", [hecho], {"cambios": {"polarity": "negativa"}}, "la primera vez")
    pone(w, citas[0], "denegado", "que no lo lea nadie")
    w.lectura.publicado(V)
    edita = lambda **kw: o.editar_afirmacion(d, V, P1_, hecho, {"polarity": "afirmativa"}, "se leyó mal", **kw)  # noqa: E731
    edita(huella=edita().huella)
    suya, = [r for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.CORRECCION and r["motivo_es"] == "se leyó mal"]
    assert suya["apoyos_sin_ver"]                                                                            # si no, no se prueba nada
    assert ("editar", "se leyó mal") in [(x.op, x.motivo_es) for x in w.abrir("directora", ambito_id=P1_).historial(af("ganzúa"))]


def test_lo_que_se_confirmo_cuando_estaba_abierto_consta_aunque_despues_se_decida_con_otra_fuente(w, monkeypatch):
    """El motor lo tenía por secreto y alguien lo abrió, con su cita a la vista. Lo que se decide después, ya con otra fuente, abre menos."""
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], R, ["clasificar"], "m")
    motor = {"nivel": "secreto", "origen": "indicada_en_texto", "reason_code": "prueba", "reason_es": "lo dice el texto"}
    legajo, pregon = (Lote(doc, doc=doc) for doc in ("legajo", "pregón"))
    legajo.afirma(legajo.referir(ANA), "guarda", "la ganzúa", legajo.frase("Ana guarda la ganzúa"), clave="ganzúa", restriccion_propuesta=motor)
    w.mundo.lote(legajo)
    hecho = clm("ganzúa")
    pone(w, hecho, "general", "ya se sabe")
    suya = corregir(w.mundo, "cambiar_visibilidad", [hecho], {"nivel": "general"}, "se confirma")
    monkeypatch.setattr(w.mundo.esc, "_reloj", lambda: T + timedelta(minutes=1))
    pregon.afirma(pregon.referir(ANA), "guarda", "la ganzúa", pregon.frase("Todos saben que Ana guarda la ganzúa"), clave="ganzúa")
    w.mundo.lote(pregon)
    abre = lambda: w.mundo.almacen.nodos[(M.AFIRMACION, V, hecho)]["nivel_abierto"]  # noqa: E731
    antes = abre()
    pone(w, hecho, "general", "también lo dice el pregón")
    assert (antes, abre()) == ("secreto", "general")                                                         # si no, no se prueba nada
    w.lectura.publicado(V)
    assert suya in {x.correction_id for x in w.abrir("directora", ambito_id=R).historial(af("ganzúa"))}


def test_confirmar_un_hecho_que_solo_sale_de_una_nota_personal_no_le_consta_a_quien_dirige(w):
    """Ya dice «partida» y la orden no cambia ningún nivel: que no salga depende solo de que no ve ninguna de sus fuentes."""
    _, confirma = abierta_de_una_nota(w.mundo, "hecho")
    r = w.mundo.almacen.nodos[(M.CORRECCION, V, confirma)]
    hecho, = r["objetivos"]
    assert "Pelusa" in r["motivo_es"] and not any(props.get("nivel") for *_, props in json.loads(r["cambios"])["cambios"])      # si no, no se prueba nada
    q = w.abrir("directora", ambito_id=P1_)
    assert error(q.afirmacion, hecho)[0] is NoEncontrado
    assert not q._p.ve_registro(M.AFIRMACION, hecho)         # con esto se decide qué se le dice de cada pieza antes y después de ordenar
    for suyas in (q.correcciones(), q.historial(elemento("afirmacion", hecho)), q.auditoria()):
        assert confirma not in [x.correction_id for x in suyas]
    assert b"Pelusa" not in q.exportar() and confirma.encode() not in q.exportar()


def test_el_motivo_de_abrir_una_nota_no_le_llega_a_quien_dirige_aunque_despues_lo_cuente_otra_fuente(w, monkeypatch):
    suya, = abierta_de_una_nota(w.mundo, "identidad", 1)
    monkeypatch.setattr(w.mundo.esc, "_reloj", lambda: T + timedelta(minutes=1))
    l = Lote("pregón", ambito=P1, nivel="partida", doc="pregón")
    l.opera("equivalencia", [l.referir(EVA), l.referir(BRUNO)], l.frase("Sépase que Eva y Bruno son la misma persona"))
    w.mundo.lote(l)
    q = w.abrir("directora", ambito_id=P1_)
    assert BRUNO in str(q.equivalencias(EVA))                                                              # si no, no se prueba nada
    assert suya not in [x.correction_id for x in (*q.auditoria(), *q.correcciones())] and b"Pelusa" not in q.exportar()


def ordenes_que_ve(q) -> set[str]:
    return {x.correction_id for x in (*q.auditoria(), *q.correcciones())}


@pytest.mark.parametrize("antes", [0, 1])
@pytest.mark.parametrize("que", ["descripcion", "identidad", "hecho"])
def test_por_que_se_abrio_una_nota_no_le_llega_a_quien_dirige_aunque_despues_se_abra_tambien_su_cita(w, que, antes):
    """Lo confirma como suyo, lo abre, lo confirma abierto y al final abre la cita, con el fragmento en que se lee: sin él no se vería.
    Quien dirige ve ya esa misma pieza, y no lo de antes."""
    suyas = abierta_de_una_nota(w.mundo, que, 2, antes)
    etiqueta = {"descripcion": M.DESCRIPCION, "identidad": M.EQUIVALENCIA, "hecho": M.AFIRMACION}[que]
    pieza, = (i for x in w.mundo.almacen.nodos[(M.CORRECCION, V, suyas[0])]["nombradas"] for e, i in [x.split()] if e == etiqueta)
    cita, = (r["id"] for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.EVIDENCIA and "Pelusa" in r["cita"])
    for i in (w.mundo.almacen.nodos[(M.EVIDENCIA, V, cita)]["chunk_id"], cita):
        pone(w, i, "partida", f"ya lo sabe toda la mesa: {i}")
    w.lectura.publicado(V)
    q = w.abrir("directora", ambito_id=P1_)
    assert q._p.ve_registro(etiqueta, pieza) and q._p.ve_registro(M.EVIDENCIA, cita)                       # si no, no se prueba nada
    assert que != "identidad" or pieza in [x.equivalencia_id for x in q.equivalencias(EVA)]
    assert not {*suyas} & ordenes_que_ve(q) and "cosa mía" not in q.exportar().decode()


def test_lo_que_se_decidio_de_alguien_cuando_solo_estaba_en_una_nota_no_le_llega_a_quien_dirige_al_abrirlo(w):
    """La primera orden no cambia su nivel: hoy se ve, y entonces no."""
    l = Lote("diario de Eva", ambito=P1, nivel="usuario", sesion=1, doc="diario de Eva")
    rita = l.entidad("Rita", l.frase("Rita me debe dinero"))
    w.mundo.lote(l)
    nivel = lambda: w.mundo.almacen.nodos[(M.ENTIDAD, V, rita)]["nivel"]  # noqa: E731
    suyas = []
    for n, motivo in (("usuario", "Rita es cosa mía"), ("partida", "Rita ya no es cosa mía")):
        suyas.append(corregir(w.mundo, "cambiar_visibilidad", [rita], {"nivel": n}, motivo))
        assert nivel() == n
    corregir(w.mundo, "cambiar_visibilidad", [rita], {"nivel": "director"}, "Rita, solo para la dirección")
    w.lectura.publicado(V)
    q = w.abrir("directora", ambito_id=P1_)
    # Ve el registro, pero ningún nombre suyo: tampoco la última, aunque se diera cuando la entidad ya estaba abierta.
    assert q._p.ve_registro(M.ENTIDAD, rita) and q.etiqueta(rita) is None and not {*suyas} & ordenes_que_ve(q)
    assert b"Rita" not in q.exportar()


def test_lo_que_se_confirma_mientras_nadie_lo_ve_no_consta_despues_de_abrirlo(w):
    """La cita la ve toda la partida: lo único que lo cerraba era su nivel. La segunda orden no lo cambia, y solo lo dicen las demás."""
    l = Lote("pregón", ambito=P1, nivel="partida", doc="pregón")
    l.afirma(l.referir(EVA), "canta", "al alba", l.frase("Eva canta al alba"), clave="al alba")
    w.mundo.lote(l)
    x, motivos = clm("al alba"), ["que no conste", "que siga sin constar", "ya puede constar", "así se queda"]
    for nivel, motivo in zip(("denegado", "denegado", "partida", "partida"), motivos):
        pone(w, x, nivel, motivo)
        assert w.mundo.almacen.nodos[(M.AFIRMACION, V, x)]["nivel"] == nivel
    w.lectura.publicado(V)
    q = w.abrir("directora", ambito_id=P1_)
    vistos = {y.reason_es for y in q.auditoria()} | {y.motivo_es for y in q.correcciones()}
    assert q._p.ve_registro(M.AFIRMACION, x) and vistos & {*motivos} == {motivos[-1]}


def pasa_a(w, doc, destino):
    mueve = lambda **k: w.mundo.esc.reclasificar_ambito(V, doc, destino, "dirección", "era de la otra partida", **k)  # noqa: E731
    mueve(simular=False, huella_simulada=mueve().huella)
    assert w.lectura.publicado(V).nodo(M.DOCUMENTO, doc)["ambito_id"] == destino


def motivos_que_ve(q) -> set[str]:
    return {x.reason_es for x in q.auditoria()} | {x.motivo_es for x in q.correcciones()}


def carta_de_la_primera(w) -> tuple[str, str, set[str]]:
    """Un documento de la primera partida, con lo que se decidió allí de su cita y de él, que arrastra lo que dice."""
    l = Lote("carta", ambito=P1, nivel="partida", doc="carta")
    e = l.frase("Rosa gobierna Puerto")
    l.afirma(l.entidad("Rosa", e), "gobierna", l.referir(PUERTO), e)
    w.mundo.lote(l)
    decidido = [(e, "director", "la cita, en la primera"), (e, "director", "la cita, otra vez en la primera"),
                (l.doc, "director", "el documento, en la primera")]
    for x, nivel, motivo in decidido:
        pone(w, x, nivel, motivo)
    w.lectura.publicado(V)
    return l.doc, e, {motivo for *_, motivo in decidido}


def quien_dirige_las_dos(w) -> str:
    x, a = w.crear("doble"), w.accesos
    a.fijar_acceso(w.raiz, V, x, True, "prueba")
    for amb in (C_, P1_, P2_):
        a.fijar_pertenencia(w.raiz, V, x, amb, True, "prueba")
    for amb in (P1_, P2_):
        a.fijar_permisos(w.raiz, V, x, amb, CASI, "prueba")
    return x


def test_lo_que_se_decidio_en_una_partida_no_llega_con_su_documento_a_la_otra(w):
    """El documento y sus citas conservan el id al moverse. Lo que se decidió de ellos solo consta a quien dirige también de donde vienen."""
    doc, e, primera = carta_de_la_primera(w)
    doble = quien_dirige_las_dos(w)
    ve = lambda q, amb: motivos_que_ve(w.abrir(q, ambito_id=amb))  # noqa: E731
    assert primera <= ve("directora", P1_) and not primera & ve("directora2", P2_)
    pasa_a(w, doc, P2_)
    q = w.abrir("directora2", ambito_id=P2_)
    assert q._p.ve_registro(M.EVIDENCIA, e) and q._p.ve_registro(M.DOCUMENTO, doc)                          # si no, no se prueba nada
    assert not primera & motivos_que_ve(q) and not any(m in q.exportar().decode() for m in primera)
    assert not q.historial(elemento("documento", doc)) and not q.historial(elemento("evidencia", e))
    for quien in ("general", doble):
        q = w.abrir(quien, ambito_id=P2_)
        assert primera <= motivos_que_ve(q) and all(m in q.exportar().decode() for m in primera)
        assert "la cita, en la primera" in {x.motivo_es for x in q.historial(elemento("evidencia", e))}
    # Vuelve: de cada orden cuenta dónde estaba al darla, no por dónde ha pasado después.
    pone(w, e, "director", segunda := "la cita, en la segunda")
    w.lectura.publicado(V)
    assert segunda in ve("directora2", P2_) and not primera & ve("directora2", P2_)
    pasa_a(w, doc, P1_)
    assert primera <= ve("directora", P1_) and segunda not in ve("directora", P1_)
    assert {*primera, segunda} <= ve("general", P1_) and {*primera, segunda} <= ve(doble, P1_)
    # Y a la bóveda, donde «partida» no lo ve nadie: el nivel que tuvo se juzga donde lo tuvo.
    pasa_a(w, doc, R)
    assert {*primera, segunda} <= ve("general", R) and not {*primera, segunda} & ve("directora", P1_)


def test_mover_una_nota_personal_no_descubre_lo_que_se_decidio_de_lo_que_decia(w):
    """Lo que se publicó con ella queda anulado en el ámbito antiguo, abierto y sin citas que digan que era de una nota."""
    l = Lote("diario de Eva", ambito=P1, nivel="usuario", sesion=1, doc="diario de Eva")
    e = l.frase("Rita me debe dinero")
    rita = l.entidad("Rita", e, description_es="Una morosa", description_evidence_ids=[e])
    w.mundo.lote(l)
    suya, = (ref_de(r) for (x, _, _), r in w.mundo.almacen.nodos.items() if x == M.DESCRIPCION and r["titular_id"] == rita)
    datos = {"nivel": "partida", "ambito_id": P1_, "elementos": [suya.model_dump(mode="json")]}
    motivos = {f"Rita es una morosa, {n}" for n in range(4)}
    for n, motivo in enumerate(sorted(motivos)):
        corregir(w.mundo, "cambiar_visibilidad", [rita], datos if n % 2 else {"nivel": "partida"}, motivo)
    w.lectura.publicado(V)
    ve = lambda: motivos & motivos_que_ve(w.abrir("directora", ambito_id=P1_))  # noqa: E731
    assert not ve()
    pasa_a(w, l.doc, P2_)
    anulada = w.mundo.almacen.nodos[(M.ENTIDAD, V, rita)]
    assert (anulada["estado"], anulada["nivel"]) == ("anulada", "partida") and not anulada["evidencias"]    # si no, no se prueba nada
    assert not ve() and b"Rita" not in w.abrir("directora", ambito_id=P1_).exportar()


def test_a_quien_ordena_sobre_una_entidad_que_nacio_en_una_nota_le_consta_y_puede_deshacerlo(w):
    """La nombra también un documento que ve toda la partida. La que separa de ella copia de qué nivel salió y no lleva ninguna cita."""
    nota, censo = Lote("diario de Eva", ambito=P1, nivel="usuario", sesion=1, doc="diario de Eva"), Lote("censo", ambito=P1, nivel="partida", doc="censo")
    rita = nota.entidad("Rita", nota.frase("Rita me debe dinero"))
    w.mundo.lote(nota)
    pone(w, rita, "partida", "ya la conoce la mesa")
    censo.entidad("Rita", censo.frase("Rita vive en el molino"))
    w.mundo.lote(censo)
    pone(w, rita, "director", "Rita, para la dirección")
    datos = {"tipo": {"code": "persona", "label_es": "persona"}, "nombre": "Rita la Moza", "afirmaciones": [], "nombres": []}
    moza = derive_id("ent", V, "separada", corregir(w.mundo, "separar", [rita], datos, "son dos"))
    assert w.mundo.almacen.nodos[(M.ENTIDAD, V, moza)]["niveles_origen"] == ["usuario"]                      # si no, no se prueba nada
    suya = corregir(w.mundo, "cambiar_visibilidad", [moza], {"nivel": "partida"}, "la Moza, para la mesa")
    w.lectura.publicado(V)
    motivos = motivos_que_ve(w.abrir("directora", ambito_id=P1_))
    assert {"Rita, para la dirección", "la Moza, para la mesa"} <= motivos
    assert w.ordenes.que_deshace(w["directora"], V, P1_, suya)


def test_mover_una_nota_no_descubre_lo_que_se_decidio_antes_de_que_lo_dijera_otra_fuente(w, monkeypatch):
    """Queda publicada por una cita que llegó después de la orden: la de entonces era la de la nota."""
    nota, censo = Lote("diario de Eva", ambito=P1, nivel="usuario", sesion=1, doc="diario de Eva"), Lote("censo", ambito=P1, nivel="partida", doc="censo")
    rita = nota.entidad("Rita", nota.frase("Rita me debe dinero"))
    w.mundo.lote(nota)
    for n in range(2):
        pone(w, rita, "partida", f"Rita ya no es cosa mía, {n}")
    monkeypatch.setattr(w.mundo.esc, "_reloj", lambda: T + timedelta(minutes=1))
    c = censo.frase("Rita vive en el molino")
    censo.entidad("Rita", c)
    w.mundo.lote(censo)
    pone(w, rita, "partida", "Rita, como estaba")
    pasa_a(w, nota.doc, P2_)
    queda = w.mundo.almacen.nodos[(M.ENTIDAD, V, rita)]
    assert (queda["estado"], queda["evidencias"]) == ("vigente", [c])                                       # si no, no se prueba nada
    motivos = motivos_que_ve(w.abrir("directora", ambito_id=P1_))
    assert "Rita, como estaba" in motivos and not any("cosa mía" in (m or "") for m in motivos)


def test_lo_que_se_decidio_de_un_evento_en_la_campana_no_llega_a_la_partida_con_el(w):
    """La campaña sigue nombrando el torneo, así que el evento nace en la partida con el mismo id."""
    anales, bando = (Lote(d, ambito=CAMPANA, nivel="campana", doc=d) for d in ("anales", "bando"))
    torneo = anales.entidad("el torneo", anales.frase("Se anuncia el torneo"), is_event=True)
    w.mundo.lote(anales)
    e = bando.frase("El torneo se celebra en el puerto")
    bando.eventos.append({"event_id": bando.entidad("el torneo", e, is_event=True), "evidence_ids": [e], "decision": decision()})
    w.mundo.lote(bando)
    motivo, suyo = "el torneo es una trampa", elemento("evento", torneo)
    corregir(w.mundo, "cambiar_visibilidad", [torneo], {"nivel": "campana", "ambito_id": C_, "elementos": [suyo.model_dump(mode="json")]}, motivo)
    w.lectura.publicado(V)
    assert motivo in motivos_que_ve(w.abrir("general", ambito_id=C_))
    pasa_a(w, bando.doc, P1_)
    q = w.abrir("directora", ambito_id=P1_)
    assert w.mundo.almacen.nodos[(M.EVENTO, V, torneo)]["ambito_id"] == P1_ and q._p.ve_registro(M.EVENTO, torneo)      # si no, no se prueba nada
    assert motivo not in motivos_que_ve(q) and not q.historial(suyo) and motivo not in q.exportar().decode()
    assert motivo in motivos_que_ve(w.abrir("general", ambito_id=P1_))


def test_lo_que_se_decidio_de_alguien_en_la_campana_no_llega_a_la_partida_que_vuelve_a_nombrarlo(w, monkeypatch):
    """Se fue con su documento a la otra partida, y después lo nombra uno de esta: nace en ella con el mismo id."""
    anales = Lote("anales", ambito=CAMPANA, nivel="campana", doc="anales")
    rita = anales.entidad("Rita", anales.frase("Rita gobierna el molino"))
    w.mundo.lote(anales)
    pone(w, rita, "campana", "Rita es la traidora")
    pasa_a(w, anales.doc, P2_)
    monkeypatch.setattr(w.mundo.esc, "_reloj", lambda: T + timedelta(minutes=1))
    censo = Lote("censo", ambito=P1, nivel="partida", doc="censo")
    censo.entidad("Rita", censo.frase("Rita vive en el molino"))
    w.mundo.lote(censo)
    w.lectura.publicado(V)
    q = w.abrir("directora", ambito_id=P1_)
    assert w.mundo.almacen.nodos[(M.ENTIDAD, V, rita)]["ambito_id"] == P1_ and q.etiqueta(rita) == "Rita"      # si no, no se prueba nada
    assert "Rita es la traidora" not in motivos_que_ve(q) and "Rita es la traidora" in motivos_que_ve(w.abrir("general", ambito_id=P1_))


def test_ver_como_quien_dirige_dos_partidas_no_dice_lo_que_se_decidio_en_la_que_no_dirige_quien_mira(w):
    doc, e, primera = carta_de_la_primera(w)
    doble = quien_dirige_las_dos(w)
    pasa_a(w, doc, P2_)
    como = lambda q: w.abrir(q, ambito_id=P2_, ver_como=doble)  # noqa: E731
    assert primera <= motivos_que_ve(como("general")) and como("directora2")._p.ve_registro(M.EVIDENCIA, e)      # si no, no se prueba nada
    assert not primera & motivos_que_ve(como("directora2"))


def test_lo_decidido_sobre_algo_de_lo_que_ya_no_ve_ninguna_cita_deja_de_constar_en_la_auditoria(w):
    l = Lote("carta", ambito=P1, nivel="partida", doc="carta")
    e = l.frase("Eva no es otra que Bruno")
    l.opera("equivalencia", [l.referir(EVA), l.referir(BRUNO)], e)
    w.mundo.lote(l)
    idn, = (r["id"] for (x, _, _), r in w.mundo.almacen.nodos.items() if x == M.EQUIVALENCIA and {*r["entidades"]} == {EVA, BRUNO})
    pone(w, idn, "secreto", "cierro la identidad")
    w.lectura.publicado(V)
    consta = lambda: "cierro la identidad" in {x.reason_es for x in w.abrir("directora", ambito_id=P1_).auditoria()}  # noqa: E731
    assert consta()
    pone(w, e, "denegado", "que no la lea nadie")
    w.lectura.publicado(V)
    assert w.mundo.almacen.nodos[(M.EQUIVALENCIA, V, idn)]["nivel"] == "secreto" and not consta()


def test_dar_de_baja_un_documento_no_quita_de_la_auditoria_lo_que_se_decidio_de_lo_que_sostenia(w):
    """Ya no se ven la identidad ni la descripción; las órdenes, sí. Lo que salía de una nota personal sigue sin constar."""
    l = Lote("carta", ambito=P1, nivel="partida", doc="carta")
    e = l.frase("Eva teje de noche, y es la Dama")
    dama_ = l.entidad("la Dama", e, description_es="Teje de noche", description_evidence_ids=[e])
    l.opera("equivalencia", [l.referir(EVA), dama_], e)
    w.mundo.lote(l)
    idn, = (r["id"] for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.EQUIVALENCIA and dama_ in r["entidades"])
    pone(w, l.doc, "director", "cierro la carta")
    pone(w, idn, "secreto", "cierro la identidad")
    suya, = (ref_de(r) for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.DESCRIPCION and r["titular_id"] == dama_)
    corregir(w.mundo, "cambiar_visibilidad", [dama_], {"nivel": "secreto", "ambito_id": P1_, "elementos": [suya.model_dump(mode="json")]},
             "cierro la descripción")
    nota = abierta_de_una_nota(w.mundo, "identidad")
    w.lectura.publicado(V)
    motivos = {"cierro la carta", "cierro la identidad", "cierro la descripción"}
    q = w.abrir("directora", ambito_id=P1_)
    assert motivos <= {x.reason_es for x in q.auditoria()} and q._p.ve_registro(M.EQUIVALENCIA, idn)
    for doc in (l.doc, derive_id("doc", V, "apunte")):
        w.mundo.ok(w.mundo.esc.retirar_fuente(V, doc, autor="direccion", motivo="ya no vale"))
    w.lectura.publicado(V)
    q = w.abrir("directora", ambito_id=P1_)
    assert not q._p.ve_registro(M.EQUIVALENCIA, idn)                                                        # si no, no se prueba nada
    assert motivos <= {x.reason_es for x in q.auditoria()} and not {*nota} & ordenes_que_ve(q)


def test_lo_que_no_ve_de_una_entidad_no_impide_retirarla_ni_se_le_dice(w):
    o, d = w.ordenes, w["directora"]
    n = Lote("nota", ambito=P1, nivel="usuario", sesion=1, doc="nota")
    n.afirma(n.referir(EVA), "teme", "a los gatos", n.frase("Eva teme a los gatos"), clave="nota")
    w.mundo.lote(n)
    pone(w, clm("deseo"), "denegado", "que no lo lea nadie")
    v = o.retirar(d, V, P1_, EVA, "m")
    assert af("eva-puerto") in [x.elemento for x in v.arrastra] and not any(clm(x) in v.model_dump_json() for x in ("deseo", "nota"))
    sin_nadie = lambda: w.accesos.avisos_sin_nadie(w["administradora"], V, R)  # noqa: E731
    antes = sin_nadie()
    o.retirar(d, V, P1_, EVA, "m", huella=v.huella)
    avisos = [r for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.AVISO and r["clase"] == "sin_verlo"]
    assert w.abrir("directora", ambito_id=P1_).etiqueta(EVA) is None and avisos and sin_nadie() == antes


def test_lo_que_se_decide_de_otro_registro_con_el_mismo_nombre_no_cuenta(w):
    """Quien dirige llama a Eva como ya la llamaba la nota de otra persona: son dos registros, y del otro no sabe nada. Que cambie, tampoco."""
    o, d, nombre = w.ordenes, w["directora"], elemento("nombre", EVA, "la Roja")
    l = Lote("mote", ambito=P1, nivel="usuario", sesion=1, doc="mote")          # nace así: cerrar hasta «usuario» algo de la partida lo deja por clasificar
    l.entidad("la Roja", l.frase("A Eva la llaman la Roja"), clave="Eva")
    w.mundo.lote(l)
    o.editar_entidad(d, V, P1_, EVA, "m", nombre="la Roja", huella=o.editar_entidad(d, V, P1_, EVA, "m", nombre="la Roja").huella)
    niveles = lambda: sorted(r["nivel"] for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.NOMBRE and r["texto"] == "la Roja")  # noqa: E731
    assert niveles() == ["partida", "usuario"]
    mira = lambda: o._autorizar(d, V, P1_, Permiso.clasificar)  # noqa: E731
    cx = mira()
    antes = o._mirar(cx, nombre)
    o.clasificar(d, V, P1_, nombre, "secreto", "m")
    assert niveles() == ["secreto", "usuario"]
    cx.tras = [w.abrir("directora", ambito_id=P1_).historial(nombre)[-1].correction_id]
    pone(w, l.doc, "denegado", "que no lo lea nadie")
    assert niveles() == ["denegado", "secreto"]                                                      # el otro, y solo ese, ha cambiado
    ahora = mira()
    assert o._ve_lo_mismo(cx, ahora, antes, o._mirar(ahora, nombre))
    corregir(w.mundo, "cambiar_visibilidad", [EVA], {"nivel": "director", "ambito_id": P1_, "elementos": [nombre.model_dump(mode="json")]}, "otra")
    ahora = mira()
    assert not o._ve_lo_mismo(cx, ahora, antes, o._mirar(ahora, nombre))


def test_si_cambia_a_quien_llega_no_se_revela_nada(w, monkeypatch):
    o, d, s, esc = w.ordenes, w["directora"], sesion_id(V, P1_, 2), w.mundo.esc
    g = w.abrir("directora", ambito_id=P1_).grupos()[0].grupo_id
    que = dict(elementos=[af("conoce-nadie")], destinatario=Destinatario(tipo="grupo", id=g), session_id=s)
    mira = lambda: o.que_revela(d, V, P1_, **que)  # noqa: E731
    da = lambda huella: o.revelar(d, V, P1_, **que, motivo="m", huella=huella)  # noqa: E731
    entra = lambda quien, desde, hasta: w.mundo.ok(esc.registrar_membresia(membresia(grupo(P1), quien, desde, hasta)))  # noqa: E731
    ana = lambda: ve(w, "jugador", "conoce-nadie", personaje_id=ANA)  # noqa: E731
    v = mira()
    assert [(x.nombre, x.personas) for x in v.llega] == [("Ana", ["jugador"]), ("Bruno", [])] and v.elementos[0].elemento == af("conoce-nadie")
    assert v.sesion.session_id == s and v.aviso_es == textos.AL_REVELAR and not ana()
    assert error(lambda: da(None))[0] is error(lambda: da("otra"))[0] is VistaCambiada
    w.accesos.vincular(d, V, w["jugador"], BRUNO, P1_, True, "m")                              # lo juega otra persona
    assert error(lambda: da(v.huella))[0] is VistaCambiada
    v, habia = mira(), str(w.abrir("directora", ambito_id=P1_).revelaciones())
    with monkeypatch.context() as x:
        mandadas = entremedias(w, x, lambda n: entra(EVA, 1, 9))                               # Eva entra justo antes de que llegue
        assert error(lambda: da(v.huella))[0] is VistaCambiada
    assert len(mandadas) == 1 and str(w.abrir("directora", ambito_id=P1_).revelaciones()) == habia and not ana()
    v = mira()
    assert [x.nombre for x in v.llega] == ["Ana", "Bruno", "Eva"]
    with monkeypatch.context() as x:
        mandadas = entremedias(w, x, lambda n: entra(SOMBRA, 0, 5))                            # Sombra ya era del grupo y no la ve: no se entera
        assert da(v.huella) == v
    assert len(mandadas) == 1 and ana() and mira().ya_revelado and da(mira().huella).ya_revelado


def test_aceptar_una_propuesta_exige_haber_visto_a_quien_llega(w):
    l = Lote("dos", ambito=P1, nivel="partida", sesion=2, doc="dos")
    e, dicho = l.frase("Bruno esconde el mapa roto", nivel="secreto"), l.frase("Todos lo oyen")
    l.afirma(l.referir(BRUNO), "esconde", "el mapa roto", e, clave="roto")
    l.propone([af("roto").model_dump(mode="json")], {"tipo": "participantes_sesion", "resolution": "resuelta"}, dicho)
    w.mundo.lote(l)
    o, d = w.ordenes, w["directora"]
    x, = w.abrir("directora", ambito_id=P1_).propuestas()
    assert (x.sesion_orden, x.sesion_titulo) == (2, "Sesión 2")
    v = o.que_revela_propuesta(d, V, P1_, x.propuesta_id)
    assert [y.nombre for y in v.llega] == ["Ana"] and [y.elemento for y in v.elementos] == [af("roto")]
    assert error(lambda: o.resolver_propuesta(d, V, P1_, x.propuesta_id, True, "m"))[0] is VistaCambiada
    assert not ve(w, "jugador", "roto", personaje_id=ANA)
    o.resolver_propuesta(d, V, P1_, x.propuesta_id, True, "m", huella=v.huella)
    assert ve(w, "jugador", "roto", personaje_id=ANA) and not w.abrir("directora", ambito_id=P1_).propuestas()


def test_resolver_una_propuesta(w):
    """La regla automática no aplica una propuesta sin destinatario identificado: decide la dirección."""
    prop = derive_id("rvp", V, "prueba")
    base = next(r for (t, _, _), r in w.mundo.almacen.nodos.items() if t == M.REVELACION)
    w.mundo.almacen.nodos[(M.PROPUESTA, V, prop)] = dict(
        id=prop, vault_id=V, ambito_id=P1_, estado="pendiente", elementos=[af("conoce-nadie").model_dump_json()], evidencias=[],
        destinatario_tipo="personaje", destinatario_id=ANA, destinatario_resuelto=True, session_id=None, session_order=None,
        motivo_no_aplicada=None, registrado_en=base["registrado_en"])
    w.mundo.almacen.nodos[(M.BOVEDA, V, V)]["revision"] += 1
    assert [p.propuesta_id for p in w.abrir("directora", ambito_id=P1_).propuestas()] == [prop]
    w.ordenes.resolver_propuesta(w["directora"], V, P1_, prop, False, "no procede")
    assert not w.abrir("directora", ambito_id=P1_).propuestas() and not ve(w, "jugador", "conoce-nadie", personaje_id=ANA)


def test_un_rechazo_del_escritor_no_cuenta_por_que(w, monkeypatch):
    from s9k_contrato.publicacion import PublicationState, Rejection
    real = w.mundo.esc.apply_correction

    def rechaza(c, **kw):
        r = real(c.model_copy(update={"target_ids": [clm("no existe")]}), **kw)
        return r.model_copy(update={"state": PublicationState.rechazado, "rejected": [
            Rejection(object_id=SOMBRA, code="CORRECCION_NO_APLICABLE", message_es="Sombra lo impide")]})
    monkeypatch.setattr(w.mundo.esc, "apply_correction", rechaza)
    clase, texto, args = error(w.ordenes.clasificar, w["directora"], V, P1_, af("rumor"), "secreto", "m")
    assert clase is OrdenNoAplicable and "Sombra" not in texto + str(args) and SOMBRA not in texto + str(args)
    ultimo = w.registro()[-1]
    detalle = json.loads(ultimo["detalle"])
    assert ultimo["resultado"] == "rechazada" and set(detalle) == {"codigos", "orden"} and detalle["codigos"] == ["CORRECCION_NO_APLICABLE"]
    assert detalle["orden"] == json.loads(w.registro()[-2]["detalle"])["orden"]
    assert "Sombra" not in str(w.registro()[-2:]) and SOMBRA not in str(w.registro()[-2:])


def test_una_clasificacion_que_cambia_entretanto_se_explica(w, monkeypatch):
    from s9k_contrato.publicacion import PublicationState, Rejection
    real = w.mundo.esc.apply_correction

    def rechaza(c, **kw):
        r = real(c.model_copy(update={"target_ids": [clm("no existe")]}), **kw)
        return r.model_copy(update={"state": PublicationState.rechazado, "rejected": [
            Rejection(object_id=SOMBRA, code="CLASIFICACION_CAMBIADA", message_es="Sombra ha cambiado")]})
    monkeypatch.setattr(w.mundo.esc, "apply_correction", rechaza)
    clase, texto, args = error(w.ordenes.clasificar, w["directora"], V, P1_, af("rumor"), "secreto", "m")
    assert clase is ClasificacionCambiada and "Sombra" not in texto + str(args)


def test_sin_registro_no_hay_orden(w, monkeypatch):
    real = w.base.anotar

    def falla(c, *a, **k):
        if k.get("resultado") == "solicitada":
            raise OSError("sin sitio")
        return real(c, *a, **k)
    monkeypatch.setattr(w.base, "anotar", falla)
    with pytest.raises(OSError):
        w.ordenes.clasificar(w["directora"], V, P1_, af("rumor"), "secreto", "m")
    assert ve(w, "jugador", "rumor", ambito_id=P1_)


# ------------------------------------------------------------- cola y desaparecidos
def encolar(w, ruta, doc=None, estado=None, decision=False, contenido="0"):
    j = w.cola.encolar(V, V, ruta, "sha256:" + contenido * 64)
    if estado:
        with w.cola._con() as c:
            c.execute("UPDATE trabajos SET estado=?, etapa=?, requiere_decision=?, document_id=?, chunking_version='1', fragmentos_total=3,"
                      " iniciado=creado, terminado=creado WHERE job_id=?", (estado.value, Stage.terminado.value, int(decision), doc, j))
    return j


def ruta_de(w, nombre):
    return next(r["ruta"] for (t, _, _), r in w.mundo.almacen.nodos.items() if t == M.DOCUMENTO and nombre in r["ruta"])


def test_la_cola_solo_la_ve_quien_veria_lo_que_aun_no_esta_clasificado(w):
    de_p1, de_p2 = ruta_de(w, "diario1"), ruta_de(w, "diario2")
    for r in (de_p1, de_p2, "secretos/el heredero.md"):
        encolar(w, r)
    vistas = lambda q, a: {t.ruta for t in w.ordenes.trabajos(w[q], V, a)}  # noqa: E731
    assert vistas("general", P1_) == {de_p1, "secretos/el heredero.md"}
    assert vistas("directora", P1_) == {de_p1} and vistas("directora2", P2_) == {de_p2}
    assert vistas("jugador", P1_) == vistas("administradora", R) == set()


def test_el_documento_publicado_se_ve_sin_decir_que_tiene_algo_mas(w):
    """La crónica tiene un fragmento secreto: quien no lo ve cuenta solo los suyos."""
    n = lambda q, **s: next(d.fragmentos for d in w.abrir(q, **s).documentos().elementos if "cronica" in d.ruta)  # noqa: E731
    assert (n("jugador", ambito_id=P1_), n("general", ambito_id=P1_)) == (3, 4)
    assert not [d for d in w.abrir("jugador", ambito_id=P1_).documentos().elementos if "archivo" in d.ruta]


def test_reanudar_y_cancelar_un_trabajo(w):
    o, g, ruta = w.ordenes, w["directora"], ruta_de(w, "diario1")
    j = encolar(w, ruta, derive_id("doc", V, "diario1"), JobState.parcial, decision=True)
    v, = o.trabajos(g, V, P1_)
    assert v.requiere_decision and v.progreso.state is JobState.parcial
    assert error(o.cancelar_trabajo, g, V, P1_, j, "m")[0] is OrdenNoAplicable
    o.reanudar_trabajo(g, V, P1_, j, "sigue")
    vs = {t.progreso.job_id: t for t in o.trabajos(g, V, P1_)}
    nuevo = next(i for i in vs if i != j)
    assert len(vs) == 2 and not vs[j].requiere_decision and vs[nuevo].progreso.continuation_of == j
    o.cancelar_trabajo(g, V, P1_, nuevo, "m")
    assert w.cola.trabajo(nuevo)["estado"] == "cancelado"
    assert error(o.descartar_trabajo, g, V, P1_, j, "m")[0] is OrdenNoAplicable          # ya no espera ninguna decisión
    otro = encolar(w, ruta, derive_id("doc", V, "diario1"), JobState.fallido, decision=True, contenido="1")
    o.descartar_trabajo(g, V, P1_, otro, "no hace falta")
    assert not w.cola.trabajo(otro)["requiere_decision"] and w.cola.registro_decisiones()[-1]["autor"] == "directora"
    oculto = encolar(w, "secretos/el heredero.md")
    assert error(o.cancelar_trabajo, g, V, P1_, oculto, "m") == error(o.cancelar_trabajo, g, V, P1_, derive_id("job", V, "no existe"), "m")
    assert w.cola.trabajo(oculto)["estado"] == "pendiente"


def test_las_paradas_solo_las_ve_y_las_levanta_quien_administra_el_sistema(w):
    o = w.ordenes
    assert o.paradas(w.raiz) is None and error(o.levantar_parada, w.raiz, [1], "m")[0] is OrdenNoAplicable
    w.cola.detener(None, "w", "guarda_emergencia: prueba")
    p = o.paradas(w.raiz)
    vistas = [x.n for x in p.paradas]
    assert "TODAS las bóvedas" in p.aviso_es and [x.motivo for x in p.paradas] == ["guarda_emergencia: prueba"]
    for q in ("general", "directora", "ajena", "administradora"):       # administrar una bóveda entera no basta
        assert error(o.paradas, w[q])[0] is SinPermiso and error(o.levantar_parada, w[q], vistas, "m")[0] is SinPermiso
    for malo in ([], None, "1", ["1"], [True]):
        assert error(o.levantar_parada, w.raiz, malo, "m")[0] is PeticionInvalida
    w.cola.detener(None, "w2", "disco lleno")                           # otra, con la primera en pie: no se levanta ninguna
    assert error(o.levantar_parada, w.raiz, vistas, "m")[0] is OtraParada
    p = o.paradas(w.raiz)
    assert [x.motivo for x in p.paradas] == ["guarda_emergencia: prueba", "disco lleno"]
    o.levantar_parada(w.raiz, [x.n for x in p.paradas], "ya hay sitio")
    assert w.cola.parada() is None and [x["resultado"] for x in w.registro()[-2:]] == ["solicitada", "hecha"]


def texto_publicado(w, ruta):
    """El que tiene en `Lote` la huella con que se publicó: así, si vuelve, es el mismo contenido."""
    return next((f"{r['id']}{r['revision']}" for (t, _, _), r in w.mundo.almacen.nodos.items() if t == M.DOCUMENTO and r["ruta"] == ruta),
                f"texto de {ruta}")


def perder(w, *rutas):
    """Documentos que el lector de bóvedas vio y que ya no están; con el id con que se publicaron."""
    w.fichero("ancla.md")
    for r in rutas:
        w.fichero(r, texto_publicado(w, r))
    w.pasadas()
    for r in rutas:
        (w.origen / r).unlink()
    w.lector.pasada()
    return con_su_id(w, rutas)


def con_su_id(w, rutas):
    """El inventario, con los documentos publicados bajo el id con que se publicaron."""
    publicados = {r["ruta"]: r["id"] for (t, _, _), r in w.mundo.almacen.nodos.items() if t == M.DOCUMENTO}
    with w.lector._con() as c:
        for r in rutas:
            if r in publicados:
                c.execute("UPDATE documentos SET document_id=? WHERE ruta=?", (publicados[r], r))
    return {r: f["document_id"] for r, f in w.lector.documentos(V).items()}


@pytest.fixture
def sin_encolar(w):
    """El inventario tiene un documento de cada partida y otro que nadie ha publicado; la cola, nada."""
    w.lector.cola, w.docs = None, (ruta_de(w, "diario1"), ruta_de(w, "diario2"), "secretos/el heredero.md")
    for r in w.docs:
        w.fichero(r, texto_publicado(w, r))
    w.pasadas()
    w.doc = con_su_id(w, w.docs)
    return w


def test_procesar_y_seguir_el_progreso_sin_contar_lo_que_no_se_ve(sin_encolar):
    w, o, d, (mio, _, nuevo) = sin_encolar, sin_encolar.ordenes, sin_encolar["directora"], sin_encolar.docs
    progreso = lambda q, a: o.progreso_boveda(w[q], V, a)  # noqa: E731
    p = progreso("directora", P1_)
    assert [x.ruta for x in p.por_documento] == [mio] and (p.documentos, p.documentos_sin_fragmentar, p.por_estado) == (1, 1, {"sin_trabajo": 1})
    assert {x.ruta for x in progreso("general", P1_).por_documento} == {mio, nuevo}
    assert progreso("jugador", P1_) == progreso("administradora", R) and not progreso("jugador", P1_).documentos
    no = derive_id("doc", V, "no existe")
    for f in (lambda i: o.procesar_documento(d, V, P1_, i, "m"), lambda i: o.progreso_documento(d, V, P1_, i)):
        assert error(f, w.doc[nuevo]) == error(f, no) and error(f, no)[0] is NoEncontrado
    assert error(o.procesar_documento, w["jugador"], V, P1_, w.doc[mio], "m")[0] is SinPermiso and not w.cola.trabajos()
    r = o.procesar_documento(d, V, P1_, w.doc[mio], "m")
    assert r.resultado == "encolado" and o.procesar_documento(d, V, P1_, w.doc[mio], "m") == r.model_copy(update={"resultado": "ya_en_cola"})
    x = o.progreso_documento(d, V, P1_, w.doc[mio])
    assert (x.job_id, x.estado, x.fragmentos_total, x.vigente) == (r.job_id, "pendiente", None, True)
    (w.origen / mio).unlink()
    w.lector.pasada()
    assert not o.progreso_documento(d, V, P1_, w.doc[mio]).vigente and error(o.procesar_documento, d, V, P1_, w.doc[mio], "m")[0] is OrdenNoAplicable


def test_procesar_una_boveda_entera_no_devuelve_cuantos_documentos_tiene(sin_encolar):
    w, o = sin_encolar, sin_encolar.ordenes
    assert error(o.procesar_boveda, w["jugador"], V, "m")[0] is SinPermiso and error(o.procesar_boveda, w["directora"], V, "m")[0] is NoEncontrado
    assert not w.cola.trabajos() and o.procesar_boveda(w["administradora"], V, "m") is None and len(w.cola.trabajos()) == 3
    assert [x["resultado"] for x in w.registro()[-2:]] == ["solicitada", "hecha"]
    assert o.progreso_boveda(w["directora"], V, P1_).documentos == 1
    # Una bóveda de la que aún no se ha publicado nada: solo quien administra el sistema puede empezar.
    w.fichero("../boveda-nueva/uno.md")
    w.pasadas()
    assert error(o.procesar_boveda, w["general"], "boveda-nueva", "m") == error(o.procesar_boveda, w["general"], "no-existe", "m")
    o.procesar_boveda(w.raiz, "boveda-nueva", "m")
    assert len(w.cola.trabajos()) == 4 and error(o.procesar_boveda, w.raiz, "no-existe", "m")[0] is NoEncontrado


def test_una_boveda_se_prepara_antes_de_leer_nada_y_entonces_se_dan_permisos_y_se_ve_lo_que_falla(w):
    o, d, nueva = w.ordenes, w["ajena"], "boveda-nueva"
    raiz, nombres = ambito_raiz(nueva), lambda: w.accesos.nombres_de_bovedas(w.raiz, [V, nueva])
    for q in ("general", "administradora"):                   # ni quien administra o dirige la raíz de una
        assert error(o.preparar_boveda, w[q], V, "Otra", "m")[0] is error(w.accesos.nombres_de_bovedas, w[q], [V])[0] is SinPermiso
    for v, n in ((nueva, "  "), (nueva, "x" * 201), ("../otra", "Otra"), (None, "Otra")):
        assert error(o.preparar_boveda, w.raiz, v, n, "m")[0] is PeticionInvalida
    w.accesos.fijar_acceso(w.raiz, nueva, d, True, "la dirigirá")
    assert nombres() == {V: "Bóveda de prueba", nueva: None} and error(o.trabajos, d, nueva, raiz)[0] is NoEncontrado
    o.preparar_boveda(w.raiz, nueva, " Las   Marismas ", "primera ingesta")
    assert nombres() == {V: "Bóveda de prueba", nueva: "Las Marismas"}
    suyas = [x for x in w.registro() if x["accion"] == "preparar_boveda" and x["resultado"] != "denegada"]
    assert [x["resultado"] for x in suyas] == ["solicitada", "hecha"] and "Marismas" not in str(suyas)
    assert o.trabajos(d, nueva, raiz) == []
    w.accesos.fijar_permisos(w.raiz, nueva, d, raiz, CASI, "la dirige")
    for f in ("uno.md", "plano.dwg"):
        w.fichero(f"../{nueva}/{f}")
    w.pasadas()
    t = w.cola.reclamar("prueba")
    w.cola.terminar(t["job_id"], t["bloqueado_por"], JobState.fallido,
                    incidencias=[{"code": "respuesta_no_valida", "message_es": "no contestó", "retryable": False}])
    assert o.progreso_boveda(d, nueva, raiz).por_estado == {"fallido": 1}
    assert [(x.ruta, x.mensaje_es) for x in o.incidencias(d, nueva, raiz)] == [("uno.md", "no contestó")]
    assert [(x.ruta, x.motivo) for x in o.omitidos(d, nueva, raiz)] == [("plano.dwg", "formato_no_soportado")]
    w.accesos.fijar_acceso(w.raiz, nueva, w["jugador"], True, "juega")
    assert o.omitidos(w["jugador"], nueva, raiz) == [] and o.crear_ambito(w.raiz, nueva, raiz, "campana", "Primera", "m").padre_id == raiz
    o.preparar_boveda(w.raiz, nueva, "El Delta", "se llamaba así")
    assert nombres()[nueva] == "El Delta"


def test_las_carpetas_que_no_pueden_ser_una_boveda_las_sabe_quien_administra_el_sistema(w):
    (w.origen.parent / "¿?").mkdir()
    assert [(x.ruta, x.motivo) for x in w.ordenes.carpetas_omitidas(w.raiz)] == [("¿?", "nombre_de_boveda_invalido")]
    assert error(w.ordenes.carpetas_omitidas, w["general"])[0] is SinPermiso


def test_las_incidencias_son_las_de_lo_que_se_ve_y_las_metricas_de_quien_administra_el_sistema(sin_encolar):
    w, o, (mio, *_) = sin_encolar, sin_encolar.ordenes, sin_encolar.docs
    o.procesar_boveda(w.raiz, V, "m")
    with w.cola._con() as c:
        c.execute("UPDATE trabajos SET actualizado = CASE ruta WHEN ? THEN 1 ELSE 2 END,"
                  " incidencias_json = json_array(json_object('code', 'prueba', 'severidad', 'aviso', 'message_es', ruta))", (mio,))
    x, = o.incidencias(w["directora"], V, P1_, limite=1)                           # las otras dos son más recientes: no ocupan sitio
    assert (x.ruta, x.mensaje_es, x.codigo, x.severidad, x.document_id) == (mio, mio, "prueba", "aviso", w.doc[mio])
    assert not o.incidencias(w["jugador"], V, P1_) and not o.incidencias(w["directora"], V, P1_, codigo="otro")
    assert error(lambda: o.incidencias(w["directora"], V, P1_, limite=0))[0] is PeticionInvalida
    for q in ("general", "administradora", "directora", "jugador"):
        assert error(o.metricas, w[q], V)[0] is SinPermiso
    m = o.metricas(w.raiz)
    assert m["trabajos"] == 3 and m["avisos_por_codigo"] == {"prueba": 3} and m["uso"]["totales"]["enviadas"] == 0
    assert mio not in str(m)


def test_de_una_boveda_quien_administra_el_sistema_sabe_lo_que_consume_y_no_cuanto_tiene(sin_encolar):
    w, o = sin_encolar, sin_encolar.ordenes
    o.procesar_boveda(w.raiz, V, "m")
    for i in range(2):
        w.proveedores.historial.anotar(momento="2026-12-19T12:00:00+00:00", quien="w1", vault_id=V, job_id=f"trabajo-{i}", funcion="f", tarea="t",
                                       proveedor_id="local", local=True, modelo="m", privacidad="p", estado="enviada", tokens_entrada=50,
                                       tokens_salida=5, coste_eur=0.0, pared_s=2.0)
    suyo = {"tokens_entrada": 1000, "tokens_salida": 1000, "coste_eur": 0, "pared_s": 60, "menos_de": ["tokens_entrada", "tokens_salida", "pared_s"]}
    hoy = int(T.timestamp()) // 86400 * 86400
    assert o.metricas(w.raiz, V) == {"vault_id": V, "hasta": hoy, "consumo": suyo, "por_proveedor": {"local": suyo}}
    assert o.metricas(w.raiz)["uso"]["totales"]["enviadas"] == o.proveedores(w.raiz, "resumen_uso")["local"]["enviadas"] == 2
    assert o.proveedores(w.raiz, "resumen_uso", vault_id=V) == {"local": suyo} and o.proveedores(w.raiz, "resumen_uso", por="vault_id") == {V: suyo}
    llamadas = o.proveedores(w.raiz, "uso")
    assert len(llamadas) == 2 and V not in str(llamadas) and "trabajo-" not in str(llamadas)
    assert error(lambda: o.proveedores(w.raiz, "uso", vault_id=V))[0] is PeticionInvalida
    assert error(lambda: o.proveedores(w["general"], "uso"))[0] is SinPermiso


def test_el_consumo_de_una_boveda_se_da_redondeado(w):
    """Con la cifra exacta se sabría, sumando, qué llamadas de la lista son suyas."""
    o = w.ordenes
    for proveedor, entrada, salida, coste, pared in (("uno", 1400, 400, 0.004, 80.0), ("otro", 1300, 0, 0.012, 20.0)):
        w.proveedores.historial.anotar(momento="2026-12-19T12:00:00+00:00", quien="w1", vault_id=V, job_id="x", funcion="f", tarea="t",
                                       proveedor_id=proveedor, local=True, modelo="m", privacidad="p", estado="enviada", tokens_entrada=entrada,
                                       tokens_salida=salida, coste_eur=coste, pared_s=pared)
    uno = {"tokens_entrada": 1000, "tokens_salida": 1000, "coste_eur": 0.01, "pared_s": 60, "menos_de": ["tokens_salida", "coste_eur"]}
    otro = {"tokens_entrada": 1000, "tokens_salida": 0, "coste_eur": 0.01, "pared_s": 60, "menos_de": ["pared_s"]}
    todo = {"tokens_entrada": 3000, "tokens_salida": 1000, "coste_eur": 0.02, "pared_s": 120, "menos_de": ["tokens_salida"]}
    m = o.metricas(w.raiz, V)
    assert m["consumo"] == todo and m["por_proveedor"] == o.proveedores(w.raiz, "resumen_uso", vault_id=V) == {"uno": uno, "otro": otro}
    assert o.proveedores(w.raiz, "resumen_uso", por="vault_id") == {V: todo}
    assert o.proveedores(w.raiz, "resumen_uso")["uno"]["tokens_entrada"] == 1400                  # el del sistema entero, exacto


def test_el_consumo_de_una_boveda_se_da_por_dias_completos(w):
    """Con ventanas de una hora, o preguntando cada minuto por hoy, se contarían sus llamadas una a una."""
    o, hoy = w.ordenes, int(T.timestamp()) // 86400 * 86400
    for momento in ("2026-12-18T09:00:00+00:00", "2026-12-19T09:00:00+00:00", "2026-12-20T09:00:00+00:00"):
        w.proveedores.historial.anotar(momento=momento, quien="w1", vault_id=V, job_id="x", funcion="f", tarea="t", proveedor_id="local", local=True,
                                       modelo="m", privacidad="p", estado="enviada", tokens_entrada=1000, tokens_salida=0, coste_eur=0.0, pared_s=0.0)
    gasta = lambda **kw: o.metricas(w.raiz, V, **kw)["consumo"]["tokens_entrada"]  # noqa: E731
    assert (gasta(), gasta(desde=hoy - 86400), gasta(desde=hoy - 2 * 86400, hasta=hoy - 86400)) == (2000, 1000, 1000)           # lo de hoy, aún no
    for kw in (dict(desde=hoy - 3600), dict(desde=hoy), dict(hasta=hoy + 86400), dict(desde=hoy - 86400, hasta=hoy - 82800), dict(desde=float("nan")),
               dict(desde=hoy - 86400, hasta=hoy - 86400)):
        assert error(lambda: o.metricas(w.raiz, V, **kw))[0] is PeticionInvalida, kw
    assert o.metricas(w.raiz, desde=hoy - 3600)["uso"]["totales"]["enviadas"] == 1                                     # las de todas, sí
    resume = lambda **kw: o.proveedores(w.raiz, "resumen_uso", **kw)  # noqa: E731
    assert resume(vault_id=V)["local"]["tokens_entrada"] == resume(por="vault_id", hasta="2026-12-20")[V]["tokens_entrada"] == 2000
    for kw in (dict(vault_id=V), dict(por="vault_id")):
        for mal in (dict(desde="2026-12-19T08:00:00+00:00"), dict(hasta="2026-12-21"), dict(desde="2026-12-19T00:00:00+05:00"), dict(desde="2026-19-40")):
            assert error(lambda: resume(**kw, **mal))[0] is PeticionInvalida, mal
    assert resume(desde="2026-12-20T08:00:00+00:00")["local"]["enviadas"] == 1


def test_la_pausa_de_una_boveda_y_la_de_toda_la_cola(sin_encolar):
    w, o, g = sin_encolar, sin_encolar.ordenes, sin_encolar["general"]
    for f in (o.pausar, o.quitar_pausa):
        assert error(f, w["jugador"], "m", V)[0] is SinPermiso and error(f, w["directora"], "m", V)[0] is NoEncontrado
        for q in ("general", "administradora", "directora"):
            assert error(f, w[q], "m")[0] is SinPermiso
    assert not w.cola.pausas() and o.pausar(g, "reorganizo las notas", V) and not o.pausar(w["administradora"], "m", V)
    assert [(x.vault_id, x.autor, x.motivo) for x in o.pausas(w.raiz)] == [(V, "general", "reorganizo las notas")]
    assert o.progreso_boveda(w["directora"], V, P1_).en_pausa and o.pausar(w.raiz, "mantenimiento")
    assert {(x.vault_id, x.autor, x.motivo) for x in o.pausas(g, V)} == {(V, "general", "reorganizo las notas"), (None, None, None)}
    assert o.quitar_pausa(g, "m", V) and not o.quitar_pausa(g, "m", V) and w.cola.en_pausa(V)                # sigue la de toda la cola
    assert error(o.pausas, g)[0] is SinPermiso and error(o.pausas, w["directora"], V)[0] is NoEncontrado
    assert o.quitar_pausa(w.raiz, "m") and not w.cola.en_pausa(V)


def test_un_desaparecido_espera_a_que_alguien_decida(w):
    o, d, ruta, otro = w.ordenes, w["directora"], ruta_de(w, "diario1"), "borradores/sin publicar.md"
    ids = perder(w, ruta, otro)
    assert [(x.ruta, x.document_id) for x in o.desaparecidos(d, V, P1_)] == [(ruta, ids[ruta])] and not o.desaparecidos(w["jugador"], V, P1_)
    assert ve(w, "jugador", "eva-puerto", ambito_id=P1_)
    assert error(o.resolver_desaparecido, d, V, P1_, ids[otro], False, "m") == \
        error(o.resolver_desaparecido, d, V, P1_, derive_id("doc", V, "no existe"), False, "m")
    o.resolver_desaparecido(d, V, P1_, ids[ruta], False, "se borró a propósito")
    assert not o.desaparecidos(d, V, P1_) and not ve(w, "jugador", "eva-puerto", ambito_id=P1_)
    assert ve(w, "jugador", "ana-puerto", ambito_id=P1_)      # lo que sostienen otros documentos sigue
    assert w.lector.documentos(V)[otro]["estado"] == "desaparecido"


def test_antes_de_dar_de_baja_un_documento_se_dice_a_quien_sigue_revelado_lo_que_dice(w):
    o, d, (doc, hecho, rev) = w.ordenes, w["directora"], contado(w.mundo)
    ruta = w.mundo.almacen.nodos[(M.DOCUMENTO, V, doc)]["ruta"]
    assert perder(w, ruta)[ruta] == doc
    baja = lambda **kw: o.resolver_desaparecido(d, V, P1_, doc, False, "se borró", **kw)  # noqa: E731
    for kw in ({}, {"huella": "otra"}):
        with pytest.raises(SiguenRevelados) as e:
            baja(**kw)
        assert siguen(e.value) == {hecho: [("Ana", [rev])]} and [x.document_id for x in o.desaparecidos(d, V, P1_)] == [doc]
    assert siguen(baja(huella=e.value.huella)) == siguen(e.value)
    assert not o.desaparecidos(d, V, P1_) and ve(w, "jugador", "candil", personaje_id=ANA) and not ve(w, "jugador", "candil", ambito_id=P1_)


def test_conservar_lo_de_un_desaparecido_no_toca_nada(w):
    ruta = ruta_de(w, "diario1")
    ids = perder(w, ruta)
    w.ordenes.resolver_desaparecido(w["directora"], V, P1_, ids[ruta], True, "la fuente era buena")
    assert not w.ordenes.desaparecidos(w["directora"], V, P1_) and ve(w, "jugador", "eva-puerto", ambito_id=P1_)


@pytest.mark.parametrize("mismo", [True, False])
def test_un_documento_dado_de_baja_que_vuelve_espera_a_que_alguien_decida(w, mismo):
    o, d, ruta = w.ordenes, w["directora"], ruta_de(w, "diario1")
    ids = perder(w, ruta)
    o.resolver_desaparecido(d, V, P1_, ids[ruta], False, "se borró a propósito")
    assert not o.regresos(d, V, P1_)
    w.fichero(ruta, texto_publicado(w, ruta) if mismo else "otra cosa")
    w.pasadas()
    r, = o.regresos(d, V, P1_)
    assert (r.document_id, r.ruta, r.ambito_id, r.mismo_contenido) == (ids[ruta], ruta, P1_, mismo)
    assert r.aviso_es == (textos.REGRESO_IGUAL if mismo else textos.REGRESO_DISTINTO)
    assert not o.regresos(w["jugador"], V, P1_) and not o.regresos(w["directora2"], V, P2_)
    resolver = lambda q, huella, si, doc=ids[ruta], a=P1_: o.resolver_regreso(w[q], V, a, doc, huella, si, "m")  # noqa: E731
    assert error(resolver, "jugador", r.huella, True)[0] is SinPermiso
    assert error(lambda: resolver("general", r.huella, True, a=R)) == error(lambda: resolver("general", r.huella, True, derive_id("doc", V, "no"), R))
    assert error(resolver, "directora", "otra", True)[0] is RegresoCambiado and not ve(w, "jugador", "eva-puerto", ambito_id=P1_)
    resolver("directora", r.huella, True)
    assert not o.regresos(d, V, P1_) and ve(w, "jugador", "eva-puerto", ambito_id=P1_) is mismo      # con otro contenido, lo de antes no vuelve
    assert ruta in {t.ruta for t in o.trabajos(d, V, P1_)}                                           # y se ve su trabajo aunque siga retirado


def test_mantener_la_baja_de_un_documento_que_vuelve(w):
    o, d, ruta = w.ordenes, w["directora"], ruta_de(w, "diario1")
    ids = perder(w, ruta)
    o.resolver_desaparecido(d, V, P1_, ids[ruta], False, "m")
    w.fichero(ruta, texto_publicado(w, ruta))
    w.pasadas()
    r, = o.regresos(d, V, P1_)
    o.resolver_regreso(d, V, P1_, r.document_id, r.huella, False, "sigue sin valer")
    assert not o.regresos(d, V, P1_) and w.lector.documentos(V)[ruta]["estado"] == "baja" and not ve(w, "jugador", "eva-puerto", ambito_id=P1_)


@pytest.mark.parametrize("readmitir", [True, False])
def test_el_regreso_se_compara_tambien_al_decidirlo(w, monkeypatch, readmitir):
    o, d, ruta = w.ordenes, w["directora"], ruta_de(w, "diario1")
    ids, recibidas = perder(w, ruta), []
    o.resolver_desaparecido(d, V, P1_, ids[ruta], False, "m")
    w.fichero(ruta, "otra cosa")
    w.pasadas()
    r, = o.regresos(d, V, P1_)

    def decide(vault_id, document_id, *, autor, motivo, huella):                  # otra pasada lo ve cambiar justo entonces
        recibidas.append((vault_id, document_id, huella))
        raise RegresoYaEsOtro("notas/diario1.txt ha cambiado")
    monkeypatch.setattr(o._trabajos.decisiones, "readmitir" if readmitir else "mantener_baja", decide)
    clase, texto, _ = error(lambda: o.resolver_regreso(d, V, P1_, r.document_id, r.huella, readmitir, "m"))
    assert clase is RegresoCambiado and "diario1" not in texto and recibidas == [(V, r.document_id, r.huella)]


def test_pasar_un_documento_a_otro_ambito(w):
    """Exige todos los permisos de contenido en los dos ámbitos, y ejecutar exactamente lo que se simuló."""
    o, doc = w.ordenes, next(r["id"] for (t, _, _), r in w.mundo.almacen.nodos.items() if t == M.DOCUMENTO and "diario2" in r["ruta"])
    pasar = lambda q, de, a, **k: o.reclasificar_documento(w[q], V, de, doc, a, "era de otra partida", **k)  # noqa: E731
    assert error(pasar, "directora2", P2_, P1_) == error(pasar, "directora2", P2_, derive_id("amb", V, "no existe"))
    assert error(pasar, "directora2", P2_, P1_)[0] is AmbitoNoDisponible     # no lo alcanza, o no está registrado: lo mismo
    assert error(pasar, "directora", P1_, P1_)[0] is NoEncontrado            # ni la otra el documento
    assert error(pasar, "jugador", P1_, P1_)[0] is SinPermiso
    w.accesos.fijar_permisos(w.raiz, V, w["general"], R, sorted({*CASI} - {"dirigir", "ver_secreto"}), "m")
    assert error(pasar, "general", P2_, R)[0] is SinPermiso   # el informe contaría lo que no ve
    w.accesos.fijar_permisos(w.raiz, V, w["general"], R, CASI, "m")
    antes = w.lectura.publicado(V).revision
    inf = pasar("general", P2_, R)
    assert inf.simulada and w.lectura.publicado(V).revision == antes
    assert error(lambda: pasar("general", P2_, R, huella_simulada="otra"))[0] is OrdenNoAplicable
    pasar("general", P2_, R, huella_simulada=inf.huella)
    assert w.lectura.publicado(V).nodo(M.DOCUMENTO, doc)["ambito_id"] == R


def test_registrar_una_partida_y_ofrecer_solo_los_ambitos_que_alcanza(w):
    o = w.ordenes
    crear = lambda q, padre=R, nivel="campana", nombre="Las  Marismas": o.crear_ambito(w[q], V, padre, nivel, nombre, "empieza en enero")  # noqa: E731
    for q in ("general", "directora", "jugador", "ajena"):
        assert error(crear, q)[0] is SinPermiso
    for k in (dict(nivel="boveda"), dict(nivel="nada"), dict(nombre=" "), dict(nombre=None)):
        assert error(lambda: crear("administradora", **k))[0] is PeticionInvalida
    assert error(crear, "administradora", derive_id("amb", V, "no existe"))[0] is NoEncontrado
    a = crear("administradora")
    assert (a.nombre, a.nivel.value, a.padre_id) == ("Las Marismas", "campana", R) and crear("administradora") == a
    assert a.siguiente == "asignar_direccion" and not w.registro()[-1]["accion"].startswith("fijar")
    x = w.registro()[-1]
    assert x["objeto"] == a.ambito_id and "Marismas" not in str(w.registro())
    clase, texto, args = error(lambda: crear("administradora", nombre="LAS MARISMAS"))
    assert clase is AmbitoYaRegistrado and "marismas" not in (texto + str(args)).lower()
    partida = crear("administradora", a.ambito_id, "partida", "Primera mesa")
    destinos = lambda q, amb: {x.ambito_id for x in o.destinos(w[q], V, amb)}  # noqa: E731
    assert destinos("directora2", P2_) == set() and {R, P1_} <= destinos("general", P2_)
    assert error(o.destinos, w["jugador"], V, P1_)[0] is SinPermiso
    assert {a.ambito_id, partida.ambito_id} <= destinos("general", P2_) and P2_ not in destinos("general", P2_)      # dirige la bóveda entera
    w.accesos.fijar_permisos(w.raiz, V, w["directora2"], C_, CASI, "m")            # dirigir una campaña no alcanza la de al lado ni la bóveda
    assert destinos("directora2", P2_) == {C_, P1_}
    ve = {x.ambito_id for x in w.abrir("directora2").ambitos()}
    assert {C_, P1_, P2_} <= ve and not {a.ambito_id, partida.ambito_id} & ve
    for x in (a, partida):
        with pytest.raises(NoEncontrado):
            w.abrir("directora2", ambito_id=x.ambito_id)


# ------------------------------------------------------------- proveedores
def test_los_proveedores_son_de_quien_administra_el_sistema(w):
    o = w.ordenes
    for q in ("general", "administradora", "directora"):
        for orden in ("listar", "permitir_externos", "no existe"):
            with pytest.raises(SinPermiso):
                o.proveedores(w[q], orden)
    assert error(lambda: o.proveedores(w.raiz, "permitir_externos", True))[0] is PeticionInvalida      # sin motivo
    o.proveedores(w.raiz, "permitir_externos", True, motivo="m")
    assert o.proveedores(w.raiz, "ajustes")["externos_permitidos"] is True
    for orden in ("construir", "configuracion", "_leer", "credenciales"):
        with pytest.raises(PeticionInvalida):
            o.proveedores(w.raiz, orden, motivo="m")
    with pytest.raises(ErrorIntegracion):
        o.proveedores(w.raiz, "guardar_credencial", "no-existe", "valor-falso-de-prueba", motivo="m")
    ultimas = w.registro()[-2:]
    assert [x["resultado"] for x in ultimas] == ["solicitada", "rechazada"] and "valor-falso" not in str(w.registro())
    assert CLAVE not in str(w.registro()) and o.proveedores(w.raiz, "uso") == [] and o.proveedores(w.raiz, "resumen_uso") == {}
    with pytest.raises(ErrorIntegracion):
        o.autorizar_externo(w.raiz, V, "no-existe", True, "m")
    assert [(x["accion"], x["vault_id"], x["ambito_id"]) for x in w.registro()[-2:]] == [("proveedores_autorizar_boveda", V, R)] * 2
    for orden in ("autorizar_boveda", "retirar_boveda"):                          # solo desde una vista de la bóveda
        assert error(lambda: o.proveedores(w.raiz, orden, "no-existe", V, motivo="m"))[0] is PeticionInvalida
    for q in ("general", "administradora"):
        assert error(lambda: o.autorizar_externo(w[q], V, "no-existe", False, "m"))[0] is SinPermiso
    for vista in (dict(ambito_id=P1_, ver_como=ANA), dict(ambito_id=P1_, excepcional=True), dict(personaje_id=ANA)):
        assert error(lambda: o.en(Seleccion(**vista)).autorizar_externo(w.raiz, V, "no-existe", False, "m"))[0] is SoloLectura


def test_las_conexiones_con_el_origen_son_de_quien_administra_el_sistema(w):
    o, alta = w.ordenes, {"nombre": "casa", "url_webdav": "https://nube.example/dav", "usuario": "lector"}
    for q in ("general", "administradora", "directora"):
        for orden in ("listar", "alta", "no existe"):
            with pytest.raises(SinPermiso):
                o.origenes(w[q], orden)
    assert error(lambda: o.origenes(w.raiz, "alta", **alta))[0] is PeticionInvalida                 # sin motivo
    o.origenes(w.raiz, "alta", **alta, motivo="m")
    assert [x["nombre"] for x in o.origenes(w.raiz, "listar")] == ["casa"]
    with pytest.raises(ErrorIntegracion):
        o.origenes(w.raiz, "guardar_credencial", "no-existe", "valor-falso-de-prueba", motivo="m")
    assert "valor-falso" not in str(w.registro()) and w.registro()[-1]["resultado"] == "rechazada"
    for orden in ("credenciales", "_leer", "_cliente"):
        with pytest.raises(PeticionInvalida):
            o.origenes(w.raiz, orden)


def test_registrar_una_sesion_ensena_antes_lo_que_abre_y_a_quien(w):
    """Al registrarla compartida, la regla automática revela lo que estaba propuesto para sus participantes, y sale lo que la cita."""
    esc, o, d, siete = w.mundo.esc, w.ordenes, w["directora"], sesion_id(V, P1_, 7)
    w.mundo.ok(esc.registrar_precision(V, derive_id("run", V, "eval"), 0.99, "evaluador"))
    w.mundo.ok(esc.activar_regla(P1_, True, "direccion"))
    l = Lote("siete", ambito=P1, nivel="partida", sesion=7, doc="siete")
    e, dicho = l.frase("Ana guarda la llave de plata"), l.frase("Todos lo oyen")
    l.afirma(l.referir(ANA), "guarda", "la llave de plata", e, clave="llave")
    l.afirma(ANA, "tropieza", "dos veces", dicho, clave="tropieza", valid_time={
        "precision": "orden_sesion", "session_id": siete, "session_order": 7, "original_text": "esa noche"})
    l.propone([af("llave").model_dump(mode="json")], {"tipo": "participantes_sesion", "resolution": "resuelta"}, dicho)
    w.mundo.lote(l)
    antes = str(w.mundo.almacen.nodos)
    pide = lambda **kw: o.registrar_sesion(  # noqa: E731
        d, V, P1_, 7, " La  feria ", "m", **{"participantes": [ANA, BRUNO], "compartida": True, **kw})
    v, sola = pide(), pide(compartida=False)
    assert [x.elemento.id for r in v.abre for x in r.elementos] == [clm("llave")] and [x.elemento.id for x in v.aparecen] == [clm("tropieza")]
    assert not sola.abre and sola.aparecen == v.aparecen and str(w.mundo.almacen.nodos) == antes
    assert error(lambda: pide(huella=sola.huella))[0] is VistaCambiada and str(w.mundo.almacen.nodos) == antes
    assert pide(huella=v.huella) == v
    q = w.abrir("directora", ambito_id=P1_)
    s = next(s for s in q.sesiones() if s.orden == 7)
    assert (s.titulo, s.compartida, s.participantes, s.participantes_ids) == ("La feria", True, ["Ana", "Bruno"], [ANA, BRUNO])
    assert {r.revelacion_id for r in v.abre} <= {r.revelacion_id for r in q.revelaciones()} and ve(w, "directora", "tropieza", ambito_id=P1_)
    assert "La feria" not in str(w.registro())
    revision = w.mundo.almacen.nodos[(M.BOVEDA, V, V)]["revision"]
    pide(huella=pide().huella)                                                              # igual que está: no se escribe nada
    assert w.mundo.almacen.nodos[(M.BOVEDA, V, V)]["revision"] == revision


def version_de(w, orden, quien="directora"):
    return next(s.version for s in w.abrir(quien, ambito_id=P1_).sesiones() if s.orden == orden)


def test_quien_participa_sin_que_lo_vea_quien_cambia_la_sesion_sigue_en_ella(w):
    o, d, clave = w.ordenes, w["directora"], (M.SESION, V, sesion_id(V, P1_, 1))
    pide = lambda **kw: o.registrar_sesion(d, V, P1_, 1, "La posada", "m", participantes=[BRUNO], version=vio, **kw)  # noqa: E731
    vio = version_de(w, 1)
    leida = lambda: Sesion.model_validate_json(w.mundo.almacen.nodos[clave]["contenido"])  # noqa: E731
    sin_nadie = pide()
    w.mundo.ok(w.mundo.esc.registrar_sesion(leida().model_copy(update={"participantes_autorizados": [ANA, SOMBRA]})))
    v = pide()
    assert v == sin_nadie                                                                    # Sombra está en ella y no la ve: no se nota
    pide(huella=v.huella)
    assert {*leida().participantes_autorizados} == {BRUNO, SOMBRA}
    assert next(s for s in w.abrir("directora", ambito_id=P1_).sesiones() if s.orden == 1).participantes_ids == [BRUNO]


def test_lo_que_cambio_desde_que_se_abrio_el_formulario_se_dice_ya_al_mirar(w):
    o, d, g = w.ordenes, w["directora"], w["general"]
    leida = lambda: next(s for s in w.abrir("directora", ambito_id=P1_).sesiones() if s.orden == 1)  # noqa: E731
    cambia = lambda q, version, orden=1, **que: lambda **kw: o.registrar_sesion(  # noqa: E731
        q, V, P1_, orden, f"Sesión {orden}", "m", **{"participantes": [ANA], **que}, version=version, **kw)
    vio = version_de(w, 1)
    assert vio == version_de(w, 1, "general") and all(s.version is None for s in w.abrir("jugador", ambito_id=P1_).sesiones())
    una = cambia(d, vio, participantes=[ANA, BRUNO])
    vista = una()
    suena(w)                                                                                     # nada de esto es de la sesión 1
    for f in (cambia(g, version_de(w, 3, "general"), 3, compartida=True), cambia(g, None, 8)):
        f(huella=f().huella)
    assert una() == vista
    otra = cambia(g, vio, compartida=True)
    otra(huella=otra().huella)
    assert error(una)[0] is error(lambda: una(huella=vista.huella))[0] is VistaCambiada          # quitaría «compartida» sin saberlo
    assert (leida().compartida, leida().participantes_ids) == (True, [ANA])
    assert error(cambia(d, None, compartida=True, participantes=[]))[0] is VistaCambiada          # la creía nueva
    assert error(cambia(d, vio, 9 + 1))[0] is VistaCambiada and error(cambia(d, 3))[0] is PeticionInvalida
    grupo_ = o.registrar_grupo(d, V, P1_, "Faroles", "m").grupo_id
    entra = lambda q, version, hasta, quien=ANA: lambda **kw: o.registrar_membresia(  # noqa: E731
        q, V, P1_, grupo_, quien, 0, hasta, "m", version=version, **kw)
    f = entra(d, None, None)
    f(huella=f().huella)
    vio = next(m.version for x in w.abrir("directora", ambito_id=P1_).grupos() if x.grupo_id == grupo_ for m in x.miembros)
    una, otra, bruno = entra(d, vio, 3), entra(g, vio, 5), entra(g, None, None, BRUNO)
    vista = una()
    bruno(huella=bruno().huella)
    assert una() == vista                                                                        # otro miembro no cuenta
    otra(huella=otra().huella)
    assert error(una)[0] is error(lambda: una(huella=vista.huella))[0] is VistaCambiada


def justo_antes(w, monkeypatch, orden):
    """(lo que pasa justo antes de que llegue al escritor la siguiente orden de esas, las revisiones que se le dicen)."""
    real, hacer, dichas = getattr(w.mundo.esc, orden), [], []

    def f(x, **kw):
        if hacer:
            hacer.pop()()
        if "vista" in kw:
            dichas.append(kw["vista"]["revision"])
        return real(x, **kw)
    monkeypatch.setattr(w.mundo.esc, orden, f)
    return hacer, dichas


def test_dos_cambios_de_la_misma_sesion_a_la_vez_no_se_pisan(w, monkeypatch):
    """Otra persona la cambia cuando este cambio ya va de camino: lo comprueba el escritor."""
    (hacer, _), vio = justo_antes(w, monkeypatch, "registrar_sesion"), version_de(w, 1)

    def cambia(q, **que):
        return lambda **kw: w.ordenes.registrar_sesion(
            w[q], V, P1_, 1, "Sesión 1", "m", **{"participantes": [ANA], **que}, version=vio, **kw)
    una, otra = cambia("directora", participantes=[ANA, BRUNO]), cambia("general", compartida=True)
    huella, suya = una().huella, otra().huella
    hacer.append(lambda: otra(huella=suya))
    assert error(lambda: una(huella=huella))[0] is VistaCambiada and not hacer
    s = next(s for s in w.abrir("directora", ambito_id=P1_).sesiones() if s.orden == 1)
    assert (s.compartida, s.participantes_ids) == (True, [ANA])


def test_lo_que_cambia_en_la_sesion_sin_que_lo_vea_no_se_le_dice_ni_se_pierde(w, monkeypatch):
    (hacer, dichas), clave = justo_antes(w, monkeypatch, "registrar_sesion"), (M.SESION, V, sesion_id(V, P1_, 1))
    leida = lambda: Sesion.model_validate_json(w.mundo.almacen.nodos[clave]["contenido"])  # noqa: E731
    vio = version_de(w, 1)
    pide = lambda **kw: w.ordenes.registrar_sesion(  # noqa: E731
        w["directora"], V, P1_, 1, "La posada", "m", participantes=[ANA], version=vio, **kw)
    v = pide()
    con_sombra = leida().model_copy(update={"participantes_autorizados": sorted([ANA, SOMBRA])})
    hacer.append(lambda: w.mundo.ok(w.mundo.esc.registrar_sesion(con_sombra)))
    pide(huella=v.huella)
    assert len(dichas) == 2 and dichas[0] < dichas[1]                                             # se rechazó, se volvió a mirar y se repitió
    assert leida().titulo == "La posada" and {*leida().participantes_autorizados} == {ANA, SOMBRA}


def test_dos_cambios_de_la_misma_membresia_a_la_vez_no_se_pisan(w, monkeypatch):
    o, (hacer, _) = w.ordenes, justo_antes(w, monkeypatch, "registrar_membresia")
    g = o.registrar_grupo(w["directora"], V, P1_, "Faroles", "m").grupo_id
    entra = lambda q, quien, hasta, version=None: lambda **kw: o.registrar_membresia(  # noqa: E731
        w[q], V, P1_, g, quien, 0, hasta, "m", version=version, **kw)
    ana = lambda: next(m for x in w.abrir("directora", ambito_id=P1_).grupos() if x.grupo_id == g for m in x.miembros if m.personaje_id == ANA)  # noqa: E731
    f = entra("directora", ANA, None)
    f(huella=f().huella)
    una, otra = entra("directora", ANA, 3, ana().version), entra("general", ANA, 5, ana().version)
    huella, suya = una().huella, otra().huella
    hacer.append(lambda: otra(huella=suya))
    assert error(lambda: una(huella=huella))[0] is VistaCambiada and ana().hasta_sesion_orden == 5
    una, otra = entra("directora", ANA, 3, ana().version), entra("general", BRUNO, None)
    huella, suya = una().huella, otra().huella
    hacer.append(lambda: otra(huella=suya))                                                       # otro miembro no cuenta
    una(huella=huella)
    assert ana().hasta_sesion_orden == 3 and not hacer


def test_grupos_y_miembros_los_registra_quien_dirige_con_los_personajes_de_su_ambito(w):
    o, d = w.ordenes, w["directora"]
    g = o.registrar_grupo(d, V, P1_, "Los  Faroles", "m")
    assert g.nombre == "Los Faroles" and o.registrar_grupo(d, V, P1_, "los faroles", "m") == g and "aroles" not in str(w.registro())
    entra = lambda quien=ANA, desde=0, hasta=None, grupo=g.grupo_id, **kw: o.registrar_membresia(  # noqa: E731
        d, V, P1_, grupo, quien, desde, hasta, "m", **kw)
    suyos = lambda: [(m.personaje_id, m.desde_sesion_orden, m.hasta_sesion_orden)  # noqa: E731
                     for x in w.abrir("directora", ambito_id=P1_).grupos() if x.grupo_id == g.grupo_id for m in x.miembros]
    v = entra()
    assert not v.abre and v.aviso_es == textos.AL_REGISTRAR_MIEMBRO and suyos() == []
    entra(huella=v.huella)
    assert suyos() == [(ANA, 0, None)] and error(lambda: entra(desde=2))[0] is OrdenNoAplicable       # se solaparían
    assert error(lambda: entra(hasta=3))[0] is VistaCambiada                                   # ya existe, y no se ha dicho cuál se vio
    vio = next(m.version for x in w.abrir("directora", ambito_id=P1_).grupos() if x.grupo_id == g.grupo_id for m in x.miembros)
    entra(hasta=3, version=vio, huella=entra(hasta=3, version=vio).huella)
    assert suyos() == [(ANA, 0, 3)] and error(lambda: entra(hasta=0))[0] is PeticionInvalida
    de_p2 = o.registrar_grupo(w["directora2"], V, P2_, "Otros", "m").grupo_id
    nadie = derive_id("ent", V, "no existe")
    sesion_con = lambda i: o.registrar_sesion(d, V, P1_, 8, "Ocho", "m", participantes=[i])  # noqa: E731
    no = error(lambda: entra(nadie))
    assert no[0] is error(lambda: o.registrar_sesion(d, V, "amb:otra:1", 8, "Ocho", "m"))[0] is NoEncontrado
    for f in (lambda: entra(PUERTO), lambda: entra(SOMBRA), lambda: entra(grupo=de_p2), lambda: entra(grupo=derive_id("grp", V, "no existe")),
              lambda: sesion_con(nadie), lambda: sesion_con(PUERTO), lambda: sesion_con(SOMBRA)):
        assert error(f) == no
    for q, clase in (("jugador", SinPermiso), ("directora2", NoEncontrado)):
        for f in (lambda: o.registrar_sesion(w[q], V, P1_, 8, "Ocho", "m"), lambda: o.registrar_grupo(w[q], V, P1_, "Más", "m"),
                  lambda: o.registrar_membresia(w[q], V, P1_, g.grupo_id, BRUNO, 0, None, "m")):
            assert error(f)[0] is clase


def test_los_personajes_de_una_partida_solo_los_ve_quien_la_dirige(w):
    assert w.accesos.personajes(w["directora"], V, P1_) == sorted((
        {"personaje_id": ANA, "tope": 4, "personas": [w["jugador"]]}, {"personaje_id": BRUNO, "tope": 6, "personas": []}), key=lambda x: x["personaje_id"])
    for q in (w["administradora"], w.raiz, w["jugador"]):
        assert error(lambda: w.accesos.personajes(q, V, P1_))[0] is SinPermiso
    assert error(lambda: w.accesos.personajes(w["directora2"], V, P1_))[0] is NoEncontrado


def test_el_grupo_solo_lo_ve_quien_dirige(w):
    g, = w.abrir("directora", ambito_id=P1_).grupos()
    assert {x.nombre for x in g.miembros} == {"Ana", "Bruno", "Eva"}                       # Sombra es miembro y no la ve
    assert "Sombra" in {x.nombre for x in w.abrir("general", ambito_id=P1_).grupos()[0].miembros}
    assert w.abrir("jugador", ambito_id=P1_).grupos() == w.abrir("jugador", personaje_id=ANA).grupos() == []
