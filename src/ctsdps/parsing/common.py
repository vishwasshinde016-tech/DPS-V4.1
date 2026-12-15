"""Shared helpers for every format route."""

from __future__ import annotations

import hashlib
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ctsdps.udr.schemas import ContentUnit, Table, Warning_

WORD = re.compile(r"\w")
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_format(path: Path) -> str:
    """Content first; the extension only tells CSV apart from other text. A spoofed extension does not change it."""
    with open(path, "rb") as f:
        head = f.read(8)
    if head.startswith(b"%PDF-"):
        return "PDF"
    if head.startswith(b"\x89PNG"):
        return "PNG"
    if head.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "TIFF"
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(path) as z:
                names = set(z.namelist())
        except zipfile.BadZipFile:
            return "UNKNOWN"
        if "[Content_Types].xml" in names and any(n.startswith("word/") for n in names):
            return "DOCX"
        if "[Content_Types].xml" in names and any(n.startswith("xl/") for n in names):
            return "XLSX"
        return "ZIP"
    if path.suffix.lower() == ".csv":
        return "CSV"
    return "UNKNOWN"


def word_bag_agreement(a: str, b: str) -> float:
    """Shared words / all words, each counted as often as it occurs, order ignored (layouts may differ)."""
    ca, cb = Counter(re.findall(r"\w+", a.lower())), Counter(re.findall(r"\w+", b.lower()))
    return sum((ca & cb).values()) / max(1, sum((ca | cb).values()))


@dataclass
class ParseResult:
    """What a format route produces; the router turns it into a committed parse run."""

    units: list[ContentUnit] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    warnings: list[Warning_] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    def warn(self, code: str, detail: str, unit_id: str | None = None) -> None:
        self.warnings.append(Warning_(code=code, detail=detail[:500], unit_id=unit_id))
