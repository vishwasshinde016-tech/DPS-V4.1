"""Tracing for DPS V2: every job, stage, pack and model call as OpenTelemetry spans, viewed in Arize Phoenix.

Off unless DPS_TRACE_ENDPOINT is set (e.g. http://localhost:6006/v1/traces for a local Phoenix). When off, every
function here is a no-op and nothing is imported, so a normal run and the CTS bridge behave exactly as without it.

Settings (environment):
  DPS_TRACE_ENDPOINT   OTLP/HTTP traces endpoint; unset = tracing off
  DPS_TRACE_PROJECT    Phoenix project name (default "dps-v2")
  DPS_TRACE_CONTENT    "1" (default) records prompt and answer text; "0" records sizes and token counts only

Spans follow the OpenInference conventions Phoenix reads (openinference.span.kind, llm.token_count.*,
llm.input_messages.*, input.value / output.value), so Phoenix shows token counts, cost, prompts and answers per call.
Threads started inside a span keep it as their parent (opentelemetry-instrumentation-threading), so the 48 parallel
pack calls appear under the job that sent them. The API key and request headers are never recorded; images sent to
the vision model are recorded as their size only.
"""

from __future__ import annotations

import atexit
import functools
import json
import logging
import os
import threading
from contextlib import contextmanager

log = logging.getLogger("dps.tracing")

MAX_TEXT = 200_000  # characters kept per recorded text (a 48-pack prompt is ~30k); longer text is cut and marked
_lock = threading.Lock()
_state: dict = {"ready": False, "tracer": None, "provider": None}


def endpoint() -> str | None:
    return (os.environ.get("DPS_TRACE_ENDPOINT") or "").strip() or None


def content_on() -> bool:
    return os.environ.get("DPS_TRACE_CONTENT", "1") != "0"


def setup():
    """The tracer, created on first use; None when tracing is off or its packages are missing (logged once)."""
    if _state["ready"]:
        return _state["tracer"]
    with _lock:
        if _state["ready"]:
            return _state["tracer"]
        _state["ready"] = True
        url = endpoint()
        if not url:
            return None
        try:
            from opentelemetry import trace
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            from opentelemetry.instrumentation.threading import ThreadingInstrumentor
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor
        except ImportError as e:
            log.warning("DPS_TRACE_ENDPOINT is set but tracing packages are missing (%s): tracing off", e)
            return None
        project = os.environ.get("DPS_TRACE_PROJECT") or "dps-v2"
        resource = Resource.create({"service.name": "dps-v2", "openinference.project.name": project})
        provider = TracerProvider(resource=resource)
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=url), max_queue_size=8192))
        trace.set_tracer_provider(provider)
        ThreadingInstrumentor().instrument()  # a thread or pool task keeps the span that started it as parent
        atexit.register(provider.shutdown)  # sends what is still queued when the process ends
        _state["provider"], _state["tracer"] = provider, trace.get_tracer("dps")
        log.info("tracing to %s (project %s, content %s)", url, project, "on" if content_on() else "off")
        return _state["tracer"]


def enabled() -> bool:
    return setup() is not None


def flush(timeout_ms: int = 30_000) -> None:
    """Send every finished span now (end of a job), so Phoenix shows it without waiting for the batch timer."""
    if _state["provider"] is not None:
        _state["provider"].force_flush(timeout_ms)


# ---------- values ----------


def _clip(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + f"\n... [cut: {len(text) - MAX_TEXT} more characters]"


def _value(v):
    """An attribute value OpenTelemetry accepts: str, bool, int, float or a list of one of them; else JSON text."""
    if v is None or isinstance(v, (str, bool, int, float)):
        return _clip(v) if isinstance(v, str) else v
    if isinstance(v, (list, tuple)) and v and all(isinstance(x, (str, int, float)) for x in v):
        if all(isinstance(x, str) for x in v):
            return [str(x) for x in v]
        if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v):
            return [float(x) for x in v] if any(isinstance(x, float) for x in v) else list(v)
    return _clip(json.dumps(v, default=str, ensure_ascii=False))


class _NoSpan:
    """Stands in for a span when tracing is off: every call does nothing."""

    def __getattr__(self, name):
        return lambda *a, **k: None

    def __bool__(self):
        return False


NO_SPAN = _NoSpan()


def set_attrs(span, attrs: dict | None = None, **more) -> None:
    if not span:
        return
    for k, v in {**(attrs or {}), **more}.items():
        if v is not None:
            span.set_attribute(k, _value(v))


def set_io(span, input=None, output=None) -> None:  # noqa: A002 - OpenInference names
    """input.value / output.value: the panes Phoenix shows first for a span."""
    if not span:
        return
    for key, v in (("input", input), ("output", output)):
        if v is None:
            continue
        text = v if isinstance(v, str) else json.dumps(v, default=str, ensure_ascii=False, indent=1)
        span.set_attribute(f"{key}.value", _clip(text))
        span.set_attribute(f"{key}.mime_type", "text/plain" if isinstance(v, str) else "application/json")


def event(span, name: str, **attrs) -> None:
    if span:
        span.add_event(name, {k: _value(v) for k, v in attrs.items() if v is not None})


# ---------- spans ----------


@contextmanager
def span(name: str, kind: str = "CHAIN", attrs: dict | None = None, input=None):  # noqa: A002
    """A span named `name` (OpenInference kind CHAIN, TOOL, LLM, AGENT ...), the current span's child. An exception
    leaving the block marks the span as an error and is raised again unchanged."""
    tracer = setup()
    if tracer is None:
        yield NO_SPAN
        return
    from opentelemetry.trace import Status, StatusCode

    with tracer.start_as_current_span(name, record_exception=False, set_status_on_exception=False) as s:
        s.set_attribute("openinference.span.kind", kind)
        set_attrs(s, attrs)
        set_io(s, input=input)
        try:
            yield s
        except BaseException as e:
            s.record_exception(e)
            s.set_status(Status(StatusCode.ERROR, f"{type(e).__name__}: {e}"[:500]))
            raise


def traced(name: str | None = None, kind: str = "CHAIN"):
    """Decorator: the function runs inside a span (named after it unless `name` is given)."""

    def wrap(fn):
        label = name or fn.__qualname__

        @functools.wraps(fn)
        def run(*args, **kwargs):
            if endpoint() is None:
                return fn(*args, **kwargs)
            with span(label, kind):
                return fn(*args, **kwargs)

        return run

    return wrap


class Stages:
    """Consecutive stages of one function as sibling spans, without re-indenting its body:
    `st.enter("fast_pass")` ends the previous stage and opens the next as the current span (so calls made inside it
    nest under it); `st.close()` ends the last one. Use with try/finally so an error closes the open stage."""

    def __init__(self):
        self._cm = None
        self.current = NO_SPAN

    def enter(self, name: str, attrs: dict | None = None, input=None):  # noqa: A002
        self.close()
        if endpoint() is None:
            return NO_SPAN
        self._cm = span(name, "CHAIN", attrs, input)
        self.current = self._cm.__enter__()
        return self.current

    def close(self, error: BaseException | None = None) -> None:
        cm, self._cm, self.current = self._cm, None, NO_SPAN
        if cm is not None:
            if error is None:
                cm.__exit__(None, None, None)
            else:
                cm.__exit__(type(error), error, error.__traceback__)


# ---------- model calls ----------


def _text_of(content) -> str:
    """A message's text; an image part becomes a size marker (the image itself is never recorded)."""
    if isinstance(content, str):
        return content
    parts = []
    for p in content or []:
        if p.get("type") == "text":
            parts.append(p.get("text", ""))
        elif p.get("type") == "image_url":
            url = (p.get("image_url") or {}).get("url", "")
            parts.append(f"[image: {len(url) * 3 // 4 // 1024} KB, not recorded]")
    return "\n".join(parts)


@contextmanager
def llm_call(payload: dict, deployment: str, api_version: str, seed: int | None):
    """The span of one model request (all its retries): prompt messages and call settings go in now, the answer and
    token counts through llm_result once it arrives."""
    if setup() is None:
        yield NO_SPAN
        return
    messages = payload.get("messages") or []
    params = {k: v for k, v in payload.items() if k != "messages"}
    if seed is not None:
        params.setdefault("seed", seed)
    attrs = {
        "llm.system": "openai",
        "llm.provider": "azure",
        "llm.model_name": deployment,
        "llm.invocation_parameters": json.dumps(params, default=str),
        "dps.llm.api_version": api_version,
        "dps.llm.messages": len(messages),
        "dps.llm.prompt_chars": sum(len(_text_of(m.get("content"))) for m in messages),
        "dps.llm.images": sum(
            1
            for m in messages
            if isinstance(m.get("content"), list)
            for p in m["content"]
            if p.get("type") == "image_url"
        ),  # fmt: skip
    }
    with span("llm.chat", "LLM", attrs) as s:
        if content_on():
            for i, m in enumerate(messages):
                s.set_attribute(f"llm.input_messages.{i}.message.role", m.get("role", ""))
                s.set_attribute(f"llm.input_messages.{i}.message.content", _clip(_text_of(m.get("content"))))
            set_io(s, input=_text_of(messages[-1].get("content")) if messages else "")
        yield s


def llm_result(s, data: dict, meta: dict) -> None:
    """Answer, token counts (incl. cached prompt and reasoning tokens) and timing of a finished request."""
    if not s:
        return
    u = data.get("usage") or {}
    pd, cd = u.get("prompt_tokens_details") or {}, u.get("completion_tokens_details") or {}
    set_attrs(
        s,
        {
            "llm.token_count.prompt": u.get("prompt_tokens"),
            "llm.token_count.completion": u.get("completion_tokens"),
            "llm.token_count.total": u.get("total_tokens"),
            "llm.token_count.prompt_details.cache_read": pd.get("cached_tokens"),
            "llm.token_count.completion_details.reasoning": cd.get("reasoning_tokens"),
            "dps.llm.model_answered": data.get("model"),
            "dps.llm.finish_reason": meta.get("finish_reason"),
            "dps.llm.seconds": meta.get("seconds"),
            "dps.llm.server_ms": meta.get("server_ms"),
            "dps.llm.retry_s": meta.get("retry_s"),
            "dps.llm.attempts": len(meta.get("attempts") or []),
        },
    )
    choice = (data.get("choices") or [{}])[0]
    content = (choice.get("message") or {}).get("content") or ""
    s.set_attribute("dps.llm.answer_chars", len(content))
    if content_on():
        s.set_attribute("llm.output_messages.0.message.role", "assistant")
        s.set_attribute("llm.output_messages.0.message.content", _clip(content))
        set_io(s, output=content)
        s.set_attribute("output.mime_type", "application/json")
