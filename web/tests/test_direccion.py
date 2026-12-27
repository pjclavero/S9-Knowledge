"""Quien dirige consulta todo lo narrativo de lo suyo, y «ver como» da exactamente lo que recibe el otro."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from consultar import diferencias
from mundo import (ANA, BRUNO, CAMPANA, EVA, LECTORES, P1, P1_, P2_, PASAJE_CORTO, R, RAIZ, SOMBRA, TODOS, V, Accesos, Destinatario, Lote, Mundo,
                   Perspectiva, Seleccion, corregir, derive_id, elemento, grupo, membresia, revelacion, servicio, sesion, usr)
from ocultaciones import dos_nombres
from s9k_contrato.web import Permiso
from s9k_integracion.escritor import modelo as M
from s9k_web import Cuenta, NoEncontrado, SinPermiso, acceso, textos
from s9k_web.perspectivas import _lo_comun, sin_lo_ajeno

GRUPO = grupo(P1).grupo_id
NOTA = "Bruno me recuerda a mi primo de Burgos"


@pytest.fixture(scope="module")
def m():
    return Mundo()


def clm(clave):
    return derive_id("clm", V, clave)


def con_nota(sin=False) -> Mundo:
    """Una nota personal del jugador: de nivel «usuario» y solo para él. O el mismo mundo sin ella."""
    w = Mundo()
    if not sin:
        l = Lote("nota", ambito=P1, nivel="usuario", sesion=1, doc="nota")
        l.afirma(l.referir(BRUNO), "recuerda", "a mi primo", l.frase(NOTA), clave="nota")
        w.lote(l)
        w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("afirmacion", clm("nota"))], Destinatario(tipo="usuario", id=usr("jugador")), 1)))
    return w


def sabe(q):
    return set(q._p.afirmaciones)


# ----------------------------------------------------------------- dirigir
def test_dirigir_basta_para_consultar_todo_lo_narrativo_de_su_partida():
    """Sin más permisos de contenido, pertenencias ni topes. Lo secreto de la raíz, lo de otra partida y lo de una persona siguen cerrados."""
    a, w = Accesos(), con_nota()
    a.cuentas[usr("solo")] = Cuenta(usr("solo"), permisos={P1_: frozenset({Permiso.dirigir, Permiso.clasificar})})
    a.cuentas[usr("sin_clasificar")] = Cuenta(usr("sin_clasificar"), permisos={P1_: frozenset({Permiso.dirigir})})
    a.cuentas[usr("admin1")] = Cuenta(usr("admin1"), permisos={P1_: frozenset({Permiso.administrar})})
    abrir = lambda n: servicio(w.almacen, a).abrir(V, usr(n), Seleccion(ambito_id=P1_))  # noqa: E731
    q = abrir("solo")
    de_la_partida = {clm(x) for x in ("traicion", "conoce-nadie", "conoce-ana", "conoce-bruno", "rumor")}
    assert sabe(q) == sabe(abrir("director")) and de_la_partida <= sabe(q)
    assert [s.orden for s in q.sesiones()] == [1, 2, 3, 4, 5, 6, 9] and len(q.revelaciones()) == 3 and len(q.grupos()) == 1
    assert SOMBRA not in q._p.entidades and clm("nota") not in sabe(q) and P2_ not in {x.ambito_id for x in q.ambitos()}
    assert NOTA not in q.exportar().decode() and "Marta" not in q.exportar().decode()
    en_cuarentena = {x for x in de_la_partida if x not in (clm("traicion"), clm("rumor"))}   # «cartas» está por clasificar: solo quien clasifica
    assert sabe(q) - sabe(abrir("sin_clasificar")) == en_cuarentena | {clm("conoce-grupo")}
    nadie = abrir("admin1")                                  # administrar no abre nada
    assert not de_la_partida & sabe(nadie) and not nadie.sesiones() and not nadie.grupos()


def test_lo_concedido_a_quien_dirige_consta_como_concedido():
    """Lo ve ya por dirigir; que además se le revelara no deja de saberse."""
    w = Mundo()
    w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("afirmacion", clm("conoce-nadie"))], Destinatario(tipo="usuario", id=usr("director")), 2)))
    q = servicio(w.almacen).abrir(V, usr("director"), Seleccion(ambito_id=P1_))
    assert [q.afirmacion(clm(x)).revelada_desde_sesion for x in ("conoce-nadie", "conoce-ana")] == [2, None]


def test_una_cita_y_un_documento_traen_solo_lo_que_se_ve(m):
    s = servicio(m.almacen)
    dirige, juega = (s.abrir(V, usr(n), Seleccion(ambito_id=P1_)) for n in ("director", "jugador"))
    secreta, = dirige.afirmacion(clm("conoce-nadie")).evidences
    assert dirige.cita(secreta.evidence_id).cita == secreta and dirige.etiqueta(ANA) == "Ana" and juega.etiqueta(SOMBRA) is None
    with pytest.raises(NoEncontrado):
        juega.cita(secreta.evidence_id)
    doc = next(d for d in juega.documentos(limite=50).elementos if d.titulo.startswith("mixto") or "mixto" in d.ruta)
    assert [c.quote for c in juega.documento(doc.document_id).citas] == ["Tomás vive en el molino"]


def test_quien_dirige_la_boveda_alcanza_sus_partidas_sin_pertenecer(m):
    a = Accesos()
    a.cuentas[usr("solo")] = Cuenta(usr("solo"), permisos={R: frozenset({Permiso.dirigir})})
    s = servicio(m.almacen, a)
    assert {P1_, P2_} <= {x.ambito_id for x in s.abrir(V, usr("solo")).ambitos()}
    assert {clm("traicion"), clm("ana-sombra")} <= sabe(s.abrir(V, usr("solo"), Seleccion(ambito_id=P1_)))


# ----------------------------------------------------------------- «ver como»
@pytest.mark.parametrize("quien", ["director", "general"])
@pytest.mark.parametrize("sel", [{}, {"ambito_id": P1_}, {"ambito_id": P1_, "sesiones": {P1_: 2}}])
def test_ver_como_una_persona_es_byte_a_byte_lo_que_recibe(m, quien, sel):
    s = servicio(m.almacen)
    fuga = diferencias(s.abrir(V, usr(quien), Seleccion(ver_como=usr("jugador"), **sel)), s.abrir(V, usr("jugador"), Seleccion(**sel)), m.almacen)
    assert not fuga, fuga
    assert [(r.personaje_id, r.clase, r.sesiones) for r in s.registro] == [(usr("jugador"), "persona", sel.get("sesiones", {}))]


@pytest.mark.parametrize("personaje, n", [(ANA, 2), (BRUNO, 5)])
def test_ver_como_un_personaje_en_una_sesion_es_lo_que_recibia_entonces(m, personaje, n):
    s = servicio(m.almacen)
    fuga = diferencias(s.abrir(V, usr("director"), Seleccion(ver_como=personaje, sesiones={P1_: n})),
                       s.abrir(V, usr("jugador"), Seleccion(personaje_id=personaje, sesiones={P1_: n})), m.almacen)
    assert not fuga, fuga


def test_ver_como_un_grupo_es_lo_que_saben_todos(m):
    """En la sesión 2 Bruno solo sabe lo que se contó al grupo: lo mismo que el grupo. Después, cada uno sabe además lo suyo."""
    s = servicio(m.almacen)
    como = lambda n, quien="director": s.abrir(V, usr(quien), Seleccion(ver_como=GRUPO, sesiones={P1_: n}))  # noqa: E731
    fuga = diferencias(como(2), s.abrir(V, usr("jugador"), Seleccion(personaje_id=BRUNO, sesiones={P1_: 2})), m.almacen)
    assert not fuga, fuga
    assert clm("conoce-grupo") in sabe(como(2)) and clm("conoce-grupo") not in sabe(como(1))
    assert not {clm("conoce-ana"), clm("conoce-bruno")} & sabe(como(6))
    # Quien ve que Sombra también es miembro ve que no lo saben todos; a quien no la ve, nada se lo delata.
    assert clm("conoce-grupo") not in sabe(como(2, "general"))
    assert {(r.clase, r.personaje_id) for r in s.registro} == {("grupo", GRUPO)}


@pytest.mark.parametrize("sel, como", [(Seleccion(ver_como=usr("jugador"), ambito_id=P1_), "jugador sin personaje"),
                                       (Seleccion(ver_como=GRUPO, sesiones={P1_: 2}), "ana en la sesión 2")])
def test_ver_como_no_delata_nada_de_lo_que_falta(m, sel, como):
    """Ni secretos, documentos, identidades, relaciones, recuentos o historial: igual que si nunca se hubieran publicado. Quien mira sí los ve."""
    otro = Mundo(sin=LECTORES[como][2], pasaje=PASAJE_CORTO)
    fuga = diferencias(servicio(m.almacen).abrir(V, usr("director"), sel), servicio(otro.almacen).abrir(V, usr("director"), sel), m.almacen)
    assert not fuga, fuga


def test_la_advertencia_de_ver_como_es_siempre_la_misma():
    """Quien mira sabe que puede faltar algo, y no si falta."""
    for w in (con_nota(), con_nota(sin=True)):
        for como in (usr("jugador"), ANA, GRUPO):
            assert servicio(w.almacen).abrir(V, usr("director"), Seleccion(ver_como=como)).advertencia_es == textos.VER_COMO
        assert servicio(w.almacen).abrir(V, usr("director"), Seleccion(ambito_id=P1_)).advertencia_es is None


def test_lo_que_se_conto_por_separado_lo_sabe_el_grupo_desde_que_lo_supo_el_ultimo():
    w = Mundo(sin={"correccion", "sesion9"})
    for quien, n in ((ANA, 2), (BRUNO, 4)):
        w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("afirmacion", clm("conoce-nadie"))], Destinatario(tipo="personaje", id=quien), n)))
    lo_sabe = lambda n: clm("conoce-nadie") in sabe(  # noqa: E731
        servicio(w.almacen).abrir(V, usr("director"), Seleccion(ver_como=GRUPO, sesiones={P1_: n})))
    assert [lo_sabe(n) for n in (1, 2, 3, 4)] == [False, False, False, True]
    w.ok(w.esc.registrar_membresia(membresia(grupo(P1), EVA, 4)))      # quien entra después no lo sabe
    assert not lo_sabe(4)


def test_un_nombre_que_consta_dos_veces_lo_sabe_el_grupo_solo_donde_lo_saben_todos():
    """A Ana se le dijo el de la raíz, el único que había; a Bruno, los dos. Que uno sepa los dos no se los da al grupo."""
    w = Mundo(sin={"correccion", "sesion9"})

    def se_lo_dicen(quien, n, nombre):
        w.ok(w.esc.apply_revelation(revelacion(P1, [nombre], Destinatario(tipo="personaje", id=quien), n)))
    nombre = dos_nombres(w, lambda nombre: se_lo_dicen(ANA, 2, nombre), "director")
    se_lo_dicen(BRUNO, 4, nombre)
    s = servicio(w.almacen)
    donde = lambda como: {x.ambito_id for x in s.abrir(  # noqa: E731
        V, usr("general"), Seleccion(ver_como=como, sesiones={P1_: 4}))._p.publicado_en(nombre)}
    assert (donde(ANA), donde(BRUNO), donde(GRUPO)) == ({R}, {R, P1_}, {R})


def test_ver_como_una_persona_no_ensena_sus_notas_ni_que_las_tiene():
    con, sin = con_nota(), con_nota(sin=True)
    sel = Seleccion(ver_como=usr("jugador"), ambito_id=P1_)
    fuga = diferencias(servicio(con.almacen).abrir(V, usr("general"), sel), servicio(sin.almacen).abrir(V, usr("general"), sel), con.almacen)
    assert not fuga, fuga
    s = servicio(con.almacen)                                # y él las sigue viendo, también si se ha mirado antes como él
    s.abrir(V, usr("director"), sel)
    assert clm("nota") in sabe(s.abrir(V, usr("jugador"), Seleccion(ambito_id=P1_)))
    assert clm("nota") not in sabe(s.abrir(V, usr("director"), sel))
    # Tampoco si se le reveló también a quien mira: la lee como suya, y no se le dice que la tenga el otro.
    con.ok(con.esc.apply_revelation(revelacion(P1, [elemento("afirmacion", clm("nota"))], Destinatario(tipo="usuario", id=usr("director")), 1)))
    s = servicio(con.almacen)
    assert clm("nota") in sabe(s.abrir(V, usr("director"), Seleccion(ambito_id=P1_))) and clm("nota") not in sabe(s.abrir(V, usr("director"), sel))


def test_ver_como_no_da_lo_que_no_tiene_quien_mira(m):
    a = Accesos()
    j = a.cuentas[usr("jugador")]
    a.cuentas[usr("doble")] = Cuenta(usr("doble"), pertenencias=j.pertenencias | {P2_}, topes={P1_: 4, P2_: 1})
    a.cuentas[usr("con_llave")] = Cuenta(usr("con_llave"), pertenencias=j.pertenencias, topes=j.topes,
                                         permisos={R: frozenset({Permiso.ver_referencia})})
    s = servicio(m.almacen, a)
    abre = lambda quien, como, amb=P1_: s.abrir(V, usr(quien), Seleccion(ver_como=como, ambito_id=amb))  # noqa: E731
    for quien, como, amb in (
            ("director2", usr("jugador"), P1_), ("director2", GRUPO, P1_), ("director2", ANA, P1_), ("director", usr("otra"), P2_),
            ("director", usr("nadie"), P1_), ("director", usr("expulsada"), P1_), ("director", "basura", P1_),
            ("director", grupo(P1, "Otro").grupo_id, P1_), ("director", usr("doble"), P2_)):
        with pytest.raises(NoEncontrado):
            abre(quien, como, amb)
    fuga = diferencias(abre("director", usr("con_llave")), abre("director", usr("jugador")), m.almacen)     # su permiso de más no se nota
    assert not fuga, fuga
    del_general, mia = abre("director", usr("general")), s.abrir(V, usr("director"), Seleccion(ambito_id=P1_))
    assert SOMBRA not in del_general._p.entidades and sabe(del_general) <= sabe(mia) and clm("ana-sombra") not in sabe(del_general)
    # Quien dirige la bóveda la dirige; quien le mira, solo su partida: ni niveles ni motivos de la bóveda.
    de_la_boveda = lambda q: {x.nivel for x in q.nombres_y_descripciones(ANA) if x.ambito_id == R}  # noqa: E731
    suyo = s.abrir(V, usr("general"), Seleccion(ambito_id=P1_))
    assert de_la_boveda(del_general) == de_la_boveda(mia) == {None} and "general" in de_la_boveda(suyo)
    assert del_general.auditoria() == mia.auditoria() == [] and suyo.auditoria()
    de = lambda quien: {x.ambito_id for x in abre(quien, usr("doble")).ambitos()}  # noqa: E731
    assert P2_ not in de("director") and P2_ in de("general")
    for quien in ("jugador", "admin", "miembro"):
        for como in (usr("otra"), usr("nadie"), GRUPO):
            with pytest.raises(SinPermiso):
                abre(quien, como)


def con_secretos_de_arriba(sin=False) -> Mundo:
    """Un secreto de la campaña y otro de la bóveda, revelados en la partida a Ana y a quien la juega. Quien dirige la partida no los ve."""
    w = Mundo()
    for n, ambito in () if sin else (("de-campana", CAMPANA), ("de-raiz", RAIZ)):
        l = Lote(n, ambito=ambito, nivel="secreto", doc=n)
        l.afirma(l.referir(ANA), "custodia", f"el sello {n}", l.frase(f"Ana custodia el sello {n}"), clave=n)
        w.lote(l)
        for d in (Destinatario(tipo="personaje", id=ANA), Destinatario(tipo="usuario", id=usr("jugador"))):
            w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("afirmacion", clm(n))], d, 3)))
    return w


@pytest.mark.parametrize("como, suya", [(usr("jugador"), Seleccion(ambito_id=P1_)), (ANA, Seleccion(personaje_id=ANA))])
def test_ver_como_omite_lo_que_quien_mira_no_alcanza_y_no_lo_dice(como, suya):
    con, sin = con_secretos_de_arriba(), con_secretos_de_arriba(sin=True)
    arriba, sel = {clm("de-campana"), clm("de-raiz")}, Seleccion(ver_como=como, ambito_id=P1_)
    s = servicio(con.almacen)
    assert arriba <= sabe(s.abrir(V, usr("jugador"), suya)) and not arriba & sabe(s.abrir(V, usr("director"), Seleccion(ambito_id=P1_)))
    mira = s.abrir(V, usr("director"), sel)
    fuga = diferencias(mira, servicio(sin.almacen).abrir(V, usr("director"), sel), con.almacen)
    assert not fuga and mira.advertencia_es == textos.VER_COMO, fuga
    fuga = diferencias(s.abrir(V, usr("general"), sel), s.abrir(V, usr("jugador"), suya), con.almacen)         # quien los ve, los recibe
    assert not fuga, fuga


def test_ver_como_no_ensena_sin_cita_lo_que_a_quien_mira_no_se_le_muestra():
    """La afirmación se abrió a la campaña y su cita sigue secreta: quien dirige la partida alcanza su nivel, pero no se le muestra."""
    w, x = con_secretos_de_arriba(), clm("de-campana")
    corregir(w, "cambiar_visibilidad", [x], {"nivel": "campana"}, "se abre sin su cita")
    s = servicio(w.almacen)
    mia = s.abrir(V, usr("director"), Seleccion(ambito_id=P1_))
    assert mia._p._llega(mia._p._b.nodo(M.AFIRMACION, x)) and not mia._p.ve_registro(M.AFIRMACION, x) and x not in sabe(mia)
    assert s.abrir(V, usr("jugador"), Seleccion(personaje_id=ANA)).afirmacion(x).evidences == []
    como = lambda quien: sabe(s.abrir(V, usr(quien), Seleccion(ver_como=ANA, ambito_id=P1_)))  # noqa: E731
    assert x not in como("director") and x in como("general")
    w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("afirmacion", x)], Destinatario(tipo="usuario", id=usr("director")), 3)))
    assert x in como("director")                               # se ha revelado también a quien mira


def test_ver_como_da_una_cita_sin_su_documento_mientras_no_lo_cierre_nadie():
    """La carta tiene algo secreto y nace secreta entera, con una cita suya a la vista: quien dirige la partida la lee, sin saber de dónde es, y
    también al mirar como Ana, aunque a Ana se le revele la carta. Si alguien cierra la carta, solo la lee Ana: mirar como ella no se la da.
    Cerrarla cierra lo que se apoya en ella: para volver a leerlo se abren el pasaje, la cita y el hecho."""
    w, x = Mundo(), clm("sello")
    l = Lote("carta", doc="carta")
    l.frase("Nadie más lo sabe", nivel="secreto", citada=False)
    l.afirma(l.referir(ANA), "custodia", "el sello", cita := l.frase("Ana custodia el sello"), clave="sello")
    w.lote(l)

    def de(q):
        return [(c.quote, bool(c.document_title)) for c in q.afirmacion(x).evidences] if x in sabe(q) else None

    def leen():
        s = servicio(w.almacen)
        mia = s.abrir(V, usr("director"), Seleccion(ambito_id=P1_))
        assert not mia._p.ve_registro(M.DOCUMENTO, l.doc)                                                  # si no, no se prueba nada
        return [de(q) for q in (mia, s.abrir(V, usr("jugador"), Seleccion(personaje_id=ANA)), *(
            s.abrir(V, usr(quien), Seleccion(ver_como=ANA, ambito_id=P1_)) for quien in ("director", "general")))]
    sin, con = [("Ana custodia el sello", False)], [("Ana custodia el sello", True)]
    assert leen() == [sin] * 4
    w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("documento", l.doc)], Destinatario(tipo="personaje", id=ANA), 3)))
    assert leen() == [sin, con, sin, con]
    corregir(w, "cambiar_visibilidad", [l.doc], {"nivel": "secreto"}, "la carta no la lee nadie")
    for i in (w.almacen.nodos[(M.EVIDENCIA, V, cita)]["chunk_id"], cita, x):
        corregir(w, "cambiar_visibilidad", [i], {"nivel": "general"}, f"esto sí: {i}")
    assert leen() == [None, con, None, con]


@pytest.mark.parametrize("primero, despues", [(ANA, BRUNO), (BRUNO, ANA)])
def test_el_grupo_no_lee_una_cita_que_a_uno_se_le_cerro_despues_de_revelarsela(primero, despues):
    """Se le revela a uno, alguien cierra su fragmento y se le revela al otro. Al primero se le ha cerrado, hasta que se la vuelvan a revelar."""
    w = Mundo(sin={"correccion", "sesion9"})
    cita, = (r["id"] for (e, _, _), r in w.almacen.nodos.items() if e == M.EVIDENCIA and r["cita"] == "Dicen que Bruno robó el grano")

    def se_la_revelan(a):
        w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("evidencia", cita)], Destinatario(tipo="personaje", id=a), 2)))

    def la_leen():
        s = servicio(w.almacen)
        return [s.abrir(V, usr("director"), Seleccion(ver_como=x, ambito_id=P1_))._p.ve_registro(M.EVIDENCIA, cita) for x in (primero, despues, GRUPO)]
    se_la_revelan(primero)
    corregir(w, "cambiar_visibilidad", [w.almacen.nodos[(M.EVIDENCIA, V, cita)]["chunk_id"]], {"nivel": "secreto"}, "el pasaje no lo lee nadie")
    corregir(w, "cambiar_visibilidad", [cita], {"nivel": "partida"}, "la frase, sí")
    se_la_revelan(despues)
    assert la_leen() == [False, True, False]
    se_la_revelan(primero)
    assert la_leen() == [True, True, True]


def test_el_grupo_no_sabe_lo_que_a_uno_le_concedio_la_regla_y_alguien_cerro_despues():
    """A Ana se lo concedió la regla y a Bruno se lo reveló una persona. Alguien cierra la única cita: a Ana se le cierra. Cuando se lo revela una
    persona, lo saben los dos, desde entonces; y a Ana no se le sigue contando la primera vez."""
    w = Mundo(sin={"correccion", "sesion9"})
    lo_dice(w, "carta", "secreto", "escamotea")
    cita, = (r["id"] for (e, _, _), r in w.almacen.nodos.items() if e == M.EVIDENCIA and r["cita"] == "Ana escamotea el cofre")

    def se_lo_dicen(a, n):
        r = revelacion(P1, [elemento("afirmacion", clm("cofre"))], Destinatario(tipo="personaje", id=a), n)
        w.ok(w.esc.apply_revelation(r))
        return w.almacen.nodos[(M.REVELACION, V, r.revelacion_id)]

    def lo_saben(n):
        s = servicio(w.almacen)
        return [clm("cofre") in sabe(s.abrir(V, usr("general"), Seleccion(ver_como=x, sesiones={P1_: n}))) for x in (ANA, BRUNO, GRUPO)]

    def constan(quien, **sel):
        return sum(x.elemento.id == clm("cofre") for r in servicio(w.almacen).abrir(V, usr(quien), Seleccion(**sel)).revelaciones() for x in r.elementos)
    se_lo_dicen(ANA, 2)["procedencia"] = "regla_sesion_compartida"
    se_lo_dicen(BRUNO, 2)
    assert lo_saben(2) == [True] * 3 and constan("jugador", personaje_id=ANA) == 1
    corregir(w, "cambiar_visibilidad", [cita], {"nivel": "secreto"}, "la frase no la lee nadie")
    assert lo_saben(2) == [False, True, False]
    assert constan("jugador", personaje_id=ANA) == 0 and constan("general", ambito_id=P1_) == 2             # quien dirige ve el historial
    se_lo_dicen(ANA, 4)
    assert [lo_saben(n) for n in (3, 4)] == [[False, True, False], [True] * 3]
    assert constan("jugador", personaje_id=ANA) == 1 and constan("general", ambito_id=P1_) == 3


def lo_dice(w, doc, nivel, palabras, solo=None):
    """`solo`: el nivel que el motor propone para lo que dice esa fuente, con la cita a la vista de quien vea la fuente."""
    l = Lote(doc, nivel=nivel, doc=doc)
    motor = solo and {"nivel": solo, "origen": "indicada_en_texto", "reason_code": "prueba", "reason_es": "lo dice el texto"}
    l.afirma(l.referir(ANA), "guarda", "el cofre", l.frase(f"Ana {palabras} el cofre"), clave="cofre", predicate_original=palabras,
             restriccion_propuesta=motor)
    w.lote(l)


def se_lo_revelan(w, a):
    w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("afirmacion", clm("cofre"))], Destinatario(tipo="personaje", id=a), 3)))


def como_lo_lee(q):
    return (q._p.contenido(clm("cofre")) or {}).get("predicate_original")


def test_ver_como_no_ensena_las_palabras_de_una_fuente_que_quien_mira_no_ve():
    """Los dos ven el hecho, cada uno por una fuente. A Bruno se le reveló lo que dice una carta secreta, sin su cita; quien mira lo ve por un
    manual de referencia. Si después lo dice otra que leen los dos, se lee con las palabras de esa."""
    w, a = Mundo(), Accesos()
    a.cuentas[usr("mira")] = Cuenta(usr("mira"), permisos={P1_: frozenset({Permiso.dirigir}), R: frozenset({Permiso.ver_referencia})})
    lo_dice(w, "carta", "secreto", "escamotea")
    se_lo_revelan(w, BRUNO)
    lo_dice(w, "manual", "referencia", "custodia")
    s = servicio(w.almacen, a)
    suya, mia = Seleccion(personaje_id=BRUNO), Seleccion(ambito_id=P1_)
    como = lambda quien: s.abrir(V, usr(quien), Seleccion(ver_como=BRUNO, ambito_id=P1_))  # noqa: E731
    assert (como_lo_lee(s.abrir(V, usr("jugador"), suya)), como_lo_lee(s.abrir(V, usr("mira"), mia))) == ("escamotea", "custodia")
    q = como("mira")
    assert como_lo_lee(q) is None and b"escamotea" not in q.exportar() and como_lo_lee(como("general")) == "escamotea"
    lo_dice(w, "bando", "general", "atesora")
    assert como_lo_lee(como("mira")) == "atesora"


def test_a_un_grupo_se_le_abre_un_nivel_que_tengan_todos_aunque_a_cada_uno_se_le_abrieran_dos():
    """Dos que no se comparan los guarda el escritor juntos, y al grupo le queda uno: lee de menos, y nunca lo que no lee uno de ellos."""
    def comun(*de_cada):
        suyas = {str(q): [SimpleNamespace(concesion_id=f"{q}", desde_sesion_orden=None)] for q, _ in enumerate(de_cada)}
        return _lo_comun({"x": suyas}, {f"{q}": {"niveles": [f"x {h}"]} for q, h in enumerate(de_cada)}, 0)
    assert comun("director,grupo", "director,grupo") in (["x director"], ["x grupo"])
    assert comun("secreto", "director,grupo") == ["x director"] and comun("secreto", "secreto") == ["x secreto"]
    assert comun("pendiente_clasificacion", "general") is None
    assert comun("director,evi:a", "director") == ["x director"]           # de lo que estaba sin clasificar guarda sus citas: no son un nivel
    assert comun("evi:a", "evi:a") is None and comun("evi:a", "director") is None and comun("evi:a!,general", "evi:a!,general") == ["x general"]


def recortado(s, w, otro, ident):
    """El hecho, en lo que se le da a la proyección de quien dirige P1 al mirar como ese `otro`: antes de cualquier otra comprobación."""
    b, mira = s.publicado(V), s.abrir(V, usr("director"), Seleccion(ambito_id=P1_))
    return sin_lo_ajeno(b, b, mira._p._ctx, otro._p._ctx, [P1_]).nodo(M.AFIRMACION, ident)["nivel"]


@pytest.mark.parametrize("retirado", [False, True])
def test_ver_como_no_ensena_un_hecho_revelado_que_es_parte_de_otro_si_quien_mira_no_lo_ve(retirado):
    """Dos hechos secretos de la bóveda, y a Bruno se le reveló uno. Al fundir a las dos personas es parte del otro, que no ve; y si ese se
    retira, no lo lee nadie."""
    w = Mundo()
    l = Lote("patio", nivel="general", doc="patio")
    nadia, noa = (l.entidad(n, l.frase(f"{n} cruza el patio")) for n in ("Nadia", "Noa"))
    w.lote(l)
    ids = []
    for n, quien in (("Nadia", nadia), ("Noa", noa)):
        l = Lote(f"llave-{n}", nivel="secreto", doc=f"llave-{n}")
        ids.append(l.afirma(l.referir(quien), "guarda", "la llave del patio", l.frase(f"{n} guarda la llave del patio")))
        w.lote(l)
    w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("afirmacion", ids[1])], Destinatario(tipo="personaje", id=BRUNO), 3)))
    corregir(w, "fusionar", [noa], {"superviviente": nadia, "revela_identidad": True}, "son la misma")
    assert w.almacen.nodos[(M.AFIRMACION, V, ids[1])]["estado"] == "unida"                                  # si no, no se prueba nada
    if retirado:
        corregir(w, "retractar", [ids[0]], motivo="que no conste")
    s = servicio(w.almacen)
    suyo = s.abrir(V, usr("jugador"), Seleccion(personaje_id=BRUNO))
    lee = lambda q: "la llave del patio" in q.exportar().decode()  # noqa: E731
    como = lambda quien: s.abrir(V, usr(quien), Seleccion(ver_como=BRUNO, ambito_id=P1_))  # noqa: E731
    assert lee(suyo) is lee(como("general")) is not retirado and not lee(como("director"))
    assert retirado or recortado(s, w, suyo, ids[1]) == "denegado"


def test_ver_como_no_ensena_la_nota_personal_sobre_alguien_que_se_ha_retirado():
    """Dos barreras: al mirar como su dueño se quitan sus notas, y aunque no se quitaran cuentan como algo que quien mira no ve."""
    w = con_nota()
    corregir(w, "retractar", [BRUNO], motivo="se retira")
    s = servicio(w.almacen)
    suyo = s.abrir(V, usr("jugador"), Seleccion(ambito_id=P1_))
    assert [x.claim_id for x in suyo.notas_sueltas()] == [clm("nota")]                                      # si no, no se prueba nada
    for quien in ("director", "general"):
        q = s.abrir(V, usr(quien), Seleccion(ver_como=usr("jugador"), ambito_id=P1_))
        assert q.notas_sueltas() == [] and NOTA not in q.exportar().decode()
    assert recortado(s, w, suyo, clm("nota")) == "denegado"


@pytest.mark.parametrize("de_la_carta, del_manual", [(ANA, BRUNO), (BRUNO, ANA)])
def test_un_grupo_no_lee_lo_que_solo_se_le_abrio_a_uno(de_la_carta, del_manual):
    """A cada uno se le reveló el mismo hecho cuando lo decía una fuente distinta, y ninguna de las dos la conocen ambos."""
    w = Mundo(sin={"correccion", "sesion9"})
    lo_dice(w, "carta", "secreto", "escamotea")
    se_lo_revelan(w, de_la_carta)
    lo_dice(w, "manual", "referencia", "custodia")
    se_lo_revelan(w, del_manual)
    s = servicio(w.almacen)
    lee = lambda como: como_lo_lee(s.abrir(V, usr("general"), Seleccion(ver_como=como, sesiones={P1_: 3})))  # noqa: E731
    assert (lee(de_la_carta), lee(del_manual), lee(GRUPO)) == ("escamotea", "custodia", None)
    lo_dice(w, "bando", "general", "atesora")
    assert lee(GRUPO) == "atesora"


def citas_que_lee(q):
    return {c.quote for c in q.afirmacion(clm("cofre")).evidences}


CARTA, BANDO = "Ana escamotea el cofre", "Ana atesora el cofre"


def test_ver_como_no_dice_que_una_fuente_sostiene_un_hecho_si_no_lo_sabe_quien_mira():
    """De la carta es secreto lo que dice, no la cita. A Bruno se le reveló cuando solo constaba en ella, y desde entonces sabe que lo dice. Quien
    mira ve la cita y no eso: el hecho lo conoce por el bando."""
    w, a = Mundo(), Accesos()
    a.cuentas[usr("mira")] = Cuenta(usr("mira"), permisos={P1_: frozenset({Permiso.dirigir})})
    lo_dice(w, "carta", "general", "escamotea", solo="secreto")
    se_lo_revelan(w, BRUNO)
    lo_dice(w, "bando", "general", "atesora")
    s = servicio(w.almacen, a)
    mia = s.abrir(V, usr("mira"), Seleccion(ambito_id=P1_))
    carta, = (r["id"] for (e, _, _), r in w.almacen.nodos.items() if e == M.EVIDENCIA and r["cita"] == CARTA)
    assert mia._p.ve_registro(M.EVIDENCIA, carta) and citas_que_lee(mia) == {BANDO}                       # si no, no se prueba nada
    assert citas_que_lee(s.abrir(V, usr("jugador"), Seleccion(personaje_id=BRUNO))) == {CARTA, BANDO}
    como = lambda quien: citas_que_lee(s.abrir(V, usr(quien), Seleccion(ver_como=BRUNO, ambito_id=P1_)))  # noqa: E731
    assert como("mira") == {BANDO} and como("general") == {CARTA, BANDO}


@pytest.mark.parametrize("antes, despues", [(ANA, BRUNO), (BRUNO, ANA)])
def test_un_grupo_no_sabe_que_lo_dice_una_fuente_que_solo_se_le_abrio_a_uno(antes, despues):
    """A uno se le reveló cuando solo lo decía la carta; al otro, cuando ya constaba en el bando, y eso no abre lo que dice la carta."""
    w = Mundo(sin={"correccion", "sesion9"})
    lo_dice(w, "carta", "general", "escamotea", solo="secreto")
    se_lo_revelan(w, antes)
    lo_dice(w, "bando", "general", "atesora")
    se_lo_revelan(w, despues)
    s = servicio(w.almacen)
    lee = lambda como: citas_que_lee(s.abrir(V, usr("general"), Seleccion(ver_como=como, sesiones={P1_: 3})))  # noqa: E731
    assert (lee(antes), lee(despues), lee(GRUPO)) == ({CARTA, BANDO}, {BANDO}, {BANDO})


def test_lo_que_se_revelo_a_uno_se_sigue_viendo_como_el_aunque_alguien_cambie_las_palabras_de_la_fuente():
    w = Mundo(sin={"correccion"})
    lo_dice(w, "carta", "secreto", "escamotea")
    se_lo_revelan(w, BRUNO)
    corregir(w, "editar", [clm("cofre")], {"cambios": {"predicate_original": "hurta"}}, "se leyó mal")
    s = servicio(w.almacen)
    suya, mia = s.abrir(V, usr("jugador"), Seleccion(personaje_id=BRUNO)), s.abrir(V, usr("general"), Seleccion(ambito_id=P1_))
    como = s.abrir(V, usr("general"), Seleccion(ver_como=BRUNO, ambito_id=P1_))
    assert (como_lo_lee(suya), como_lo_lee(mia), como_lo_lee(como)) == ("escamotea", "hurta", "escamotea")


def test_ver_como_no_ensena_un_evento_cerrado_aunque_quien_mira_vea_su_cita():
    """Un evento secreto de la bóveda, con la cita pública, revelado a Ana en la partida: quien la dirige no lo ve, y mirar como ella no se lo da."""
    w, feria = Mundo(), derive_id("ent", V, "la feria")
    w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("evento", feria)], Destinatario(tipo="personaje", id=ANA), 3)))
    s = servicio(w.almacen)
    ve = lambda quien, **sel: feria in s.abrir(V, usr(quien), Seleccion(**sel))._p.eventos  # noqa: E731
    cita, = w.almacen.nodos[(M.EVENTO, V, feria)]["evidencias"]
    assert s.abrir(V, usr("director"), Seleccion(ambito_id=P1_))._p.ve_registro(M.EVIDENCIA, cita)          # si no, no se prueba nada
    assert ve("jugador", personaje_id=ANA) and not ve("director", ambito_id=P1_)
    assert not ve("director", ver_como=ANA, ambito_id=P1_) and ve("general", ver_como=ANA, ambito_id=P1_)


def test_de_un_evento_cerrado_que_no_dice_en_que_se_apoya_no_basta_leer_su_cita():
    """Los que publicó un escritor anterior solo llevan sus citas: manda el nivel del evento."""
    w, feria = Mundo(), derive_id("ent", V, "la feria")
    clave = (M.EVENTO, V, feria)
    r = w.almacen.nodos[clave] = {k: v for k, v in w.almacen.nodos[clave].items() if k != "aportes"}
    p, g = (servicio(w.almacen).abrir(V, usr(q), Seleccion(ambito_id=P1_))._p for q in ("director", "general"))
    assert r["nivel"] == "secreto" and all(p.ve_registro(M.EVIDENCIA, i) for i in r["evidencias"])         # si no, no se prueba nada
    assert not p.muestra(M.EVENTO, r) and feria not in p.eventos and g.muestra(M.EVENTO, r) and feria in g.eventos


def test_lo_que_falta_al_ver_como_se_calcula_una_vez_y_otra_si_algo_cambia(monkeypatch):
    w, a, real, veces = con_secretos_de_arriba(), Accesos(), acceso.sin_lo_ajeno, []
    monkeypatch.setattr(acceso, "sin_lo_ajeno", lambda *x: veces.append(1) or real(*x))
    s, arriba, d = servicio(w.almacen, a), {clm("de-campana"), clm("de-raiz")}, a.cuentas[usr("director")]

    def abre():
        antes = len(veces)
        return sabe(s.abrir(V, usr("director"), Seleccion(ver_como=ANA, ambito_id=P1_))), len(veces) - antes
    assert s.perspectivas(V, usr("director"), P1_) and not veces        # ofrecer a quién mirar no lo calcula para cada uno
    sabia, n = abre()
    assert n == 1 and not arriba & sabia and abre() == (sabia, 0)
    a.cuentas[usr("director")] = Cuenta(d.usuario_id, pertenencias=d.pertenencias, permisos={R: frozenset(TODOS)})       # ahora los ve
    ahora, n = abre()
    assert n == 1 and arriba <= ahora
    a.cuentas[usr("director")] = d
    assert abre()[0] == sabia
    w.ok(w.esc.apply_revelation(revelacion(P1, [elemento("afirmacion", clm("conoce-nadie"))], Destinatario(tipo="personaje", id=ANA), 3)))
    ahora, n = abre()
    assert n == 1 and ahora == sabia | {clm("conoce-nadie")}


def test_ver_como_no_pasa_de_las_sesiones_de_quien_mira():
    w, a, c = Mundo(), Accesos(), CAMPANA.ambito_id
    w.ok(w.esc.registrar_sesion(sesion(CAMPANA, 1, compartida=True)))
    w.ok(w.esc.registrar_sesion(sesion(CAMPANA, 2, (ANA,))))
    j = a.cuentas[usr("jugador")]
    a.cuentas[usr("jugador")] = Cuenta(j.usuario_id, pertenencias=j.pertenencias, topes={**j.topes, c: 2}, personajes=j.personajes)
    a.perspectivas[ANA] = Perspectiva(ANA, P1_, {P1_: 4, c: 2})
    s = servicio(w.almacen, a)
    van = lambda quien, **sel: [int(x.titulo.split()[-1]) for x in s.abrir(V, usr(quien), Seleccion(ambito_id=c, **sel)).sesiones()]  # noqa: E731
    assert van("jugador") == van("general", ver_como=usr("jugador")) == [1] and van("jugador", personaje_id=ANA) == van("general", ver_como=ANA) == [1, 2]
    assert van("director", ver_como=usr("jugador")) == van("director", ver_como=ANA) == []
    d = a.cuentas[usr("director")]
    a.cuentas[usr("director")] = Cuenta(d.usuario_id, pertenencias=d.pertenencias, topes={**d.topes, c: 2}, permisos=d.permisos)
    assert van("director", ver_como=ANA) == van("director") == [1]                 # la 2 no se compartió, y él no dirige la campaña


def test_las_opciones_de_ver_como_son_las_de_su_partida(m):
    s = servicio(m.almacen)
    salen = lambda q: {(x.clase, x.id) for x in s.perspectivas(V, usr(q), P1_)}  # noqa: E731
    assert salen("director") == {("personaje", ANA), ("personaje", BRUNO), ("grupo", GRUPO), ("persona", usr("jugador")), ("persona", usr("general"))}
    assert ("persona", usr("director")) in salen("general")
    with pytest.raises(SinPermiso):
        s.perspectivas(V, usr("jugador"), P1_)
    for quien in ("director2", "admin", "miembro", "otra", "expulsada"):      # ni existe para ellos: no enumeran a nadie
        for ambito in (P1_, derive_id("amb", V, "no existe")):
            with pytest.raises(NoEncontrado):
                s.perspectivas(V, usr(quien), ambito)
    for quien in ("admin", "miembro"):
        with pytest.raises(SinPermiso):
            s.perspectivas(V, usr(quien), R)
