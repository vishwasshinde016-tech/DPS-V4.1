# Codex as the accuracy judge of DPS V4

Owner decision, 8 Dec 2026: no human labeller. Codex judges the accuracy of a DPS run against the original
documents, and its return is the final accuracy verdict. These two tools make that repeatable and checkable. No
model is called by either script.

## 1. Build the packet from a saved run

```
python evaluation/build_codex_packet.py <dps run folder> <empty packet folder> [--build-commit SHA]
```

The run folder is either an older `run_workflows.py` output (`runs.json` + `<job>/facts.json`; that tool was
removed) or a `scripts/demo.py` output (`report.json` + `cts.db`). The packet holds:

- `README.md`: the task, the rules and the return format, written for Codex.
- `items-<doc>.csv`: one row per item DPS found (`item_id, kind, metric, operator, value_exact, period, page,
  quote, needs_check`) and empty judge columns (`verdict, correct_value, correct_page, judge_note`).
- `missed-<doc>.csv`: empty template (`metric, operator, value_as_printed, period, page, quote, why_it_matters`).
- `MANIFEST.json`: each original document's absolute path and SHA-256 (checked against the run's own hash), the
  DPS build commit (from `BUILD.txt` beside the run unless given), item counts, the SHA-256 of every CSV as issued
  and a hash of the DPS columns only.

Reserved families (UPP, Thames Water) and anything under `tests/fixtures/labels/holdout/` are skipped without being opened.
Keep a copy of `MANIFEST.json` outside the folder you hand to Codex.

Example: `python evaluation/build_codex_packet.py out/demo-all out/codex-packet` after `python scripts/demo.py out/demo-all --all`.
An earlier 17-document run (85d73bb) gave 1603 items.

## 2. What to paste to Codex

> You are the accuracy judge for DPS. The folder `<packet folder>` holds a judging packet. Read its `README.md`
> and follow it exactly: for every document, check each row of `items-<doc>.csv` against the original document at
> the path in the README and fill `verdict` (CORRECT / WRONG_VALUE / WRONG_PAGE / NOT_IN_DOCUMENT /
> NOT_A_COVENANT), plus `correct_value` or `correct_page` where required; then list every covenant DPS missed in
> `missed-<doc>.csv` with its page and an exact quote. Judge only from the original documents, quote exactly, never
> guess, and do not edit the DPS columns, `MANIFEST.json` or the README. Write your answers into the CSV files in
> that folder and end with one line per document: `<doc>: judged N items, M missed`.

Large documents (NV5 credit agreement, 637 items) may need one Codex session per document; give it the same text
with "only document `<doc>`".

## 3. Score the return

```
python evaluation/score_codex_return.py <returned packet folder> --manifest <your kept MANIFEST.json>
```

It exits 1 with every reason when the return is invalid: an item without a verdict or with a verdict outside the
list, `WRONG_VALUE` without `correct_value`, `WRONG_PAGE` without a whole-number `correct_page`, any DPS column
edited or a row added or removed (the DPS-column hash ignores row order, quoting and line endings, so a re-saved
CSV still passes), or a missed row without a page or a quote. A valid return prints per document and in total:
items judged, correct and correct %, wrong by type, missed count and the recall estimate
`correct / (correct + missed)`.

The recall estimate counts only what Codex found missing; it is an estimate, not a measured recall.
