<#
.SYNOPSIS
  Start DPS V4 services cleanly from the DPS-V4 folder.

.EXAMPLE
  .\scripts\start.ps1 -Mode local         run DPS on this laptop with no real CTS: fake CTS + worker in one window
  .\scripts\start.ps1 -Mode local -File <document> -JobType AMENDMENT   same, and queue that document first
  .\scripts\start.ps1 -Mode demo          4 real sample documents locally
  .\scripts\start.ps1 -Mode demo-all      all sample documents
  .\scripts\start.ps1 -Mode bridge        worker against real CTS (.env / .dps\cts.env)
  .\scripts\start.ps1 -Mode api           DPS View API on http://127.0.0.1:8765 (uses configured DPS_DB_DSN or work\dps.db)
  .\scripts\start.ps1 -Mode all           run BOTH DPS View API (:8765) and Bridge worker together with one shared store
  .\scripts\start.ps1 -Mode fake-cts      local fake CTS gateway on http://127.0.0.1:9315
  .\scripts\start.ps1 -Mode fake-job -File <document> -Cp CP-1001 -JobType ONBOARDING
  .\scripts\start.ps1 -Mode fake-show     show fake CTS jobs / saved covenants
  .\scripts\start.ps1 -Mode bridge -FakeCts
  .\scripts\start.ps1 -Mode check         preflight check against the CTS in .env (add -Production for MySQL TLS + HTTPS)
  .\scripts\start.ps1 -Mode check -FakeCts   preflight check against the local fake CTS (start it first)
  .\scripts\start.ps1 -Mode phoenix       optional local Arize Phoenix UI (inside DPS-V4\.phoenix-venv if installed)
#>
param(
    [ValidateSet("local", "demo", "demo-all", "bridge", "api", "all", "check", "phoenix", "fake-cts", "fake-job", "fake-show")]
    [string]$Mode = "demo",
    [string[]]$Doc = @(),
    [switch]$Trace,
    [switch]$Live,  # kept for old commands: the live log is on by default now
    [string]$PhoenixPython = "",
    [string]$DpsHome = "",
    [string]$WorkDir = "",
    [switch]$Production,
    [switch]$FakeCts,
    [string]$File = "",
    [string]$Cp = "CP-1001",
    [string]$JobType = "ONBOARDING",
    [string]$Job = "",
    [string]$ApiHost = "127.0.0.1",
    [int]$ApiPort = 8765,
    [int]$CtsPort = 9315
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)  # scripts\ -> repo root
if ($DpsHome -eq "") { $DpsHome = Join-Path $Root ".dps" }
$Py = Join-Path $Root ".venv\Scripts\python.exe"

function Invoke-Native([string]$Exe, [string[]]$CmdArgs) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Exe @CmdArgs | Out-Host
        return $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prev
    }
}

if ($Mode -eq "phoenix") {
    if ($PhoenixPython -eq "") { $PhoenixPython = Join-Path $Root ".phoenix-venv\Scripts\python.exe" }
    if (-not (Test-Path $PhoenixPython)) {
        Write-Host "Optional Arize Phoenix server not found at $PhoenixPython." -ForegroundColor Red
        Write-Host "Install it optionally inside this DPS-V4 folder if wanted:"
        Write-Host "  py -3.12 -m venv .phoenix-venv; .\.phoenix-venv\Scripts\python.exe -m pip install arize-phoenix"
        exit 1
    }
    $env:PHOENIX_TELEMETRY_ENABLED = "false"
    $env:PHOENIX_HOST = "127.0.0.1"
    Write-Host "Phoenix starting on http://localhost:6006 (Ctrl+C to stop)" -ForegroundColor Green
    $rc = Invoke-Native $PhoenixPython @("-m", "phoenix.server.main", "serve")
    exit $rc
}

if (-not (Test-Path $Py)) { Write-Host "Run .\scripts\setup.ps1 first (.venv not found)." -ForegroundColor Red; exit 1 }

function Import-EnvFile($path) {
    if (-not (Test-Path $path)) { return }
    foreach ($line in Get-Content $path) {
        $l = $line.Trim()
        if ($l -eq "" -or $l.StartsWith("#") -or -not $l.Contains("=")) { continue }
        $k, $v = $l -split "=", 2
        $key = $k.Trim()
        $val = $v.Trim()
        if ($val.Length -ge 2 -and (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'")))) {
            $val = $val.Substring(1, $val.Length - 2)
        }
        # Populate only if unset/empty in caller environment so explicit overrides win
        $existing = [System.Environment]::GetEnvironmentVariable($key)
        if ($key -ne "" -and $val -ne "" -and [string]::IsNullOrEmpty($existing)) {
            Set-Item -Path ("env:" + $key) -Value $val
        }
    }
}

# Load root .env first (so developer edits win), then .dps/cts.env and .dps/.env fallbacks (never overwriting shell env)
Import-EnvFile (Join-Path $Root ".env")
Import-EnvFile (Join-Path $DpsHome "cts.env")
Import-EnvFile (Join-Path $DpsHome ".env")

if (-not $env:DPS_PARSER_HOME -or ($env:DPS_PARSER_HOME -eq "./src")) { $env:DPS_PARSER_HOME = Join-Path $Root "src" }
if (-not $env:DPS_PARSER_MODELS -or ($env:DPS_PARSER_MODELS -eq "./models")) { $env:DPS_PARSER_MODELS = Join-Path $Root "models" }
if (-not $env:DPS_AZURE_TPM) { $env:DPS_AZURE_TPM = "250000" }
if (-not $env:DPS_AZURE_RPM) { $env:DPS_AZURE_RPM = "250" }
if (-not $env:DPS_PARSER_PROCS) { $env:DPS_PARSER_PROCS = "1" }
if (-not $env:DPS_ENV_FILE -and (Test-Path (Join-Path $Root ".env"))) { $env:DPS_ENV_FILE = Join-Path $Root ".env" }
if ($WorkDir -ne "") {
    $env:DPS_WORK_DIR = $WorkDir
} elseif (-not $env:DPS_WORK_DIR -or ($env:DPS_WORK_DIR -eq "./work")) {
    $env:DPS_WORK_DIR = Join-Path $Root "work"
}
New-Item -ItemType Directory -Force -Path $env:DPS_WORK_DIR | Out-Null
$env:PYTHONIOENCODING = "utf-8"

if ($Trace) {
    if (-not $env:DPS_TRACE_ENDPOINT) { $env:DPS_TRACE_ENDPOINT = "http://localhost:6006/v1/traces" }
    try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 ($env:DPS_TRACE_ENDPOINT -replace "/v1/traces$", "/healthz") | Out-Null }
    catch { Write-Host "Phoenix is not answering at $($env:DPS_TRACE_ENDPOINT): start it first (.\scripts\start.ps1 -Mode phoenix)" -ForegroundColor Red; exit 1 }
    Write-Host "Tracing enabled to $($env:DPS_TRACE_ENDPOINT)" -ForegroundColor Green
}

$LocalModes = @("local", "demo", "demo-all")
# local test runs keep each job's engine folder, so the files the job summary lists can be opened afterwards
if (($LocalModes -contains $Mode) -and -not $env:DPS_KEEP_WORKDIR) { $env:DPS_KEEP_WORKDIR = "1" }

$DocArgs = @()
foreach ($d in ($Doc -split ",")) { if ($d.Trim()) { $DocArgs += @("--doc", $d.Trim()) } }

Set-Location $Root
$Fakes = Join-Path $Root "tests\fakes"  # the fake CTS package (development tree only)
if (Test-Path $Fakes) { $env:PYTHONPATH = if ($env:PYTHONPATH) { "$Fakes;$env:PYTHONPATH" } else { $Fakes } }
$FakeDb = Join-Path $env:DPS_WORK_DIR "fake-cts.db"
function Assert-FakeCts {
    if (-not (Test-Path (Join-Path $Root "tests\fakes\fake_cts_api"))) {
        Write-Host "tests/fakes/fake_cts_api/ is not in this copy (the CTS integration copy has no fake CTS). Use -Mode all or -Mode bridge with .env." -ForegroundColor Red
        exit 1
    }
}
$LocalDocRoots = @((Join-Path $Root "docs\samples"), (Join-Path $Root "test-docs"))
function Use-FakeCts {
    Assert-FakeCts
    $env:CTS_DB_URL = "sqlite:///" + ($FakeDb -replace "\\", "/")
    $env:CTS_API_BASE = "http://127.0.0.1:$CtsPort"
    if (-not $env:CTS_API_USER) { $env:CTS_API_USER = "dps-service" }
    if (-not $env:CTS_API_PASSWORD) { $env:CTS_API_PASSWORD = "dps-local" }
    # local tests read documents from this repo's docs\samples and test-docs, whatever .env lists (it may come from
    # another computer); the real-CTS modes never get these folders
    New-Item -ItemType Directory -Force -Path (Join-Path $Root "test-docs") | Out-Null
    $have = @(); if ($env:DPS_ALLOWED_INPUT_ROOTS) { $have = @($env:DPS_ALLOWED_INPUT_ROOTS -split ";" | Where-Object { $_.Trim() }) }
    $env:DPS_ALLOWED_INPUT_ROOTS = (@($LocalDocRoots) + $have | Select-Object -Unique) -join ";"
}
function Test-FakeCtsUp {
    try { $c = New-Object Net.Sockets.TcpClient; $c.Connect("127.0.0.1", $CtsPort); $c.Close(); return $true } catch { return $false }
}
function Resolve-LocalDoc([string]$Path) {
    # the document must sit in an allowed folder: one from anywhere else is copied into test-docs
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { Write-Host "File not found: $Path" -ForegroundColor Red; exit 1 }
    $full = (Resolve-Path -LiteralPath $Path).Path
    foreach ($r in $LocalDocRoots) {
        if ($full.StartsWith($r + "\", [StringComparison]::OrdinalIgnoreCase)) { return $full }
    }
    $dst = Join-Path $Root "test-docs"
    New-Item -ItemType Directory -Force -Path $dst | Out-Null
    $copy = Join-Path $dst (Split-Path $full -Leaf)
    Copy-Item -LiteralPath $full -Destination $copy -Force
    Write-Host "Copied the document to $copy (local tests read from docs\samples or test-docs)" -ForegroundColor Yellow
    return $copy
}

function Test-CoreAssets {
    if (-not (Test-Path (Join-Path $env:DPS_PARSER_HOME "ctsdps\cli.py"))) {
        Write-Host "Frozen Parser V1 missing under $($env:DPS_PARSER_HOME)\ctsdps. Run .\scripts\setup.ps1 first." -ForegroundColor Red
        exit 1
    }
    if (-not (Test-Path (Join-Path $env:DPS_PARSER_MODELS "PP-OCRv6_det_small.onnx"))) {
        Write-Host "PP-OCRv6 models missing under $($env:DPS_PARSER_MODELS). Run .\scripts\setup.ps1 first." -ForegroundColor Red
        exit 1
    }
}

function Set-UnifiedStoreEnv {
    if (-not $env:DPS_DB_DSN -and -not $env:DPS_DB_URL) {
        $defaultSqlite = "sqlite:///" + ((Join-Path $env:DPS_WORK_DIR "dps.db") -replace "\\", "/")
        $env:DPS_DB_DSN = $defaultSqlite
        $env:DPS_DB_URL = $defaultSqlite
    } elseif ($env:DPS_DB_DSN -and -not $env:DPS_DB_URL) {
        $env:DPS_DB_URL = $env:DPS_DB_DSN
    } elseif ($env:DPS_DB_URL -and -not $env:DPS_DB_DSN) {
        $env:DPS_DB_DSN = $env:DPS_DB_URL
    }
}

function Set-BridgeConfig {
    if ($FakeCts) { Use-FakeCts; Write-Host "Using FAKE CTS ($env:CTS_API_BASE, $FakeDb)" -ForegroundColor Yellow }
    foreach ($k in @("CTS_DB_URL", "CTS_API_BASE")) {
        if (-not (Get-Item -Path ("env:" + $k) -ErrorAction SilentlyContinue)) {
            Write-Host "$k is not set: configure it in .env or .dps\cts.env" -ForegroundColor Red; exit 1
        }
    }
    if (-not (($env:CTS_API_USER -and $env:CTS_API_PASSWORD) -or $env:CTS_API_TOKEN)) {
        Write-Host "Set CTS_API_USER and CTS_API_PASSWORD (or CTS_API_TOKEN) in .env or .dps\cts.env" -ForegroundColor Red; exit 1
    }
    Set-UnifiedStoreEnv
    Assert-AzureFilled
    if (-not $env:AZURE_API_BASE -or -not $env:AZURE_API_KEY) {
        Write-Host "NOTE AZURE_API_BASE / AZURE_API_KEY unset (required for live LLM extraction jobs)" -ForegroundColor Yellow
    }
}
function Assert-AzureFilled {
    # a .env made from .env.example still holds "https://<your-resource>...": every AI request would fail with a
    # confusing network error (getaddrinfo failed), so stop here with the fix instead
    if ($env:AZURE_API_BASE -match "[<>]") {
        Write-Host "AZURE_API_BASE in .env is still the example value ($($env:AZURE_API_BASE))." -ForegroundColor Red
        Write-Host "Fill in AZURE_API_BASE, AZURE_API_KEY, AZURE_DEPLOYMENT and AZURE_API_VERSION in $Root\.env, then run again." -ForegroundColor Red
        exit 1
    }
}

$ExitCode = 0
switch ($Mode) {
    "fake-cts" {
        Use-FakeCts
        Write-Host "Fake CTS listening on http://127.0.0.1:$CtsPort (db: $FakeDb). Stop with Ctrl+C." -ForegroundColor Green
        $ExitCode = Invoke-Native $Py @("-m", "fake_cts_api", "serve", "--db", $FakeDb, "--port", "$CtsPort")
    }
    "fake-job" {
        Assert-FakeCts
        if ($File -eq "") { Write-Host "Give the document: -File <path>" -ForegroundColor Red; exit 1 }
        $doc = Resolve-LocalDoc $File
        $ExitCode = Invoke-Native $Py @("-m", "fake_cts_api", "add-job", "--db", $FakeDb, "--file", $doc, "--cp", $Cp, "--type", $JobType)
    }
    "fake-show" {
        Assert-FakeCts
        if ($Job) {
            $ExitCode = Invoke-Native $Py @("-m", "fake_cts_api", "show", "--db", $FakeDb, "--job", $Job)
        } else {
            $ExitCode = Invoke-Native $Py @("-m", "fake_cts_api", "show", "--db", $FakeDb)
        }
    }
    "demo" {
        Test-CoreAssets
        Assert-AzureFilled
        if ($Doc.Count) {
            $demoOut = "out\demo-" + (Get-Date -Format "yyyyMMdd-HHmmss")
            $ExitCode = Invoke-Native $Py (@("scripts\demo.py", $demoOut) + $DocArgs)
        } else {
            $ExitCode = Invoke-Native $Py @("scripts\demo.py", "out\demo")
        }
    }
    "demo-all" {
        Assert-AzureFilled
        Test-CoreAssets
        $ExitCode = Invoke-Native $Py @("scripts\demo.py", "out\demo-all", "--all")
    }
    "check" {
        Test-CoreAssets
        if ($FakeCts) {
            Use-FakeCts
            if (-not (Test-FakeCtsUp)) {
                Write-Host "The fake CTS is not running on port $CtsPort. Start it first in another window: .\scripts\start.ps1 -Mode fake-cts (or use -Mode local)" -ForegroundColor Red
                exit 1
            }
            Write-Host "Checking against the FAKE CTS ($env:CTS_API_BASE)" -ForegroundColor Yellow
        }
        if ($Production) {
            $ExitCode = Invoke-Native $Py @("scripts\check_deploy.py", "--production")
        } else {
            $ExitCode = Invoke-Native $Py @("scripts\check_deploy.py")
        }
    }
    "api" {
        Test-CoreAssets
        if (-not $env:DPS_SERVICE_TOKEN) { Write-Host "Set DPS_SERVICE_TOKEN in .env or .dps\cts.env" -ForegroundColor Red; exit 1 }
        Set-UnifiedStoreEnv
        Write-Host "DPS API starting on http://${ApiHost}:${ApiPort} (store: $env:DPS_DB_DSN). Stop with Ctrl+C." -ForegroundColor Green
        $ExitCode = Invoke-Native $Py @("-m", "uvicorn", "dps.service.api:app", "--host", $ApiHost, "--port", "$ApiPort")
    }
    "local" {
        Test-CoreAssets
        $FakeCts = $true
        # never reuse a fake CTS this run did not start: it may serve another database (its jobs would be unknown
        # there and every save would fail with 404); take the next free port instead
        $wanted = $CtsPort
        while (Test-FakeCtsUp) { $CtsPort++ }
        if ($CtsPort -ne $wanted) {
            Write-Host "Port $wanted is busy (another program or an old fake CTS); this run uses port $CtsPort." -ForegroundColor Yellow
        }
        Set-BridgeConfig
        $fakeProc = Start-Process -FilePath $Py -ArgumentList @("-m", "fake_cts_api", "serve", "--db", $FakeDb, "--port", "$CtsPort") -WorkingDirectory $Root -NoNewWindow -PassThru
        $deadline = (Get-Date).AddSeconds(20)
        while (-not (Test-FakeCtsUp) -and (Get-Date) -lt $deadline -and -not $fakeProc.HasExited) { Start-Sleep -Milliseconds 300 }
        if (-not (Test-FakeCtsUp)) { Write-Host "The fake CTS did not start on port $CtsPort" -ForegroundColor Red; exit 1 }
        try {
            if ($File -ne "") {
                # a job left unfinished in this work folder (an earlier run stopped with Ctrl+C) would run again next
                # to the new one: two reports of the same file at once; say so, so the log is not a surprise
                $left = (& $Py -m fake_cts_api pending --db $FakeDb 2>$null | Select-Object -Last 1)
                if ([int]("0" + $left) -gt 0) {
                    Write-Host "$left earlier job(s) in $env:DPS_WORK_DIR are not finished and will run too. For one job only: stop (Ctrl+C), delete that folder or use a new -WorkDir, and run again." -ForegroundColor Yellow
                }
                $doc = Resolve-LocalDoc $File
                $null = Invoke-Native $Py @("-m", "fake_cts_api", "add-job", "--db", $FakeDb, "--file", $doc, "--cp", $Cp, "--type", $JobType)
            }
            Write-Host ""
            Write-Host "DPS is running locally against the FAKE CTS (http://127.0.0.1:$CtsPort). The log follows below." -ForegroundColor Green
            Write-Host "In another window:  .\scripts\start.ps1 -Mode fake-job -File <document> -JobType ONBOARDING|AMENDMENT|MONITORING"
            Write-Host "Results:            .\scripts\start.ps1 -Mode fake-show      Stop with Ctrl+C (stops the fake CTS too)."
            Write-Host ""
            $ExitCode = Invoke-Native $Py @("-m", "dps.cts.bridge")
        } finally {
            if ($fakeProc -and -not $fakeProc.HasExited) { Stop-Process -Id $fakeProc.Id -Force -ErrorAction SilentlyContinue }
        }
    }
    "bridge" {
        Test-CoreAssets
        Set-BridgeConfig
        Write-Host "DPS bridge running (work folder $env:DPS_WORK_DIR, store: $env:DPS_DB_DSN). Stop with Ctrl+C." -ForegroundColor Green
        $ExitCode = Invoke-Native $Py @("-m", "dps.cts.bridge")
    }
    "all" {
        Test-CoreAssets
        if (-not $env:DPS_SERVICE_TOKEN) { Write-Host "Set DPS_SERVICE_TOKEN in .env or .dps\cts.env" -ForegroundColor Red; exit 1 }
        Set-BridgeConfig
        Write-Host "Starting DPS View API on http://${ApiHost}:${ApiPort} + CTS Bridge (store: $env:DPS_DB_DSN). Ctrl+C stops both." -ForegroundColor Green
        $apiProc = Start-Process -FilePath $Py -ArgumentList @("-m", "uvicorn", "dps.service.api:app", "--host", $ApiHost, "--port", "$ApiPort") -WorkingDirectory $Root -NoNewWindow -PassThru
        try {
            Start-Sleep -Seconds 2
            if ($apiProc.HasExited) {
                Write-Host "DPS View API exited unexpectedly (code $($apiProc.ExitCode))" -ForegroundColor Red
                exit 1
            }
            $ExitCode = Invoke-Native $Py @("-m", "dps.cts.bridge")
        } finally {
            if ($apiProc -and -not $apiProc.HasExited) {
                Get-CimInstance Win32_Process -Filter "ParentProcessId=$($apiProc.Id)" -ErrorAction SilentlyContinue |
                    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
                Stop-Process -Id $apiProc.Id -Force -ErrorAction SilentlyContinue
            }
        }
    }
}
exit $ExitCode
