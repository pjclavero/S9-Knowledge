"""Una imagen de cada pantalla, en escritorio y en móvil, con el mundo inventado de las pruebas (no forma parte de la suite).

Sale con 1 si una página responde con otro estado, si el navegador anota un error, si se pide algo de fuera o si en móvil algo se sale del
ancho. Solo corre en un ejecutor de GitHub, con el Chrome que ya trae y sin dependencias añadidas; el nombre del programa, en `S9K_CHROME`.

Uso, desde la raíz: python web/herramientas/capturas.py CARPETA
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import json
import os
import select
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit

RAIZ = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(RAIZ / x) for x in ("web", "web/tests", "contracts", "integration", "integration/tests")]

import uvicorn  # noqa: E402

from escritor_fabrica import decision  # noqa: E402
from http_cliente import ORIGEN, Navegador  # noqa: E402
from mundo import ANA, BRUNO, EVA, P1_, P2_, R, T, V, Lote, Mundo, derive_id, ent  # noqa: E402
from ocultaciones import COMPRA, DAMA, cerrado_siendo_uno, confesion, cuaderno, dama, enlaces_iguales  # noqa: E402
from ocultaciones import identidad_copiada, ocultar_pasaje, siendo_uno  # noqa: E402
from puesto import CASI, CLAVE, Puesto  # noqa: E402
from s9k_contrato.comun import ElementoRef, subclave_texto  # noqa: E402
from s9k_integracion.escritor import modelo as M  # noqa: E402
from s9k_web.http import Ajustes, Servicios, crear_aplicacion  # noqa: E402
from s9k_web.http.nucleo import personajes_de  # noqa: E402
from s9k_web.http.sesion import COOKIE  # noqa: E402
from test_direccion import P1  # noqa: E402
from test_http_administracion import con_la_cola_en_marcha  # noqa: E402
from test_http_direccion import con_una_propuesta, dos_que_son_una  # noqa: E402
from test_http_lectura import con, con_lo_del_sistema, rutas  # noqa: E402
from test_http_ordenes import orden_a_ciegas, otra_descripcion  # noqa: E402

B = "/bovedas/{vault_id}"
DE_P1 = f"?ambito={P1_}"
MODOS = {"escritorio": (1280, 900, False), "movil": (390, 844, True)}
PLAZO_S = 30
GREMIO = ent("el Gremio")
#: La orden que cerró una identidad cuando dos entidades estaban fundidas (`identidad_copiada`): otra sigue igual por ella.
COPIADA = derive_id("cor", V, "cambiar_visibilidad", "no lo son")


# ------------------------------------------------------------- qué se enseña
def poblar(w: Puesto) -> None:
    """Además del mundo de las pruebas: algo que espera, un dato contradicho, muchos vecinos y un nombre muy largo."""
    m = w.mundo
    cuaderno(m, 1)
    ocultar_pasaje(m)
    cuaderno(m, 2, COMPRA)
    dama(m)
    l = Lote("otro lugar", doc="otro lugar")
    e = l.frase("La tregua se firmó en el Valle")
    l.eventos.append({"event_id": l.entidad("la tregua", e, is_event=True), "place_entity_id": l.entidad("el Valle", e), "evidence_ids": [e],
                      "decision": decision()})
    m.esc.publish(*l.lote())                                  # no coincide con la crónica: quedan los dos lugares y un aviso
    l = Lote("red", doc="red")
    largo = "Nombre" + "largísimo" * 9
    for i in range(60):
        otra = f"Vecina {i}" if i else largo
        x = l.frase(f"El Gremio trata con {otra}")
        l.afirma(l.entidad("el Gremio", x), "trata_con", l.entidad(otra, x), x, clave=f"red-{i}")
    m.lote(l)
    w.lectura.publicado(V)                                    # sin esperar a que caduque lo ya leído
    con_lo_del_sistema(w)
    w.ordenes.proveedores(w.raiz, "alta", {"provider_id": "externo", "kind": "openai_compatible", "local": False, "capabilities": ["generacion"], "model": "modelo-externo",
                                           "params": {"coste_max_eur": 5, "precio_entrada_eur_mtok": 1, "precio_salida_eur_mtok": 3}},
                          base_url="https://ia.prueba/v1", motivo="prueba")
    for hace, estado, codigo in ((1, "enviada", None), (0, "error", "respuesta_truncada")):
        w.proveedores.historial.anotar(momento=(T - timedelta(days=hace)).isoformat(timespec="seconds"), quien="worker", vault_id=V, funcion="entidades", tarea="extraer", proveedor_id="propio",
                                       local=True, modelo="modelo-de-prueba", privacidad="privado", estado=estado, codigo=codigo, tokens_entrada=12345,
                                       tokens_salida=678, coste_eur=0.0, pared_s=95.0)
    w.ordenes.autorizar_externo(w.raiz, V, "externo", True, "prueba")
    con_una_propuesta(m)
    dos_que_son_una(m)
    otra_descripcion(m)
    identidad_copiada(m, "cambiar_visibilidad", {"nivel": "secreto"})
    cerrado_siendo_uno(m, "entidad")
    siendo_uno(m, True)                                       # siguen unidos: cerrar uno cierra el otro
    enlaces_iguales(m)
    confesion(m)
    doc, d = orden_a_ciegas(w), w["directora"]
    vista = w.ordenes.que_cierra(d, V, P1_, doc, "partida").huella
    w.ordenes.clasificar(d, V, P1_, ElementoRef(tipo="documento", id=doc), "partida", "es de la partida", vista=vista)
    w.accesos.fijar_permisos(w.raiz, V, d, P1_, CASI, "prueba")
    l = Lote("por corregir", ambito=P1, nivel="partida", sesion=2, doc="por corregir")
    for x in MODOS:                                           # una de cada para cada tamaño: la orden la cambia
        l.afirma(l.referir(BRUNO), "vende", f"un barril ({x})", l.frase(f"Bruno vende un barril ({x})"), clave=f"editar-{x}")
        l.afirma(l.referir(BRUNO), "pierde", f"un remo ({x})", l.frase(f"Bruno pierde un remo ({x})"), clave=f"retirar-{x}")
    m.lote(l)
    w.lectura.publicado(V)
    for f in ("planos/muelle.dwg", "voces/taberna.mp3"):      # no se leen: salen aparte
        w.fichero(f)
    (w.origen.parent / "sin-preparar").mkdir()
    con_la_cola_en_marcha(w)


@dataclass(frozen=True)
class Pagina:
    nombre: str
    cuenta: str | None
    ruta: str                                                 # como la declara la aplicación
    q: str = ""
    ids: dict[str, str] | None = None
    estado: int = 200
    hacer: str = ""                                           # guion que se ejecuta al cargar
    hasta: str = ""                                           # condición que se espera después; vacía, que cargue otra página


LISTO = "document.querySelector('#grafo').dataset.listo === 'si'"
QUIETO = "!document.querySelector('#grafo .estado').textContent.startsWith('Pidiendo')"
AMPLIAR = """(() => { const n = document.querySelector('#grafo .nodo:not(.centro)');
n.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));
document.querySelector('#grafo [data-orden=ampliar]').click(); })()"""


def enviar(accion: str, **campos: str) -> str:
    """Rellena y manda el formulario de esa dirección, como lo haría una persona."""
    return (f"(() => {{ const f = [...document.querySelectorAll('form[method=post]')].find((x) => x.getAttribute('action').split('?')[0].endsWith({json.dumps(accion)}));"
            f" for (const [k, v] of Object.entries({json.dumps(campos)})) f.elements[k].value = v; f.requestSubmit(); }})()")


def lecturas(w: Puesto) -> list[Pagina]:
    clm = lambda c: derive_id("clm", V, c)  # noqa: E731
    doc = lambda c: {"document_id": derive_id("doc", V, c)}  # noqa: E731

    def aviso(quien: str, clase: str, ambito: str, copiado: str | None = None) -> dict[str, str]:
        return {"aviso_id": next(a.aviso_id for a in w.abrir(quien, ambito_id=ambito).avisos()
                                 if (a.clase, a.ambito_id, a.copiado_es) == (clase, ambito, copiado))}
    trozo = next(v for v in w.ordenes.fragmentos(w["directora"], V, P1_, derive_id("doc", V, "cuaderno")) if v.fragmento.por_decidir)
    clasificar, sub = B + "/clasificar/{tipo}/{elemento_id}", quote(subclave_texto("la Dama Gris"))
    entidad = B + "/entidades/{entity_id}"
    igual = next(r["id"] for (e, _, _), r in w.mundo.almacen.nodos.items()
                 if e == M.EQUIVALENCIA and r["ambito_id"] == P1_ and {*r["entidades"]} == {ent("Severo"), ent("el Torrero")})
    suya = w.abrir("directora", ambito_id=P1_)
    grupo, segunda = suya.grupos()[0], next(s.session_id for s in suya.sesiones() if s.ambito_id == P1_ and s.orden == 2)
    return [
        Pagina("entrar", None, "/entrar"), Pagina("poner-contrasena", None, "/codigo"), Pagina("no-existe", "jugador", "/nada", estado=404),
        Pagina("bovedas", "jugador", "/"), Pagina("cuenta", "jugador", "/cuenta"),
        Pagina("arbol", "jugador", B), Pagina("arbol-letras", "jugador", B, f"?tipo={next(n.key for n in w.abrir('jugador').arbol() if n.count > 40)}"),
        Pagina("ficha", "general", entidad), Pagina("ficha-partida", "jugador", entidad, DE_P1, {"entity_id": BRUNO}),
        Pagina("ficha-muchas", "jugador", entidad, ids={"entity_id": GREMIO}), Pagina("afirmaciones", "general", entidad + "/afirmaciones"),
        Pagina("afirmacion", "directora", B + "/afirmaciones/{claim_id}", DE_P1, {"claim_id": clm("rumor")}),
        Pagina("evento", "jugador", B + "/eventos/{event_id}"), Pagina("buscar", "jugador", B + "/buscar", "?q=ana"),
        Pagina("documentos", "general", B + "/documentos"), Pagina("documento", "general", B + "/documentos/{document_id}"),
        Pagina("cita", "jugador", B + "/cita/{evidence_id}"),
        Pagina("grafo-elegir", "jugador", B + "/grafo", "?q=an"),
        Pagina("grafo", "general", entidad + "/grafo", hacer="0", hasta=LISTO),
        Pagina("grafo-ampliado", "general", entidad + "/grafo", hacer=AMPLIAR, hasta=QUIETO),
        Pagina("grafo-muchos", "jugador", entidad + "/grafo", ids={"entity_id": GREMIO}, hacer="0", hasta=LISTO),
        Pagina("cronologia", "general", B + "/cronologia"), Pagina("cronologia-entidad", "jugador", entidad + "/cronologia"),
        Pagina("cronologia-registro", "jugador", B + "/cronologia", "?dimension=registro"),
        Pagina("correcciones", "general", B + "/correcciones"),
        Pagina("deshacer", "directora", B + "/correcciones/{correction_id}/deshacer", DE_P1,
               {"correction_id": derive_id("cor", V, "cambiar_visibilidad", "el pasaje")}),
        Pagina("clasificar", "directora", clasificar, DE_P1 + "&nivel=personaje", {"elemento_id": clm("rumor")}),
        Pagina("clasificar-sin-cita", "directora", clasificar, DE_P1 + "&nivel=partida", {"elemento_id": clm("faro")}),
        Pagina("clasificar-documento", "general", clasificar, "?nivel=secreto", {"tipo": "documento", "elemento_id": derive_id("doc", V, "cronica")}),
        Pagina("clasificar-nombre", "general", clasificar, f"?nivel=secreto&sub={sub}", {"tipo": "nombre", "elemento_id": DAMA}),
        Pagina("clasificar-descripcion", "general", clasificar, "?nivel=referencia&sub=general", {"tipo": "descripcion", "elemento_id": ANA}),
        Pagina("clasificar-identidad", "directora", clasificar, DE_P1 + "&nivel=secreto", {"tipo": "equivalencia_identidad", "elemento_id": igual}),
        Pagina("retirar-identidad", "directora", B + "/corregir/{tipo}/{elemento_id}", DE_P1 + "&que=retirar", {"tipo": "equivalencia_identidad", "elemento_id": igual}),
        Pagina("deshacer-siguen-igual", "directora", B + "/correcciones/{correction_id}/deshacer", DE_P1, {"correction_id": COPIADA}),
        Pagina("fragmentos", "directora", B + "/documentos/{document_id}/fragmentos", DE_P1, doc("cuaderno")),
        Pagina("fragmento", "directora", B + "/documentos/{document_id}/fragmentos/{fragmento_id}", DE_P1,
               {**doc("cuaderno"), "fragmento_id": trozo.fragmento.elemento.id}),
        Pagina("avisos", "general", B + "/avisos"), Pagina("esperas", "directora", B + "/avisos", DE_P1),
        Pagina("aviso-nivel", "general", B + "/avisos/{aviso_id}", ids=aviso("general", "nivel", R)),
        Pagina("aviso-otro-dato", "general", B + "/avisos/{aviso_id}", ids=aviso("general", "contradiccion", R)),
        Pagina("aviso-espera", "directora", B + "/avisos/{aviso_id}", DE_P1, aviso("directora", "por_decidir", P1_)),
        Pagina("aviso-sin-verlo", "general", B + "/avisos/{aviso_id}", DE_P1, aviso("general", "sin_verlo", P1_)),
        Pagina("aviso-identidad", "directora", B + "/avisos/{aviso_id}", DE_P1, aviso("directora", "cierre_copiado", P1_, "identidad")),
        Pagina("aviso-siendo-una", "directora", B + "/avisos/{aviso_id}", DE_P1, aviso("directora", "cierre_copiado", P1_, "entidad")),
        Pagina("clasificar-unidos", "directora", clasificar, DE_P1 + "&nivel=secreto", {"tipo": "evento", "elemento_id": ent("la fiesta")}),
        Pagina("personas", "directora", B + "/personas", DE_P1),
        Pagina("partida", "directora", B + "/partida", DE_P1), Pagina("partida-jugador", "jugador", B + "/partida", DE_P1),
        Pagina("sesion-nueva", "directora", B + "/partida/sesion", DE_P1), Pagina("sesion-cambiar", "directora", B + "/partida/sesion", DE_P1 + "&numero=2"),
        Pagina("grupo-nuevo", "directora", B + "/partida/grupo", DE_P1), Pagina("grupo", "directora", B + "/partida/grupo", f"{DE_P1}&grupo={grupo.grupo_id}"),
        Pagina("personaje", "directora", B + "/personajes/{entity_id}", DE_P1),
        Pagina("personaje-nuevo", "directora", B + "/personajes/{entity_id}", DE_P1, {"entity_id": EVA}),
        Pagina("revelar", "directora", B + "/revelar/{tipo}/{elemento_id}", DE_P1, {"elemento_id": clm("conoce-nadie")}),
        Pagina("revelar-a-quien", "directora", B + "/revelar/{tipo}/{elemento_id}", f"{DE_P1}&destinatario={grupo.grupo_id}&en={segunda}", {"elemento_id": clm("conoce-nadie")}),
        Pagina("propuesta", "directora", B + "/revelaciones", f"{DE_P1}&propuesta={suya.propuestas()[0].propuesta_id}"),
        Pagina("revelaciones", "directora", B + "/revelaciones", DE_P1), Pagina("lo-revelado", "jugador", B + "/revelaciones", f"{DE_P1}&personaje={ANA}"),
        Pagina("corregir", "directora", B + "/corregir/{tipo}/{elemento_id}", DE_P1 + "&que=polaridad&valor=negativa", {"elemento_id": clm("rumor")}),
        Pagina("fusionar", "directora", B + "/corregir/{tipo}/{elemento_id}", DE_P1 + "&que=fusion&busca=bru", {"tipo": "entidad", "elemento_id": EVA}),
        Pagina("fusionar-ensayo", "directora", B + "/corregir/{tipo}/{elemento_id}", f"{DE_P1}&que=fusion&valor={ent('Zenobia')}", {"tipo": "entidad", "elemento_id": ent("Telma")}),
        Pagina("fusionar-revelando", "directora", B + "/corregir/{tipo}/{elemento_id}", f"{DE_P1}&que=fusion&revela=si&valor={ent('Zenobia')}",
               {"tipo": "entidad", "elemento_id": ent("Telma")}),
        Pagina("mover", "general", B + "/documentos/{document_id}/ambito", f"?ambito={P2_}", doc("diario2")),
        Pagina("crear-ambito", "raíz", "/administracion/ambitos/{vault_id}/{ambito_id}"),
        Pagina("ver-como", "directora", B + "/ver-como", DE_P1),
        Pagina("mirando-como", "directora", entidad, f"{DE_P1}&como={w['jugador']}&sesion=2"),
        Pagina("con-su-personaje", "jugador", entidad, f"{DE_P1}&personaje={ANA}"),
        Pagina("procesamiento", "general", B + "/procesamiento"), Pagina("incidencias", "general", B + "/incidencias"),
        Pagina("registro-ambito", "administradora", B + "/registro"), Pagina("registro", "raíz", "/administracion/registro"),
        Pagina("estado", "raíz", "/administracion/estado"),
        Pagina("cola", "raíz", "/administracion/cola"), Pagina("consumo", "raíz", "/administracion/uso", "?dias="),
        Pagina("consumo-por-boveda", "raíz", "/administracion/uso", "?dias=&por=vault_id"),
        Pagina("proveedores", "raíz", "/administracion/proveedores"), Pagina("proveedor-propio", "raíz", "/administracion/proveedores/{proveedor_id}"),
        Pagina("proveedor-externo", "raíz", "/administracion/proveedores/{proveedor_id}", ids={"proveedor_id": "externo"}),
        Pagina("conexiones", "raíz", "/administracion/conexiones"), Pagina("conexion", "raíz", "/administracion/conexiones/{conexion}"),
        Pagina("administrar-bovedas", "raíz", "/administracion/bovedas"),
        Pagina("publicar-boveda", "raíz", "/administracion/bovedas/{vault_id}/publica"),
        Pagina("nombre-boveda", "raíz", "/administracion/bovedas/{vault_id}/nombre"),
        Pagina("preparar-boveda", "raíz", "/administracion/bovedas/{vault_id}/nombre", ids={"vault_id": "sin-preparar"}),
        Pagina("cuentas", "raíz", "/administracion/cuentas"), Pagina("cuenta-ajena", "raíz", "/administracion/cuentas/{persona_id}"),
        Pagina("accesos", "raíz", "/administracion/accesos/{persona_id}"),
        Pagina("accesos-ninguno", "raíz", "/administracion/accesos/{persona_id}", ids={"persona_id": w["ajena"]}),
        Pagina("acceso-ambito", "raíz", "/administracion/accesos/{persona_id}/{vault_id}/{ambito_id}"),
        Pagina("sin-nadie", "administradora", "/administracion/sin-nadie/{vault_id}/{ambito_id}", ids={"ambito_id": R}),
        Pagina("excepcional", "administradora", "/administracion/excepcional/{vault_id}/{ambito_id}"),
    ]


def ordenes(modo: str, w: Puesto) -> list[Pagina]:
    """Las páginas que solo salen después de una orden. Van al final: cambian lo que se ve."""
    otra = derive_id("clm", V, "rumor" if modo == "escritorio" else "deseo")
    # Primero se deshace la orden sin recuperar la que sigue igual; en el otro tamaño, ya deshecha, se recupera esa.
    copia = next(r["id"] for (e, _, _), r in w.mundo.almacen.nodos.items() if e == M.EQUIVALENCIA and r.get("copia_de"))
    con_ella = "" if modo == "escritorio" else f"&copia={quote(copia)}"
    return [
        Pagina("deshecha", "directora", B + "/correcciones/{correction_id}/deshacer", DE_P1 + con_ella, {"correction_id": COPIADA},
               hacer=enviar(f"/correcciones/{COPIADA}/deshacer", motivo="sí lo son")),
        Pagina("mover-ensayado", "general", B + "/documentos/{document_id}/ambito", f"?ambito={P2_}", {"document_id": derive_id("doc", V, "diario2")},
               hacer=enviar("/ambito", destino=R, motivo="era de todos")),
        Pagina("sesion-ensayada", "directora", B + "/partida/sesion", DE_P1 + "&numero=3", hacer=enviar("/partida/sesion", titulo="La feria", motivo="se llamaba así")),
        Pagina("ambito-creado", "raíz", "/administracion/ambitos/{vault_id}/{ambito_id}", ids={"ambito_id": R},
               hacer=enviar(f"/administracion/ambitos/{V}/{R}", nombre=f"Campaña {modo}", motivo="empieza en enero")),
        Pagina("codigo-nuevo", "raíz", "/administracion/cuentas",
               hacer=enviar("/administracion/cuentas", nombre=f"nueva {modo}", motivo="se incorpora")),
        Pagina("excepcional-leyendo", "administradora", "/administracion/excepcional/{vault_id}/{ambito_id}",
               hacer=enviar(f"/administracion/excepcional/{V}/{P1_}", motivo="se ha roto una ficha", clave=CLAVE)),
        Pagina("editado", "directora", B + "/corregir/{tipo}/{elemento_id}", DE_P1 + "&que=polaridad&valor=negativa", {"elemento_id": derive_id("clm", V, f"editar-{modo}")},
               hacer=enviar(f"/corregir/afirmacion/{derive_id('clm', V, f'editar-{modo}')}", motivo="se leyó mal")),
        Pagina("retirado", "directora", B + "/corregir/{tipo}/{elemento_id}", DE_P1 + "&que=retirar", {"elemento_id": derive_id("clm", V, f"retirar-{modo}")},
               hacer=enviar(f"/corregir/afirmacion/{derive_id('clm', V, f'retirar-{modo}')}", motivo="era de otra partida")),
        Pagina("hecho", "directora", B + "/clasificar/{tipo}/{elemento_id}", DE_P1 + "&nivel=secreto", {"elemento_id": otra},
               hacer=enviar(f"/clasificar/afirmacion/{otra}", motivo="aún no se sabe")),
    ]


# ------------------------------------------------------------- la aplicación, una puerta por cuenta
def con_sesion(app, cookie: str):
    """Entra siempre como esa cuenta: la cookie se añade aquí, porque es `Secure` y esto no lleva HTTPS."""
    async def f(scope, recibir, mandar):
        hs = [(k, v) for k, v in scope["headers"] if k != b"cookie"]
        await app({**scope, "headers": [*hs, (b"cookie", f"{COOKIE}={cookie}".encode("ascii"))]}, recibir, mandar)
    return f


@contextlib.contextmanager
def en_marcha(w: Puesto, cuentas: list[str | None]):
    """{cuenta: dirección}, y la aplicación."""
    puertas = {}
    for c in cuentas:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        puertas[c] = (s, f"http://127.0.0.1:{s.getsockname()[1]}")
    app = crear_aplicacion(
        Servicios(cuentas=w.cuentas, lectura=w.lectura, ordenes=w.ordenes, accesos=w.accesos, bovedas_de=w.directorio.bovedas_de,
                  bovedas=lambda: w.lector.bovedas()[0], personajes_de=personajes_de(w.directorio)), Ajustes.de_textos(",".join([ORIGEN, *(d for _, d in puertas.values())])))
    servidores = []
    try:
        for c, (s, _) in puertas.items():
            suya = app
            if c is not None:
                n = Navegador(app)
                assert n.entrar(c, CLAVE).estado == 303, c
                suya = con_sesion(app, n.cookies[COOKIE])
            servidor = uvicorn.Server(uvicorn.Config(suya, lifespan="off", ws="none", log_level="warning", access_log=False, proxy_headers=False))
            hilo = threading.Thread(target=servidor.run, kwargs={"sockets": [s]}, daemon=True)
            hilo.start()
            servidores.append((servidor, hilo))
        limite = time.monotonic() + PLAZO_S
        while not all(x.started for x, _ in servidores):
            if time.monotonic() > limite:
                raise SystemExit("la aplicación no arranca")
            time.sleep(0.05)
        yield {c: d for c, (_, d) in puertas.items()}, app
    finally:
        for servidor, _ in servidores:
            servidor.should_exit = True
        for _, hilo in servidores:
            hilo.join(10)


# ------------------------------------------------------------- el navegador
class Chrome:
    """Chrome sin ventana, mandado por DevTools a través de dos tuberías: lee en su descriptor 3 y contesta en el 4, con un cero tras cada mensaje."""

    def __init__(self, perfil: str) -> None:
        lee_el, self._manda = os.pipe()
        self._lee, manda_el = os.pipe()
        suyos = [fcntl.fcntl(x, fcntl.F_DUPFD, 10) for x in (lee_el, manda_el)]
        os.close(lee_el)
        os.close(manda_el)
        self._p = subprocess.Popen(
            ["bash", "-c", 'e=$1 s=$2; shift 2; exec "$@" 3<&"$e" 4>&"$s"', "bash", *map(str, suyos), os.environ.get("S9K_CHROME", "google-chrome"),
             "--headless=new", "--remote-debugging-pipe", f"--user-data-dir={perfil}", "--no-first-run", "--no-default-browser-check",
             "--disable-gpu", "--hide-scrollbars", "--disable-background-networking", "--disable-component-update", "--disable-sync",
             "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1", "--lang=es", "about:blank"], pass_fds=suyos, stdin=subprocess.DEVNULL)
        for x in suyos:
            os.close(x)
        self._n, self._resto, self.sucesos = 0, b"", []

    def cerrar(self) -> None:
        with contextlib.suppress(Exception):
            self.orden("Browser.close")
        try:
            self._p.wait(10)
        except subprocess.TimeoutExpired:
            self._p.kill()
            self._p.wait()

    def _uno(self, limite: float) -> dict:
        while b"\0" not in self._resto:
            if not select.select([self._lee], [], [], max(0.0, limite - time.monotonic()))[0]:
                raise TimeoutError
            trozo = os.read(self._lee, 1 << 20)
            if not trozo:
                raise SystemExit("Chrome se ha cerrado o no ha llegado a arrancar")
            self._resto += trozo
        uno, _, self._resto = self._resto.partition(b"\0")
        return json.loads(uno)

    def orden(self, metodo: str, sesion: str | None = None, **datos) -> dict:
        self._n += 1
        yo = self._n
        cuerpo = json.dumps({"id": yo, "method": metodo, "params": datos, **({"sessionId": sesion} if sesion else {})}).encode("utf-8") + b"\0"
        while cuerpo:
            cuerpo = cuerpo[os.write(self._manda, cuerpo):]
        limite = time.monotonic() + PLAZO_S
        while True:
            r = self._uno(limite)
            if r.get("id") == yo:
                if "error" in r:
                    raise RuntimeError(f"{metodo}: {r['error'].get('message')}")
                return r["result"]
            if "method" in r:
                self.sucesos.append(r)

    def esperar(self, metodo: str, desde: int) -> None:
        """Hasta que llegue uno de esos a partir de la posición `desde`."""
        limite = time.monotonic() + PLAZO_S
        while not any(s["method"] == metodo for s in self.sucesos[desde:]):
            r = self._uno(limite)
            if "method" in r:
                self.sucesos.append(r)


#: Lo que se sale del ancho, sin contar lo que va dentro de algo que se desplaza por su cuenta.
CULPABLES = """((ancho) => { const res = [];
  for (const e of document.body.querySelectorAll('*')) {
    if (e.getBoundingClientRect().right <= ancho + 1) continue;
    let p = e.parentElement;
    while (p && getComputedStyle(p).overflowX === 'visible') p = p.parentElement;
    if (p && p !== document.body && p !== document.documentElement) continue;
    res.push(e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (e.getAttribute('class') ? '.' + e.getAttribute('class') : ''));
  }
  return [document.documentElement.scrollWidth, res.slice(0, 5)]; })"""


#: Lo que hay que desplazar para ver, aunque la página quepa: en una tabla puede ser justo el dato que se confirma.
RECORTADO = """[...document.body.querySelectorAll('*')].filter((e) => e instanceof HTMLElement && !['INPUT', 'SELECT', 'THEAD'].includes(e.tagName)
  && getComputedStyle(e).overflowX !== 'visible' && e.scrollWidth > e.clientWidth + 1)
  .map((e) => `${e.tagName.toLowerCase()}.${e.className}: ${e.scrollWidth} en ${e.clientWidth}`).slice(0, 5)"""
#: Un enlace o una marca pegados a la palabra de al lado.
PEGADO = """[...document.querySelectorAll('main a, main [class^=marca-]')].filter((e) => {
  const texto = (n) => (n && n.nodeType === 3 ? n.data : '');
  return /[\\p{L}\\p{N}]$/u.test(texto(e.previousSibling)) || /^[\\p{L}\\p{N}]/u.test(texto(e.nextSibling)); }).map((e) => e.textContent).slice(0, 5)"""
#: En el dibujo, una relación negada lleva su marca; y ninguna otra.
NEGADAS = "[...document.querySelectorAll('#grafo .arista')].filter((e) => e.classList.contains('negada') !== !!e.querySelector('.aspa')).length"

#: En el dibujo no se enseña ninguna letra que no se pueda leer ni una etiqueta encima de otra; la de lo elegido se ve siempre.
ILEGIBLE = """(() => { const res = [], vistos = [...document.querySelectorAll('#grafo svg text')].filter((t) => getComputedStyle(t).visibility === 'visible');
  if (document.querySelector('#grafo svg') && !vistos.some((t) => t.closest('.nodo.elegido'))) res.push('no se ve el nombre de lo elegido');
  const cajas = vistos.map((t) => [t.textContent, t.getBoundingClientRect()]);
  for (const t of vistos) { const px = parseFloat(getComputedStyle(t).fontSize) * t.getScreenCTM().a; if (px < 12) res.push(`${t.textContent}: ${px.toFixed(1)} px`); }
  cajas.forEach(([a, p], i) => { for (const [b, q] of cajas.slice(i + 1))
    if (p.left < q.right - 1 && q.left < p.right - 1 && p.top < q.bottom - 1 && q.top < p.bottom - 1) res.push(`${a} sobre ${b}`); });
  return res.slice(0, 5); })()"""
#: Las horas, en la de quien mira.
EN_UTC = "[...document.querySelectorAll('time')].filter((t) => t.dataset.local !== 'si').map((t) => t.textContent).slice(0, 5)"


def retratar(chrome: Chrome, direccion: str, p: Pagina, ruta: str, modo: str, oscuro: bool, destino: Path) -> list[str]:
    """Los fallos de una página. Guarda su imagen aunque los tenga."""
    ancho, alto, movil = MODOS[modo]
    chrome.sucesos.clear()
    pestana = chrome.orden("Target.createTarget", url="about:blank")["targetId"]
    s = chrome.orden("Target.attachToTarget", targetId=pestana, flatten=True)["sessionId"]
    fallos: list[str] = []

    def evaluar(js: str):
        r = chrome.orden("Runtime.evaluate", s, expression=js, returnByValue=True)
        if "exceptionDetails" in r:
            raise RuntimeError(f"el guion ha fallado: {r['exceptionDetails'].get('exception', {}).get('description', '')[:200]}")
        return r["result"].get("value")

    def hasta(condicion: str) -> None:
        limite = time.monotonic() + PLAZO_S
        while not evaluar(condicion):
            if time.monotonic() > limite:
                raise TimeoutError
            time.sleep(0.1)
    try:
        for x in ("Page", "Runtime", "Log", "Network"):
            chrome.orden(f"{x}.enable", s)
        chrome.orden("Emulation.setDeviceMetricsOverride", s, width=ancho, height=alto, deviceScaleFactor=1, mobile=movil)
        chrome.orden("Emulation.setEmulatedMedia", s, features=[{"name": "prefers-color-scheme", "value": "dark" if oscuro else "light"}])
        chrome.orden("Emulation.setTimezoneOverride", s, timezoneId="Europe/Madrid")
        desde = len(chrome.sucesos)
        chrome.orden("Page.navigate", s, url=direccion + ruta)
        chrome.esperar("Page.loadEventFired", desde)
        if p.hacer:
            if p.hasta:
                hasta(LISTO)
            desde = len(chrome.sucesos)
            evaluar(p.hacer)
            if p.hasta:
                hasta(p.hasta)
            else:
                chrome.esperar("Page.loadEventFired", desde)
        real, culpables = evaluar(f"{CULPABLES}({ancho})")
        if real > ancho:
            fallos.append(f"mide {real} de ancho y caben {ancho}: {', '.join(culpables) or 'sin localizar'}")
        for dice, js in (("hay que desplazarlo para verlo entero", RECORTADO), ("sin separación", PEGADO), ("etiquetas del dibujo", ILEGIBLE), ("horas sin convertir", EN_UTC)):
            if hay := evaluar(js):
                fallos.append(f"{dice}: {'; '.join(hay)}")
        if evaluar(NEGADAS) or (p.nombre == "grafo" and not evaluar("document.querySelectorAll('#grafo .negada .aspa').length")):
            fallos.append("una relación negada se dibuja como si se afirmara")
        t = chrome.orden("Page.getLayoutMetrics", s)["cssContentSize"]
        imagen = chrome.orden("Page.captureScreenshot", s, format="png", captureBeyondViewport=True,
                              clip={"x": 0, "y": 0, "width": max(ancho, t["width"]), "height": min(max(alto, t["height"]), 8000), "scale": 1})
        destino.write_bytes(base64.b64decode(imagen["data"]))
    except TimeoutError:
        fallos.append("no termina de cargar")
    except RuntimeError as e:
        fallos.append(str(e))
    estados = [x["params"]["response"]["status"] for x in chrome.sucesos
               if x["method"] == "Network.responseReceived" and x["params"].get("type") == "Document"]
    if not estados or estados[-1] != p.estado:
        fallos.append(f"responde {estados[-1] if estados else 'nada'} y se esperaba {p.estado}")
    for x in chrome.sucesos:
        d = x["params"]
        if x["method"] == "Runtime.exceptionThrown":
            e = d["exceptionDetails"]
            fallos.append("excepción: " + str(e.get("exception", {}).get("description") or e.get("text"))[:300])
        elif x["method"] == "Runtime.consoleAPICalled" and d["type"] in ("error", "assert"):
            fallos.append("consola: " + " ".join(str(a.get("value", a.get("description", ""))) for a in d["args"])[:300])
        elif x["method"] == "Log.entryAdded" and d["entry"]["level"] == "error" and not (p.estado >= 400 and d["entry"].get("source") == "network"):
            fallos.append("registro del navegador: " + d["entry"]["text"][:300])
        elif x["method"] == "Network.requestWillBeSent":
            u = urlsplit(d["request"]["url"])
            if u.scheme not in ("data", "about", "blob") and f"{u.scheme}://{u.netloc}" != direccion:
                fallos.append(f"pide algo de fuera: {u.scheme}://{u.netloc}")
    with contextlib.suppress(RuntimeError, TimeoutError):
        chrome.orden("Target.closeTarget", targetId=pestana)
    return fallos


# ------------------------------------------------------------- principal
def sin_retratar(app, ps: list[Pagina]) -> set[str]:
    """Una pantalla nueva sin su imagen es un fallo. La vecindad no es una página: la pide el dibujo del grafo; ni «al día»: la pide el procesamiento;
    ni la imagen de una página: la enseña la cita, y aquí no hay ningún PDF."""
    return set(rutas(app, "GET")) - {p.ruta for p in ps} - {B + "/entidades/{entity_id}/vecindad", B + "/procesamiento/al-dia", B + "/cita/{evidence_id}/pagina"}


def main(carpeta: str) -> int:
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("Las capturas solo se hacen en un ejecutor de GitHub.")
    salida = Path(carpeta)
    salida.mkdir(parents=True, exist_ok=True)
    malas, total = 0, 0
    with tempfile.TemporaryDirectory() as datos, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as perfil:
        w = Puesto(Path(datos), Mundo())
        w.ahora = T.timestamp()
        poblar(w)
        ps = lecturas(w)
        with en_marcha(w, sorted({p.cuenta for p in ps}, key=str)) as (direcciones, app):
            if faltan := sin_retratar(app, ps):
                malas += 1
                print("FALLO: sin imagen:", ", ".join(sorted(faltan)))
            tandas = [(p, m, False) for m in MODOS for p in ps]
            tandas += [(p, "escritorio", True) for p in ps if p.nombre in ("ficha-partida", "grafo", "clasificar", "acceso-ambito")]
            tandas += [(p, m, False) for m in MODOS for p in ordenes(m, w)]
            chrome = Chrome(perfil)
            try:
                for p, modo, oscuro in tandas:
                    nombre = f"{p.nombre}-{modo}{'-oscuro' if oscuro else ''}"
                    fallos = retratar(chrome, direcciones[p.cuenta], p, con(p.ruta, w, **(p.ids or {})) + p.q, modo, oscuro, salida / f"{nombre}.png")
                    total += 1
                    malas += bool(fallos)
                    print("\n      ".join([f"{'FALLO' if fallos else 'bien '} {nombre}", *fallos]), flush=True)
            finally:
                chrome.cerrar()
    print(f"{total} imágenes; {malas} con fallos")
    return 1 if malas else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    raise SystemExit(main(sys.argv[1]))
