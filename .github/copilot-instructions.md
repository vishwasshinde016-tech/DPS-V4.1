# Instructions for GitHub Copilot (DPS V4)

DPS V4 reads covenant documents for CTS. Python 3.12 on Windows; package `src/dps`; frozen parser `src/ctsdps`.

- **Setup:** follow [docs/setup.md](../docs/setup.md). Run `powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -NonInteractive`.
  Arize Phoenix tracing is optional: after setup, ASK the user whether to install it; install only on yes
  (`.\scripts\setup.ps1 -SkipPackages -WithPhoenix`).
- **Run:** `.\scripts\start.ps1 -Mode <local|demo|bridge|api|all|check|fake-cts|fake-job|fake-show|phoenix>` (see the
  header of `scripts/start.ps1`).
- **No real CTS available (local laptop):** use `.\scripts\start.ps1 -Mode local [-File <document> -JobType <TYPE>]`.
  Do NOT run plain `-Mode check` first: it tests the CTS in `.env` and fails (`JOB_TABLE_UNAVAILABLE`) until the fake
  CTS is running; use `-Mode check -FakeCts` after `-Mode fake-cts`. Follow the `hint` in the check's JSON.
- **pytest on Windows** uses a short temp folder automatically (`tests/conftest.py`); no `--basetemp` needed.
- **Logs, progress, per-job files, traces:** [docs/operations/logs-and-monitoring.md](../docs/operations/logs-and-monitoring.md).
- **Tests:** `.\.venv\Scripts\python.exe -m pytest`; lint `ruff check src scripts evaluation tests`, `ruff format --check src`.
- **Layout:** see the "Repository layout" table in [README.md](../README.md). Open points: `bugs/`.
- **Never:** read, print or commit `.env`, `.env.*` (except `.env.example`) or `.dps/`; edit `src/ctsdps/` (its
  fingerprint is checked) or `evaluation/goldkit/score_answer_set.py` (hash-pinned by `HOLDOUT.lock`); open
  `HOLDOUT.lock` or holdout answer sets.
