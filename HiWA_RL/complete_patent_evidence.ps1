param(
    [ValidateSet("smoke", "main", "full")]
    [string]$MainMode = "main",

    [string]$MainOutputDir = "results/patent_evidence",

    [string]$SimpleOutputDir = "results/patent_evidence_simple",

    [int]$SimplePairs = 3,

    [int]$SimpleSeeds = 2,

    [string]$SimpleWindSpeeds = "0,2,4,6",

    [string]$SimpleWindDirs = "90",

    [string]$PythonExe = "E:\anaconda3\envs\my_env\python.exe",

    [int]$PollSeconds = 300,

    [int]$StaleMinutes = 120,

    [switch]$AutoResumeMain,

    [int]$MaxAutoResumes = 3,

    [int]$BaselineTimeoutSeconds = 300,

    [int]$MainWorkers = 1,

    [int]$SweepWorkers = 8,

    [switch]$UseCuda,

    [ValidateSet("Idle", "BelowNormal", "Normal")]
    [string]$PriorityClass = "BelowNormal",

    [switch]$NoWait,

    [switch]$SkipSimple
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $PythonExe)) {
    throw "Python executable not found: $PythonExe"
}

$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$MainDir = Join-Path $ProjectRoot $MainOutputDir
$SimpleDir = Join-Path $ProjectRoot $SimpleOutputDir

function Invoke-Step {
    param(
        [string]$Label,
        [string[]]$ArgsList
    )

    Write-Output ""
    Write-Output "== $Label =="
    & $PythonExe @ArgsList
    if ($LASTEXITCODE -ne 0) {
        throw "$Label failed with exit code $LASTEXITCODE"
    }
}

function Get-LatestMainLog {
    Get-ChildItem -LiteralPath $MainDir -Filter "run_main*.log" -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
}

function Get-LatestMainErrLog {
    Get-ChildItem -LiteralPath $MainDir -Filter "run_main*.err.log" -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending |
        Select-Object -First 1
}

function Test-MainRunDone {
    $latestLog = Get-LatestMainLog
    if (-not $latestLog) {
        return $false
    }
    $tail = Get-Content -LiteralPath $latestLog.FullName -Tail 40
    return ($tail -contains "Done.")
}

function Get-LastNonEmptyLine {
    param([string]$Path)
    $lines = Get-Content -LiteralPath $Path -Tail 20
    for ($i = $lines.Count - 1; $i -ge 0; $i--) {
        if (-not [string]::IsNullOrWhiteSpace($lines[$i])) {
            return $lines[$i]
        }
    }
    return ""
}

function Test-MainProcessRunning {
    $needle = "_patent_evidence_experiment.py"
    $procs = Get-CimInstance Win32_Process -Filter "name = 'python.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            $_.CommandLine -like "*$needle*" -and
            $_.CommandLine -like "*--mode main*" -and
            $_.CommandLine -like "*--output-dir*" -and
            $_.CommandLine -like "*$MainOutputDir*"
        }
    return [bool]$procs
}

function Start-MainResume {
    $stamp = Get-Date -Format "yyyyMMdd_HHmmss"
    $logPath = Join-Path $MainDir "run_main_autoresume_${stamp}.log"
    $errPath = Join-Path $MainDir "run_main_autoresume_${stamp}.err.log"
    $argsList = @(
        "_patent_evidence_experiment.py",
        "--mode", "main",
        "--output-dir", $MainOutputDir,
        "--baseline-timeout-s", $BaselineTimeoutSeconds,
        "--main-workers", $MainWorkers,
        "--sweep-workers", $SweepWorkers,
        "--resume"
    )
    if (-not $UseCuda) {
        $argsList += "--force-cpu"
    }
    $process = Start-Process `
        -FilePath $PythonExe `
        -ArgumentList $argsList `
        -WorkingDirectory $ProjectRoot `
        -RedirectStandardOutput $logPath `
        -RedirectStandardError $errPath `
        -WindowStyle Hidden `
        -PassThru
    try {
        $process.PriorityClass = $PriorityClass
    } catch {
        Write-Output "Could not set process priority to ${PriorityClass}: $($_.Exception.Message)"
    }
    Write-Output "Started autoresume main evidence run. PID=$($process.Id); log=$logPath; err=$errPath"
}

if (-not $NoWait) {
    $autoResumeCount = 0
    Write-Output "Waiting for main evidence run to finish: latest run_main*.log contains Done."
    while (-not (Test-MainRunDone)) {
        $latestErr = Get-LatestMainErrLog
        if ($latestErr -and $latestErr.Length -gt 0) {
            Write-Output "Main run error log is non-empty: $($latestErr.FullName)"
            Get-Content -LiteralPath $latestErr.FullName -Tail 40
            throw "Main evidence run produced stderr; inspect the error log before continuing."
        }

        $latestLog = Get-LatestMainLog
        if ($latestLog) {
            $ageMinutes = ((Get-Date) - $latestLog.LastWriteTime).TotalMinutes
            if ($ageMinutes -gt $StaleMinutes) {
                Write-Output "Main run log has not changed for $([math]::Round($ageMinutes, 1)) minutes: $($latestLog.FullName)"
                Get-Content -LiteralPath $latestLog.FullName -Tail 40
                if ($AutoResumeMain -and $autoResumeCount -lt $MaxAutoResumes -and -not (Test-MainProcessRunning)) {
                    $autoResumeCount += 1
                    Write-Output "No matching main python process found; autoresume attempt $autoResumeCount/$MaxAutoResumes."
                    Start-MainResume
                    Start-Sleep -Seconds $PollSeconds
                    continue
                }
                throw "Main evidence run appears stale; inspect the log or resume the run before continuing."
            }
            $tail = Get-LastNonEmptyLine -Path $latestLog.FullName
            Write-Output "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') waiting; log_age_min=$([math]::Round($ageMinutes, 1)); latest: $tail"
        } else {
            Write-Output "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') waiting; no main log yet"
        }
        Start-Sleep -Seconds $PollSeconds
    }
}

Invoke-Step "Postprocess main evidence" @(
    "_patent_evidence_postprocess.py",
    "--mode", $MainMode,
    "--output-dir", $MainOutputDir
)

Invoke-Step "Status main evidence" @(
    "_patent_evidence_status.py",
    "--output-dir", $MainOutputDir
)

if (-not $SkipSimple) {
    $simpleArgs = @(
        "_patent_evidence_experiment.py",
        "--mode", "full",
        "--scenarios", "1,2",
        "--simple-pairs", $SimplePairs,
        "--n-seeds", $SimpleSeeds,
        "--wind-speeds", $SimpleWindSpeeds,
        "--wind-dirs", $SimpleWindDirs,
        "--output-dir", $SimpleOutputDir,
        "--main-workers", $MainWorkers,
        "--no-sweeps"
    )
    if (-not $UseCuda) {
        $simpleArgs += "--force-cpu"
    }

    Invoke-Step "Run S1/S2 simple-scene supplement" $simpleArgs

    Invoke-Step "Status S1/S2 supplement" @(
        "_patent_evidence_status.py",
        "--output-dir", $SimpleOutputDir,
        "--no-sweeps-expected"
    )
}

Write-Output ""
Write-Output "Patent evidence completion workflow finished."
