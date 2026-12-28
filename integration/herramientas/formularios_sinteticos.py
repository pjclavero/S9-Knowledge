"""Formularios sintéticos con verdad conocida y medición del OCR de formularios (no forma parte de la suite).

MEDICIÓN SINTÉTICA: formularios inventados, dibujados por código y degradados. No es una medida de la calidad de H1
ni sustituye a documentos reales.

    python integration/herramientas/formularios_sinteticos.py --salida DIR [--semilla 7] [--idiomas spa]
        [--dpi-ocr 300] [--solo NOMBRE ...] [--comparar-sin-formularios] [--parte I/N] [--plazo-caso S]
    python integration/herramientas/formularios_sinteticos.py --salida DIR --unir PARTE.json ...

`--parte I/N` (cualquier N) mide la parte I de un reparto determinista por coste estimado (fórmula fija: formato,
degradación, páginas; desempate por nombre); `--unir` junta las partes en un informe y dice qué casos faltan.
`--comparar-sin-formularios` lee además cada caso sin formularios y sin relectura sobre la misma imagen.
Cada caso tiene plazo (`--plazo-caso`, 600 s por defecto) y el informe se reescribe tras cada caso: si la medición se
corta, lo medido queda. Sale con código 1 si algún caso falló o si la parte no se completó.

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

Conjuntos (1.6.0): AJUSTE es la plantilla A (la de siempre, con sus variantes). COMPROBACIÓN es independiente: otra
plantilla (B: otros títulos, etiquetas, dos campos por fila con el valor en su recuadro, casillas DESPUÉS de la
opción, tabla de cuatro columnas) y casos negativos que no tienen ni casillas ni campos: prosa a dos columnas con
una línea acabada en «:» junto a la otra columna, dígitos en recuadros, viñetas «■» e iconos. Los umbrales solo
se miran con los de ajuste; los de comprobación dicen si lo ajustado generaliza. Los totales salen por conjunto.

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
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(RAIZ / "integration"), str(RAIZ / "contracts")]

ANCHO_PT, ALTO_PT = 612.0, 792.0
VERSION = "1.18.0"
AVISO = "Medición sintética (formularios inventados y degradados por código): no es calidad de H1."

# ------------------------------------------------------------------ contenido inventado (genérico)
NOMBRES = ["Lucía", "Andrés", "Marta", "Julián", "Elena", "Tomás", "Irene", "Víctor", "Nuria", "Óscar"]
APELLIDOS = ["Ferrer", "Molina", "Garrido", "Navarro", "Campos", "Ibáñez", "Rey", "Soto", "Lozano", "Peña"]
LOCALIDADES = ["Villanueva del Prado", "Santa Olalla", "Robledo", "Fuentesaúco", "Valdelobos", "Castrillo"]
PROFESIONES = ["carpintera", "maestro", "enfermera", "agricultor", "delineante", "panadero"]
CONCEPTOS = ["Cuota anual", "Material", "Seguro", "Transporte", "Inscripción", "Fianza"]
# Plantilla B y negativos (comprobación): contenido propio, no compartido con la plantilla A.
CALLES = ["Calle Mayor", "Avenida del Río", "Plaza de la Fuente", "Camino Viejo", "Calle del Olmo", "Ronda Norte"]
ACTIVIDADES = ["Natación", "Taller de cerámica", "Yoga", "Ajedrez", "Coro", "Senderismo"]
FRASES_IZQ = ["La tarde caía despacio en el puerto", "las barcas volvían una tras otra", "cargadas de redes y de sal",
              "el patrón miraba el cielo gris", "sin decir nada a los demás", "hasta que se volvió de pronto",
              "con la gorra entre las manos", "y la voz algo cansada", "los chicos dejaron los cabos",
              "nadie se atrevía a preguntar"]
FRASES_DER = ["En la otra orilla esperaban", "las mujeres junto al muelle", "con faroles ya encendidos",
              "el viento traía olor a lluvia", "y las gaviotas callaban", "una campana sonó a lo lejos",
              "los perros buscaban refugio", "bajo los toldos del mercado", "el cielo se cerró del todo",
              "y empezó a llover con fuerza"]
TAREAS = ["Revisar el tejado del almacén", "Pedir presupuesto de pintura", "Llamar al fontanero",
          "Ordenar el archivo de facturas", "Renovar el seguro del local", "Preparar la reunión del jueves",
          "Comprar material de oficina"]
SERVICIOS = ["Atención telefónica", "Correo de contacto", "Horario de apertura", "Cita previa", "Reclamaciones",
             "Objetos perdidos"]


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

    def relleno(self, x: float, y: float, w: float, h: float) -> None:
        self.ops.append(f"{x:.2f} {ALTO_PT - y - h:.2f} {w:.2f} {h:.2f} re f")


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
#: Disposiciones de AJUSTE fuera de la rejilla disposición × degradación (casos sueltos, con su contraste en la
#: comprobación: `dos_pares` frente a los pares en la misma fila de la plantilla B).
DISPOSICIONES_SUELTAS = ("dos_pares", "negativo", "marcas_a_mano", "vistos")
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


def _datos_b(rng: random.Random) -> list[tuple[str, str]]:
    return [("Apellidos", f"{rng.choice(APELLIDOS)} {rng.choice(APELLIDOS)}"), ("Nombre", rng.choice(NOMBRES)),
            ("Dirección", f"{rng.choice(CALLES)} {rng.randint(1, 120)}"), ("Municipio", rng.choice(LOCALIDADES)),
            ("Fecha de alta", f"{rng.randint(1, 28):02d}-{rng.randint(1, 12):02d}-{rng.randint(2015, 2026)}"),
            ("Móvil", f"6{rng.randint(10, 99)} {rng.randint(100, 999)} {rng.randint(100, 999)}")]


def dibujar_formulario_b(rng: random.Random, y0: float = 50.0, celda_partida: bool = False) -> tuple[Lienzo, dict]:
    """Plantilla B (comprobación): otra ficha. Dos campos por fila con el valor dentro de un recuadro largo, casillas
    DESPUÉS de su opción (con un visto, no un aspa) y una tabla de cuatro columnas. Misma forma de la verdad."""
    lz = Lienzo()
    verdad: dict = {"campos": [], "casillas": [], "tabla": []}
    lz.texto(70, y0, "FICHA DE ALTA EN EL SERVICIO", 14)
    lz.linea(70, y0 + 8, 545, y0 + 8, 1.2)
    y = y0 + 45
    datos = _datos_b(rng)
    for k in range(0, len(datos), 2):
        for (etq, val), x in zip(datos[k:k + 2], (70.0, 320.0)):
            lz.texto(x, y, f"{etq}:", 10)
            lz.recuadro(x + 85, y - 12, 140, 17, 0.6)
            lz.texto(x + 90, y, val, 10.5)
            verdad["campos"].append({"etiqueta": etq, "valor": val, "y": (y - 8) / ALTO_PT})
        y += 32
    y += 8
    lado = 12.0
    grupos = [("Turno preferido:", ["Mañana", "Tarde", "Noche"], True), ("Boletín por correo:", ["Sí", "No"], True),
              ("", ["Autorizo el uso de mi imagen"], False)]
    for titulo, opciones, exclusivo in grupos:
        x = 70.0
        if titulo:
            lz.texto(x, y, titulo, 10)
            x += 115
        marcas = [False] * len(opciones)
        if exclusivo:
            marcas[rng.randrange(len(opciones))] = True
        else:
            marcas = [rng.random() < 0.5 for _ in opciones]
        for op, m in zip(opciones, marcas):
            lz.texto(x, y, op, 10)
            bx, by = x + 5.4 * len(op) + 6, y - lado + 1
            lz.recuadro(bx, by, lado, lado, 1.0)
            if m:                                             # un visto
                lz.linea(bx + 2, by + 6, bx + 5, by + 10, 1.4)
                lz.linea(bx + 5, by + 10, bx + 10, by + 2, 1.4)
            verdad["casillas"].append({"etiqueta": op, "marcada": m, "grupo": titulo.rstrip(":") or None,
                                       "x": (bx + lado / 2) / ANCHO_PT, "y": (by + lado / 2) / ALTO_PT})
            x = bx + lado + 18
        y += 30
    y += 6
    cols = [70.0, 160.0, 370.0, 450.0, 545.0]
    filas = [["Fecha", "Actividad", "Horas", "Precio"]]
    for a in rng.sample(ACTIVIDADES, 3):
        filas.append([f"{rng.randint(1, 28):02d}/{rng.randint(1, 12):02d}", a, str(rng.randint(1, 6)),
                      f"{rng.randint(10, 90)},00"])
    if rng.random() < 0.5:
        filas[rng.randint(1, 3)][2] = ""
    alto_fila = 30.0 if celda_partida else 20.0
    for i in range(len(filas) + 1):
        lz.linea(cols[0], y + i * alto_fila, cols[-1], y + i * alto_fila, 0.7)
    for c in cols:
        lz.linea(c, y, c, y + len(filas) * alto_fila, 0.7)
    for i, fila in enumerate(filas):
        for j, celda in enumerate(fila):
            if celda_partida and i == 2 and j == 1:
                lz.texto(cols[j] + 5, y + i * alto_fila + 12, celda, 10)
                lz.texto(cols[j] + 5, y + i * alto_fila + 25, "(grupo B)", 9)
            elif celda:
                lz.texto(cols[j] + 5, y + i * alto_fila + 14, celda, 10)
    verdad["tabla"] = filas
    verdad["tabla_por_celdas"] = not celda_partida
    return lz, verdad


def _caja_de_tramo(rects: list[tuple[float, float, float, float]]) -> list[float]:
    """Los recuadros de un tramo (x, y, w, h en puntos, origen arriba-izquierda) -> [centro x, centro y, ancho,
    alto] de su unión, normalizados sobre la página (como las casillas de la verdad)."""
    x0, y0 = min(r[0] for r in rects), min(r[1] for r in rects)
    x1, y1 = max(r[0] + r[2] for r in rects), max(r[1] + r[3] for r in rects)
    return [(x0 + x1) / 2 / ANCHO_PT, (y0 + y1) / 2 / ALTO_PT, (x1 - x0) / ANCHO_PT, (y1 - y0) / ALTO_PT]


def _verdad_negativa(prohibidos: list[str], obligatorios: list[str], recuadros: list[list[str]] | None = None,
                     posiciones: list[list[list[float]]] | None = None) -> dict:
    """Caso negativo: ni casillas ni campos; `prohibidos` no deben aparecer (uniones falsas) y `obligatorios` sí
    (lo que se leyó no se borra). `recuadros`: lo escrito dentro de los recuadros, por renglón y por tramo de
    recuadros seguidos (`puntuar_recuadros`); sin él, ningún recuadro de la página lleva nada escrito.
    `posiciones`: la caja de cada tramo (`_caja_de_tramo`), en el mismo orden: las tiras se emparejan por posición."""
    recuadros = recuadros or []
    posiciones = posiciones or []
    assert [len(r) for r in recuadros] == [len(r) for r in posiciones], "cada tramo escrito, con su posición"
    return {"campos": [], "casillas": [], "tabla": [], "prohibidos": prohibidos, "obligatorios": obligatorios,
            "recuadros": recuadros, "recuadros_pos": posiciones}


def dibujar_prosa_dos_columnas(rng: random.Random, y0: float = 70.0) -> tuple[Lienzo, dict]:
    """Prosa a dos columnas; una línea de la izquierda acaba en «:» a la altura de una de la derecha."""
    lz = Lienzo()
    izq, der = rng.sample(FRASES_IZQ, 8), rng.sample(FRASES_DER, 8)
    k = rng.randint(2, 5)
    izq[k] = f"{izq[k]} y dijo:"
    for i, (a, b) in enumerate(zip(izq, der)):
        lz.texto(60, y0 + i * 16, a, 10)
        lz.texto(320, y0 + i * 16, b, 10)
    return lz, _verdad_negativa([f"{izq[k]} {der[k]}"], [izq[k], der[k]])


def dibujar_digitos_en_recuadros(rng: random.Random, y0: float = 80.0) -> tuple[Lienzo, dict]:
    """Dígitos, uno en cada recuadro casi pegado al siguiente (código postal, número de socio): no son casillas."""
    lz = Lienzo()
    obligatorios, pos = [], []
    y = y0
    for etiqueta, n in (("Código postal", 5), ("Número de socio", 6), ("Clave de oficina", 4)):
        digitos = "".join(str(rng.randint(0, 9)) for _ in range(n))
        lz.texto(60, y, etiqueta, 11)
        x = 200.0
        rects = []
        for d in digitos:
            lz.recuadro(x, y - 12, 15, 15, 1.0)
            rects.append((x, y - 12, 15, 15))
            lz.texto(x + 4.5, y, d, 11)
            x += 18
        obligatorios.append(digitos)
        pos.append([_caja_de_tramo(rects)])
        y += 40
    return lz, _verdad_negativa([], obligatorios, [[x] for x in obligatorios], pos)


def dibujar_vinetas(rng: random.Random, y0: float = 80.0) -> tuple[Lienzo, dict]:
    """Lista con viñetas «■» (cuadrados rellenos del tamaño de una casilla): no son casillas marcadas."""
    lz = Lienzo()
    items = rng.sample(TAREAS, 5)
    lz.texto(60, y0, "Tareas pendientes de la semana", 13)
    for i, t in enumerate(items):
        y = y0 + 30 + i * 22
        lz.relleno(62, y - 9, 9, 9)
        lz.texto(80, y, t, 11)
    return lz, _verdad_negativa([f"[X] {t}" for t in items], items)


def dibujar_iconos(rng: random.Random, y0: float = 80.0) -> tuple[Lienzo, dict]:
    """Iconos cuadrados con un dibujo dentro (cuadrado, triángulo, cruz) junto a un texto: no son casillas."""
    lz = Lienzo()
    items = rng.sample(SERVICIOS, 5)
    lado = 12.0
    for i, t in enumerate(items):
        y, x = y0 + i * 24, 62.0
        lz.recuadro(x, y - 10, lado, lado, 1.0)
        if i % 3 == 0:
            lz.relleno(x + 3, y - 7, lado - 6, lado - 6)
        elif i % 3 == 1:
            lz.linea(x + 3, y - 1, x + 6, y - 7, 0.9)
            lz.linea(x + 6, y - 7, x + 9, y - 1, 0.9)
            lz.linea(x + 3, y - 1, x + 9, y - 1, 0.9)
        else:
            lz.linea(x + 3, y - 4, x + 9, y - 4, 0.9)
            lz.linea(x + 6, y - 7, x + 6, y - 1, 0.9)
        lz.texto(x + lado + 6, y, t, 11)
    return lz, _verdad_negativa([], items)


def dibujar_fecha_en_recuadros(rng: random.Random, y0: float = 80.0) -> tuple[Lienzo, dict]:
    """Fechas DD/MM/AAAA con un dígito por recuadro: grupos de solo 2 recuadros (día, mes) separados por «/»."""
    lz = Lienzo()
    obligatorios, pos = [], []
    for k, etiqueta in enumerate(("Fecha de nacimiento", "Fecha de la solicitud")):
        y = y0 + 45 * k
        dia, mes, anio = f"{rng.randint(1, 28):02d}", f"{rng.randint(1, 12):02d}", str(rng.randint(1950, 2026))
        lz.texto(60, y, etiqueta, 11)
        x = 210.0
        pos.append([])
        for g, grupo in enumerate((dia, mes, anio)):
            rects = []
            for d in grupo:
                lz.recuadro(x, y - 12, 15, 15, 1.0)
                rects.append((x, y - 12, 15, 15))
                lz.texto(x + 4.5, y, d, 11)
                x += 18
            pos[-1].append(_caja_de_tramo(rects))
            if g < 2:
                lz.texto(x + 1, y, "/", 12)
                x += 12
        obligatorios += [dia, mes, anio]
    return lz, _verdad_negativa([], obligatorios, [obligatorios[i:i + 3] for i in range(0, len(obligatorios), 3)],
                                pos)


def dibujar_ficha_junto_a_prosa(rng: random.Random, y0: float = 70.0) -> tuple[Lienzo, dict]:
    """Ficha a la izquierda (etiquetas, alguna sin valor) y prosa ajena a la derecha, a la misma altura: una etiqueta
    vacía no se une con el renglón de prosa."""
    lz = Lienzo()
    der = rng.sample(FRASES_DER, 8)
    ficha = [("Equipo", None), ("Turno", rng.choice(["mañana", "tarde", "noche"])),
             ("Responsable", rng.choice(NOMBRES)), ("Observaciones", None)]
    prohibidos = []
    for i, (etq, val) in enumerate(ficha):
        lz.texto(60, y0 + i * 16, f"{etq}: {val}" if val else f"{etq}:", 10)
        if val is None:
            prohibidos.append(f"{etq}: {der[i]}")
    for i, b in enumerate(der):
        lz.texto(320, y0 + i * 16, b, 10)
    return lz, _verdad_negativa(prohibidos, der)


def dibujar_titulo_que_cruza(rng: random.Random, y0: float = 70.0) -> tuple[Lienzo, dict]:
    """Un título a todo el ancho (acabado en «:») sobre prosa a dos columnas con una línea acabada en «:»: el
    título no convierte el medianil en un formulario."""
    lz = Lienzo()
    lz.texto(60, y0, "Lo que contaron aquella noche los vecinos de la villa:", 13)
    izq, der = rng.sample(FRASES_IZQ, 6), rng.sample(FRASES_DER, 6)
    k = rng.randint(1, 3)
    izq[k] = f"{izq[k]} y dijo:"
    for i, (a, b) in enumerate(zip(izq, der)):
        lz.texto(60, y0 + 24 + i * 16, a, 10)
        lz.texto(320, y0 + 24 + i * 16, b, 10)
    return lz, _verdad_negativa([f"{izq[k]} {der[k]}"], [izq[k], der[k]])


def dibujar_recuadro_suelto(rng: random.Random, y0: float = 80.0) -> tuple[Lienzo, dict]:
    """Un dígito en un recuadro suelto («N.º de hijos [0]»): Tesseract puede leer el 0 como «O» y el 1 como «|»."""
    lz = Lienzo()
    obligatorios, escritos, pos = [], [], []
    for k, etiqueta in enumerate(("N.º de hijos", "Planta", "Escalera")):
        y = y0 + 40 * k
        d = rng.choice("01")
        lz.texto(60, y, etiqueta, 11)
        lz.recuadro(200, y - 12, 15, 15, 1.0)
        lz.texto(204.5, y, d, 11)
        obligatorios.append(etiqueta)        # el dígito lo vigilan las casillas inventadas y `recuadros`
        escritos.append([d])
        pos.append([_caja_de_tramo([(200, y - 12, 15, 15)])])
    return lz, _verdad_negativa([], obligatorios, escritos, pos)


def dibujar_recuadros_separados(rng: random.Random, y0: float = 80.0) -> tuple[Lienzo, dict]:
    """Recuadros con 0 y 1 dentro que no son un peine: sueltos con su etiqueta, y filas de 3 o 4 recuadros seguidos,
    sin etiqueta en medio, separados 0,6 y 1 lado (9 y 15 pt), justo por encima de `PEINE_HUECO_MAX`. Obligatorias
    las etiquetas (un «0» suelto daría por buenos todos los dígitos)."""
    lz = Lienzo()
    obligatorios, escritos, pos = [], [], []
    y = y0
    for k in range(2):                             # sueltos, con etiqueta entre recuadros
        x = 60.0
        pos.append([])
        for etiqueta, d in zip(("Bloque", "Portal", "Puerta"), ("01" * 2)[k:k + 3]):
            lz.texto(x, y, etiqueta, 11)
            lz.recuadro(x + 50, y - 12, 15, 15, 1.0)
            pos[-1].append(_caja_de_tramo([(x + 50, y - 12, 15, 15)]))
            lz.texto(x + 54.5, y, d, 11)
            x += 130
        escritos.append(list(("01" * 2)[k:k + 3]))
        y += 40
    obligatorios += ["Bloque", "Portal", "Puerta"]
    filas = (("Clave de acceso", "0110", 9.0), ("Turno asignado", "101", 15.0), ("Código de mesa", "1001", 15.0),
             ("Grupo", "010", 9.0))
    for etiqueta, digitos, hueco in filas:         # seguidos, sin etiqueta en medio
        lz.texto(60, y, etiqueta, 11)
        x = 200.0
        pos.append([])
        for d in digitos:
            lz.recuadro(x, y - 12, 15, 15, 1.0)
            pos[-1].append(_caja_de_tramo([(x, y - 12, 15, 15)]))
            lz.texto(x + 4.5, y, d, 11)
            x += 15 + hueco
        obligatorios.append(etiqueta)
        escritos.append(list(digitos))             # recuadros separados: un tramo cada uno
        y += 40
    return lz, _verdad_negativa([], obligatorios, escritos, pos)


def dibujar_letras_en_recuadros(rng: random.Random, y0: float = 80.0) -> tuple[Lienzo, dict]:
    """AJUSTE: una letra mayúscula de trazos en diagonal (A, K, M, N, R, V, W, Y, Z) en un recuadro del tamaño de
    una casilla, a la derecha de su etiqueta («Categoría [K]»): la letra no es un aspa, el recuadro no es [X]."""
    lz = Lienzo()
    etiquetas = rng.sample(["Categoría", "Tipo de vía", "Turno de reparto", "Zona asignada", "Clase de envío",
                            "Sección del almacén"], 4)
    letras = rng.sample("AKMNRVWYZ", 4)
    obligatorios, escritos, pos = [], [], []
    for i, (etiqueta, letra) in enumerate(zip(etiquetas, letras)):
        y = y0 + 34 * i
        lz.texto(60, y, etiqueta, 11)
        lz.recuadro(190, y - 11, 13, 13, 1.0)
        lz.texto(192.5, y, letra, 10)
        obligatorios.append(etiqueta)
        escritos.append([letra])
        pos.append([_caja_de_tramo([(190, y - 11, 13, 13)])])
    return lz, _verdad_negativa([], obligatorios, escritos, pos)


def dibujar_matricula_en_recuadros(rng: random.Random, y0: float = 90.0) -> tuple[Lienzo, dict]:
    """COMPROBACIÓN: letras y cifras, una por recuadro grande casi pegado (matrícula, documento de identidad): no
    son casillas y no deben perderse."""
    lz = Lienzo()
    letras = "BCDFGHJKLMNPRSTVWXYZ"
    obligatorios, pos = [], []
    for k, (etiqueta, n_cifras, n_letras) in enumerate((("Matrícula del vehículo", 4, 3), ("Documento", 8, 1))):
        y = y0 + 50 * k
        valor = "".join(str(rng.randint(0, 9)) for _ in range(n_cifras)) + "".join(rng.choice(letras)
                                                                                   for _ in range(n_letras))
        lz.texto(60, y, etiqueta, 11)
        x = 230.0
        rects = []
        for ch in valor:
            lz.recuadro(x, y - 15, 18, 20, 1.2)
            rects.append((x, y - 15, 18, 20))
            lz.texto(x + 5, y, ch, 13)
            x += 21
        obligatorios.append(valor)
        pos.append([_caja_de_tramo(rects)])
    return lz, _verdad_negativa([], obligatorios, [[x] for x in obligatorios], pos)


def dibujar_leyenda_con_letras(rng: random.Random, y0: float = 90.0) -> tuple[Lienzo, dict]:
    """AJUSTE (ya se ha usado para ajustar): una leyenda con una letra dentro de cada recuadro y su significado
    detrás («[A] Aprobado»): el recuadro con letra no es una casilla marcada."""
    lz = Lienzo()
    claves = rng.sample([("A", "Aprobado"), ("P", "Pendiente"), ("R", "Rechazado"), ("E", "En estudio"),
                         ("N", "No procede")], 4)
    lz.texto(60, y0, "Leyenda de estados:", 12)
    obligatorios, escritos, pos = [], [], []
    for i, (letra, significado) in enumerate(claves):
        y = y0 + 28 + 22 * i
        lz.recuadro(80, y - 11, 13, 13, 0.9)
        lz.texto(83, y, letra, 10)
        lz.texto(100, y, significado, 11)
        obligatorios.append(significado)
        escritos.append([letra])
        pos.append([_caja_de_tramo([(80, y - 11, 13, 13)])])
    return lz, _verdad_negativa([], obligatorios, escritos, pos)


def dibujar_hora_en_recuadros(rng: random.Random, y0: float = 90.0) -> tuple[Lienzo, dict]:
    """COMPROBACIÓN: horas HH:MM con una cifra por recuadro, en grupos de dos separados por «:»."""
    lz = Lienzo()
    obligatorios, pos = [], []
    for k, etiqueta in enumerate(("Hora de entrada", "Hora de salida", "Descanso")):
        y = y0 + 42 * k
        hh, mm = f"{rng.randint(6, 22):02d}", rng.choice(["00", "15", "30", "45"])
        lz.texto(60, y, etiqueta, 11)
        x = 190.0
        pos.append([])
        for g, grupo in enumerate((hh, mm)):
            rects = []
            for d in grupo:
                lz.recuadro(x, y - 13, 16, 17, 0.9)
                rects.append((x, y - 13, 16, 17))
                lz.texto(x + 4.5, y, d, 12)
                x += 19
            pos[-1].append(_caja_de_tramo(rects))
            if g == 0:
                lz.texto(x + 1, y, ":", 13)
                x += 10
        obligatorios += [hh, mm]
    return lz, _verdad_negativa([], obligatorios, [obligatorios[i:i + 2] for i in range(0, len(obligatorios), 2)],
                                pos)


def dibujar_indice_numerado(rng: random.Random, y0: float = 90.0) -> tuple[Lienzo, dict]:
    """COMPROBACIÓN: índice con el número de cada apartado dentro de un recuadro y su título detrás: recuadro con
    etiqueta y tinta dentro que no es una casilla marcada."""
    lz = Lienzo()
    titulos = rng.sample(["Presentación", "Antecedentes", "Objetivos", "Presupuesto", "Calendario", "Anexos"], 5)
    lz.texto(60, y0, "Contenido del informe", 13)
    pos = []
    for i, t in enumerate(titulos):
        y = y0 + 30 + 22 * i
        lz.recuadro(62, y - 11, 13, 13, 0.9)
        lz.texto(65.5, y, str(i + 1), 10)
        lz.texto(84, y, t, 11)
        pos.append([_caja_de_tramo([(62, y - 11, 13, 13)])])
    return lz, _verdad_negativa([], titulos, [[str(i + 1)] for i in range(len(titulos))], pos)


def dibujar_crucigrama(rng: random.Random, y0: float = 90.0) -> tuple[Lienzo, dict]:
    """COMPROBACIÓN (otra clase de recuadros): la rejilla de un pasatiempo, celdas pegadas con el borde común, unas
    con una letra, otras vacías y otras negras: ni casillas ni un peine de dígitos. Lo escrito, por tramos de
    letras seguidas de cada renglón (una celda vacía o negra corta el tramo)."""
    lz = Lienzo()
    titulo, pie = "Pasatiempo de la semana", "Las definiciones van en la hoja siguiente."
    lz.texto(60, y0, titulo, 13)
    lado, x0, arriba, n_filas, n_cols = 16.0, 200.0, y0 + 20, 5, 7
    escritos, pos = [], []
    for i in range(n_filas):
        y = arriba + i * lado
        negras = set(rng.sample(range(n_cols), rng.randint(1, 2)))
        escritos.append([])
        pos.append([])
        tramo, rects = "", []
        for j in range(n_cols):
            x = x0 + j * lado
            letra = None
            if j in negras:
                lz.relleno(x, y, lado, lado)
            else:
                lz.recuadro(x, y, lado, lado, 0.8)
                if rng.random() < 0.7:
                    letra = rng.choice("ABCDEFGHIJLMNOPRSTUV")
                    lz.texto(x + 4.5, y + 12, letra, 11)
            if letra:
                tramo += letra
                rects.append((x, y, lado, lado))
            if tramo and (letra is None or j == n_cols - 1):
                escritos[-1].append(tramo)
                pos[-1].append(_caja_de_tramo(rects))
                tramo, rects = "", []
    lz.texto(60, arriba + n_filas * lado + 24, pie, 10)
    return lz, _verdad_negativa([], [titulo, pie], escritos, pos)


def _marca_a_mano(lz: Lienzo, rng: random.Random, bx: float, by: float, lado: float) -> None:
    """Un aspa o un visto a mano: trazos quebrados, de grosor desigual, que se salen del recuadro."""
    def j() -> float:
        return rng.uniform(-1.0, 1.0)

    def quebrada(puntos: list[tuple[float, float]], grosor: float) -> None:
        for (xa, ya), (xb, yb) in zip(puntos, puntos[1:]):
            lz.linea(xa, ya, xb, yb, grosor)
    fuera = rng.uniform(1.5, 4.0)
    if rng.random() < 0.5:                                # aspa
        quebrada([(bx - fuera + j(), by - fuera + j()), (bx + lado / 2 + j(), by + lado / 2 + j()),
                  (bx + lado + fuera + j(), by + lado + fuera + j())], rng.uniform(1.0, 1.8))
        quebrada([(bx - fuera / 2 + j(), by + lado + fuera / 2 + j()), (bx + lado / 2 + j(), by + lado / 2 + j()),
                  (bx + lado + fuera + j(), by - fuera + j())], rng.uniform(1.0, 1.8))
    else:                                                 # visto
        vx, vy = bx + 0.4 * lado + j(), by + lado + fuera / 2 + j()
        quebrada([(bx + 1 + j(), by + 0.45 * lado + j()), (vx, vy)], rng.uniform(1.0, 1.8))
        quebrada([(vx, vy), (bx + 0.75 * lado + j(), by + 0.3 * lado + j()),
                  (bx + lado + fuera + j(), by - fuera + j())], rng.uniform(1.0, 1.8))


def dibujar_marcas_a_mano(rng: random.Random, y0: float = 80.0) -> tuple[Lienzo, dict]:
    """AJUSTE: una encuesta con una casilla marcada a mano por pregunta (aspas y vistos irregulares que se salen del
    recuadro) y las demás vacías. Misma forma de la verdad que las casillas de los formularios."""
    lz = Lienzo()
    verdad: dict = {"campos": [], "casillas": [], "tabla": []}
    lz.texto(60, y0, "Encuesta de satisfacción", 13)
    preguntas = [("Volvería a participar", ["Sí", "No"]), ("Horario adecuado", ["Sí", "No", "No sabe"]),
                 ("Medio de transporte", ["A pie", "Autobús", "Coche"]), ("Recomendaría la actividad", ["Sí", "No"])]
    lado, y = 12.0, y0 + 34
    for titulo, opciones in preguntas:
        lz.texto(60, y, f"{titulo}:", 10)
        x = 230.0
        elegida = rng.randrange(len(opciones))
        for k, op in enumerate(opciones):
            lz.texto(x, y, op, 10)
            bx, by = x + 5.4 * len(op) + 6, y - lado + 1
            lz.recuadro(bx, by, lado, lado, 1.0)
            if k == elegida:
                _marca_a_mano(lz, rng, bx, by, lado)
            verdad["casillas"].append({"etiqueta": op, "marcada": k == elegida, "grupo": titulo,
                                       "x": (bx + lado / 2) / ANCHO_PT, "y": (by + lado / 2) / ALTO_PT})
            x = bx + lado + 22
        y += 32
    return lz, verdad


def dibujar_vistos(rng: random.Random, y0: float = 80.0) -> tuple[Lienzo, dict]:
    """AJUSTE: casillas marcadas con un visto impreso (el trazo de la plantilla B, en otros recuadros y con otros
    textos), una por grupo, y las demás vacías: para ver al ajustar lo que la lectura hace con los vistos."""
    lz = Lienzo()
    verdad: dict = {"campos": [], "casillas": [], "tabla": []}
    lz.texto(60, y0, "Preferencias de contacto", 13)
    grupos = [("Idioma de las cartas", ["Castellano", "Otro"]), ("Aviso de recibos", ["Correo", "Mensaje", "Ninguno"]),
              ("Franja para llamar", ["Mañanas", "Tardes"]), ("Publicar el nombre", ["Sí", "No"])]
    lado, y = 12.0, y0 + 34
    for titulo, opciones in grupos:
        lz.texto(60, y, f"{titulo}:", 10)
        x = 220.0
        elegida = rng.randrange(len(opciones))
        for k, op in enumerate(opciones):
            lz.texto(x, y, op, 10)
            bx, by = x + 5.4 * len(op) + 6, y - lado + 1
            lz.recuadro(bx, by, lado, lado, 1.0)
            if k == elegida:                              # el visto de la plantilla B
                lz.linea(bx + 2, by + 6, bx + 5, by + 10, 1.4)
                lz.linea(bx + 5, by + 10, bx + 10, by + 2, 1.4)
            verdad["casillas"].append({"etiqueta": op, "marcada": k == elegida, "grupo": titulo,
                                       "x": (bx + lado / 2) / ANCHO_PT, "y": (by + lado / 2) / ALTO_PT})
            x = bx + lado + 22
        y += 32
    return lz, verdad


#: Plantilla C (COMPROBACIÓN de casillas): marcas que no usan A (aspa fina impresa) ni B (visto), ni las de ajuste
#: (a mano): relleno, aspa gruesa de rotulador y aspa pequeña centrada; las tres en cada página.
MARCAS_C = ("relleno", "aspa_gruesa", "aspa_pequena")
OPCIONES_C = ["Por la radio", "Un cartel en la calle", "Una amistad", "La página de la entidad", "Otra"]
FRASES_C = ["La atención fue amable", "Las instalaciones estaban limpias", "Los horarios me convienen",
            "El precio es razonable"]
GRADOS_C = ["Nada", "Poco", "Bastante", "Mucho"]


def _marca_c(lz: Lienzo, tipo: str, bx: float, by: float, lado: float) -> None:
    if tipo == "relleno":
        lz.relleno(bx + 1.5, by + 1.5, lado - 3, lado - 3)
    elif tipo == "aspa_gruesa":
        lz.linea(bx + 1, by + 1, bx + lado - 1, by + lado - 1, 2.2)
        lz.linea(bx + 1, by + lado - 1, bx + lado - 1, by + 1, 2.2)
    else:
        a, b = 0.3 * lado, 0.7 * lado
        lz.linea(bx + a, by + a, bx + b, by + b, 1.0)
        lz.linea(bx + a, by + b, bx + b, by + a, 1.0)


SESIONES_C = [("Lunes", "Taller", "12"), ("Miércoles", "Charla", "30"), ("Viernes", "Visita", "8")]
#: La lista de C (recuadros en `LISTA_C_X`) y, a su IZQUIERDA y a menos de 72 pt (8 lados de sus recuadros de 9 pt,
#: `GRUPO_PASO_MAX` del lector), la tabla con bordes: si no, la tabla no comprobaría la búsqueda junto a etiquetas.
LISTA_C_X = 240.0
COLS_TABLA_C = [60.0, 120.0, 175.0, 225.0]


def dibujar_formulario_c(rng: random.Random, y0: float = 70.0) -> tuple[Lienzo, dict]:
    """COMPROBACIÓN de casillas (no se mira para ajustar): disposición distinta de A y B. Una lista vertical (una
    opción por renglón, recuadro pequeño a la IZQUIERDA de su texto, varias elegibles) con, a su izquierda y a menos
    de 72 pt de sus recuadros, una tabla con bordes de renglones de altura parecida a la de los recuadros; una
    matriz de valoración (frases por filas y grados por columnas, el texto de la columna arriba, una marca por fila)
    y una casilla grande suelta. Las tres marcas (`MARCAS_C`) en cada página, por turno desde una que sale de la
    semilla (cada casilla marcada de la verdad dice la suya en `marca`). Desde 1.15.0 la tabla está a la izquierda
    de la lista (antes, a más de 72 pt): nadie había visto ningún resultado de C. Desde 1.16.0, «Sesión» en su
    última columna, junto a los recuadros, y cada casilla dice su `bloque` (`BLOQUES_C`); tampoco visto."""
    lz = Lienzo()
    verdad: dict = {"campos": [], "casillas": [], "tabla": []}
    turno = [rng.randrange(len(MARCAS_C))]
    lz.texto(60, y0, "Cuestionario de valoración", 13)

    def casilla(etiqueta: str, grupo: str | None, bx: float, by: float, lado: float, m: bool) -> None:
        lz.recuadro(bx, by, lado, lado, 0.9)
        c = {"etiqueta": etiqueta, "marcada": m, "grupo": grupo, "x": (bx + lado / 2) / ANCHO_PT,
             "y": (by + lado / 2) / ALTO_PT,
             "bloque": "lista" if grupo == "Cómo nos conoció" else "matriz" if grupo else "suelta"}
        if m:
            c["marca"] = MARCAS_C[turno[0] % len(MARCAS_C)]
            turno[0] += 1
            _marca_c(lz, c["marca"], bx, by, lado)
        verdad["casillas"].append(c)
    y = y0 + 32
    lz.texto(60, y, "Cómo nos conoció (puede marcar varias):", 10)
    elegidas = set(rng.sample(range(len(OPCIONES_C)), rng.randint(1, 2)))
    filas_lista = []
    for k, op in enumerate(OPCIONES_C):
        y += 18
        lado = 9.0
        casilla(op, "Cómo nos conoció", LISTA_C_X, y - lado + 1, lado, k in elegidas)
        lz.texto(LISTA_C_X + lado + 7, y, op, 10)
        filas_lista.append(y)
    # Tabla con bordes a la izquierda de la lista, cada renglón a la altura de un recuadro (10 pt frente a 9).
    cols = COLS_TABLA_C
    # «Sesión» (palabras con letras) en la última columna, junto a los recuadros: al alcance de la búsqueda F3.
    filas = [["Día", "Plazas", "Sesión"], *[[d, p, s] for d, s, p in SESIONES_C]]
    for yy, fila in zip(filas_lista[:len(filas)], filas):
        arriba, abajo = yy - 8.5, yy + 1.5
        lz.linea(cols[0], arriba, cols[-1], arriba, 0.8)
        lz.linea(cols[0], abajo, cols[-1], abajo, 0.8)
        for xv in cols:
            lz.linea(xv, arriba, xv, abajo, 0.8)
        for x, celda in zip(cols, fila):
            lz.texto(x + 4, yy, celda, 8)
    verdad["tabla"] = filas
    verdad["tabla_por_celdas"] = True
    y += 34
    columnas = [330.0, 385.0, 440.0, 495.0]
    for x, g in zip(columnas, GRADOS_C):
        lz.texto(x - 2.6 * len(g) + 5.5, y, g, 9)
    for frase in FRASES_C:
        y += 22
        lz.texto(60, y, frase, 10)
        elegida = rng.randrange(len(GRADOS_C))
        for k, (x, g) in enumerate(zip(columnas, GRADOS_C)):
            casilla(g, frase, x, y - 11 + 1, 11.0, k == elegida)
    y += 40
    lado = 14.0
    casilla("Deseo recibir información de nuevas actividades", None, 60.0, y - lado + 2, lado, rng.random() < 0.5)
    lz.texto(60 + lado + 8, y, "Deseo recibir información de nuevas actividades", 10)
    return lz, verdad


#: COMPROBACIÓN: negativos con forma propia, que no se miran para ajustar. El crucigrama ocupa el sitio (y las
#: semillas) de la leyenda con letras, que pasó a ajuste.
NEGATIVOS = (("prosa", dibujar_prosa_dos_columnas), ("vinetas", dibujar_vinetas),
             ("ficha_prosa", dibujar_ficha_junto_a_prosa), ("titulo", dibujar_titulo_que_cruza),
             ("matricula", dibujar_matricula_en_recuadros), ("crucigrama", dibujar_crucigrama),
             ("hora", dibujar_hora_en_recuadros), ("indice_numerado", dibujar_indice_numerado))
#: AJUSTE: negativos cuyos resultados ya se han visto (ya no sirven de contraste): se ajusta con ellos.
NEGATIVOS_AJUSTE = (("digitos", dibujar_digitos_en_recuadros), ("iconos", dibujar_iconos),
                    ("fecha", dibujar_fecha_en_recuadros), ("recuadro_suelto", dibujar_recuadro_suelto),
                    ("recuadros_separados", dibujar_recuadros_separados), ("letras", dibujar_letras_en_recuadros),
                    ("leyenda_letras", dibujar_leyenda_con_letras))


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
#: Degradaciones de la plantilla C, ninguna de A ni de B: escaneo tenue, giro fuerte y manchas con desenfoque leve.
DEGRADACIONES_C = (
    Degradacion("c_tenue", dpi=240, ruido=12.0),
    Degradacion("c_giro_fuerte", giro=2.6),
    Degradacion("c_manchas", dpi=200, sal_pimienta=0.008, desenfoque=2),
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
    #: Conjunto en que cuentan sus casillas, si no es el del caso: las de la plantilla B cuentan en AJUSTE (con sus
    #: vistos se decidió la exención de la letra sin confianza; ya no son comprobación limpia para casillas).
    conjunto_casillas: str | None = None

    @property
    def region(self) -> tuple[float, float, float, float]:
        """Caja normalizada (x, y, w, h; origen arriba-izquierda) de la imagen escaneada en la página."""
        return (0.0, 0.22, 1.0, 0.78) if self.mixto else (0.0, 0.0, 1.0, 1.0)


def _degradacion(nombre: str) -> Degradacion:
    return next(d for d in DEGRADACIONES if d.nombre == nombre)


def dibujar_dos_pares(rng: random.Random, y0: float = 60.0) -> tuple[Lienzo, dict]:
    """AJUSTE: dos pares «Etiqueta: valor» por renglón en una tabla con rayas verticales (el OCR suele leerlas como
    «|»), valor justo tras la etiqueta y sin recuadro. Algunas celdas con hora o ruta (dos puntos que no abren
    campo)."""
    lz = Lienzo()
    verdad: dict = {"campos": [], "casillas": [], "tabla": []}
    lz.texto(60, y0, "REGISTRO DE SOCIOS", 13)
    pares = [("Localidad", rng.choice(["Robledo", "Valdeolmos", "Peñalba", "Torrecilla"])),
             ("Provincia", rng.choice(["Soria", "Teruel", "Ávila", "Cuenca"])),
             ("Ocupación", rng.choice(["carpintera", "maestro", "enfermera", "pastor"])),
             ("Teléfono", " ".join(str(rng.randint(100, 999)) for _ in range(3))),
             ("Hora de alta", f"{rng.randint(8, 19):02d}:{rng.choice(['00', '15', '30', '45'])}"),
             ("Carpeta", f"C:/socios/{rng.randint(10, 99)}"),
             ("Matrícula", f"{rng.randint(1000, 9999)}-{rng.choice('BCDFGH')}"),
             ("Cuota", f"{rng.randint(10, 60)} euros")]
    y = y0 + 40
    lz.linea(55, y - 16, 545, y - 16, 0.8)
    for k in range(0, len(pares), 2):
        for (etq, val), x in zip(pares[k:k + 2], (60.0, 310.0)):
            lz.texto(x, y, f"{etq}: {val}", 10)
            verdad["campos"].append({"etiqueta": etq, "valor": val, "y": (y - 8) / ALTO_PT})
        for xv in (55.0, 300.0, 545.0):                 # rayas verticales de la tabla
            lz.linea(xv, y - 16, xv, y + 8, 0.8)
        lz.linea(55, y + 8, 545, y + 8, 0.8)
        y += 24
    return lz, verdad


def casos(semilla: int = 7) -> list[Caso]:
    """Todos los casos, deterministas. AJUSTE: plantilla A. COMPROBACIÓN: plantilla B (sus casillas cuentan en
    ajuste), plantilla C (la comprobación de casillas) y negativos, con semillas y contenido propios (independiente
    de lo que se ajusta)."""
    out = []
    for i, (disp, deg) in enumerate((d, g) for d in DISPOSICIONES for g in DEGRADACIONES):
        rng = random.Random(semilla * 1000 + i)
        lz, verdad = dibujar_formulario(disp, rng)
        out.append(Caso(f"{disp}-{deg.nombre}", disp, deg, False, pdf_de_paginas([{"ops": lz.ops}]), verdad,
                        conjunto="ajuste"))
    # Página mixta: cabecera nativa y el formulario (de la parte superior de la página) escaneado debajo.
    for j, deg in enumerate((DEGRADACIONES[0], DEGRADACIONES[5])):
        rng = random.Random(semilla * 1000 + 900 + j)
        lz, verdad = dibujar_formulario("pegado", rng)
        nativo = ["Registro de entrada número " + str(rng.randint(100, 999)),
                  "Documento recibido por la secretaría de la asociación."]
        out.append(Caso(f"mixto-{deg.nombre}", "pegado", deg, True, pdf_de_paginas([{"ops": lz.ops}]), verdad, nativo,
                        conjunto="ajuste"))
    # Tabla con una celda en dos renglones: la rejilla es dudosa y se espera texto por filas.
    for j, nombre in enumerate(("limpio", "combinada")):
        rng = random.Random(semilla * 1000 + 950 + j)
        lz, verdad = dibujar_formulario("separado", rng, celda_partida=True)
        out.append(Caso(f"tabla_dudosa-{nombre}", "separado", _degradacion(nombre), False,
                        pdf_de_paginas([{"ops": lz.ops}]), verdad, conjunto="ajuste"))
    # Dos pares por renglón con raya vertical entre ellos (cada etiqueta abre su campo).
    for j, nombre in enumerate(("limpio", "ruido")):
        lz, verdad = dibujar_dos_pares(random.Random(semilla * 1000 + 960 + j))
        out.append(Caso(f"dos_pares-{nombre}", DISPOSICIONES_SUELTAS[0], _degradacion(nombre), False,
                        pdf_de_paginas([{"ops": lz.ops}]), verdad, conjunto="ajuste"))
    # Negativos ya vistos: pasan a ajuste (con otras semillas); la comprobación tiene los suyos, de otra forma.
    for j, (nombre, dibujo) in enumerate(NEGATIVOS_AJUSTE):
        for d, deg in enumerate(("limpio", "combinada")):
            lz, verdad = dibujo(random.Random(semilla * 1000 + 400 + 10 * j + d))
            out.append(Caso(f"neg_{nombre}-{deg}", DISPOSICIONES_SUELTAS[1], _degradacion(deg), False,
                            pdf_de_paginas([{"ops": lz.ops}]), verdad, conjunto="ajuste"))
    # Casillas marcadas a mano, irregulares y saliéndose del recuadro.
    for j, nombre in enumerate(("limpio", "combinada")):
        lz, verdad = dibujar_marcas_a_mano(random.Random(semilla * 1000 + 980 + j))
        out.append(Caso(f"marcas_a_mano-{nombre}", DISPOSICIONES_SUELTAS[2], _degradacion(nombre), False,
                        pdf_de_paginas([{"ops": lz.ops}]), verdad, conjunto="ajuste"))
    # Vistos impresos, limpios y degradados.
    for j, nombre in enumerate(("limpio", "desenfoque", "combinada")):
        lz, verdad = dibujar_vistos(random.Random(semilla * 1000 + 985 + j))
        out.append(Caso(f"vistos-{nombre}", DISPOSICIONES_SUELTAS[3], _degradacion(nombre), False,
                        pdf_de_paginas([{"ops": lz.ops}]), verdad, conjunto="ajuste"))
    # Imagen suelta (PNG y JPEG): casillas buscadas sin bibliotecas nuevas.
    for j, (formato, nombre) in enumerate((("png", "limpio"), ("png", "giro"), ("jpg", "ruido"), ("jpg", "limpio"))):
        rng = random.Random(semilla * 1000 + 970 + j)
        lz, verdad = dibujar_formulario("pegado", rng)
        out.append(Caso(f"imagen_{formato}-{nombre}", "pegado", _degradacion(nombre), False,
                        pdf_de_paginas([{"ops": lz.ops}]), verdad, conjunto="ajuste", formato=formato))
    # COMPROBACIÓN: plantilla B con todas las degradaciones, mixta, tabla dudosa e imágenes; y los negativos.
    base = semilla * 1000 + 5000
    for g, deg in enumerate(DEGRADACIONES):
        lz, verdad = dibujar_formulario_b(random.Random(base + g))
        out.append(Caso(f"b-{deg.nombre}", "plantilla_b", deg, False, pdf_de_paginas([{"ops": lz.ops}]), verdad,
                        conjunto="comprobacion", conjunto_casillas="ajuste"))
    rng = random.Random(base + 100)
    lz, verdad = dibujar_formulario_b(rng)
    out.append(Caso("mixto_b-combinada", "plantilla_b", _degradacion("combinada"), True,
                    pdf_de_paginas([{"ops": lz.ops}]), verdad,
                    ["Entrada en registro " + str(rng.randint(1000, 9999)), "Copia para la persona interesada."],
                    conjunto="comprobacion", conjunto_casillas="ajuste"))
    lz, verdad = dibujar_formulario_b(random.Random(base + 101), celda_partida=True)
    out.append(Caso("tabla_dudosa_b-limpio", "plantilla_b", _degradacion("limpio"), False,
                    pdf_de_paginas([{"ops": lz.ops}]), verdad, conjunto="comprobacion", conjunto_casillas="ajuste"))
    for j, (formato, nombre) in enumerate((("png", "limpio"), ("jpg", "combinada"))):
        lz, verdad = dibujar_formulario_b(random.Random(base + 110 + j))
        out.append(Caso(f"imagen_{formato}_b-{nombre}", "plantilla_b", _degradacion(nombre), False,
                        pdf_de_paginas([{"ops": lz.ops}]), verdad, conjunto="comprobacion", conjunto_casillas="ajuste",
                        formato=formato))
    # Plantilla C: la comprobación de casillas (marcas, disposición y degradaciones propias). No se ajusta con
    # ella: si se mira un fallo suyo para corregir, pasa a ajuste y se dice.
    # Una página limpia y una por degradación propia, con las tres marcas cada una, con dos semillas.
    for s, (g, deg) in ((s, gd) for s in range(2) for gd in enumerate((_degradacion("limpio"), *DEGRADACIONES_C))):
        lz, verdad = dibujar_formulario_c(random.Random(base + 300 + 10 * s + g))
        out.append(Caso(f"c-{deg.nombre}-{s + 1}", "plantilla_c", deg, False, pdf_de_paginas([{"ops": lz.ops}]),
                        verdad, conjunto="comprobacion"))
    for j, (nombre, dibujo) in enumerate(NEGATIVOS):
        for d, deg in enumerate(("limpio", "combinada")):
            lz, verdad = dibujo(random.Random(base + 200 + 10 * j + d))
            out.append(Caso(f"neg_{nombre}-{deg}", "negativo", _degradacion(deg), False,
                            pdf_de_paginas([{"ops": lz.ops}]), verdad, conjunto="comprobacion"))
    return out


def coste_estimado(caso) -> float:
    """Coste relativo fijo de medir un caso (sin fichero de costes): un PDF se lee dos veces (sin y con relectura, la
    primera recuperada de disco) y relee si la degradación lo hace probable; una imagen suelta, una vez. Por página
    (hoy todas de una) y por píxeles dibujados."""
    deg = getattr(caso, "degradacion", None)
    if deg is None:
        return 1.0
    if getattr(caso, "formato", "pdf") == "pdf":
        base = 2.0 + (2.0 if deg.dudosa or deg.ilegible or deg.dpi < 300 or deg.ruido or deg.desenfoque else 0.0)
    else:
        base = 1.0
    if getattr(caso, "mixto", False):
        base += 0.5
    return base * getattr(caso, "paginas", 1) * max(0.25, (deg.dpi / 300) ** 2)


def reparto(todos: list, parte: tuple[int, int] | None) -> list:
    """`parte` = (i, n), 1 ≤ i ≤ n, cualquier n: reparto determinista por coste estimado. De más caro a más barato
    (desempate por nombre), cada caso va a la parte con menos carga acumulada (desempate por número de parte). Cada
    parte mide los suyos en el orden de la lista."""
    if parte is None:
        return list(todos)
    i, n = parte
    if not 1 <= i <= n:
        raise ValueError(f"parte {i}/{n} fuera de rango")
    cargas = [0.0] * n
    destino: dict[int, int] = {}
    for k in sorted(range(len(todos)), key=lambda k: (-coste_estimado(todos[k]), getattr(todos[k], "nombre", str(k)))):
        j = min(range(n), key=lambda j: (cargas[j], j))
        destino[k] = j
        cargas[j] += coste_estimado(todos[k])
    return [c for k, c in enumerate(todos) if destino[k] == i - 1]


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
    for renglon in v.get("recuadros_pos") or []:
        for t in renglon:
            u, w = punto_girado(t[0], t[1] / rh, d.giro, ancho_px, alto_img)
            t[0], t[1], t[2], t[3] = rx + u * rw, ry + w * rh, t[2] * rw, t[3] * rh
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


def puntuar_casillas(verdad: list[dict], extraidos: list[dict], tolerancia_fila: float = 0.012,
                     umbral_etiqueta: float = 0.85) -> dict:
    """Casillas: se agrupan por fila (las de la verdad por su centro; las extraídas por la caja de su línea) y cada
    casilla de la verdad se empareja por POSICIÓN, no por orden en la línea: con la leída cuya caja propia
    (`caja_casilla`) contiene su centro (con un ancho de holgura) y, si la leída no trae caja, con la de etiqueta
    parecida (≥ `umbral_etiqueta`). Una casilla de más o de menos no desplaza a las demás. Estado igual = acierto;
    distinto = estado_erroneo; leída sin pareja = invención; verdad sin pareja = omisión.

    Aparte, lo que el criterio de encendido mira (`criterio_encender`): `marcadas_omitidas` (marcadas de la verdad
    sin pareja), por separado las de un grupo y las sueltas (`grupo` None: `marcadas_agrupadas…`,
    `marcadas_sueltas…`); `grupos_enganosos`: grupos de opciones (mismo `grupo`, dos o más casillas) con alguna
    marcada omitida (o dudosa, que no se escribe) y alguna vacía escrita «[ ]», que se leen como contestados de otra
    manera; y `grupos_elegida_omitida`, los más claros de ellos: con todas sus
    marcadas omitidas y todas las demás leídas «[ ]», como si nadie hubiera contestado."""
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
    cuenta = {"acierto": 0, "estado_erroneo": 0, "omision": 0, "invencion": 0, "n": len(verdad),
              # La grave es la [X] inventada; y el estado erróneo, separado por sentido.
              "invencion_marcada": 0, "invencion_vacia": 0, "marcada_leida_vacia": 0, "vacia_leida_marcada": 0,
              "marcadas_omitidas": 0, "grupos_elegida_omitida": 0, "grupos_enganosos": 0,
              "marcadas_agrupadas": 0, "marcadas_agrupadas_omitidas": 0, "marcadas_sueltas": 0,
              "marcadas_sueltas_omitidas": 0}
    resultado: dict[int, str] = {}                 # id de la casilla de la verdad -> acierto / estado_erroneo / omision
    detalle: list[dict] = []

    def apunta(e: dict, resultado: str, verdad_c: dict | None = None) -> None:
        detalle.append({"etiqueta": e.get("etiqueta"), "marcada": e.get("marcada"), "caja_linea": e.get("caja"),
                        "resultado": resultado, "verdad": verdad_c and {"etiqueta": verdad_c.get("etiqueta"),
                                                                       "marcada": verdad_c.get("marcada")}})

    def inventada(e: dict) -> None:
        cuenta["invencion"] += 1
        cuenta["invencion_marcada" if e.get("marcada") else "invencion_vacia"] += 1
        apunta(e, "invencion")

    def en_su_sitio(e: dict, c: dict) -> float | None:   # distancia si la caja de la leída cae sobre la verdad
        k = e.get("caja_casilla")
        if not k or "x" not in c:
            return None
        cx, cy = k["x"] + k["w"] / 2, k["y"] + k["h"] / 2
        d = abs(cx - c["x"])
        return d if d <= k["w"] and abs(cy - c["y"]) <= max(k["h"], tolerancia_fila) else None
    usadas: set = set()
    for fila in filas_v:
        yc = sum(c["y"] for c in fila) / len(fila)
        cand = [k for k in lineas if k not in usadas and k[0] - tolerancia_fila <= yc <= k[0] + k[1] + tolerancia_fila]
        leidas = [e for k in sorted(cand, key=lambda k: k[2]) for e in lineas[k]]
        usadas.update(cand)
        libres = list(range(len(leidas)))
        pareja: dict[int, int] = {}                # verdad (índice en la fila) -> leída
        fila = sorted(fila, key=lambda c: c["x"])
        for i, c in enumerate(fila):               # por la caja de cada casilla leída
            ds = [(d, j) for j in libres if (d := en_su_sitio(leidas[j], c)) is not None]
            if ds:
                pareja[i] = min(ds)[1]
                libres.remove(pareja[i])
        for i, c in enumerate(fila):               # sin caja, por su etiqueta (cada una una vez)
            if i in pareja:
                continue
            ps = [(_parecido(leidas[j].get("etiqueta") or "", c.get("etiqueta") or ""), -j) for j in libres
                  if not leidas[j].get("caja_casilla")]
            if ps and max(ps)[0] >= umbral_etiqueta:
                pareja[i] = -max(ps)[1]
                libres.remove(pareja[i])
        for i, c in enumerate(fila):
            if i not in pareja:
                cuenta["omision"] += 1
                cuenta["marcadas_omitidas"] += bool(c["marcada"])
                resultado[id(c)] = "omision"
                continue
            e = leidas[pareja[i]]
            resultado[id(c)] = "acierto" if bool(e["marcada"]) == c["marcada"] else "estado_erroneo"
            if bool(e["marcada"]) == c["marcada"]:
                cuenta["acierto"] += 1
                apunta(e, "acierto", c)
            else:
                cuenta["estado_erroneo"] += 1
                cuenta["marcada_leida_vacia" if c["marcada"] else "vacia_leida_marcada"] += 1
                apunta(e, "estado_erroneo", c)
        for j in libres:
            inventada(leidas[j])
    for k, v in lineas.items():
        if k not in usadas:
            for e in v:
                inventada(e)
    grupos: dict[str, list[dict]] = {}
    for c in verdad:
        if c.get("grupo"):
            grupos.setdefault(c["grupo"], []).append(c)
        if c.get("bloque"):
            cuenta[f"n_{c['bloque']}"] = cuenta.get(f"n_{c['bloque']}", 0) + 1
            cuenta[f"omision_{c['bloque']}"] = (cuenta.get(f"omision_{c['bloque']}", 0)
                                                + (resultado.get(id(c)) == "omision"))
        if c["marcada"]:
            tipo = "agrupadas" if c.get("grupo") else "sueltas"
            cuenta[f"marcadas_{tipo}"] += 1
            cuenta[f"marcadas_{tipo}_omitidas"] += resultado.get(id(c)) == "omision"
    for cs in grupos.values():
        marcadas, vacias = [c for c in cs if c["marcada"]], [c for c in cs if not c["marcada"]]
        if len(cs) >= 2 and marcadas and vacias and all(resultado.get(id(c)) == "omision" for c in marcadas) \
                and all(resultado.get(id(c)) == "acierto" for c in vacias):
            cuenta["grupos_elegida_omitida"] += 1
        if len(cs) >= 2 and any(resultado.get(id(c)) == "omision" for c in marcadas) and \
                any(resultado.get(id(c)) == "acierto" for c in vacias):
            cuenta["grupos_enganosos"] += 1
    # Cada línea leída con casillas y su secuencia de estados (una casilla contada dos veces se ve aquí).
    por_linea = [{"etiqueta": " ".join(x for x in [v[0].get("grupo") and f"{v[0]['grupo']}:",
                                                   *(e.get("etiqueta") or "?" for e in v)] if x),
                  "estados": " ".join("[X]" if e.get("marcada") else "[ ]" for e in v),
                  "caja_linea": v[0].get("caja")} for _, v in sorted(lineas.items(), key=lambda kv: (kv[0][0], kv[0][2]))]
    return {"cuenta": cuenta, "detalle": detalle, "lineas": por_linea}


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


def _tabla_por_fila(filas: list[list[str]], texto: str, por_celdas: bool | None) -> list[list[bool | None]]:
    """Por fila de la tabla: `[en orden, por celdas]` como en `puntuar_tabla` (por celdas None si no se mide)."""
    t, tc = normalizar(texto.replace("|", " ")), normalizar(texto)
    return [[normalizar(" ".join(c for c in f if c)) in t,
             normalizar(" | ".join(f)) in tc if por_celdas is True else None] for f in filas]


def nuevos_al_encender(apagada: dict, encendida: dict) -> dict:
    """Lo que encender estropea en UN caso, campo a campo (no restando totales, que esconden un arreglo y un
    estropicio): `errores` = campos con valor erróneo encendida que apagada no lo tenían (bien, omitidos o sin
    valor: el valor del campo vecino), los acertados que pasan a aproximados (un dígito cambiado en un valor
    largo) y los inventados que apagada no estaban; `perdidas` = campos bien leídos que encendida se omiten o quedan sin
    valor, filas de tabla bien leídas que se rompen (en orden o por celdas) y textos obligatorios que desaparecen."""
    bien = ("acierto", "aproximado")
    pares = list(zip(apagada["campos"]["detalle"], encendida["campos"]["detalle"]))
    erroneos = sum(1 for a, e in pares if a["resultado"] != "valor_erroneo" and e["resultado"] == "valor_erroneo")
    aproximados = sum(1 for a, e in pares if a["resultado"] == "acierto" and e["resultado"] == "aproximado")
    perdidos = sum(1 for a, e in pares if a["resultado"] in bien and e["resultado"] in ("omision", "sin_valor"))

    def inventados(p: dict) -> Counter:
        return Counter((normalizar(x.get("etiqueta") or ""), normalizar(x.get("valor") or ""))
                       for x in p["campos"].get("inventados") or [])
    inv = sum((inventados(encendida) - inventados(apagada)).values())
    filas = sum(1 for a, e in zip(apagada.get("tabla_por_fila") or [], encendida.get("tabla_por_fila") or [])
                if any(x is True and y is not True for x, y in zip(a, e)))
    obligatorios = len(set(encendida.get("obligatorios_faltan") or []) - set(apagada.get("obligatorios_faltan") or []))
    return {"errores": erroneos + aproximados + inv, "campos_erroneos": erroneos, "campos_aproximados": aproximados,
            "campos_inventados": inv,
            "perdidas": perdidos + filas + obligatorios, "campos_perdidos": perdidos, "filas_rotas": filas,
            "obligatorios_perdidos": obligatorios}


def puntuar_recuadros(renglones: list[list[str]], tiras: list[dict] | None, texto: str,
                      posiciones: list[list[list[float]]] | None = None) -> dict:
    """Cada tira de recuadros leída aparte que ENTRÓ en el texto (`entra`), contra lo escrito en los recuadros
    BAJO ELLA (`renglones`: por renglón, el contenido de cada tramo de recuadros seguidos; `posiciones`: la caja de
    cada tramo, [centro x, centro y, ancho, alto] sobre la página). Bajo la tira: los tramos a su altura que solapan
    con ella al menos la mitad del más estrecho de los dos. Correcta: lo leído es lo escrito en los tramos bajo ella
    (seguidos, del mismo renglón, sin leer aún). Parcial: un trozo de lo escrito bajo ella. Falsa: lo demás (sin
    nada escrito debajo, otro texto, un tramo leído dos veces, dos renglones juntos). Las parciales son error
    (`errores` = parciales + falsas). `de_una_cifra` y `correctas_de_una_cifra`: las que entran con un solo carácter
    (las más fáciles de inventar). `sin_tira`: tramos que ninguna tira correcta cubrió. `fuera_del_texto`: correctas
    que luego no están en el texto de la página."""
    def compacto(x: str) -> str:
        return "".join(normalizar(x).split())
    libres = [[compacto(x) for x in r] for r in renglones]
    cajas = posiciones or [[None] * len(r) for r in renglones]
    t = compacto(texto)
    out = {"tramos": sum(len(r) for r in libres), "tiras": 0, "correctas": 0, "parciales": 0, "falsas": 0,
           "errores": 0, "de_una_cifra": 0, "correctas_de_una_cifra": 0, "sin_tira": 0, "fuera_del_texto": 0}

    def bajo(tira: dict) -> list[tuple[int, int]]:
        if not tira.get("caja"):
            return []
        x, y, w, h = tira["caja"]
        out_ = []
        for r, fila in enumerate(cajas):
            for i, c in enumerate(fila):
                if c is None:
                    continue
                cx, cy, cw, ch = c
                solape = min(x + w, cx + cw / 2) - max(x, cx - cw / 2)
                if y - h / 2 <= cy <= y + 1.5 * h and solape >= 0.5 * min(w, cw):
                    out_.append((r, i))
        return sorted(out_)
    for tira in tiras or []:
        if tira.get("entra") is None:
            continue
        out["tiras"] += 1
        e = compacto(tira["entra"])
        una = len(e) == 1
        out["de_una_cifra"] += una
        debajo = bajo(tira)
        renglon = {r for r, _ in debajo}
        indices = [i for _, i in debajo]
        seguidos = len(renglon) == 1 and indices == list(range(indices[0], indices[0] + len(indices)))
        escrito = "".join(libres[r][i] or "" for r, i in debajo) if seguidos else ""
        libres_aun = seguidos and all(libres[r][i] is not None for r, i in debajo)
        if e and libres_aun and e == escrito:
            for r, i in debajo:
                libres[r][i] = None
            out["correctas"] += 1
            out["correctas_de_una_cifra"] += una
            out["fuera_del_texto"] += e not in t
        elif e and libres_aun and e in escrito:
            out["parciales"] += 1
        else:
            out["falsas"] += 1
    out["errores"] = out["parciales"] + out["falsas"]
    out["sin_tira"] = sum(1 for r in libres for x in r if x is not None)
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
                      "relectura_omitida": rel.get("omitida"),
                      "recuadros_sin_leer": fila.get("recuadros_sin_leer"),
                      "segundos_recuadros": fila.get("segundos_recuadros"),
                      "recuadros_leidos": fila.get("recuadros_leidos"),
                      "segundos_lectura_recuadros": fila.get("segundos_lectura_recuadros"),
                      # Cada tira leída aparte: lo leído, su confianza y lo que entró o por qué no.
                      "recuadros_tiras": fila.get("recuadros_tiras"),
                      # Lecturas de recuadros que quedaron sin su etiqueta (su línea, ilegible), señaladas.
                      "recuadros_sin_su_linea": fila.get("recuadros_sin_su_linea", 0)}}
    # Relectura: intentada (y qué se eligió) aunque no ganara, para no confundir «no relee» con «relee y se queda».
    res["pagina"]["relectura_intentada"] = bool(rel.get("dpi_relectura"))
    res["pagina"]["zonas_elegidas"] = [z.get("elegida") for z in rel.get("zonas", [])]
    # Casillas dibujadas vistas por el producto (regla que decidió cada una), para cruzarlas con lo puntuado.
    if fila.get("casillas_detalle"):
        res["casillas"]["dibujadas"] = fila["casillas_detalle"]
    res["pagina"]["senalada"] = calidad == "revision_humana" or res["pagina"]["sin_texto"] or dudosa
    # Tablas detectadas por el orden de lectura: cuántas van por celdas y cuántas quedan dudosas (por filas).
    paginas = (doc.informe_paginas or {}).values()
    detectadas = sum(f.get("tablas", 0) + f.get("tablas_ocr", 0) for f in paginas)
    por_celdas = sum(f.get("tablas_por_celdas", 0) + f.get("tablas_por_celdas_ocr", 0) for f in paginas)
    res["rejillas"] = {"tablas": detectadas, "por_celdas": por_celdas, "dudosas": detectadas - por_celdas}
    # Lo leído aparte en los recuadros, contra lo escrito en ellos (sin «recuadros» en la verdad: nada escrito).
    res["recuadros"] = puntuar_recuadros(v.get("recuadros") or [], fila.get("recuadros_tiras"), doc.texto or "",
                                         v.get("recuadros_pos"))
    # Por fila de tabla y por texto obligatorio, para ver qué se pierde al encender (`nuevos_al_encender`).
    res["tabla_por_fila"] = _tabla_por_fila(v["tabla"], doc.texto or "", v.get("tabla_por_celdas"))
    compacto_ = "".join(normalizar(doc.texto or "").split())
    res["obligatorios_faltan"] = [x for x in v.get("obligatorios", [])
                                  if "".join(normalizar(x).split()) not in compacto_]
    if "prohibidos" in v or "obligatorios" in v:
        t = normalizar(doc.texto)
        compacto = "".join(t.split())
        res["negativo"] = {
            "prohibidos": len(v.get("prohibidos", [])),
            "prohibidos_presentes": sum(1 for x in v.get("prohibidos", []) if normalizar(x) in t),
            "obligatorios": len(v.get("obligatorios", [])),
            "obligatorios_ausentes": sum(1 for x in v.get("obligatorios", [])
                                         if "".join(normalizar(x).split()) not in compacto),
            "casillas_inventadas": res["casillas"]["cuenta"]["invencion"],
            "campos_inventados": res["campos"]["cuenta"]["invencion"]}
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


def empeora(g: dict) -> bool:
    """La relectura de revisión empeoró la página: perdió aciertos, filas o texto obligatorio, o inventó campos."""
    return (g.get("campos_acierto", 0) < 0 or g.get("casillas_acierto", 0) < 0 or g.get("filas_en_orden", 0) < 0
            or g.get("campos_invencion", 0) > 0 or g.get("obligatorios_perdidos", 0) > 0)


def _totales_vacios() -> dict:
    return {"paginas": 0, "errores": 0, "campos": {}, "casillas": {}, "tabla": {}, "ganancia_relectura": {},
            "paginas_senaladas": 0, "paginas_releidas": 0, "paginas_texto_dudoso": 0, "negativo": {}, "rejillas": {},
            "recuadros": {}, "revision": {"paginas": 0, "releidas": 0, "empeoran": 0, "ganancia": {},
                                          "segundos": 0.0, "segundos_normal": 0.0}}


def resumen(resultados: list[dict]) -> dict:
    """Totales por tipo de campo y por degradación (con relectura, que es la lectura del producto). Las casillas de
    un caso cuentan en el conjunto `conjunto_casillas` (si lo trae), no en el suyo."""
    tot: dict = {}
    for r in resultados:
        conjunto = r.get("conjunto", "ajuste")
        de_casillas = r.get("conjunto_casillas") or conjunto
        if "error" not in r and de_casillas != conjunto:
            t = tot.setdefault(f"conjunto:{de_casillas}", _totales_vacios())
            for k, n in r["con_relectura"]["casillas"]["cuenta"].items():
                t["casillas"][k] = t["casillas"].get(k, 0) + n
        for clave in ("todas", f"conjunto:{conjunto}", r["degradacion"],
                      *((f"plantilla:{r['disposicion']}",) if r.get("disposicion") == "plantilla_c" else ())):
            t = tot.setdefault(clave, _totales_vacios())
            if "error" in r:              # un caso con error cuenta como error, no desaparece de los totales
                t["errores"] += 1
                continue
            t["paginas"] += 1
            con = r["con_relectura"]
            for tipo in ("campos", "casillas"):
                if tipo == "casillas" and clave == f"conjunto:{conjunto}" and de_casillas != conjunto:
                    continue                      # cuentan en su conjunto de casillas (arriba)
                for k, n in con[tipo]["cuenta"].items():
                    t[tipo][k] = t[tipo].get(k, 0) + n
            for k, n in con["tabla"].items():
                t["tabla"][k] = t["tabla"].get(k, 0) + n
            for k, n in r["ganancia_relectura"].items():
                t["ganancia_relectura"][k] = t["ganancia_relectura"].get(k, 0) + n
            t["paginas_senaladas"] += con["pagina"]["senalada"]
            t["paginas_releidas"] += con["pagina"]["releida"]
            t["paginas_texto_dudoso"] += con.get("senales", {}).get("texto_dudoso", False)
            for k, n in (con.get("negativo") or {}).items():
                t["negativo"][k] = t["negativo"].get(k, 0) + n
            for k, n in (con.get("rejillas") or {}).items():
                t["rejillas"][k] = t["rejillas"].get(k, 0) + n
            for k, n in (con.get("recuadros") or {}).items():
                t["recuadros"][k] = t["recuadros"].get(k, 0) + n
            if "ganancia_revision" in r:
                rv, g = t["revision"], r["ganancia_revision"]
                rv["paginas"] += 1
                rv["releidas"] += r["con_relectura_revision"]["pagina"].get("releida", False)
                rv["empeoran"] += empeora(g)
                for k, n in g.items():
                    rv["ganancia"][k] = round(rv["ganancia"].get(k, 0) + n, 4)
                rv["segundos"] = round(rv["segundos"] + r["segundos"].get("con_relectura_revision", 0), 2)
                rv["segundos_normal"] = round(rv["segundos_normal"] + r["segundos"].get("con_relectura", 0), 2)
    return tot


#: Criterio para encender recuadros y formularios: PROVISIONAL, fijado por el organizador antes de medir y sin que
#: NADIE haya visto ningún resultado de la plantilla C; encender exige la decisión del propietario: cumplirlo no
#: autoriza a encender. Solo puede cumplirse con la medición ENTERA (sin `--solo`, sin una parte suelta, completa, sin
#: casos con error, con las `C_PAGINAS` páginas de C y sus `C_CASILLAS` casillas) y con la comparación con la lectura
#: apagada (`--comparar-sin-formularios`). Ningún tope se sube para que salga: es de esperar que hoy NO se cumpla.
#: - casillas: 0 estados erróneos, 0 inventadas, 0 grupos engañosos (alguna marcada omitida o dudosa y alguna vacía
#:   escrita «[ ]»), en todos los casos;
#: - plantilla C: como mucho `CRITERIO_OMISION_C_MAX` de omisiones de sus casillas; y, aparte, de sus marcadas
#:   omitidas, en grupo y sueltas (`grupo` None) cada una en su línea, con el mismo máximo;
#: - texto: 0 tiras de recuadros falsas o parciales (con cuántas entraron), y, por caso y campo, 0 errores nuevos al
#:   encender (bien → mal, o inventado) y 0 pérdidas nuevas (bien → omitido, fila de tabla rota, texto obligatorio
#:   que desaparece), en la lectura del producto y en la misma sin relectura (`nuevos_al_encender`). Las tiras y los
#:   totales de campos ya se han visto en las plantillas A y B (no son ciegos); el recuento por caso, no.
#: La medición entera es además la de referencia: semilla 7, 300 ppp, `spa`.
CRITERIO_OMISION_C_MAX = 0.4
C_PAGINAS, C_CASILLAS = 8, 176


AVISO_CRITERIO = ("Criterio provisional, fijado por el organizador antes de medir y sin que nadie haya visto ningún "
                  "resultado de la plantilla C; encender exige la decisión del propietario. Cumplirlo NO autoriza a "
                  "encender. Las tiras de recuadros y los totales de campos (encendida frente a apagada) ya se "
                  "habían visto en las plantillas A y B; el recuento por caso y campo de lo nuevo al encender, no.")
#: Bloques de la plantilla C (`bloque` de cada casilla de su verdad): sus omisiones se enseñan por separado, sin
#: cambiar el tope.
BLOQUES_C = ("lista", "matriz", "suelta")
#: Declarado ANTES de medir C (sin haber visto nada suyo), por lo que se sabe del lector: no lee matrices con los
#: rótulos de columna arriba.
DECLARACION_PREVIA_C = ("Declarado antes de medir C: el lector no lee matrices con los rótulos de columna arriba; "
                        "las 16 casillas de la matriz de cada página quedan sin etiqueta (no se escriben), 16 de "
                        "sus 22 casillas, más del tope del 40 %: hoy C no puede cumplir.")


def _fraccion(a: int, b: int) -> float | None:
    return round(a / b, 4) if b else None


def criterio_encender(informe: dict) -> dict:
    """El criterio de encendido (ver `CRITERIO_OMISION_C_MAX`) aplicado al informe: cada comprobación con su valor,
    su máximo y si cumple, y si se cumple todo, que solo puede ser con la medición ENTERA. Provisional, fijado por el
    organizador antes de medir: «cumple» NO autoriza a encender (`AVISO_CRITERIO`); encender exige la decisión del
    propietario."""
    totales = informe.get("totales") or {}
    t = (totales.get("todas") or {}).get("casillas") or {}
    rec = (totales.get("todas") or {}).get("recuadros") or {}
    pc = totales.get("plantilla:plantilla_c") or {}
    c = pc.get("casillas") or {}
    comparacion = informe.get("sin_formularios") or {}

    nuevos = comparacion.get("nuevos_al_encender") or {}

    def nuevo(lectura: str, que: str) -> int | None:
        return (nuevos.get(lectura) or {}).get(que)
    comprobaciones = [
        {"que": "estados erróneos (todos los casos)", "valor": t.get("estado_erroneo", 0), "maximo": 0},
        {"que": "casillas inventadas (todos los casos)", "valor": t.get("invencion", 0), "maximo": 0},
        {"que": "grupos engañosos: alguna marcada omitida o dudosa y alguna vacía escrita [ ] (todos los casos)",
         "valor": t.get("grupos_enganosos", 0), "maximo": 0},
        {"que": "omisiones en la plantilla C (fracción de sus casillas)",
         "valor": _fraccion(c.get("omision", 0), c.get("n", 0)), "maximo": CRITERIO_OMISION_C_MAX},
        {"que": "marcadas omitidas en la plantilla C, en grupo (fracción de sus marcadas en grupo)",
         "valor": _fraccion(c.get("marcadas_agrupadas_omitidas", 0), c.get("marcadas_agrupadas", 0)),
         "maximo": CRITERIO_OMISION_C_MAX},
        {"que": "marcadas omitidas en la plantilla C, sueltas (fracción de sus marcadas sueltas)",
         "valor": _fraccion(c.get("marcadas_sueltas_omitidas", 0), c.get("marcadas_sueltas", 0)),
         "maximo": CRITERIO_OMISION_C_MAX},
        {"que": "tiras de recuadros falsas o parciales (todos los casos; ya vistas en A y B)",
         "valor": rec.get("falsas", 0) + rec.get("parciales", 0), "maximo": 0,
         "nota": f"de {rec.get('tiras', 0)} tiras que entraron en el texto ({rec.get('correctas', 0)} correctas)"},
        *({"que": f"{que} al encender, por caso y campo ({lectura.replace('_', ' ')})",
           "valor": nuevo(lectura, clave), "maximo": 0}
          for clave, que in (("errores", "errores nuevos (a valor erróneo desde cualquier otro, acierto → aproximado, "
                                         "o inventado)"),
                             ("perdidas", "pérdidas nuevas (bien → omitido, fila de tabla rota, texto obligatorio "
                                          "que desaparece)"))
          for lectura in ("producto", "misma_lectura"))]
    for x in comprobaciones:
        x["cumple"] = x["valor"] is not None and x["valor"] <= x["maximo"]
    errores = (totales.get("todas") or {}).get("errores", 0)
    par = informe.get("parametros") or {}
    entera = {"completo": bool(informe.get("completo")), "sin_solo": not par.get("solo"),
              "sin_parte_suelta": informe.get("parte") is None, "sin_errores": not errores,
              "paginas_c": pc.get("paginas", 0) == C_PAGINAS, "casillas_c": c.get("n", 0) == C_CASILLAS,
              # La comparación con la lectura apagada, sobre todos los casos medidos.
              "comparada_entera": bool(comparacion) and comparacion.get("casos") == len(informe.get("casos") or []),
              # La medición de referencia: semilla, resolución e idioma de serie.
              "semilla_7": informe.get("semilla") == 7, "ppp_300": informe.get("dpi_ocr") == 300,
              "idioma_spa": informe.get("idiomas") == "spa"}
    bloques = [{"bloque": b, "omitidas": c.get(f"omision_{b}", 0), "casillas": c.get(f"n_{b}", 0),
                "fraccion": _fraccion(c.get(f"omision_{b}", 0), c.get(f"n_{b}", 0))} for b in BLOQUES_C]
    return {"provisional": True, "fijado_por": "organizador, antes de medir, sin haber visto la plantilla C",
            "aviso": AVISO_CRITERIO, "entera": entera, "completo": entera["completo"], "casos_con_error": errores,
            "marcadas_omitidas": t.get("marcadas_omitidas", 0),
            "marcadas_omitidas_c": c.get("marcadas_omitidas", 0), "comprobaciones": comprobaciones,
            "declaracion_previa_c": DECLARACION_PREVIA_C, "omisiones_c_por_bloque": bloques,
            "cumple": bool(all(entera.values()) and all(x["cumple"] for x in comprobaciones))}


def _estado_erroneo(k: dict) -> str:
    """Errores de estado sobre las casillas EMPAREJADAS (las que se leyeron y tienen verdad), por sentido."""
    e = k.get("estado_erroneo", 0)
    return (f"{e} de {e + k.get('acierto', 0)} emparejadas "
            f"({k.get('marcada_leida_vacia', 0)} / {k.get('vacia_leida_marcada', 0)})")


def _omision(k: dict) -> str:
    """Omitidas sobre el total de casillas de la verdad."""
    return f"{k.get('omision', 0)} de {k.get('n', 0)}"


def _invencion(k: dict) -> str:
    """Inventadas, con las [X] aparte (la grave) de las [ ]."""
    return f"{k.get('invencion', 0)} ([X] {k.get('invencion_marcada', 0)} / [ ] {k.get('invencion_vacia', 0)})"


def _relectura(p: dict) -> str:
    if p.get("releida"):
        return "releída"
    if p.get("relectura_intentada"):
        return "intentada, original"
    if p.get("relectura_omitida"):
        return f"omitida: {p['relectura_omitida']}"
    return "pedida, sin hacer" if p.get("calidad_ocr") == "releer_mayor_resolucion" else "no"


def _rejillas(r: dict | None) -> str:
    """«por celdas / dudosas» de las tablas detectadas (el precio de exigir una rejilla fiable)."""
    if not r:
        return "—"
    return f"{r.get('por_celdas', 0)} / {r.get('dudosas', 0)}"


def markdown(informe: dict) -> str:
    errores = sum(1 for r in informe["casos"] if "error" in r)
    L = [f"# Formularios sintéticos — OCR de formularios ({informe['version']})", "", f"> **{AVISO}**", "",
         f"Semilla {informe['semilla']}, Tesseract {informe.get('tesseract')}, idiomas {informe['idiomas']}, "
         f"{informe['dpi_ocr']} ppp de primera lectura. Parte {informe.get('parte') or 'única'}: "
         f"{len(informe['casos'])} de {informe.get('casos_previstos', len(informe['casos']))} casos medidos, "
         f"**{errores} con error**{'' if informe.get('completo', True) else ', MEDICIÓN INCOMPLETA'}.", ""]
    if informe.get("parada"):
        L += [f"**MEDICIÓN PARADA:** {informe['parada']}", ""]
    if not any("error" not in r for r in informe["casos"]):
        # Sin un solo caso medido no hay resultado: ni tablas de ceros ni totales que parezcan cifras.
        errores_vistos = sorted({r["error"] for r in informe["casos"] if "error" in r})
        L += ["## SIN RESULTADOS: 0 casos medidos", "",
              "Este informe no contiene ninguna cifra de calidad." +
              (" Errores: " + "; ".join(f"`{x}`" for x in errores_vistos[:5]) if errores_vistos else ""), ""]
        return "\n".join(L) + "\n"
    L += ["## Por página (con relectura; Δ = ganancia de la relectura)", "",
         "| Caso (conjunto) | Campos ✓ | ≈ | Valor ✗ | Sin valor | Omisión | Invención | Casillas ✓ | "
         "Estado ✗ de emparejadas (X→vacía / vacía→X) | Omitidas de total | Inventadas ([X] / [ ]) | Filas tabla | Señalada | Relectura | Δ campos | "
         "Δ casillas |",
         "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---:|---:|"]
    for r in informe["casos"]:
        if "error" in r:
            L.append(f"| {r['caso']} ({r.get('conjunto')}) | error: {r['error']} |" + " |" * 15)
            continue
        c, k, t, p, g = (r["con_relectura"]["campos"]["cuenta"], r["con_relectura"]["casillas"]["cuenta"],
                         r["con_relectura"]["tabla"], r["con_relectura"]["pagina"], r["ganancia_relectura"])
        L.append(f"| {r['caso']} ({r.get('conjunto')}) | {c['acierto']}/{c['n']} | {c['aproximado']} | {c['valor_erroneo']} | {c['sin_valor']} | "
                 f"{c['omision']} | {c['invencion']} | {k['acierto']}/{k['n']} | {_estado_erroneo(k)} | {_omision(k)} | "
                 f"{_invencion(k)} | {t['filas_en_orden']}/{t['filas']} | {'sí' if p['senalada'] else 'no'} | "
                 f"{_relectura(p)} | {g['campos_acierto']:+d} | {g['casillas_acierto']:+d} |")
    L += ["", "## Señales y tablas por página", "",
          "| Caso | Esperada | Texto dudoso | Tramos dudosos | Avisos | Casillas no buscadas | Filas por celdas | "
          "Separador en rejilla dudosa | Tablas: por celdas / dudosas |", "|---|---|---|---:|---|---|---:|---:|---:|"]
    for r in informe["casos"]:
        if "error" in r:
            continue
        s, t = r["con_relectura"].get("senales", {}), r["con_relectura"]["tabla"]
        L.append(f"| {r['caso']} | {s.get('esperada')} | {'sí' if s.get('texto_dudoso') else 'no'} | "
                 f"{s.get('tramos_dudosos', 0)} | {', '.join(s.get('avisos') or []) or '—'} | "
                 f"{s.get('casillas_no_buscadas') or '—'} | "
                 f"{t['filas_por_celdas'] if 'filas_por_celdas' in t else '—'}"
                 f"{'/' + str(t['filas']) if 'filas_por_celdas' in t else ''} | "
                 f"{t.get('separador_en_rejilla_dudosa', '—')} | {_rejillas(r['con_relectura'].get('rejillas'))} |")
    L += ["", "## Totales por conjunto y por degradación (con relectura)", "",
          "Los umbrales se miran SOLO con `conjunto:ajuste`; `conjunto:comprobacion` dice si generalizan. Las "
          "casillas de la plantilla B cuentan en `ajuste` (con sus vistos se ajustó); el resto de la plantilla B, en "
          "`comprobacion`. Las casillas de `comprobacion` son las de la plantilla C (no se ajusta con ella).", "",
          "| Grupo | Páginas | Errores | Campos ✓ | ≈ | Valor ✗ | Sin valor | Omisión | Invención | Casillas ✓ | "
          "Estado ✗ de emparejadas (X→vacía / vacía→X) | Omitidas de total | Inventadas ([X] / [ ]) | Filas tabla | Señaladas | Texto dudoso | Releídas | Δ campos | Δ casillas | "
          "Tablas: por celdas / dudosas |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for nombre, t in informe["totales"].items():
        c, k, g = t["campos"], t["casillas"], t["ganancia_relectura"]
        L.append(f"| {nombre} | {t['paginas']} | {t.get('errores', 0)} | {c.get('acierto', 0)}/{c.get('n', 0)} | "
                 f"{c.get('aproximado', 0)} | {c.get('valor_erroneo', 0)} | {c.get('sin_valor', 0)} | "
                 f"{c.get('omision', 0)} | {c.get('invencion', 0)} | {k.get('acierto', 0)}/{k.get('n', 0)} | "
                 f"{_estado_erroneo(k)} | {_omision(k)} | {_invencion(k)} | "
                 f"{t['tabla'].get('filas_en_orden', 0)}/{t['tabla'].get('filas', 0)} | {t['paginas_senaladas']} | "
                 f"{t['paginas_texto_dudoso']} | {t['paginas_releidas']} | {g.get('campos_acierto', 0):+d} | "
                 f"{g.get('casillas_acierto', 0):+d} | {_rejillas(t.get('rejillas'))} |")
    L += ["", "## Releer también las páginas de revisión humana (opción apagada en el producto)", "",
          "Frente a la relectura normal; la página sigue marcada para revisión aunque gane.", "",
          "| Grupo | Páginas | Releídas | Empeoran | Δ campos | Δ invención campos | Δ casillas | Δ filas | "
          "Δ confianza media | Texto obligatorio perdido | s/página normal | s/página con revisión |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for nombre, t in informe["totales"].items():
        rv = t.get("revision") or {}
        if not rv.get("paginas"):
            continue
        g, n = rv["ganancia"], rv["paginas"]
        L.append(f"| {nombre} | {n} | {rv['releidas']} | {rv['empeoran']} | {g.get('campos_acierto', 0):+d} | "
                 f"{g.get('campos_invencion', 0):+d} | {g.get('casillas_acierto', 0):+d} | {g.get('filas_en_orden', 0):+d} | "
                 f"{g.get('confianza_media', 0):+.3f} | {g.get('obligatorios_perdidos', 0):+d} | "
                 f"{rv['segundos_normal'] / n:.2f} | {rv['segundos'] / n:.2f} |")
    negativos = [r for r in informe["casos"] if "error" not in r and r["con_relectura"].get("negativo")]
    if negativos:
        L += ["", "## Casos negativos (comprobación): nada debe inventarse ni borrarse", "",
              "| Caso | Uniones falsas | Texto perdido | Casillas inventadas | Campos inventados |", "|---|---:|---:|---:|---:|"]
        for r in negativos:
            n = r["con_relectura"]["negativo"]
            L.append(f"| {r['caso']} | {n['prohibidos_presentes']}/{n['prohibidos']} | "
                     f"{n['obligatorios_ausentes']}/{n['obligatorios']} | {n['casillas_inventadas']} | "
                     f"{n['campos_inventados']} |")
    L += ["", "## Recuadros leídos aparte, contra lo escrito bajo cada tira (con relectura)", "",
          "Por tira que entra en el texto, emparejada por POSICIÓN con lo escrito debajo. Errores = parciales (un "
          "trozo de lo escrito) + falsas (lo que no estaba escrito ahí). De una cifra: las que entran con un solo "
          "carácter (correctas / todas). Sin tira: tramos escritos que ninguna tira correcta cubrió. Fuera del texto: "
          "correctas que no llegan al texto de la página. Ajuste y comprobación, siempre por separado (no se suman).",
          "", "| Conjunto | Tiras que entran | Correctas | Parciales | Falsas | Errores | De una cifra | "
          "Sin tira (de tramos) | Fuera del texto |", "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for conjunto in CONJUNTOS:
        q = (informe["totales"].get(f"conjunto:{conjunto}") or {}).get("recuadros") or {}
        L.append(f"| {conjunto} | {q.get('tiras', 0)} | {q.get('correctas', 0)} | {q.get('parciales', 0)} | "
                 f"{q.get('falsas', 0)} | {q.get('errores', 0)} | "
                 f"{q.get('correctas_de_una_cifra', 0)}/{q.get('de_una_cifra', 0)} | "
                 f"{q.get('sin_tira', 0)}/{q.get('tramos', 0)} | {q.get('fuera_del_texto', 0)} |")
    cr = informe.get("criterio_encender")
    if cr:
        faltan = [k for k, v in cr["entera"].items() if not v]
        entera = "ENTERA" if not faltan else "NO ENTERA (no puede cumplir): " + ", ".join(faltan)
        L += ["", "## Criterio para encender recuadros y formularios (provisional, fijado por el organizador antes de "
              "medir; encender exige la decisión del propietario)", "", f"> **{cr['aviso']}**", "",
              f"> **{AVISO_C_YA_USADA}**",
              "", f"Medición {entera}; {cr['casos_con_error']} casos con "
              f"error. Marcadas omitidas: {cr['marcadas_omitidas']} (en C: {cr['marcadas_omitidas_c']}). "
              f"**{'CUMPLE (no autoriza a encender)' if cr['cumple'] else 'NO CUMPLE'}.**", "",
              "| Comprobación | Valor | Máximo | Cumple |",
              "|---|---:|---:|---|"]
        L += [f"| {x['que']} | {x['valor']}{' (' + x['nota'] + ')' if x.get('nota') else ''} | {x['maximo']} | "
              f"{'sí' if x['cumple'] else 'no'} |" for x in cr["comprobaciones"]]
        L += ["", "La lectura apagada no relee: frente a la del producto (con relectura), lo nuevo al encender incluye "
              "también lo que cambie la relectura. Lecturas que compara cada cifra:", "",
              *(f"- {k.replace('_', ' ')}: {v}" for k, v in LECTURAS_COMPARADAS.items()), ""]
        info = (informe.get("sin_formularios") or {}).get("informativo") or {}
        frente = info.get("nuevos_al_encender_frente_al_producto_apagado")
        if frente is not None:
            que = LECTURAS_COMPARADAS["frente_al_producto_apagado"]
            L += [f"Solo información, {info.get('casos', 0)} casos ({que}): errores nuevos {frente.get('errores', 0)}, pérdidas nuevas {frente.get('perdidas', 0)} "
                  f"({json.dumps(frente, ensure_ascii=False)}).", ""]
        L += [f"> {cr['declaracion_previa_c']}", "",
              "| Bloque de C | Omitidas | Casillas | Fracción |",
              "|---|---:|---:|---:|"]
        L += [f"| {b['bloque']} | {b['omitidas']} | {b['casillas']} | {b['fraccion']} |"
              for b in cr["omisiones_c_por_bloque"]]
        L += ["", "| Grupo | Marcadas omitidas (en grupo / sueltas) | Grupos engañosos | De ellos, con la elegida "
              "omitida y el resto en [ ] |", "|---|---:|---:|---:|"]
        L += [f"| {nombre} | {k.get('marcadas_omitidas', 0)} ({k.get('marcadas_agrupadas_omitidas', 0)}/"
              f"{k.get('marcadas_agrupadas', 0)} / {k.get('marcadas_sueltas_omitidas', 0)}/"
              f"{k.get('marcadas_sueltas', 0)}) | {k.get('grupos_enganosos', 0)} | "
              f"{k.get('grupos_elegida_omitida', 0)} |"
              for nombre, k in ((n, t["casillas"]) for n, t in informe["totales"].items())]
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


class PlazoDelCaso(BaseException):
    """El caso pasó de su plazo: se apunta como error y la medición sigue con el siguiente. Hereda de BaseException
    para que ningún `except Exception` del producto la trague y siga trabajando fuera de plazo."""


class PlazoDeAdmision(BaseException):
    """La carga de OCR no se admitió dentro del plazo de la comprobación previa."""


class MedicionDetenida(Exception):
    """Los primeros casos fallaron todos por lo mismo: seguir solo gastaría el tiempo de la medición."""

    def __init__(self, motivo: str, resultados: list[dict]):
        super().__init__(motivo)
        self.resultados = resultados


def esperando_recursos(frame) -> bool:
    """¿Está el proceso esperando la admisión del coordinador o la guarda (no haciendo OCR)?"""
    while frame is not None:
        if frame.f_code.co_name in ("esperar", "guarda_acotada", "_tomar") and \
                frame.f_code.co_filename.endswith("recursos.py"):
            return True
        frame = frame.f_back
    return False


@contextmanager
def plazo_caso(segundos: float | None, excepcion: type[BaseException] = PlazoDelCaso):
    """Plazo de un caso con SIGALRM (hilo principal; el OCR con un proceso corre en él). Al vencer salta
    `PlazoDelCaso` dentro del caso: subprocess.run mata a su hijo al recibir la excepción. El mensaje distingue
    «esperando recursos» (admisión del coordinador o guarda) de un OCR lento."""
    import signal

    if not segundos or not hasattr(signal, "SIGALRM"):
        yield
        return

    def vencido(signum, frame):
        if esperando_recursos(frame):
            raise excepcion(f"esperando recursos: la carga de OCR no se admitió en {segundos:g} s")
        raise excepcion(f"plazo del caso agotado ({segundos:g} s)")
    anterior = signal.signal(signal.SIGALRM, vencido)
    signal.setitimer(signal.ITIMER_REAL, segundos)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, anterior)


#: Plazo de la comprobación previa de admisión (la reanudación del coordinador pide unos 120 s de estabilidad).
ADMISION_PLAZO_S = 180.0


def bloqueos_actuales() -> list[str]:
    """Lo que el coordinador dice que impide ahora una carga de OCR (sin tocar su configuración)."""
    from s9k_integracion import recursos

    try:
        c = recursos._coordinador("diagnóstico de la admisión de OCR")
        with c._estado() as e:
            x = recursos.Entrada(0, "ocr", recursos.TIPOS["ocr"].reserva_mib, [], c.reloj(), "diagnóstico")
            motivos = list(c.bloqueos_vigilancia(e, x))
            if not motivos and not c._cabe(e, x):
                vivas = ", ".join(f"{r.tipo}#{r.ticket}" for r in e["reservas"])
                motivos.append(f"no cabe en memoria o en la cola (reservas vivas: {vivas or 'ninguna'})")
        return motivos
    except Exception as exc:  # noqa: BLE001 - es un diagnóstico: que diga por qué no pudo
        return [f"sin diagnóstico del coordinador ({type(exc).__name__}: {exc})"]


def admision_previa(plazo_s: float = ADMISION_PLAZO_S) -> str | None:
    """Antes del primer caso: ¿se admite una carga de OCR en `plazo_s`? None si sí; si no, el motivo (los bloqueos
    del coordinador), para no gastar el plazo de cada caso esperando recursos que no llegan."""
    from s9k_integracion import recursos
    from s9k_integracion.errores import ParadaFinal, RecursosInsuficientes

    try:
        with plazo_caso(plazo_s, PlazoDeAdmision):
            with recursos.carga_pesada("ocr", "comprobación previa de la medición de formularios"):
                pass
    except PlazoDeAdmision:
        motivos = bloqueos_actuales()
        return (f"la carga de OCR no se admite en {plazo_s:g} s; el coordinador dice: "
                f"{'; '.join(motivos) or 'ningún bloqueo propio (¿guarda externa?)'}")
    except (ParadaFinal, RecursosInsuficientes, recursos.GuardaEnEspera) as exc:
        return f"la carga de OCR no se admite: {exc}"
    return None


#: Si los primeros casos fallan todos por lo mismo, la medición se para.
PARAR_TRAS_FALLOS_IGUALES = 3


def _clase_de_error(texto: str) -> str:
    return re.sub(r"\d+(\.\d+)?", "#", texto)


def crear_motor(idiomas: tuple[str, ...], dpi_ocr: int, formularios: bool):
    from s9k_integracion.ocr import ConfigOcr, MotorOcr

    return MotorOcr(ConfigOcr(idiomas=idiomas, procesos=1, dpi=dpi_ocr, formularios=formularios))


def version_tesseract() -> str | None:
    from s9k_integracion.ocr import MotorOcr

    m = MotorOcr.si_disponible()
    return m.version if m else None


def con_carpeta(motor, carpeta: Path):
    """El mismo motor con su propia carpeta de reanudación (la del caso y la configuración; nunca compartida)."""
    import copy
    from dataclasses import replace

    m = copy.copy(motor)
    m.config = replace(motor.config, dir_reanudacion=carpeta)
    return m


def medir_caso(caso: Caso, motor, semilla: int, motor_sin=None) -> dict:
    """Dibuja, degrada y lee un caso con el producto (sin y con relectura) y lo puntúa. La lectura con relectura
    recupera de disco la primera lectura (carpeta propia del caso y de esta configuración) y solo hace las
    relecturas; el tiempo publicado de «con relectura» es el real: primera lectura completa más relecturas. Con
    `motor_sin` (formularios desactivados), la misma imagen ya dibujada se lee también sin relectura y sin
    formularios: lo que activar formularios cambia del texto normal; y, desde 1.17.0, apagada como el producto de hoy
    (sin formularios y CON relectura, `sin_formularios_producto`), solo como información aparte: el criterio no la
    usa. Las dos lecturas apagadas comparten su carpeta de reanudación (la segunda solo hace las relecturas)."""
    from s9k_integracion.documentos import leer_imagen, leer_pdf
    from s9k_integracion.ocr import TopesRelectura

    fila: dict = {}
    with tempfile.TemporaryDirectory(prefix="s9k-form-") as d:
        img = degradar(recortar_region(dibujar(caso.vector, caso.degradacion.dpi, Path(d)), caso),
                       caso.degradacion, semilla)
        pdf = escanear(caso, img)
        t0 = time.monotonic()
        if caso.formato == "pdf":
            m = con_carpeta(motor, Path(d) / "reanudacion-formularios")
            sin = leer_pdf(pdf, nombre=f"{caso.nombre}.pdf", ocr=m, relectura=None)
            t1 = time.monotonic()
            con = leer_pdf(pdf, nombre=f"{caso.nombre}.pdf", ocr=m, relectura=TopesRelectura())
            t2 = time.monotonic()
            # Opción apagada en el producto: releer también las páginas de revisión humana (para decidir con cifras).
            rev = leer_pdf(pdf, nombre=f"{caso.nombre}.pdf", ocr=m, relectura=TopesRelectura(releer_revision=True))
            t2b = time.monotonic()
            t_rev = t2b - t2
            m_sin = con_carpeta(motor_sin, Path(d) / "reanudacion-sin-formularios") if motor_sin is not None else None
            otro = leer_pdf(pdf, nombre=f"{caso.nombre}.pdf", ocr=m_sin, relectura=None) if m_sin else None
            t3 = time.monotonic()
            # Apagada como el producto de hoy: con relectura (recupera la lectura de arriba y solo relee).
            otro_producto = (leer_pdf(pdf, nombre=f"{caso.nombre}.pdf", ocr=m_sin, relectura=TopesRelectura())
                             if m_sin else None)
            t2 = t2b
        else:           # imagen suelta: sin relectura (no la hay para imágenes)
            datos = imagen_suelta(pdf, caso.formato, caso.degradacion.dpi, Path(d))
            sin = con = leer_imagen(datos, nombre=f"{caso.nombre}.{caso.formato}", ocr=motor)
            rev, t_rev = None, 0.0
            t1 = t2 = time.monotonic()
            otro = (leer_imagen(datos, nombre=f"{caso.nombre}.{caso.formato}", ocr=motor_sin)
                    if motor_sin is not None else None)
            otro_producto = otro            # una imagen suelta no se relee: es la misma lectura
            t3 = time.monotonic()
    fila["sin_relectura"] = puntuar_documento(caso, sin)
    fila["con_relectura"] = puntuar_documento(caso, con)
    fila["ganancia_relectura"] = ganancia(fila["sin_relectura"], fila["con_relectura"])
    fila["segundos"] = {"sin_relectura": round(t1 - t0, 2), "con_relectura": round(t2 - t0 - t_rev, 2)}
    if rev is not None:
        p_rev = puntuar_documento(caso, rev)
        fila["con_relectura_revision"] = p_rev
        con_p = fila["con_relectura"]
        fila["ganancia_revision"] = {
            **ganancia(con_p, p_rev),
            "confianza_media": round((p_rev["pagina"]["confianza_media"] or 0) - (con_p["pagina"]["confianza_media"] or 0), 4),
            "obligatorios_perdidos": ((p_rev.get("negativo") or {}).get("obligatorios_ausentes", 0)
                                      - (con_p.get("negativo") or {}).get("obligatorios_ausentes", 0))}
        # Primera lectura completa más sus relecturas (la primera se recupera de disco: su tiempo es el medido).
        fila["segundos"]["con_relectura_revision"] = round(t1 - t0 + t_rev, 2)
    if otro is not None:
        fila["sin_formularios"] = puntuar_documento(caso, otro)
        fila["segundos"]["sin_formularios"] = round(t3 - t2, 2)
    if otro_producto is not None:
        fila["sin_formularios_producto"] = (fila["sin_formularios"] if otro_producto is otro
                                            else puntuar_documento(caso, otro_producto))
    return fila


#: La plantilla C ya se midió una vez (2cb21d6c): desde entonces se conocen sus totales y ya no es ciega.
AVISO_C_YA_USADA = ("La plantilla C ya se usó una vez (primera lectura gastada en la medición de 2cb21d6c): medirla "
                    "otra vez solo dice si algo empeora; no es una comprobación a ciegas.")


#: Qué dos lecturas compara cada cifra de lo nuevo al encender (encendida frente a apagada, misma imagen).
LECTURAS_COMPARADAS = {
    "producto": "encendida con relectura frente a apagada SIN relectura (la referencia del criterio)",
    "misma_lectura": "encendida sin relectura frente a apagada sin relectura (la referencia del criterio)",
    "frente_al_producto_apagado": "encendida con relectura frente a apagada CON relectura, como el producto de hoy "
                                  "(solo información; el criterio no la usa)"}


def comparacion_sin_formularios(resultados: list[dict]) -> dict | None:
    """Totales de la lectura sin formularios frente a la misma con formularios, ambas sin relectura y sobre la misma
    imagen, en todo el conjunto (que activar formularios no estropee el texto normal)."""
    pares = [r for r in resultados if "error" not in r and "sin_formularios" in r]
    if not pares:
        return None
    sin = [{**r, "con_relectura": r["sin_formularios"]} for r in pares]
    con = [{**r, "con_relectura": r["sin_relectura"]} for r in pares]
    # Coste de buscar recuadros sin leer con formularios apagados (dibujo en gris aparte), frente a la lectura entera.
    busqueda = sum((r["sin_formularios"].get("pagina") or {}).get("segundos_recuadros") or 0.0 for r in pares)
    lectura = sum((r.get("segundos") or {}).get("sin_formularios") or 0.0 for r in pares)
    nuevos: dict = {}
    for contra, clave in (("producto", "con_relectura"), ("misma_lectura", "sin_relectura")):
        for r in pares:
            for k, n in nuevos_al_encender(r["sin_formularios"], r[clave]).items():
                nuevos.setdefault(contra, {})[k] = nuevos.get(contra, {}).get(k, 0) + n
    # Solo información (el criterio no la usa): encendida con relectura frente a apagada como el producto de hoy
    # (también con relectura), en los casos que la tienen.
    con_prod = [r for r in pares if "sin_formularios_producto" in r]
    frente_al_producto: dict = {}
    for r in con_prod:
        for k, n in nuevos_al_encender(r["sin_formularios_producto"], r["con_relectura"]).items():
            frente_al_producto[k] = frente_al_producto.get(k, 0) + n
    return {"casos": len(pares), "sin_formularios": resumen(sin).get("todas"),
            "con_formularios": resumen(con).get("todas"),
            # Lo nuevo al encender, por caso y campo: frente a la lectura del producto (con relectura; la apagada no
            # relee, así que entra también lo que cambie la relectura) y frente a la misma lectura sin relectura.
            "nuevos_al_encender": nuevos,
            # Qué lecturas compara cada cifra de `nuevos_al_encender` y de `informativo`.
            "lecturas_comparadas": LECTURAS_COMPARADAS,
            "informativo": {"casos": len(con_prod),
                            "apagada_como_el_producto": resumen(
                                [{**r, "con_relectura": r["sin_formularios_producto"]} for r in con_prod]
                            ).get("todas") if con_prod else None,
                            "nuevos_al_encender_frente_al_producto_apagado": frente_al_producto if con_prod else None},
            "recuadros_sin_leer": {
                "paginas_con_aviso": sum(1 for r in pares
                                         if (r["sin_formularios"].get("pagina") or {}).get("recuadros_sin_leer")),
                "segundos_busqueda": round(busqueda, 2), "segundos_lectura": round(lectura, 2),
                "fraccion_del_tiempo": round(busqueda / lectura, 3) if lectura else None},
            # Recuadros con contenido leídos aparte y escritos en el texto, y su coste, en cada lectura.
            "recuadros_leidos": {modo: _recuadros_leidos(pares, clave, seg)
                                 for modo, clave, seg in (("sin_formularios", "sin_formularios", "sin_formularios"),
                                                          ("con_formularios", "sin_relectura", "sin_relectura"))}}


def _recuadros_leidos(pares: list[dict], clave: str, seg: str) -> dict:
    pags = [(r[clave].get("pagina") or {}) for r in pares]
    lectura = sum((r.get("segundos") or {}).get(seg) or 0.0 for r in pares)
    coste = sum(p.get("segundos_lectura_recuadros") or 0.0 for p in pags)
    contra: dict = {c: {} for c in CONJUNTOS}     # siempre los dos conjuntos, por separado
    for r in pares:                               # contra lo escrito, por conjunto (`puntuar_recuadros`)
        c = contra.setdefault(r.get("conjunto", "ajuste"), {})
        for k, n in (r[clave].get("recuadros") or {}).items():
            c[k] = c.get(k, 0) + n
    return {"recuadros": sum(p.get("recuadros_leidos") or 0 for p in pags),
            "paginas": sum(1 for p in pags if p.get("recuadros_leidos")), "contra_lo_escrito": contra,
            "segundos": round(coste, 2), "fraccion_del_tiempo": round(coste / lectura, 3) if lectura else None}


def ejecutar(semilla: int, idiomas: tuple[str, ...], dpi_ocr: int, solo: list[str] | None,
             formularios: bool = True, parte: tuple[int, int] | None = None, plazo_s: float | None = 600.0,
             al_terminar_caso=None, comparar: bool = False) -> list[dict]:
    """Mide los casos (los de `solo`, de la `parte`), cada uno con su plazo. Tras cada caso llama a
    `al_terminar_caso(resultados)` (para guardar el informe: si la medición se corta, lo medido queda)."""
    motor = crear_motor(idiomas, dpi_ocr, formularios)
    motor_sin = crear_motor(idiomas, dpi_ocr, False) if comparar else None
    out: list[dict] = []
    for caso in reparto([c for c in casos(semilla) if not solo or c.nombre in solo], parte):
        fila: dict = {"caso": caso.nombre, "disposicion": caso.disposicion, "degradacion": caso.degradacion.nombre,
                      "mixto": caso.mixto, "conjunto": caso.conjunto, "formato": caso.formato,
                      "conjunto_casillas": caso.conjunto_casillas or caso.conjunto}
        t0 = time.monotonic()
        try:
            with plazo_caso(plazo_s):
                fila.update(medir_caso(caso, motor, semilla, motor_sin) if motor_sin is not None
                            else medir_caso(caso, motor, semilla))
        except (Exception, PlazoDelCaso) as exc:  # noqa: BLE001 - un caso que falla se informa y no tumba la medición
            fila["error"] = f"{type(exc).__name__}: {exc}"[:300]
        fila["segundos_caso"] = round(time.monotonic() - t0, 2)
        out.append(fila)
        if al_terminar_caso is not None:
            al_terminar_caso(out)
        primeros = out[:PARAR_TRAS_FALLOS_IGUALES]
        if len(out) == PARAR_TRAS_FALLOS_IGUALES and all("error" in r for r in primeros) and \
                len({_clase_de_error(r["error"]) for r in primeros}) == 1:
            raise MedicionDetenida(f"los {len(primeros)} primeros casos fallaron por lo mismo: {primeros[0]['error']}",
                                   out)
    return out


def _parte(texto: str | None) -> tuple[int, int] | None:
    if not texto:
        return None
    m = re.fullmatch(r"(\d+)/(\d+)", texto.strip())
    if not m:
        raise argparse.ArgumentTypeError("--parte debe ser I/N, p. ej. 2/4")
    i, n = int(m.group(1)), int(m.group(2))
    if not 1 <= i <= n:
        raise argparse.ArgumentTypeError(f"--parte {texto}: I debe estar entre 1 y N")
    return i, n


def escribir_informe(salida: Path, informe: dict, sufijo: str = "") -> None:
    salida.mkdir(parents=True, exist_ok=True)
    informe = {**informe, "criterio_encender": criterio_encender(informe)}
    tmp = salida / f".formularios_sinteticos{sufijo}.json.tmp"
    tmp.write_text(json.dumps(informe, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(salida / f"formularios_sinteticos{sufijo}.json")
    (salida / f"formularios_sinteticos{sufijo}.md").write_text(markdown(informe), encoding="utf-8")


def unir(ficheros: list[Path], salida: Path) -> int:
    """Junta los informes de las partes en uno. Código 1 si falta alguna parte, alguna está incompleta o algún caso
    falló."""
    partes = [json.loads(Path(f).read_text(encoding="utf-8")) for f in ficheros]
    distintos = {json.dumps(p.get("parametros"), sort_keys=True) for p in partes}
    if len(distintos) != 1 or None in [p.get("parametros") for p in partes]:
        print("no se unen partes de mediciones distintas (versión, semilla, idiomas, ppp, casos o plazo)")
        return 1
    orden = {c.nombre: k for k, c in enumerate(casos(partes[0]["semilla"]))} if partes else {}
    resultados = sorted((r for p in partes for r in p["casos"]), key=lambda r: orden.get(r["caso"], 10 ** 6))
    previstos = sum(p.get("casos_previstos", len(p["casos"])) for p in partes)
    etiquetas = {p.get("parte") for p in partes}
    ns = {e.split("/")[1] for e in etiquetas if e}
    todas = len(ns) == 1 and len(partes) == len(etiquetas) and \
        etiquetas == {f"{i}/{next(iter(ns))}" for i in range(1, int(next(iter(ns))) + 1)}
    par = partes[0].get("parametros") or {} if partes else {}
    esperados = [c.nombre for c in casos(partes[0]["semilla"]) if not par.get("solo") or c.nombre in par["solo"]] \
        if partes else []
    medidos = {r["caso"] for r in resultados}
    faltan = [x for x in esperados if x not in medidos]
    completo = bool(partes) and todas and all(p.get("completo") for p in partes) and len(resultados) == previstos \
        and not faltan
    informe = {**{k: partes[0][k] for k in ("aviso", "version", "semilla", "idiomas", "dpi_ocr", "tesseract",
                                            "parametros")},
               "parte": None, "partes": [p.get("parte") for p in partes], "casos_previstos": previstos,
               "completo": completo, "casos_faltantes": faltan, "casos": resultados, "totales": resumen(resultados),
               "sin_formularios": comparacion_sin_formularios(resultados)}
    escribir_informe(salida, informe)
    errores = sum(1 for r in resultados if "error" in r)
    print(f"{len(resultados)} casos de {len(partes)} partes, {errores} con error, completo={completo}")
    if faltan:
        print(f"faltan {len(faltan)} casos (los totales NO son de la medición completa): {', '.join(faltan)}")
    return 0 if completo and not errores else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="formularios_sinteticos")
    ap.add_argument("--salida", type=Path, required=True)
    ap.add_argument("--semilla", type=int, default=7)
    ap.add_argument("--idiomas", default="spa")
    ap.add_argument("--dpi-ocr", type=int, default=300)
    ap.add_argument("--solo", nargs="*")
    ap.add_argument("--parte", type=_parte, help="I/N, cualquier N: la parte I del reparto por coste estimado")
    ap.add_argument("--plazo-caso", type=float, default=600.0, help="segundos por caso (0 = sin plazo)")
    ap.add_argument("--unir", nargs="+", type=Path, help="junta los JSON de las partes en un informe")
    ap.add_argument("--comparar-sin-formularios", action="store_true",
                    help="lee también cada caso sin formularios y sin relectura, sobre la misma imagen (todo el "
                         "conjunto): lo que activar formularios cambia del texto normal")
    a = ap.parse_args(argv)
    if a.unir:
        return unir(a.unir, a.salida)
    idiomas = tuple(a.idiomas.split("+"))
    nombres = {c.nombre for c in casos(a.semilla)}
    desconocidos = sorted(set(a.solo or ()) - nombres)
    if desconocidos or a.solo == []:
        print(f"--solo con casos que no existen: {desconocidos or '(ninguno pedido)'}")
        return 1
    previstos = len(reparto([c for c in casos(a.semilla) if not a.solo or c.nombre in a.solo], a.parte))
    if previstos == 0:
        print("ningún caso que medir")
        return 1
    sufijo = f".parte-{a.parte[0]}-de-{a.parte[1]}" if a.parte else ""
    cabecera = {"aviso": AVISO, "version": VERSION, "semilla": a.semilla, "idiomas": a.idiomas, "dpi_ocr": a.dpi_ocr,
                "tesseract": version_tesseract(), "parte": f"{a.parte[0]}/{a.parte[1]}" if a.parte else None,
                "casos_previstos": previstos,
                # Lo que tiene que coincidir para unir partes.
                "parametros": {"version": VERSION, "semilla": a.semilla, "idiomas": a.idiomas, "dpi_ocr": a.dpi_ocr,
                               "solo": sorted(a.solo or []), "plazo_caso": a.plazo_caso,
                               "comparar_sin_formularios": a.comparar_sin_formularios, "reparto": "coste-v1",
                               "n_partes": a.parte[1] if a.parte else None}}

    def guardar(resultados: list[dict], completo: bool = False) -> None:
        # Caso a caso: un corte por tiempo no pierde lo medido.
        escribir_informe(a.salida, {**cabecera, "completo": completo, "casos": resultados,
                                    "totales": resumen(resultados),
                                    "sin_formularios": comparacion_sin_formularios(resultados)}, sufijo)

    motivo = admision_previa()
    if motivo:
        escribir_informe(a.salida, {**cabecera, "completo": False, "casos": [], "totales": {}, "parada": motivo},
                         sufijo)
        print(f"no se mide: {motivo}")
        return 1
    guardar([])
    try:
        resultados = ejecutar(a.semilla, idiomas, a.dpi_ocr, a.solo, parte=a.parte, plazo_s=a.plazo_caso or None,
                              al_terminar_caso=guardar, comparar=a.comparar_sin_formularios)
    except MedicionDetenida as exc:
        escribir_informe(a.salida, {**cabecera, "completo": False, "casos": exc.resultados,
                                    "totales": resumen(exc.resultados), "parada": str(exc)}, sufijo)
        print(f"medición parada: {exc}")
        return 1
    completo = len(resultados) == previstos
    guardar(resultados, completo)
    errores = sum(1 for r in resultados if "error" in r)
    print(f"{len(resultados)} de {previstos} casos, {errores} con error; informe en {a.salida}")
    return 1 if errores or not completo else 0


if __name__ == "__main__":
    raise SystemExit(main())
