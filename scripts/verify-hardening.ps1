$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

function Assert-NativeSuccess([string]$Name) {
    if ($LASTEXITCODE -ne 0) { throw "$Name failed with exit code $LASTEXITCODE" }
}

docker info --format '{{.ServerVersion}}' | Out-Null
Assert-NativeSuccess 'docker info'

$composeVersionText = (docker compose version --short).Trim().TrimStart('v')
Assert-NativeSuccess 'docker compose version'
$composeVersionMatch = [regex]::Match($composeVersionText, '^\d+\.\d+\.\d+')
if (-not $composeVersionMatch.Success) {
    throw "Unable to parse Docker Compose version: $composeVersionText"
}
if ([version]$composeVersionMatch.Value -lt [version]'2.24.4') {
    throw "Docker Compose 2.24.4 or newer is required for !reset/!override; found $composeVersionText"
}

if (-not $env:JAVA_HOME) {
    $bundledJava = 'C:\Program Files\Microsoft\jdk-17.0.18.8-hotspot'
    if (Test-Path -LiteralPath $bundledJava) { $env:JAVA_HOME = $bundledJava }
}
mvn clean test
Assert-NativeSuccess 'Maven test suite'

$requiredSuites = @(
    'video-brief-api\target\surefire-reports\TEST-com.videobrief.api.config.HardeningMigrationIntegrationTest.xml',
    'video-brief-api\target\surefire-reports\TEST-com.videobrief.api.config.ConcurrentTaskIngressIntegrationTest.xml',
    'video-brief-api\target\surefire-reports\TEST-com.videobrief.api.config.UploadCleanupMapperIntegrationTest.xml',
    'video-brief-api\target\surefire-reports\TEST-com.videobrief.api.config.UploadReservationFilterIntegrationTest.xml',
    'video-brief-service\target\surefire-reports\TEST-com.videobrief.service.config.UploadOrphanCleanupIntegrationTest.xml',
    'video-brief-service\target\surefire-reports\TEST-com.videobrief.service.RedisFailureAdmissionIntegrationTest.xml',
    'video-brief-worker\target\surefire-reports\TEST-com.videobrief.worker.integration.InfrastructureRecoveryTest.xml'
)
foreach ($relative in $requiredSuites) {
    $report = Join-Path $repoRoot $relative
    if (-not (Test-Path -LiteralPath $report)) { throw "Required infrastructure suite was not discovered: $relative" }
    [xml]$xml = Get-Content -LiteralPath $report -Raw
    $suite = $xml.testsuite
    if ([int]$suite.tests -le 0) { throw "Infrastructure suite executed no tests: $relative" }
    if ([int]$suite.skipped -ne 0) { throw "Infrastructure suite contains skipped tests: $relative" }
    if ([int]$suite.failures -ne 0 -or [int]$suite.errors -ne 0) {
        throw "Infrastructure suite failed: $relative"
    }
}

Push-Location (Join-Path $repoRoot 'video-brief-web')
try {
    npm ci
    Assert-NativeSuccess 'npm ci'
    npm test
    Assert-NativeSuccess 'frontend unit tests'
    npm run typecheck
    Assert-NativeSuccess 'frontend typecheck'
    npm run build
    Assert-NativeSuccess 'frontend build'
    npx playwright install chromium
    Assert-NativeSuccess 'Playwright Chromium install'
} finally {
    Pop-Location
}

docker compose -f docker-compose.yml config --quiet
Assert-NativeSuccess 'local Compose config'
docker compose -p videobrief-hardening-static -f docker-compose.yml -f docker-compose.test.yml config --quiet
Assert-NativeSuccess 'test Compose config'
docker compose -p videobrief-hardening-perf-static -f docker-compose.yml -f docker-compose.test.yml `
    -f docker-compose.perf.yml config --quiet
Assert-NativeSuccess 'performance Compose config'

$secretNames = @(
    'VIDEO_BRIEF_MYSQL_ROOT_PASSWORD', 'VIDEO_BRIEF_DB_USERNAME', 'VIDEO_BRIEF_DB_PASSWORD',
    'VIDEO_BRIEF_REDIS_PASSWORD', 'VIDEO_BRIEF_RABBITMQ_USERNAME', 'VIDEO_BRIEF_RABBITMQ_PASSWORD',
    'VIDEO_BRIEF_MINIO_ACCESS_KEY', 'VIDEO_BRIEF_MINIO_SECRET_KEY', 'VIDEO_BRIEF_JWT_SECRET'
)
$savedSecrets = @{}
foreach ($name in $secretNames) { $savedSecrets[$name] = [Environment]::GetEnvironmentVariable($name) }
$emptyEnv = [IO.Path]::GetTempFileName()
$negativeError = [IO.Path]::GetTempFileName()
try {
    [IO.File]::WriteAllText($emptyEnv, '')
    foreach ($name in $secretNames) { Remove-Item "Env:$name" -ErrorAction SilentlyContinue }
    $negative = Start-Process -FilePath 'docker' -ArgumentList @(
        'compose', '--env-file', $emptyEnv, '-f', 'docker-compose.yml',
        '-f', 'docker-compose.prod.yml', 'config', '--quiet'
    ) -WorkingDirectory $repoRoot -NoNewWindow -Wait -PassThru -RedirectStandardError $negativeError
    if ($negative.ExitCode -eq 0) { throw 'Production Compose accepted missing required secrets' }

    $env:VIDEO_BRIEF_MYSQL_ROOT_PASSWORD = 'mysql-root-password-2026-strong'
    $env:VIDEO_BRIEF_DB_USERNAME = 'videobrief_app'
    $env:VIDEO_BRIEF_DB_PASSWORD = 'mysql-app-password-2026-strong'
    $env:VIDEO_BRIEF_REDIS_PASSWORD = 'redis-password-2026-strong'
    $env:VIDEO_BRIEF_RABBITMQ_USERNAME = 'videobrief_mq'
    $env:VIDEO_BRIEF_RABBITMQ_PASSWORD = 'rabbit-password-2026-strong'
    $env:VIDEO_BRIEF_MINIO_ACCESS_KEY = 'videobrief_storage'
    $env:VIDEO_BRIEF_MINIO_SECRET_KEY = 'minio-secret-password-2026-strong'
    $env:VIDEO_BRIEF_JWT_SECRET = 'jwt-secret-at-least-thirty-two-bytes-2026'
    & (Join-Path $PSScriptRoot 'validate-production-env.ps1') -ComposeCheck
} finally {
    foreach ($name in $secretNames) {
        $value = $savedSecrets[$name]
        if ($null -eq $value) { Remove-Item "Env:$name" -ErrorAction SilentlyContinue }
        else { [Environment]::SetEnvironmentVariable($name, $value) }
    }
    Remove-Item -LiteralPath $emptyEnv, $negativeError -Force -ErrorAction SilentlyContinue
}

& (Join-Path $PSScriptRoot 'smoke-registration.ps1')
& (Join-Path $PSScriptRoot 'test-browser-e2e.ps1')
Write-Host 'VideoBrief hardening verification passed.'
