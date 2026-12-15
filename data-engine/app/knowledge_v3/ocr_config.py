# -*- coding: utf-8 -*-
"""Configuracion TIPADA del OCR local (F-1 / F-3): una sola autoridad.

POR QUE EXISTE
--------------
El worker leia los binarios, el idioma y los plazos del OCR con
`os.environ.get` sueltos repartidos por tres modulos, y la salud del visor
hacia su propia lectura de las mismas variables. Dos lecturas de la misma
configuracion divergen sin que nadie lo vea: la salud podia decir «falta
Tesseract» con el worker leyendo bien, o al reves. Aqui se lee UNA vez, se
valida y se tipa, igual que los topes de `jobs/limites`; el worker
(`ingest_cli`) y la salud del visor (`viewer/app/health/checks.check_ocr`)
usan ESTA clase y ESTA traduccion de idiomas (`es` -> `spa`).

Solo biblioteca estandar: la importa tambien el visor, que no instala las
dependencias del motor.

VARIABLES (`worker.env`)
------------------------
`S9K_TESSERACT_CMD`            binario de Tesseract. Si se declara, SOLO ese
                               (no se cae al PATH: un binario mal declarado se
                               dice, no se sustituye en silencio).
`S9K_PDFTOPPM_CMD`             binario de pdftoppm (poppler-utils), igual.
`S9K_OCR_IDIOMA`               idioma(s) de Tesseract: `spa` por defecto;
                               admite `es`, `spa+eng`, `es+en`.
`S9K_OCR_MAX_PAGINAS`          paginas (o fotogramas) que se leen con OCR por
                               documento. Por defecto 50. Lo que pasa del tope
                               se DECLARA pagina a pagina, no se lee.
`S9K_PDF_MAX_PAGINAS_SONDEADAS` paginas que mira la comprobacion previa de
                               texto nativo de un PDF. Por defecto 300.
`S9K_OCR_MAX_MEGAPIXELES`      tope de una imagen (o fotograma). Por encima es
                               `IMAGEN_DEMASIADO_GRANDE` (bomba de
                               descompresion o escaneo absurdo). Por defecto 100.
`S9K_OCR_SEGUNDOS_POR_LLAMADA` plazo de UNA llamada a Tesseract o pdftoppm.
                               Por defecto 120.

Un valor vacio, no numerico o <= 0 usa el defecto y lo anota en `avisos`: no
hay forma de APAGAR un tope desde la configuracion.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional

ENV_TESSERACT_CMD = "S9K_TESSERACT_CMD"
ENV_PDFTOPPM_CMD = "S9K_PDFTOPPM_CMD"
ENV_IDIOMA = "S9K_OCR_IDIOMA"
ENV_MAX_PAGINAS = "S9K_OCR_MAX_PAGINAS"
ENV_MAX_PAGINAS_SONDEADAS = "S9K_PDF_MAX_PAGINAS_SONDEADAS"
ENV_MAX_MEGAPIXELES = "S9K_OCR_MAX_MEGAPIXELES"
ENV_SEGUNDOS_POR_LLAMADA = "S9K_OCR_SEGUNDOS_POR_LLAMADA"
#: Donde nace el directorio temporal de cada ingesta con OCR
#: (`pipeline/ocr_temporal`). Vacio = el temporal del sistema.
ENV_TMPDIR = "S9K_OCR_TMPDIR"

IDIOMA_POR_DEFECTO = "spa"
#: Cincuenta paginas a 300 ppp con un solo hilo son minutos, dentro del plazo
#: del trabajo (`S9K_INGEST_MAX_SECONDS`, una hora). Un libro escaneado entero
#: se lee por partes o subiendo el tope a proposito.
DEFECTO_MAX_PAGINAS = 50
#: La sonda previa solo lee texto nativo (rapido), pero un PDF de miles de
#: paginas sin texto no puede recorrerse entero antes de empezar.
DEFECTO_MAX_PAGINAS_SONDEADAS = 300
#: 40 MP DECODIFICADOS (un A4 a 600 ppp son ~35 MP). Es lo que cabe con
#: holgura en la memoria del trabajo (`jobs/limites`, 1 GiB de `RLIMIT_AS`)
#: con sus copias. Una JPEG mayor (una foto de movil de 90 MP) NO se rechaza:
#: se decodifica ya reducida (`providers/imagen`) y lo decodificado cabe. Lo
#: que no se puede decodificar reducido y pasa del tope (o una PNG de pocos KB
#: que declara 30 000 x 30 000 pixeles) es `IMAGEN_DEMASIADO_GRANDE`.
DEFECTO_MAX_MEGAPIXELES = 40
DEFECTO_SEGUNDOS_POR_LLAMADA = 120

#: Codigos ISO 639-1 -> codigo de Tesseract. Una sola tabla para el worker y
#: para la salud: `es` tiene que significar lo mismo en los dos.
CODIGOS_DE_IDIOMA = {
    "de": "deu",
    "en": "eng",
    "es": "spa",
    "fr": "fra",
    "it": "ita",
    "pt": "por",
}


def codigo_tesseract(idioma: str) -> str:
    """`es`, `es-ES` o `spa` -> `spa`. Lo que no esta en la tabla, tal cual."""
    base = (idioma or "").strip().split("-", 1)[0].lower()
    return CODIGOS_DE_IDIOMA.get(base, base)


def idiomas_tesseract(pedido: str) -> tuple[str, ...]:
    """`es+en` -> `("spa", "eng")`. Vacio -> el idioma por defecto."""
    partes = [codigo_tesseract(p) for p in (pedido or "").split("+") if p.strip()]
    return tuple(partes) or (IDIOMA_POR_DEFECTO,)


def _binario(configurado: Optional[str], nombre: str,
             path: Optional[str]) -> Optional[str]:
    """Ruta del binario, o `None`. Declarado = SOLO ese; si no, el PATH dado."""
    if configurado:
        ruta = Path(configurado)
        if ruta.is_file() and os.access(ruta, os.X_OK):
            return str(ruta)
        return None
    return shutil.which(nombre, path=path)


@dataclass(frozen=True)
class ConfiguracionOcr:
    tesseract_cmd: Optional[str] = None
    pdftoppm_cmd: Optional[str] = None
    idiomas: tuple[str, ...] = (IDIOMA_POR_DEFECTO,)
    max_paginas: int = DEFECTO_MAX_PAGINAS
    max_paginas_sondeadas: int = DEFECTO_MAX_PAGINAS_SONDEADAS
    max_megapixeles: int = DEFECTO_MAX_MEGAPIXELES
    segundos_por_llamada: int = DEFECTO_SEGUNDOS_POR_LLAMADA
    #: El PATH con el que se buscan los binarios no declarados (el del worker).
    path: Optional[str] = None
    #: Base del directorio temporal de cada ingesta (`S9K_OCR_TMPDIR`).
    directorio_temporal: Optional[str] = None
    avisos: tuple[str, ...] = field(default=())

    @property
    def idioma(self) -> str:
        """El argumento `-l` de Tesseract (`spa`, `spa+eng`)."""
        return "+".join(self.idiomas)

    @property
    def max_pixeles(self) -> int:
        return self.max_megapixeles * 1_000_000

    def ruta_tesseract(self) -> Optional[str]:
        return _binario(self.tesseract_cmd, "tesseract", self.path)

    def ruta_pdftoppm(self) -> Optional[str]:
        return _binario(self.pdftoppm_cmd, "pdftoppm", self.path)

    @classmethod
    def desde_entorno(cls, env: Optional[Mapping[str, str]] = None) -> "ConfiguracionOcr":
        fuente = os.environ if env is None else env
        avisos: list[str] = []

        def entero(nombre: str, defecto: int) -> int:
            crudo = fuente.get(nombre)
            if crudo is None or not str(crudo).strip():
                return defecto
            try:
                valor = int(str(crudo).strip())
            except ValueError:
                valor = 0
            if valor <= 0:
                avisos.append(f"{nombre}={crudo!r} no es un entero positivo; "
                              f"se usa {defecto}")
                return defecto
            return valor

        def texto(nombre: str) -> Optional[str]:
            crudo = fuente.get(nombre)
            return str(crudo).strip() if crudo is not None and str(crudo).strip() else None

        return cls(
            tesseract_cmd=texto(ENV_TESSERACT_CMD),
            pdftoppm_cmd=texto(ENV_PDFTOPPM_CMD),
            idiomas=idiomas_tesseract(texto(ENV_IDIOMA) or IDIOMA_POR_DEFECTO),
            max_paginas=entero(ENV_MAX_PAGINAS, DEFECTO_MAX_PAGINAS),
            max_paginas_sondeadas=entero(ENV_MAX_PAGINAS_SONDEADAS,
                                         DEFECTO_MAX_PAGINAS_SONDEADAS),
            max_megapixeles=entero(ENV_MAX_MEGAPIXELES, DEFECTO_MAX_MEGAPIXELES),
            segundos_por_llamada=entero(ENV_SEGUNDOS_POR_LLAMADA,
                                        DEFECTO_SEGUNDOS_POR_LLAMADA),
            path=fuente.get("PATH"),
            directorio_temporal=texto(ENV_TMPDIR),
            avisos=tuple(avisos),
        )


def idiomas_instalados(salida: str) -> frozenset[str]:
    """Idiomas de `tesseract --list-langs` (stdout + stderr juntos).

    La cabecera («List of available languages in ... (3):») lleva espacios y
    dos puntos; un idioma es una sola palabra (`spa`, `eng`, `osd`).
    """
    return frozenset(
        linea.strip() for linea in salida.splitlines()
        if linea.strip() and " " not in linea.strip() and ":" not in linea
    )


__all__ = [
    "CODIGOS_DE_IDIOMA", "ConfiguracionOcr", "DEFECTO_MAX_MEGAPIXELES",
    "DEFECTO_MAX_PAGINAS", "DEFECTO_MAX_PAGINAS_SONDEADAS",
    "DEFECTO_SEGUNDOS_POR_LLAMADA", "ENV_IDIOMA", "ENV_MAX_MEGAPIXELES",
    "ENV_MAX_PAGINAS", "ENV_MAX_PAGINAS_SONDEADAS", "ENV_PDFTOPPM_CMD",
    "ENV_SEGUNDOS_POR_LLAMADA", "ENV_TESSERACT_CMD", "ENV_TMPDIR", "IDIOMA_POR_DEFECTO",
    "codigo_tesseract", "idiomas_instalados", "idiomas_tesseract",
]
