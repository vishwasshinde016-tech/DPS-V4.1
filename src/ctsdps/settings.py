"""Settings, read from the environment (prefix CTSDPS_) or a .env file. Defaults are the tested values."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO = Path(__file__).resolve().parents[2]


def _default_ocr_workers() -> int:
    # measured 26 Nov 2026 (benchmarks/bench_ocr_pool.py, 40 scanned pages, i5-1135G7 4C/8T, OpenVINO):
    # 2x4 = 40.4 pages/min, 2x2 35.2, 1x8 34.0, 3x2 23.8; old 3x1 onnxruntime 29.4. Rule: physical cores / 2.
    physical = max(1, (os.cpu_count() or 4) // 2)
    return max(1, physical // 2)


def _default_ocr_threads() -> int:
    return max(1, (os.cpu_count() or 4) // _default_ocr_workers())


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CTSDPS_", env_file=".env", extra="ignore")

    # where the parsed artifacts go: <derived_root>/<tenant>/<document_version_id>/parse-runs/<parse_run_id>/
    derived_root: Path = REPO / "derived"
    # flow D OCR models (copied with their SHA-256 by scripts/setup-models.ps1)
    models_dir: Path = REPO / "models"
    ocr_workers: int = Field(default_factory=_default_ocr_workers, ge=1, le=64)
    ocr_threads_per_worker: int = Field(default_factory=_default_ocr_threads, ge=1, le=64)
    # page analysis (classification, native text, geometry tables) for long PDFs: one process per physical core
    analysis_workers: int = Field(default_factory=lambda: max(1, (os.cpu_count() or 4) // 2), ge=1, le=64)
    # flow D inference runtime: openvino (default, identical output, faster on Intel/AMD x86) or onnxruntime
    ocr_runtime: str = "openvino"
    # an OCR worker process is replaced after this many pages (0: never); bounds memory, see ocr_pool.py
    ocr_pages_per_worker: int = Field(default=0, ge=0)
    # the architect's allowlist is PDF, XLSX, DOCX and safe CSV; images stay off unless the allowlist grows
    allow_images: bool = False
    # Flow T: Docling TableFormer runs in a separate venv (Docling + torch). Empty = not available.
    heavy_python: str = ""
    table_score_threshold: float = 0.6
    # storage partitions (UDR v2): bounded by unit count and by serialized size, whichever comes first
    partition_max_units: int = Field(default=100, ge=1)
    partition_target_bytes: int = Field(default=8 * 1024 * 1024, ge=1024)
    zstd_level: int = Field(default=3, ge=1, le=19)
    # CSV: records per content unit
    csv_batch_rows: int = Field(default=5000, ge=1)
