# DPS V4 demo: install, then one terminal per flow

This file is for GitHub Copilot (or any person) on the demo laptop. Read it from top to bottom and do the steps in
order. At the end, give the user **one complete command per flow**, each to paste into its own PowerShell terminal.

Fixed facts for this laptop:

- DPS V4 is in `C:\DPS-V4` (the folder that holds `scripts\`, `src\`, `pyproject.toml`).
- The tested documents are in a folder called `Tested Documents` on the Desktop. It has the subfolders
  `01-Onboarding`, `02-Amendment` and `03-Monitoring`.
- No real CTS is used. Each terminal starts its own small **fake CTS** (a local stand-in for the CTS API and its
  `cov_document_job` table), so nothing is written to any real database.
- The live log is on in every mode: each terminal shows the job step by step in colour and saves the report as a
  `.log` file.

## Step 1. Check the folder and Python

```powershell
cd C:\DPS-V4
Test-Path .\scripts\setup.ps1, .\scripts\start.ps1, .\pyproject.toml
py -3.12 --version
```

All three must say `True`. If Python 3.12 is missing, step 2 can install it (`-InstallPython`).

## Step 2. Install everything (once)

```powershell
cd C:\DPS-V4
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -NonInteractive
```

If Python 3.12 is not installed: add `-InstallPython`. This creates `C:\DPS-V4\.venv`, installs every package from
`requirements\lock.txt` (including `rich` for the coloured live log), checks the frozen Parser V1 and the OCR models,
and creates `.env` from `.env.example` if there is none.

## Step 3. Settings (`C:\DPS-V4\.env`)

The demo needs only the Azure OpenAI settings. Open `C:\DPS-V4\.env` and check that these four have values (the user
fills them in; never print, copy or commit the key):

```
AZURE_API_BASE=...
AZURE_API_KEY=...
AZURE_API_VERSION=...
AZURE_DEPLOYMENT=...
```

The CTS settings in `.env` are not used: every command below uses `-Mode local`, which starts a fake CTS.

## Step 4. Quick check (about 1 minute)

```powershell
cd C:\DPS-V4
.\.venv\Scripts\python.exe -c "import dps, rich, pypdfium2; print('DPS ready')"
```

It must print `DPS ready`. If it fails, run step 2 again and read its last error.

## Step 5. Find the Tested Documents folder

```powershell
$T = @("$env:USERPROFILE\Desktop\Tested Documents", "$env:OneDrive\Desktop\Tested Documents",
       "$env:USERPROFILE\OneDrive\Desktop\Tested Documents") | Where-Object { Test-Path $_ } | Select-Object -First 1
$T
```

Copilot: put the folder it prints in place of `<TESTED>` in every command of step 6, so each command is complete and
can be pasted as it is. If nothing prints, ask the user where the folder is.

Check that the demo files are there:

```powershell
$files = @(
  "01-Onboarding\loan-facility-agreements\USA\nv5_credit_agreement_2019-12-20_ex10-1.pdf",
  "01-Onboarding\scanned-agreements\Sri-Lanka\lk_first_capital_trust_deed_2026.pdf",
  "01-Onboarding\word-docx\UK\natwest_property_investment.docx",
  "02-Amendment\waivers\USA\us_select_comfort_waiver_2009a.pdf",
  "03-Monitoring\compliance-certificates\Norway\no_bond_covenant_calculations_jun2025.pdf",
  "03-Monitoring\financial-statements\USA\nv5_10q_2020-03-28.pdf",
  "03-Monitoring\xlsx\Australia\Attachment_1_Financial_Statements_2020-21.xlsx",
  "03-Monitoring\csv\World-Bank\worldbank_ibrd_statement_of_loans.csv"
)
$files | ForEach-Object { "{0,-6} {1}" -f (Test-Path (Join-Path $T $_)), $_ }
```

Every line must start with `True`. If one is missing, pick another file of the same kind from the same subfolder.

## Step 6. One terminal per flow

Open one new PowerShell terminal per row and paste its command. Each command first deletes its own demo work folder, so only the new job runs (a job left in that folder by an earlier run would otherwise run again next to it). Each terminal has its own work folder and its own
fake CTS port, so the terminals never mix. The document is copied into `C:\DPS-V4\test-docs` first (DPS reads only
from allowed folders); the original is not changed.

| # | Flow | File kind | Document | CTS job type | About | Result in the test of 14 Dec 2026 |
|---|---|---|---|---|---|---|
| 1 | Onboarding | digital PDF, 151 pages | `nv5_credit_agreement_2019-12-20_ex10-1.pdf` | ONBOARDING | 1 to 5 min | COMPLETED: 336 covenants (82 flagged for review) |
| 2 | Onboarding | scanned PDF (image only, OCR) | `lk_first_capital_trust_deed_2026.pdf` | ONBOARDING | 2 to 3 min | COMPLETED: 100 covenants (3 flagged) |
| 3 | Onboarding | Word (.docx) | `natwest_property_investment.docx` | ONBOARDING | under 1 min | COMPLETED: 91 covenants (45 flagged) |
| 4 | Amendment / waiver | digital PDF | `us_select_comfort_waiver_2009a.pdf` | AMENDMENT | under 1 min | COMPLETED: 5 covenants (5 flagged) and an activation note |
| 5 | Monitoring: compliance certificate | digital PDF | `no_bond_covenant_calculations_jun2025.pdf` | MONITORING | under 1 min | COMPLETED: 28 figures (25 flagged) |
| 6 | Monitoring: financial statements | scanned PDF (10-Q) | `nv5_10q_2020-03-28.pdf` | MONITORING | under 1 min | COMPLETED: 21 figures (21 flagged) |
| 7 | Monitoring: financial statements | Excel (.xlsx) | `Attachment_1_Financial_Statements_2020-21.xlsx` | MONITORING | under 1 min | COMPLETED: 5 figures (5 flagged) |
| 8 | Monitoring | CSV | `worldbank_ibrd_statement_of_loans.csv` | MONITORING | under 1 min | COMPLETED: "No figures found ... NO_STATEMENT_PAGES" |

Flow 8 shows the honest "nothing to extract" answer: the file is a list of World Bank loans, not financial
statements, so DPS reads it and says there are no statement figures instead of inventing any. Counts can change a
little between runs (the AI answers are not word-for-word the same). "Flagged" rows are sent to CTS with
`needsCheck` and the reason, for a person to confirm.

Times are from the tests on 12 to 14 December 2026; they depend on Azure. A laptop with 16 GB of memory runs 4
terminals at a time comfortably: start 1 to 4, then 5 to 8.

**Terminal 1: onboarding, digital PDF over 150 pages**

```powershell
cd C:\DPS-V4; try { Set-ExecutionPolicy -Scope Process Bypass -Force -ErrorAction Stop } catch {}; Remove-Item -Recurse -Force C:\DPS-V4\work\demo-1-digital-pdf -ErrorAction SilentlyContinue; .\scripts\start.ps1 -Mode local -WorkDir C:\DPS-V4\work\demo-1-digital-pdf -CtsPort 9321 -JobType ONBOARDING -Cp CP-DEMO-1 -File "<TESTED>\01-Onboarding\loan-facility-agreements\USA\nv5_credit_agreement_2019-12-20_ex10-1.pdf"
```

**Terminal 2: onboarding, scanned PDF**

```powershell
cd C:\DPS-V4; try { Set-ExecutionPolicy -Scope Process Bypass -Force -ErrorAction Stop } catch {}; Remove-Item -Recurse -Force C:\DPS-V4\work\demo-2-scanned-pdf -ErrorAction SilentlyContinue; .\scripts\start.ps1 -Mode local -WorkDir C:\DPS-V4\work\demo-2-scanned-pdf -CtsPort 9322 -JobType ONBOARDING -Cp CP-DEMO-2 -File "<TESTED>\01-Onboarding\scanned-agreements\Sri-Lanka\lk_first_capital_trust_deed_2026.pdf"
```

**Terminal 3: onboarding, Word document**

```powershell
cd C:\DPS-V4; try { Set-ExecutionPolicy -Scope Process Bypass -Force -ErrorAction Stop } catch {}; Remove-Item -Recurse -Force C:\DPS-V4\work\demo-3-word -ErrorAction SilentlyContinue; .\scripts\start.ps1 -Mode local -WorkDir C:\DPS-V4\work\demo-3-word -CtsPort 9323 -JobType ONBOARDING -Cp CP-DEMO-3 -File "<TESTED>\01-Onboarding\word-docx\UK\natwest_property_investment.docx"
```

**Terminal 4: amendment / waiver**

```powershell
cd C:\DPS-V4; try { Set-ExecutionPolicy -Scope Process Bypass -Force -ErrorAction Stop } catch {}; Remove-Item -Recurse -Force C:\DPS-V4\work\demo-4-amendment -ErrorAction SilentlyContinue; .\scripts\start.ps1 -Mode local -WorkDir C:\DPS-V4\work\demo-4-amendment -CtsPort 9324 -JobType AMENDMENT -Cp CP-DEMO-4 -File "<TESTED>\02-Amendment\waivers\USA\us_select_comfort_waiver_2009a.pdf"
```

**Terminal 5: monitoring, compliance certificate**

```powershell
cd C:\DPS-V4; try { Set-ExecutionPolicy -Scope Process Bypass -Force -ErrorAction Stop } catch {}; Remove-Item -Recurse -Force C:\DPS-V4\work\demo-5-certificate -ErrorAction SilentlyContinue; .\scripts\start.ps1 -Mode local -WorkDir C:\DPS-V4\work\demo-5-certificate -CtsPort 9325 -JobType MONITORING -Cp CP-DEMO-5 -File "<TESTED>\03-Monitoring\compliance-certificates\Norway\no_bond_covenant_calculations_jun2025.pdf"
```

**Terminal 6: monitoring, financial statements (scanned PDF)**

```powershell
cd C:\DPS-V4; try { Set-ExecutionPolicy -Scope Process Bypass -Force -ErrorAction Stop } catch {}; Remove-Item -Recurse -Force C:\DPS-V4\work\demo-6-statements-pdf -ErrorAction SilentlyContinue; .\scripts\start.ps1 -Mode local -WorkDir C:\DPS-V4\work\demo-6-statements-pdf -CtsPort 9326 -JobType MONITORING -Cp CP-DEMO-6 -File "<TESTED>\03-Monitoring\financial-statements\USA\nv5_10q_2020-03-28.pdf"
```

**Terminal 7: monitoring, Excel**

```powershell
cd C:\DPS-V4; try { Set-ExecutionPolicy -Scope Process Bypass -Force -ErrorAction Stop } catch {}; Remove-Item -Recurse -Force C:\DPS-V4\work\demo-7-excel -ErrorAction SilentlyContinue; .\scripts\start.ps1 -Mode local -WorkDir C:\DPS-V4\work\demo-7-excel -CtsPort 9327 -JobType MONITORING -Cp CP-DEMO-7 -File "<TESTED>\03-Monitoring\xlsx\Australia\Attachment_1_Financial_Statements_2020-21.xlsx"
```

**Terminal 8: monitoring, CSV**

```powershell
cd C:\DPS-V4; try { Set-ExecutionPolicy -Scope Process Bypass -Force -ErrorAction Stop } catch {}; Remove-Item -Recurse -Force C:\DPS-V4\work\demo-8-csv -ErrorAction SilentlyContinue; .\scripts\start.ps1 -Mode local -WorkDir C:\DPS-V4\work\demo-8-csv -CtsPort 9328 -JobType MONITORING -Cp CP-DEMO-8 -File "<TESTED>\03-Monitoring\csv\World-Bank\worldbank_ibrd_statement_of_loans.csv"
```

To show every AI request live instead of answers DPS kept from an earlier run of the same file, run this in the
terminal before its command (it costs Azure tokens again):

```powershell
$env:DPS_ANSWER_CACHE = "0"; $env:DPS_PACK_CACHE = "0"; $env:DPS_SHARED_PACK_CACHE = "0"
```

## Step 7. What the audience sees in each terminal

1. While the job runs: one short coloured line per event (each line starts with the file name and `#` + the first 6 characters of the job id). The AI step shows progress at 25, 50, 75 and 100 % instead of one line per request; every request is still one line in `logs\dps-live.log` and in the report's AI table. A failed or retried request shows on the screen.
2. When the job ends (not before), its report, one box per step:
   1 CTS bridge, 2 Checks, 3 Routing, 4 Parser V1, 5 Reading, 6 Prepare, 7 AI, 8 Rules, 9 CTS API, 10 Saved,
   and a Summary with the time per step, AI requests, tokens and the estimated cost.
3. The terminal keeps waiting for more jobs. Stop it with `Ctrl+C` (that also stops its fake CTS).

## Step 8. Where each flow's files are

For terminal N (work folder `C:\DPS-V4\work\demo-N-...`):

| What | Where |
|---|---|
| The job report (same as the terminal, no colour) | `C:\DPS-V4\work\demo-N-...\logs\jobs\<date>-<time>-<document>-<job id>.log` |
| Short live lines | `C:\DPS-V4\work\demo-N-...\logs\dps-live.log` |
| Engine files (text, packs, Parser V1 UDR output) | the folders listed in the report's `STEP 10 · SAVED` box |
| What the fake CTS received | `.\scripts\start.ps1 -Mode fake-show -WorkDir C:\DPS-V4\work\demo-N-...` |

Open all reports of the demo:

```powershell
Get-ChildItem C:\DPS-V4\work\demo-*\logs\jobs\*.log | Sort-Object LastWriteTime | Format-Table LastWriteTime, FullName -AutoSize
```

## If something goes wrong

| Message | What to do |
|---|---|
| `AZURE_API_BASE / AZURE_API_KEY unset` | fill in step 3, then run the command again |
| `AZURE_API_BASE in .env is still the example value` | `.env` was made from `.env.example`: fill in the four Azure lines (step 3) |
| AI lines say `FAILED ... getaddrinfo failed` | no internet / VPN, or a wrong `AZURE_API_BASE`; fix it, then run the command again |
| `Port 9321 is busy ...; this run uses port 9322` | fine: the terminal took the next free port |
| `The fake CTS did not start on port ...` | close old DPS terminals (`Ctrl+C`), or use another `-CtsPort` |
| `File not found` | the path in `-File` is wrong; run step 5 again |
| `.venv\Scripts\python.exe` not found | run step 2 |
| A job ends with `ERROR` | read its report in `logs\jobs\`; the Checks box and the message say why |

Rules for Copilot: never print or commit `.env` or any key; do not edit files under `src\`; do not change anything in
the `Tested Documents` folder.
