"""Cluster-wide LLM admission (DPS V3 spec sections 6.2-6.4): the shared rate bucket, the 429/503 circuit breaker,
AIMD concurrency and the hedge guard.

The bucket lives in the unified store (`dps_rate_bucket`, service/repo.py), so every worker process on the store shares
one RPM/TPM window and one cooldown. Limits: DPS_AZURE_RPM / DPS_AZURE_TPM (the deployment's quota; unset = no window,
only the 429 cooldown applies). AIMD is per process: the cap halves on a 429/503 (floor 4) and grows by one after 10
clean answers in a row; compute_fair_workers shares it between the jobs running now.

A store that cannot be reached never stops extraction: admission then falls open and says so in the log.
"""

from __future__ import annotations

import logging
import os
import random
import threading

from dps.service.repo import Decision  # noqa: F401 - re-exported for callers

log = logging.getLogger("dps.ratelimit")

DEFAULT_PROVIDER = "azure:mini"  # Wave 1 runs one deployment; Wave 2 adds "azure:frontier"
CLUSTER_MAX_LLM_INFLIGHT = int(os.environ.get("DPS_CLUSTER_MAX_LLM_INFLIGHT") or 48)
AIMD_FLOOR = 4
AIMD_RECOVER_AFTER = 10  # clean 2xx answers in a row before the cap grows by one
SINGLE_RESERVE = 0.35  # share of the cap kept for interactive jobs while one runs (spec 6.1 item 4)
_NO_LIMIT_RPM, _NO_LIMIT_TPM = 1_000_000, 1_000_000_000

_lock = threading.Lock()
_aimd = {"cap": CLUSTER_MAX_LLM_INFLIGHT, "clean": 0}


class JobCancelledError(RuntimeError):
    """The job's lease was fenced (or the job was cancelled) while it waited for rate budget."""


_LEARNED = {"rpm": 0, "tpm": 0}  # the deployment's own limits, from its x-ratelimit-limit-* answer headers


def learn_limits(tpm: int | None, rpm: int | None) -> None:
    """Record the deployment's quota as the endpoint states it (gpt-6.1-sol, 11 Dec 2026: 250,000 tokens and 250
    requests a minute). Used when DPS_AZURE_TPM / DPS_AZURE_RPM are not set."""
    with _lock:
        if tpm:
            _LEARNED["tpm"] = int(tpm)
        if rpm:
            _LEARNED["rpm"] = int(rpm)


def _limits() -> tuple[int, int]:
    """(rpm, tpm): DPS_AZURE_RPM / DPS_AZURE_TPM, else what the endpoint said, else no window (only the 429 breaker).
    Set the variables: until the first answer arrives the endpoint has said nothing, and a job's first wave would
    burst past the quota."""
    rpm = int(os.environ.get("DPS_AZURE_RPM") or 0) or _LEARNED["rpm"] or _NO_LIMIT_RPM
    tpm = int(os.environ.get("DPS_AZURE_TPM") or 0) or _LEARNED["tpm"] or _NO_LIMIT_TPM
    return rpm, tpm


def _repo():
    from dps.service.repo import get_repo

    return get_repo()


def acquire_llm_budget(provider_key: str, est_tokens: int, cancel: threading.Event | None = None) -> None:
    """Block until `est_tokens` (prompt + max output estimate) fit the provider's RPM/TPM window and no cooldown is set.
    Raises JobCancelledError once `cancel` is set while waiting."""
    rpm, tpm = _limits()
    while True:
        if cancel is not None and cancel.is_set():
            raise JobCancelledError("Lease fenced while awaiting rate budget")
        try:
            decision = _repo().try_reserve_bucket(provider_key, max(1, int(est_tokens)), rpm, tpm)
        except Exception:  # noqa: BLE001 - the store is a guard, not a dependency of extraction
            log.warning("rate bucket unavailable; admitting the call", exc_info=True)
            return
        if decision.granted:
            return
        pause = min(decision.wait_seconds, 5.0) + random.uniform(0.05, 0.35)  # noqa: S311 - jitter, not security
        if cancel is not None:
            cancel.wait(pause)
        else:
            threading.Event().wait(pause)


def settle(provider_key: str, est_tokens: int, actual_tokens: int, remaining_tokens: int | None = None) -> None:
    """Refund (est - actual) after the answer arrives. `actual_tokens` = uncached prompt tokens + completion tokens.
    `remaining_tokens` is the x-ratelimit-remaining-tokens header when the endpoint sent one."""
    try:
        _repo().refund_bucket(provider_key, int(est_tokens) - int(actual_tokens), remaining_tokens)
    except Exception:  # noqa: BLE001
        log.warning("rate bucket refund failed", exc_info=True)


def on_throttle(provider_key: str, status: int, retry_after: float | None) -> float:
    """A 429 or 503 arrived: set the cluster cooldown, halve the AIMD cap, and return the seconds to wait before the
    retry (Retry-After, else min(60, 2**min(consecutive_429, 5)) + jitter)."""
    with _lock:
        _aimd["cap"] = max(AIMD_FLOOR, _aimd["cap"] // 2)
        _aimd["clean"] = 0
    try:
        n = _repo().throttle_bucket(provider_key, retry_after if retry_after is not None else 2.0)
    except Exception:  # noqa: BLE001
        log.warning("rate bucket cooldown not written", exc_info=True)
        n = 1
    if retry_after is not None:
        return float(retry_after)
    wait = min(60.0, 2 ** min(n, 5)) + random.uniform(0.2, 1.5)  # noqa: S311 - jitter, not security
    try:  # the cooldown every worker sees is the wait this worker takes
        _repo().throttle_bucket(provider_key, wait)
    except Exception as exc:  # noqa: BLE001
        log.debug("throttle_bucket fallback (%s)", type(exc).__name__)
    return wait


def on_success(provider_key: str) -> None:
    """A 2xx arrived: counts toward the additive AIMD recovery (cap + 1 after 10 clean answers)."""
    with _lock:
        _aimd["clean"] += 1
        if _aimd["clean"] >= AIMD_RECOVER_AFTER:
            _aimd["clean"] = 0
            _aimd["cap"] = min(CLUSTER_MAX_LLM_INFLIGHT, _aimd["cap"] + 1)
    try:
        _repo().bucket_ok(provider_key)
    except Exception as exc:  # noqa: BLE001
        log.debug("bucket_ok fallback (%s)", type(exc).__name__)


def hedge_allowed(provider_key: str, est_tokens: int) -> bool:
    """A hedge (duplicate request at HEDGE_AFTER_S) is sent only when no cooldown is set, consecutive_429 == 0 and
    tokens_remaining >= 2 * est_tokens."""
    try:
        b = _repo().bucket(provider_key)
    except Exception:  # noqa: BLE001 - no evidence of pressure: hedge as before
        return True
    if b is None:
        return True
    from dps.service.repo import utcnow

    if b["cooldown_until"] and b["cooldown_until"] > utcnow():
        return False
    return b["consecutive_429"] == 0 and b["tokens_remaining"] >= 2 * est_tokens


def aimd_cap() -> int:
    """The current in-flight ceiling of this process (<= CLUSTER_MAX_LLM_INFLIGHT)."""
    with _lock:
        return _aimd["cap"]


_LANE = threading.local()


def set_job_lane(lane: str | None) -> None:
    """Bind the lane (SINGLE or BULK) of the job this thread runs; fair_workers reads it."""
    _LANE.lane = lane


def fair_workers(pack_count: int) -> int:
    """compute_fair_workers for the job this thread runs, from the jobs active in the store now. A BULK job never takes
    the share kept for interactive jobs while one is running."""
    lane = getattr(_LANE, "lane", None) or "SINGLE"
    try:
        active = _repo().active_counts()
    except Exception:  # noqa: BLE001
        active = {"SINGLE": 1 if lane == "SINGLE" else 0, "BULK": 1 if lane == "BULK" else 0}
    single, bulk = max(active.get("SINGLE", 0), lane == "SINGLE"), max(active.get("BULK", 0), lane == "BULK")
    cap = aimd_cap()
    if single + bulk <= 1:  # owner decision 11 Dec 2026: a job alone uses the whole cap (the spec 24 halved speed)
        return max(1, min(pack_count, cap))
    n = compute_fair_workers(single, bulk, lane, pack_count, cap)
    if lane == "BULK" and single:
        n = min(n, max(1, int(cap * (1 - SINGLE_RESERVE)) // max(1, bulk)))
    return n


def compute_fair_workers(
    active_single: int,
    active_bulk: int,
    lane: str,
    pack_count: int,
    aimd_cap: int = CLUSTER_MAX_LLM_INFLIGHT,
    min_per_job: int = 4,
    max_per_job: int = int(os.environ.get("DPS_MAX_WORKERS_PER_JOB", "48")),
) -> int:
    """Per-job LLM concurrency (spec 6.2): SINGLE jobs weigh 3, BULK jobs 1."""
    total_weight = (active_single * 3) + (active_bulk * 1)
    job_weight = 3 if lane == "SINGLE" else 1
    fair_share = max(min_per_job, int((aimd_cap * job_weight) / max(1, total_weight)))
    return max(1, min(pack_count, max_per_job, fair_share))
