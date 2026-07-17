$ErrorActionPreference = 'Stop'
$project = 'videobrief-browser-e2e'
$compose = @('-p', $project, '-f', 'docker-compose.yml', '-f', 'docker-compose.test.yml')

function Get-FreeTcpPort {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
    $listener.Start()
    try { return ([Net.IPEndPoint]$listener.LocalEndpoint).Port }
    finally { $listener.Stop() }
}

$apiPort = Get-FreeTcpPort
$managementPort = Get-FreeTcpPort
$webPort = Get-FreeTcpPort
$env:VIDEO_BRIEF_TEST_API_PORT = [string]$apiPort
$env:VIDEO_BRIEF_TEST_MANAGEMENT_PORT = [string]$managementPort
$env:VIDEO_BRIEF_TEST_WEB_PORT = [string]$webPort
$env:VIDEO_BRIEF_E2E_BASE_URL = "http://127.0.0.1:$webPort"

try {
    docker compose @compose up --build -d
    if ($LASTEXITCODE -ne 0) { throw 'Browser E2E Compose startup failed' }

    $deadline = (Get-Date).AddMinutes(5)
    do {
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:$managementPort/actuator/health/readiness" -TimeoutSec 3
            if ($health.status -eq 'UP') { break }
        } catch { }
        if ((Get-Date) -ge $deadline) { throw 'Browser E2E API readiness timed out' }
        Start-Sleep -Seconds 2
    } while ($true)

    Push-Location video-brief-web
    try {
        npm run test:e2e
        if ($LASTEXITCODE -ne 0) { throw 'Playwright E2E failed' }
    } finally {
        Pop-Location
    }
} finally {
    docker compose @compose down --volumes --remove-orphans
    Remove-Item Env:VIDEO_BRIEF_TEST_API_PORT -ErrorAction SilentlyContinue
    Remove-Item Env:VIDEO_BRIEF_TEST_MANAGEMENT_PORT -ErrorAction SilentlyContinue
    Remove-Item Env:VIDEO_BRIEF_TEST_WEB_PORT -ErrorAction SilentlyContinue
    Remove-Item Env:VIDEO_BRIEF_E2E_BASE_URL -ErrorAction SilentlyContinue
}
