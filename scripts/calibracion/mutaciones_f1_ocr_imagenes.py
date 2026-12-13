"""Calibrador de F-1 / F-2 / F-3: imagenes con texto impreso y PDF escaneados
entran por el camino del PDF con OCR LOCAL, la region llega a la revision y al
resultado, y nada de una fuente sale a un proveedor externo (N-1).

Uso (desde un arbol LIMPIO; las mutaciones se revierten con `git checkout --`):

    python3 scripts/calibracion/mutaciones_f1_ocr_imagenes.py

Cada mutacion reintroduce UNO de los defectos que el paquete cierra --el PDF
escaneado vuelve a pararse sin OCR, el adaptador no recibe el OCR, una imagen
sin texto termina «bien» con cero, el proveedor externo recibe la imagen o la
pagina, la pagina o la region se pierden por el camino (exportacion, grafo,
visor), el handler confunde los codigos nuevos, la falta de Tesseract o del
idioma no se dice-- y exige que la suite falle con el PREFIJO de su causa
(`F1 <CAUSA>:`), no con un `repr` de pytest. Dos controles nulos (tocar un
comentario) tienen que seguir VERDES. Salida 0 = todas cazadas con su prefijo.

El OCR es REAL (Tesseract + `spa` + `pdftoppm`): el job que lo invoca los
instala. Sin ellos las pruebas FALLAN (`F1 SIN OCR EN EL BANCO`) y los
controles nulos salen rojos: el calibrador no se da por bueno sin banco.
"""
from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

INGEST_CLI = "data-engine/app/knowledge_v3/pipeline/ingest_cli.py"
REGISTRO = "data-engine/app/knowledge_v3/multimodal/registry.py"
ADAPTADOR_PDF = "data-engine/app/knowledge_v3/multimodal/adapters/pdf.py"
HANDLER = "data-engine/app/jobs/handlers/ingest_v3.py"
EXPORTADOR = "data-engine/app/knowledge_v3/review_export.py"
ESCRITOR = "data-engine/app/knowledge_v3/writer/provenance.py"
CONSOLA = "viewer/app/services/review_console_v2.py"
TARJETA = "viewer/app/templates/chassis/review_item.html"
RESULTADO = "viewer/app/services/result_provenance.py"
LECTOR = "viewer/app/providers/provenance_reader.py"
REGION = "viewer/app/evidence_region.py"
SALUD = "viewer/app/health/runner.py"
TEST = "data-engine/app/tests/test_f1_ocr_imagenes.py"
TEST_VISOR = "viewer/tests/test_f1_ocr_en_el_visor.py"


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
    (TEST,), None)

CONTROL_NULO_VISOR = Mutacion(
    "CONTROL NULO (visor): tocar un comentario no cambia nada",
    CONSOLA,
    "        # F-2: la REGION de la imagen o de la pagina escaneada de donde sale\n",
    "        # F-2: la REGION de la imagen o de la pagina escaneada (comentario tocado) de donde sale\n",
    (TEST_VISOR,), None)

MUTACIONES = [
    Mutacion("el PDF escaneado vuelve a pararse sin pasar por el OCR",
             INGEST_CLI,
             "    exigir_texto_en_pdf_escaneado(source, sonda, proveedor, rasterizador, options)\n",
             "    _pdf_sin_texto(source, sonda)\n",
             (TEST,), ("F1 PDF SIN OCR:",)),
    Mutacion("el registro no le da el OCR al adaptador PDF",
             REGISTRO,
             "            PdfAdapter(ocr_provider=visual_provider, rasterizer=pdf_rasterizer),\n",
             "            PdfAdapter(),\n",
             (TEST,), ("F1 PDF SIN OCR:", "F1 PDF MIXTO:")),
    Mutacion("la pagina leida con OCR pierde su numero",
             ADAPTADOR_PDF,
             '        region = VisualRegion(bbox=dict(FULL_PAGE_BBOX), region_id=f"p{page}", '
             "page=page)\n",
             '        region = VisualRegion(bbox=dict(FULL_PAGE_BBOX), region_id=f"p{page}", '
             "page=None)\n",
             (TEST,), ("F1 PAGINA PERDIDA:", "F1 PDF MIXTO:")),
    Mutacion("una imagen sin texto termina «bien» con cero propuestas",
             INGEST_CLI,
             "        exigir_texto_en_imagen(source, proveedor, options)\n",
             "        pass\n",
             (TEST,), ("F1 IMAGEN SIN TEXTO:",)),
    Mutacion("N-1: la ingesta entrega la imagen a un proveedor externo",
             INGEST_CLI,
             "        exigir_proveedor_permitido(\n"
             '            str(getattr(proveedor, "provider_kind", "") or ""), options)\n',
             "        pass\n",
             (TEST,), ("F1 PROVEEDOR EXTERNO:",)),
    Mutacion("N-1: el adaptador PDF entrega la pagina a un proveedor externo",
             ADAPTADOR_PDF,
             "            exigir_proveedor_permitido(\n"
             '                str(getattr(self.ocr_provider, "provider_kind", "") or ""), options\n'
             "            )\n",
             "            pass\n",
             (TEST,), ("F1 PROVEEDOR EXTERNO:",)),
    Mutacion("la region no llega al paquete de revision",
             EXPORTADOR,
             '        block["bbox"] = region\n',
             "        pass\n",
             (TEST,), ("F1 REGION PERDIDA:",)),
    Mutacion("la region no llega al grafo",
             ESCRITOR,
             '        if key == "bbox" and _is_bbox(value):\n',
             "        if False:\n",
             (TEST,), ("F1 REGION EN EL GRAFO:",)),
    Mutacion("la imagen suelta pierde su pagina",
             INGEST_CLI,
             "        payload=_region_de_imagen_suelta() if kind in KINDS_OCR_IMAGEN else None,\n",
             "        payload=None,\n",
             (TEST,), ("F1 PAGINA PERDIDA:",)),
    Mutacion("el handler convierte los codigos del OCR en «paquete invalido»",
             HANDLER,
             '        if nombre == "PipelineError" and codigo_pdf in _CODIGOS_OCR:\n',
             "        if False:\n",
             (TEST,), ("F1 CODIGO:",)),
    Mutacion("sin el idioma pedido se lee igual (o revienta sin decirlo)",
             INGEST_CLI,
             "    faltan = [i for i in idiomas if i not in instalados]\n",
             "    faltan = []\n",
             (TEST,), ("F1 SIN TESSERACT:",)),
    Mutacion("sin Tesseract el fallo no se traduce a OCR_NO_DISPONIBLE",
             INGEST_CLI,
             "    except (TesseractNotAvailable, OSError, subprocess.SubprocessError) as exc:\n",
             "    except ZeroDivisionError as exc:\n",
             (TEST,), ("F1 CODIGO:", "F1 SIN TESSERACT:")),
    Mutacion("la ficha de revision pierde la region",
             CONSOLA,
             '        "evidence_region": region_en_porcentaje(evidence.get("bbox")),\n',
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


def main() -> int:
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
        cazada = rc not in (0, 2) and any(p in salida for p in m.prefijos)
        print("%s  %s" % ("CAZADA " if cazada else "ESCAPA ", m.nombre))
        if not cazada:
            fallos += 1
            print("   rc=%s, esperado alguno de %s\n%s" % (rc, m.prefijos, salida[-1500:]))
    print("\n%d mutaciones, %d escapan" % (len(MUTACIONES), fallos))
    return 1 if fallos else 0


if __name__ == "__main__":
    raise SystemExit(main())
