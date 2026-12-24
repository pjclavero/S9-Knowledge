"""Administrar desde la web: la cola, los proveedores de IA, las conexiones y el registro. Las reglas de cada uno están en sus propias
pruebas; aquí, que las pantallas las cumplen, que no enseñan de más y que una credencial escrita no vuelve a salir."""
from __future__ import annotations

import re

import pytest

from http_cliente import a_la_vista, campos, montar
from mundo import P1_, V, Mundo
from puesto import CLAVE, Puesto
from s9k_web.http import etiquetas
from test_http_lectura import dentro

B = f"/bovedas/{V}"
COLA, PROVEEDORES, CONEXIONES = "/administracion/cola", "/administracion/proveedores", "/administracion/conexiones"
SECRETA = "clave-que-no-debe-volver"


@pytest.fixture
def w(tmp_path):
    return Puesto(tmp_path, Mundo())


def test_un_documento_se_cancela_y_se_vuelve_a_procesar(w):
    app = montar(w)
    g, j = dentro(app, "general"), dentro(app, "jugador")
    w.fichero("nuevo.txt")
    w.pasadas()
    p = g.ver(f"{B}/procesamiento").texto
    trabajo = re.search("/procesamiento/trabajos/[^\"?]+", p)[0]
    assert "nuevo.txt" in p and "Pendiente" in a_la_vista(p)
    assert g.enviar(B + trabajo, {**campos(p, trabajo), "que": "cancelar"}).estado == 400                    # sin motivo
    datos = {**campos(p, trabajo), "que": "cancelar", "motivo": "m"}
    assert j.enviar(B + trabajo, {**datos, "csrf": j.csrf()}).estado == 403 and w.cola.trabajos()[0]["estado"] == "pendiente"
    assert g.enviar(B + trabajo, {**datos, "que": "reanudar"}).estado == 409                                 # aún no ha empezado
    assert g.enviar(B + trabajo, datos).estado == 303 and w.cola.trabajos()[0]["estado"] == "cancelado"
    p = g.ver(f"{B}/procesamiento").texto
    doc = re.search("/procesamiento/documentos/[^\"?]+", p)[0]
    r = g.enviar(B + doc, {**campos(p, doc), "que": "procesar", "motivo": "m"})
    assert r.cabecera("location").endswith("aviso=cola_encolado") and "Pendiente" in a_la_vista(g.ver(f"{B}/procesamiento").texto)
    assert "nuevo.txt" not in j.ver(f"{B}/procesamiento").texto and "/procesamiento" not in j.ver(B).texto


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
    t = {"csrf": raiz.csrf(), "motivo": "corte"}
    assert raiz.enviar(COLA, {**t, "que": "pausar"}).estado == 303 and "Toda la cola" in raiz.ver(COLA).texto
    assert "corte" not in a.ver(ruta).texto                    # la de toda la cola, sin quién ni por qué
    assert a.enviar(ruta, {**datos, "que": "quitar_pausa"}).estado == 303 and w.cola.en_pausa(V)
    assert raiz.enviar(COLA, {**t, "que": "quitar_pausa"}).estado == 303 and not w.cola.en_pausa(V)
    assert raiz.enviar(COLA, {**t, "que": "procesar"}).estado == 400 and raiz.enviar(COLA, {**t, "que": "procesar", "boveda": V}).estado == 303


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
    assert "Crear cuenta" in p and "Inicio de sesión" in p and "Raíz" in p
    p = a.ver(f"{B}/registro").texto
    assert "Fijar permisos" in p and w["general"] not in p
    assert j.ver(f"{B}/registro").estado == 403 and a.ver("/administracion/registro").estado == 403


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
