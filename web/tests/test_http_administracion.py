"""Administrar desde la web: la cola, los proveedores de IA, las conexiones y el registro. Las reglas de cada uno están en sus propias
pruebas; aquí, que las pantallas las cumplen, que no enseñan de más y que una credencial escrita no vuelve a salir."""
from __future__ import annotations

import asyncio
import json
import re
import threading
from datetime import timedelta
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from http_cliente import ORIGEN, a_la_vista, campos, montar
from mundo import P1_, R, T, V, Mundo, derive_id
from ocultaciones import COMPRA, cuaderno, ocultar_pasaje, oculto, ocultos_en
from puesto import CASI, CLAVE, Puesto
from s9k_contrato.ejecucion import JobState
from s9k_integracion.errores import SubidaPudoSustituir, SubidaRechazada, SubidaSinConfirmar
from s9k_integracion.escritor import modelo as M
from s9k_integracion.origenes import AdministracionOrigenes
from s9k_web import AdministracionAccesos, salud, textos
from s9k_web.errores import DemasiadoLento, NoDisponible, SinPermiso
from s9k_web.http import aplicacion, etiquetas, rutas_cola, sesion
from test_http_lectura import dentro

B = f"/bovedas/{V}"
COLA, PROVEEDORES, CONEXIONES = "/administracion/cola", "/administracion/proveedores", "/administracion/conexiones"
SECRETA = "clave-que-no-debe-volver"


@pytest.fixture
def w(tmp_path):
    return Puesto(tmp_path, Mundo())


def con_la_cola_en_marcha(w) -> None:
    """Uno a medio leer, uno que ha fallado, uno a medias que espera una decisión y otro que espera a que se quite la pausa."""
    for n in ("a medio leer", "ilegible", "a medias"):
        w.fichero(f"cola/{n}.txt", n)
    w.pasadas()
    suyos = {t["ruta"].split("/")[-1][:-4]: t for t in (w.cola.reclamar("prueba") for _ in range(3))}
    for n, total, hechos, fallidos in (("a medio leer", 40, 12, 0), ("a medias", 9, 7, 2)):
        t = suyos[n]
        ids = [derive_id("chk", V, t["document_id"], str(i)) for i in range(total)]
        w.cola.anotar(t["job_id"], t["bloqueado_por"], chunking_version="1", fragmentos_total=total, etapa="extrayendo", fallidos_json=json.dumps(ids[hechos:hechos + fallidos]))
        w.cola.confirmar_fragmentos(t["job_id"], V, t["document_id"], t["source_hash"], "1", ids[:hechos])
    for n, estado, codigo, dicho in (("ilegible", JobState.fallido, "formato_no_soportado", "No se reconoce el formato del fichero"),
                                     ("a medias", JobState.parcial, "respuesta_no_valida", "El modelo no contestó algo que se pudiera usar en 2 fragmentos")):
        t = suyos[n]
        w.cola.terminar(t["job_id"], t["bloqueado_por"], estado, requiere_decision=estado == JobState.parcial,
                        incidencias=[{"code": codigo, "message_es": dicho, "retryable": estado == JobState.parcial}])
    w.fichero("cola/espera.txt", "espera")
    w.pasadas()
    w.cola.pausar(autor="general", motivo="se está ordenando la carpeta", vault_id=V)


def test_el_procesamiento_ensena_el_avance_y_dice_si_algo_se_mueve(w):
    g = dentro(montar(w), "general")
    vivo = lambda: re.search('id="vivo" data-en-marcha="([a-z]+)"', g.ver(f"{B}/procesamiento").texto)[1]  # noqa: E731
    assert vivo() == "no"
    con_la_cola_en_marcha(w)
    p = g.ver(f"{B}/procesamiento").texto
    leido = " ".join(a_la_vista(p).split())
    assert "12 de 40 fragmentos" in leido and "7 de 9 fragmentos, 2 con fallo" in leido and "Parado: espera una decisión" in leido and vivo() == "si"
    assert "La cola está en pausa" in leido and "procesamiento.js" in p
    leido = " ".join(a_la_vista(g.ver(f"{B}/incidencias").texto).split())
    assert "Formato no soportado" in leido and "Respuesta no válida" in leido and "2 en total" in leido
    en_curso = next(t for t in w.cola.trabajos() if t["estado"] == "ejecutando")
    w.cola.terminar(en_curso["job_id"], en_curso["bloqueado_por"], JobState.parcial, requiere_decision=True)
    assert vivo() == "no"                                      # lo que queda espera a que se quite la pausa
    w.cola.quitar_pausa(autor="general", motivo="m", vault_id=V)
    assert vivo() == "si"


def test_el_estado_dice_que_se_ha_parado_y_desde_cuando(w, monkeypatch):
    app, ruta = montar(w), "/administracion/estado"
    raiz = dentro(app, "raíz")
    lee = lambda: " ".join(a_la_vista(raiz.ver(ruta).texto).split())  # noqa: E731

    def hace_una_hora() -> None:
        with w.lector._con() as c:
            c.execute("UPDATE ultima_pasada SET acabada = acabada - 3600")
    assert "Nunca ha dado señales" in lee() and dentro(app, "general").ver(ruta).estado == 403
    w.fichero("largo.txt")
    w.pasadas()
    assert "En marcha." in lee() and "sin nada a medio leer" in lee() and "Se puede leer." in lee() and " Contesta." in lee()
    hace_una_hora()
    assert "Sin señales desde" in lee() and "En marcha." not in lee()
    w.cola.reclamar("prueba")                                 # mientras lee uno largo no hay pasadas
    assert "En marcha." in lee() and "leyendo 1 documento" in lee()
    w.origen.parent.rename(w.origen.parent.with_name("sin-montar"))
    w.origen.parent.mkdir()                                   # como queda el punto de montaje cuando no hay nada montado
    assert "Está vacía" in lee() and "Se puede leer." not in lee()
    w.origen.parent.rmdir()
    w.lector.pasada()
    assert "No se puede leer" in lee() and "La carpeta de las bóvedas no contesta" in lee()

    def caido(*_):
        raise RuntimeError("no hay conexión con nada")
    monkeypatch.setattr(w.mundo.almacen, "leer_con", caido)
    monkeypatch.setattr(w.proveedores, "modelos_locales", lambda: [{"proveedor_id": "casa", "modelo": "m"}])
    monkeypatch.setattr(w.proveedores, "modelo_contesta", lambda _: {"contesta": False, "error": "no responde"})
    assert "No contesta No se puede consultar" in lee() and "casa (m): No contesta no responde" in lee() and "con nada" not in lee()


def test_tras_una_parada_no_esta_en_marcha_hasta_que_se_levanta_y_da_senales(w):
    raiz = dentro(montar(w), "raíz")
    lee = lambda: " ".join(a_la_vista(raiz.ver("/administracion/estado").texto).split())  # noqa: E731

    def hace_una_hora() -> None:
        with w.lector._con() as c:
            c.execute("UPDATE ultima_pasada SET acabada = acabada - 3600")
    w.pasadas()
    assert "En marcha." in lee()
    hace_una_hora()                                           # la parada llega leyendo uno largo: sin pasadas recientes
    w.cola.detener(None, "w", "guarda_emergencia: prueba")
    for _ in range(2):
        assert "En marcha." not in lee() and "Detenido" in lee() and textos.VUELVE_SOLA in lee()
        w.pasadas()                                           # el sistema lo arranca: da una pasada y vuelve a salir
    p = raiz.ver(COLA).texto
    assert textos.VUELVE_SOLA in a_la_vista(p)
    r = raiz.enviar(COLA, {**campos(p, COLA), "que": "levantar", "motivo": "revisado"})
    assert r.estado == 303 and textos.VUELVE_SOLA in a_la_vista(raiz.ver(r.cabecera("location")).texto)
    assert "En marcha." not in lee() and "Volviendo" in lee()
    w.pasadas()
    assert "En marcha." in lee()
    w.cola.detener(None, "w", "guarda_emergencia: prueba")
    hace_una_hora()
    with w.cola._con() as c:
        c.execute("UPDATE paradas SET momento = momento - 3600")
    assert "Detenido" in lee() and "ponerlo en marcha en el servidor" in lee() and textos.VUELVE_SOLA not in lee()


def test_una_parte_que_se_queda_colgada_no_hace_esperar_a_las_demas(w, monkeypatch):
    raiz, suelta, veces = dentro(montar(w), "raíz"), threading.Event(), []

    def colgado(*_):
        veces.append(1)
        suelta.wait(30)
    monkeypatch.setattr(salud, "PLAZO_S", 0.2)
    monkeypatch.setattr(w.proveedores, "modelos_locales", lambda: [{"proveedor_id": x, "modelo": "m"} for x in ("casa", "otra")])
    monkeypatch.setattr(w.proveedores, "modelo_contesta", lambda x: colgado() if x == "casa" else {"contesta": True, "error": None})
    try:
        for _ in range(3):
            p = " ".join(a_la_vista(raiz.ver("/administracion/estado").texto).split())
            assert "casa (m): No contesta No ha contestado a tiempo." in p and "otra (m): contesta." in p and "Se puede leer." in p
        assert len(veces) == 1                                # recargar la página no deja más preguntas esperando
    finally:
        suelta.set()


def test_la_pagina_que_se_actualiza_sola_no_alarga_la_sesion(w):
    app = montar(w)
    con_la_cola_en_marcha(w)
    sola, usada = dentro(app, "general"), dentro(app, "general")
    ruta = re.search('data-al-dia="([^"]+)"', sola.ver(f"{B}/procesamiento").texto)[1]
    for _ in range(3):
        w.ahora += 1100
        assert sola.ver(ruta).estado == 200 and usada.ver(f"{B}/procesamiento?pasiva=1").estado == 200    # no se elige en la petición
    w.ahora += 1100
    assert sola.ver(ruta).estado == 303 and usada.ver(f"{B}/procesamiento").estado == 200


def test_el_consumo_de_una_boveda_no_dice_que_llamadas_son_suyas(w):
    for i in (1, 2):
        w.proveedores.historial.anotar(momento=(T - timedelta(days=i)).isoformat(timespec="seconds"), quien="worker", vault_id=V, funcion="entidades",
                                       tarea="extraer", proveedor_id="propio", local=True, modelo="m", privacidad="privado", estado="enviada", codigo=None,
                                       tokens_entrada=1234, tokens_salida=56, coste_eur=0.004, pared_s=95.0)
    raiz = dentro(montar(w), "raíz")
    p = " ".join(a_la_vista(raiz.ver("/administracion/uso?dias=&por=vault_id").texto).split())
    assert "Bóveda de prueba unos 2.000 menos de 1.000" in p and "menos de 0,01 € 3 min" in p and "Últimas llamadas" not in p and "extraer" not in p.lower()
    assert "2.468" not in p and "2.468" in raiz.ver("/administracion/uso?dias=").texto
    assert [etiquetas.cuantos(n, "llamada", "llamadas") for n in (1, 2, None)] == ["1 llamada", "2 llamadas", "sin dato"]


def test_un_documento_se_cancela_y_se_vuelve_a_procesar(w):
    app = montar(w)
    g, j = dentro(app, "general"), dentro(app, "jugador")
    w.fichero(f"{oculto()}.txt")
    w.pasadas()
    p = g.ver(f"{B}/procesamiento").texto
    trabajo = re.search("/procesamiento/trabajos/[^\"?]+", p)[0]
    assert ocultos_en(p) and "Pendiente" in a_la_vista(p)
    assert g.enviar(B + trabajo, {**campos(p, trabajo), "que": "cancelar"}).estado == 400                    # sin motivo
    datos = {**campos(p, trabajo), "que": "cancelar", "motivo": "m"}
    assert j.enviar(B + trabajo, {**datos, "csrf": j.csrf()}).estado == 403 and w.cola.trabajos()[0]["estado"] == "pendiente"
    assert g.enviar(B + trabajo, {**datos, "que": "reanudar"}).estado == 409                                 # aún no ha empezado
    assert g.enviar(B + trabajo, datos).estado == 303 and w.cola.trabajos()[0]["estado"] == "cancelado"
    p = g.ver(f"{B}/procesamiento").texto
    doc = re.search("/procesamiento/documentos/[^\"?]+", p)[0]
    r = g.enviar(B + doc, {**campos(p, doc), "que": "procesar", "motivo": "m"})
    assert r.cabecera("location").endswith("aviso=cola_encolado") and "Pendiente" in a_la_vista(g.ver(f"{B}/procesamiento").texto)
    assert not ocultos_en(j.ver(f"{B}/procesamiento").texto) and "/procesamiento" not in j.ver(B).texto


def test_pausar_es_de_quien_gestiona_la_boveda_y_lo_de_todas_del_sistema(w):
    app = montar(w)
    raiz, a, d = (dentro(app, n) for n in ("raíz", "administradora", "directora"))
    ruta = f"{B}/procesamiento"
    w.fichero("nuevo.txt")
    w.pasadas()
    datos = {"csrf": a.csrf(), "que": "pausar", "motivo": "mudanza"}
    assert "La bóveda entera" not in d.ver(f"{ruta}?ambito={P1_}").texto and d.enviar(ruta, {**datos, "csrf": d.csrf()}).estado in (403, 404)
    assert a.enviar(ruta, datos).estado == 303 and w.cola.en_pausa(V) and "mudanza" in a.ver(ruta).texto
    assert a.enviar(COLA, datos).estado == 403
    t = {"csrf": raiz.csrf(), "motivo": f"corte {oculto()}"}
    assert raiz.enviar(COLA, {**t, "que": "pausar"}).estado == 303 and "Toda la cola" in raiz.ver(COLA).texto
    assert not ocultos_en(a.ver(ruta).texto)                    # la de toda la cola, sin quién ni por qué
    assert a.enviar(ruta, {**datos, "que": "quitar_pausa"}).estado == 303 and w.cola.en_pausa(V)
    assert raiz.enviar(COLA, {**t, "que": "quitar_pausa"}).estado == 303 and not w.cola.en_pausa(V)
    assert raiz.enviar(COLA, {**t, "que": "procesar"}).estado == 400 and raiz.enviar(COLA, {**t, "que": "procesar", "boveda": V}).estado == 303


def test_se_puede_pausar_cualquier_boveda_de_la_lista_aunque_no_se_haya_mirado(w):
    raiz, nueva = dentro(montar(w), "raíz"), "boveda-nueva"
    (w.origen.parent / nueva).mkdir()
    t = {"csrf": raiz.csrf(), "motivo": "m", "boveda": nueva}
    assert f'<option value="{nueva}">' in raiz.ver(COLA).texto and w.lector.documentos(nueva) == {}
    r = raiz.enviar(COLA, {**t, "que": "procesar"})
    assert r.estado == 409 and "todavía no se ha mirado su carpeta" in r.texto and w.registro()[-1]["resultado"] == "rechazada"
    assert raiz.enviar(COLA, {**t, "que": "pausar"}).estado == 303 and w.cola.en_pausa(nueva) and not w.cola.en_pausa(V)
    (w.origen.parent / nueva).rmdir()                          # sin su carpeta, la pausa se puede quitar igual
    assert raiz.enviar(COLA, {**t, "que": "quitar_pausa"}).estado == 303 and not w.cola.en_pausa(nueva)
    for que in ("pausar", "procesar"):
        assert raiz.enviar(COLA, {**t, "que": que}).estado == 404


def test_una_parada_se_levanta_tras_ver_todas_y_lo_que_no_se_sabe_no_es_cero(w):
    raiz = dentro(montar(w), "raíz")
    assert "sin dato: ninguno ha terminado" in raiz.ver(COLA).texto
    assert [f(None) for f in (etiquetas.cifra, etiquetas.euros, etiquetas.duracion)] == ["sin dato"] * 3 and etiquetas.cifra(0) == "0"
    w.cola.detener(None, "w", "guarda_emergencia: prueba")
    p = raiz.ver(COLA).texto
    datos = {**campos(p, COLA), "que": "levantar", "motivo": "revisado"}
    assert "La cola está detenida" in p and "Guarda emergencia: prueba" in p and "TODAS las bóvedas" in p
    w.cola.detener(None, "w", "otra: prueba")
    r = raiz.enviar(COLA, datos)
    assert r.estado == 409 and "Ha habido otra parada" in r.texto and w.cola.parada()
    p = r.texto
    vistas = re.findall('name="parada" value="([0-9]+)"', p)
    assert len(vistas) == 2


def test_el_registro_dice_quien_y_que_pero_no_sobre_que(w):
    app = montar(w)
    raiz, a, j = (dentro(app, n) for n in ("raíz", "administradora", "jugador"))
    p = a_la_vista(raiz.ver("/administracion/registro").texto)
    assert "Crear cuenta" in p and "Inicio de sesión" in p and "raíz" in p
    p = a.ver(f"{B}/registro").texto
    assert "Fijar permisos" in p and w["general"] not in p
    assert j.ver(f"{B}/registro").estado == 403 and a.ver("/administracion/registro").estado == 403


def test_lo_que_no_ve_nadie_lo_sabe_quien_administra_y_a_quien_dar_permiso(w, monkeypatch):
    """Cuánto hay y qué conceder. De qué es, nada; y a quien no administra el ámbito, ni que lo hay."""
    cuaderno(w.mundo, 1)                                       # sin esto, en la partida no hay ningún aviso, solo documentos
    ocultar_pasaje(w.mundo)
    cuaderno(w.mundo, 2, COMPRA)
    w.accesos.fijar_permisos(w.raiz, V, w["general"], R, sorted({*CASI} - {"dirigir", "clasificar"}), "m")
    w.accesos.fijar_permisos(w.raiz, V, w["directora"], P1_, ["dirigir"], "m")
    xs = w.accesos.avisos_sin_nadie(w["administradora"], V, R)
    de_p1, = [x for x in xs if x.ambito_id == P1_]
    assert 0 not in (de_p1.avisos, de_p1.documentos, de_p1.con_permisos)
    app, pagina, hay = montar(w), f"/administracion/sin-nadie/{V}/{R}", "Hay algo pendiente que no ve nadie"
    raiz, a, d, j = (dentro(app, n) for n in ("raíz", "administradora", "directora", "jugador"))

    def ve(n, ruta: str) -> str:
        r = n.ver(ruta)
        assert (ruta, r.estado) == (ruta, 200)
        return r.texto

    def faltan(texto: str, *partes: str) -> list[str]:
        return [x for x in partes if x not in texto]

    def sobran(texto: str, *partes: str) -> list[str]:
        return [x for x in partes if x in texto]
    de_nodos = [(i, r) for (e, _, i), r in w.mundo.almacen.nodos.items() if e in (M.AFIRMACION, M.AVISO, M.DOCUMENTO, M.ENTIDAD, M.EVIDENCIA)]
    de_que_es = {t for _, r in de_nodos if r.get("ambito_id") == P1_ for t in (r.get("titulo"), r.get("ruta"), r.get("cita")) if t}
    for n in (a, raiz):                                        # la segunda no entra en la bóveda
        p = ve(n, pagina)
        leido = " ".join(a_la_vista(p).split())
        assert faltan(leido, "Partida 1", *(x.aviso_es for x in xs), textos.SIN_NADIE_CERRADO) == []
        assert faltan(leido, "Clasificar", "Dirigir", "Ver lo secreto", "Ver lo futuro", "pertenecer a ella") == []
        assert faltan(p, f'href="/administracion/accesos/{w["directora"]}/{V}/{P1_}"') == []
        assert sobran(p, *(i for i, _ in de_nodos)) == [] and sobran(leido, V, R, P1_, *de_que_es) == []
    assert faltan(ve(a, f"{B}/personas"), hay, f'href="{pagina}"') == []
    assert sobran(ve(d, f"{B}/personas?ambito={P1_}"), "no ve nadie") == []                  # solo dirige
    assert [n.ver(f"/administracion/sin-nadie/{V}/{P1_}").estado for n in (d, j)] == [403, 403]
    d2 = dentro(app, "directora2")                             # quien dirige otra partida, lo mismo que si esta no existiera
    una, otra = (d2.ver(f"/administracion/sin-nadie/{V}/{x}") for x in (P1_, derive_id("amb", V, "no existe")))
    assert una == otra and una.estado == 404
    with pytest.raises(SinPermiso):                            # no solo la página, que además pide los accesos de cada persona
        w.accesos.avisos_sin_nadie(w["directora"], V, P1_)

    def parada(*_):
        raise NoDisponible
    with monkeypatch.context() as m:                           # otra bóveda no contesta: sin los nombres, la página vale igual
        m.setattr(AdministracionAccesos, "accesos_de", parada)
        p = ve(a, pagina)
        assert (faltan(p, "Un ámbito de la bóveda"), sobran(p, "Partida 1")) == ([], [])
    with monkeypatch.context() as m:                           # la portada lleva a cada bóveda sin mirar en ninguna
        m.setattr(AdministracionAccesos, "avisos_sin_nadie", parada)
        assert faltan(ve(raiz, "/administracion/cuentas"), f'href="{pagina}"') == []
    cerrado = [x.model_copy(update={"con_permisos": 0}) for x in xs]
    monkeypatch.setattr(AdministracionAccesos, "avisos_sin_nadie", lambda *_: cerrado)
    assert sobran(ve(a, pagina), "/administracion/accesos/", "Qué permiso conceder") == []
    monkeypatch.setattr(AdministracionAccesos, "avisos_sin_nadie", lambda *_: [])
    assert (faltan(ve(a, pagina), "No hay nada pendiente"), sobran(ve(a, f"{B}/personas"), hay)) == ([], [])


def test_un_proveedor_externo_exige_su_limite_y_cada_permiso_por_separado(w):
    app = montar(w)
    raiz = dentro(app, "raíz")
    alta = {"csrf": raiz.csrf(), "que": "alta", "motivo": "m", "servicio": "compatible", "proveedor": "fuera", "model": "modelo-x",
            "base_url": "https://ia.prueba/v1", "capabilities": "generacion", "timeout_s": "60"}
    r = raiz.enviar(PROVEEDORES, alta)
    assert r.estado == 400 and "el gasto máximo y los dos precios" in r.texto and 'value="modelo-x"' in r.texto and not w.proveedores.listar()
    alta |= {"coste_max_eur": "2,5", "precio_entrada_eur_mtok": "1", "precio_salida_eur_mtok": "3"}
    assert raiz.enviar(PROVEEDORES, {**alta, "coste_max_eur": "mucho"}).estado == 400
    assert raiz.enviar(PROVEEDORES, alta).cabecera("location").startswith(f"{PROVEEDORES}/fuera")
    uno = f"{PROVEEDORES}/fuera"
    x = w.proveedores.ver("fuera")
    assert not x["enabled"] and not x["local"] and not x["allows_private_data"] and x["params"]["coste_max_eur"] == 2.5
    manda = lambda que, **k: raiz.enviar(uno, {**{"csrf": alta["csrf"], "motivo": "m", "que": que}, **k})  # noqa: E731
    r = manda("activar")
    assert r.estado == 400 and "no están permitidos" in r.texto
    w.fichero("algo.txt")                                      # para que la bóveda esté en la carpeta
    assert manda("autorizar", boveda="no-existe").estado == 400 and w.proveedores.ver("fuera")["bovedas"] == []
    assert manda("autorizar", boveda=V, motivo=" ").estado == 400 and w.proveedores.ver("fuera")["bovedas"] == []
    assert manda("autorizar", boveda=V).estado == 303 and w.proveedores.ver("fuera")["bovedas"] == [V]
    assert "Dejar de enviarle Bóveda de prueba" in raiz.ver(uno).texto
    assert "Autorizar que un proveedor externo reciba esta bóveda" in dentro(app, "administradora").ver(f"{B}/registro").texto
    assert manda("retirar", boveda=V).estado == 303 and w.proveedores.ver("fuera")["bovedas"] == []
    assert "Sin consumo de ninguna bóveda" in raiz.ver("/administracion/uso?por=vault_id&dias=").texto
    r = manda("credencial", credencial=SECRETA)                # este servidor no tiene con qué cifrarla: se dice, y no vuelve
    assert r.estado == 400 and SECRETA not in r.texto and SECRETA not in repr(w.registro())
    assert manda("privado", confirmacion="otro").estado == 400 and not w.proveedores.ver("fuera")["allows_private_data"]
    r = manda("editar", model="modelo-x", base_url="https://ia.prueba/v1", capabilities="generacion", priority="5", coste_max_eur="4",
              precio_entrada_eur_mtok="1", precio_salida_eur_mtok="3")
    x = w.proveedores.ver("fuera")
    assert r.estado == 303 and (x["priority"], x["params"]["coste_max_eur"], x["params"]["formato_json"]) == (5, 4.0, "json_object") and "timeout_s" not in x["params"]
    assert manda("baja").estado == 400 and manda("baja", confirmacion="fuera").estado == 303 and raiz.ver(uno).estado == 404
    a = dentro(app, "administradora")
    assert a.ver(PROVEEDORES).estado == 403 and a.enviar(PROVEEDORES, {**alta, "csrf": a.csrf()}).estado == 403


def test_elegir_quien_hace_cada_cosa_y_permitir_externos(w):
    raiz = dentro(montar(w), "raíz")
    t = {"csrf": raiz.csrf(), "motivo": "m"}
    assert raiz.enviar(PROVEEDORES, {**t, "que": "alta", "servicio": "propio", "proveedor": "casa", "model": "modelo-y",
                                     "base_url": "http://localhost:9/v1", "capabilities": "generacion"}).estado == 303
    assert "ningún texto sale" in raiz.ver(PROVEEDORES).texto
    assert raiz.enviar(PROVEEDORES, {**t, "que": "externos", "permitir": "si"}).estado == 303 and w.proveedores.ajustes()["externos_permitidos"] is True
    assert raiz.enviar(PROVEEDORES, {**t, "que": "seleccion", "sel-extraccion": "casa"}).estado == 303
    assert set(w.proveedores.ajustes()["seleccion"]) == {"entidades", "relaciones", "atributos", "eventos_cronologia"}
    assert '<option value="casa" selected>' in raiz.ver(PROVEEDORES).texto
    assert raiz.enviar(PROVEEDORES, {**t, "que": "seleccion", "sel-vision": "casa"}).estado == 400          # no sabe hacerlo
    assert raiz.enviar(PROVEEDORES, {**t, "que": "seleccion"}).estado == 303 and w.proveedores.ajustes()["seleccion"] == {}


def test_una_conexion_nunca_ensena_su_credencial(w):
    app = montar(w)
    raiz, g = dentro(app, "raíz"), dentro(app, "general")
    datos = {**campos(raiz.ver(CONEXIONES).texto, CONEXIONES), "nombre": "nube", "url_webdav": "https://nube.prueba/dav", "usuario": "lector", "motivo": "m"}
    assert raiz.enviar(CONEXIONES, {**datos, "url_webdav": "https://u:" + CLAVE.replace(" ", "") + "@nube.prueba/dav"}).estado == 400
    assert g.ver(CONEXIONES).estado == 403 and raiz.enviar(CONEXIONES, datos).estado == 303
    una = f"{CONEXIONES}/nube"
    r = raiz.enviar(una, {"csrf": datos["csrf"], "que": "credencial", "credencial": SECRETA, "motivo": "m"})
    assert r.estado == 400 and SECRETA not in r.texto and SECRETA not in repr(w.registro())
    r = raiz.enviar(una, {"csrf": datos["csrf"], "que": "probar", "motivo": "m"})
    assert r.estado == 200 and "La prueba ha fallado" in r.texto
    assert raiz.enviar(una, {"csrf": datos["csrf"], "que": "baja", "confirmacion": "nube", "motivo": "m"}).estado == 303 and raiz.ver(una).estado == 404


def con_fichero(n, ruta: str, datos: dict[str, str], nombre: str = "acta.pdf", texto: bytes = b"hoja", origen: str | None = ORIGEN):
    partes = "".join(f'--corte\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in datos.items())
    partes += f'--corte\r\nContent-Disposition: form-data; name="fichero"; filename="{nombre}"\r\nContent-Type: application/pdf\r\n\r\n'
    return n.pedir("POST", ruta, partes.encode() + texto + b"\r\n--corte--\r\n", {
        "content-type": "multipart/form-data; boundary=corte", **({"origin": origen} if origen is not None else {})})


def test_subir_un_documento_es_de_quien_dirige_la_boveda_y_solo_donde_se_admite(w, monkeypatch):
    app = montar(w)
    raiz, g, d, j, ajena = (dentro(app, x) for x in ("raíz", "general", "directora", "jugador", "ajena"))
    pagina, llegan = f"{B}/procesamiento", []
    ruta, una = f"{pagina}/subir", f"{CONEXIONES}/nube"

    def subir(self, actor, vault_id, nombre, fichero, tamano):
        llegan.append((actor, vault_id, nombre, fichero.read(), tamano))
    monkeypatch.setattr(AdministracionOrigenes, "subir", subir)
    w.ordenes.origenes(w.raiz, "alta", nombre="nube", url_webdav="https://nube.prueba/dav", usuario="lector", motivo="m")
    datos = {"csrf": g.csrf(), "motivo": "de la última sesión"}
    assert "Subir un documento" not in g.ver(pagina).texto and con_fichero(g, ruta, datos).estado == 409
    assert "Solo lectura" in raiz.ver(una).texto
    assert raiz.enviar(una, {"csrf": raiz.csrf(), "que": "admitir_subidas", "motivo": "m"}).estado == 303 and "Admite subidas" in raiz.ver(una).texto

    p = g.ver(pagina).texto
    assert "Subir un documento" in p and f'action="{ruta}" enctype="multipart/form-data"' in p
    for quien, estado in ((d, 403), (j, 403), (ajena, 404)):                    # dirigir una partida no basta: va a la bóveda entera
        assert con_fichero(quien, ruta, {**datos, "csrf": quien.csrf()}).estado == estado
    assert "Subir un documento" not in d.ver(pagina).texto + j.ver(pagina).texto
    assert con_fichero(g, ruta, {"motivo": "m"}).estado == con_fichero(g, ruta, {**datos, "csrf": "0" * 64}).estado == 403
    for origen in ("https://mal.example", None):               # tampoco sin decirlo, aunque todo lo demás esté bien
        assert con_fichero(g, ruta, datos, origen=origen).estado == 403 and llegan == []
    assert con_fichero(g, ruta, {**datos, "motivo": " "}).estado == 400 and con_fichero(g, ruta, datos, nombre="", texto=b"").estado == 409
    assert con_fichero(g, pagina, {**datos, "que": "pausar"}).estado == 400     # ninguna otra admite ficheros
    assert g.enviar(ruta, {"csrf": datos["csrf"], "motivo": "m"}).estado == 409 and llegan == []
    r = con_fichero(g, ruta, datos)
    assert r.estado == 303 and "aviso=documento_subido" in r.cabecera("location")
    assert llegan == [(w["general"], V, "acta.pdf", b"hoja", 4)]
    ultimo = w.registro()[-1]
    assert (ultimo["accion"], ultimo["resultado"]) == ("subir_documento", "hecha") and "acta.pdf" not in repr(w.registro())

    def falla(e):
        def subir(self, *datos):
            raise e
        monkeypatch.setattr(AdministracionOrigenes, "subir", subir)
        return con_fichero(g, ruta, datos)
    r = falla(SubidaRechazada("nube: ya está", codigo="ya_existe"))
    assert r.estado == 409 and "no se sobrescribe" in r.texto and "nube:" not in r.texto
    r = falla(SubidaRechazada("nube: HTTP 418"))
    assert r.estado == 409 and "HTTP 418" not in r.texto
    for e, dice in ((SubidaSinConfirmar("nube: se cortó"), "No se sabe si"), (SubidaPudoSustituir("nube: HTTP 204"), "restaurar la anterior")):
        r = falla(e)
        assert r.estado == 503 and dice in r.texto and w.registro()[-1]["resultado"] == "sin_confirmar"
    monkeypatch.setattr(aplicacion, "MAX_SUBIDA", 10)
    assert con_fichero(g, ruta, datos, texto=b"x" * 70_000).estado == 413


def test_se_sube_un_documento_cada_vez_y_solo_si_queda_sitio(w, monkeypatch):
    w.ordenes.origenes(w.raiz, "alta", nombre="nube", url_webdav="https://nube.prueba/dav", usuario="lector", motivo="m")
    w.ordenes.origenes(w.raiz, "admitir_subidas", "nube", True, motivo="m")
    app, ruta, llegan, entretanto = montar(w), f"{B}/procesamiento/subir", [], []
    g, otra = dentro(app, "general"), dentro(app, "general")
    datos = {"csrf": g.csrf(), "motivo": "m"}

    def subir(self, *datos):
        llegan.append(datos)
        if len(llegan) == 1:                                   # sin token ni motivo: si se leyera el cuerpo, se rechazaría por eso
            entretanto.append(con_fichero(otra, ruta, {}).estado)
    monkeypatch.setattr(AdministracionOrigenes, "subir", subir)
    assert con_fichero(g, ruta, datos).estado == 303 and entretanto == [503] and len(llegan) == 1
    assert con_fichero(otra, ruta, {}).estado == 403           # ya ha acabado; y rechazada, también suelta el sitio
    assert con_fichero(g, ruta, datos).estado == 303 and len(llegan) == 2
    monkeypatch.setattr(rutas_cola.shutil, "disk_usage", lambda _: SimpleNamespace(free=rutas_cola.MAX_SUBIDA + rutas_cola.SITIO_LIBRE - 1))
    r = con_fichero(g, ruta, {})
    assert r.estado == 409 and "no queda sitio" in r.texto and len(llegan) == 2


def test_un_fichero_que_no_acaba_de_llegar_se_corta(monkeypatch):
    async def recibir():
        await asyncio.sleep(30)
    monkeypatch.setattr(sesion, "PLAZO_RECIBIR_S", 0.05)
    peticion = Request({"type": "http", "method": "POST", "path": "/x", "query_string": b"",
                        "headers": [(b"content-type", b"multipart/form-data; boundary=corte"), (b"origin", ORIGEN.encode())]}, recibir)
    with pytest.raises(DemasiadoLento):
        asyncio.run(sesion.leer_formulario(peticion, frozenset({ORIGEN}), 10))
