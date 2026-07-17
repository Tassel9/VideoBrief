param([switch]$ComposeCheck)

$ErrorActionPreference = 'Stop'

function Require-Secret([string]$Name, [int]$MinimumLength, [string[]]$Forbidden) {
    $value = [Environment]::GetEnvironmentVariable($Name)
    if ([string]::IsNullOrWhiteSpace($value)) {
        throw "$Name is required"
    }
    if ([Text.Encoding]::UTF8.GetByteCount($value) -lt $MinimumLength) {
        throw "$Name must be at least $MinimumLength UTF-8 bytes"
    }
    if ($Forbidden -contains $value.ToLowerInvariant()) {
        throw "$Name uses a forbidden default value"
    }
}

Require-Secret 'VIDEO_BRIEF_MYSQL_ROOT_PASSWORD' 16 @('root', 'password')
Require-Secret 'VIDEO_BRIEF_DB_PASSWORD' 16 @('root', 'videobrief-local-db', 'password')
Require-Secret 'VIDEO_BRIEF_REDIS_PASSWORD' 16 @('videobrief-local-redis', 'password')
Require-Secret 'VIDEO_BRIEF_RABBITMQ_PASSWORD' 16 @('guest', 'videobrief-local-rabbit', 'password')
Require-Secret 'VIDEO_BRIEF_MINIO_SECRET_KEY' 16 @('minioadmin', 'videobrief-local-minio-secret', 'password')
Require-Secret 'VIDEO_BRIEF_JWT_SECRET' 32 @('secret', 'videobrief-local-compose-jwt-secret-change-before-production')

$dbUser = [Environment]::GetEnvironmentVariable('VIDEO_BRIEF_DB_USERNAME')
$rabbitUser = [Environment]::GetEnvironmentVariable('VIDEO_BRIEF_RABBITMQ_USERNAME')
$minioUser = [Environment]::GetEnvironmentVariable('VIDEO_BRIEF_MINIO_ACCESS_KEY')
if ([string]::IsNullOrWhiteSpace($dbUser) -or $dbUser -eq 'root') { throw 'VIDEO_BRIEF_DB_USERNAME must be non-root' }
if ([string]::IsNullOrWhiteSpace($rabbitUser) -or $rabbitUser -eq 'guest') { throw 'VIDEO_BRIEF_RABBITMQ_USERNAME must be non-guest' }
if ([string]::IsNullOrWhiteSpace($minioUser) -or $minioUser -eq 'minioadmin') { throw 'VIDEO_BRIEF_MINIO_ACCESS_KEY must be non-default' }

if ($ComposeCheck) {
    docker compose -f docker-compose.yml -f docker-compose.prod.yml config --quiet
    if ($LASTEXITCODE -ne 0) { throw 'Production Compose validation failed' }
}

Write-Host 'Production secret policy passed.'
