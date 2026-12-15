"""Partitioned UDR storage: publish a parsed document once, read any unit back without loading the whole document.

Layout of one parse run (logical names; the manifest is the single entry point):
  <derived_root>/<tenant>/<document_version_id>/parse-runs/<parse_run_id>/
    manifest.json
    content/partition-000001.jsonl.zst      content units, independently compressed partitions
    tables/partition-000001.jsonl.zst       canonical tables
    indexes/unit-index.json                 unit_id -> partition + record position (+ PDF page number)
    indexes/table-index.json                table_id -> partition + record position
    quality-report.json                     coverage ledger, per-unit status and warnings
    provenance.json                         engine and model versions, settings, timings

Publication is all-or-nothing: everything is written into a staging folder next to the final one, every file is
re-read and checked against its SHA-256, the manifest is written last, and only then is the staging folder renamed
to its final name (a same-filesystem rename). A committed parse run is never overwritten.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import uuid
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from pathlib import Path

import zstandard

from ctsdps.udr.schemas import ContentUnit, Manifest, PartitionRef, Table

SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class StoreError(Exception):
    pass


def safe_id(value: str, what: str) -> str:
    """Ids become folder names: letters, digits, '.', '_' and '-' only, so no id can climb out of the store."""
    if not SAFE_ID.match(value) or ".." in value:
        raise StoreError(f"unsafe {what}: {value!r}")
    return value


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_durable(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _partitions(records: Iterable[tuple[str, bytes]], max_units: int, target_bytes: int) -> Iterator[list]:
    """Groups serialized records by count and size. A record is never split; an oversized one gets its own group."""
    group, size = [], 0
    for rid, data in records:
        if group and (len(group) >= max_units or size + len(data) > target_bytes):
            yield group
            group, size = [], 0
        group.append((rid, data))
        size += len(data)
    if group:
        yield group


def _write_partitions(folder: Path, kind: str, records: Iterable[tuple[str, bytes]], max_units: int,
                      target_bytes: int, level: int) -> tuple[list[PartitionRef], dict[str, dict]]:
    refs, index = [], {}
    cctx = zstandard.ZstdCompressor(level=level)
    for n, group in enumerate(_partitions(records, max_units, target_bytes), 1):
        pid = f"{kind.upper()}-PART-{n:06d}"
        key = f"{kind}/partition-{n:06d}.jsonl.zst"
        raw = b"".join(data + b"\n" for _, data in group)
        path = folder / key
        _write_durable(path, cctx.compress(raw))
        refs.append(PartitionRef(partition_id=pid, storage_key=key, record_count=len(group),
                                 uncompressed_bytes=len(raw), sha256=_sha256(path),
                                 first_id=group[0][0], last_id=group[-1][0]))
        for pos, (rid, _) in enumerate(group):
            index[rid] = {"partition_id": pid, "storage_key": key, "record_index": pos}
    return refs, index


RENAME_ATTEMPTS = 12  # ~6 s in all: on Windows a sync client, indexer or antivirus can hold a just-written file


def _replace_with_retry(src: Path, dst: Path) -> None:
    """Atomic directory rename. Windows refuses it (WinError 5/32) while any file inside is open by another
    process for a moment; seen twice in 35 e2e files under OneDrive. Retries with backoff, then raises."""
    delay = 0.05
    for attempt in range(RENAME_ATTEMPTS):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if os.name != "nt" or attempt == RENAME_ATTEMPTS - 1:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 1.0)


def publish(*, root: Path, tenant: str, document_version_id: str, parse_run_id: str, units: list[ContentUnit],
            tables: list[Table], build_manifest, quality_report: dict, provenance: dict, max_units: int,
            target_bytes: int, zstd_level: int) -> Path:
    """Writes one parse run and returns its folder. build_manifest(content_refs, table_refs, indexes) -> Manifest."""
    base = Path(root) / safe_id(tenant, "tenant") / safe_id(document_version_id, "document_version_id") / "parse-runs"
    final = base / safe_id(parse_run_id, "parse_run_id")
    if final.exists():
        raise StoreError(f"parse run already committed: {final}")
    staging = base / f".staging-{parse_run_id}-{uuid.uuid4().hex[:8]}"
    staging.mkdir(parents=True)
    try:
        c_refs, c_index = _write_partitions(
            staging, "content", ((u.unit_id, u.model_dump_json().encode("utf-8")) for u in units),
            max_units, target_bytes, zstd_level)
        t_refs, t_index = _write_partitions(
            staging, "tables", ((t.table_id, t.model_dump_json().encode("utf-8")) for t in tables),
            max_units, target_bytes, zstd_level)
        for u in units:
            if u.unit_type == "page":
                c_index[u.unit_id]["page"] = u.index
        indexes = {"units": "indexes/unit-index.json", "tables": "indexes/table-index.json"}
        _write_durable(staging / indexes["units"], json.dumps(c_index, indent=0).encode("utf-8"))
        _write_durable(staging / indexes["tables"], json.dumps(t_index, indent=0).encode("utf-8"))
        _write_durable(staging / "quality-report.json",
                       json.dumps(quality_report, indent=1, ensure_ascii=False).encode("utf-8"))
        _write_durable(staging / "provenance.json",
                       json.dumps(provenance, indent=1, ensure_ascii=False, default=str).encode("utf-8"))
        manifest: Manifest = build_manifest(c_refs, t_refs, indexes)
        # every partition is re-read before the manifest that points to it is written
        for ref in c_refs + t_refs:
            if _sha256(staging / ref.storage_key) != ref.sha256:
                raise StoreError(f"partition changed while writing: {ref.storage_key}")
        _write_durable(staging / "manifest.json", manifest.model_dump_json(indent=1).encode("utf-8"))
        _replace_with_retry(staging, final)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return final


class ParseRunReader:
    """Reads a committed parse run: the manifest, any unit or table by id, or every unit in order.
    Partitions are checked against the manifest's SHA-256 when first read and kept in a small cache."""

    def __init__(self, folder: Path, cache_partitions: int = 4) -> None:
        self.folder = Path(folder)
        self.manifest = Manifest.model_validate_json((self.folder / "manifest.json").read_bytes())
        self._unit_index = json.loads((self.folder / self.manifest.indexes["units"]).read_bytes())
        self._table_index = json.loads((self.folder / self.manifest.indexes["tables"]).read_bytes())
        self._sha = {r.storage_key: r.sha256 for r in self.manifest.content_partitions + self.manifest.table_partitions}
        self._cache: OrderedDict[str, list[bytes]] = OrderedDict()
        self._max = cache_partitions

    def _partition(self, key: str) -> list[bytes]:
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        path = self.folder / key
        if _sha256(path) != self._sha[key]:
            raise StoreError(f"partition does not match its manifest checksum: {key}")
        with open(path, "rb") as f:
            raw = zstandard.ZstdDecompressor().stream_reader(f).read()
        # one JSON record per line; JSON escapes every newline inside a string, so "\n" only ends records
        lines = raw.split(b"\n")[:-1]
        self._cache[key] = lines
        if len(self._cache) > self._max:
            self._cache.popitem(last=False)
        return lines

    def get_unit(self, unit_id: str) -> ContentUnit:
        ref = self._unit_index[unit_id]
        return ContentUnit.model_validate_json(self._partition(ref["storage_key"])[ref["record_index"]])

    def get_page(self, page: int) -> ContentUnit:
        return self.get_unit(f"PAGE-{page:05d}")

    def get_table(self, table_id: str) -> Table:
        ref = self._table_index[table_id]
        return Table.model_validate_json(self._partition(ref["storage_key"])[ref["record_index"]])

    def iter_units(self) -> Iterator[ContentUnit]:
        for ref in self.manifest.content_partitions:
            for line in self._partition(ref.storage_key):
                yield ContentUnit.model_validate_json(line)

    def iter_tables(self) -> Iterator[Table]:
        for ref in self.manifest.table_partitions:
            for line in self._partition(ref.storage_key):
                yield Table.model_validate_json(line)
