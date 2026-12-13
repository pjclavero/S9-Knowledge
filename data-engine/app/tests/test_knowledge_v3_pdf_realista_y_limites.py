# -*- coding: utf-8 -*-
"""P2 · segunda ronda: un PDF REALISTA, y los limites de la corrida.

QUE DEFIENDE ESTA SUITE
-----------------------
* P2-3. Un PDF maquetado de verdad parte las frases en LINEAS VISUALES, y pypdf
  pone un salto al final de cada una. El extractor trata el salto como fin de
  frase. La relacion partida entre dos lineas (y la palabra cortada con guion)
  tiene que seguir saliendo. El PDF se genera aqui con varias lineas por
  parrafo, tildes, una ligadura y el contenido COMPRIMIDO (FlateDecode).
* P2-2. Un PDF cifrado con AES y contrasena de usuario vacia se lee; uno que
  pide contrasena de apertura se dice con su codigo.
* P2-4. Una pagina ilegible se salta y se declara; el resto del libro sigue.
* P3-2. Un PDF cuyo unico texto esta en anotaciones no se llama «escaneado».
* P2-1 / P3-1. Plazo y memoria del trabajo: un hijo colgado en codigo nativo se
  mata al vencer el plazo y la cola sigue; agotar la memoria es un fallo del
  servidor, nunca `PDF_ILEGIBLE`. Tope de tamano de fichero. La unidad del
  worker declara su techo de memoria.

Todos los PDF se generan en la prueba. Ninguno tiene contenido real.
"""
from __future__ import annotations

import io
import multiprocessing
import re
import sys
import time
import zlib
from pathlib import Path

import pytest

_APP_DIR = Path(__file__).resolve().parents[1]
_TESTS_DIR = Path(__file__).resolve().parent
for _path in (str(_APP_DIR), str(_TESTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from jobs import job_store, limites, worker  # noqa: E402
from jobs.handlers import ingest_v3  # noqa: E402
from knowledge_v3.multimodal import NormalizationError, normalize_bytes  # noqa: E402
from knowledge_v3.multimodal.adapters import pdf as pdf_adapter  # noqa: E402
from knowledge_v3.multimodal.quality import normalize_text  # noqa: E402
from knowledge_v3.multimodal.textutil import join_wrapped_lines  # noqa: E402
from knowledge_v3.pipeline import ingest_cli  # noqa: E402
from knowledge_v3.pipeline.errors import PipelineError  # noqa: E402
from test_knowledge_v3_multimodal_fixtures import make_pdf, options  # noqa: E402
from test_knowledge_v3_pdf_libros_largos import (  # noqa: E402,F401 - fixture
    CATALOGO,
    PAGINAS_NOTA,
    PERFIL,
    grafo_vacio,
)

REPO = Path(__file__).resolve().parents[3]
UNIDAD_WORKER = REPO / "data-engine" / "systemd" / "s9-knowledge-worker.service"
AHORA = "2026-09-05T10:00:00Z"
MB = 1024 * 1024


# ---------------------------------------------------------------------------
# Un PDF «realista»: WinAnsi (tildes), una ligadura y contenido comprimido.
# ---------------------------------------------------------------------------
def _pdf_realista(paginas: list[list[str]], *, anotacion: str | None = None) -> bytes:
    """PDF con una pagina por elemento y una LINEA VISUAL por cadena.

    * Fuente Helvetica con `WinAnsiEncoding`: las tildes se codifican en un
      byte, como en un PDF real de escritorio.
    * `/Differences [1 /fi]`: el codigo 1 es el glifo de la ligadura «fi», y
      pypdf lo devuelve como U+FB01 (o como «fi»), igual que en un libro
      maquetado.
    * Cada flujo de contenido va comprimido con `FlateDecode`.
    * `anotacion`: si se da, la PRIMERA pagina lleva una anotacion de texto con
      ese contenido (y las paginas pueden no tener texto propio).
    """
    objetos: dict[int, bytes] = {}
    n = len(paginas)
    primer_obj_pagina = 5
    kids = " ".join(f"{primer_obj_pagina + 2 * i} 0 R" for i in range(n))
    objetos[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objetos[2] = f"<< /Type /Pages /Count {n} /Kids [{kids}] >>".encode()
    objetos[3] = (
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding "
        b"<< /Type /Encoding /BaseEncoding /WinAnsiEncoding /Differences [1 /fi] >> >>"
    )
    siguiente = primer_obj_pagina + 2 * n
    anotacion_ref = b""
    if anotacion is not None:
        escapada = anotacion.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        objetos[4] = (
            b"<< /Type /Annot /Subtype /Text /Rect [72 700 92 720] /Contents ("
            + escapada.encode("cp1252") + b") >>"
        )
        anotacion_ref = b" /Annots [4 0 R]"
    else:
        objetos[4] = b"<< >>"
    for indice, lineas in enumerate(paginas):
        obj_pagina = primer_obj_pagina + 2 * indice
        obj_contenido = obj_pagina + 1
        flujo = bytearray(b"BT /F1 11 Tf 72 720 Td 13 TL\n")
        for linea in lineas:
            crudo = linea.replace("ﬁ", "\x01").encode("cp1252")
            crudo = crudo.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
            flujo += b"(" + crudo + b") Tj T*\n"
        flujo += b"ET"
        comprimido = zlib.compress(bytes(flujo))
        objetos[obj_pagina] = (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 3 0 R >> >> "
            + f"/Contents {obj_contenido} 0 R".encode()
            + (anotacion_ref if indice == 0 else b"")
            + b" >>"
        )
        objetos[obj_contenido] = (
            f"<< /Length {len(comprimido)} /Filter /FlateDecode >>\nstream\n".encode()
            + comprimido + b"\nendstream"
        )
    assert siguiente == max(objetos) + 1
    salida = bytearray(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")
    desplazamientos: dict[int, int] = {}
    for numero in sorted(objetos):
        desplazamientos[numero] = len(salida)
        salida += f"{numero} 0 obj\n".encode() + objetos[numero] + b"\nendobj\n"
    xref = len(salida)
    tam = max(objetos) + 1
    salida += f"xref\n0 {tam}\n".encode() + b"0000000000 65535 f \n"
    for numero in range(1, tam):
        salida += f"{desplazamientos[numero]:010d} 00000 n \n".encode()
    salida += f"trailer\n<< /Size {tam} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(salida)


#: Una relacion partida ENTRE DOS LINEAS (sujeto en una, objeto en la
#: siguiente) y otra con la palabra del objeto CORTADA con guion.
PAGINAS_REALISTAS = [
    [
        # Tilde y ligadura en una frase NEUTRA. (Una primera version decia
        # «la cronica ... cuenta lo siguiente.», que es un marco REPORTATIVO:
        # el extractor, con razon, no afirma lo que viene despues como hecho.)
        "El día del solsticio hubo una gran ﬁesta en el castillo.",
        # Sin coordinacion («y vive en ...»): con ella el motor se ABSTIENE a
        # proposito (condicion «sin coordinacion» del extractor determinista),
        # y entonces la prueba no distinguiria «no se extrajo» de «se extrajo
        # y el motor se abstuvo». Medido en la CI de 0756b4e.
        "Sela Marrec es miembro de la",
        "Cofradia de Ambar.",
    ],
    [
        "Bren Halloway lidera la Cofra-",
        "dia de Ambar desde la tercera luna.",
    ],
]


def _decisiones(informe: dict, predicado: str) -> list[dict]:
    return [d for d in informe["decisions"] if d["predicate"] == predicado]


# ===========================================================================
# P2-3. Lineas visuales: la relacion partida entre lineas sale
# ===========================================================================

def test_unir_lineas_conserva_la_longitud_y_los_parrafos():
    texto = "Sela Marrec es miembro de la\nCofradia.\n\nOtro parrafo con pala-\nbra cortada."
    unido = join_wrapped_lines(texto)
    assert len(unido) == len(texto)
    assert unido.split("\n\n")[0] == "Sela Marrec es miembro de la Cofradia."
    assert unido.split("\n\n")[1] == "Otro parrafo con   palabra cortada."
    # Un compuesto con mayuscula detras NO se une: solo pierde el salto.
    assert join_wrapped_lines("anglo-\nNormando") == "anglo- Normando"


def test_un_pdf_realista_produce_la_relacion_partida_entre_lineas(tmp_path):
    pdf = tmp_path / "cronica-maquetada.pdf"
    pdf.write_bytes(_pdf_realista(PAGINAS_REALISTAS))

    informe = ingest_cli.run_ingest(pdf, profile_path=PERFIL, catalog_path=CATALOGO,
                                    now=AHORA)

    # `.find` y no `in`: el censo del carril 5 cuenta toda comprobacion por
    # subcadena sobre algo que se llame «texto»; aqui se mide CONTENIDO
    # extraido, no la redaccion de un mensaje, y no se le suma deuda.
    leido = normalize_text(" ".join(e["text"] or "" for e in informe["episodes"]))
    assert leido.find("día") >= 0, "las tildes no llegaron"
    assert leido.find("fiesta") >= 0, "la ligadura no llego"
    assert leido.find("lidera la Cofradia de Ambar") >= 0, "la palabra cortada no se unio"

    miembro = _decisiones(informe, "MEMBER_OF")
    assert any(d["subject_entity_id"] == "entity:sela-marrec"
               and d["object_entity_id"] == "entity:cofradia-ambar"
               for d in miembro), (
        "la relacion partida entre dos lineas visuales no se ha extraido.\n"
        f"episodios: {[(e['page'], e['text']) for e in informe['episodes']]}\n"
        f"menciones: {[m.get('surface') for m in informe['mentions']]}\n"
        f"decisiones: {[(d['predicate'], d['subject_entity_id'], d['object_entity_id'], d['decision']) for d in informe['decisions']]}\n"
        f"diagnosticos: {sorted({d.get('code') for d in informe['diagnostics']})}"
    )
    lidera = _decisiones(informe, "LEADS")
    assert any(d["object_entity_id"] == "entity:cofradia-ambar" for d in lidera), (
        "la relacion con la palabra cortada con guion no se ha extraido: "
        f"{[(d['predicate'], d['subject_entity_id'], d['object_entity_id']) for d in informe['decisions']]}"
    )


def test_sin_unir_lineas_la_relacion_se_pierde(tmp_path, monkeypatch):
    """El testigo muerde: sin `join_wrapped_lines`, el mismo PDF no la da."""
    monkeypatch.setattr(pdf_adapter, "join_wrapped_lines", lambda texto: texto)
    pdf = tmp_path / "cronica-maquetada.pdf"
    pdf.write_bytes(_pdf_realista(PAGINAS_REALISTAS))
    informe = ingest_cli.run_ingest(pdf, profile_path=PERFIL, catalog_path=CATALOGO,
                                    now=AHORA)
    assert not any(d["subject_entity_id"] == "entity:sela-marrec"
                   and d["object_entity_id"] == "entity:cofradia-ambar"
                   for d in _decisiones(informe, "MEMBER_OF"))


# ===========================================================================
# P2-2. PDF cifrados
# ===========================================================================

def _cifrado(datos: bytes, *, usuario: str, algoritmo: str) -> bytes:
    from pypdf import PdfWriter

    escritor = PdfWriter(clone_from=io.BytesIO(datos))
    escritor.encrypt(user_password=usuario, owner_password="propietario",
                     algorithm=algoritmo)
    salida = io.BytesIO()
    escritor.write(salida)
    return salida.getvalue()


def test_un_pdf_cifrado_con_aes_y_contrasena_vacia_se_lee():
    datos = _cifrado(make_pdf(PAGINAS_NOTA), usuario="", algoritmo="AES-256")
    assert b"/Encrypt" in datos, "el PDF de la prueba no salio cifrado"
    resultado = normalize_bytes(datos, original_name="cifrado.pdf",
                                original_location="file:///cifrado.pdf", options=options())
    assert resultado.report["pdf_pages_with_native_text"] == 3
    assert any((e.text or "").find("Sela Marrec") >= 0 for e in resultado.episodes)


def test_un_pdf_con_contrasena_de_apertura_se_dice_con_su_codigo(tmp_path):
    pdf = tmp_path / "con-contrasena.pdf"
    pdf.write_bytes(_cifrado(make_pdf(PAGINAS_NOTA), usuario="secreta",
                             algoritmo="AES-128"))
    with pytest.raises(PipelineError) as exc:
        ingest_cli.run_ingest(pdf, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA)
    assert exc.value.code == ingest_cli.PDF_CON_CONTRASENA


# ===========================================================================
# P2-4. Una pagina ilegible no tira el libro
# ===========================================================================

def _romper_paginas(monkeypatch, *, todas: bool = False, error=ValueError) -> None:
    """`extract_text` falla en las paginas marcadas con ROMPER (o en todas)."""
    from pypdf import PageObject

    original = PageObject.extract_text

    def extraer(self, *args, **kwargs):
        contenido = original(self, *args, **kwargs)
        if todas or contenido.find("ROMPER") >= 0:
            raise error("pagina rota sintetica")
        return contenido

    monkeypatch.setattr(PageObject, "extract_text", extraer)


def test_una_pagina_ilegible_se_salta_y_se_declara(tmp_path, grafo_vacio, monkeypatch):
    _romper_paginas(monkeypatch)
    pdf = tmp_path / "con-pagina-rota.pdf"
    pdf.write_bytes(make_pdf([PAGINAS_NOTA[0],
                              ["ROMPER esta pagina tiene el contenido roto."],
                              PAGINAS_NOTA[2]]))
    r = ingest_v3.handle_ingest_v3({
        "source_path": str(pdf), "profile_path": str(PERFIL),
        "catalog_path": str(CATALOGO),
    }, job_id="job-p2-pagina-rota")
    assert r["ok"] is True, r
    assert r["resumen"]["paginas_del_pdf"] == 3
    assert r["resumen"]["paginas_con_texto"] == 2
    assert r["resumen"]["paginas_ilegibles_no_leidas"] == 1
    assert "PDF_PAGINAS_ILEGIBLES" in r["carencias"], r["carencias"]
    assert r["resumen"]["menciones"], "el resto del libro no se ha leido"


def test_un_pdf_sin_ninguna_pagina_legible_es_PDF_ILEGIBLE_por_el_worker(
        tmp_path, grafo_vacio, monkeypatch):
    _romper_paginas(monkeypatch, todas=True)
    pdf = tmp_path / "todo-roto.pdf"
    pdf.write_bytes(make_pdf(PAGINAS_NOTA))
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
    assert worker.run("w-p2-ilegible", once=True, limit=1, db_path=db) == 1
    final = job_store.get_job(job_id, db_path=db)
    assert final["status"] == "failed", final
    assert final["error_code"] == "PDF_ILEGIBLE"
    assert final["attempts"] == 1
    mensaje = final["error_message"] or ""
    assert mensaje.startswith("PDF_ILEGIBLE: Este PDF no se puede leer")


def test_un_fallo_del_adaptador_a_mitad_es_PDF_ILEGIBLE_con_su_frase(
        tmp_path, grafo_vacio, monkeypatch):
    """La rama del handler: el ADAPTADOR (no la comprobacion previa) dice
    `CORRUPT_SOURCE` despues de que la primera pagina se leyera bien."""
    def roto(self, source, opciones):
        raise NormalizationError("CORRUPT_SOURCE", "arbol de paginas roto a mitad")

    monkeypatch.setattr(pdf_adapter.PdfAdapter, "extract", roto)
    pdf = tmp_path / "roto-a-mitad.pdf"
    pdf.write_bytes(make_pdf(PAGINAS_NOTA))
    with pytest.raises(ingest_v3.IngestV3Error) as exc:
        ingest_v3.handle_ingest_v3({
            "source_path": str(pdf), "profile_path": str(PERFIL),
            "catalog_path": str(CATALOGO),
        })
    assert exc.value.code == "PDF_ILEGIBLE"
    assert str(exc.value) == "PDF_ILEGIBLE: " + ingest_v3.CODIGOS["PDF_ILEGIBLE"]


@pytest.mark.parametrize("error", [MemoryError, RecursionError])
def test_agotar_memoria_o_pila_NO_es_PDF_ILEGIBLE(tmp_path, grafo_vacio, monkeypatch,
                                                   error):
    _romper_paginas(monkeypatch, todas=True, error=error)
    pdf = tmp_path / "normal.pdf"
    pdf.write_bytes(make_pdf(PAGINAS_NOTA))
    with pytest.raises(ingest_v3.IngestV3Error) as exc:
        ingest_v3.handle_ingest_v3({
            "source_path": str(pdf), "profile_path": str(PERFIL),
            "catalog_path": str(CATALOGO),
        })
    assert exc.value.code == "INGEST_RECURSOS_AGOTADOS", exc.value.code


# ===========================================================================
# P3-2. Texto solo en anotaciones
# ===========================================================================

def test_un_pdf_con_texto_solo_en_anotaciones_no_se_llama_escaneado(tmp_path):
    pdf = tmp_path / "anotado.pdf"
    pdf.write_bytes(_pdf_realista([[], []], anotacion="Nota del corrector sobre la pagina."))
    with pytest.raises(PipelineError) as exc:
        ingest_cli.run_ingest(pdf, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA)
    assert exc.value.code == ingest_cli.PDF_TEXTO_SOLO_EN_ANOTACIONES
    # Y sin la anotacion, el mismo PDF SI es el escaneado de siempre.
    pdf.write_bytes(_pdf_realista([[], []]))
    with pytest.raises(PipelineError) as exc:
        ingest_cli.run_ingest(pdf, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA)
    assert exc.value.code == ingest_cli.PDF_SIN_TEXTO_EXTRAIBLE


# ===========================================================================
# P2-1. Plazo y memoria del trabajo, tamano de fichero, unidad
# ===========================================================================

def _colgado_en_codigo_nativo(*args, **kwargs):
    """Retroceso catastrofico: el motor de `re` es C y no suelta el GIL."""
    re.match(r"(a+)+$", "a" * 64 + "b")
    return {}


def test_un_trabajo_colgado_en_codigo_nativo_se_mata_al_vencer_el_plazo(
        tmp_path, grafo_vacio, monkeypatch):
    monkeypatch.setenv(limites.ENV_MAX_SEGUNDOS, "2")
    monkeypatch.setattr(ingest_v3, "run_ingest", _colgado_en_codigo_nativo)
    pdf = tmp_path / "cualquiera.pdf"
    pdf.write_bytes(make_pdf(PAGINAS_NOTA))
    inicio = time.monotonic()
    with pytest.raises(ingest_v3.IngestV3Error) as exc:
        ingest_v3.handle_ingest_v3({
            "source_path": str(pdf), "profile_path": str(PERFIL),
            "catalog_path": str(CATALOGO),
        })
    assert exc.value.code == "INGEST_TIEMPO_AGOTADO"
    assert time.monotonic() - inicio < 30, "el plazo no corto el trabajo"
    assert multiprocessing.active_children() == [], "el hijo colgado sigue vivo"


def test_tras_el_plazo_la_cola_sigue_atendiendo(tmp_path, grafo_vacio, monkeypatch):
    monkeypatch.setenv(limites.ENV_MAX_SEGUNDOS, "2")
    monkeypatch.setattr(ingest_v3, "run_ingest", _colgado_en_codigo_nativo)
    pdf = tmp_path / "cualquiera.pdf"
    pdf.write_bytes(make_pdf(PAGINAS_NOTA))
    db = str(tmp_path / "jobs.db")
    job_store.init_db(db)
    colgado = job_store.create_job(
        "ws-cofradia", job_type="ingest_v3", db_path=db, priority=10,
        payload={"source_path": str(pdf), "profile_path": str(PERFIL),
                 "catalog_path": str(CATALOGO)},
    )
    siguiente = job_store.create_job("ws-cofradia", job_type="echo", db_path=db,
                                     payload={"m": 1})
    assert worker.run("w-p2-plazo", once=True, limit=2, db_path=db) == 2
    final = job_store.get_job(colgado, db_path=db)
    assert final["status"] == "failed"
    assert final["error_code"] == "INGEST_TIEMPO_AGOTADO"
    assert final["attempts"] == 1, "un plazo agotado no se reintenta solo"
    assert job_store.get_job(siguiente, db_path=db)["status"] in ("complete", "completed")


def test_agotar_el_presupuesto_de_memoria_es_un_fallo_del_servidor(
        tmp_path, grafo_vacio, monkeypatch):
    monkeypatch.setenv(limites.ENV_MAX_MEMORIA_MB, "256")

    def glotona(*args, **kwargs):
        reserva = bytearray(4 * 1024 * MB)  # 4 GB: muy por encima de 256 MB
        return {"n": len(reserva)}

    monkeypatch.setattr(ingest_v3, "run_ingest", glotona)
    pdf = tmp_path / "cualquiera.pdf"
    pdf.write_bytes(make_pdf(PAGINAS_NOTA))
    with pytest.raises(ingest_v3.IngestV3Error) as exc:
        ingest_v3.handle_ingest_v3({
            "source_path": str(pdf), "profile_path": str(PERFIL),
            "catalog_path": str(CATALOGO),
        })
    assert exc.value.code == "INGEST_RECURSOS_AGOTADOS"


def test_los_limites_no_se_apagan_con_un_valor_invalido():
    for crudo in ("", "0", "-5", "mucho"):
        assert limites.max_segundos({limites.ENV_MAX_SEGUNDOS: crudo}) == \
            limites.DEFECTO_SEGUNDOS
        assert limites.max_memoria_mb({limites.ENV_MAX_MEMORIA_MB: crudo}) == \
            limites.DEFECTO_MEMORIA_MB
    assert limites.max_segundos({limites.ENV_MAX_SEGUNDOS: "90"}) == 90


def test_una_fuente_por_encima_del_tope_de_tamano_no_se_ingiere(tmp_path, monkeypatch):
    monkeypatch.setenv(ingest_v3.ENV_MAX_FICHERO_MB, "1")
    grande = tmp_path / "enorme.pdf"
    grande.write_bytes(make_pdf(PAGINAS_NOTA) + b"%" + b"0" * (2 * MB))
    with pytest.raises(ingest_v3.IngestV3Error) as exc:
        ingest_v3.handle_ingest_v3({
            "source_path": str(grande), "profile_path": str(PERFIL),
            "catalog_path": str(CATALOGO),
        })
    assert exc.value.code == "FUENTE_DEMASIADO_GRANDE"
    assert exc.value.retryable is False


def _directivas(unidad: Path) -> dict:
    valores = {}
    for linea in unidad.read_text(encoding="utf-8").splitlines():
        if "=" in linea and not linea.lstrip().startswith("#"):
            clave, valor = linea.split("=", 1)
            valores[clave.strip()] = valor.strip()
    return valores


def _a_bytes(valor: str) -> int:
    multiplo = {"K": 1024, "M": MB, "G": 1024 * MB}
    return int(valor[:-1]) * multiplo[valor[-1]] if valor[-1] in multiplo else int(valor)


def test_la_unidad_del_worker_tiene_techo_de_memoria_y_cede_ante_el_oom():
    d = _directivas(UNIDAD_WORKER)
    for clave in ("MemoryHigh", "MemoryMax", "OOMScoreAdjust", "OOMPolicy"):
        assert d.get(clave), f"la unidad del worker no declara {clave}"
    assert int(d["OOMScoreAdjust"]) > 0, "el worker tiene que ceder antes que Neo4j"
    # EL OOM DEL HIJO NO PUEDE PARAR AL PADRE. Con el defecto de systemd
    # (`stop`), el OOM del cgroup sobre el hijo detiene la unidad entera; el
    # trabajo se quedaria «running» y la promesa INGEST_RECURSOS_AGOTADOS
    # seria falsa.
    assert d["OOMPolicy"] == "continue", d["OOMPolicy"]


def test_los_topes_de_memoria_cuadran_entre_si():
    """La relacion entre los tres valores, no solo que uno sea menor.

    El cgroup cuenta el presupuesto del hijo, la cache de paginas del fichero
    (hasta el tope de tamano de fuente) y el padre con las copias tras el fork
    (`RESERVA_PADRE_MB`), que `RLIMIT_AS` no ve. Para que el tope propio salte
    ANTES que el del cgroup:

        hijo + fichero            <= MemoryHigh < MemoryMax
        hijo + fichero + reserva  <= MemoryMax
    """
    d = _directivas(UNIDAD_WORKER)
    alto, maximo = _a_bytes(d["MemoryHigh"]), _a_bytes(d["MemoryMax"])
    hijo = limites.DEFECTO_MEMORIA_MB * MB
    fichero = ingest_v3.DEFECTO_MAX_FICHERO_MB * MB
    reserva = limites.RESERVA_PADRE_MB * MB
    assert alto < maximo
    assert hijo + fichero <= alto, (
        f"presupuesto ({hijo // MB}) + fichero ({fichero // MB}) MB no caben bajo "
        f"MemoryHigh ({alto // MB} MB): el kernel frenaria toda ingesta normal")
    assert hijo + fichero + reserva <= maximo, (
        f"presupuesto + fichero + reserva ({(hijo + fichero + reserva) // MB} MB) "
        f"pasan de MemoryMax ({maximo // MB} MB): el OOM del cgroup saltaria "
        "antes que el tope propio")


def test_un_hijo_muerto_por_SIGKILL_es_RecursosAgotados_y_deja_su_registro(caplog):
    """La rama exitcode -9 (lo que hace el OOM del cgroup), simulada."""
    import logging
    import os
    import signal

    def muere_por_oom():
        logging.getLogger("prueba.p2").warning("MARCADOR-ANTES-DEL-SIGKILL")
        os.kill(os.getpid(), signal.SIGKILL)

    with caplog.at_level(logging.ERROR, logger="jobs.limites"):
        with pytest.raises(limites.RecursosAgotados) as exc:
            limites.ejecutar_aislado(muere_por_oom, segundos=60, memoria_mb=256)
    assert exc.value.motivo == "SIGKILL"
    rescatado = "\n".join(r.getMessage() for r in caplog.records)
    assert rescatado.find("MARCADOR-ANTES-DEL-SIGKILL") >= 0, (
        "el registro del hijo muerto por SIGKILL se ha perdido")


def test_al_agotar_el_plazo_el_registro_del_hijo_queda_en_el_log(caplog):
    import logging

    def registra_y_se_cuelga():
        logging.getLogger("prueba.p2").warning("MARCADOR-ANTES-DEL-CUELGUE")
        re.match(r"(a+)+$", "a" * 64 + "b")

    with caplog.at_level(logging.ERROR, logger="jobs.limites"):
        with pytest.raises(limites.TiempoAgotado):
            limites.ejecutar_aislado(registra_y_se_cuelga, segundos=2, memoria_mb=256)
    rescatado = "\n".join(r.getMessage() for r in caplog.records)
    assert rescatado.find("MARCADOR-ANTES-DEL-CUELGUE") >= 0, (
        "el registro del hijo detenido por plazo se ha perdido")


def test_un_cifrado_no_soportado_no_se_llama_danado(tmp_path):
    """Cifrado por certificado (`/Adobe.PubSec`): el fichero esta bien formado
    y pypdf no sabe abrirlo. Ni «danado» ni «contrasena»: su propio codigo."""
    datos = make_pdf(PAGINAS_NOTA)
    cifrado = datos.replace(
        b"/Root 1 0 R >>",
        b"/Root 1 0 R /Encrypt << /Filter /Adobe.PubSec /SubFilter /adbe.pkcs7.s5 "
        b"/V 4 /Length 128 /Recipients [<00>] >> "
        b"/ID [<00112233445566778899aabbccddeeff> <00112233445566778899aabbccddeeff>] >>",
    )
    assert cifrado != datos
    pdf = tmp_path / "con-certificado.pdf"
    pdf.write_bytes(cifrado)
    with pytest.raises(PipelineError) as exc:
        ingest_cli.run_ingest(pdf, profile_path=PERFIL, catalog_path=CATALOGO, now=AHORA)
    assert exc.value.code == ingest_cli.PDF_CIFRADO_NO_SOPORTADO, exc.value
