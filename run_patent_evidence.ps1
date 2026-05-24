param(
    [ValidateSet("smoke", "main", "full")]
    [string]$Mode = "main",

    [string]$OutputDir = "results/patent_evidence",

    [string]$PythonExe = "E:\anaconda3\envs\my_env\python.exe",

    [switch]$NoSweeps,

    [switch]$NoPlots,

    [int]$BaselineTimeoutSeconds = 300,

    [int]$MainWorkers = 1,

    [int]$SweepWorkers = 8,

    [switch]$UseCuda,

    [ValidateSet("Idle", "BelowNormal", "Normal")]
    [string]$PriorityClass = "BelowNormal",

    [switch]$Resume
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $PythonExe)) {
    throw "Python executable not found: $PythonExe"
}

$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$ResolvedOutputDir = Join-Path $ProjectRoot $OutputDir
New-Item -ItemType Directory -Force -Path $ResolvedOutputDir | Out-Null

$Stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$BaseLogName = "run_${Mode}"
if ($Resume) {
    $BaseLogName = "run_${Mode}_resume_${Stamp}"
} elseif (Test-Path -LiteralPath (Join-Path $ResolvedOutputDir "run_${Mode}.log")) {
    $BaseLogName = "run_${Mode}_${Stamp}"
}

$LogPath = Join-Path $ResolvedOutputDir "${BaseLogName}.log"
$ErrPath = Join-Path $ResolvedOutputDir "${BaseLogName}.err.log"

$ArgsList = @(
    "_patent_evidence_experiment.py",
    "--mode", $Mode,
    "--output-dir", $OutputDir,
    "--baseline-timeout-s", $BaselineTimeoutSeconds,
    "--main-workers", $MainWorkers,
    "--sweep-workers", $SweepWorkers
)

if (-not $UseCuda) {
    $ArgsList += "--force-cpu"
}
if ($NoSweeps) {
    $ArgsList += "--no-sweeps"
}
if ($NoPlots) {
    $ArgsList += "--no-plots"
}
if ($Resume) {
    $ArgsList += "--resume"
}

$Process = Start-Process `
    -FilePath $PythonExe `
    -ArgumentList $ArgsList `
    -WorkingDirectory $ProjectRoot `
    -RedirectStandardOutput $LogPath `
    -RedirectStandardError $ErrPath `
    -WindowStyle Hidden `
    -PassThru

try {
    $Process.PriorityClass = $PriorityClass
} catch {
    Write-Output "Could not set process priority to ${PriorityClass}: $($_.Exception.Message)"
}

Write-Output "Started patent evidence experiment."
Write-Output "Mode: $Mode"
Write-Output "PID: $($Process.Id)"
Write-Output "Priority: $PriorityClass"
Write-Output "Log: $LogPath"
Write-Output "Error log: $ErrPath"
