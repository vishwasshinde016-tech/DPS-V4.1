# Fake CTS API (local tests only)

This folder copies the CTS side of the DPS integration, so DPS can be run and checked without the real CTS.
**It is never deployed. For the real integration, delete this whole folder.** DPS itself (`src/dps`) never imports
it; only the demo (`scripts/demo.py`) and the tests (`tests/`) do.

| File | What |
|---|---|
| `fake_cts.py` | The fake gateway (HTTP) and the CTS tables (SQLite) |
| `__main__.py` | Command line: `serve`, `add-job`, `show` |
| `cts_schema_sqlite.sql` | The real CTS schema (`cov_monitoring` + `cov_users`), schema only, for reference |

## What is copied from the CTS developer

Sources: the developer's contract (8 Dec 2026), the API mail (10 Dec 2026), and the meetings of 9-10 Dec 2026
([../docs/last-discussion/](../../../docs/decisions/meetings/MEETING-2026-12-10-decisions-and-open-points.md)).

| Real CTS | Fake | Checks the fake makes |
|---|---|---|
| `cov_document_upload`, `cov_document_job` (incl. `error_message`) | SQLite tables with the same columns | Core inserts a job with status `PENDING` |
| `POST /api/v1/auth/login` | Same request and answer: `accessToken`, `accessTokenExpiresAt`, `refreshToken`, `refreshTokenExpiresAt`, `roles`, `userId`, `username` | Wrong user or password: 401. The access token expires after 15 minutes (`FAKE_CTS_TOKEN_MINUTES`) |
| `POST /api/v1/document-jobs/{jobId}/intermediate-covenants` | Same body `{cpId, items}` and answer `{jobId, cpId, createdCount, updatedCount}` (HTTP 200) | No or expired token: 401. Unknown `jobId`: 404. `cpId` not the job's: 400. Empty `items`: 400. Wrong enum value (`frequency`, `conditionType`, `classification`, `onboardingStatus`, `thresholdSource`): 400. Malformed date: 400. `snapshotJson` not JSON or over 4000 characters, `conditionExpression` over 2000: 400 |
| Covenant Service generates `covenantId` | Built from `snapshotJson.dpsKey` (a re-sent covenant updates its row), else a new UUID | `onboardingStatus` defaults to `ACTIVE`, `thresholdSource` to `MASTER` |

The real API answers 500 for some of these today (question D5); the fake answers the 4xx code we asked for.

## What is OUR PROPOSAL (agreed by the architect, A2; spec not given yet)

| Endpoint | Why |
|---|---|
| `POST /api/v1/document-jobs/{jobId}/staging-values` | Monitoring figures (A2 agreed, spec pending: O8) |

Not in the fake: the formula-validation API (O1, no spec yet) and a refresh-token endpoint (O2).

## Run DPS against it (three windows)

```
.\scripts\start.ps1 -Mode fake-cts                                   # window 1: the fake CTS on http://127.0.0.1:9315
.\scripts\start.ps1 -Mode bridge -FakeCts                            # window 2: DPS, logged in to the fake CTS
.\scripts\start.ps1 -Mode fake-job -File docs\samples\onboarding\ae_aed440m_term_facility.pdf -Cp CP-1001 -JobType ONBOARDING
.\scripts\start.ps1 -Mode fake-show                                  # status and error_message of every job
.\scripts\start.ps1 -Mode fake-show -Job <job_id>                    # the saved covenant rows and figures
```

Add `-Trace` to the bridge (with `-Mode phoenix` running) to see every step in Phoenix. The fake CTS's database is
`work\fake-cts.db`. The login defaults to `CTS_API_USER` / `CTS_API_PASSWORD` from `.env` or `.dps\cts.env`, else `dps-service` / `dps-local`.

Without the start script:

```
.venv\Scripts\python.exe -m fake_cts_api serve --db work\fake-cts.db --port 9315 --user dps-service --password dps-local
.venv\Scripts\python.exe -m fake_cts_api add-job --db work\fake-cts.db --file <document> --cp CP-1001 --type ONBOARDING
.venv\Scripts\python.exe -m fake_cts_api show --db work\fake-cts.db [--job <job_id>]
```

## Switching to the real CTS

1. Fill `.env` (or `.dps\cts.env`): `CTS_DB_URL` (the real CTS database), `CTS_API_BASE=http://localhost:9315`, `CTS_API_USER`, `CTS_API_PASSWORD`, and `DPS_SERVICE_TOKEN`.
2. `.\scripts\start.ps1 -Mode check`, then `.\scripts\start.ps1 -Mode bridge` (without `-FakeCts`).
3. Delete this folder from the copy handed over for integration (the demo and the tests need it; DPS does not).
