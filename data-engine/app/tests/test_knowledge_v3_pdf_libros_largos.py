# -*- coding: utf-8 -*-
"""P2 · un PDF de la boveda entra por el MISMO camino que un `.md`.

QUE DEFIENDE ESTA SUITE
-----------------------
1. Un PDF con texto nativo de varias paginas entra por el handler de la cola
   (`handle_ingest_v3` -> `run_ingest`) y deja propuestas de revision cuya
   evidencia dice de QUE PAGINA sale.
2. Un documento LARGO no se rechaza entero por el techo del contrato
   (`maxLength`): lo que pasa del techo se trocea en episodios o fragmentos,
   cada uno con sus offsets exactos y su pagina. El contrato no se toca.
3. Un PDF SIN TEXTO (escaneado) termina en error con un codigo propio y una
   frase que dice que ni el OCR lee nada, antes de gastar la corrida; no en un
   «terminado» con cero resultados.
4. Un `.md` sigue exactamente igual: por debajo del techo la segmentacion es
   la de siempre y su propuesta no gana claves.

Los PDF se GENERAN aqui (`make_pdf`, sintaxis PDF cruda que `pypdf` lee de
verdad). No hay ningun documento real en el repositorio.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

_APP_DIR = Path(__file__).resolve().parents[1]
_TESTS_DIR = Path(__file__).resolve().parent
for _path in (str(_APP_DIR), str(_TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from jobs import job_store, worker  # noqa: E402
from jobs.handlers import ingest_v3  # noqa: E402
from knowledge_v3.contracts.base import sha256_hash  # noqa: E402
from knowledge_v3.multimodal import NormalizationError, normalize_bytes  # noqa: E402
from knowledge_v3.multimodal.adapters import text as text_adapter  # noqa: E402
from knowledge_v3.multimodal.adapters.pdf import first_page_with_native_text  # noqa: E402
from knowledge_v3.multimodal.textutil import (  # noqa: E402
    normalize_newlines,
    split_bounded,
    split_paragraphs,
    split_sentences,
)
from knowledge_v3.pipeline import ingest_cli  # noqa: E402
from knowledge_v3.pipeline.errors import PipelineError  # noqa: E402
from test_knowledge_v3_multimodal_fixtures import (  # noqa: E402
    MARKDOWN_FIXTURE,
    TEXT_FIXTURE,
    make_pdf,
    options,
)

REPO = Path(__file__).resolve().parents[3]
CONTRATOS = REPO / "contracts" / "knowledge-v3" / "v1"
EJEMPLOS = REPO / "examples" / "ingesta-v3"
NOTA = EJEMPLOS / "nota-cofradia-de-ambar.md"
PERFIL = EJEMPLOS / "perfil-operador.json"
CATALOGO = EJEMPLOS / "catalogo-workspace.json"
AHORA = "2026-09-05T10:00:00Z"

#: Las frases de la nota de ejemplo del repositorio, repartidas en tres
#: paginas. Son material sintetico del propio repo, no de ningun libro.
PAGINAS_NOTA = [
    ["Sela Marrec es miembro de la Cofradia de Ambar y vive en Vado Alto."],
    ["Bren Halloway lidera la Cofradia de Ambar desde la tercera luna de la Era del Ciervo."],
    ["La Cofradia de Ambar es aliada de la Casa del Ciervo.",
     "Sela Marrec no pertenece al Consejo de Umbra."],
]


def _palabras(texto: str) -> str:
    return " ".join(texto.split())


# ---------------------------------------------------------------------------
# Un grafo VACIO que responde. La observacion del grafo no es el sujeto aqui:
# el handler la exige (falla cerrado sin ella) y este doble la satisface sin
# afirmar nada sobre Neo4j.
# ---------------------------------------------------------------------------
class _Sesion:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, *args, **kwargs):
        return []


class _GrafoVacio:
    def session(self, **kwargs):
        return _Sesion()

    def verify_connectivity(self):
        return None

    def close(self):
        return None


@pytest.fixture
def grafo_vacio(monkeypatch):
    monkeypatch.setattr(ingest_v3, "_driver_de_observacion", lambda: _GrafoVacio())


def _paquetes_exportados() -> list[dict]:
    raiz = Path(os.environ["S9K_V3_REVIEW_PROPOSALS_DIR"])
    if not raiz.is_dir():
        return []
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(raiz.glob("*.json"))]


def _items_exportados() -> list[dict]:
    items: list[dict] = []
    for paquete in _paquetes_exportados():
        items.extend(paquete.get("items") or [])
    return items


def _check_anclajes(result) -> None:
    por_id = {e.episode_id: e for e in result.episodes}
    for fragment in result.fragments:
        episode = por_id[fragment.episode_id]
        assert episode.text[fragment.start:fragment.end] == fragment.literal_text
        assert fragment.page == episode.page


# ===========================================================================
# 1. El PDF entra por el handler de la cola, con su pagina
# ===========================================================================

def test_un_pdf_de_varias_paginas_entra_por_el_handler_y_sus_propuestas_dicen_la_pagina(
        tmp_path, grafo_vacio):
    pdf = tmp_path / "cronica-de-la-cofradia.pdf"
    pdf.write_bytes(make_pdf(PAGINAS_NOTA))

    r = ingest_v3.handle_ingest_v3({
        "source_path": str(pdf),
        "profile_path": str(PERFIL),
        "catalog_path": str(CATALOGO),
        "source_title": "Cronica de la Cofradia",
    }, job_id="job-p2-pdf-varias-paginas")

    assert r["ok"] is True, r
    resumen = r["resumen"]
    assert resumen["formato_detectado"] == "PDF"
    assert resumen["paginas_del_pdf"] == 3
    assert resumen["paginas_con_texto"] == 3
    assert resumen["paginas_sin_texto_no_leidas"] == 0
    assert "PDF_PAGINAS_SIN_TEXTO" not in r["carencias"]
    assert resumen["menciones"], "la cadena no ha leido el texto del PDF"
    assert resumen["propuestas_de_revision"], (
        "el PDF no ha dejado ninguna propuesta revisable: no ha recorrido el "
        f"mismo camino que el .md. resumen={resumen}"
    )

    items = _items_exportados()
    assert items, "la cola de revision esta vacia"
    paginas_vistas = set()
    for item in items:
        pagina = item["evidence"].get("page")
        assert pagina in (1, 2, 3), (
            f"una propuesta de un PDF no dice de que pagina sale: {item['evidence']}"
        )
        literal = _palabras(item["evidence"]["literal_text"])
        assert literal and literal in _palabras(" ".join(PAGINAS_NOTA[pagina - 1])), (
            f"la cita {literal!r} no esta en la pagina {pagina} que declara"
        )
        assert item["source_id"] == pdf.name
        paginas_vistas.add(pagina)
    assert len(paginas_vistas) >= 2, (
        f"todas las propuestas caen en la misma pagina ({paginas_vistas}): la "
        "procedencia por pagina no se esta distinguiendo"
    )


def test_las_paginas_escaneadas_de_un_pdf_mixto_se_declaran_no_se_callan(
        tmp_path, grafo_vacio):
    pdf = tmp_path / "mixto.pdf"
    pdf.write_bytes(make_pdf([PAGINAS_NOTA[0], [], PAGINAS_NOTA[2]]))

    r = ingest_v3.handle_ingest_v3({
        "source_path": str(pdf),
        "profile_path": str(PERFIL),
        "catalog_path": str(CATALOGO),
    }, job_id="job-p2-pdf-mixto")

    assert r["ok"] is True, r
    assert r["resumen"]["paginas_del_pdf"] == 3
    assert r["resumen"]["paginas_con_texto"] == 2
    assert r["resumen"]["paginas_sin_texto_no_leidas"] == 1
    assert "PDF_PAGINAS_SIN_TEXTO" in r["carencias"], r["carencias"]


# ===========================================================================
# 2. Documentos largos: troceados, sin perder procedencia ni anclaje
# ===========================================================================

def test_un_pdf_largo_con_una_pagina_desmesurada_se_trocea_y_cada_trozo_conserva_su_pagina():
    """Cuarenta paginas, y la 20 es una tabla de ~40.000 caracteres sin un
    solo punto. Antes, esa pagina era UNA frase de mas de 20.000 caracteres y
    el contrato rechazaba el MANUAL ENTERO."""
    paginas = [[f"Pagina {n} del manual. Sela Marrec vive en Vado Alto."]
               for n in range(1, 41)]
    tabla = [" ".join(f"celda{fila}x{col}" for col in range(10)) for fila in range(400)]
    paginas[19] = tabla

    result = normalize_bytes(
        make_pdf(paginas), original_name="manual.pdf",
        original_location="file:///manual.pdf", options=options(),
    )

    assert result.report["pdf_pages"] == 40
    assert result.report["pdf_pages_with_native_text"] == 40
    assert {e.page for e in result.episodes} == set(range(1, 41))
    _check_anclajes(result)

    techo = text_adapter.FRAGMENT_TEXT_MAX_CHARS
    de_la_20 = [f for f in result.fragments if f.page == 20]
    assert len(de_la_20) >= 2, "la pagina desmesurada no se ha troceado"
    for fragment in de_la_20:
        assert len(fragment.literal_text) <= techo
        assert len(fragment.normalized_text) <= techo
    # NO SE PIERDE TEXTO: los trozos, en orden, son la pagina entera.
    reconstruida = " ".join(f.literal_text for f in sorted(de_la_20, key=lambda f: f.start))
    assert _palabras(reconstruida) == _palabras(" ".join(tabla))


def test_un_parrafo_mayor_que_el_techo_del_episodio_no_rechaza_el_documento():
    frase = "Sela Marrec vive en Vado Alto. "
    parrafo = frase * (text_adapter.EPISODE_TEXT_MAX_CHARS // len(frase) + 1500)
    assert len(parrafo) > text_adapter.EPISODE_TEXT_MAX_CHARS

    result = normalize_bytes(
        ("Cabecera.\n\n" + parrafo + "\n\nCola.\n").encode("utf-8"),
        original_name="libro.txt", original_location="file:///libro.txt",
        options=options(),
    )

    _check_anclajes(result)
    assert len(result.episodes) >= 4, "el parrafo largo no se ha troceado"
    for episode in result.episodes:
        assert len(episode.text) <= text_adapter.EPISODE_TEXT_MAX_CHARS
    cuerpo = [e for e in result.episodes if e.text not in ("Cabecera.", "Cola.")]
    assert _palabras(" ".join(e.text for e in cuerpo)) == _palabras(parrafo)
    # Los trozos cortan en fin de frase: ninguna frase queda partida.
    for episode in cuerpo:
        assert episode.text.endswith("Alto.")


def test_una_frase_que_solo_desborda_al_normalizarse_tambien_se_trocea():
    """Ligaduras de PDF (U+FB01): 14.000 caracteres de literal, mas de 20.000
    una vez normalizados con NFKC. `normalized_text` tiene el mismo techo."""
    frase = "Ligaduras " + "ﬁ " * 7000 + "fin."
    result = normalize_bytes(
        frase.encode("utf-8"), original_name="ligaduras.txt",
        original_location="file:///ligaduras.txt", options=options(),
    )
    _check_anclajes(result)
    assert len(result.fragments) >= 2
    for fragment in result.fragments:
        assert len(fragment.normalized_text) <= text_adapter.FRAGMENT_TEXT_MAX_CHARS


def test_los_techos_son_los_del_contrato_congelado():
    episodio = json.loads((CONTRATOS / "source-episode-v3.schema.json").read_text(encoding="utf-8"))
    evidencia = json.loads(
        (CONTRATOS / "evidence-fragment-v3.schema.json").read_text(encoding="utf-8"))
    assert text_adapter.EPISODE_TEXT_MAX_CHARS == episodio["properties"]["text"]["maxLength"]
    assert (text_adapter.FRAGMENT_TEXT_MAX_CHARS
            == evidencia["properties"]["literal_text"]["maxLength"]
            == evidencia["properties"]["normalized_text"]["maxLength"])


def test_split_bounded_respeta_el_techo_y_no_pierde_texto():
    texto = "abc def\nghi. jkl mno pqr " * 50 + "x" * 37
    for techo in (1, 5, 13, 64, 1000):
        trozos = split_bounded(texto, techo)
        for start, end, trozo in trozos:
            assert texto[start:end] == trozo
            assert 0 < len(trozo) <= techo
        # Entre dos trozos solo se pierden blancos: sin ellos, el texto entero.
        assert "".join("".join(t.split()) for _, _, t in trozos) == "".join(texto.split())
        # Consecutivos y sin solaparse.
        for (_, fin, _), (inicio, _, _) in zip(trozos, trozos[1:]):
            assert fin <= inicio


# ===========================================================================
# 3. PDF sin texto: error claro, antes de la corrida
# ===========================================================================

def test_la_primera_pagina_con_texto_nativo():
    assert first_page_with_native_text(make_pdf([[], [], PAGINAS_NOTA[0]])) == 3
    assert first_page_with_native_text(make_pdf([[], []])) is None
    with pytest.raises(NormalizationError):
        first_page_with_native_text(b"%PDF-1.4\nbasura sin xref ni objetos")


def test_run_ingest_para_un_pdf_escaneado_con_codigo_y_sin_exportar_nada(tmp_path):
    pdf = tmp_path / "escaneado.pdf"
    pdf.write_bytes(make_pdf([[], [], []]))
    with pytest.raises(PipelineError) as exc:
        ingest_cli.run_ingest(pdf, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA)
    # Por el CODIGO, no por la prosa (carril 5: no se mide redaccion).
    assert exc.value.code == ingest_cli.PDF_SIN_TEXTO_EXTRAIBLE
    assert _paquetes_exportados() == [], "un PDF sin texto ha dejado un paquete de revision"


def test_run_ingest_para_un_pdf_roto_dice_que_no_se_puede_leer(tmp_path):
    pdf = tmp_path / "roto.pdf"
    pdf.write_bytes(b"%PDF-1.4\nbasura sin xref ni objetos")
    with pytest.raises(PipelineError) as exc:
        ingest_cli.run_ingest(pdf, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA)
    assert exc.value.code == ingest_cli.PDF_ILEGIBLE


def test_el_worker_deja_el_pdf_escaneado_en_error_permanente_con_su_frase(
        tmp_path, grafo_vacio):
    """El recorrido de la cola de verdad: el trabajo termina FAILED a la
    primera (no se reintenta lo que no puede cambiar), con el codigo en su
    columna y una frase que dice que el OCR tampoco ha leido nada (F-3: el
    PDF en blanco pasa por el OCR local antes de pararse). Sin rutas."""
    pdf = tmp_path / "escaneado.pdf"
    pdf.write_bytes(make_pdf([[], []]))
    # La fuente va junto a su perfil, como la deja el catalogo en una boveda
    # plana: el trabajo lleva juego y el worker lo revalida (M-1, N-4) contra
    # ese perfil antes de leer el PDF.
    perfil = tmp_path / PERFIL.name
    perfil.write_bytes(PERFIL.read_bytes())
    catalogo = tmp_path / CATALOGO.name
    catalogo.write_bytes(CATALOGO.read_bytes())
    db = str(tmp_path / "jobs.db")
    job_store.init_db(db)
    job_id = job_store.create_job(
        "ws-cofradia", job_type="ingest_v3", db_path=db,
        payload={"source_path": str(pdf), "profile_path": str(perfil),
                 "catalog_path": str(catalogo), "workspace": "ws-cofradia"},
    )

    assert worker.run("w-p2-pdf", once=True, limit=1, db_path=db) == 1

    final = job_store.get_job(job_id, db_path=db)
    assert final["status"] == "failed", final
    assert final["attempts"] == 1, "un PDF escaneado no se arregla reintentando"
    assert final["error_code"] == "PDF_SIN_TEXTO_EXTRAIBLE"
    mensaje = final["error_message"] or ""
    assert mensaje.startswith("PDF_SIN_TEXTO_EXTRAIBLE: ")
    # F-3: el PDF en blanco YA ha pasado por el OCR local, y la frase lo dice.
    assert "OCR tampoco" in mensaje
    assert str(tmp_path) not in mensaje and "escaneado.pdf" not in mensaje
    assert "PDF_SIN_TEXTO_EXTRAIBLE" in ingest_v3.PERMANENTES
    assert "PDF_ILEGIBLE" in ingest_v3.PERMANENTES


# ===========================================================================
# 4. El Markdown y el texto siguen exactamente igual
# ===========================================================================

def _segmentacion_historica(texto: str) -> list[tuple]:
    """La segmentacion de antes de P2, reescrita aqui como testigo."""
    texto = normalize_newlines(texto)
    return [
        (parrafo, [(s, e, t) for s, e, t in split_sentences(parrafo)])
        for _, _, parrafo in split_paragraphs(texto)
    ]


def test_por_debajo_del_techo_la_segmentacion_es_la_de_siempre():
    casi_techo = ("Frase corta. " * 3000) + ("y" * 19_000) + "."
    for texto in (TEXT_FIXTURE, MARKDOWN_FIXTURE, NOTA.read_text(encoding="utf-8"),
                  casi_techo):
        nueva = [
            (d.text, [(f.start, f.end, f.literal_text) for f in d.fragments])
            for d in text_adapter.episodes_from_text(texto)
        ]
        assert nueva == _segmentacion_historica(texto)


def test_el_markdown_sigue_igual_por_el_nucleo():
    informe = ingest_cli.run_ingest(
        NOTA, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA)
    assert informe["run"]["source_kind"] == "MARKDOWN"
    # El `input_hash` del texto conserva su forma historica.
    assert informe["run"]["input_hash"] == sha256_hash(
        NOTA.read_bytes().decode("utf-8", errors="replace"))
    assert all(e["page"] is None for e in informe["episodes"])
    items = _items_exportados()
    assert items, "la nota de ejemplo ya no deja propuestas"
    for item in items:
        assert set(item["evidence"]) == {"start", "end", "literal_text"}, item["evidence"]


def test_el_input_hash_de_un_pdf_es_el_de_sus_bytes(tmp_path):
    pdf = tmp_path / "cronica.pdf"
    datos = make_pdf(PAGINAS_NOTA)
    pdf.write_bytes(datos)
    informe = ingest_cli.run_ingest(pdf, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA)
    assert informe["run"]["source_kind"] == "PDF"
    esperado = hashlib.sha256(datos).hexdigest()
    assert informe["run"]["input_hash"] == {"algorithm": "sha256", "value": esperado}
    assert informe["asset"]["content_hash"]["value"] == esperado
    assert {e["page"] for e in informe["episodes"]} == {1, 2, 3}
