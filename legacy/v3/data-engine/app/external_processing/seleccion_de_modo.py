# -*- coding: utf-8 -*-
"""Criterio de modo de procesamiento (LOCAL / HYBRID / BURST), sin efectos.

Es el MISMO criterio de siempre del planificador (`planner.py` lo reexporta con
sus nombres de siempre). Vive aparte porque es una funcion PURA de la carga y
los umbrales: quien solo necesita decidir el modo --la derivacion preventiva por
carga del Encargo D, que corre en el worker-- no tiene por que importar la
cache ni los manifiestos de lotes, que si escriben en disco y el worker nunca
ejecuta.

Variables de entorno: las de `planner.py` (S9K_PROCESSING_MODE y umbrales).
"""
from __future__ import annotations

import os

from external_processing.models import ProcessingMode

# ── Configuracion ─────────────────────────────────────────────────────────────

def _env_float(key: str, default: float) -> float:
    try:
        return float(os.environ.get(key, str(default)))
    except ValueError:
        return default


def _env_int(key: str, default: int) -> int:
    try:
        return int(os.environ.get(key, str(default)))
    except ValueError:
        return default


def _processing_mode() -> ProcessingMode:
    raw = os.environ.get("S9K_PROCESSING_MODE", "auto").strip().lower()
    try:
        return ProcessingMode(raw)
    except ValueError:
        return ProcessingMode.AUTO


class PlannerConfig:
    def __init__(self):
        self.mode = _processing_mode()
        self.local_max_audio_minutes = _env_float("S9K_LOCAL_MAX_AUDIO_MINUTES", 30.0)
        self.local_max_pdf_pages = _env_int("S9K_LOCAL_MAX_PDF_PAGES", 20)
        self.local_max_images = _env_int("S9K_LOCAL_MAX_IMAGES", 10)
        self.burst_min_audio_minutes = _env_float("S9K_BURST_MIN_AUDIO_MINUTES", 120.0)
        self.burst_min_pdf_pages = _env_int("S9K_BURST_MIN_PDF_PAGES", 60)
        self.burst_min_images = _env_int("S9K_BURST_MIN_IMAGES", 30)
        self.max_concurrency = _env_int("S9K_EXTERNAL_MAX_CONCURRENCY", 4)


# ── Calculo de carga ──────────────────────────────────────────────────────────

class SourceLoad:
    """Carga calculada de una fuente."""

    def __init__(self):
        self.audio_minutes: float = 0.0
        self.pdf_pages: int = 0
        self.images: int = 0
        self.total_size_bytes: int = 0

    def add_file(self, bf) -> None:  # bf: external_processing.manifests.BatchFile
        if bf.duration_seconds is not None:
            self.audio_minutes += bf.duration_seconds / 60.0
        if bf.pages is not None:
            self.pdf_pages += bf.pages
        if bf.image_count is not None:
            self.images += bf.image_count
        self.total_size_bytes += bf.size_bytes


def _select_mode(load: SourceLoad, cfg: PlannerConfig) -> tuple[ProcessingMode, list[str]]:
    """Selecciona el modo y devuelve (modo, reason_codes)."""
    if cfg.mode != ProcessingMode.AUTO:
        return cfg.mode, [f"MODE_OVERRIDE_{cfg.mode.value.upper()}"]

    reason_codes: list[str] = []

    # Verificar si supera umbral de burst
    if load.audio_minutes >= cfg.burst_min_audio_minutes:
        reason_codes.append("AUDIO_DURATION_EXCEEDS_BURST_THRESHOLD")
    if load.pdf_pages >= cfg.burst_min_pdf_pages:
        reason_codes.append("PDF_PAGES_EXCEEDS_BURST_THRESHOLD")
    if load.images >= cfg.burst_min_images:
        reason_codes.append("IMAGE_COUNT_EXCEEDS_BURST_THRESHOLD")

    if reason_codes:
        return ProcessingMode.BURST, reason_codes

    # Verificar si supera umbral local (-> hybrid)
    if load.audio_minutes > cfg.local_max_audio_minutes:
        reason_codes.append("AUDIO_DURATION_EXCEEDS_LOCAL_LIMIT")
    if load.pdf_pages > cfg.local_max_pdf_pages:
        reason_codes.append("PDF_PAGES_EXCEEDS_LOCAL_LIMIT")
    if load.images > cfg.local_max_images:
        reason_codes.append("IMAGE_COUNT_EXCEEDS_LOCAL_LIMIT")

    if reason_codes:
        return ProcessingMode.HYBRID, reason_codes

    return ProcessingMode.LOCAL, ["WITHIN_LOCAL_LIMITS"]
