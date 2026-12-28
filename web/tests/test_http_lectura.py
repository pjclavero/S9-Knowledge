"""Pantallas de lectura (T05): qué se enseña, a quién y cómo. La propiedad de no interferencia de las consultas está en
`test_no_interferencia`; aquí, que las rutas no la estropean."""
from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
import threading
import time
from enum import StrEnum
from pathlib import Path

import pytest

import s9k_contrato.web as contrato_web
from http_cliente import Navegador, a_la_vista, montar
from mundo import ANA, BRUNO, P1_, P2_, R, SOMBRA, TREGUA, V, Lote, Mundo, derive_id, ent
from ocultaciones import reservado_por_una_frase
from puesto import CLAVE, Puesto
from s9k_contrato import comun, conocimiento, ejecucion, publicacion
from s9k_integracion.escritor import modelo as M
from s9k_web import paginas
from s9k_web.errores import NoDisponible, NoEncontrado
from s9k_web.http import etiquetas
from s9k_web.http.aplicacion import CABECERAS
from s9k_web.http.rutas_boveda import EN_SU_TIPO
from s9k_web.textos import SIN_IMAGEN
from s9k_web.vistas import PaginaOriginal

HTTP = Path(etiquetas.__file__).parent
NUNCA = {p: derive_id(p, V, "nunca existió") for p in ("ent", "clm", "amb", "doc", "chk", "evd", "cor", "rev", "rvp", "job")}
NUNCA["aviso"] = "0" * 40                                      # el de un aviso no lleva prefijo: es una huella del escritor
#: Órdenes y gestión. Se responde lo mismo exista o no lo pedido: 403 a quien no tiene el permiso, 404 a quien lo tiene en otro ámbito.
DE_ORDEN = ("/clasificar/", "/corregir/", "/revelar/", "/personajes/", "}/ambito", "/fragmentos", "/avisos", "/deshacer", "/personas")


#: No hay imagen de lo que no es un PDF, y aquí ninguno lo es: ni para quien ve la cita. Tiene su propia prueba.
DE_IMAGEN = "/bovedas/{vault_id}/cita/{evidence_id}/pagina"


def trozo(doc: str) -> str:
    return derive_id("chk", V, derive_id("doc", V, doc), "1", "0")


CORRECCION = derive_id("cor", V, "cambiar_visibilidad", "afirmación")
#: Por cada identificador que lleva una ruta: uno que se ve, uno que existe y no se ve, y uno que no existe. De `aviso_id`, `con`.
IDS = {
    "vault_id": (V, None, "boveda-que-no-existe"),
    "entity_id": (ANA, SOMBRA, NUNCA["ent"]),
    "claim_id": (derive_id("clm", V, "ana-puerto"), derive_id("clm", V, "ana-sombra"), NUNCA["clm"]),
    "event_id": (TREGUA, ent("la feria"), NUNCA["ent"]),
    "tipo": ("afirmacion",) * 3,
    "elemento_id": (derive_id("clm", V, "ana-puerto"), derive_id("clm", V, "ana-sombra"), NUNCA["clm"]),
    "document_id": (derive_id("doc", V, "cronica"), derive_id("doc", V, "archivo"), NUNCA["doc"]),
    "fragmento_id": (trozo("cronica"), trozo("archivo"), NUNCA["chk"]),
    "evidence_id": (derive_id("evd", V, trozo("cronica")), derive_id("evd", V, trozo("archivo")), NUNCA["evd"]),
    "correction_id": (CORRECCION, CORRECCION, NUNCA["cor"]),
    "ambito_id": (P1_, P2_, NUNCA["amb"]),
    "revelacion_id": (NUNCA["rev"],) * 3,                      # estas dos solo llegan con un formulario
    "propuesta_id": (NUNCA["rvp"],) * 3,
    "job_id": (NUNCA["job"],) * 3,
    "proveedor_id": ("propio", None, "no-existe"),             # los dos, de `con_lo_del_sistema`
    "conexion": ("nube", None, "no-existe"),
}


@pytest.fixture(scope="module")
def m():
    return Mundo()


def con_lo_del_sistema(w):
    """Un proveedor propio y una conexión, sin activar ni conectar con nada."""
    w.ordenes.proveedores(w.raiz, "alta", {"provider_id": "propio", "kind": "openai_compatible", "local": True, "capabilities": ["generacion", "verificacion"],
                                           "model": "modelo-de-prueba"}, base_url="http://localhost:9/v1", motivo="prueba")
    w.ordenes.origenes(w.raiz, "alta", nombre="nube", url_webdav="https://nube.prueba/dav", usuario="lector", motivo="prueba")
    w.ordenes.origenes(w.raiz, "admitir_subidas", "nube", True, motivo="prueba")
    return w


@pytest.fixture
def w(tmp_path, m):
    return con_lo_del_sistema(Puesto(tmp_path, m))


@pytest.fixture
def app(w):
    return montar(w)


def dentro(app, nombre: str) -> Navegador:
    n = Navegador(app)
    assert n.entrar(nombre, CLAVE).estado == 303
    return n


def rutas(app, metodo: str) -> list[str]:
    res = [r.path for r in app.routes if metodo in (getattr(r, "methods", None) or ())]
    assert res
    return res


def con(ruta: str, w, cual: int = 0, **otros: str) -> str:
    """La ruta con sus identificadores. Uno que la prueba no conozca es un fallo: hay que añadirlo a `IDS`."""
    valores = {**{k: v[cual] or v[0] for k, v in IDS.items()}, "persona_id": w["jugador"], **otros}
    if "{aviso_id}" in ruta and "aviso_id" not in otros:
        valores["aviso_id"] = NUNCA["aviso"] if cual == 2 else next(a.aviso_id for a in w.abrir("general").avisos()
                                                                  if a.clase == "nivel" and a.ambito_id == R)
    return re.sub("{([a-z_]+)}", lambda x: valores[x[1]], ruta)


def lecturas(app, w) -> list[tuple[str, str]]:
    """(quién, dirección) de todas las páginas, con algo que ver en ellas."""
    return [("raíz" if r.startswith("/administracion") else "administradora" if r.endswith("/registro") else "general", con(r, w))
            for r in rutas(app, "GET") if r != DE_IMAGEN]


def foto(w) -> tuple:
    """Todo lo que se guarda: cuentas, cola, inventario y lo publicado."""
    bases = []
    for p in sorted(w.ruta.parent.glob("*.db")):
        c = sqlite3.connect(p)
        bases.append((p.name, list(c.iterdump())))
        c.close()
    return bases, w.mundo.almacen.escrituras, repr(sorted(w.mundo.almacen.nodos.items(), key=lambda x: repr(x[0])))


# ------------------------------------------------------------- escrituras
def test_ningun_get_escribe_y_lo_que_escribe_no_admite_get(app, w):
    quien = {n: dentro(app, n) for n in ("raíz", "general", "administradora")}
    w.fichero("nuevo.txt")
    w.pasadas()
    antes = foto(w)
    for n, ruta in lecturas(app, w):
        r = quien[n].ver(ruta)
        assert r.estado == (303 if ruta == "/entrar" else 200), (n, ruta, a_la_vista(r.texto))
        assert foto(w) == antes, ruta
    solo_post = set(rutas(app, "POST")) - set(rutas(app, "GET"))
    assert solo_post
    for ruta in solo_post:
        r = quien["raíz"].ver(con(ruta, w))
        assert r.estado == 405 and foto(w) == antes, ruta


# ------------------------------------------------------------- lo que no se ve
def test_lo_oculto_y_lo_inexistente_dan_la_misma_respuesta_en_todas_las_rutas(app, w):
    jugador, general, directora = (dentro(app, n) for n in ("jugador", "general", "directora"))
    ajena = dentro(app, "ajena")
    probadas = 0
    for ruta in (r for r in rutas(app, "GET") if r.startswith("/bovedas/{vault_id}")):
        assert ajena.ver(con(ruta, w)) == ajena.ver(con(ruta, w, vault_id=IDS["vault_id"][2])), ruta
        assert ajena.ver(con(ruta, w)).estado == 404
        de_otra, falso = (jugador.ver(con(ruta, w) + f"?ambito={a}") for a in (P2_, NUNCA["amb"]))
        assert de_otra == falso and falso.estado == 404, ruta
        if "{" not in ruta.replace("{vault_id}", ""):
            continue
        de_orden = any(x in ruta for x in DE_ORDEN)
        oculto, inexistente = jugador.ver(con(ruta, w, 1)), jugador.ver(con(ruta, w, 2, vault_id=V))
        assert oculto == inexistente and oculto.estado == (403 if de_orden else 404), ruta
        if de_orden:
            assert jugador.ver(con(ruta, w)) == oculto, ruta
            oculto, inexistente = (directora.ver(con(ruta, w, i, vault_id=V) + f"?ambito={P1_}") for i in (1, 2))
            assert oculto == inexistente and oculto.estado == 404, ruta
        assert general.ver(con(ruta, w, 1)).estado == (404 if ruta == DE_IMAGEN else 200), f"control: {ruta} existe"
        probadas += 1
    assert probadas >= 14
    # Sin haber entrado, los dos llevan a la entrada; y sin administrar, da igual que la cuenta exista.
    assert {Navegador(app).ver(f"/bovedas/{v}").estado for v in (V, IDS["vault_id"][2])} == {303}
    for ruta in (r for r in rutas(app, "GET") if r.startswith("/administracion/") and "{" in r):
        una, otra = jugador.ver(con(ruta, w)), jugador.ver(con(ruta, w, 2, persona_id="no-existe"))
        assert una == otra and una.estado == 403, ruta
        if "{ambito_id}" in ruta:                              # quien dirige otra partida
            una, otra = directora.ver(con(ruta, w, 1)), directora.ver(con(ruta, w, 2, vault_id=V))
            assert una == otra and una.estado == 404, ruta
    administradora = dentro(app, "administradora")             # en una sola sesión: la ficha de los formularios es de cada una
    una, otra = (administradora.ver(f"/administracion/accesos/{i}") for i in (w["ajena"], "no-existe"))
    assert una == otra and una.estado == 404


def test_la_pagina_del_original_solo_la_ve_quien_puede_ver_todo_lo_que_hay_en_ella(w, monkeypatch):
    """En la imagen sale lo que ninguna vista enseñaría: lo sin clasificar, y lo de los fragmentos que no se ven."""
    l = Lote("hoja", doc="hoja")
    l.ruta = "notas/hoja.pdf"
    una, otra = l.frase("Ana tiene un plano del puerto"), l.frase("El plano está roto")
    l.afirma(l.referir(ANA), "tiene", "un plano", una, clave="plano")
    l.afirma(ANA, "guarda", "un plano roto", otra, clave="roto")
    w.mundo.lote(l)
    w.fichero(l.ruta, "un pdf")
    w.pasadas()

    def cambia(etiqueta: str, ident: str, **campos) -> None:
        nodos = w.mundo.almacen.nodos
        nodos[(etiqueta, V, ident)] = {**nodos[(etiqueta, V, ident)], **campos}
        nodos[(M.BOVEDA, V, V)]["revision"] += 1
        w.lectura.publicado(V)
    cambia(M.EVIDENCIA, una, pagina=3)
    with w.lector._con() as c:
        c.execute("UPDATE documentos SET source_hash=? WHERE ruta=?", (w.mundo.almacen.nodos[(M.EVIDENCIA, V, una)]["source_hash"], l.ruta))
    pedidas = []

    def dibujar(pdf, pagina: int) -> bytes:
        pdf.seek(0)
        pedidas.append((pdf.read(), pagina))
        return b"imagen"
    monkeypatch.setattr(paginas, "dibujar", dibujar)
    monkeypatch.setattr(paginas.shutil, "which", lambda programa: programa)
    app, cita = montar(w), f"/bovedas/{V}/cita/{una}"
    g, j = dentro(app, "general"), dentro(app, "jugador")
    r = g.ver(f"{cita}/pagina")
    assert (r.estado, r.cuerpo, r.cabecera("content-type"), pedidas) == (200, b"imagen", "image/jpeg", [(b"un pdf", 3)])
    assert f'src="{cita}/pagina"' in g.ver(cita).texto
    p = j.ver(cita)                                            # ve la cita, y ni la imagen ni que la haya
    assert p.estado == 200 and "/pagina" not in p.texto and j.ver(f"{cita}/pagina") == j.ver(f"/bovedas/{V}/cita/{NUNCA['evd']}/pagina")
    trozo_de_la_otra = w.mundo.almacen.nodos[(M.EVIDENCIA, V, otra)]["chunk_id"]
    antes = w.mundo.almacen.nodos[(M.FRAGMENTO, V, trozo_de_la_otra)]["nivel"]
    cambia(M.FRAGMENTO, trozo_de_la_otra, nivel="denegado")
    assert g.ver(cita).estado == 200 and "/pagina" not in g.ver(cita).texto and g.ver(f"{cita}/pagina").estado == 404
    cambia(M.FRAGMENTO, trozo_de_la_otra, nivel=antes)
    assert g.ver(f"{cita}/pagina").estado == 200
    w.fichero(l.ruta, "otro contenido")                        # cambia con la página ya abierta: ni la vieja ni la nueva
    assert g.ver(f"{cita}/pagina").estado == 404 and len(pedidas) == 2
    w.pasadas()
    p = g.ver(cita).texto
    assert SIN_IMAGEN in p and "/pagina" not in p and "permiso" not in p


class LectorFalso:
    def __init__(self) -> None:
        self.sigue, self.copias = threading.Event(), []

    def leido(self, *_):
        return {}

    def copiar_leido(self, vault_id, ruta, source_hash, destino, maximo) -> bool:
        self.copias.append(destino)
        self.sigue.wait(30)
        destino.write(b"un pdf")
        return True


@pytest.fixture
def dibujante(monkeypatch):
    monkeypatch.setattr(paginas.shutil, "which", lambda programa: programa)
    monkeypatch.setattr(paginas, "TURNO_S", 0.05)
    return LectorFalso(), PaginaOriginal(vault_id=V, ruta="hoja.pdf", source_hash="sha256:" + "0" * 64, pagina=1)


def test_mientras_se_dibuja_una_pagina_las_demas_no_esperan(dibujante, monkeypatch):
    lector, x = dibujante
    lector.sigue.set()
    empezada, acaba, sale = threading.Event(), threading.Event(), []

    def dibujar(pdf, pagina: int) -> bytes:
        empezada.set()
        acaba.wait(30)
        return b"imagen"
    monkeypatch.setattr(paginas, "dibujar", dibujar)
    ps = paginas.Paginas(lector)
    hilo = threading.Thread(target=lambda: sale.append(ps.imagen(x)))
    hilo.start()
    try:
        assert empezada.wait(10)
        with pytest.raises(NoDisponible):
            ps.imagen(x)
    finally:
        acaba.set()
        hilo.join(10)
    assert sale == [b"imagen"] == [ps.imagen(x)] and all(c.closed for c in lector.copias)


def test_si_falla_la_copia_quedan_libres_el_turno_y_las_plazas(dibujante, monkeypatch):
    """Con el disco lleno falla crear el temporal, vaciarlo o cerrarlo."""
    lector, x = dibujante
    lector.sigue.set()
    monkeypatch.setattr(paginas, "dibujar", lambda pdf, pagina: b"imagen")
    de_verdad = paginas.tempfile.TemporaryFile

    def lleno(*_, **__):
        raise OSError(28, "no queda sitio")

    class SinSitio:
        write = lambda self, _: None  # noqa: E731
        flush = close = lleno
    ps = paginas.Paginas(lector)
    for temporal in (lleno, lambda **_: SinSitio()):
        monkeypatch.setattr(paginas.tempfile, "TemporaryFile", temporal)
        for _ in range(paginas.COPIAS + 1):
            with pytest.raises(NoEncontrado):
                ps.imagen(x)
        plazas = [ps._copias.acquire(blocking=False) for _ in range(paginas.COPIAS)]
        assert plazas == [True] * paginas.COPIAS and ps._turno.acquire(blocking=False)
        ps._turno.release()
        for _ in plazas:
            ps._copias.release()
    monkeypatch.setattr(paginas.tempfile, "TemporaryFile", de_verdad)
    assert ps.imagen(x) == b"imagen"


def test_un_montaje_que_no_contesta_no_se_queda_con_el_turno_ni_acumula_hilos(dibujante, monkeypatch):
    lector, x = dibujante
    monkeypatch.setattr(paginas, "PLAZO_COPIA_S", 0.05)
    monkeypatch.setattr(paginas, "dibujar", lambda pdf, pagina: b"imagen")
    ps = paginas.Paginas(lector)
    try:
        for _ in range(paginas.COPIAS + 2):
            with pytest.raises(NoDisponible):
                ps.imagen(x)
        assert len(lector.copias) == paginas.COPIAS and ps._turno.acquire(blocking=False)
        ps._turno.release()
    finally:
        lector.sigue.set()
    hasta = time.monotonic() + 10
    while not all(c.closed for c in lector.copias) and time.monotonic() < hasta:
        time.sleep(0.01)
    assert all(c.closed for c in lector.copias)               # nadie las esperaba ya: se borran
    monkeypatch.setattr(paginas, "PLAZO_COPIA_S", 10)
    assert ps.imagen(x) == b"imagen"


@pytest.mark.skipif(not all(map(shutil.which, ("prlimit", "pdftoppm"))), reason="sin pdftoppm o prlimit en esta máquina")
def test_una_pagina_se_dibuja_de_verdad_y_con_topes(tmp_path, monkeypatch):
    p, texto = tmp_path / "hoja.pdf", b"BT /F1 12 Tf 72 720 Td (Una pagina normal, con su texto) Tj ET"
    p.write_bytes(b"%%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
                  b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>endobj\n"
                  b"4 0 obj<</Length %d>>stream\n%s\nendstream endobj\n5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\n"
                  b"trailer<</Root 1 0 R>>\n%%%%EOF\n" % (len(texto), texto))

    def dibuja(pagina: int) -> bytes:
        with p.open("rb") as f:
            return paginas.dibujar(f, pagina)
    assert dibuja(1).startswith(b"\xff\xd8\xff")
    with pytest.raises(OSError):
        dibuja(2)
    for tope in ("IMAGEN_MAXIMA", "MEMORIA"):                 # se corta al pasarse, y no se da a medias
        with monkeypatch.context() as c:
            c.setattr(paginas, tope, 100)
            with pytest.raises(OSError):
                dibuja(1)
    c = tmp_path / "bin"
    c.mkdir()
    (c / "pdftoppm").write_text("#!/bin/sh\nexec sleep 30\n")
    (c / "pdftoppm").chmod(0o755)
    monkeypatch.setenv("PATH", str(c), prepend=":")
    monkeypatch.setattr(paginas, "PLAZO_S", 1)
    antes = time.monotonic()
    with pytest.raises(OSError):
        dibuja(1)
    assert time.monotonic() - antes < 15


def test_con_la_sesion_abierta_y_el_acceso_retirado_todo_contesta_como_si_la_boveda_no_existiera(app, w):
    d = dentro(app, "directora")
    direcciones = [r for r in rutas(app, "GET") if r.startswith("/bovedas/{vault_id}")]
    assert d.ver(f"/bovedas/{V}?ambito={P1_}").estado == 200
    w.accesos.fijar_acceso(w.raiz, V, w["directora"], False, "ya no dirige")
    for ruta in direcciones:
        for cola in ("", f"?ambito={P1_}"):
            una, otra = (d.ver(con(ruta, w, vault_id=v) + cola) for v in (V, IDS["vault_id"][2]))
            assert una == otra and una.estado == 404, ruta + cola


#: Lo que otras pruebas buscan donde no debe salir, y no es una marca (`ocultaciones.oculto`).
PALABRAS_OCULTAS = ("Pelusa", "Dama Gris", "Rita", "Marta", "Sombra", "escamotea", "custodia", "abrojo", "el Molino", "asesino", "cosa mía", "riada", "zqx")


def test_lo_que_se_busca_como_oculto_no_lo_dice_ningun_texto_de_la_interfaz():
    """Si lo dijera, esas pruebas darían por fuga un texto fijo."""
    fuentes = {p.name: p.read_text(encoding="utf-8").casefold() for p in HTTP.parent.rglob("*") if p.suffix in (".py", ".html", ".js")}
    assert "textos.py" in fuentes and "base.html" in fuentes
    assert [(f, x) for f, t in fuentes.items() for x in PALABRAS_OCULTAS if re.search(rf"\b{x.casefold()}\b", t)] == []


def test_la_ficha_ensena_relaciones_matices_y_citas_segun_quien_mira(app, w):
    ficha = f"/bovedas/{V}/entidades/{ANA}"
    general, jugador = (a_la_vista(dentro(app, n).ver(ficha).texto) for n in ("general", "jugador"))
    for texto in ("Ana vive en Puerto", "vive en", "Bruno", "el anillo", "en 1302"):
        assert texto in general, texto
    assert "Sombra" in general and "Sombra" not in jugador and "Ana vive en Puerto" in jugador
    assert re.search("Hay otra que dice lo mismo. Se distinguen en: la fuente, cuándo, quién puede verla", general) and "Hay otra" not in jugador
    de_bruno = a_la_vista(dentro(app, "jugador").ver(f"/bovedas/{V}/entidades/{BRUNO}?ambito={P1_}").texto)
    assert re.search(r"roba\s+el grano\s+Rumor\s+rumorea", de_bruno)        # un rumor no parece un hecho
    assert re.search(r"desea a\s+Eva\s+deseo", de_bruno)


def test_buscar_y_selector_de_bovedas(app, w):
    n = dentro(app, "jugador")
    assert "Bóveda de prueba" in n.ver("/").texto and "Bóveda de prueba" not in dentro(app, "ajena").ver("/").texto
    assert f"/entidades/{ANA}" in n.ver(f"/bovedas/{V}/buscar?q=ana").texto
    assert "No hay resultados" in n.ver(f"/bovedas/{V}/buscar?q=sombra").texto
    assert n.ver(f"/bovedas/{V}/buscar?q=" + "a" * 501).estado == 400
    for malo in ("desde=-1", "desde=x", "desde=%00"):
        assert n.ver(f"/bovedas/{V}/documentos?{malo}").estado == 400


def test_el_procesamiento_solo_lo_ve_quien_veria_el_documento(app, w):
    w.fichero("carta reservada.txt")
    w.pasadas()
    ve, no_ve = (a_la_vista(dentro(app, n).ver(f"/bovedas/{V}/procesamiento").texto) for n in ("general", "jugador"))
    assert "carta reservada.txt" in ve and "Pendiente" in ve and "Total sin conocer todavía" in ve
    assert "carta reservada" not in no_ve


def test_la_vecindad_llega_por_partes_y_sin_lo_que_no_se_ve(app, w):
    ruta = f"/bovedas/{V}/entidades/{ANA}/vecindad"
    pide = lambda n, q="": json.loads(dentro(app, n).ver(ruta + q).cuerpo)  # noqa: E731
    todo, suyo, recorte = pide("general"), pide("jugador"), pide("jugador", "?limite=2")
    nombres = lambda g: {n["nombre"] for n in g["nodos"]}  # noqa: E731
    assert "Sombra" in nombres(todo) and "Sombra" not in nombres(suyo) and {"Ana", "Puerto"} <= nombres(suyo) and not suyo["recortado"]
    assert len(recorte["nodos"]) == 2 and recorte["recortado"]                # se dice que hay más
    ids = {n["id"] for n in suyo["nodos"]}
    assert suyo["aristas"] and all({a["de"], a["a"]} <= ids and a["relacion"] for a in suyo["aristas"])
    for q in ("?limite=1", "?limite=151", "?limite=x"):
        assert dentro(app, "jugador").ver(ruta + q).estado == 400
    p = dentro(app, "jugador").ver(f"/bovedas/{V}/entidades/{ANA}/grafo?limite=2").texto      # la tabla vale sin el dibujo
    assert "Hay más entidades relacionadas" in p and "nunca se enseñan más de 150" in p and "Sombra" not in p


def test_cronologia_cita_y_documento_solo_con_lo_que_se_ve(app, w):
    n, b = dentro(app, "jugador"), f"/bovedas/{V}"
    p = a_la_vista(n.ver(f"{b}/cronologia").texto)
    assert "Calendario de Puerto" in p and "en 1302" in p
    assert n.ver(f"{b}/cronologia?dimension=otra").estado == 400
    cita = IDS["evidence_id"][0]
    assert f"{b}/cita/{cita}" in n.ver(f"{b}/afirmaciones/{IDS['claim_id'][0]}").texto
    assert "Ana vive en Puerto" in n.ver(f"{b}/cita/{cita}").texto
    d = f"{b}/documentos/{derive_id('doc', V, 'cronica')}"
    ve, no_ve = (a_la_vista(dentro(app, q).ver(d).texto) for q in ("general", "jugador"))
    assert "Ana teme al mar" in ve and "Ana teme al mar" not in no_ve and "Ana vive en Puerto" in no_ve


def test_una_cita_sin_documento_se_ensena_sola(tmp_path):
    """Quien no ve el documento lee la frase: sin pie, sin enlace y sin que se distinga «en la fuente» de otra que dice lo mismo."""
    mundo = Mundo()
    doc, cita = reservado_por_una_frase(mundo, "abrojo", "Vio Ana el pozo", "pozo")
    w = Puesto(tmp_path, mundo)
    app, b = montar(w), f"/bovedas/{V}"
    ve, no_ve = (dentro(app, q).ver(f"{b}/afirmaciones/{derive_id('clm', V, 'pozo')}").texto for q in ("general", "jugador"))
    assert "Vio Ana el pozo" in ve and "Vio Ana el pozo" in no_ve and "<figcaption>" in ve and f"/cita/{cita}" in ve
    assert "<figcaption>" not in no_ve and f"/cita/{cita}" not in no_ve and doc not in no_ve and "abrojo" not in no_ve
    assert dentro(app, "jugador").ver(f"{b}/cita/{cita}").estado == 404
    l = Lote("pregón", doc="pregón")                           # lo mismo, en otro que sí ve: una cita y no dos
    l.afirma(l.referir(ANA), "vio", "el pozo", l.frase("Vio Ana el pozo"), clave="pozo")
    mundo.lote(l)
    w.lectura.publicado(V)
    ve, no_ve = (dentro(app, q).ver(f"{b}/afirmaciones/{derive_id('clm', V, 'pozo')}").texto for q in ("general", "jugador"))
    assert (ve.count("Vio Ana el pozo</blockquote>"), no_ve.count("Vio Ana el pozo</blockquote>")) == (2, 1)
    assert 'Citas <span class="cuenta">(2)' in ve and 'Citas <span class="cuenta">(1)' in no_ve and "abrojo" not in no_ve


# ------------------------------------------------------------- textos
MALO, ALIAS, OBJETO = "<script>alert(1)</script>", "<b>alias</b>", "<a href=javascript:alert(4)>aquí</a>"
CITA_MALA = f"Zoe, {MALO}, {ALIAS}, dice {OBJETO} \"><img src=x onerror=alert(2)> y &lt;b&gt;"


def test_el_texto_de_un_documento_nunca_es_html(tmp_path):
    mundo = Mundo()
    l = Lote("malo", doc="malo")
    l.ruta = "notas/'\"><svg onload=alert(3)>.txt"
    e = l.frase(CITA_MALA)
    raro = l.entidad(MALO, e, alias=[(ALIAS, [e])], description_es="<iframe>", description_evidence_ids=[e])
    clm = l.afirma(raro, "dice", OBJETO, e, clave="malo")
    mundo.lote(l)
    n = dentro(montar(Puesto(tmp_path, mundo)), "general")
    base = f"/bovedas/{V}"
    paginas = {r: n.ver(base + r) for r in ("", f"/entidades/{raro}", f"/entidades/{raro}/afirmaciones", f"/afirmaciones/{clm}", "/documentos",
                                            "/buscar?q=%22%3E%3Cimg%20src%3Dx%3E", "/buscar?q=zoe")}
    for ruta, r in paginas.items():
        assert r.estado == 200, ruta
        for trozo in ("<script>", "<img", "<svg", "<b>", "<iframe", "<a href=javascript"):
            assert trozo not in r.texto, (ruta, trozo)
    assert "&lt;script&gt;" in paginas[""].texto and CITA_MALA in a_la_vista(paginas[f"/afirmaciones/{clm}"].texto)
    assert "&lt;svg" in paginas["/documentos"].texto


def test_todo_lo_visible_esta_en_castellano(app, w):
    """Cada valor del contrato que se pinta tiene su texto, y en ninguna página se lee un código interno."""
    for modulo, clases in ((ejecucion, ("JobState", "Stage", "JobOperation")),
                           (comun, ("NivelAmbito", "NivelVisibilidad", "Postura", "TipoElemento", "TemporalPrecision", "Severidad")),
                           (publicacion, ("CorrectionOp",)),
                           (conocimiento, ("AliasKind", "AttributionKind", "Modality", "Polarity", "DecidedBy")),
                           (contrato_web, ("PublishedState", "Permiso", "DimensionTemporal"))):
        for c in clases:
            for v in getattr(modulo, c):
                assert isinstance(v, StrEnum) and etiquetas.es(v).strip(), v
    w.fichero("nuevo.txt")
    w.pasadas()
    quien = {n: dentro(app, n) for n in ("raíz", "general", "administradora")}
    paginas = [(ruta, quien[n].ver(ruta).texto) for n, ruta in lecturas(app, w) if ruta != "/entrar" and not ruta.endswith("/vecindad")]
    paginas += [(e, quien["general"].ver(f"/bovedas/{V}/entidades/{e}?ambito={P1_}").texto) for e in (BRUNO, SOMBRA)]
    paginas += [("/entrar", Navegador(app).ver("/entrar").texto), ("error", quien["general"].ver("/nada").texto)]
    for ruta, p in paginas:
        assert '<html lang="es">' in p, ruta
        leido = a_la_vista(p)
        assert not re.findall(r"\b[a-z]+_[a-z_]+\b", leido), ruta
        assert not re.findall(r"\b(?:None|True|False|Not Found|Submit|Search|Loading)\b", leido), ruta
        for i in re.findall(r'<(?:input|select)[^>]* id="([^"]+)"', p):          # todo campo tiene su etiqueta
            assert f'<label for="{i}">' in p, (ruta, i)
        assert not re.findall(r'<input(?![^>]*(?: id=|type="hidden"))[^>]*>', p), ruta


# ------------------------------------------------------------- cabeceras y fallos
def test_cabeceras_en_toda_respuesta_y_nada_en_linea_ni_de_fuera(app, w, caplog):
    n = dentro(app, "general")

    def roto(_):
        raise RuntimeError("texto de un documento secreto")
    casos = {"/": 200, "/nada": 404, "/salir": 405, f"/bovedas/{V}": 200, f"/bovedas/{V}/documentos?desde=x": 400, "/entrar": 303,
             "/estaticos/estilo.css": 200, "/estaticos/no-esta.css": 404, "/estaticos/../nucleo.py": 404}
    respuestas = [(ruta, estado, n.ver(ruta)) for ruta, estado in casos.items()]
    with caplog.at_level(logging.DEBUG):
        averiada = Navegador(montar(w, bovedas_de=roto)).ver("/")
    assert "texto de un documento secreto" not in caplog.text and "RuntimeError" in caplog.text
    assert "RuntimeError" not in averiada.texto and "No se ha podido" in averiada.texto
    for ruta, estado, r in [*respuestas, ("averiada", 500, averiada)]:
        assert r.estado == estado, ruta
        for k, v in CABECERAS.items():
            assert r.cabecera(k) == v, (ruta, k)
        assert r.cabecera("cache-control") == ("public, max-age=3600" if ruta == "/estaticos/estilo.css" else "no-store"), ruta
    assert "unsafe" not in CABECERAS["content-security-policy"] and "http" not in CABECERAS["content-security-policy"]
    for p in [*(HTTP / "plantillas").iterdir(), *(HTTP / "estaticos").iterdir()]:
        t = p.read_text(encoding="utf-8")
        assert not re.search(r"\|\s*safe|autoescape|style=|<style|\son[a-z]+=|javascript:|@import|url\(|(?:src|href)=\"(?:https?:)?//", t), p.name


def test_las_listas_largas_van_en_orden_natural_y_se_filtran_por_su_inicial(tmp_path):
    m = Mundo()
    l = Lote("vecindario", doc="vecindario")
    for i in range(1, EN_SU_TIPO + 21):
        x = l.frase(f"El Molino linda con Vecina {i}")
        l.afirma(l.entidad("el Molino", x), "linda_con", l.entidad(f"Vecina {i}", x), x, clave=f"linda-{i}")
    m.lote(l)
    w = Puesto(tmp_path, m)
    g = dentro(montar(w), "general")
    tipo = next(n.key for n in w.abrir("general").arbol() if any(e.label_es == "Vecina 2" for e in n.children))
    base = f"/bovedas/{V}?tipo={tipo}"
    p = g.ver(f"{base}&letra=V")
    vecinas = re.findall(">(Vecina [0-9]+)<", p.texto)
    assert vecinas == [f"Vecina {i}" for i in range(1, EN_SU_TIPO + 1)] and "el Molino" not in p.texto and f"letra=V&amp;desde={EN_SU_TIPO}" in p.texto
    assert "letra=V" in g.ver(base).texto and "Vecina" not in g.ver(f"{base}&letra=M").texto


def test_las_horas_se_dan_en_utc_y_dicho_para_que_el_navegador_las_pase_a_la_suya():
    assert etiquetas.instante(0) == '<time datetime="1970-01-01T00:00:00Z">01-01-1970 00:00 (UTC)</time>'
    assert etiquetas.fecha("<b>") == "<b>" and not hasattr(etiquetas.fecha("<b>"), "__html__")      # lo que no es una fecha se escapa después


def test_un_nivel_reservado_se_distingue_sin_depender_del_color(w, app):
    p = dentro(app, "directora").ver(f"/bovedas/{V}/afirmaciones/{derive_id('clm', V, 'rumor')}?ambito={P1_}").texto
    nivel = w.abrir("directora", ambito_id=P1_).afirmacion(derive_id("clm", V, "rumor")).nivel_visibilidad
    assert ("Reservado:" in p) == etiquetas.reservado(nivel) and etiquetas.es(nivel) in p
