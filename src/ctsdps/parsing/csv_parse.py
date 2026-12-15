"""CSV route: every value stays text exactly as written (no type guessing: account "00012345" keeps its zeros).

Encoding: UTF-8 (with or without BOM), then cp1252. The decision and its basis are recorded on every batch and in
the metrics; a cp1252 read is an assumption (encoding_verified false, warning CSV_ENCODING_ASSUMED), never a check.
Values such as the Treasury export's literal "null" and zero-padded "04" stay exactly as written.
Delimiter: sniffed among , ; tab |.
Records are grouped into record_batch units of csv_batch_rows; each batch knows its first record number.
Ragged rows are reported, not silently cut.
The records are authoritative. A batch's text is a projection written by the csv module with the file's delimiter
(fields holding the delimiter, quotes or line breaks are quoted) and checked to parse back to the same fields.
Joining fields with the bare delimiter, as before, split every value holding a comma (worldbank_ibrd: 2,731 fields).
"""

from __future__ import annotations

import csv
import io
import time
from pathlib import Path

from ctsdps.parsing.common import ParseResult
from ctsdps.udr.schemas import ContentUnit


def project(records: list[list[str | None]], sep: str) -> str:
    """CSV text of records that csv.reader(..., delimiter=sep) parses back to the same fields ("" for None)."""
    buf = io.StringIO()
    csv.writer(buf, delimiter=sep, quoting=csv.QUOTE_MINIMAL, lineterminator="\n").writerows(
        [["" if v is None else v for v in r] for r in records])
    return buf.getvalue().removesuffix("\n")


def round_trips(text: str, records: list[list[str | None]], sep: str) -> bool:
    back = list(csv.reader(io.StringIO(text, newline=""), delimiter=sep)) if text else []
    return back == [["" if v is None else v for v in r] for r in records]


def _encoding_decision(raw: bytes, enc: str) -> dict:
    """How the text encoding was chosen, recorded so that PASSED never implies an unverified encoding was checked.

    ascii: no byte above 0x7F, every ASCII-compatible encoding reads it the same: verified.
    utf-8: strict UTF-8 decoding of non-ASCII bytes succeeded; random single-byte text almost never forms valid
      UTF-8 sequences, so this is evidence: verified.
    cp1252: UTF-8 failed and cp1252 was assumed. Nearly every byte sequence decodes as cp1252, so nothing confirms
      it; the decoded non-ASCII bytes are recorded for review (uk_hmrc_spend: 0x96 -> en dash): not verified."""
    high = [b for b in raw if b > 0x7F]
    if not high:
        return {"encoding": "ascii", "basis": "no non-ASCII bytes", "verified": True, "non_ascii_bytes": 0,
                "decoded_bytes": {}}
    if enc == "utf-8-sig":
        bom = raw.startswith(b"\xef\xbb\xbf")
        return {"encoding": "utf-8", "basis": "valid UTF-8" + (" with BOM" if bom else ""), "verified": True,
                "non_ascii_bytes": len(high), "decoded_bytes": {}}
    distinct = sorted(set(high))
    return {"encoding": "cp1252", "basis": "fallback: not valid UTF-8, cp1252 assumed", "verified": False,
            "non_ascii_bytes": len(high), "decoded_bytes": {b: bytes([b]).decode("cp1252") for b in distinct[:20]}}


def parse_csv(path: Path, result: ParseResult, batch_rows: int) -> None:
    t = time.perf_counter()
    raw = path.read_bytes()
    text, enc = None, None
    for enc in ("utf-8-sig", "cp1252"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        result.warn("CSV_ENCODING", "not UTF-8 or cp1252: not read")
        return
    encoding = _encoding_decision(raw, enc)
    if not encoding["verified"]:
        chars = ", ".join(f"0x{b:02X}->{ch!r}" for b, ch in encoding["decoded_bytes"].items())
        result.warn("CSV_ENCODING_ASSUMED",
                    f"not valid UTF-8; read as cp1252 by assumption ({encoding['non_ascii_bytes']} non-ASCII bytes: "
                    f"{chars}). Another single-byte code page would read these bytes as other characters; the "
                    "records PASS on structure, not on a verified encoding")
    try:
        sep = csv.Sniffer().sniff(text[:20_000], delimiters=",;\t|").delimiter
    except csv.Error:
        sep = ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=sep)
    try:
        header = next(reader)
    except StopIteration:
        result.warn("CSV_EMPTY", "no header row")
        return
    batch: list[list[str | None]] = []
    first, n, ragged = 1, 0, 0

    def flush():
        nonlocal batch, first
        if batch:
            no = len(result.units) + 1
            text = project(batch, sep)
            ok = round_trips(text, batch, sep)
            unit = ContentUnit(unit_id=f"RECORDS-{no:05d}", unit_type="record_batch", index=no, method="CSV_NATIVE",
                               columns=header, records=batch, first_record=first, text=text,
                               quality={"text_projection": "csv_quoted", "text_round_trip": ok,
                                        "encoding": encoding["encoding"], "encoding_basis": encoding["basis"],
                                        "encoding_verified": encoding["verified"]})
            if not ok:
                unit.status = "REVIEW_REQUIRED"
                unit.review_reasons.append("record batch text does not parse back to the records; use the records")
            result.units.append(unit)
            first += len(batch)
            batch = []

    for row in reader:
        n += 1
        if len(row) != len(header):
            ragged += 1
        batch.append(row)
        if len(batch) >= batch_rows:
            flush()
    flush()
    if ragged:
        result.warn("CSV_RAGGED_ROWS", f"{ragged} records have a different number of fields than the header; "
                    "kept as written")
    result.metrics.update(seconds_native=round(time.perf_counter() - t, 3), records=n, columns=len(header),
                          encoding=encoding["encoding"], encoding_basis=encoding["basis"],
                          encoding_verified=encoding["verified"], separator=sep)
