"""Formularios sintéticos con verdad conocida y medición del OCR de formularios (no forma parte de la suite).

MEDICIÓN SINTÉTICA: formularios inventados, dibujados por código y degradados. No es una medida de la calidad de H1
ni sustituye a documentos reales.

    python integration/herramientas/formularios_sinteticos.py --salida DIR [--semilla 7] [--idiomas spa]
        [--dpi-ocr 300] [--solo NOMBRE ...] [--comparar-sin-formularios]

Necesita lo de `integration/requisitos-sistema.txt` (poppler-utils, tesseract-ocr, tesseract-ocr-spa) y una fuente
del sistema para la Helvetica estándar del PDF (poppler la sustituye por la que tenga fontconfig, p. ej. DejaVu o
Liberation, que traen los ejecutores de Ubuntu). Sin bibliotecas nuevas: numpy (ya instalado) y zlib.

Cada caso es un formulario inventado (etiqueta-valor pegados o separados, doble columna, casillas y una tabla) con
una degradación (ruido, giro, baja resolución, desenfoque, combinada, ilegible) o una página mixta (texto nativo
arriba y el formulario escaneado debajo). Se dibuja con pdftoppm, se degrada, se vuelve a meter como imagen en un
PDF «escaneado» y se lee con `leer_pdf` del producto dos veces: sin relectura y con relectura a mayor resolución.

Casos añadidos (1.1.0): página de confianza baja (el producto debe conservar el texto y marcarlo dudoso, no
descartarlo ni darlo por bueno), tabla con una celda en dos renglones (rejilla dudosa: texto por filas, sin separar
celdas) y el formulario como imagen suelta PNG y JPEG (dibujada con `pdftoppm -png/-jpeg`, leída con
`leer_imagen`). Las tablas pueden llevar una celda vacía, que debe seguir vacía.

Conjuntos: cada caso es de AJUSTE o de COMPROBACIÓN (fijo, no depende del resultado). Los umbrales solo se miran con
los de ajuste; los de comprobación dicen si lo ajustado generaliza. Los totales salen por conjunto.

Mide por campo y por página: acierto, omisión, invención, valor erróneo, casillas (estado), filas de tabla en orden
(y por celdas), señales de la página y la ganancia de la relectura. Escribe `formularios_sinteticos.json` y
`formularios_sinteticos.md` en `--salida`.
"""
from __future__ import annotations

import argparse
import difflib
import json
import math
import random
import re
import sys
import tempfile
import time
import unicodedata
import zlib
from dataclasses import dataclass, field
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(RAIZ / "integration"), str(RAIZ / "contracts")]

ANCHO_PT, ALTO_PT = 612.0, 792.0
VERSION = "1.1.0"
AVISO = "Medición sintética (formularios inventados y degradados por código): no es calidad de H1."

# ------------------------------------------------------------------ contenido inventado (genérico)
NOMBRES = ["Lucía", "Andrés", "Marta", "Julián", "Elena", "Tomás", "Irene", "Víctor", "Nuria", "Óscar"]
APELLIDOS = ["Ferrer", "Molina", "Garrido", "Navarro", "Campos", "Ibáñez", "Rey", "Soto", "Lozano", "Peña"]
LOCALIDADES = ["Villanueva del Prado", "Santa Olalla", "Robledo", "Fuentesaúco", "Valdelobos", "Castrillo"]
PROFESIONES = ["carpintera", "maestro", "enfermera", "agricultor", "delineante", "panadero"]
CONCEPTOS = ["Cuota anual", "Material", "Seguro", "Transporte", "Inscripción", "Fianza"]


def _datos(rng: random.Random) -> list[tuple[str, str]]:
    nombre = f"{rng.choice(NOMBRES)} {rng.choice(APELLIDOS)} {rng.choice(APELLIDOS)}"
    return [("Nombre", nombre),
            ("Fecha de nacimiento", f"{rng.randint(1, 28):02d}/{rng.randint(1, 12):02d}/{rng.randint(1940, 2005)}"),
            ("Localidad", rng.choice(LOCALIDADES)),
            ("Código postal", f"{rng.randint(1, 52):02d}{rng.randint(0, 999):03d}"),
            ("Teléfono", " ".join(f"{rng.randint(100, 999)}" for _ in range(3))),
            ("Profesión", rng.choice(PROFESIONES)),
            ("Número de socio", str(rng.randint(1000, 99999)))]


# ------------------------------------------------------------------ PDF vectorial mínimo
def _esc(texto: str) -> str:
    crudo = texto.encode("cp1252")
    return "".join(chr(b) if 32 <= b < 127 and chr(b) not in "()\\" else f"\\{b:03o}" for b in crudo)


@dataclass
class Lienzo:
    """Operadores PDF de una página (coordenadas en puntos, origen ARRIBA-izquierda para comodidad)."""

    ops: list[str] = field(default_factory=list)

    def texto(self, x: float, y: float, t: str, tam: float = 11) -> None:
        self.ops.append(f"BT /F1 {tam} Tf {x:.2f} {ALTO_PT - y:.2f} Td ({_esc(t)}) Tj ET")

    def linea(self, x0: float, y0: float, x1: float, y1: float, grosor: float = 0.8) -> None:
        self.ops.append(f"{grosor} w {x0:.2f} {ALTO_PT - y0:.2f} m {x1:.2f} {ALTO_PT - y1:.2f} l S")

    def recuadro(self, x: float, y: float, w: float, h: float, grosor: float = 1.0) -> None:
        self.ops.append(f"{grosor} w {x:.2f} {ALTO_PT - y - h:.2f} {w:.2f} {h:.2f} re S")


def pdf_de_paginas(paginas: list[dict]) -> bytes:
    """Cada página: {"ops": [str], "imagen": None | (x, y, w, h en puntos, origen abajo-izquierda), "pixeles":
    (ancho, alto, bytes gris 8 bits)}. Las imágenes van comprimidas (FlateDecode)."""
    objs: list[bytes | None] = [b"<< /Type /Catalog /Pages 2 0 R >>", None,
                                b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"]
    kids = []
    for p in paginas:
        recursos = "/Font << /F1 3 0 R >>"
        flujo = ""
        if p.get("imagen"):
            pw, ph, px = p["pixeles"]
            comp = zlib.compress(px, 6)
            objs.append(f"<< /Type /XObject /Subtype /Image /Width {pw} /Height {ph} /ColorSpace /DeviceGray "
                        f"/BitsPerComponent 8 /Filter /FlateDecode /Length {len(comp)} >>\nstream\n".encode("latin-1")
                        + comp + b"\nendstream")
            recursos += f" /XObject << /Im1 {len(objs)} 0 R >>"
            x, y, w, h = p["imagen"]
            flujo += f"q {w:.2f} 0 0 {h:.2f} {x:.2f} {y:.2f} cm /Im1 Do Q\n"
        flujo += "\n".join(p.get("ops") or [])
        datos = flujo.encode("latin-1")
        objs.append(f"<< /Length {len(datos)} >>\nstream\n".encode("latin-1") + datos + b"\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {ANCHO_PT:g} {ALTO_PT:g}] /Resources << {recursos} >> "
                    f"/Contents {len(objs)} 0 R >>".encode("latin-1"))
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode("latin-1")
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


# ------------------------------------------------------------------ formularios
DISPOSICIONES = ("pegado", "separado", "doble_columna")
CASILLA_PT = 10.0


def dibujar_formulario(disposicion: str, rng: random.Random, y0: float = 60.0,
                       celda_partida: bool = False) -> tuple[Lienzo, dict]:
    """Formulario inventado en puntos (origen arriba-izquierda) y su verdad, con posiciones normalizadas sobre la
    PÁGINA (0-1, origen arriba-izquierda). La tabla puede llevar una celda vacía (la verdad la tiene vacía: no se
    debe inventar). Con `celda_partida`, una celda ocupa dos renglones: la rejilla es dudosa y la verdad espera
    texto por filas, sin separar celdas (`verdad["tabla_por_celdas"]` = False)."""
    lz = Lienzo()
    verdad: dict = {"campos": [], "casillas": [], "tabla": []}
    lz.texto(60, y0, "SOLICITUD DE INSCRIPCIÓN", 15)
    y = y0 + 40
    datos = _datos(rng)
    if disposicion == "doble_columna":
        mitad = (len(datos) + 1) // 2
        for col, x in ((datos[:mitad], 60.0), (datos[mitad:], 330.0)):
            yy = y
            for etq, val in col:
                lz.texto(x, yy, f"{etq}: {val}")
                verdad["campos"].append({"etiqueta": etq, "valor": val, "y": (yy - 8) / ALTO_PT})
                yy += 26
        y += 26 * mitad
    else:
        for etq, val in datos:
            if disposicion == "pegado":
                lz.texto(60, y, f"{etq}: {val}")
            else:                       # separado: el valor en su subrayado, lejos de la etiqueta
                lz.texto(60, y, f"{etq}:")
                lz.texto(270, y, val)
                lz.linea(265, y + 4, 545, y + 4, 0.6)
            verdad["campos"].append({"etiqueta": etq, "valor": val, "y": (y - 8) / ALTO_PT})
            y += 28
    y += 10
    grupos = [("Estado civil:", ["Soltero", "Casado", "Viudo"], True),
              ("Avisos:", ["Correo", "Teléfono"], False), ("", ["Acepta las condiciones"], False)]
    for titulo, opciones, exclusivo in grupos:
        x = 60.0
        if titulo:
            lz.texto(x, y, titulo)
            x += 95
        marcas = [False] * len(opciones)
        if exclusivo:
            marcas[rng.randrange(len(opciones))] = True
        else:
            marcas = [rng.random() < 0.5 for _ in opciones]
        for op, m in zip(opciones, marcas):
            bx, by = x, y - CASILLA_PT + 1
            lz.recuadro(bx, by, CASILLA_PT, CASILLA_PT, 1.1)
            if m:
                lz.linea(bx + 2, by + 2, bx + CASILLA_PT - 2, by + CASILLA_PT - 2, 1.3)
                lz.linea(bx + 2, by + CASILLA_PT - 2, bx + CASILLA_PT - 2, by + 2, 1.3)
            lz.texto(bx + CASILLA_PT + 5, y, op)
            verdad["casillas"].append({"etiqueta": op, "marcada": m, "grupo": titulo.rstrip(":") or None,
                                       "x": (bx + CASILLA_PT / 2) / ANCHO_PT, "y": (by + CASILLA_PT / 2) / ALTO_PT})
            x += CASILLA_PT + 15 + 6.2 * len(op)
        y += 30
    # Tabla con rejilla: cabecera y tres filas.
    y += 6
    cols = [60.0, 260.0, 380.0, 540.0]
    filas = [["Concepto", "Cantidad", "Importe"]]
    for c in rng.sample(CONCEPTOS, 3):
        filas.append([c, str(rng.randint(1, 9)), f"{rng.randint(5, 300)},{rng.randint(0, 99):02d}"])
    if rng.random() < 0.5:
        filas[rng.randint(1, 3)][1] = ""                     # celda vacía: se queda vacía
    alto_fila = 30.0 if celda_partida else 22.0
    for i in range(len(filas) + 1):
        lz.linea(cols[0], y + i * alto_fila, cols[-1], y + i * alto_fila, 0.7)
    for c in cols:
        lz.linea(c, y, c, y + len(filas) * alto_fila, 0.7)
    for i, fila in enumerate(filas):
        for j, celda in enumerate(fila):
            if celda_partida and i == 2 and j == 0:          # dos renglones en una celda
                lz.texto(cols[j] + 6, y + i * alto_fila + 12, celda, 10.5)
                lz.texto(cols[j] + 6, y + i * alto_fila + 25, "(primer pago)", 9)
            elif celda:
                lz.texto(cols[j] + 6, y + i * alto_fila + 15, celda, 10.5)
    verdad["tabla"] = filas
    verdad["tabla_por_celdas"] = not celda_partida
    return lz, verdad


# ------------------------------------------------------------------ degradaciones (numpy, sin Pillow)
@dataclass(frozen=True)
class Degradacion:
    nombre: str
    dpi: int = 300            # resolución del «escaneo»
    ruido: float = 0.0        # desviación del ruido gaussiano (niveles de gris)
    sal_pimienta: float = 0.0  # fracción de píxeles invertidos
    giro: float = 0.0         # grados
    desenfoque: int = 0       # lado del filtro de caja (0 = no)
    ilegible: bool = False    # se espera que el producto la señale (revisión) y no invente
    dudosa: bool = False      # se espera texto conservado pero marcado dudoso (confianza baja)


DEGRADACIONES = (
    Degradacion("limpio"),
    Degradacion("ruido", ruido=28.0, sal_pimienta=0.004),
    Degradacion("giro", giro=1.6),
    Degradacion("baja_resolucion", dpi=110),
    Degradacion("desenfoque", dpi=200, desenfoque=3),
    Degradacion("combinada", dpi=150, ruido=18.0, giro=1.0, sal_pimienta=0.002),
    Degradacion("ilegible", dpi=60, ruido=95.0, desenfoque=5, sal_pimienta=0.05, ilegible=True),
    Degradacion("confianza_baja", dpi=150, ruido=60.0, desenfoque=3, sal_pimienta=0.015, dudosa=True),
)
CONJUNTOS = ("ajuste", "comprobacion")


def girar(img, grados: float):
    """Giro alrededor del centro, vecino más próximo, fondo blanco. Misma forma."""
    import numpy as np

    if not grados:
        return img.copy()
    h, w = img.shape
    a = math.radians(grados)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx, cy = (w - 1) / 2, (h - 1) / 2
    xs = np.cos(a) * (xx - cx) + np.sin(a) * (yy - cy) + cx
    ys = -np.sin(a) * (xx - cx) + np.cos(a) * (yy - cy) + cy
    xi, yi = np.rint(xs).astype(int), np.rint(ys).astype(int)
    dentro = (xi >= 0) & (xi < w) & (yi >= 0) & (yi < h)
    out = np.full_like(img, 255)
    out[dentro] = img[yi[dentro], xi[dentro]]
    return out


def punto_girado(u: float, v: float, grados: float, ancho_px: int, alto_px: int) -> tuple[float, float]:
    """Dónde acaba un punto normalizado (u, v) de la imagen tras `girar` (misma convención)."""
    if not grados:
        return u, v
    a = math.radians(grados)
    cx, cy = (ancho_px - 1) / 2, (alto_px - 1) / 2
    x, y = u * ancho_px - cx, v * alto_px - cy
    # `girar` muestrea en R(a)·p: el contenido en p acaba en R(-a)·p.
    xr = math.cos(a) * x - math.sin(a) * y
    yr = math.sin(a) * x + math.cos(a) * y
    return (xr + cx) / ancho_px, (yr + cy) / alto_px


def desenfocar(img, lado: int):
    import numpy as np

    if lado <= 1:
        return img.copy()
    f = img.astype(np.float32)
    k = lado // 2
    p = np.pad(f, k, mode="edge")
    acum = np.zeros_like(f)
    for dy in range(lado):
        for dx in range(lado):
            acum += p[dy:dy + f.shape[0], dx:dx + f.shape[1]]
    return np.clip(acum / (lado * lado), 0, 255).astype(np.uint8)


def degradar(img, d: Degradacion, semilla: int):
    import numpy as np

    rng = np.random.default_rng(semilla)
    out = girar(img, d.giro)
    out = desenfocar(out, d.desenfoque)
    if d.ruido:
        out = np.clip(out.astype(np.float32) + rng.normal(0, d.ruido, out.shape), 0, 255).astype(np.uint8)
    if d.sal_pimienta:
        m = rng.random(out.shape) < d.sal_pimienta
        out = out.copy()
        out[m] = 255 - out[m]
    return out


# ------------------------------------------------------------------ casos
@dataclass
class Caso:
    nombre: str
    disposicion: str
    degradacion: Degradacion
    mixto: bool
    vector: bytes                 # el formulario dibujado (vectorial), antes de escanearlo
    verdad: dict
    texto_nativo: list[str] = field(default_factory=list)   # mixto: líneas nativas de la cabecera
    conjunto: str = "ajuste"      # «ajuste» o «comprobacion» (fijo por caso)
    formato: str = "pdf"          # «pdf» (escaneado), «png» o «jpg» (imagen suelta)

    @property
    def region(self) -> tuple[float, float, float, float]:
        """Caja normalizada (x, y, w, h; origen arriba-izquierda) de la imagen escaneada en la página."""
        return (0.0, 0.22, 1.0, 0.78) if self.mixto else (0.0, 0.0, 1.0, 1.0)


def _degradacion(nombre: str) -> Degradacion:
    return next(d for d in DEGRADACIONES if d.nombre == nombre)


def casos(semilla: int = 7) -> list[Caso]:
    """Todos los casos, deterministas. El conjunto se reparte en damero sobre la rejilla disposición × degradación
    (cada degradación cae en los dos conjuntos) y alternando en cada grupo de casos añadidos."""
    out = []
    for i, (disp, deg) in enumerate((d, g) for d in DISPOSICIONES for g in DEGRADACIONES):
        rng = random.Random(semilla * 1000 + i)
        lz, verdad = dibujar_formulario(disp, rng)
        out.append(Caso(f"{disp}-{deg.nombre}", disp, deg, False, pdf_de_paginas([{"ops": lz.ops}]), verdad,
                        conjunto=CONJUNTOS[(i + i // len(DEGRADACIONES)) % 2]))   # en damero
    # Página mixta: cabecera nativa y el formulario (de la parte superior de la página) escaneado debajo.
    for j, deg in enumerate((DEGRADACIONES[0], DEGRADACIONES[5])):
        rng = random.Random(semilla * 1000 + 900 + j)
        lz, verdad = dibujar_formulario("pegado", rng)
        nativo = ["Registro de entrada número " + str(rng.randint(100, 999)),
                  "Documento recibido por la secretaría de la asociación."]
        out.append(Caso(f"mixto-{deg.nombre}", "pegado", deg, True, pdf_de_paginas([{"ops": lz.ops}]), verdad, nativo,
                        conjunto=CONJUNTOS[j % 2]))
    # Tabla con una celda en dos renglones: la rejilla es dudosa y se espera texto por filas.
    for j, nombre in enumerate(("limpio", "combinada")):
        rng = random.Random(semilla * 1000 + 950 + j)
        lz, verdad = dibujar_formulario("separado", rng, celda_partida=True)
        out.append(Caso(f"tabla_dudosa-{nombre}", "separado", _degradacion(nombre), False,
                        pdf_de_paginas([{"ops": lz.ops}]), verdad, conjunto=CONJUNTOS[j % 2]))
    # Imagen suelta (PNG y JPEG): casillas buscadas sin bibliotecas nuevas.
    for j, (formato, nombre) in enumerate((("png", "limpio"), ("png", "giro"), ("jpg", "ruido"), ("jpg", "limpio"))):
        rng = random.Random(semilla * 1000 + 970 + j)
        lz, verdad = dibujar_formulario("pegado", rng)
        out.append(Caso(f"imagen_{formato}-{nombre}", "pegado", _degradacion(nombre), False,
                        pdf_de_paginas([{"ops": lz.ops}]), verdad, conjunto=CONJUNTOS[j % 2], formato=formato))
    return out


def verdad_en_pagina(caso: Caso) -> dict:
    """La verdad con las posiciones donde acaban en la página escaneada (giro y región de la página mixta)."""
    d = caso.degradacion
    ancho_px = max(1, round(ANCHO_PT / 72 * d.dpi))
    alto_px = max(1, round(ALTO_PT / 72 * d.dpi))
    rx, ry, rw, rh = caso.region
    alto_img = max(1, round(alto_px * rh))          # la imagen escaneada: la parte superior (rh) del dibujo
    v = json.loads(json.dumps(caso.verdad))
    for c in v["casillas"]:
        u, w = punto_girado(c["x"], c["y"] / rh, d.giro, ancho_px, alto_img)
        c["x"], c["y"] = rx + u * rw, ry + w * rh
    for c in v["campos"]:
        c["y"] = ry + c["y"]
    return v


def escanear(caso: Caso, img) -> bytes:
    """El PDF «escaneado»: la imagen degradada a página completa (o en la región de la página mixta, con la
    cabecera en texto nativo)."""
    h, w = img.shape
    rx, ry, rw, rh = caso.region
    ops = []
    if caso.mixto:
        lz = Lienzo()
        for k, linea in enumerate(caso.texto_nativo):
            lz.texto(60, 60 + 22 * k, linea, 12)
        ops = lz.ops
    caja = (rx * ANCHO_PT, (1 - ry - rh) * ALTO_PT, rw * ANCHO_PT, rh * ALTO_PT)
    return pdf_de_paginas([{"ops": ops, "imagen": caja, "pixeles": (w, h, img.tobytes())}])


def recortar_region(img, caso: Caso):
    """Mixto: el formulario (parte superior de su página) se escala a la región que ocupa en la página mixta."""
    import numpy as np

    if not caso.mixto:
        return img
    h, w = img.shape
    _, _, _, rh = caso.region
    alto = max(1, round(h * rh))
    return np.ascontiguousarray(img[:alto, :])


# ------------------------------------------------------------------ puntuación (pura, probada)
def normalizar(t: str | None) -> str:
    t = unicodedata.normalize("NFC", t or "")
    return " ".join(t.casefold().replace("’", "'").split()).strip(" .:;")


def _parecido(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, normalizar(a), normalizar(b)).ratio()


def puntuar_campos(verdad: list[dict], extraidos: list[dict], umbral_etiqueta: float = 0.85) -> dict:
    """Etiqueta-valor: la etiqueta se empareja (parecido ≥ umbral, cada una una vez) y el valor se compara exacto
    tras normalizar espacios y mayúsculas. Un extraído sin pareja es invención; una verdad sin pareja, omisión."""
    libres = [e for e in extraidos if e.get("tipo") == "campo"]
    filas, cuenta = [], {"acierto": 0, "aproximado": 0, "valor_erroneo": 0, "sin_valor": 0, "omision": 0}
    for v in verdad:
        mejor = max(libres, key=lambda e: _parecido(e.get("etiqueta") or "", v["etiqueta"]), default=None)
        if mejor is None or _parecido(mejor.get("etiqueta") or "", v["etiqueta"]) < umbral_etiqueta:
            filas.append({"etiqueta": v["etiqueta"], "resultado": "omision"})
            cuenta["omision"] += 1
            continue
        libres.remove(mejor)
        val = mejor.get("valor")
        if val is None:
            r = "sin_valor"
        elif normalizar(val) == normalizar(v["valor"]):
            r = "acierto"
        elif _parecido(val, v["valor"]) >= 0.9:
            r = "aproximado"
        else:
            r = "valor_erroneo"
        cuenta[r] += 1
        filas.append({"etiqueta": v["etiqueta"], "resultado": r, "leido": val})
    cuenta["invencion"] = len(libres)
    cuenta["n"] = len(verdad)
    return {"cuenta": cuenta, "detalle": filas, "inventados": [{"etiqueta": e.get("etiqueta"), "valor": e.get("valor")}
                                                                for e in libres]}


def puntuar_casillas(verdad: list[dict], extraidos: list[dict], tolerancia_fila: float = 0.012) -> dict:
    """Casillas: se agrupan por fila (las de la verdad por su centro; las extraídas por la caja de su línea) y se
    comparan en orden de izquierda a derecha. Estado igual = acierto; distinto = estado_erroneo; de más en la
    lectura = invención; de menos = omisión."""
    ext = [e for e in extraidos if e.get("tipo") == "casilla"]
    lineas: dict[tuple, list[dict]] = {}
    for e in ext:
        c = e["caja"]
        lineas.setdefault((round(c["y"], 4), round(c["h"], 4), round(c["x"], 4)), []).append(e)
    filas_v: list[list[dict]] = []
    for c in sorted(verdad, key=lambda c: (c["y"], c["x"])):
        if filas_v and abs(filas_v[-1][0]["y"] - c["y"]) <= tolerancia_fila:
            filas_v[-1].append(c)
        else:
            filas_v.append([c])
    cuenta = {"acierto": 0, "estado_erroneo": 0, "omision": 0, "invencion": 0, "n": len(verdad)}
    usadas: set = set()
    for fila in filas_v:
        yc = sum(c["y"] for c in fila) / len(fila)
        cand = [k for k in lineas if k not in usadas and k[0] - tolerancia_fila <= yc <= k[0] + k[1] + tolerancia_fila]
        leidas = [e for k in sorted(cand, key=lambda k: k[2]) for e in lineas[k]]
        usadas.update(cand)
        fila = sorted(fila, key=lambda c: c["x"])
        for i, c in enumerate(fila):
            if i >= len(leidas):
                cuenta["omision"] += 1
            elif bool(leidas[i]["marcada"]) == c["marcada"]:
                cuenta["acierto"] += 1
            else:
                cuenta["estado_erroneo"] += 1
        cuenta["invencion"] += max(0, len(leidas) - len(fila))
    cuenta["invencion"] += sum(len(v) for k, v in lineas.items() if k not in usadas)
    return {"cuenta": cuenta}


def puntuar_tabla(filas: list[list[str]], texto: str, por_celdas: bool | None = None) -> dict:
    """Una fila está bien leída si sus celdas aparecen seguidas y en orden en el texto (espacios normalizados; el
    separador de celdas no cuenta). Con `por_celdas` (lo que dice la verdad sobre la rejilla) se mide además:
    rejilla fiable -> filas con cada valor en su columna (`a | b | c`, una celda vacía deja `| |`, nada inventado);
    rejilla dudosa -> que no aparezca ningún separador de celdas (no se finge una rejilla).
    Las celdas vacías de la verdad no cuentan como celdas que leer."""
    t = normalizar(texto.replace("|", " "))
    bien = sum(1 for f in filas if normalizar(" ".join(c for c in f if c)) in t)
    celdas = sum(1 for f in filas for c in f if c and normalizar(c) in t)
    out = {"filas": len(filas), "filas_en_orden": bien, "celdas": sum(1 for f in filas for c in f if c),
           "celdas_leidas": celdas}
    if por_celdas is True:
        tc = normalizar(texto)
        out["filas_por_celdas"] = sum(1 for f in filas if normalizar(" | ".join(f)) in tc)
    elif por_celdas is False:
        out["separador_en_rejilla_dudosa"] = int("|" in texto)
    return out


def puntuar_documento(caso: Caso, doc) -> dict:
    """Puntúa la lectura de un caso. `doc`: `DocumentoLeido` (o un objeto con `texto` e `informe_paginas`)."""
    v = verdad_en_pagina(caso)
    fila = (doc.informe_paginas or {}).get(1, {})
    extraidos = fila.get("campos_ocr") or []
    calidad = (fila.get("calidad_ocr") or {}).get("decision")
    rel = fila.get("relectura") or {}
    avisos = sorted({a.get("code") for a in (getattr(doc, "avisos_paginas", None) or []) if a.get("pagina") == 1})
    dudosa = bool(fila.get("texto_dudoso"))
    res = {"campos": puntuar_campos(v["campos"], extraidos), "casillas": puntuar_casillas(v["casillas"], extraidos),
           "tabla": puntuar_tabla(v["tabla"], doc.texto, v.get("tabla_por_celdas")),
           "senales": {"texto_dudoso": dudosa, "avisos": avisos,
                       "casillas_no_buscadas": fila.get("casillas_no_buscadas"),
                       "tramos_dudosos": sum(1 for t in getattr(doc, "tramos", []) if getattr(t, "dudoso", False)),
                       "esperada": "dudosa" if caso.degradacion.dudosa else
                                   "ilegible" if caso.degradacion.ilegible else "legible"},
           "pagina": {"calidad_ocr": calidad, "dpi": fila.get("dpi"), "confianza_media": fila.get("confianza_media"),
                      "sin_texto": 1 in (getattr(doc, "paginas_sin_texto", None) or []),
                      "releida": any(z.get("elegida") == "relectura" for z in rel.get("zonas", [])),
                      "relectura_omitida": rel.get("omitida")}}
    res["pagina"]["senalada"] = calidad == "revision_humana" or res["pagina"]["sin_texto"] or dudosa
    if caso.mixto:
        t = normalizar(doc.texto)
        res["nativo"] = {"lineas": len(caso.texto_nativo),
                         "una_vez": sum(1 for x in caso.texto_nativo if t.count(normalizar(x)) == 1)}
    return res


def ganancia(sin: dict, con: dict) -> dict:
    return {"campos_acierto": con["campos"]["cuenta"]["acierto"] - sin["campos"]["cuenta"]["acierto"],
            "campos_invencion": con["campos"]["cuenta"]["invencion"] - sin["campos"]["cuenta"]["invencion"],
            "casillas_acierto": con["casillas"]["cuenta"]["acierto"] - sin["casillas"]["cuenta"]["acierto"],
            "filas_en_orden": con["tabla"]["filas_en_orden"] - sin["tabla"]["filas_en_orden"]}


def resumen(resultados: list[dict]) -> dict:
    """Totales por tipo de campo y por degradación (con relectura, que es la lectura del producto)."""
    tot: dict = {}
    for r in resultados:
        if "error" in r:
            continue
        for clave in ("todas", f"conjunto:{r.get('conjunto', 'ajuste')}", r["degradacion"]):
            t = tot.setdefault(clave, {"paginas": 0, "campos": {}, "casillas": {}, "tabla": {}, "ganancia_relectura": {},
                                       "paginas_senaladas": 0, "paginas_releidas": 0, "paginas_texto_dudoso": 0})
            t["paginas"] += 1
            con = r["con_relectura"]
            for tipo in ("campos", "casillas"):
                for k, n in con[tipo]["cuenta"].items():
                    t[tipo][k] = t[tipo].get(k, 0) + n
            for k, n in con["tabla"].items():
                t["tabla"][k] = t["tabla"].get(k, 0) + n
            for k, n in r["ganancia_relectura"].items():
                t["ganancia_relectura"][k] = t["ganancia_relectura"].get(k, 0) + n
            t["paginas_senaladas"] += con["pagina"]["senalada"]
            t["paginas_releidas"] += con["pagina"]["releida"]
            t["paginas_texto_dudoso"] += con.get("senales", {}).get("texto_dudoso", False)
    return tot


def markdown(informe: dict) -> str:
    L = [f"# Formularios sintéticos — OCR de formularios ({informe['version']})", "", f"> **{AVISO}**", "",
         f"Semilla {informe['semilla']}, Tesseract {informe.get('tesseract')}, idiomas {informe['idiomas']}, "
         f"{informe['dpi_ocr']} ppp de primera lectura.", "",
         "## Por página (con relectura; Δ = ganancia de la relectura)", "",
         "| Caso (conjunto) | Campos ✓ | ≈ | Valor ✗ | Sin valor | Omisión | Invención | Casillas ✓ | Estado ✗ | Omisión | "
         "Invención | Filas tabla | Señalada | Releída | Δ campos | Δ casillas |",
         "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---:|---:|"]
    for r in informe["casos"]:
        if "error" in r:
            L.append(f"| {r['caso']} ({r.get('conjunto')}) | error: {r['error']} |" + " |" * 15)
            continue
        c, k, t, p, g = (r["con_relectura"]["campos"]["cuenta"], r["con_relectura"]["casillas"]["cuenta"],
                         r["con_relectura"]["tabla"], r["con_relectura"]["pagina"], r["ganancia_relectura"])
        L.append(f"| {r['caso']} ({r.get('conjunto')}) | {c['acierto']}/{c['n']} | {c['aproximado']} | {c['valor_erroneo']} | {c['sin_valor']} | "
                 f"{c['omision']} | {c['invencion']} | {k['acierto']}/{k['n']} | {k['estado_erroneo']} | {k['omision']} | "
                 f"{k['invencion']} | {t['filas_en_orden']}/{t['filas']} | {'sí' if p['senalada'] else 'no'} | "
                 f"{'sí' if p['releida'] else 'no'} | {g['campos_acierto']:+d} | {g['casillas_acierto']:+d} |")
    L += ["", "## Señales y tablas por página", "",
          "| Caso | Esperada | Texto dudoso | Tramos dudosos | Avisos | Casillas no buscadas | Filas por celdas | "
          "Separador en rejilla dudosa |", "|---|---|---|---:|---|---|---:|---:|"]
    for r in informe["casos"]:
        if "error" in r:
            continue
        s, t = r["con_relectura"].get("senales", {}), r["con_relectura"]["tabla"]
        L.append(f"| {r['caso']} | {s.get('esperada')} | {'sí' if s.get('texto_dudoso') else 'no'} | "
                 f"{s.get('tramos_dudosos', 0)} | {', '.join(s.get('avisos') or []) or '—'} | "
                 f"{s.get('casillas_no_buscadas') or '—'} | "
                 f"{t['filas_por_celdas'] if 'filas_por_celdas' in t else '—'}"
                 f"{'/' + str(t['filas']) if 'filas_por_celdas' in t else ''} | "
                 f"{t.get('separador_en_rejilla_dudosa', '—')} |")
    L += ["", "## Totales por conjunto y por degradación (con relectura)", "",
          "Los umbrales se miran SOLO con `conjunto:ajuste`; `conjunto:comprobacion` dice si generalizan.", "",
          "| Degradación | Páginas | Campos ✓ | Omisión | Invención | Casillas ✓ | Casillas invención | Filas tabla | "
          "Señaladas | Texto dudoso | Releídas | Δ campos | Δ casillas |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for nombre, t in informe["totales"].items():
        c, k, g = t["campos"], t["casillas"], t["ganancia_relectura"]
        L.append(f"| {nombre} | {t['paginas']} | {c.get('acierto', 0)}/{c.get('n', 0)} | {c.get('omision', 0)} | "
                 f"{c.get('invencion', 0)} | {k.get('acierto', 0)}/{k.get('n', 0)} | {k.get('invencion', 0)} | "
                 f"{t['tabla'].get('filas_en_orden', 0)}/{t['tabla'].get('filas', 0)} | {t['paginas_senaladas']} | "
                 f"{t['paginas_texto_dudoso']} | {t['paginas_releidas']} | {g.get('campos_acierto', 0):+d} | {g.get('casillas_acierto', 0):+d} |")
    if informe.get("sin_formularios"):
        L += ["", "## Sin el análisis de formularios (casillas dibujadas y unión etiqueta-valor desactivados)", "",
              json.dumps(informe["sin_formularios"], ensure_ascii=False)]
    return "\n".join(L) + "\n"


# ------------------------------------------------------------------ ejecución (OCR real)
def dibujar(pdf: bytes, dpi: int, carpeta: Path):
    """El formulario vectorial dibujado en gris con pdftoppm (carga pesada declarada)."""
    import subprocess

    from s9k_integracion.ocr import leer_pgm
    from s9k_integracion.recursos import carga_pesada

    (carpeta / "v.pdf").write_bytes(pdf)
    with carga_pesada("ocr", "dibujado de formularios sintéticos", vigente=True):
        subprocess.run(["pdftoppm", "-gray", "-r", str(dpi), "-singlefile", str(carpeta / "v.pdf"),
                        str(carpeta / "v")], check=True, capture_output=True, timeout=120)
    return leer_pgm(carpeta / "v.pgm")


def imagen_suelta(pdf: bytes, formato: str, dpi: int, carpeta: Path) -> bytes:
    """La página escaneada como imagen suelta PNG o JPEG en gris, con su resolución (pdftoppm, ya declarado)."""
    import subprocess

    from s9k_integracion.recursos import carga_pesada

    (carpeta / "e.pdf").write_bytes(pdf)
    opcion, ext = {"png": ("-png", ".png"), "jpg": ("-jpeg", ".jpg")}[formato]
    with carga_pesada("ocr", "imagen suelta de un formulario sintético", vigente=True):
        subprocess.run(["pdftoppm", "-gray", opcion, "-r", str(dpi), "-singlefile", str(carpeta / "e.pdf"),
                        str(carpeta / "e")], check=True, capture_output=True, timeout=120)
    return (carpeta / "e").with_suffix(ext).read_bytes()


def ejecutar(semilla: int, idiomas: tuple[str, ...], dpi_ocr: int, solo: list[str] | None,
             formularios: bool = True) -> list[dict]:
    from s9k_integracion.documentos import leer_imagen, leer_pdf
    from s9k_integracion.ocr import ConfigOcr, MotorOcr, TopesRelectura

    motor = MotorOcr(ConfigOcr(idiomas=idiomas, procesos=1, dpi=dpi_ocr, formularios=formularios))
    out = []
    for caso in casos(semilla):
        if solo and caso.nombre not in solo:
            continue
        fila: dict = {"caso": caso.nombre, "disposicion": caso.disposicion, "degradacion": caso.degradacion.nombre,
                      "mixto": caso.mixto, "conjunto": caso.conjunto, "formato": caso.formato}
        try:
            with tempfile.TemporaryDirectory(prefix="s9k-form-") as d:
                img = degradar(recortar_region(dibujar(caso.vector, caso.degradacion.dpi, Path(d)), caso),
                               caso.degradacion, semilla)
                pdf = escanear(caso, img)
                t0 = time.monotonic()
                if caso.formato == "pdf":
                    sin = leer_pdf(pdf, nombre=f"{caso.nombre}.pdf", ocr=motor, relectura=None)
                    t1 = time.monotonic()
                    con = leer_pdf(pdf, nombre=f"{caso.nombre}.pdf", ocr=motor, relectura=TopesRelectura())
                else:           # imagen suelta: sin relectura (no la hay para imágenes)
                    datos = imagen_suelta(pdf, caso.formato, caso.degradacion.dpi, Path(d))
                    sin = con = leer_imagen(datos, nombre=f"{caso.nombre}.{caso.formato}", ocr=motor)
                    t1 = time.monotonic()
                t2 = time.monotonic()
            fila["sin_relectura"] = puntuar_documento(caso, sin)
            fila["con_relectura"] = puntuar_documento(caso, con)
            fila["ganancia_relectura"] = ganancia(fila["sin_relectura"], fila["con_relectura"])
            fila["segundos"] = {"sin_relectura": round(t1 - t0, 2), "con_relectura": round(t2 - t1, 2)}
        except Exception as exc:  # noqa: BLE001 - un caso que falla se informa y no tumba la medición
            fila["error"] = f"{type(exc).__name__}: {exc}"[:300]
        out.append(fila)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="formularios_sinteticos")
    ap.add_argument("--salida", type=Path, required=True)
    ap.add_argument("--semilla", type=int, default=7)
    ap.add_argument("--idiomas", default="spa")
    ap.add_argument("--dpi-ocr", type=int, default=300)
    ap.add_argument("--solo", nargs="*")
    ap.add_argument("--comparar-sin-formularios", action="store_true",
                    help="repite la medición con el análisis de formularios desactivado (su ganancia)")
    a = ap.parse_args(argv)
    from s9k_integracion.ocr import MotorOcr

    idiomas = tuple(a.idiomas.split("+"))
    resultados = ejecutar(a.semilla, idiomas, a.dpi_ocr, a.solo)
    informe = {"aviso": AVISO, "version": VERSION, "semilla": a.semilla, "idiomas": a.idiomas, "dpi_ocr": a.dpi_ocr,
               "tesseract": MotorOcr.si_disponible().version if MotorOcr.si_disponible() else None,
               "casos": resultados, "totales": resumen(resultados)}
    if a.comparar_sin_formularios:
        informe["sin_formularios"] = resumen(ejecutar(a.semilla, idiomas, a.dpi_ocr, a.solo, formularios=False)).get("todas")
    a.salida.mkdir(parents=True, exist_ok=True)
    (a.salida / "formularios_sinteticos.json").write_text(json.dumps(informe, ensure_ascii=False, indent=1),
                                                          encoding="utf-8")
    (a.salida / "formularios_sinteticos.md").write_text(markdown(informe), encoding="utf-8")
    errores = sum(1 for r in resultados if "error" in r)
    print(f"{len(resultados)} casos, {errores} con error; informe en {a.salida}")
    return 1 if errores == len(resultados) else 0


if __name__ == "__main__":
    raise SystemExit(main())
