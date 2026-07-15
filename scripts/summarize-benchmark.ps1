param(
    [Parameter(Mandatory = $true)]
    [string]$CsvPath
)

$ErrorActionPreference = "Stop"
$rows = Import-Csv -LiteralPath $CsvPath
$required = "Mode", "DurationMinutes", "ElapsedMs", "Success", "ArtifactHash", "ModelCalls"
foreach ($column in $required) {
    if (-not ($rows | Get-Member -Name $column -MemberType NoteProperty)) {
        throw "Missing CSV column: $column"
    }
}

function Get-Percentile([double[]]$Values, [double]$Percentile) {
    $sorted = @($Values | Sort-Object)
    if ($sorted.Count -eq 0) { return $null }
    $rank = [Math]::Ceiling($Percentile * $sorted.Count) - 1
    return [Math]::Round($sorted[[Math]::Max(0, $rank)], 2)
}

$summary = $rows | Group-Object Mode, DurationMinutes | ForEach-Object {
    $values = @($_.Group | ForEach-Object { [double]$_.ElapsedMs })
    [pscustomobject]@{
        Mode = $_.Group[0].Mode
        DurationMinutes = [int]$_.Group[0].DurationMinutes
        Runs = $_.Count
        P50Ms = Get-Percentile $values 0.50
        P95Ms = Get-Percentile $values 0.95
        SuccessRate = [Math]::Round((@($_.Group | Where-Object Success -eq "true").Count / $_.Count), 4)
    }
}

$recoveryRows = @($rows | Where-Object Mode -eq "recovery")
$recoverySuccess = if ($recoveryRows.Count -eq 0) { $null } else {
    $valid = @($recoveryRows | Where-Object { $_.Success -eq "true" -and $_.ArtifactHash -eq $_.BaselineArtifactHash })
    [Math]::Round($valid.Count / $recoveryRows.Count, 4)
}

$baselineCalls = @($rows | Where-Object Mode -eq "parallel" | ForEach-Object { [double]$_.ModelCalls })
$recoveryCalls = @($recoveryRows | ForEach-Object { [double]$_.ModelCalls })
$callReduction = if ($baselineCalls.Count -eq 0 -or $recoveryCalls.Count -eq 0) { $null } else {
    $baselineAverage = ($baselineCalls | Measure-Object -Average).Average
    $recoveryAverage = ($recoveryCalls | Measure-Object -Average).Average
    if ($baselineAverage -eq 0) { $null } else { [Math]::Round(($baselineAverage - $recoveryAverage) / $baselineAverage, 4) }
}

$summary | Sort-Object DurationMinutes, Mode | Format-Table -AutoSize
[pscustomobject]@{
    RecoverySuccessRate = $recoverySuccess
    DuplicateModelCallReduction = $callReduction
} | Format-List
