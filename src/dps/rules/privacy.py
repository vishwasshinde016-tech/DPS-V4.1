"""Privacy gate for page images (D13, Part 18.2): decide locally, before any image leaves the machine,
whether a page is an execution / witness / KYC page, and mask ID numbers in any text that is sent.
"""

from __future__ import annotations

import re

_EXEC_STRONG = re.compile(
    r"IN\s+WITNESS\s+WHERE\s?OF|SIGNED\s+(?:SEALED\s+)?AND\s+DELIVERED|"
    r"Signed\s+for\s+and\s+on\s+behalf|in\s+the\s+presence\s+of",
    re.I,
)
_EXEC_WEAK = re.compile(
    r"\bWitness(?:es)?\s*[:\-]|\bCommon\s+Seal\b|Authori[sz]ed\s+Signator(?:y|ies)|"
    r"\bDirector\s*/\s*Secretary\b|\bSignature\s*[:\-]|\bNIC\s*(?:No)?\.?\s*[:\-]",
    re.I,
)
# ID numbers: Sri Lanka NIC (old 9 digits + V/X, new 12 digits), India PAN, Aadhaar, passport-like
ID_PATTERNS = [
    ("NIC", re.compile(r"\b\d{9}[VvXx]\b")),
    ("NIC12", re.compile(r"\b(?:19|20)\d{10}\b")),
    ("PAN", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("AADHAAR", re.compile(r"\b\d{4}\s?\d{4}\s?\d{4}\b")),
    ("PASSPORT", re.compile(r"\b[A-Z]\d{7,8}\b")),
    ("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")),
    ("PHONE", re.compile(r"(?:\+\d{1,3}[\s-]?)?(?:\(?\d{2,4}\)?[\s-]?)\d{3,4}[\s-]?\d{4}\b")),
]


MIN_OCR_CHARS = 200  # below this the local read is too weak to prove a page is safe


def classify_page(text: str) -> dict:
    """EXECUTION if a strong execution phrase appears, or two weak signals; PII if an ID number appears.

    Fails closed (review fix 2): if the local OCR read too little text to judge the page, the image is NOT sent.
    """
    text = text or ""
    strong = bool(_EXEC_STRONG.search(text))
    weak = len(_EXEC_WEAK.findall(text))
    ids = [name for name, rx in ID_PATTERNS[:5] if rx.search(text)]
    execution = strong or weak >= 2
    unreadable = len(text.strip()) < MIN_OCR_CHARS
    return {
        "execution": execution,
        "id_numbers": ids,
        "unreadable": unreadable,
        "send_image": not execution and not ids and not unreadable,
        "signals": {"strong": strong, "weak": weak},
    }


def mask(text: str) -> tuple[str, int]:
    """Replace ID numbers, emails and phones with tokens; returns masked text and the number of masks."""
    count = 0
    for name, rx in ID_PATTERNS:
        text, n = rx.subn(f"⟦PII:{name}⟧", text)
        count += n
    return text, count


_TAG_SPLIT = re.compile(r"(⟦[^⟧]+⟧)")


def mask_prompt_text(text: str) -> tuple[str, int]:
    """Mask PII in text sent to LLM prompts while preserving inline number/section tags (⟦n17⟧, ⟦s:...⟧)."""
    if not text:
        return text, 0
    parts = _TAG_SPLIT.split(text)
    total = 0
    for idx in range(0, len(parts), 2):  # even indices lie outside ⟦...⟧ tags
        if parts[idx]:
            masked, n = mask(parts[idx])
            parts[idx] = masked
            total += n
    return ("".join(parts) if total else text), total
