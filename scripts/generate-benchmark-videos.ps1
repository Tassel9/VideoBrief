param(
    [string]$OutputDirectory = "temp/benchmarks",
    [int[]]$DurationsMinutes = @(10, 30, 60),
    [string]$WorkerImage = "videobrief-worker"
)

$ErrorActionPreference = "Stop"
$output = New-Item -ItemType Directory -Force -Path $OutputDirectory
$outputPath = $output.FullName

foreach ($minutes in $DurationsMinutes) {
    if ($minutes -le 0) {
        throw "Duration must be positive: $minutes"
    }
    $seconds = $minutes * 60
    $name = "videobrief-${minutes}m.mp4"
    Write-Host "Generating $name"
    docker run --rm `
        --volume "${outputPath}:/out" `
        --entrypoint ffmpeg `
        $WorkerImage `
        -hide_banner -loglevel error -y `
        -f lavfi -i "testsrc2=size=640x360:rate=1:duration=$seconds" `
        -f lavfi -i "sine=frequency=880:sample_rate=16000:duration=$seconds" `
        -c:v mpeg4 -q:v 12 -c:a aac -b:a 48k -shortest "/out/$name"
    if ($LASTEXITCODE -ne 0) {
        throw "FFmpeg failed for $name"
    }
}

Get-ChildItem -LiteralPath $outputPath -Filter "videobrief-*m.mp4" |
    Select-Object Name, Length, @{Name = "Md5"; Expression = { (Get-FileHash -Algorithm MD5 $_.FullName).Hash.ToLowerInvariant() } }
