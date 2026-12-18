# Reproducible runner for the 5-module Long-Video Agentic RAG Benchmark.
# Requirements: JDK 21, Python (torch + tokenizers + cached BAAI/bge-base-zh-v1.5), BENCH_LLM_API_KEY env var.
# Optional: set QDRANT_URL to point at a running Docker Qdrant instance instead of starting qdrant_local.py.
param(
    [string]$LlmBaseUrl = "https://api.deepseek.com/v1",
    [string]$LlmModel = "deepseek-chat",
    [string]$QdrantUrl = "",
    [string]$OutDir = "",
    [string]$Phases = "all"
)

$ErrorActionPreference = "Stop"

if (-not $env:BENCH_LLM_API_KEY) {
    throw "BENCH_LLM_API_KEY environment variable must be set before running."
}

$repo = (Resolve-Path "$PSScriptRoot/../..").Path
$server = Join-Path $repo "server"
if (-not $env:JAVA_HOME -or -not (Test-Path (Join-Path $env:JAVA_HOME "bin\java.exe"))) {
    if (Test-Path "C:\Program Files\Java\jdk-21.0.11\bin\java.exe") {
        $env:JAVA_HOME = "C:\Program Files\Java\jdk-21.0.11"
    }
}

$runId = Get-Date -Format "yyyyMMdd-HHmmss"
if (-not $OutDir) {
    $OutDir = Join-Path $server "target/agentic-rag-bench-$runId"
}
New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
$OutDir = (Resolve-Path $OutDir).Path

$dataset = Join-Path $PSScriptRoot "dataset.json"
python (Join-Path $PSScriptRoot "generate_dataset.py") $dataset

function Get-FreePort {
    $l = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
    $l.Start()
    $p = $l.LocalEndpoint.Port
    $l.Stop()
    return $p
}

$embedPort = Get-FreePort
$embedProc = Start-Process (Get-Command python).Source `
    -ArgumentList "`"$(Join-Path $PSScriptRoot 'embed_server.py')`" --host 127.0.0.1 --port $embedPort" `
    -PassThru -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $OutDir "embed_server.out.log") `
    -RedirectStandardError (Join-Path $OutDir "embed_server.err.log")

$qdrantProc = $null
if (-not $QdrantUrl) {
    $qdrantPort = Get-FreePort
    $QdrantUrl = "http://127.0.0.1:$qdrantPort"
    $qdrantProc = Start-Process (Get-Command python).Source `
        -ArgumentList "`"$(Join-Path $PSScriptRoot 'qdrant_local.py')`" --host 127.0.0.1 --port $qdrantPort" `
        -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $OutDir "qdrant_local.out.log") `
        -RedirectStandardError (Join-Path $OutDir "qdrant_local.err.log")
}

try {
    # Wait for embedding server
    $ready = $false
    for ($i = 0; $i -lt 40; $i++) {
        if ($embedProc.HasExited) { throw "embed_server.py exited early. Check $OutDir/embed_server.err.log" }
        try {
            $r = Invoke-RestMethod "http://127.0.0.1:$embedPort/health" -TimeoutSec 2
            if ($r.status -eq "ready") { $ready = $true; break }
        } catch {}
        Start-Sleep -Milliseconds 500
    }
    if (-not $ready) { throw "Timed out waiting for local BGE embedding server" }

    # Wait for Qdrant server
    $qReady = $false
    for ($i = 0; $i -lt 30; $i++) {
        try {
            $r = Invoke-RestMethod "$QdrantUrl/healthz" -TimeoutSec 2
            $qReady = $true; break
        } catch {}
        Start-Sleep -Milliseconds 300
    }
    if (-not $qReady) { throw "Timed out waiting for Qdrant at $QdrantUrl" }

    Write-Host "Embedding server ready at http://127.0.0.1:$embedPort/v1, Qdrant at $QdrantUrl"

    $mvnw = Join-Path $server "mvnw.cmd"
    $pom = Join-Path $server "pom.xml"
    $embedUrl = "http://127.0.0.1:$embedPort/v1"
    & $mvnw -o -f $pom `
        "-Dagentic.rag.bench=true" `
        "-Dtest=AgenticRagBenchmarkTest" `
        "-Dbench.llm.base-url=$LlmBaseUrl" `
        "-Dbench.llm.model=$LlmModel" `
        "-Dbench.embed.base-url=$embedUrl" `
        "-Dbench.qdrant.url=$QdrantUrl" `
        "-Dbench.dataset=$dataset" `
        "-Dbench.out.dir=$OutDir" `
        "-Dbench.phases=$Phases" `
        test
    if ($LASTEXITCODE -ne 0) {
        throw "AgenticRagBenchmarkTest failed with exit code $LASTEXITCODE"
    }

    python (Join-Path $PSScriptRoot "summarize.py") $OutDir $OutDir | Out-Null
    Write-Host "Benchmark finished. Outputs in: $OutDir"
} finally {
    if ($embedProc -and -not $embedProc.HasExited) { Stop-Process -Id $embedProc.Id -Force -ErrorAction SilentlyContinue }
    if ($qdrantProc -and -not $qdrantProc.HasExited) { Stop-Process -Id $qdrantProc.Id -Force -ErrorAction SilentlyContinue }
}
