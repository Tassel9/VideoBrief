$ErrorActionPreference = 'Stop'
$project = 'videobrief-hardening-test'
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
$apiBase = "http://127.0.0.1:$apiPort"
$managementBase = "http://127.0.0.1:$managementPort"

try {
    docker compose @compose up --build -d
    if ($LASTEXITCODE -ne 0) { throw 'Test Compose startup failed' }

    $deadline = (Get-Date).AddMinutes(5)
    do {
        try {
            $health = Invoke-RestMethod -Uri "$managementBase/actuator/health/readiness" -TimeoutSec 3
            if ($health.status -eq 'UP') { break }
        } catch { }
        if ((Get-Date) -ge $deadline) { throw 'API readiness timed out' }
        Start-Sleep -Seconds 2
    } while ($true)

    $phone = '13900000001'
    $code = Invoke-RestMethod -Method Post -Uri "$apiBase/api/user/send-code?phone=$phone"
    if ($code.data.mockCode -ne '123456') { throw 'Local mock verification code was not returned' }

    $registerBody = @{ phone = $phone; password = 'SmokePass123!'; code = '123456' } | ConvertTo-Json
    $registered = Invoke-RestMethod -Method Post -Uri "$apiBase/api/user/register" `
        -ContentType 'application/json' -Body $registerBody
    if ($registered.code -ne 200) { throw 'Registration failed' }

    $loginBody = @{ phone = $phone; password = 'SmokePass123!' } | ConvertTo-Json
    $tokens = Invoke-RestMethod -Method Post -Uri "$apiBase/api/user/login" `
        -ContentType 'application/json' -Body $loginBody
    if ([string]::IsNullOrWhiteSpace($tokens.data.accessToken) -or
        [string]::IsNullOrWhiteSpace($tokens.data.refreshToken)) {
        throw 'Login did not return both tokens'
    }
    Write-Host 'Registration smoke passed.'
} finally {
    docker compose @compose down --volumes --remove-orphans
    Remove-Item Env:VIDEO_BRIEF_TEST_API_PORT -ErrorAction SilentlyContinue
    Remove-Item Env:VIDEO_BRIEF_TEST_MANAGEMENT_PORT -ErrorAction SilentlyContinue
    Remove-Item Env:VIDEO_BRIEF_TEST_WEB_PORT -ErrorAction SilentlyContinue
}
