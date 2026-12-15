"""Warm Parser Version One daemons (spec 7.1, Mode A: DPS_PARSER_ENGINE=frozen_ctsdps).

The cold path (reconcile._run_parser) starts a fresh `python -I` process per document, so every document pays the
parser's import and worker-pool boot again (the OCR pool alone is ~15-25 s on a scanned document). Here the same
isolated `python -I` child keeps one `ctsdps.parsing.router.Parser` open across documents and serves JSON-line
requests on stdin/stdout. It calls `Parser.parse(path, "dps", dv_id)` exactly as `ctsdps parse` does, with the
same models folder and output root, so the parse run folder it writes is the one the cold CLI writes and
`reconcile.load_parse` reads it unchanged. `src/ctsdps` is not edited: the child only imports it.

Isolation, as in the cold path: a crash, hang or leak stays in the child. A timeout or a cancel kills only that
daemon (and the OCR / analysis worker processes it started) and a replacement is warmed; sibling daemons keep
serving. A daemon retires itself after DPS_PARSER_MAX_TASKS documents (memory hygiene) and its replacement starts
while it parses its last one.

Protocol (one JSON object per line):
  supervisor -> child  {"req_id", "doc_path", "out_dir", "dv_id", "timeout_s"}
  child -> supervisor  {"ready": true, "pid"} once, then per request
                       {"req_id", "ok": true, "out_dir"} | {"req_id", "ok": false, "error_code": "DPS_PARSE_...",
                       "error"}
"""

from __future__ import annotations

import atexit
import collections
import itertools
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

from dps.rules import reconcile

# The child program. Before ctsdps is imported, the JSON channel is moved to a private, non-inheritable copy of
# stdout and fd 1 is pointed at stderr: anything ctsdps or its worker processes print goes to stderr and can never
# corrupt a reply. Only the pinned parser home is put on sys.path (-I already drops PYTHONPATH, user site and cwd).
_BOOTSTRAP = r"""
import gc, json, os, sys
from pathlib import Path
home, max_tasks = sys.argv[1], int(sys.argv[2])
chan = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
os.dup2(2, 1)
sys.stdout = sys.stderr
sys.path.insert(0, home)
from ctsdps.parsing.router import Parser

def reply(obj):
    chan.write(json.dumps(obj) + "\n")
    chan.flush()

with Parser() as parser:
    reply({"ready": True, "pid": os.getpid()})
    done = 0
    while done < max_tasks:
        line = sys.stdin.readline()
        if not line:
            break  # supervisor closed stdin: shut down cleanly
        req = json.loads(line)
        try:
            # the cold CLI takes the output root from CTSDPS_DERIVED_ROOT when Settings() is read; here the root
            # changes per request, and publish() reads it from settings at call time
            parser.settings.derived_root = Path(req["out_dir"])
            folder = parser.parse(Path(req["doc_path"]), "dps", req["dv_id"])
            reply({"req_id": req["req_id"], "ok": True, "out_dir": str(folder)})
        except Exception as ex:
            reply({"req_id": req["req_id"], "ok": False, "error_code": "DPS_PARSE_FAILED",
                   "error": f"{type(ex).__name__}: {ex}"[-300:]})
        finally:
            gc.collect()
        done += 1
"""

# per-daemon thread and model-cache caps (spec 7.1 / 12.2); an operator's own value wins
CHILD_CAPS = {
    "OMP_NUM_THREADS": "4",
    "MKL_NUM_THREADS": "4",
    "OV_CPU_THREADS_NUM": "4",
    "OV_RUNTIME_CACHE_CAPACITY": "20",
}
READY_DEADLINE_S = 180  # imports plus Parser(); a child not ready by then is stuck
RETIRE_GRACE_S = 60  # a retiring daemon closes its worker pools; past this it is killed


def _env_bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None or not v.strip() else v.strip().lower() in ("1", "true", "yes", "on")


def default_procs() -> int:
    """DPS_PARSER_PROCS, else 1 daemon on every host (owner decision D12, 11 Dec 2026: one daemon's process tree
    peaks at ~4.5 GB with Parser V1's OCR workers, so a second is opt-in until Wave 2's lighter v3_hybrid parser)."""
    v = os.environ.get("DPS_PARSER_PROCS")
    if v and v.strip():
        return max(1, int(v))
    return 1


def default_timeout(pdf: str) -> int:
    """min(1800, max(120, 10 s per page)); 1800 (the cold path's limit) when the page count is unknown."""
    try:
        import pypdfium2 as pdfium

        from dps.parsing.pdf_lock import PDFIUM_LOCK

        with PDFIUM_LOCK:
            d = pdfium.PdfDocument(pdf)
            try:
                pages = len(d)
            finally:
                d.close()
    except Exception:  # noqa: BLE001 - not a PDF or unreadable: the parse reports the real problem
        return 1800
    return min(1800, max(120, 10 * pages))


def kill_tree(pid: int) -> None:
    """Kill a daemon and the worker processes it started (OCR / analysis pools), so none is left orphaned.
    Windows: TerminateProcess. Never touches any other daemon."""
    import psutil

    try:
        root = psutil.Process(pid)
        procs = [*root.children(recursive=True), root]
    except psutil.NoSuchProcess:
        return
    for p in procs:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(procs, timeout=10)


class _Daemon:
    """One warm child. Used by one request at a time (the pool hands it out)."""

    def __init__(self, home: Path, models: Path, max_tasks: int) -> None:
        home, models = Path(home).resolve(), Path(models).resolve()
        env = dict(os.environ, CTSDPS_MODELS_DIR=str(models), PYTHONIOENCODING="utf-8")
        for k, v in CHILD_CAPS.items():
            env.setdefault(k, v)
        self.max_tasks, self.tasks, self.replaced = max_tasks, 0, False
        self.stderr_tail: collections.deque[str] = collections.deque(maxlen=40)
        self.lines: queue.Queue[str | None] = queue.Queue()
        # cwd = the parser home (no .env there), like the cold run's cwd: Settings() reads a .env from the cwd
        self.proc = subprocess.Popen(
            [sys.executable, "-I", "-c", _BOOTSTRAP, str(home), str(max_tasks)],
            env=env,
            cwd=str(home),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self.pid = self.proc.pid
        # both pipes are drained by threads: a full stderr pipe would block the child, and stdout is read with a
        # deadline (timeout / cancel) that a blocking readline cannot give
        threading.Thread(target=self._pump_out, daemon=True, name=f"parser-out-{self.pid}").start()
        threading.Thread(target=self._pump_err, daemon=True, name=f"parser-err-{self.pid}").start()

    def _pump_out(self) -> None:
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)  # EOF: the child exited

    def _pump_err(self) -> None:
        for line in self.proc.stderr:
            self.stderr_tail.append(line.rstrip())

    def read(self, deadline: float, cancel: threading.Event | None) -> dict | str:
        """The next reply, or "TIMEOUT" / "CANCELLED" / "EOF"."""
        import time

        while True:
            if cancel is not None and cancel.is_set():
                return "CANCELLED"
            left = deadline - time.monotonic()
            if left <= 0:
                return "TIMEOUT"
            try:
                line = self.lines.get(timeout=min(0.25, left))
            except queue.Empty:
                continue
            if line is None:
                return "EOF"
            try:
                return json.loads(line)
            except ValueError:
                self.stderr_tail.append(f"[unreadable reply] {line.rstrip()[:200]}")

    def wait_ready(self) -> None:
        import time

        msg = self.read(time.monotonic() + READY_DEADLINE_S, None)
        if not (isinstance(msg, dict) and msg.get("ready")):
            self.kill()
            raise RuntimeError(
                f"parser daemon did not start ({msg if isinstance(msg, str) else 'bad hello'}): "
                + " | ".join(list(self.stderr_tail)[-5:])[-300:]
            )

    def send(self, req: dict) -> None:
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()

    def alive(self) -> bool:
        return self.proc.poll() is None

    def kill(self) -> None:
        kill_tree(self.pid)
        self.proc.wait(timeout=10)

    def close(self, grace: float = RETIRE_GRACE_S) -> None:
        """Clean stop: closing stdin ends the child's loop and Parser.close() stops its pools."""
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            self.kill()


def _tree_rss_mb(pid: int | None) -> float:
    """Process-tree RSS in MiB for a daemon pid; 0.0 when psutil is unavailable or process exited."""
    if not pid:
        return 0.0
    try:
        import psutil

        proc = psutil.Process(pid)
        total = proc.memory_info().rss
        for ch in proc.children(recursive=True):
            try:
                total += ch.memory_info().rss
            except psutil.Error:
                pass
        return total / (1024 * 1024)
    except Exception:  # noqa: BLE001
        return 0.0


class ParserPool:
    """DPS_PARSER_PROCS warm daemons behind one blocking `parse` call (threads, owner decision D1).

    Each slot of the pool is always held by exactly one of: an idle daemon, a busy request, or a spawn in progress.
    An empty slot (spawn failed) is a None in the idle queue and is spawned again by the next request."""

    def __init__(
        self,
        procs: int | None = None,
        max_tasks: int | None = None,
        home: Path | None = None,
        models: Path | None = None,
        max_rss_mb: int | None = None,
    ) -> None:
        self.home = Path(home or reconcile.parser_home())
        self.models = Path(models or reconcile.parser_models())
        self.procs = procs or default_procs()
        self.max_tasks = max_tasks or int(os.environ.get("DPS_PARSER_MAX_TASKS") or 25)
        self.max_rss_mb = max_rss_mb if max_rss_mb is not None else int(os.environ.get("DPS_PARSER_MAX_RSS_MB") or 3072)
        self._idle: queue.Queue[_Daemon | None] = queue.Queue()
        self._live: set[_Daemon] = set()
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._closed = False
        # identity before first use: a parser that is not the frozen one is never started, and every request
        # gets the same refusal the cold path gives
        self.identity_error = ""
        if _env_bool("DPS_ENFORCE_FROZEN_PARSER", True):
            got = reconcile.code_sha256_of(self.home)
            if got != reconcile.EXPECTED_PARSER["code_sha256"]:
                self.identity_error = f"PARSER_IDENTITY_MISMATCH:installed code_sha256={got}"
        if not self.identity_error:
            for _ in range(self.procs):
                self._spawn_async()

    # -- spawning ------------------------------------------------------------------------------------------------
    def _spawn(self) -> _Daemon:
        d = _Daemon(self.home, self.models, self.max_tasks)
        with self._lock:
            self._live.add(d)
        try:
            d.wait_ready()
        except Exception:
            with self._lock:
                self._live.discard(d)
            raise
        return d

    def _spawn_async(self) -> None:
        """Warm a daemon for one slot in the background; the slot goes back as None if it cannot start."""

        def run():
            try:
                d = self._spawn()
            except Exception:  # noqa: BLE001 - the next request retries the spawn and reports the error
                d = None
            if self._closed and d is not None:
                self._retire(d)
                return
            self._idle.put(d)

        threading.Thread(target=run, daemon=True, name="parser-spawn").start()

    def _retire(self, d: _Daemon, kill: bool = False) -> None:
        try:
            d.kill() if kill else d.close()
        finally:
            with self._lock:
                self._live.discard(d)

    # -- public --------------------------------------------------------------------------------------------------
    def pids(self) -> list[int]:
        with self._lock:
            return [d.pid for d in self._live if d.alive()]

    def parse(
        self,
        pdf: str,
        document_version_id: str,
        out_root: Path,
        timeout_s: int | None = None,
        cancel: threading.Event | None = None,
    ) -> tuple[Path | None, str]:
        """Same contract as reconcile.run_parser: (parse run folder, "") or (None, error)."""
        import time

        if self.identity_error:
            return None, self.identity_error
        if self._closed:
            return None, "PARSE_FAILED:parser pool is shut down"
        timeout_s = timeout_s or default_timeout(pdf)
        out_root = Path(out_root)
        out_root.mkdir(parents=True, exist_ok=True)

        # take a slot; a cancel while waiting for a free daemon ends the request without touching any daemon
        while True:
            if cancel is not None and cancel.is_set():
                return None, "PARSER_CANCELLED"
            try:
                d = self._idle.get(timeout=0.25)
                break
            except queue.Empty:
                continue
        if d is None or not d.alive():
            if d is not None:
                self._retire(d, kill=True)
            try:
                d = self._spawn()
            except Exception as e:  # noqa: BLE001 - the slot stays empty; the next request tries again
                self._idle.put(None)
                return None, f"PARSE_FAILED:{e}"[:400]

        req_id = f"{os.getpid()}-{next(self._ids)}"
        d.tasks += 1
        if d.tasks >= d.max_tasks and not d.replaced:
            # this is the daemon's last document: it exits after replying, so its successor warms up meanwhile
            d.replaced = True
            self._spawn_async()
        try:
            d.send(
                {
                    "req_id": req_id,
                    "doc_path": str(Path(pdf).resolve()),
                    "out_dir": str(out_root.resolve()),
                    "dv_id": document_version_id,
                    "timeout_s": timeout_s,
                }
            )
            msg = d.read(time.monotonic() + timeout_s, cancel)
        except OSError:  # the child died before it read the request
            msg = "EOF"

        if isinstance(msg, dict) and msg.get("req_id") == req_id:
            self._release(d)
            if msg.get("ok"):
                return Path(msg["out_dir"]), ""
            return None, f"PARSE_FAILED:{msg.get('error_code')}:{msg.get('error', '')}"[:400]
        # timeout, cancel, crash or a broken channel: this daemon is not trusted again
        self._retire(d, kill=True)
        if not d.replaced:
            self._spawn_async()
        if msg == "TIMEOUT":
            return None, f"PARSER_TIMEOUT:{timeout_s}s"
        if msg == "CANCELLED":
            return None, "PARSER_CANCELLED"
        tail = " | ".join(list(d.stderr_tail)[-5:])
        return None, f"PARSE_FAILED:daemon exited rc={d.proc.returncode}:{tail}"[:400]

    def _release(self, d: _Daemon) -> None:
        if not d.replaced and not self._closed and self.max_rss_mb > 0 and _tree_rss_mb(d.pid) > self.max_rss_mb:
            # Retire bloated OCR worker trees after scanned documents so 16 GB Windows laptops never hold ~4.5 GB
            d.replaced = True
            self._spawn_async()
        if d.replaced or self._closed:
            # retiring after its last task (its slot already went to the successor): reap it off the request path
            threading.Thread(target=self._retire, args=(d,), daemon=True, name="parser-retire").start()
        else:
            self._idle.put(d)

    def shutdown(self) -> None:
        """Stop every daemon (idle ones cleanly, busy ones killed): no process outlives the pool."""
        self._closed = True
        while True:
            try:
                d = self._idle.get_nowait()
            except queue.Empty:
                break
            if d is not None:
                self._retire(d)
        with self._lock:
            left = list(self._live)
        for d in left:
            self._retire(d, kill=True)


_POOL: ParserPool | None = None
_POOL_LOCK = threading.Lock()


def get_pool() -> ParserPool:
    """The process-wide pool, for the configured parser home and models folder (a changed configuration gets a
    new pool; the old one is stopped)."""
    global _POOL
    home, models = reconcile.parser_home(), reconcile.parser_models()
    with _POOL_LOCK:
        if _POOL is not None and (_POOL.home != Path(home) or _POOL.models != Path(models) or _POOL._closed):
            _POOL.shutdown()
            _POOL = None
        if _POOL is None:
            _POOL = ParserPool(home=home, models=models)
        return _POOL


def shutdown() -> None:
    global _POOL
    with _POOL_LOCK:
        if _POOL is not None:
            _POOL.shutdown()
            _POOL = None


atexit.register(shutdown)
