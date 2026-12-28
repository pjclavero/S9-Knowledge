"""Cuentas, sesiones, accesos persistentes y registro. Cada prueba protege una garantía (mutaciones D*)."""
from __future__ import annotations

import io
import json
import os
import sqlite3
import stat
import threading
import time

import pytest

from consultar import en_bytes, ids_de
from mundo import ANA, BRUNO, CAMPANA, EVA, LECTORES, P1_, P2_, R, SOMBRA, V, Lote, Mundo, derive_id, elemento, servicio
from ocultaciones import oculto, ocultos_en
from puesto import CASI, CLAVE, Puesto
from s9k_contrato.web import Permiso
from s9k_web import Autenticacion, Base, NoEncontrado, PeticionInvalida, SinPermiso, contrasenas, primer_administrador, textos
from s9k_web.base import ESQUEMA_VERSION, BaseNoUtilizable
from s9k_web.autenticacion import CODIGO_S
from s9k_web.directorio import EXCEPCIONAL_S
from s9k_web.errores import ConcesionPropia, CredencialesInvalidas, DemasiadosALaVez, DemasiadosIntentos, OrdenNoAplicable, SesionNoValida


@pytest.fixture(scope="module")
def m():
    return Mundo()


@pytest.fixture
def w(tmp_path, m):
    return Puesto(tmp_path, m)


# ------------------------------------------------------------- primera instalación y base
def test_la_base_solo_la_crea_el_procedimiento_y_solo_una_vez(tmp_path, monkeypatch, capsys):
    ruta = tmp_path / "web.db"
    with pytest.raises(BaseNoUtilizable):
        Base(ruta)
    assert not ruta.exists()
    monkeypatch.setattr("sys.stdin", io.StringIO(CLAVE + "\n"))
    assert primer_administrador.main([str(ruta), "Raíz"]) == 0
    assert stat.S_IMODE(ruta.stat().st_mode) == 0o600
    assert CLAVE.encode() not in ruta.read_bytes() and CLAVE not in "".join(capsys.readouterr())
    antes = ruta.read_bytes()
    monkeypatch.setattr("sys.stdin", io.StringIO("otra clave falsa larga\n"))
    assert primer_administrador.main([str(ruta), "intrusa"]) == 1
    assert ruta.read_bytes() == antes
    with pytest.raises(SystemExit):                          # la contraseña no cabe en la línea de órdenes
        primer_administrador.main([str(tmp_path / "otra.db"), "Raíz", CLAVE])


def test_una_base_vacia_danada_o_legible_por_otros_no_arranca(tmp_path):
    vacia = tmp_path / "vacia.db"
    vacia.touch(0o600)
    with pytest.raises(BaseNoUtilizable):
        Base(vacia)
    with pytest.raises(FileExistsError):                     # tampoco vuelve a abrir la primera instalación
        primer_administrador.crear(vacia, "raíz", CLAVE)
    ruta = tmp_path / "web.db"
    primer_administrador.crear(ruta, "raíz", CLAVE)
    Base(ruta)
    for otra in (int(ESQUEMA_VERSION) - 1, int(ESQUEMA_VERSION) + 1):
        with sqlite3.connect(ruta) as c:
            c.execute("UPDATE ajustes SET valor=? WHERE clave='esquema'", (str(otra),))
        with pytest.raises(BaseNoUtilizable, match=f"esquema {otra} .*usa el {ESQUEMA_VERSION}.*crea otra con s9k_web.primer_administrador"):
            Base(ruta)
    with sqlite3.connect(ruta) as c:
        c.execute("UPDATE ajustes SET valor=? WHERE clave='esquema'", (ESQUEMA_VERSION,))
    Base(ruta)
    os.chmod(ruta, 0o644)
    with pytest.raises(BaseNoUtilizable):
        Base(ruta)


@pytest.mark.coste_real
def test_contrasenas_con_scrypt():
    a = contrasenas.cifrar(CLAVE)
    assert a.startswith("scrypt$15$8$3$") and a != contrasenas.cifrar(CLAVE)
    assert contrasenas.comprobar(CLAVE, a) and not contrasenas.comprobar(CLAVE + "x", a) and not contrasenas.comprobar("", "")
    assert contrasenas.problemas("corta", "ana") and contrasenas.problemas("nombre muy largo", "Nombre muy largo")


# ------------------------------------------------------------- sesiones
def test_la_sesion_caduca_se_revoca_y_no_se_guarda(w):
    a = w.cuentas
    s = a.iniciar(" JUGADOR ", CLAVE, "x")
    assert a.persona_de(s) == w["jugador"] and s.encode() not in w.ruta.read_bytes()
    for mala in (None, "", s + "x"):
        with pytest.raises(SesionNoValida):
            a.persona_de(mala)
    a.cerrar(s)
    with pytest.raises(SesionNoValida):
        a.persona_de(s)
    s = a.iniciar("jugador", CLAVE, "x")
    w.ahora += 3601                                           # inactiva
    with pytest.raises(SesionNoValida):
        a.persona_de(s)
    s = a.iniciar("jugador", CLAVE, "x")
    for _ in range(12):                                       # activa, pero con más de 12 horas
        w.ahora += 3500
        ultima = w.ahora
        try:
            a.persona_de(s)
        except SesionNoValida:
            pytest.fail(f"caducó antes de tiempo: {ultima}")
    w.ahora += 3500
    with pytest.raises(SesionNoValida):
        a.persona_de(s)


def test_una_pagina_que_se_actualiza_sola_no_alarga_la_sesion(w):
    a = w.cuentas
    s, otra = a.iniciar("jugador", CLAVE, "x"), a.iniciar("jugador", CLAVE, "x")
    for _ in range(3):
        w.ahora += 1000
        assert a.persona_de(s, pasiva=True) == a.persona_de(otra) == w["jugador"]
    w.ahora += 601                                            # una hora desde el último uso de verdad
    with pytest.raises(SesionNoValida):
        a.persona_de(s, pasiva=True)
    assert a.persona_de(otra, pasiva="1") == w["jugador"]     # un texto de la petición no la hace pasiva
    w.ahora += 3500
    assert a.persona_de(otra, pasiva=True) == w["jugador"]
    a.cerrar(otra)
    with pytest.raises(SesionNoValida):
        a.persona_de(otra, pasiva=True)


def test_cambiar_la_contrasena_o_desactivar_cierra_las_sesiones(w):
    a = w.cuentas
    s = a.iniciar("jugador", CLAVE, "x")
    with pytest.raises(CredencialesInvalidas):
        a.cambiar_contrasena(w["jugador"], "no es la actual", "otra clave falsa larga", "x")
    a.cambiar_contrasena(w["jugador"], CLAVE, "otra clave falsa larga", "x")
    with pytest.raises(SesionNoValida):
        a.persona_de(s)
    s = a.iniciar("jugador", "otra clave falsa larga", "x")
    a.cambiar_cuenta(w.raiz, w["jugador"], "m", activa=False)
    with pytest.raises(SesionNoValida):
        a.persona_de(s)
    a.cambiar_cuenta(w.raiz, w["jugador"], "m", activa=True)
    with pytest.raises(SesionNoValida):                       # reactivarla no revive la sesión
        a.persona_de(s)
    s = a.iniciar("jugador", "otra clave falsa larga", "x")
    with w.base.cambiar() as c:                               # desactivada directamente en la base
        c.execute("UPDATE personas SET activa=0 WHERE persona_id=?", (w["jugador"],))
    with pytest.raises(SesionNoValida):
        a.persona_de(s)
    with pytest.raises(NoEncontrado):                         # y deja de leer aunque alguien conserve su id
        w.abrir("jugador")


def fallar(w, nombre, origen, veces=1):
    res = []
    for _ in range(veces):
        with pytest.raises((CredencialesInvalidas, DemasiadosIntentos)) as e:
            w.cuentas.iniciar(nombre, "clave equivocada", origen)
        res.append((type(e.value), str(e.value)))
    return res


def test_el_freno_no_distingue_cuentas_que_no_existen_y_crece(w):
    a, b = fallar(w, "jugador", "x", 6), fallar(w, "no existe", "y", 6)
    assert a == b and [t is DemasiadosIntentos for t, _ in a] == [False] * 5 + [True]
    with pytest.raises(DemasiadosIntentos):                   # desde donde se falla, ni con la buena hasta que pase el plazo
        w.cuentas.iniciar("jugador", CLAVE, "x")
    w.ahora += 31
    assert [t is DemasiadosIntentos for t, _ in fallar(w, "jugador", "x", 2)] == [False, True]
    w.ahora += 31                                             # el segundo plazo es el doble
    assert fallar(w, "jugador", "x")[0][0] is DemasiadosIntentos
    w.ahora += 30
    assert w.cuentas.iniciar("jugador", CLAVE, "x") and fallar(w, "jugador", "x")[0][0] is CredencialesInvalidas


def test_nadie_deja_fuera_a_otra_persona_fallando_con_su_nombre(w, monkeypatch):
    monkeypatch.setattr("s9k_web.autenticacion.TOPE_GLOBAL", 20)
    for i in range(8):
        fallar(w, "raíz", f"atacante{i}", 5)
    assert w.cuentas.iniciar("raíz", CLAVE, "su casa")
    assert fallar(w, "otro nombre", "atacante0")[0][0] is DemasiadosIntentos      # con el tope global, quien ya falló espera
    w.ahora += 61
    assert fallar(w, "otro nombre", "atacante0")[0][0] is CredencialesInvalidas


def test_en_ipv6_cuenta_la_red_entera(w):
    for i in range(5):
        fallar(w, "jugador", f"2001:db8:0:1::{i + 1}")
    assert fallar(w, "jugador", "2001:db8:0:1::ffff")[0][0] is DemasiadosIntentos
    assert fallar(w, "jugador", "2001:db8:0:2::1")[0][0] is CredencialesInvalidas


def test_un_intento_frenado_consta_una_vez_por_minuto(w):
    fallar(w, "jugador", "x", 5)
    antes = len(w.registro())
    fallar(w, "jugador", "x", 10)
    x, = w.registro()[antes:]
    assert (x["accion"], x["resultado"], x["persona_id"]) == ("inicio_de_sesion", "frenada", w["jugador"])


def test_un_restablecimiento_gana_a_un_cambio_en_curso(w, monkeypatch):
    real, codigos = w.cuentas._verificar, []

    def verificar(*a):
        p = real(*a)
        codigos.append(w.cuentas.restablecer_contrasena(w.raiz, w["jugador"], "m").codigo)
        return p
    monkeypatch.setattr(w.cuentas, "_verificar", verificar)
    with pytest.raises(CredencialesInvalidas):
        w.cuentas.cambiar_contrasena(w["jugador"], CLAVE, "la de quien tenía la vieja", "x")
    monkeypatch.setattr(w.cuentas, "_verificar", real)
    w.cuentas.canjear_codigo("jugador", codigos[0], "la que pone con el código", "y")
    assert w.cuentas.iniciar("jugador", "la que pone con el código", "y")


# ------------------------------------------------------------- códigos de un solo uso
def test_restablecer_da_un_codigo_que_vale_una_vez_y_se_lo_dice_a_la_persona(w):
    c, j, nueva = w.cuentas, w["jugador"], "otra clave falsa larga"
    abierta = c.iniciar("jugador", CLAVE, "x")
    x = c.restablecer_contrasena(w.raiz, j, "la ha olvidado")
    with pytest.raises(SesionNoValida):
        c.persona_de(abierta)
    for no_vale in (CLAVE, x.codigo):                         # ni la anterior, que podía tenerla otro, ni el código para entrar
        with pytest.raises(CredencialesInvalidas):
            c.iniciar("jugador", no_vale, "x")
    with sqlite3.connect(w.ruta) as b:
        assert x.codigo not in "".join(b.iterdump()) and x.codigo not in repr(x)
    canjear = lambda nombre="jugador", codigo=x.codigo: c.canjear_codigo(nombre, codigo, nueva, "y")  # noqa: E731
    for mal in (dict(nombre="directora"), dict(nombre="no existe"), dict(codigo="otro")):
        with pytest.raises(CredencialesInvalidas):
            canjear(**mal)
    assert canjear() is None and w.registro()[-1]["accion"] == "canjear_codigo"          # no inicia sesión
    with pytest.raises(CredencialesInvalidas):
        canjear()
    assert c.iniciar("jugador", nueva, "z")
    avisos = [(a.accion, a.por) for a in c.avisos_de_cuenta(j)]
    assert avisos[:2] == [("canjear_codigo", None), ("restablecer_contrasena", "raíz")]
    assert "restablecer_contrasena" not in {a.accion for a in c.avisos_de_cuenta(w["directora"])}
    with pytest.raises(OrdenNoAplicable):                     # la propia se cambia sabiendo la actual
        c.restablecer_contrasena(w.raiz, w.raiz, "m")


def test_un_codigo_caduca_lo_anula_el_siguiente_y_no_vale_en_una_cuenta_cerrada(w):
    c, j = w.cuentas, w["jugador"]
    canjear = lambda x: c.canjear_codigo("jugador", x.codigo, CLAVE, "y")  # noqa: E731
    viejo, bueno = c.restablecer_contrasena(w.raiz, j, "m"), c.restablecer_contrasena(w.raiz, j, "m")
    with pytest.raises(CredencialesInvalidas):
        canjear(viejo)
    c.cambiar_cuenta(w.raiz, j, "m", activa=False)
    with pytest.raises(CredencialesInvalidas):
        canjear(bueno)
    c.cambiar_cuenta(w.raiz, j, "m", activa=True)
    w.ahora += CODIGO_S
    with pytest.raises(CredencialesInvalidas):
        canjear(bueno)
    canjear(c.restablecer_contrasena(w.raiz, j, "m"))


def test_probar_codigos_se_frena_como_probar_contrasenas(w):
    x = w.cuentas.restablecer_contrasena(w.raiz, w["jugador"], "m")
    for _ in range(5):
        with pytest.raises(CredencialesInvalidas):
            w.cuentas.canjear_codigo("jugador", "otro", CLAVE, "y")
    with pytest.raises(DemasiadosIntentos):
        w.cuentas.canjear_codigo("jugador", x.codigo, CLAVE, "y")


def test_consultar_la_sesion_no_escribe_cada_vez(w, monkeypatch):
    s, escrituras, real = w.cuentas.iniciar("jugador", CLAVE, "x"), [], w.base.cambiar
    monkeypatch.setattr(w.base, "cambiar", lambda: escrituras.append(1) or real())
    for _ in range(5):
        w.cuentas.persona_de(s)
    assert not escrituras
    w.ahora += 60
    for _ in range(5):
        w.cuentas.persona_de(s)
    assert len(escrituras) == 1


def test_el_limite_por_origen_frena_probar_muchos_nombres(w):
    for i in range(30):
        assert fallar(w, f"nombre{i}", "mismo origen")[0][0] is CredencialesInvalidas
    with pytest.raises(DemasiadosIntentos):
        w.cuentas.iniciar("jugador", CLAVE, "mismo origen")
    assert w.cuentas.iniciar("jugador", CLAVE, "otro origen")


def test_una_cuenta_inexistente_cuesta_lo_mismo(w, monkeypatch):
    llamadas = []
    monkeypatch.setattr(contrasenas, "comprobar", lambda c, g: llamadas.append(g) or False)
    for n in ("jugador", "no existe"):
        with pytest.raises(CredencialesInvalidas):
            w.cuentas.iniciar(n, "clave equivocada", "x")
    assert len(llamadas) == 2 and all(g.startswith("scrypt$") for g in llamadas)


def esperar_cola(t, n):
    fin = time.monotonic() + 5
    while len(t._espera) != n and time.monotonic() < fin:
        time.sleep(0.001)
    assert len(t._espera) == n


def test_los_calculos_se_atienden_por_orden_y_la_cola_es_corta():
    t, orden = contrasenas._Turnos(1, 2, 5.0), []

    def uno(i):
        with t:
            orden.append(i)
    hilos = [threading.Thread(target=uno, args=(i,), daemon=True) for i in range(2)]
    with t:
        for n, h in enumerate(hilos):
            h.start()
            esperar_cola(t, n + 1)
        antes = time.monotonic()
        with pytest.raises(DemasiadosALaVez):                 # no cabe: se dice ya
            uno(2)
        assert time.monotonic() - antes < 2
    for h in hilos:
        h.join(5)
    assert orden == [0, 1]


def test_nadie_espera_mas_que_el_plazo_ni_se_pierde_su_turno():
    t = contrasenas._Turnos(1, 2, 0.05)
    with t:
        antes = time.monotonic()
        with pytest.raises(DemasiadosALaVez):
            t.__enter__()
        assert time.monotonic() - antes < 1.5 and not t._espera
    with t:
        assert t._libres == 0
    assert t._libres == 1


def test_no_haber_podido_comprobarla_no_cuenta_como_fallo(w, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(contrasenas, "_TURNOS", contrasenas._Turnos(0, 0, 0.0))
        for _ in range(20):
            for nombre in ("jugador", "no existe"):           # la misma respuesta
                with pytest.raises(DemasiadosALaVez):
                    w.cuentas.iniciar(nombre, CLAVE, "x")
    assert w.cuentas.iniciar("jugador", CLAVE, "x")


def test_las_cuentas_las_gestiona_quien_administra_el_sistema(w):
    a = w.cuentas
    for f in (lambda q: a.crear_cuenta(q, "nueva", "m"), lambda q: a.cuentas(q), lambda q: a.cambiar_cuenta(q, w["jugador"], "m", sistema=True),
              lambda q: a.restablecer_contrasena(q, w["jugador"], "m"),
              lambda q: w.accesos.fijar_acceso(q, V, w["ajena"], True, "m"), lambda q: w.accesos.publicar_boveda(q, V, True, "m", CLAVE, "x")):
        for q in ("administradora", "general"):
            with pytest.raises(SinPermiso):
                f(w[q])
    with pytest.raises(OrdenNoAplicable):                     # nunca se queda sin nadie
        a.cambiar_cuenta(w.raiz, w.raiz, "m", sistema=False)
    assert len(a.cuentas(w.raiz)) == 7


def test_las_ordenes_sobre_accesos_y_cuentas_dicen_por_que(w):
    a, c, j, d = w.accesos, w.cuentas, w["jugador"], w["directora"]
    ordenes = {
        "crear_cuenta": lambda m: c.crear_cuenta(w.raiz, "nueva", m), "cambiar_cuenta": lambda m: c.cambiar_cuenta(w.raiz, j, m, activa=True),
        "restablecer_contrasena": lambda m: c.restablecer_contrasena(w.raiz, j, m),
        "publicar_boveda": lambda m: a.publicar_boveda(w.raiz, V, True, m, CLAVE, "x"), "fijar_acceso": lambda m: a.fijar_acceso(w.raiz, V, w["ajena"], True, m),
        "fijar_permisos": lambda m: a.fijar_permisos(w.raiz, V, j, P1_, [], m), "fijar_pertenencia": lambda m: a.fijar_pertenencia(d, V, j, P1_, True, m),
        "registrar_personaje": lambda m: a.registrar_personaje(d, V, BRUNO, P1_, m), "vincular": lambda m: a.vincular(d, V, j, BRUNO, P1_, True, m),
        "fijar_tope": lambda m: a.fijar_tope(d, V, j, P1_, 3, m)}
    antes = len(w.registro())
    for f in ordenes.values():
        for malo in (None, "", "  ", "x" * 501):
            with pytest.raises(PeticionInvalida):
                f(malo)
    assert len(w.registro()) == antes
    for accion, f in ordenes.items():
        f(f" por {accion} {oculto()} ")
        x = w.registro()[-1]
        assert (x["accion"], json.loads(x["detalle"])["motivo"]) == (accion, f"por {accion} {oculto()}")
    assert not ocultos_en(str(a.registro(w.raiz, V, P1_)))                   # administrar no abre contenido, y el motivo puede contarlo
    c.canjear_codigo("jugador", c.restablecer_contrasena(w.raiz, j, "m").codigo, "otra clave falsa larga", "x")
    c.cambiar_contrasena(j, "otra clave falsa larga", CLAVE, "x")                  # la propia, sin motivo
    assert "motivo" not in w.registro()[-1]["detalle"]


# ------------------------------------------------------------- directorio
def test_el_directorio_persistente_da_la_misma_lectura_que_el_de_prueba(w, m):
    """La propiedad de no interferencia se probó con `Accesos`; con la base, las respuestas son las mismas."""
    w.accesos.publicar_boveda(w.raiz, V, True, "m", CLAVE, "x")
    ids = ids_de(m.almacen)
    for papel, quien, sel in (("directora de P1", "directora", dict(ambito_id=P1_)), ("ana", "jugador", dict(personaje_id=ANA)),
                              ("jugador sin personaje", "jugador", dict(ambito_id=P1_)), ("administradora", "administradora", {}),
                              ("directora de P2", "directora2", dict(ambito_id=P2_)), ("anónimo", None, {})):
        usuario, s, _ = LECTORES[papel]
        assert en_bytes(w.abrir(quien, **sel), ids) == en_bytes(servicio(m.almacen).abrir(V, usuario, s), ids), papel


def test_retirar_un_acceso_vale_desde_la_consulta_siguiente(w):
    assert w.abrir("jugador", personaje_id=ANA)
    w.accesos.vincular(w["directora"], V, w["jugador"], ANA, P1_, False, "m")
    with pytest.raises(NoEncontrado):
        w.abrir("jugador", personaje_id=ANA)
    w.accesos.fijar_acceso(w.raiz, V, w["directora"], False, "m")
    w.accesos.fijar_acceso(w.raiz, V, w["directora"], True, "m")   # volver no recupera lo que tenía
    with pytest.raises(NoEncontrado):
        w.abrir("directora", ambito_id=P1_)


def test_cada_cual_gestiona_su_ambito_y_no_averigua_nada(w):
    a = w.accesos
    ajeno = "amb:" + V + ":" + "0" * 32
    ordenes = (lambda q, x: a.fijar_permisos(q, V, w["jugador"], x, CASI, "m"), lambda q, x: a.fijar_pertenencia(q, V, w["jugador"], x, True, "m"),
               lambda q, x: a.fijar_tope(q, V, w["jugador"], x, 9, "m"), lambda q, x: a.registrar_personaje(q, V, BRUNO, x, "m"),
               lambda q, x: a.vincular(q, V, w["jugador"], BRUNO, x, True, "m"), lambda q, x: a.miembros(q, V, x), lambda q, x: a.registro(q, V, x))
    antes = w.registro()
    for f in ordenes:
        for x in (P1_, ajeno):
            with pytest.raises(SinPermiso):
                f(w["jugador"], x)
            with pytest.raises((NoEncontrado, SinPermiso)) as e:
                f(w["directora2"], x)
            if x == P1_:
                de_verdad = type(e.value)
        assert type(e.value) is de_verdad                     # ámbito ajeno e inexistente, igual
    assert w.registro() == antes
    with pytest.raises(SinPermiso):                           # dirigir no reparte permisos
        a.fijar_permisos(w["directora"], V, w["directora"], P1_, ["administrar"], "m")
    with pytest.raises(NoEncontrado):                         # un personaje que quien lo registra no ve
        a.registrar_personaje(w["directora"], V, SOMBRA, P1_, "m")
    with pytest.raises(NoEncontrado):                         # ni uno registrado en otra partida
        a.vincular(w["general"], V, w["jugador"], ANA, P2_, True, "m")
    with pytest.raises(NoEncontrado):                         # ni dice que ya lo es de otra partida
        a.registrar_personaje(w["directora2"], V, ANA, P2_, "m")
    with pytest.raises(PeticionInvalida):
        a.fijar_permisos(w["administradora"], V, w["jugador"], P1_, ["todo"], "m")


def test_quien_administra_no_se_concede_contenido(w):
    """Ni por permisos, pertenencia, personaje o tope. A otra persona sí, y consta; donde ya dirige no gana nada."""
    a, q, d = w.accesos, w["administradora"], w["directora"]
    a.vincular(w.raiz, V, q, BRUNO, P1_, True, "m")            # se lo da otra persona
    antes, registro = w.directorio.cuenta(V, q), w.registro()
    for f in (*(lambda p=p: a.fijar_permisos(q, V, q, P1_, [p.value], "m") for p in Permiso if p != Permiso.administrar),
              lambda: a.fijar_permisos(q, V, q, R, ["administrar", "ver_secreto"], "m"),
              lambda: a.fijar_pertenencia(q, V, q, P1_, True, "m"), lambda: a.vincular(q, V, q, ANA, P1_, True, "m"),
              lambda: a.fijar_tope(q, V, q, P1_, 0, "m"), lambda: a.fijar_tope(q, V, BRUNO, P1_, 7, "m", personaje_de=P1_),
              lambda: a.fijar_acceso(w.raiz, V, w.raiz, True, "m")):
        with pytest.raises(ConcesionPropia):
            f()
    assert w.directorio.cuenta(V, q) == antes and w.directorio.cuenta(V, w.raiz) is None and w.registro() == registro
    a.fijar_tope(q, V, BRUNO, P1_, 5, "m", personaje_de=P1_)   # quitarse, sí
    a.fijar_pertenencia(d, V, d, P1_, True, "m")
    a.vincular(d, V, d, BRUNO, P1_, True, "m")
    a.fijar_tope(d, V, d, P1_, 9, "m")
    a.fijar_permisos(q, V, w["jugador"], P1_, ["dirigir"], "m")


def test_que_tiene_una_persona_lo_ve_quien_administra_y_solo_lo_suyo(w):
    a, j = w.accesos, w["jugador"]
    x, = a.accesos_de(w["administradora"], j)
    p1, = [y for y in x.ambitos if y.ambito.ambito_id == P1_]
    assert (x.vault_id, p1.permisos, p1.pertenece, p1.tope) == (V, [], True, 4) and P2_ in {y.ambito.ambito_id for y in x.ambitos}
    assert a.accesos_de(w.raiz, j) == [x] and a.accesos_de(w.raiz, w["ajena"]) == []
    a.fijar_acceso(w.raiz, V, w["ajena"], True, "m")           # una cuenta nueva puede recibir ya lo demás
    a.fijar_permisos(w.raiz, V, w["ajena"], P1_, ["administrar"], "m")
    assert [y.ambito.ambito_id for y in a.accesos_de(w["ajena"], j)[0].ambitos] == [P1_]
    for quien in ("jugador", "directora"):
        for de in (j, "no existe"):
            with pytest.raises(SinPermiso):
                a.accesos_de(w[quien], de)
    a.fijar_acceso(w.raiz, V, j, False, "m")
    for de in (j, "no existe"):
        with pytest.raises(NoEncontrado):
            a.accesos_de(w["administradora"], de)


def test_las_bovedas_de_una_persona_son_las_suyas_y_las_publicas(w):
    d, otra = w.directorio, "otra-boveda"
    assert d.bovedas_de(w["jugador"]) == [V] and d.bovedas_de(w["ajena"]) == d.bovedas_de(None) == []
    w.accesos.publicar_boveda(w.raiz, otra, True, "m", CLAVE, "x")
    assert d.bovedas_de(w["jugador"]) == sorted([V, otra]) and d.bovedas_de(None) == [otra]
    w.cuentas.cambiar_cuenta(w.raiz, w["jugador"], "m", activa=False)
    assert d.bovedas_de(w["jugador"]) == [otra]


def test_hacer_publica_una_boveda_pide_la_contrasena_y_se_dice_a_quien_dirige_en_ella(w):
    a, d = w.accesos, w.directorio
    for clave in (None, "equivocada del todo"):
        with pytest.raises((PeticionInvalida, CredencialesInvalidas)):
            a.publicar_boveda(w.raiz, V, True, "m", clave, "x")
        assert not d.es_publica(V)
    a.publicar_boveda(w.raiz, V, True, "para enseñarla", CLAVE, "x")
    assert d.es_publica(V) and a.registro(w["administradora"], V, R)[0]["accion"] == a.registro(w.raiz)[0]["accion"] == "publicar_boveda"
    aviso = lambda q: [(x.accion, x.vault_id, x.por) for x in w.cuentas.avisos_de_cuenta(w[q]) if x.vault_id]  # noqa: E731
    for q in ("general", "directora", "directora2"):
        assert aviso(q) == [("publicar_boveda", V, "raíz")]
    assert aviso("jugador") == aviso("administradora") == aviso("ajena") == []
    a.publicar_boveda(w.raiz, V, False, "m")                   # cerrarla no espera a ninguna contraseña
    assert not d.es_publica(V) and aviso("general")[0][0] == "dejar_de_publicar_boveda"


@pytest.mark.parametrize("orden", ["excepcional", "publicar"])
def test_la_contrasena_tiene_que_seguir_valiendo_cuando_se_aplica_la_orden(w, monkeypatch, orden):
    a, real = w.accesos, w.accesos._cuentas.reautenticar

    def entretanto(*x):
        p = real(*x)
        w.cuentas.cambiar_contrasena(w.raiz, CLAVE, "otra clave falsa larga", "y")
        return p
    monkeypatch.setattr(a._cuentas, "reautenticar", entretanto)
    with pytest.raises(CredencialesInvalidas):
        a.publicar_boveda(w.raiz, V, True, "m", CLAVE, "x") if orden == "publicar" else a.abrir_excepcional(w.raiz, V, P1_, "m", 60, CLAVE, "x")
    assert not w.directorio.es_publica(V) and not a.excepcionales(w["directora"], V, P1_)


# ------------------------------------------------------------- acceso excepcional
def clm(clave):
    return derive_id("clm", V, clave)


def test_el_acceso_excepcional_se_pide_con_contrasena_motivo_y_plazo(w):
    a, q = w.accesos, w["administradora"]
    pide = lambda quien=q, amb=P1_, motivo="m", s=60, clave=CLAVE: a.abrir_excepcional(quien, V, amb, motivo, s, clave, "x")  # noqa: E731
    for mal, clase in ((dict(motivo=" "), PeticionInvalida), (dict(s=0), PeticionInvalida), (dict(s=EXCEPCIONAL_S + 1), PeticionInvalida),
                       (dict(s=None), PeticionInvalida), (dict(clave="equivocada del todo"), CredencialesInvalidas),
                       (dict(quien=w["jugador"]), SinPermiso), (dict(quien=w["directora"]), SinPermiso),
                       (dict(amb=derive_id("amb", V, "no existe")), NoEncontrado)):
        with pytest.raises(clase):
            pide(**mal)
    with pytest.raises(NoEncontrado):
        w.abrir("administradora", ambito_id=P1_, excepcional=True)
    assert pide(s=EXCEPCIONAL_S).caduca == w.ahora + EXCEPCIONAL_S


def test_el_acceso_excepcional_lee_su_ambito_y_nada_mas(w):
    a, q = w.accesos, w["administradora"]
    a.abrir_excepcional(q, V, P1_, "se ha roto una ficha", 600, CLAVE, "x")
    v = w.abrir("administradora", ambito_id=P1_, excepcional=True)
    assert {clm("traicion"), clm("rumor")} <= set(v._p.afirmaciones) and clm("conoce-nadie") not in v._p.afirmaciones      # por clasificar
    assert v.advertencia_es == textos.EXCEPCIONAL
    assert SOMBRA not in v._p.entidades and "Marta" not in v.exportar().decode() and [x.ambito_id for x in v.ambitos()] == [P1_]
    ultimo = w.registro()[-1]
    assert (ultimo["accion"], ultimo["persona_id"], ultimo["ambito_id"]) == ("leer_excepcional", q, P1_)
    for quien, sel in (("administradora", dict(ambito_id=P1_)), ("administradora", dict(ambito_id=P2_, excepcional=True)),
                       ("administradora", dict(ambito_id=R, excepcional=True)), ("jugador", dict(ambito_id=P1_, excepcional=True))):
        with pytest.raises(NoEncontrado):                     # sin pedirlo, en otro ámbito u otra persona, nada
            w.abrir(quien, **sel)
    for sel in (dict(excepcional=True), dict(ambito_id=P1_, ver_como=ANA, excepcional=True), dict(ambito_id=P1_, excepcional=1)):
        with pytest.raises(PeticionInvalida):
            w.abrir("administradora", **sel)
    with pytest.raises((NoEncontrado, SinPermiso)):           # no sirve para dar órdenes
        w.ordenes.clasificar(q, V, P1_, elemento("afirmacion", clm("rumor")), "general", "m")
    a.abrir_excepcional(w.raiz, V, P1_, "m", 600, CLAVE, "x")  # sin ser de la bóveda
    assert w.abrir(w.raiz, ambito_id=P1_, excepcional=True)
    with pytest.raises(NoEncontrado):
        w.abrir(w.raiz)


def test_el_acceso_excepcional_a_una_partida_no_da_nada_de_su_campana(tmp_path):
    w, texto = Puesto(tmp_path, Mundo()), f"Ana escribe a {oculto()}"
    l = Lote("campana", ambito=CAMPANA, nivel="campana", doc="campana")
    l.afirma(l.referir(ANA), "escribe", oculto(), l.frase(texto), clave="de-campana")
    w.mundo.lote(l)
    w.accesos.abrir_excepcional(w.raiz, V, P1_, "m", 60, CLAVE, "x")
    assert texto in w.abrir("jugador", ambito_id=P1_).exportar().decode()
    v = w.abrir(w.raiz, ambito_id=P1_, excepcional=True)
    assert not ocultos_en(v.exportar().decode()) and clm("traicion") in v._p.afirmaciones


def test_el_acceso_excepcional_se_acaba(w):
    a, q = w.accesos, w["administradora"]
    abre = lambda: a.abrir_excepcional(q, V, P1_, "por Bruno", 600, CLAVE, "x").excepcional_id  # noqa: E731
    lee = lambda: w.abrir("administradora", ambito_id=P1_, excepcional=True)  # noqa: E731

    def acabado():
        with pytest.raises(NoEncontrado):
            lee()
    x = abre()
    assert lee() and [(e.persona, e.motivo) for e in a.excepcionales(w["directora"], V, P1_)] == [("administradora", "por Bruno")]
    assert [e.motivo for e in a.excepcionales(w.raiz, V, P1_)] == [None]                   # el motivo puede contar algo
    for quien in ("jugador", "directora2"):
        with pytest.raises(NoEncontrado):
            a.revocar_excepcional(w[quien], x, "m")
    a.revocar_excepcional(w["directora"], x, "ya está")
    acabado()
    assert w.registro()[-1]["accion"] == "revocar_excepcional" and not a.excepcionales(w["directora"], V, P1_)
    with pytest.raises(OrdenNoAplicable):
        a.revocar_excepcional(q, x, "m")
    abre()
    w.ahora += 600
    acabado()
    abre()
    a.fijar_permisos(w.raiz, V, q, R, [], "m")                 # deja de administrar
    acabado()
    a.fijar_permisos(w.raiz, V, q, R, ["administrar"], "m")
    acabado()
    abre()
    w.cuentas.restablecer_contrasena(w.raiz, q, "m")
    acabado()


def test_administrar_ve_personas_pero_no_personajes(w):
    de = lambda q: {x["nombre"]: x for x in w.accesos.miembros(q, V, P1_)}  # noqa: E731
    assert de(w["directora"])["jugador"]["personajes"] == [ANA] and de(w["directora"])["jugador"]["tope"] == 4
    assert de(w["administradora"])["jugador"]["personajes"] is None and de(w.raiz)["jugador"]["personajes"] is None


# ------------------------------------------------------------- registro
def test_ver_como_queda_registrado_o_no_se_abre(w):
    q = w.abrir("directora", ver_como=BRUNO)
    ultimo = w.registro()[-1]
    assert q and (ultimo["accion"], ultimo["persona_id"], ultimo["objeto"], ultimo["ambito_id"]) == ("ver_como", w["directora"], BRUNO, P1_)
    with sqlite3.connect(w.ruta) as c:
        c.execute("CREATE TRIGGER llena BEFORE INSERT ON registro BEGIN SELECT RAISE(ABORT, 'sin sitio'); END")
    with pytest.raises(sqlite3.DatabaseError):
        w.abrir("directora", ver_como=BRUNO)
    with pytest.raises(sqlite3.DatabaseError):                # ni se cambia un acceso sin dejar constancia
        w.accesos.fijar_tope(w["directora"], V, w["jugador"], P1_, 1, "m")
    assert w.directorio.cuenta(V, w["jugador"]).topes == {P1_: 4}


@pytest.mark.parametrize("sql", ["UPDATE registro SET persona_id=NULL", "DELETE FROM registro",
                                 "INSERT OR REPLACE INTO registro (n, instante, accion, resultado) VALUES (1, 0, 'x', 'x')"])
def test_el_registro_solo_se_anade(w, sql):
    antes = w.registro()
    with pytest.raises(sqlite3.IntegrityError), w.base.cambiar() as c:
        c.execute(sql)
    assert w.registro() == antes and Autenticacion(w.base).cuentas(w.raiz)


def test_el_registro_no_abre_contenido_a_quien_administra(w):
    w.abrir("directora", ver_como=BRUNO)
    del_admin = w.accesos.registro(w["administradora"], V, P1_)
    assert any(x["accion"] == "ver_como" and x["persona"] == "directora" for x in del_admin)
    assert all(x["objeto"] is None for x in del_admin if x["persona"] != "administradora")
    assert BRUNO not in str(del_admin) and EVA not in str(del_admin)
    with pytest.raises(SinPermiso):
        w.accesos.registro(w["administradora"])


def test_quien_administra_el_sistema_ve_tambien_a_quien_se_dio_acceso(w):
    w.accesos.fijar_acceso(w.raiz, V, w["ajena"], True, "m")
    x = w.accesos.registro(w.raiz)[0]
    assert (x["accion"], x["persona"], x["vault_id"], x["objeto"]) == ("fijar_acceso", "raíz", V, w["ajena"])
    assert {"crear_cuenta", "canjear_codigo", "primer_administrador"} <= {x["accion"] for x in w.accesos.registro(w.raiz, limite=500)}
