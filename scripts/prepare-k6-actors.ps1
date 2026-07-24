param(
    [string]$BaseUrl = 'http://127.0.0.1:19080',
    [int]$Count = 50,
    [Parameter(Mandatory = $true)][string]$OutputPath,
    [string]$FixturePath = 'video-brief-web/e2e/fixtures/minimal-video.mp4.b64'
)

$ErrorActionPreference = 'Stop'
if ($Count -lt 1 -or $Count -gt 99) { throw 'Count must be between 1 and 99' }

$videoPath = Join-Path $env:TEMP 'videobrief-k6-minimal.mp4'
$encoded = (Get-Content -Raw -Encoding UTF8 $FixturePath).Trim()
[IO.File]::WriteAllBytes($videoPath, [Convert]::FromBase64String($encoded))
$md5 = (Get-FileHash -Algorithm MD5 -LiteralPath $videoPath).Hash.ToLowerInvariant()
$password = 'PerfActors123!'
$seed = Get-Date -Format 'HHmmss'
$actors = @()

for ($index = 0; $index -lt $Count; $index++) {
    $phone = '135' + $seed + $index.ToString('00')
    Invoke-RestMethod -Method Post -Uri "$BaseUrl/api/user/send-code?phone=$phone" | Out-Null
    $register = @{ phone = $phone; password = $password; code = '123456' } | ConvertTo-Json -Compress
    Invoke-RestMethod -Method Post -Uri "$BaseUrl/api/user/register" `
        -ContentType 'application/json' -Body $register | Out-Null
    $login = @{ phone = $phone; password = $password } | ConvertTo-Json -Compress
    $tokens = Invoke-RestMethod -Method Post -Uri "$BaseUrl/api/user/login" `
        -ContentType 'application/json' -Body $login
    $token = $tokens.data.accessToken
    if ([string]::IsNullOrWhiteSpace($token)) { throw "Missing token for actor $index" }

    $autoAnalyze = if ($index -eq 0) { 'true' } else { 'false' }
    $uploadJson = & curl.exe -sS -X POST "$BaseUrl/api/videos/upload" `
        -H "Authorization: Bearer $token" `
        -F "file=@$videoPath;type=video/mp4" `
        -F "fileMd5=$md5" -F 'fileName=minimal-video.mp4' `
        -F "autoAnalyze=$autoAnalyze"
    if ($LASTEXITCODE -ne 0) { throw "Upload command failed for actor $index" }
    $upload = $uploadJson | ConvertFrom-Json
    if ($upload.code -ne 200) { throw "Upload API failed for actor ${index}: $uploadJson" }
    $actors += [pscustomobject]@{ token = $token; videoId = [long]$upload.data.userVideoId }
}

$first = $actors[0]
$headers = @{ Authorization = "Bearer $($first.token)" }
$deadline = (Get-Date).AddMinutes(2)
do {
    Start-Sleep -Seconds 1
    $video = Invoke-RestMethod -Uri "$BaseUrl/api/videos/$($first.videoId)" -Headers $headers
    if ($video.data.status -in @('SUCCESS', 'FAILED')) { break }
    if ((Get-Date) -gt $deadline) { throw 'Parse preparation timed out' }
} while ($true)
if ($video.data.status -ne 'SUCCESS') { throw "Parse preparation failed: $($video.data.errorMsg)" }

$parent = Split-Path -Parent $OutputPath
if ($parent) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
[IO.File]::WriteAllText($OutputPath, ($actors | ConvertTo-Json -Compress),
    [Text.UTF8Encoding]::new($false))
Write-Host "Prepared $($actors.Count) actors; firstVideoId=$($first.videoId); parse=SUCCESS"
