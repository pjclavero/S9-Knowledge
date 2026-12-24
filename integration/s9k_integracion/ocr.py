"""OCR local con Tesseract (subprocess) y rasterizado con pdftoppm, por página.

Copiado y adaptado de `legacy/v3/data-engine/app/knowledge_v3/`@v3-archivada:

- `multimodal/providers/tesseract.py`: búsqueda del binario, versión,
  `OMP_THREAD_LIMIT=1` por proceso, lectura de la salida TSV posicional
  (`_tokens_from_tsv`, `_normalized_bbox`), agrupación de palabras en líneas con
  caja y confianza (`_result_from_tokens`) y los diagnósticos que distinguen
  «se leyó y no hay texto» de un FALLO (`OCR_NO_TEXT_DETECTED`, `OCR_FALLIDO`,
  `OCR_TIEMPO_AGOTADO`);
- `multimodal/providers/rasterizer.py`: `pdftoppm` con `-gray -hide-annotations`,
  plazo por página y diagnóstico `OCR_PAGINA_NO_RASTERIZABLE`, imagen borrada en
  cuanto se ha leído;
- `multimodal/providers/_proceso.py`: lanzar sin shell, con plazo y en el mismo
  grupo de procesos;
- `ocr_config.py`: tabla `CODIGOS_DE_IDIOMA` y `codigo_tesseract`.

Diferencias: sin Pillow (no está en el lock). `pdftoppm` dibuja UNA página (o una
región con `-x -y -W -H`) a la resolución elegida y Tesseract lee el fichero; el
tamaño de la imagen lo da la fila de nivel 1 del TSV. Las líneas se agrupan por
(bloque, párrafo, línea) y los párrafos se separan por línea en blanco. La
paralelización es por página con un tope de procesos (`ConfigOcr.procesos`,
≤ 4) y cada página se guarda al terminar para poder reanudar.
No hay interpretación visual: esto lee texto, no describe imágenes.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Iterable, Sequence

from .paginas_pdf import PAGINA_ENTERA, Caja
from .recursos import carga_pesada

# ------------------------------------------------------------- diagnósticos
OCR_SIN_TEXTO = "OCR_NO_TEXT_DETECTED"          # se leyó y no hay texto
OCR_FALLIDO = "OCR_FALLIDO"
OCR_TIEMPO_AGOTADO = "OCR_TIEMPO_AGOTADO"
OCR_PAGINA_NO_RASTERIZABLE = "OCR_PAGINA_NO_RASTERIZABLE"
OCR_FUERA_DE_PLAZO = "OCR_FUERA_DE_PLAZO"       # no se empezó: pendiente, continuable

#: Una imagen con menos palabras fiables que esto se relee con texto disperso (`psm_disperso`).
PALABRAS_POBRE = 20

# ----------------------------------------------------------------- idiomas (V3)
CODIGOS_DE_IDIOMA = {"de": "deu", "en": "eng", "es": "spa", "fr": "fra", "it": "ita", "pt": "por"}
IDIOMA_POR_DEFECTO = "spa"


def codigo_tesseract(idioma: str) -> str:
    """`es`, `es-ES` o `spa` -> `spa`. Lo que no está en la tabla, tal cual."""
    base = (idioma or "").strip().split("-", 1)[0].lower()
    return CODIGOS_DE_IDIOMA.get(base, base)


def idiomas_tesseract(pedido: str | None) -> tuple[str, ...]:
    """`es+en` -> `("spa", "eng")`; vacío o `und` -> el idioma por defecto."""
    partes = [codigo_tesseract(p) for p in (pedido or "").split("+") if p.strip() and p.strip() != "und"]
    return tuple(dict.fromkeys(partes)) or (IDIOMA_POR_DEFECTO,)


class OcrNoDisponible(RuntimeError):
    """Tesseract o pdftoppm no están instalados, o falta un idioma pedido."""


def _which(nombre: str, configurado: str | None = None) -> str | None:
    if configurado:
        return configurado if Path(configurado).is_file() else None
    return shutil.which(nombre)


def _ejecutar(argv: Sequence[str], *, plazo_s: float) -> subprocess.CompletedProcess:
    """Sin shell, con plazo, en el mismo grupo de procesos; un solo hilo de OpenMP (V3 `_proceso`)."""
    return subprocess.run(list(argv), stdin=subprocess.DEVNULL, capture_output=True, check=True,
                          timeout=plazo_s, env={**os.environ, "OMP_THREAD_LIMIT": "1"})


# ------------------------------------------------------------- resultado OCR
@dataclass(frozen=True)
class LineaOcr:
    texto: str
    confianza: float          # media de sus palabras, 0-1
    caja: Caja                # normalizada sobre la PÁGINA
    palabras: int
    parrafo: tuple[int, int, int]   # (página tesseract, bloque, párrafo) para agrupar
    #: Procedencia: qué lectura la dio (`ocr@300ppp`, `relectura@400ppp`); None = la única lectura.
    lectura: str | None = None


@dataclass
class PaginaOcr:
    """Lo leído de una página (o de sus regiones)."""

    pagina: int
    lineas: list[LineaOcr] = field(default_factory=list)
    diagnostico: str | None = None            # None = leída con texto
    segundos: float = 0.0
    ancho_px: int | None = None
    alto_px: int | None = None
    dpi: int | None = None
    lineas_descartadas: int = 0               # baja confianza / sin alfanuméricos
    reanudada: bool = False
    psm: int | None = None

    @property
    def palabras(self) -> int:
        return sum(x.palabras for x in self.lineas)

    @property
    def confianza_media(self) -> float | None:
        n = self.palabras
        return round(sum(x.confianza * x.palabras for x in self.lineas) / n, 4) if n else None

    def a_json(self) -> dict:
        d = asdict(self)
        d["lineas"] = [{**asdict(x), "caja": asdict(x.caja), "parrafo": list(x.parrafo)} for x in self.lineas]
        return d

    @classmethod
    def de_json(cls, d: dict) -> "PaginaOcr":
        lineas = [LineaOcr(x["texto"], x["confianza"], Caja(**x["caja"]), x["palabras"], tuple(x["parrafo"]),
                           x.get("lectura")) for x in d.pop("lineas", [])]
        return cls(lineas=lineas, **{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


def lineas_de_tsv(tsv: str, *, region: Caja = PAGINA_ENTERA, confianza_minima: float = 0.0,
                  pagina_tsv: int | None = None) -> tuple[list[LineaOcr], int, int | None, int | None]:
    """TSV de Tesseract -> (líneas, descartadas, ancho_px, alto_px).

    Las cajas salen normalizadas sobre la imagen leída y se proyectan sobre la
    página con `region` (la caja de la región dentro de la página). Una línea
    sin ningún carácter alfanumérico o con confianza media por debajo de
    `confianza_minima` se descarta (y se cuenta).
    """
    filas = list(csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE))
    ancho = alto = None
    for f in filas:
        if f.get("level") == "1" and (pagina_tsv is None or f.get("page_num") == str(pagina_tsv)):
            try:
                ancho, alto = int(f["width"]), int(f["height"])
            except (KeyError, TypeError, ValueError):
                pass
            break
    if not ancho or not alto:
        return [], 0, None, None
    grupos: dict[tuple[int, int, int, int], list[tuple[str, float, Caja]]] = {}
    orden: list[tuple[int, int, int, int]] = []
    for f in filas:
        if f.get("level") != "5":
            continue
        if pagina_tsv is not None and f.get("page_num") != str(pagina_tsv):
            continue
        texto = (f.get("text") or "").strip()
        if not texto:
            continue
        try:
            conf = float(f["conf"])
            clave = tuple(int(f[k]) for k in ("page_num", "block_num", "par_num", "line_num"))
            x, y, w, h = (int(f[k]) for k in ("left", "top", "width", "height"))
        except (KeyError, TypeError, ValueError):
            continue
        if conf < 0:
            continue
        caja = Caja(region.x + x / ancho * region.w, region.y + y / alto * region.h,
                    w / ancho * region.w, h / alto * region.h)
        if clave not in grupos:
            grupos[clave] = []
            orden.append(clave)
        grupos[clave].append((texto, conf / 100.0, caja))
    lineas: list[LineaOcr] = []
    descartadas = 0
    for clave in orden:
        pal = grupos[clave]
        texto = " ".join(p[0] for p in pal)
        conf = sum(p[1] for p in pal) / len(pal)
        if not any(c.isalnum() for c in texto) or conf < confianza_minima:
            descartadas += 1
            continue
        x0 = min(p[2].x for p in pal)
        y0 = min(p[2].y for p in pal)
        x1 = max(p[2].x + p[2].w for p in pal)
        y1 = max(p[2].y + p[2].h for p in pal)
        caja = Caja(x0, y0, max(x1 - x0, 1e-6), max(y1 - y0, 1e-6)).recortada() or Caja(x0, y0, 1e-6, 1e-6)
        lineas.append(LineaOcr(texto, round(conf, 4), caja, len(pal), clave[:3]))
    return lineas, descartadas, ancho, alto


def texto_de_lineas(lineas: Sequence[LineaOcr]) -> tuple[str, list[tuple[int, int, int]]]:
    """Texto de la página y tramos `(inicio, fin, índice de línea)`.

    Líneas del mismo párrafo separadas por salto; párrafos por línea en blanco.
    Las posiciones son exactas en el texto devuelto (la unión de líneas partidas
    que aplica luego `join_wrapped_lines` conserva la longitud).
    """
    partes: list[str] = []
    tramos: list[tuple[int, int, int]] = []
    cursor = 0
    anterior = None
    for i, linea in enumerate(lineas):
        if partes:
            sep = "\n" if linea.parrafo == anterior else "\n\n"
            partes.append(sep)
            cursor += len(sep)
        partes.append(linea.texto)
        tramos.append((cursor, cursor + len(linea.texto), i))
        cursor += len(linea.texto)
        anterior = linea.parrafo
    return "".join(partes), tramos


# --------------------------------------------------------------- configuración
@dataclass(frozen=True)
class ConfigOcr:
    idiomas: tuple[str, ...] = (IDIOMA_POR_DEFECTO,)
    psm: int = 3                   # segmentación automática de página (columnas, títulos)
    dpi: int = 300                 # recomendado por Tesseract para texto impreso
    lado_maximo_px: int = 4200     # tope del lado largo dibujado (memoria y tiempo)
    procesos: int = 2              # páginas en paralelo (≤ 4; 6 vCPU / 8 GB)
    plazo_pagina_s: float = 180.0
    plazo_total_s: float | None = None
    #: Regiones de imagen en páginas mixtas: lo que Tesseract «lee» encima de un dibujo sale con
    #: confianza baja. La V3 usaba 0.6 (CONFIANZA_DE_TEXTO); medido en páginas mixtas reales, 0.6 deja
    #: pasar basura de ilustración (p. ej. una línea de 0.63 sin sentido) y se sube a 0.7.
    confianza_minima_region: float = 0.7
    #: Suelo para cualquier línea (página escaneada o imagen): por debajo es ruido de lectura
    #: (medido: el mapa de Molins da líneas de 0.0-0.09; un escaneo de libro, ~0.9). Se cuenta.
    confianza_minima_linea: float = 0.4
    #: Imagen con poco texto legible con `psm` (mapa, cartel): se reintenta con texto disperso.
    psm_disperso: int | None = 11
    dir_reanudacion: Path | None = None
    tesseract: str | None = None
    pdftoppm: str | None = None
    pdftotext: str | None = None

    def __post_init__(self) -> None:
        if not 1 <= self.procesos <= 4:
            raise ValueError("procesos debe estar entre 1 y 4")

    def clave(self, version: str) -> str:
        """Lo que cambia el resultado del OCR (para no reanudar con otra configuración)."""
        return "|".join([version, "+".join(self.idiomas), str(self.psm), str(self.dpi), str(self.lado_maximo_px),
                         str(self.confianza_minima_region), str(self.confianza_minima_linea)])


class MotorOcr:
    """Tesseract + pdftoppm locales. `OcrNoDisponible` si falta algo."""

    nombre = "tesseract"

    def __init__(self, config: ConfigOcr | None = None) -> None:
        self.config = config or ConfigOcr()
        self.tesseract = _which("tesseract", self.config.tesseract)
        if not self.tesseract:
            raise OcrNoDisponible("tesseract no está instalado")
        salida = _ejecutar([self.tesseract, "--version"], plazo_s=30)
        primera = ((salida.stdout or salida.stderr).decode("utf-8", "replace").splitlines() or [""])[0]
        self.version = primera.removeprefix("tesseract ").strip() or "desconocida"
        listado = _ejecutar([self.tesseract, "--list-langs"], plazo_s=30)
        instalados = {x.strip() for x in (listado.stdout + listado.stderr).decode("utf-8", "replace").splitlines()[1:]}
        faltan = [i for i in self.config.idiomas if i not in instalados]
        if faltan:
            raise OcrNoDisponible(f"idiomas de Tesseract no instalados: {faltan}")
        self.pdftoppm = _which("pdftoppm", self.config.pdftoppm)
        self.pdftotext = _which("pdftotext", self.config.pdftotext)

    @classmethod
    def si_disponible(cls, config: ConfigOcr | None = None) -> "MotorOcr | None":
        try:
            return cls(config)
        except (OcrNoDisponible, OSError, subprocess.SubprocessError):
            return None

    @property
    def descripcion(self) -> dict:
        return {"motor": self.nombre, "version": self.version, "idiomas": list(self.config.idiomas),
                "psm": self.config.psm, "dpi": self.config.dpi}

    # ------------------------------------------------------------ primitivas
    def _tsv(self, imagen: Path, dpi: int | None, psm: int | None = None, plazo_s: float | None = None) -> str:
        argv = [self.tesseract, str(imagen), "stdout", "-l", "+".join(self.config.idiomas),
                "--psm", str(psm or self.config.psm)]
        if dpi:
            argv += ["--dpi", str(dpi)]
        with carga_pesada("ocr", "OCR con Tesseract", vigente=True):
            return _ejecutar(argv + ["tsv"], plazo_s=plazo_s or self.config.plazo_pagina_s).stdout.decode(
                "utf-8", "replace")

    def leer_imagen(self, imagen: Path) -> list[PaginaOcr]:
        """Imagen con texto (PNG/JPG/TIFF; un TIFF multipágina da una página por fotograma)."""
        t0 = time.monotonic()
        suelo = self.config.confianza_minima_linea
        try:
            tsv = self._tsv(imagen, None)
        except subprocess.TimeoutExpired:
            return [PaginaOcr(1, diagnostico=OCR_TIEMPO_AGOTADO, segundos=time.monotonic() - t0)]
        except (subprocess.CalledProcessError, OSError):
            return [PaginaOcr(1, diagnostico=OCR_FALLIDO, segundos=time.monotonic() - t0)]
        paginas_tsv = sorted({int(f.split("\t")[1]) for f in tsv.splitlines()[1:]
                              if f.startswith("1\t") and f.split("\t")[1].isdigit()}) or [1]
        leidas = {n: lineas_de_tsv(tsv, pagina_tsv=n, confianza_minima=suelo) for n in paginas_tsv}
        psm_usado = {n: self.config.psm for n in paginas_tsv}
        pobres = [n for n, (lin, *_) in leidas.items() if sum(x.palabras for x in lin) < PALABRAS_POBRE]
        if pobres and self.config.psm_disperso and self.config.psm_disperso != self.config.psm:
            # Poco texto con la segmentación de página (mapa, cartel): texto disperso, y se queda
            # la lectura con más palabras fiables.
            try:
                tsv2 = self._tsv(imagen, None, self.config.psm_disperso)
            except (subprocess.SubprocessError, OSError):
                tsv2 = None
            for n in pobres if tsv2 else []:
                # Texto disperso = rótulos sobre un dibujo: el mismo umbral que las regiones de imagen.
                otra = lineas_de_tsv(tsv2, pagina_tsv=n,
                                     confianza_minima=max(suelo, self.config.confianza_minima_region))
                if sum(x.palabras for x in otra[0]) > sum(x.palabras for x in leidas[n][0]):
                    leidas[n] = otra
                    psm_usado[n] = self.config.psm_disperso
        segundos = (time.monotonic() - t0) / len(paginas_tsv)
        out = []
        for n in paginas_tsv:
            lineas, desc, w, h = leidas[n]
            p = PaginaOcr(n, lineas, None if lineas else OCR_SIN_TEXTO, round(segundos, 3), w, h, None, desc)
            p.psm = psm_usado[n]
            out.append(p)
        return out

    def dpi_para(self, ancho_pt: float, alto_pt: float) -> int:
        lado_pulgadas = max(ancho_pt, alto_pt) / 72.0
        if lado_pulgadas <= 0:
            return self.config.dpi
        return max(72, min(self.config.dpi, int(self.config.lado_maximo_px / lado_pulgadas)))

    def leer_pagina_pdf(self, pdf: Path, pagina: int, regiones: Sequence[Caja], ancho_pt: float,
                        alto_pt: float, *, confianza_minima: float = 0.0, dpi: int | None = None,
                        plazo_s: float | None = None) -> PaginaOcr:
        """Dibuja la página (o cada región) con pdftoppm y la lee con Tesseract. Una página, un fallo.

        `dpi` y `plazo_s`: los de una relectura (`releer_mayor_resolucion`, que ya aplica sus topes)."""
        if not self.pdftoppm:
            return PaginaOcr(pagina, diagnostico=OCR_PAGINA_NO_RASTERIZABLE)
        t0 = time.monotonic()
        dpi = self.dpi_para(ancho_pt, alto_pt) if dpi is None else dpi
        plazo = plazo_s or self.config.plazo_pagina_s
        ancho_px = max(1, round(ancho_pt / 72.0 * dpi))
        alto_px = max(1, round(alto_pt / 72.0 * dpi))
        resultado = PaginaOcr(pagina, dpi=dpi, ancho_px=ancho_px, alto_px=alto_px, psm=self.config.psm)
        with tempfile.TemporaryDirectory(prefix="s9k-ocr-") as carpeta:
            for i, reg in enumerate(regiones):
                raiz = Path(carpeta) / f"r{i}"
                argv = [self.pdftoppm, "-png", "-gray", "-hide-annotations", "-r", str(dpi),
                        "-f", str(pagina), "-l", str(pagina), "-singlefile"]
                completa = reg == PAGINA_ENTERA
                if not completa:
                    x, y = int(reg.x * ancho_px), int(reg.y * alto_px)
                    w, h = max(1, round(reg.w * ancho_px)), max(1, round(reg.h * alto_px))
                    argv += ["-x", str(x), "-y", str(y), "-W", str(w), "-H", str(h)]
                    # La caja de lo que se dibuja de verdad (redondeo a píxeles).
                    reg = Caja(x / ancho_px, y / alto_px, w / ancho_px, h / alto_px)
                try:
                    with carga_pesada("ocr", "rasterizado con pdftoppm", vigente=True):
                        _ejecutar(argv + [str(pdf), str(raiz)], plazo_s=plazo)
                except subprocess.TimeoutExpired:
                    return _con(resultado, OCR_TIEMPO_AGOTADO, t0)
                except (subprocess.CalledProcessError, OSError):
                    return _con(resultado, OCR_PAGINA_NO_RASTERIZABLE, t0)
                png = raiz.with_suffix(".png")
                if not png.is_file():
                    return _con(resultado, OCR_PAGINA_NO_RASTERIZABLE, t0)
                try:
                    tsv = self._tsv(png, dpi, plazo_s=plazo)
                except subprocess.TimeoutExpired:
                    return _con(resultado, OCR_TIEMPO_AGOTADO, t0)
                except (subprocess.CalledProcessError, OSError):
                    return _con(resultado, OCR_FALLIDO, t0)
                finally:
                    png.unlink(missing_ok=True)
                lineas, desc, _, _ = lineas_de_tsv(tsv, region=reg, confianza_minima=confianza_minima)
                # Párrafos de regiones distintas no se mezclan.
                resultado.lineas += [LineaOcr(x.texto, x.confianza, x.caja, x.palabras, (i, *x.parrafo[1:]))
                                     for x in lineas]
                resultado.lineas_descartadas += desc
        resultado.diagnostico = None if resultado.lineas else OCR_SIN_TEXTO
        resultado.segundos = round(time.monotonic() - t0, 3)
        return resultado

    def cajas_nativas(self, pdf: Path, pagina: int) -> list[Caja]:
        """Cajas de las palabras con texto nativo de la página (`pdftotext -bbox`). [] si no se puede."""
        from .paginas_pdf import cajas_de_pdftotext_bbox

        if not self.pdftotext:
            return []
        try:
            r = _ejecutar([self.pdftotext, "-bbox", "-f", str(pagina), "-l", str(pagina), str(pdf), "-"], plazo_s=60)
        except (subprocess.SubprocessError, OSError):
            return []
        return cajas_de_pdftotext_bbox(r.stdout.decode("utf-8", "replace"))


def _con(resultado: PaginaOcr, diagnostico: str, t0: float) -> PaginaOcr:
    resultado.lineas = []
    resultado.diagnostico = diagnostico
    resultado.segundos = round(time.monotonic() - t0, 3)
    return resultado


# ------------------------------------------------------- trabajo por páginas
@dataclass(frozen=True)
class TrabajoPagina:
    pagina: int
    regiones: tuple[Caja, ...]
    ancho_pt: float
    alto_pt: float
    confianza_minima: float = 0.0


def escribir_privado(ruta: Path, texto: str) -> None:
    """Escritura atómica de un intermedio con texto del documento: solo quien ejecuta lo lee (0600)."""
    tmp = ruta.with_name(f".{ruta.name}.tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
        f.write(texto)
    tmp.replace(ruta)


def directorio_privado(d: Path) -> Path:
    """Crea (o corrige) un directorio de intermedios: 0700."""
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


class Reanudacion:
    """Una página terminada se guarda en `<dir>/<clave>/p<n>.json` (escritura atómica, 0600 en un directorio 0700).
    Contiene texto del documento: la retención la aplica el worker (`Worker.limpiar_intermedios`)."""

    def __init__(self, raiz: Path | None, source_hash: str, clave_config: str) -> None:
        self.dir = None
        if raiz is not None:
            h = hashlib.sha256(f"{source_hash}|{clave_config}".encode()).hexdigest()[:24]
            directorio_privado(Path(raiz))
            self.dir = directorio_privado(Path(raiz) / h)

    def cargar(self, pagina: int) -> PaginaOcr | None:
        if self.dir is None:
            return None
        f = self.dir / f"p{pagina}.json"
        if not f.is_file():
            return None
        try:
            p = PaginaOcr.de_json(json.loads(f.read_text("utf-8")))
        except (ValueError, KeyError, TypeError):
            return None
        p.reanudada = True
        return p

    def guardar(self, p: PaginaOcr) -> None:
        # Solo lo definitivo: un tiempo agotado o un fallo se reintentan en la siguiente pasada.
        if self.dir is None or p.diagnostico not in (None, OCR_SIN_TEXTO):
            return
        escribir_privado(self.dir / f"p{p.pagina}.json", json.dumps(p.a_json(), ensure_ascii=False))

    def _ruta_relectura(self, pagina: int, clave: str) -> Path:
        return self.dir / f"r{pagina}-{hashlib.sha256(clave.encode()).hexdigest()[:16]}.json"

    def cargar_relectura(self, pagina: int, clave: str) -> tuple[PaginaOcr, dict] | None:
        """Relectura ya hecha de la página con los mismos topes (`clave`): página resultante e informe."""
        if self.dir is None:
            return None
        f = self._ruta_relectura(pagina, clave)
        if not f.is_file():
            return None
        try:
            d = json.loads(f.read_text("utf-8"))
            p = PaginaOcr.de_json(d["pagina"])
        except (ValueError, KeyError, TypeError):
            return None
        p.reanudada = True
        return p, {**d["informe"], "reanudada": True}

    def guardar_relectura(self, pagina: int, clave: str, p: PaginaOcr, informe: dict) -> None:
        """Solo una relectura ejecutada (no una omitida por un tope, que se reintenta en la siguiente pasada)."""
        if self.dir is None:
            return
        escribir_privado(self._ruta_relectura(pagina, clave),
                         json.dumps({"pagina": p.a_json(), "informe": informe}, ensure_ascii=False))


def leer_paginas_pdf(motor: MotorOcr, pdf: Path, trabajos: Iterable[TrabajoPagina], *,
                     reanudacion: Reanudacion | None = None) -> dict[int, PaginaOcr]:
    """OCR de las páginas pedidas, con `procesos` en paralelo, plazo total y reanudación."""
    cfg = motor.config
    limite = time.monotonic() + cfg.plazo_total_s if cfg.plazo_total_s else None
    out: dict[int, PaginaOcr] = {}
    pendientes: list[TrabajoPagina] = []
    for t in trabajos:
        previa = reanudacion.cargar(t.pagina) if reanudacion else None
        if previa is not None:
            out[t.pagina] = previa
        else:
            pendientes.append(t)

    def uno(t: TrabajoPagina) -> PaginaOcr:
        if limite is not None and time.monotonic() >= limite:
            return PaginaOcr(t.pagina, diagnostico=OCR_FUERA_DE_PLAZO)
        p = motor.leer_pagina_pdf(pdf, t.pagina, t.regiones, t.ancho_pt, t.alto_pt,
                                  confianza_minima=t.confianza_minima)
        if reanudacion:
            reanudacion.guardar(p)
        return p

    if cfg.procesos == 1 or len(pendientes) <= 1:
        for t in pendientes:
            out[t.pagina] = uno(t)
    else:
        with ThreadPoolExecutor(max_workers=cfg.procesos) as ex:
            for p in ex.map(uno, pendientes):
                out[p.pagina] = p
    return out


# ------------------------------------------------------------ relectura a mayor resolución
@dataclass(frozen=True)
class TopesRelectura:
    """Topes de la relectura de páginas o zonas de mala calidad. Provisionales hasta medirlos con OCR real."""

    dpi: int = 400                    # resolución pedida (`estructura.DPI_RELECTURA`)
    lado_maximo_px: int = 6000        # lado largo dibujado
    #: ancho × alto dibujado: acota la memoria de pdftoppm y de Tesseract (≈ 30 MB por imagen en gris).
    pixeles_max: int = 30_000_000
    plazo_pagina_s: float = 240.0     # por página releída (pdftoppm y Tesseract, cada uno)
    plazo_total_s: float = 900.0      # para todas las relecturas del documento
    paginas_max: int = 20             # páginas releídas como máximo por documento
    #: La relectura sustituye a la original solo si su confianza media gana al menos esto y conserva al menos
    #: `palabras_minimas` de sus palabras (más confianza perdiendo texto no es mejor lectura).
    mejora_minima: float = 0.02
    palabras_minimas: float = 0.8

    def dpi_para(self, ancho_pt: float, alto_pt: float) -> int:
        """Resolución de la relectura respetando el lado máximo y los píxeles máximos (0 si no se puede)."""
        w, h = ancho_pt / 72.0, alto_pt / 72.0
        if w <= 0 or h <= 0:
            return 0
        return max(0, min(self.dpi, int(self.lado_maximo_px / max(w, h)), int((self.pixeles_max / (w * h)) ** 0.5)))


def _media(lineas: Sequence[LineaOcr]) -> tuple[float | None, int]:
    n = sum(x.palabras for x in lineas)
    return (round(sum(x.confianza * x.palabras for x in lineas) / n, 4) if n else None), n


def _con_lectura(lineas: Sequence[LineaOcr], lectura: str, region: int | None = None) -> list[LineaOcr]:
    return [replace(x, lectura=x.lectura or lectura,
                    parrafo=x.parrafo if region is None else (region, *x.parrafo[1:])) for x in lineas]


def releer_mayor_resolucion(motor: "MotorOcr", pdf: Path, trabajos: Iterable[TrabajoPagina],
                            previas: dict[int, PaginaOcr], topes: TopesRelectura,
                            reloj=time.monotonic, reanudacion: "Reanudacion | None" = None
                            ) -> tuple[dict[int, PaginaOcr], dict[int, dict]]:
    """Relee a más resolución solo las páginas o zonas (regiones) cuya calidad pide `releer_mayor_resolucion`.

    Por zona se queda con UNA lectura completa (la original o la relectura), nunca mezcla líneas de dos. Cada
    línea conserva su caja sobre la página y su procedencia (`lectura`: `ocr@300ppp`, `relectura@400ppp`).
    Devuelve las páginas (las no releídas, sin tocar) y un informe por página con lo intentado y lo elegido.
    Con `reanudacion`, una relectura ya hecha con los mismos topes no se repite: se recupera con su informe."""
    from .estructura import calidad_ocr

    limite = reloj() + topes.plazo_total_s
    out, informe, releidas = dict(previas), {}, 0
    for t in trabajos:
        previa = previas.get(t.pagina)
        if previa is None or previa.diagnostico is not None:
            continue
        guardada = reanudacion.cargar_relectura(t.pagina, repr(topes)) if reanudacion else None
        if guardada is not None:
            out[t.pagina], informe[t.pagina] = guardada
            continue
        zonas = {i: [x for x in previa.lineas if x.parrafo[0] == i] for i in range(len(t.regiones))}
        un_bloque = len(t.regiones) == 1
        malas = [i for i, lin in zonas.items()
                 if calidad_ocr(lin, previa.dpi, previa.lineas_descartadas if un_bloque else 0)["decision"]
                 == "releer_mayor_resolucion"]
        if not malas:
            continue
        fila: dict = {"zonas_releidas": malas, "dpi_original": previa.dpi,
                      "calidad_inicial": calidad_ocr(previa.lineas, previa.dpi, previa.lineas_descartadas)}
        informe[t.pagina] = fila
        dpi = topes.dpi_para(t.ancho_pt, t.alto_pt)
        if dpi <= (previa.dpi or 0):
            fila["omitida"] = "tope_de_resolucion"
            continue
        if releidas >= topes.paginas_max:
            fila["omitida"] = "tope_de_paginas"
            continue
        if reloj() >= limite:
            fila["omitida"] = "tope_de_tiempo_total"
            continue
        releidas += 1
        nueva = motor.leer_pagina_pdf(pdf, t.pagina, [t.regiones[i] for i in malas], t.ancho_pt, t.alto_pt,
                                      confianza_minima=t.confianza_minima, dpi=dpi,
                                      plazo_s=min(topes.plazo_pagina_s, max(1.0, limite - reloj())))
        fila.update({"dpi_relectura": dpi, "pixeles": (nueva.ancho_px or 0) * (nueva.alto_px or 0),
                     "segundos": nueva.segundos, "diagnostico_relectura": nueva.diagnostico, "zonas": []})
        original = f"ocr@{previa.dpi}ppp" if previa.dpi else "ocr"
        lineas: list[LineaOcr] = []
        cambio = False
        for i in range(len(t.regiones)):
            vieja = _con_lectura(zonas[i], original)
            if i not in malas:
                lineas += vieja
                continue
            j = malas.index(i)
            otra = [x for x in nueva.lineas if x.parrafo[0] == j] if nueva.diagnostico is None else []
            (mv, pv), (mo, po) = _media(vieja), _media(otra)
            gana = (mo is not None and (mv is None or mo >= mv + topes.mejora_minima)
                    and po >= topes.palabras_minimas * pv)
            fila["zonas"].append({"region": i, "confianza_original": mv, "palabras_original": pv,
                                  "confianza_relectura": mo, "palabras_relectura": po,
                                  "elegida": "relectura" if gana else "original"})
            lineas += _con_lectura(otra, f"relectura@{dpi}ppp", i) if gana else vieja
            cambio |= gana
        if cambio:
            todo = un_bloque or len(malas) == len(t.regiones)
            out[t.pagina] = replace(previa, lineas=lineas, dpi=dpi if todo else previa.dpi,
                                    ancho_px=nueva.ancho_px if todo else previa.ancho_px,
                                    alto_px=nueva.alto_px if todo else previa.alto_px,
                                    lineas_descartadas=nueva.lineas_descartadas if todo else previa.lineas_descartadas,
                                    segundos=round(previa.segundos + (nueva.segundos or 0.0), 3))
        if reanudacion is not None:
            reanudacion.guardar_relectura(t.pagina, repr(topes), out[t.pagina], fila)
    return out, informe
