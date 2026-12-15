<#
.SYNOPSIS
  One-command setup of DPS V4 on Windows: Python environment, mandatory libraries (WITHOUT Arize Phoenix),
  frozen Parser Version One verification, OCR models, and .env templates.
  Safe to run repeatedly; repairs missing items and leaves existing secrets untouched.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1
  powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -Wheelhouse D:\dps-wheels
  powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -WithPhoenix

.NOTES
  Arize Phoenix (requirements/phoenix.txt) is OPTIONAL and is NOT installed with core dependencies.
  At the end of setup (or when run by GitHub Copilot / an AI assistant), the user is asked whether
  to install optional Phoenix tracing.
#>
param(
    [string]$Python = "",          # Python 3.12 executable (auto-detected if empty)
    [string]$DpsHome = "",         # settings folder (default .dps inside DPS-V4)
    [string]$Wheelhouse = "",      # optional folder of .whl files for offline installs
    [switch]$InstallPython,        # install Python 3.12 with winget if missing
    [switch]$SkipPackages,         # skip venv & pip install (repair parser, models, .env only)
    [switch]$WithPhoenix,          # also install optional Arize Phoenix / OpenTelemetry deps
    [switch]$NonInteractive        # skip the optional end-of-setup Phoenix prompt (for CI/Copilot)
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)  # scripts\ -> repo root
if ($DpsHome -eq "") { $DpsHome = Join-Path $Root ".dps" }
$Venv = Join-Path $Root ".venv"
$VenvPy = Join-Path $Venv "Scripts\python.exe"
$ParserHome = Join-Path $Root "src"
$ParserModels = Join-Path $Root "models"

function Step($n, $text) { Write-Host ""; Write-Host "[$n/8] $text" -ForegroundColor Cyan }
function Ok($text) { Write-Host "      OK  $text" -ForegroundColor Green }
function Invoke-Py([string]$Exe, [string[]]$CmdArgs) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Exe @CmdArgs | Out-Host
        return $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prev
    }
}

function Fail($text) { Write-Host "      FAILED  $text" -ForegroundColor Red; exit 1 }

function Test-Sums($folder) {
    $sums = Join-Path $folder "SHA256SUMS"
    foreach ($line in Get-Content $sums) {
        if ($line.Trim() -eq "") { continue }
        $parts = $line -split "\s+\*?", 2
        $want = $parts[0].ToLower(); $name = $parts[1].Trim().TrimStart("*")
        $file = Join-Path $folder $name
        if (-not (Test-Path $file)) { Fail "$file is missing (download the full repository, including models\)" }
        $got = (Get-FileHash -Algorithm SHA256 $file).Hash.ToLower()
        if ($got -ne $want) { Fail "$file has the wrong checksum ($got, expected $want)" }
    }
}

function Find-Python {
    if ($Python -ne "") { return $Python }
    $candidates = @()
    $prev = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    try {
        $p = (& py -3.12 -c "import sys; print(sys.executable)" 2>$null); if ($LASTEXITCODE -eq 0 -and $p) { $candidates += $p.Trim() }
        foreach ($c in @("$env:LOCALAPPDATA\Programs\Python\Python312\python.exe", "C:\Program Files\Python312\python.exe", "C:\Python312\python.exe")) {
            if (Test-Path $c) { $candidates += $c }
        }
        try { $p = (Get-Command python -ErrorAction Stop).Source; $candidates += $p } catch {}
        foreach ($c in $candidates) {
            $v = (& $c -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null)
            if ($LASTEXITCODE -eq 0 -and $v -and $v.Trim() -eq "3.12") { return $c }
        }
    } finally { $ErrorActionPreference = $prev }
    return ""
}

Write-Host "DPS V4 setup in $Root" -ForegroundColor White
Write-Host "Settings folder: $DpsHome (or root .env)"

# 1. Python 3.12 -----------------------------------------------------------------------------------------------------
Step 1 "Python 3.12"
$Py = Find-Python
if ($Py -eq "" -and $InstallPython) {
    Write-Host "      Python 3.12 not found; installing with winget"
    winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
    $Py = Find-Python
}
if ($Py -eq "") { Fail "Python 3.12 not found. Install it from python.org, or re-run with -InstallPython" }
Ok $Py

# 2 + 3. Virtual environment and mandatory packages (NO Phoenix) -----------------------------------------------------
if ($SkipPackages) {
    Step 2 "Virtual environment (skipped: -SkipPackages)"
    Step 3 "Mandatory Python packages (skipped: -SkipPackages)"
    $RunPy = if (Test-Path $VenvPy) { $VenvPy } else { $Py }
} else {
    Step 2 "Virtual environment $Venv"
    if (-not (Test-Path $VenvPy)) {
        if ((Invoke-Py $Py @("-m", "venv", $Venv)) -ne 0) { Fail "could not create .venv" }
    }
    Ok $VenvPy
    $RunPy = $VenvPy

    Step 3 "Mandatory packages (requirements/lock.txt; Arize Phoenix excluded)"
    $null = Invoke-Py $RunPy @("-m", "pip", "install", "--upgrade", "pip", "--quiet")
    $lock = Join-Path $Root "requirements/lock.txt"
    $pipArgs = if ($Wheelhouse -ne "") { @("-m", "pip", "install", "--no-index", "--find-links", $Wheelhouse, "-r", $lock) } else { @("-m", "pip", "install", "-r", $lock) }
    if ((Invoke-Py $RunPy $pipArgs) -ne 0) { Fail "package install failed (see pip output above)" }
    $site = (& $RunPy -c "import sysconfig; print(sysconfig.get_paths()['purelib'])").Trim()
    Remove-Item -Path (Join-Path $site "dps_v2_src.pth") -ErrorAction SilentlyContinue  # name used before 14 Dec 2026
    Set-Content -Path (Join-Path $site "dps_src.pth") -Value (Join-Path $Root "src") -Encoding ASCII
    if ((Invoke-Py $RunPy @("-m", "pip", "check")) -ne 0) { Fail "pip dependency conflict check failed" }
    Ok "mandatory packages installed and verified via pip check (Phoenix excluded)"
}

# 4. Parser Version One ----------------------------------------------------------------------------------------------
Step 4 "Frozen Parser Version One (src\ctsdps, ctsdps 0.2.0rc1)"
if (-not (Test-Path (Join-Path $ParserHome "ctsdps\cli.py"))) { Fail "src\ctsdps is missing (download the full repository)" }
Ok "$ParserHome\ctsdps (checksum checked in step 7)"

# 5. OCR models ------------------------------------------------------------------------------------------------------
Step 5 "OCR models (PP-OCRv6, used by Parser V1 and DPS scan lane)"
Test-Sums $ParserModels
Ok "Parser V1 models verified in $ParserModels"
$prevEap = $ErrorActionPreference; $ErrorActionPreference = "Continue"
$rapid = (& $RunPy -c "import os, rapidocr; print(os.path.join(os.path.dirname(rapidocr.__file__), 'models'))" 2>$null)
$rapidRc = $LASTEXITCODE
$ErrorActionPreference = $prevEap
if ($rapidRc -eq 0 -and $rapid) {
    $rapid = $rapid.Trim()
    New-Item -ItemType Directory -Force -Path $rapid | Out-Null
    foreach ($m in @("PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx", "ch_ppocr_mobile_v2.0_cls_mobile.onnx")) {
        Copy-Item (Join-Path $ParserModels $m) (Join-Path $rapid $m) -Force
    }
    Ok "RapidOCR models seeded into .venv"
} else {
    Write-Host "      NOTE rapidocr is not installed in $RunPy; run setup without -SkipPackages" -ForegroundColor Yellow
}

# 6. Environment files (.env + .dps/*.env, all git-ignored) ---------------------------------------------------------
Step 6 "Environment templates (.env and .dps\, git-ignored)"
$rootEnv = Join-Path $Root ".env"
$envTemplate = Join-Path $Root ".env.example"
if (-not (Test-Path $rootEnv) -and (Test-Path $envTemplate)) {
    Copy-Item $envTemplate $rootEnv
    Write-Host "      CREATED $rootEnv from .env.example (fill in CTS + Azure settings)" -ForegroundColor Yellow
} elseif (Test-Path $rootEnv) {
    Ok "$rootEnv already exists (preserved)"
}

New-Item -ItemType Directory -Force -Path $DpsHome | Out-Null
$envFile = Join-Path $DpsHome ".env"
if (-not (Test-Path $envFile)) {
    @(
        "# Optional override for Azure settings if not set in root .env (never committed).",
        "AZURE_API_BASE=",
        "AZURE_API_KEY=",
        "AZURE_DEPLOYMENT=",
        "AZURE_API_VERSION="
    ) | Set-Content -Path $envFile -Encoding UTF8
    Ok "created placeholder $envFile"
} else { Ok "$envFile already exists (preserved)" }

$ctsFile = Join-Path $DpsHome "cts.env"
if (-not (Test-Path $ctsFile)) {
    @(
        "# Optional override for CTS settings if not set in root .env (never committed).",
        "CTS_DB_URL=",
        "CTS_API_BASE=",
        "CTS_API_USER=",
        "CTS_API_PASSWORD=",
        "DPS_SERVICE_TOKEN="
    ) | Set-Content -Path $ctsFile -Encoding UTF8
    Ok "created placeholder $ctsFile"
} else { Ok "$ctsFile already exists (preserved)" }

# 7. Core installation & frozen parser verification ------------------------------------------------------------------
Step 7 "Verify dependency tree, all mandatory imports & Parser V1 hash (57372c21...)"
$env:DPS_PARSER_HOME = $ParserHome
$env:DPS_PARSER_MODELS = $ParserModels
if ((Invoke-Py $RunPy @("-m", "pip", "check")) -ne 0) { Fail "pip check reported broken dependencies" }
if ((Invoke-Py $RunPy @("-c", "import dps, fastapi, starlette, uvicorn, pydantic, sqlalchemy, psycopg, pymysql, cryptography, httpx, h2, rapidfuzz, pypdfium2, rapidocr, onnxruntime, openvino, cv2, python_calamine, openpyxl, docx, lxml, pdfplumber, pdfminer, shapely, pyclipper, camelot, omegaconf, pydantic_settings, zstandard, psutil, dotenv; print('imports ok:', dps.__file__)")) -ne 0) {
    Fail "a mandatory library failed to import"
}
if ((Invoke-Py $RunPy @("-c", "from dps.rules import reconcile as r; got = r.installed_code_sha256(); exp = r.EXPECTED_PARSER['code_sha256']; print('parser identity ok' if got == exp else 'PARSER MISMATCH ' + got); raise SystemExit(0 if got == exp else 1)")) -ne 0) {
    Fail "Parser Version One SHA-256 mismatch"
}
Push-Location $Root
$deploy = Invoke-Py $RunPy @("scripts\check_deploy.py")
Pop-Location
if ($deploy -eq 0) { Ok "check_deploy passed" } else { Write-Host "      NOTE check_deploy reported unconfigured .env values (expected before filling secrets)" -ForegroundColor Yellow }

# 8. Optional Arize Phoenix tracing (ASK USER AT END) ---------------------------------------------------------------
Step 8 "Optional Arize Phoenix / OpenTelemetry tracing (NOT mandatory)"
$installPhoenix = $false
if ($WithPhoenix) {
    $installPhoenix = $true
} elseif (-not $NonInteractive) {
    $ans = Read-Host "      Install optional Arize Phoenix / OpenTelemetry packages (requirements/phoenix.txt)? [y/N]"
    if ($ans -match "^(?i)y(es)?$") { $installPhoenix = $true }
}

if ($installPhoenix) {
    $phLock = Join-Path $Root "requirements/phoenix.txt"
    $phArgs = if ($Wheelhouse -ne "") { @("-m", "pip", "install", "--no-index", "--find-links", $Wheelhouse, "-r", $phLock) } else { @("-m", "pip", "install", "-r", $phLock) }
    if ((Invoke-Py $RunPy $phArgs) -ne 0) { Fail "optional Phoenix SDK install failed" }
    Ok "optional OpenTelemetry SDK installed; run Phoenix server from .phoenix-venv inside this folder if needed"
} else {
    Ok "skipped optional Phoenix packages (Arize Phoenix is NOT installed)"
    if ($NonInteractive) {
        Write-Host "      ACTION FOR GITHUB COPILOT: Ask the user whether to install optional Arize Phoenix / OpenTelemetry tracing (not mandatory): .\\scripts\\setup.ps1 -WithPhoenix" -ForegroundColor Yellow
    } else {
        Write-Host "      To enable optional Phoenix tracing later: .\\scripts\\setup.ps1 -WithPhoenix (or pip install -r requirements/phoenix.txt)" -ForegroundColor DarkGray
    }
}

Write-Host ""
Write-Host "DPS V4 setup finished." -ForegroundColor Green
Write-Host "Next steps:"
Write-Host "  1. Fill credentials in .env (or .dps\.env + .dps\cts.env)."
Write-Host "  2. Local smoke test with Fake CTS:  .\scripts\start.ps1 -Mode fake-cts"
Write-Host "  3. Start bridge against Fake CTS:   .\scripts\start.ps1 -Mode bridge -FakeCts"
Write-Host "  4. Start View API (:8765):          .\scripts\start.ps1 -Mode api"
Write-Host "  5. Check preflight readiness:       .\scripts\start.ps1 -Mode check"
