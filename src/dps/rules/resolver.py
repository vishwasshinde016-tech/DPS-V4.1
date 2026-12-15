"""Lazy depth-3 definition index and safe formula parser (V3 spec 11.2).

A covenant's numbers mean little without the defined terms they rest on: "Consolidated Leverage Ratio" is defined by
"Consolidated Funded Indebtedness", which is defined by "Indebtedness", ... The index is built once from the
document's own sentences ('"Term" means ...' spans, found with the same pattern structure.py uses), costs no model
tokens, and is expanded only for the terms a fact actually names, at most three levels deep and cycle-safe (agreements
define terms in terms of each other).

Formulas are parsed with ast.parse(mode="eval") and every node is checked against a short allowlist (names, numbers,
+ - * / and signs). Nothing is ever evaluated: the AST is evidence for the reviewer, not code to run. Any other node
(a call, an attribute, a subscript, a lambda, a comparison, ...) raises UnsafeFormula.
"""

from __future__ import annotations

import ast
import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from dps.parsing import structure


@dataclass(frozen=True)
class DefinitionSpan:
    sid: str  # the sentence that opens the definition
    text: str  # from the defined term to the next definition (at most DEF_SENTENCES sentences)
    page: int
    bbox: list[float] | None = None  # the sentence splitter keeps no boxes; filled when a caller has them
    term: str = ""  # the term as printed


class UnsafeFormula(ValueError):
    """The formula holds something other than names, numbers and + - * /."""


DEF_SENTENCES = 8  # a definition runs on to its list items; capped like gates._definition_text
DEF_TEXT_MAX = 1200  # characters kept per definition in the evidence row
_TERM = re.compile(r"^\W{0,6}[\"“]([^\"”]{2,90})[\"”]")  # '"Consolidated EBITDA" means ...'
_BARE_TERM = re.compile(
    r"^\W{0,6}([A-Z][\w'\-/&]*(?:\s+[A-Za-z][\w'\-/&]*){0,7})\s+(?:means|shall mean|has the meaning)"
)


def norm_term(term: str) -> str:
    """Index key: case, curly quotes and spacing do not make a different term."""
    return " ".join(str(term or "").replace("’", "'").strip('"“” ').lower().split())


def index_definitions(sentences) -> dict[str, DefinitionSpan]:
    """{normalised term: DefinitionSpan} for every '"Term" means ...' (structure._DEF, anywhere in a sentence: NV5's
    definitions list is split on curly quotes only, so one sentence can hold several) and every unquoted
    'Term means ...' that opens a sentence (structure._MEANS). A definition runs from its term to the next definition,
    over at most DEF_SENTENCES sentences. The first definition of a term wins: a later "for the purposes of this
    Clause" redefinition does not replace the general one."""
    sents = list(sentences)
    starts: list[tuple[int, int, str]] = []  # (sentence index, offset, term as printed), in document order
    for k, s in enumerate(sents):
        found = [(k, m.start(), m.group(1)) for m in structure._DEF.finditer(s.text)]
        if not found and structure._MEANS.search(s.text) and (m := _BARE_TERM.match(s.text) or _TERM.match(s.text)):
            found = [(k, m.start(1), m.group(1))]
        starts += found
    out: dict[str, DefinitionSpan] = {}
    for n, (k, at, term) in enumerate(starts):
        end_k, end_at = starts[n + 1][:2] if n + 1 < len(starts) else (len(sents), 0)
        if end_k > k + DEF_SENTENCES:
            end_k, end_at = k + DEF_SENTENCES, 0
        parts = []
        for j in range(k, min(end_k, len(sents) - 1) + 1):
            if j == end_k and not end_at:
                break
            t = sents[j].text
            parts.append(t[at if j == k else 0 : end_at if j == end_k else len(t)])
        text = " ".join(p.strip() for p in parts if p.strip())[:DEF_TEXT_MAX]
        s = sents[k]
        out.setdefault(norm_term(term), DefinitionSpan(s.sid, text, s.page, None, term.strip()))
    return out


_REF_CACHE_MAX = 8
_REF_CACHE: list[tuple[tuple[str, ...], list[re.Pattern[str]], dict[str, list[str]]]] = []


def _compiled_chunks(index: dict[str, DefinitionSpan]) -> tuple[list[re.Pattern[str]], dict[str, list[str]]]:
    keys = tuple(sorted(index, key=len, reverse=True))
    for k, chunks, memo in _REF_CACHE:
        if k == keys:
            return chunks, memo
    chunks: list[re.Pattern[str]] = []
    step = 400
    for i in range(0, len(keys), step):
        alt = "|".join(re.escape(x) for x in keys[i : i + step])
        chunks.append(re.compile(rf"(?<![\w])({alt})s?(?![\w])"))
    memo: dict[str, list[str]] = {}
    _REF_CACHE.append((keys, chunks, memo))
    if len(_REF_CACHE) > _REF_CACHE_MAX:
        _REF_CACHE.pop(0)
    return chunks, memo


def _referenced(text: str, index: dict[str, DefinitionSpan], skip: str) -> list[str]:
    """Index terms the text names, longest first so "Consolidated EBITDA" is not also read as "EBITDA"."""
    if not index or not text:
        return []
    chunks, memo = _compiled_chunks(index)
    low = " " + " ".join(text.replace("’", "'").lower().split()) + " "
    cached = memo.get(low)
    if cached is not None:
        return [k for k in cached if k != skip]
    found: list[str] = []
    seen: set[str] = set()
    taken: list[tuple[int, int]] = []
    for rx in chunks:
        for m in rx.finditer(low):
            key = m.group(1)
            if key in seen:
                continue
            s, e = m.span()
            if not any(s < pe and e > ps for ps, pe in taken):
                taken.append((s, e))
                seen.add(key)
                found.append(key)
    if len(memo) < 8192:
        memo[low] = found
    return [k for k in found if k != skip]


def dump_index(index: dict[str, DefinitionSpan], path) -> None:
    """The definition index as JSON beside the run's items, so the bridge can attach it to the evidence."""
    Path(path).write_text(json.dumps({k: asdict(v) for k, v in index.items()}, ensure_ascii=False), encoding="utf-8")


def load_index(path) -> dict[str, DefinitionSpan] | None:
    """The index dump_index wrote, or None when the run wrote none (another lane, or DPS_RESOLVER off)."""
    p = Path(path)
    if not p.is_file():
        return None
    return {k: DefinitionSpan(**v) for k, v in json.loads(p.read_text(encoding="utf-8")).items()}


def expand(term: str, index: dict[str, DefinitionSpan], max_depth: int = 3) -> list[tuple[int, DefinitionSpan]]:
    """(depth, span) for `term` and the defined terms its definition uses, breadth first, at most `max_depth` levels
    (depth 1 = the term itself). Each term appears once (`visited`), so mutually defined terms end the walk."""
    start = norm_term(term)
    if start not in index or max_depth < 1:
        return []
    out: list[tuple[int, DefinitionSpan]] = []
    visited = {start}
    level = [start]
    for depth in range(1, max_depth + 1):
        nxt: list[str] = []
        for key in level:
            span = index[key]
            out.append((depth, span))
            for ref in _referenced(span.text, index, key):
                if ref not in visited:
                    visited.add(ref)
                    nxt.append(ref)
        level = nxt
        if not level:
            break
    return out


_ALLOWED = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Name, ast.Constant, ast.Load,
            ast.Add, ast.Sub, ast.Mult, ast.Div, ast.USub, ast.UAdd)  # fmt: skip
# printed formulas use words: each run of words becomes one name ("Consolidated EBITDA" -> CONSOLIDATED_EBITDA). Only
# these characters are accepted at all, so quotes, colons, brackets, commas and the like never reach the parser
_FORMULA_CHARS = re.compile(r"[\w\s.+\-*/()×÷'’&]*")
_WORD_RUN = re.compile(r"[A-Za-z_](?:[\w'’&]|-(?=[A-Za-z])|\s+(?=[A-Za-z_]))*")


def parse_formula(text: str) -> ast.Expression:
    """The formula as a checked AST. Accepts Python-style names or printed words ("Total Debt / EBITDA"). Raises
    UnsafeFormula for anything outside the allowlist; never evaluates."""
    src = str(text or "").strip()
    if not src or len(src) > 500 or not _FORMULA_CHARS.fullmatch(src):
        raise UnsafeFormula(f"characters outside a formula: {src[:80]!r}")
    src = src.replace("×", "*").replace("÷", "/")
    src = _WORD_RUN.sub(lambda m: re.sub(r"\W+", "_", m.group(0)).upper(), src)
    if not re.fullmatch(r"[\w\s.+\-*/()]*", src):  # a quote left outside a word: a string literal, never a term
        raise UnsafeFormula(f"characters outside a formula: {src[:80]!r}")
    try:
        tree = ast.parse(src, mode="eval")
    except SyntaxError as e:
        raise UnsafeFormula(f"not a formula: {src[:80]!r}") from e
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED):
            raise UnsafeFormula(f"{type(node).__name__} is not allowed in a formula")
        if isinstance(node, ast.Constant) and (type(node.value) not in (int, float)):
            raise UnsafeFormula(f"constant {node.value!r} is not a number")
    return tree


def enabled() -> bool:
    """DPS_RESOLVER (default true): false restores the evidence rows as they were before the resolver."""
    return os.environ.get("DPS_RESOLVER", "true").strip().lower() not in ("0", "false", "no", "off")


def evidence(metric: str | None, texts: list[str], index: dict[str, DefinitionSpan] | None,
             formula: str | None = None) -> dict:  # fmt: skip
    """{"definitions": [...], "formula_ast": ast.dump | None} for one fact with a metric. Definitions are those of the
    defined terms named in `texts` (the printed covenant name, the quote), expanded to depth 3. The formula is
    `formula` when given (a registered or printed one); one that is not a safe formula is reported, never run."""
    defs: list[dict] = []
    seen: set[str] = set()  # by term: one sentence of a definitions list can define several terms
    for key in _referenced(" ".join(t for t in texts if t), index or {}, ""):
        for depth, span in expand(key, index or {}):
            if norm_term(span.term) in seen:
                continue
            seen.add(norm_term(span.term))
            defs.append({"term": span.term, "sid": span.sid, "page": span.page, "bbox": span.bbox, "depth": depth,
                         "text": span.text})  # fmt: skip
    out: dict = {"metric": metric, "definitions": defs, "formula_ast": None}
    if formula:
        try:
            out["formula_ast"] = ast.dump(parse_formula(formula))
        except UnsafeFormula as e:
            out["formula_error"] = str(e)[:200]
    return out
