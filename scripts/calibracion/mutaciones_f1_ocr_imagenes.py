"""Calibrador de F-1 / F-2 / F-3: imagenes con texto impreso y PDF escaneados
entran por el camino del PDF con OCR LOCAL, la region llega a la revision y al
resultado, y nada de una fuente sale a un proveedor que no sea local (N-1).

Uso (desde un arbol LIMPIO; las mutaciones se revierten con `git checkout --`):

    python3 scripts/calibracion/mutaciones_f1_ocr_imagenes.py

Cada mutacion reintroduce UNO de los defectos que el paquete cierra y exige
que las pruebas que lo vigilan FALLEN POR SU CAUSA: la linea de pytest tiene
que decir `AssertionError: F1 <CAUSA>:` o `Failed: F1 <CAUSA>:` (un `assert`
o un `pytest.fail` con el prefijo de la causa). No vale que el prefijo
aparezca en cualquier parte de la salida --un nombre de test, un mensaje de
otra prueba, un `repr`--: se busca como MENSAJE DE FALLO.

Cada mutacion corre SOLO las pruebas que la vigilan (ids de pytest), para que
el calibrador entero quepa en el plazo del job. Dos controles nulos (tocar un
comentario) tienen que seguir VERDES con esas mismas pruebas.

El OCR es REAL (Tesseract + `spa` + `pdftoppm`): el job que lo invoca los
instala. Sin ellos las pruebas FALLAN (`F1 SIN OCR EN EL BANCO`) y los
controles nulos salen rojos: el calibrador no se da por bueno sin banco.

Ninguna mutacion toca Neo4j: el viaje de la region al grafo REAL lo mide
`viewer/tests/test_f2_region_writer_a_visor_neo4j.py` en «Authz integration».
"""
from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

INGEST_CLI = "data-engine/app/knowledge_v3/pipeline/ingest_cli.py"
OCR_TEMPORAL = "data-engine/app/knowledge_v3/pipeline/ocr_temporal.py"
REGISTRO = "data-engine/app/knowledge_v3/multimodal/registry.py"
ADAPTADOR_PDF = "data-engine/app/knowledge_v3/multimodal/adapters/pdf.py"
ADAPTADOR_VISUAL = "data-engine/app/knowledge_v3/multimodal/adapters/visual.py"
TESSERACT = "data-engine/app/knowledge_v3/multimodal/providers/tesseract.py"
RASTERIZADOR = "data-engine/app/knowledge_v3/multimodal/providers/rasterizer.py"
PROCESO = "data-engine/app/knowledge_v3/multimodal/providers/_proceso.py"
HANDLER = "data-engine/app/jobs/handlers/ingest_v3.py"
EXPORTADOR = "data-engine/app/knowledge_v3/review_export.py"
ESCRITOR = "data-engine/app/knowledge_v3/writer/provenance.py"
CONSOLA = "viewer/app/services/review_console_v2.py"
TARJETA = "viewer/app/templates/chassis/review_item.html"
RESULTADO = "viewer/app/services/result_provenance.py"
LECTOR = "viewer/app/providers/provenance_reader.py"
REGION = "viewer/app/evidence_region.py"
SALUD = "viewer/app/health/runner.py"
CHECKS = "viewer/app/health/checks.py"
TEST = "data-engine/app/tests/test_f1_ocr_imagenes.py"
TEST_VISOR = "viewer/tests/test_f1_ocr_en_el_visor.py"


def t(*nombres: str) -> tuple:
    """Ids de pytest de la suite del motor."""
    return tuple(f"{TEST}::{n}" for n in nombres)


@dataclass(frozen=True)
class Mutacion:
    nombre: str
    fichero: str
    viejo: str
    nuevo: str
    suites: tuple
    prefijos: tuple | None


CONTROL_NULO = Mutacion(
    "CONTROL NULO (motor): tocar un comentario no cambia nada",
    INGEST_CLI,
    "    # F-1/F-3. Si esta corrida necesitaba o podia usar OCR, se dice si lo\n",
    "    # F-1/F-3. Si esta corrida necesitaba o podia usar OCR (comentario tocado), se dice si lo\n",
    t("test_una_imagen_con_texto_impreso_llega_a_propuestas_con_pagina_y_region",
      "test_un_tiff_de_tres_paginas_lee_la_2_y_la_3_y_declara_la_1",
      "test_si_la_pagina_1_agota_su_plazo_se_sigue_con_la_2"), None)

CONTROL_NULO_VISOR = Mutacion(
    "CONTROL NULO (visor): tocar un comentario no cambia nada",
    CONSOLA,
    "        # F-2: la REGION de la imagen o de la pagina escaneada de donde sale\n",
    "        # F-2: la REGION de la imagen o de la pagina escaneada (comentario tocado) de donde sale\n",
    (TEST_VISOR,), None)

MUTACIONES = [
    # --- primera ronda (anclas actualizadas) --------------------------------
    Mutacion("el PDF escaneado vuelve a pararse sin pasar por el OCR",
             INGEST_CLI,
             "    exigir_texto_en_pdf_escaneado(source, sonda, proveedor, rasterizador, options,\n"
             "                                  max_paginas=config.max_paginas)\n",
             "    _pdf_sin_texto(source, sonda)\n",
             t("test_un_pdf_escaneado_pasa_por_el_ocr_y_deja_propuestas_con_pagina_y_region"),
             ("F1 PDF SIN OCR:",)),
    Mutacion("el registro no le da el OCR al adaptador PDF",
             REGISTRO,
             "            PdfAdapter(ocr_provider=visual_provider, rasterizer=pdf_rasterizer,\n"
             "                       max_ocr_pages=pdf_ocr_max_pages),\n",
             "            PdfAdapter(),\n",
             t("test_un_pdf_escaneado_pasa_por_el_ocr_y_deja_propuestas_con_pagina_y_region",
               "test_en_un_pdf_mixto_solo_pasan_por_el_ocr_las_paginas_sin_texto"),
             ("F1 PDF SIN OCR:", "F1 PDF MIXTO:")),
    Mutacion("la pagina leida con OCR pierde su numero",
             ADAPTADOR_PDF,
             '        region = VisualRegion(bbox=dict(FULL_PAGE_BBOX), region_id=f"p{page}", '
             "page=page)\n",
             '        region = VisualRegion(bbox=dict(FULL_PAGE_BBOX), region_id=f"p{page}", '
             "page=None)\n",
             t("test_en_un_pdf_mixto_solo_pasan_por_el_ocr_las_paginas_sin_texto"),
             ("F1 PAGINA PERDIDA:", "F1 PDF MIXTO:")),
    Mutacion("una imagen sin texto termina «bien» con cero propuestas",
             INGEST_CLI,
             "        exigir_texto_en_imagen(source, proveedor, options)\n",
             "        pass\n",
             t("test_una_imagen_sin_texto_se_declara_sin_texto_y_no_deja_paquete",
               "test_run_ingest_dice_imagen_sin_texto_por_su_codigo"),
             ("F1 IMAGEN SIN TEXTO:",)),
    Mutacion("N-1: la ingesta entrega la imagen a un proveedor que no es local",
             INGEST_CLI,
             "        exigir_proveedor_permitido(\n"
             '            str(getattr(proveedor, "provider_kind", "") or ""), options)\n',
             "        pass\n",
             t("test_una_imagen_no_llega_a_un_proveedor_que_no_se_declara_local"),
             ("F1 PROVEEDOR EXTERNO:",)),
    Mutacion("N-1: el adaptador PDF entrega la pagina a un proveedor que no es local",
             ADAPTADOR_PDF,
             "            exigir_proveedor_permitido(\n"
             '                str(getattr(self.ocr_provider, "provider_kind", "") or ""), options\n'
             "            )\n",
             "            pass\n",
             t("test_el_adaptador_pdf_tampoco_entrega_una_pagina_a_un_proveedor_externo"),
             ("F1 PROVEEDOR EXTERNO:",)),
    Mutacion("la region no llega al paquete de revision",
             EXPORTADOR,
             '        block["bbox"] = region\n',
             "        pass\n",
             t("test_una_imagen_con_texto_impreso_llega_a_propuestas_con_pagina_y_region"),
             ("F1 REGION PERDIDA:",)),
    Mutacion("la region no llega al grafo",
             ESCRITOR,
             '        if key == "bbox" and _is_bbox(value):\n',
             "        if False:\n",
             t("test_la_region_llega_al_grafo_como_escalares_consultables"),
             ("F1 REGION EN EL GRAFO:",)),
    Mutacion("la imagen pierde sus paginas",
             INGEST_CLI,
             "        payload=(_regiones_de_la_imagen(data, max_paginas)\n"
             "                 if kind in KINDS_OCR_IMAGEN else None),\n",
             "        payload=None,\n",
             t("test_una_imagen_con_texto_impreso_llega_a_propuestas_con_pagina_y_region"),
             ("F1 PAGINA PERDIDA:",)),
    Mutacion("el handler convierte los codigos del OCR en «paquete invalido»",
             HANDLER,
             '        if nombre == "PipelineError" and codigo_pdf in _CODIGOS_OCR:\n',
             "        if False:\n",
             t("test_una_imagen_sin_texto_se_declara_sin_texto_y_no_deja_paquete"),
             ("F1 CODIGO:",)),
    Mutacion("sin el idioma pedido se lee igual (o revienta sin decirlo)",
             INGEST_CLI,
             "    faltan = [i for i in idiomas if i not in instalados]\n",
             "    faltan = []\n",
             t("test_sin_el_idioma_pedido_tambien_es_ocr_no_disponible"),
             ("F1 SIN TESSERACT:",)),
    Mutacion("sin Tesseract el fallo no se traduce a OCR_NO_DISPONIBLE",
             INGEST_CLI,
             "    except (TesseractNotAvailable, OSError, subprocess.SubprocessError) as exc:\n",
             "    except ZeroDivisionError as exc:\n",
             t("test_sin_tesseract_una_imagen_termina_con_un_error_claro",
               "test_sin_ocr_un_pdf_escaneado_termina_con_un_error_claro"),
             ("F1 CODIGO:", "F1 SIN TESSERACT:")),
    Mutacion("la ficha de revision pierde la region",
             CONSOLA,
             '        "evidence_region": region_en_porcentaje(evidence.get("bbox"), '
             'evidence.get("frame")),\n',
             '        "evidence_region": None,\n',
             (TEST_VISOR,), ("F1 REGION NO LLEGA A LA REVISION:",)),
    Mutacion("la tarjeta de revision no pinta la region",
             TARJETA,
             '    {% include "chassis/_region_de_la_evidencia.html" %}\n',
             "\n",
             (TEST_VISOR,), ("F1 REGION NO LLEGA A LA REVISION:",)),
    Mutacion("la ficha de procedencia del resultado pierde la region",
             RESULTADO,
             '        filas.append({"fragmento": fr, "episodio": episodio, "fuente": fuente,\n'
             '                      "region": region})\n',
             '        filas.append({"fragmento": fr, "episodio": episodio, "fuente": fuente,\n'
             '                      "region": None})\n',
             (TEST_VISOR,), ("F1 REGION NO LLEGA AL RESULTADO:",)),
    Mutacion("el lector del grafo no pide la region",
             LECTOR,
             '    "bbox_x", "bbox_y", "bbox_width", "bbox_height",\n',
             "",
             (TEST_VISOR,), ("F1 REGION NO LLEGA AL RESULTADO:",)),
    Mutacion("REGION INVENTADA: una caja que se sale de la imagen se pinta",
             REGION,
             '    if medidas["x"] + medidas["width"] > 1.0 + 1e-9:\n        return None\n',
             "",
             (TEST_VISOR,), ("F1 REGION INVENTADA:",)),
    Mutacion("la salud deja de mirar el OCR",
             SALUD,
             '    "ocr": lambda c: checks.check_ocr(**c),\n',
             "",
             (TEST_VISOR,), ("F1 SALUD:",)),

    # --- P1: imagenes de varias paginas -------------------------------------
    Mutacion("P1: el OCR lee siempre el primer fotograma del TIFF",
             TESSERACT,
             "                image.seek(page - 1)\n",
             "                pass\n",
             t("test_un_tiff_de_tres_paginas_lee_la_2_y_la_3_y_declara_la_1"),
             ("F1 TIFF MULTIPAGINA:",)),
    Mutacion("P1: una imagen de varias paginas se trata como de una",
             INGEST_CLI,
             "    total = paginas_de_la_imagen(data)\n",
             "    total = 1\n",
             t("test_un_tiff_de_tres_paginas_lee_la_2_y_la_3_y_declara_la_1"),
             ("F1 TIFF MULTIPAGINA:",)),

    # --- P2 · N-1 lista de permitidos ---------------------------------------
    Mutacion("N-1: la puerta vuelve a ser una lista de prohibidos (!= external)",
             ADAPTADOR_VISUAL,
             "    if provider_kind in PROVEEDORES_LOCALES:\n",
             '    if provider_kind != "external":\n',
             t("test_la_puerta_n1_es_una_lista_de_permitidos",
               "test_una_imagen_no_llega_a_un_proveedor_que_no_se_declara_local"),
             ("F1 PROVEEDOR EXTERNO:",)),
    Mutacion("N-1: la memoria del OCR esconde la clase del proveedor",
             INGEST_CLI,
             '        self.provider_kind = str(getattr(proveedor, "provider_kind", "") or "")\n',
             '        self.provider_kind = "local"\n',
             t("test_una_imagen_no_llega_a_un_proveedor_que_no_se_declara_local"),
             ("F1 PROVEEDOR EXTERNO:",)),
    Mutacion("N-1: la ingesta no comprueba el RESULTADO del OCR",
             INGEST_CLI,
             '            exigir_proveedor_permitido(str(resultado.provider or ""), options)\n',
             "            pass\n",
             t("test_la_comprobacion_posterior_rechaza_un_resultado_que_no_es_local"),
             ("F1 COMPROBACION POSTERIOR:",)),
    Mutacion("N-1: el adaptador PDF no comprueba el RESULTADO del OCR",
             ADAPTADOR_PDF,
             "        exigir_proveedor_permitido(result.provider, options)\n",
             "        pass\n",
             t("test_la_comprobacion_posterior_rechaza_un_resultado_que_no_es_local"),
             ("F1 COMPROBACION POSTERIOR:",)),
    Mutacion("N-1: la traza firma «local» lo que la puerta no admite",
             ADAPTADOR_VISUAL,
             "    }.get(provider_kind, Provider.EXTERNAL)\n",
             "    }.get(provider_kind, Provider.LOCAL)\n",
             t("test_la_traza_del_pdf_no_firma_local_lo_que_la_puerta_no_admite"),
             ("F1 TRAZA:",)),

    # --- P2 · procesos y temporales -----------------------------------------
    Mutacion("PROCESOS: el binario sale del grupo del trabajo (killpg no lo alcanza)",
             PROCESO,
             "        stdin=subprocess.DEVNULL,\n",
             "        stdin=subprocess.DEVNULL,\n        start_new_session=True,\n",
             t("test_los_binarios_del_ocr_corren_en_el_grupo_del_trabajo_y_con_plazo"),
             ("F1 PROCESOS:",)),
    Mutacion("TEMPORALES: Tesseract escribe fuera del directorio de la ingesta",
             INGEST_CLI,
             "            temp_dir=ocr_temporal.directorio(),\n",
             "",
             t("test_los_temporales_del_ocr_van_al_directorio_de_la_ingesta_y_se_borran"),
             ("F1 TEMPORALES:",)),
    Mutacion("TEMPORALES: la ingesta no borra su directorio al terminar",
             OCR_TEMPORAL,
             "                actual.cerrar()\n",
             "                pass\n",
             t("test_los_temporales_del_ocr_van_al_directorio_de_la_ingesta_y_se_borran"),
             ("F1 TEMPORALES:",)),
    Mutacion("TEMPORALES: la ingesta siguiente no limpia los huerfanos",
             OCR_TEMPORAL,
             "            limpiar_huerfanos(self.base)\n",
             "            pass\n",
             t("test_el_temporal_de_una_ingesta_matada_se_borra_al_arrancar_la_siguiente"),
             ("F1 TEMPORALES:",)),
    Mutacion("TEMPORALES: la limpieza borra el de un proceso VIVO",
             OCR_TEMPORAL,
             "        if pid == os.getpid() or _vivo(pid):\n",
             "        if pid == os.getpid():\n",
             t("test_el_temporal_de_una_ingesta_matada_se_borra_al_arrancar_la_siguiente"),
             ("F1 TEMPORALES:",)),

    # --- P2 · coste acotado -------------------------------------------------
    Mutacion("COSTE: el PDF se lee entero con OCR, sin tope",
             ADAPTADOR_PDF,
             "            a_leer = [pagina for pagina, _ in candidatas][: self.max_ocr_pages]\n",
             "            a_leer = [pagina for pagina, _ in candidatas]\n",
             t("test_el_pdf_lee_con_ocr_hasta_el_tope_y_declara_el_resto"),
             ("F1 TOPE DE PAGINAS:",)),
    Mutacion("COSTE: la sonda previa recorre el PDF entero",
             ADAPTADOR_PDF,
             "    tope = total if max_pages is None else max(1, min(total, int(max_pages)))\n",
             "    tope = total\n",
             t("test_la_sonda_previa_tiene_tope_de_paginas"),
             ("F1 TOPE DE PAGINAS:",)),
    Mutacion("COSTE: el PDF se dibuja pagina a pagina (una llamada por pagina)",
             RASTERIZADOR,
             "        for primera, ultima in _rangos(paginas, self._r.lote):\n",
             "        for primera, ultima in [(p, p) for p in paginas]:\n",
             t("test_el_pdf_se_escribe_una_vez_y_se_dibuja_por_rangos"),
             ("F1 COSTE:",)),
    Mutacion("COSTE: las paginas del tope se cuentan como «sin texto»",
             HANDLER,
             "        sin_texto = len([p for p in pendientes\n"
             "                         if str(p) not in fallidas and p not in fuera])\n",
             "        sin_texto = len(pendientes)\n",
             t("test_el_pdf_lee_con_ocr_hasta_el_tope_y_declara_el_resto"),
             ("F1 TOPE DE PAGINAS:",)),

    # --- P2 · imagenes enormes y fallos -------------------------------------
    Mutacion("ENORME: la imagen reducida proyecta sus cajas como si fuera la original",
             TESSERACT,
             "        return output.getvalue(), cropped.width, cropped.height, frame\n",
             "        return output.getvalue(), width, height, frame\n",
             t("test_una_imagen_grande_y_legitima_se_reduce_y_su_caja_sigue_en_su_sitio"),
             ("F1 IMAGEN ENORME:",)),
    Mutacion("ENORME: una bomba se dice «fallo del OCR», no «demasiado grande»",
             INGEST_CLI,
             '    if "OCR_IMAGEN_DEMASIADO_GRANDE" in diagnosticos:\n',
             "    if False:\n",
             t("test_una_bomba_de_descompresion_no_se_abre_y_tiene_su_codigo"),
             ("F1 IMAGEN ENORME:",)),
    Mutacion("ILEGIBLE: una imagen rota se dice «fallo del OCR»",
             INGEST_CLI,
             '    if diagnosticos == {"OCR_UNREADABLE_IMAGE"}:\n',
             "    if False:\n",
             t("test_una_imagen_ilegible_dice_imagen_ilegible"),
             ("F1 CODIGO:",)),
    Mutacion("FALLO: un OCR roto se llama «imagen sin texto»",
             INGEST_CLI,
             "    if fallos:\n        raise PipelineError(\n            \"input\",\n"
             "            f\"{OCR_FALLIDO}: el OCR local no ha podido leer {source.original_name}; \"\n",
             "    if False:\n        raise PipelineError(\n            \"input\",\n"
             "            f\"{OCR_FALLIDO}: el OCR local no ha podido leer {source.original_name}; \"\n",
             t("test_un_ocr_que_falla_no_se_llama_sin_texto"),
             ("F1 FALLO NO ES SIN TEXTO:",)),
    Mutacion("FALLO: el adaptador de imagen cuenta un fallo como pagina sin texto",
             ADAPTADOR_VISUAL,
             '                    if diagnostico in ("", "OCR_NO_TEXT_DETECTED", "NO_CONTENT_DETECTED"):\n',
             "                    if True:\n",
             t("test_un_fallo_de_una_pagina_del_tiff_se_declara_como_fallo_de_esa_pagina"),
             ("F1 FALLO NO ES SIN TEXTO:",)),
    Mutacion("PLAZO: la comprobacion previa se para en la primera pagina que falla",
             INGEST_CLI,
             '                fallos[pagina] = diagnostico or "OCR_PAGINA_NO_RASTERIZABLE"\n'
             "                continue\n",
             "                break\n",
             t("test_si_la_pagina_1_agota_su_plazo_se_sigue_con_la_2"),
             ("F1 PLAZO:",)),
    Mutacion("PLAZO: un lote que agota el plazo se da entero por perdido",
             RASTERIZADOR,
             "                if hechas is None and primera != ultima:\n",
             "                if False:\n",
             t("test_si_la_pagina_1_agota_su_plazo_se_sigue_con_la_2"),
             ("F1 PLAZO:",)),

    # --- P2 · orientacion ---------------------------------------------------
    Mutacion("EXIF: la foto se lee sin orientar",
             TESSERACT,
             "            return ImageOps.exif_transpose(image)\n",
             "            return image\n",
             t("test_una_foto_con_orientacion_exif_6_se_lee_derecha"),
             ("F1 EXIF:",)),

    # --- P2 · F-3 escaneo con pie nativo ------------------------------------
    Mutacion("F-3: una pagina que es una imagen se da por texto por su pie nativo",
             ADAPTADOR_PDF,
             '    if (len("".join(text.split())) <= TEXTO_RESIDUAL_MAX\n',
             "    if (False\n",
             t("test_una_pagina_escaneada_con_pie_nativo_pasa_por_el_ocr"),
             ("F1 ESCANEO CON PIE:",)),

    # --- P2 · F-2 marco -----------------------------------------------------
    Mutacion("MARCO: el paquete de revision no lleva el marco de la imagen",
             EXPORTADOR,
             '            block["frame"] = marco\n',
             "            pass\n",
             t("test_una_imagen_con_texto_impreso_llega_a_propuestas_con_pagina_y_region"),
             ("F1 MARCO:",)),
    Mutacion("MARCO: el marco no llega al grafo",
             ESCRITOR,
             '                    props[f"bbox_{campo}"] = medida\n',
             "                    pass\n",
             t("test_la_region_llega_al_grafo_como_escalares_consultables"),
             ("F1 MARCO:",)),
    Mutacion("MARCO: el visor pinta la caja sobre un cuadrado fijo",
             REGION,
             '        region["marco"] = marco\n',
             "        pass\n",
             (TEST_VISOR,), ("F1 MARCO:",)),

    # --- P3 -----------------------------------------------------------------
    Mutacion("P3: «necesita interpretacion visual» en una imagen de solo texto",
             HANDLER,
             '    if resumen.get("paginas_con_contenido_visual"):\n',
             '    if resumen.get("peticiones_visuales_sin_proveedor"):\n',
             t("test_la_interpretacion_visual_solo_se_reclama_si_hay_algo_que_no_es_texto"),
             ("F1 INTERPRETACION VISUAL:",)),
    Mutacion("P3: sin pdftoppm las paginas escaneadas no se declaran",
             HANDLER,
             '            and ocr.get("disponible") is False):\n',
             "            and False):\n",
             t("test_con_tesseract_pero_sin_pdftoppm_las_paginas_escaneadas_se_declaran",
               "test_un_pdf_mixto_sin_ocr_instalado_se_lee_y_dice_que_le_faltan_paginas"),
             ("F1 SIN PDFTOPPM:", "F1 PDF MIXTO:")),
    Mutacion("P3: la salud mira el entorno del VISOR, no el del worker",
             CHECKS,
             "    config = modulo.ConfiguracionOcr.desde_entorno(entorno)\n",
             "    config = modulo.ConfiguracionOcr.desde_entorno()\n",
             (TEST_VISOR,), ("F1 SALUD:",)),
    Mutacion("P3: sin el entorno del worker la salud se lo inventa",
             CHECKS,
             "    if modulo is None or entorno is None:\n",
             "    if modulo is None:\n",
             (TEST_VISOR,), ("F1 SALUD:",)),
]


def _leer(ruta: str) -> str:
    return (REPO / ruta).read_text(encoding="utf-8")


def _limpio() -> bool:
    r = subprocess.run(["git", "-C", str(REPO), "status", "--porcelain", "--untracked-files=no"],
                       capture_output=True, text=True, check=True)
    return not r.stdout.strip()


def _correr(suites: tuple) -> tuple:
    r = subprocess.run(
        [sys.executable, "-m", "pytest", *suites, "-q", "-p", "no:randomly", "--no-header",
         "-p", "no:cacheprovider"],
        cwd=str(REPO), capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def fallo_por_su_causa(salida: str, prefijos: tuple) -> bool:
    """¿Alguna prueba ha FALLADO con el mensaje de su causa?

    Solo cuenta como MENSAJE DE FALLO de pytest: `AssertionError: F1 X:`
    (un `assert` con su mensaje) o `Failed: F1 X:` (un `pytest.fail`). El
    prefijo suelto en cualquier parte de la salida no vale.
    """
    for prefijo in prefijos:
        if re.search(r"(?:AssertionError|Failed): " + re.escape(prefijo), salida):
            return True
    return False


def _con_mutacion(m: Mutacion) -> tuple:
    original = _leer(m.fichero)
    if original.count(m.viejo) != 1:
        return 2, "ANCLA PERDIDA O AMBIGUA: el texto a mutar aparece %d veces en %s (debe ser 1)" % (
            original.count(m.viejo), m.fichero)
    (REPO / m.fichero).write_text(original.replace(m.viejo, m.nuevo, 1), encoding="utf-8")
    try:
        return _correr(m.suites)
    finally:
        subprocess.run(["git", "-C", str(REPO), "checkout", "--", m.fichero], check=True)
        if _leer(m.fichero) != original:
            raise SystemExit("RESTAURACION FALLIDA en %s: revisa el arbol a mano" % m.fichero)


def _autoprueba() -> None:
    """El criterio no se fia del prefijo suelto: se comprueba antes de usarlo."""
    assert fallo_por_su_causa("E   AssertionError: F1 TOPE DE PAGINAS: x", ("F1 TOPE DE PAGINAS:",))
    assert fallo_por_su_causa("E   Failed: F1 PLAZO: x", ("F1 PLAZO:",))
    assert not fallo_por_su_causa("tests.py::test_x F1 PLAZO: aparece suelto", ("F1 PLAZO:",))
    assert not fallo_por_su_causa("E   KeyError: 'F1 PLAZO: x'", ("F1 PLAZO:",))


def main() -> int:
    _autoprueba()
    if not _limpio():
        print("ARBOL SUCIO: commitea antes (las mutaciones se revierten con git checkout --).")
        return 2
    for control in (CONTROL_NULO, CONTROL_NULO_VISOR):
        rc, salida = _con_mutacion(control)
        if rc != 0:
            print("CONTROL NULO ROJO (%s): el instrumento no sirve.\n%s" % (
                control.fichero, salida[-3000:]))
            return 2
        print("control nulo verde: %s" % control.fichero)
    fallos = 0
    for m in MUTACIONES:
        rc, salida = _con_mutacion(m)
        cazada = rc not in (0, 2) and fallo_por_su_causa(salida, m.prefijos)
        print("%s  %s" % ("CAZADA " if cazada else "ESCAPA ", m.nombre))
        if not cazada:
            fallos += 1
            print("   rc=%s, esperado un fallo con alguno de %s\n%s" % (
                rc, m.prefijos, salida[-1500:]))
    print("\n%d mutaciones, %d escapan" % (len(MUTACIONES), fallos))
    return 1 if fallos else 0


if __name__ == "__main__":
    raise SystemExit(main())
