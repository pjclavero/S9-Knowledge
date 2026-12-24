"""Pantallas de la primera entrega (T05): qué se enseña, a quién y cómo. La propiedad de no interferencia de las consultas está en
`test_no_interferencia`; aquí, que las rutas no la estropean."""
from __future__ import annotations

import logging
import re
import sqlite3
from enum import StrEnum
from pathlib import Path

import pytest

import s9k_contrato.web as contrato_web
from http_cliente import Navegador, a_la_vista, montar
from mundo import ANA, BRUNO, P1_, P2_, SOMBRA, TREGUA, V, Lote, Mundo, derive_id, ent
from puesto import CLAVE, Puesto
from s9k_contrato import comun, conocimiento, ejecucion
from s9k_web.http import etiquetas
from s9k_web.http.aplicacion import CABECERAS

HTTP = Path(etiquetas.__file__).parent
NUNCA = {p: derive_id(p, V, "nunca existió") for p in ("ent", "clm", "amb")}
#: Por cada identificador que lleva una ruta: uno que se ve, uno que existe y no se ve, y uno que no existe.
IDS = {
    "vault_id": (V, None, "boveda-que-no-existe"),
    "entity_id": (ANA, SOMBRA, NUNCA["ent"]),
    "claim_id": (derive_id("clm", V, "ana-puerto"), derive_id("clm", V, "ana-sombra"), NUNCA["clm"]),
    "event_id": (TREGUA, ent("la feria"), NUNCA["ent"]),
}


@pytest.fixture(scope="module")
def m():
    return Mundo()


@pytest.fixture
def w(tmp_path, m):
    return Puesto(tmp_path, m)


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
    return re.sub("{([a-z_]+)}", lambda x: valores[x[1]], ruta)


def lecturas(app, w) -> list[tuple[str, str]]:
    """(quién, dirección) de todas las páginas, con algo que ver en ellas."""
    return [("raíz" if r.startswith("/administracion") else "general", con(r, w)) for r in rutas(app, "GET")]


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
    quien = {n: dentro(app, n) for n in ("raíz", "general")}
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
    jugador, general = dentro(app, "jugador"), dentro(app, "general")
    ajena = dentro(app, "ajena")
    probadas = 0
    for ruta in (r for r in rutas(app, "GET") if "{vault_id}" in r):
        assert ajena.ver(con(ruta, w)) == ajena.ver(con(ruta, w, vault_id=IDS["vault_id"][2])), ruta
        assert ajena.ver(con(ruta, w)).estado == 404
        de_otra, falso = (jugador.ver(con(ruta, w) + f"?ambito={a}") for a in (P2_, NUNCA["amb"]))
        assert de_otra == falso and falso.estado == 404, ruta
        if "{" not in ruta.replace("{vault_id}", ""):
            continue
        oculto, inexistente = jugador.ver(con(ruta, w, 1)), jugador.ver(con(ruta, w, 2, vault_id=V))
        assert oculto == inexistente and oculto.estado == 404, ruta
        assert general.ver(con(ruta, w, 1)).estado == 200, f"control: {ruta} existe"
        probadas += 1
    assert probadas >= 4
    # Sin haber entrado, los dos llevan a la entrada; y sin administrar, da igual que la cuenta exista.
    assert {Navegador(app).ver(f"/bovedas/{v}").estado for v in (V, IDS["vault_id"][2])} == {303}
    una, otra = (jugador.ver(f"/administracion/cuentas/{i}") for i in (w["general"], "no-existe"))
    assert una == otra and una.estado == 403


def test_la_ficha_ensena_relaciones_matices_y_citas_segun_quien_mira(app, w):
    ficha = f"/bovedas/{V}/entidades/{ANA}"
    general, jugador = (a_la_vista(dentro(app, n).ver(ficha).texto) for n in ("general", "jugador"))
    for texto in ("Ana vive en Puerto", "vive en", "Bruno", "el anillo", "en 1302"):
        assert texto in general, texto
    assert "Sombra" in general and "Sombra" not in jugador and "Ana vive en Puerto" in jugador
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
    ve, no_ve = (a_la_vista(dentro(app, n).ver(f"/bovedas/{V}/documentos").texto) for n in ("general", "jugador"))
    assert "carta reservada.txt" in ve and "Pendiente" in ve and "Total sin conocer todavía" in ve
    assert "carta reservada" not in no_ve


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
                           (conocimiento, ("AliasKind", "AttributionKind", "Modality", "Polarity", "DecidedBy")),
                           (contrato_web, ("PublishedState",))):
        for c in clases:
            for v in getattr(modulo, c):
                assert isinstance(v, StrEnum) and etiquetas.es(v).strip(), v
    w.fichero("nuevo.txt")
    w.pasadas()
    quien = {n: dentro(app, n) for n in ("raíz", "general")}
    paginas = [(ruta, quien[n].ver(ruta).texto) for n, ruta in lecturas(app, w) if ruta != "/entrar"]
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

    def roto():
        raise RuntimeError("texto de un documento secreto")
    casos = {"/": 200, "/nada": 404, "/salir": 405, f"/bovedas/{V}": 200, f"/bovedas/{V}/documentos?desde=x": 400, "/entrar": 303,
             "/estaticos/estilo.css": 200, "/estaticos/no-esta.css": 404, "/estaticos/../nucleo.py": 404}
    respuestas = [(ruta, estado, n.ver(ruta)) for ruta, estado in casos.items()]
    with caplog.at_level(logging.DEBUG):
        averiada = Navegador(montar(w, bovedas=roto)).ver("/")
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
