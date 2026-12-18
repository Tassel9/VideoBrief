# PowerShell 7.3+, Java 21, Maven, Python with the packages listed in the report, Docker Desktop.
param([string]$Libraries, [string]$ApkMirror)
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true
$repo = (Resolve-Path "$PSScriptRoot/../..").Path
$server = Join-Path $repo "server"
$id = [guid]::NewGuid().ToString("N").Substring(0, 10)
$work = (New-Item -ItemType Directory -Path "$server/target/preprocess-$id" -Force).FullName
if (!$Libraries) {
    $Libraries = "$work/dependencies"
    mvn -q -f "$server/pom.xml" -DskipTests compile dependency:copy-dependencies "-DoutputDirectory=$Libraries"
}
$Libraries = (Resolve-Path $Libraries).Path
$classes = (Resolve-Path "$server/target/classes").Path
python "$PSScriptRoot/fixtures.py" "$work/inputs"
python "$PSScriptRoot/fixtures.py" "$work/inputs" --ui
python "$PSScriptRoot/prepare.py" $work $Libraries

$probe = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
$probe.Start()
$port = $probe.LocalEndpoint.Port
$probe.Stop()
$endpoint = "http://host.docker.internal:$port/asr"
$command = '"{0}" --port {1}' -f "$PSScriptRoot/asr.py", $port
$asr = Start-Process (Get-Command python).Source -ArgumentList $command -PassThru -WindowStyle Hidden -RedirectStandardError "$work/asr.log"
$name = "dovideo-preprocess-$id"
$started = $false
try {
    $ready = $false
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        if ($asr.HasExited) { throw "ASR startup failed. See $work/asr.log" }
        try { $ready = (Invoke-RestMethod "http://127.0.0.1:$port" -TimeoutSec 2) -eq "ready" } catch { }
        if ($ready) { break }
        Start-Sleep -Milliseconds 500
    }
    if (!$ready) { throw "Timed out starting local ASR" }
    $mounts = @("--mount", "type=bind,source=$work,target=/bench",
                "--mount", "type=bind,source=$classes,target=/classes,readonly",
                "--mount", "type=bind,source=$Libraries,target=/libj,readonly")
    if ($ApkMirror) { $mounts += @("--mount", "type=bind,source=$((Resolve-Path $ApkMirror).Path),target=/apk,readonly") }
    docker run --detach --name $name --cpus 4 --memory 3g @mounts --entrypoint sh redis:7.2-alpine -c "sleep 86400"
    $started = $true
    $apkArgs = @()
    if ($ApkMirror) { $apkArgs = @("--no-network", "--repositories-file", "/dev/null", "--repository", "/apk/main", "--repository", "/apk/community") }
    docker exec $name apk @apkArgs add ffmpeg tesseract-ocr tesseract-ocr-data-chi_sim tesseract-ocr-data-eng openjdk21-jre
    docker exec $name chmod +x /bench/ocr-time
    $javaArgs = @("-Djava.awt.headless=true", "-cp", "/bench/build:/classes:/libj/*", "Replay", $endpoint)
    docker exec $name java @javaArgs
    docker exec $name java @javaArgs --ui
    $filter = 'select=eq(n\,0)+gt(scene\,0.35)+gte(t-prev_selected_t\,30),showinfo'
    docker exec $name sh -c 'ffmpeg -i /bench/inputs/ui.mp4 -vf "$1" -vsync vfr -f null - > /bench/ui-showinfo.log 2>&1' sh $filter
    $times = @(Select-String -LiteralPath "$work/ui-showinfo.log" -Pattern 'pts_time:([0-9.]+)' | ForEach-Object {
        [double]::Parse($_.Matches[0].Groups[1].Value, [Globalization.CultureInfo]::InvariantCulture)
    })
    ConvertTo-Json -InputObject $times | Set-Content "$work/ui-timestamps.json" -Encoding utf8
    Copy-Item "$work/inputs/events.json", "$work/inputs/ui-events.json" -Destination $work
    python "$PSScriptRoot/summarize.py" $work $work
    Write-Output "Results: $work"
} finally {
    if ($started) { docker rm -f $name | Out-Null }
    if (!$asr.HasExited) { $asr.Kill() }
}

