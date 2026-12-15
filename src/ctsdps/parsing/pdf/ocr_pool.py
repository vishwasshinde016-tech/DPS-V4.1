"""A warm pool of flow D worker processes, shared by every document a process parses (models load once per worker).

Each page is its own task: a page flow D cannot read fails alone, the rest of the document goes on.
"""

from __future__ import annotations

import itertools
import multiprocessing
import queue
import time
from collections.abc import Callable
from concurrent.futures import Future, ProcessPoolExecutor
from pathlib import Path

from ctsdps.parsing.pdf import flowd

WARM_DEADLINE_S = 180  # model load is ~0.1 s per model on OpenVINO; a worker that has not started by then is stuck


class OcrUnavailable(Exception):
    pass


_events = None  # in a worker: the queue on which it reports each task's start (key, wall-clock time)


def _init(threads: int, models_dir: str, runtime: str, events) -> None:
    global _events  # noqa: PLW0603 - per-process worker state
    _events = events
    flowd.init_worker(threads, models_dir, runtime)


def _run(key: int, fn: Callable, job):
    """A task as the worker starts it: its start is reported first, so the parent times execution, not queueing
    (a future reads as running while it is still on the executor's call queue)."""
    if _events is not None:
        _events.put((key, time.time()))
    return fn(job)


class OcrPool:
    def __init__(self, workers: int, threads: int, models_dir: Path, runtime: str = "openvino",
                 pages_per_worker: int | None = None) -> None:
        """pages_per_worker: a worker process is replaced after this many pages (None: never). Bounds memory
        that grows with every new image shape; a new worker loads the models again (OpenVINO: ~0.1 s each)."""
        self.workers, self.threads, self.models_dir, self.runtime = workers, threads, Path(models_dir), runtime
        self.pages_per_worker = pages_per_worker
        self._pool: ProcessPoolExecutor | None = None
        self._events = None
        self._keys = itertools.count(1)
        self._started: dict[int, float] = {}
        self.ocr_task: Callable = flowd.ocr_page  # the page task; replaceable in tests (must be importable)

    def _ensure(self) -> ProcessPoolExecutor:
        if self._pool is not None and getattr(self._pool, "_broken", False):
            # a worker died (e.g. out of memory): that document's pending pages already failed one by one;
            # start a fresh pool so the next pages and documents are read
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None
        if self._pool is None:
            missing = flowd.check_models(self.models_dir)
            if missing:
                raise OcrUnavailable(f"flow D models missing in {self.models_dir}: {', '.join(missing)} "
                                     "(run scripts/setup-models.ps1)")
            ctx = multiprocessing.get_context("spawn")
            self._events = ctx.Queue()
            self._pool = ProcessPoolExecutor(self.workers, mp_context=ctx, initializer=_init,
                                             initargs=(self.threads, str(self.models_dir), self.runtime, self._events),
                                             max_tasks_per_child=self.pages_per_worker)
            try:
                list(self._pool.map(flowd.warm, range(self.workers), timeout=WARM_DEADLINE_S))
            except TimeoutError:
                self.restart()
                raise OcrUnavailable(f"OCR workers did not start within {WARM_DEADLINE_S} s") from None
        return self._pool

    def submit(self, pdf_path: Path, page_index: int, mode: str = "full", prior=None) -> Future:
        """prior: a verify result's "first_pass", so a rejected layer's full read skips the first pass."""
        job = (str(pdf_path), page_index, mode) if prior is None else (str(pdf_path), page_index, mode, prior)
        return self._submit(self.ocr_task, job)

    def submit_table_check(self, pdf_path: Path, page_index: int, requests: dict) -> Future:
        """Image checks of one page's OCR tables: spanning text cells and empty value cells (flowd.table_check)."""
        return self._submit(flowd.table_check, (str(pdf_path), page_index, requests))

    def _submit(self, fn: Callable, job) -> Future:
        pool = self._ensure()
        key = next(self._keys)
        fut = pool.submit(_run, key, fn, job)
        fut.dps_key = key  # type: ignore[attr-defined]
        return fut

    def started_at(self, fut: Future) -> float | None:
        """When this process learnt that a worker began the task (time.monotonic(); None: no report yet). Reports are
        read here, so the time is at most one polling slice late and is on this process's monotonic clock."""
        self._drain()
        return self._started.get(getattr(fut, "dps_key", -1))

    def last_start(self) -> float | None:
        """Monotonic time of the latest start report from any worker (None: none since the pool started)."""
        self._drain()
        return max(self._started.values(), default=None)

    def _drain(self) -> None:
        while self._events is not None:
            try:
                key, _ = self._events.get_nowait()
            except queue.Empty:
                break
            except (OSError, ValueError, EOFError):
                break  # a broken queue reads as "no report"; the no-progress bound in the caller still applies
            self._started.setdefault(key, time.monotonic())

    def restart(self) -> None:
        """Stops every worker now (a page that never returns holds its worker forever) and starts a fresh pool on
        the next submit. Futures not yet done fail with BrokenProcessPool; the caller resubmits those pages, and
        results already returned are kept by the caller."""
        if self._pool is None:
            return
        for proc in list(getattr(self._pool, "_processes", {}).values()):
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001,S110 - already gone
                pass
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._pool = None
        self._events = None  # a new pool gets a new queue; start times of the old tasks are no longer needed
        self._started.clear()

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown()
            self._pool = None
