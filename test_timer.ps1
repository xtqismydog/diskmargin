# Live smoke test. Only the randomly named, one-shot probe is touched.
[CmdletBinding()]
param([string]$Pythonw)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (-not $Pythonw) {
    $Pythonw = Join-Path (Split-Path (Get-Command python.exe -CommandType Application | Select-Object -First 1 -ExpandProperty Source)) 'pythonw.exe'
}
$timer = Join-Path $PSScriptRoot timer.ps1
$probeId = [Guid]::NewGuid().ToString('N')
function Invoke-DiskMarginProbe([string]$Verb, [int]$Seconds=0) {
    $arguments = @('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',$timer,'-Action',$Verb,'-ProbeId',$probeId)
    if ($Seconds) {
        $arguments += @('-Due',[DateTimeOffset]::UtcNow.AddSeconds($Seconds).ToString('o'),'-Pythonw',$Pythonw)
    }
    $json = & powershell.exe @arguments
    $rc = $LASTEXITCODE
    $report = $json | ConvertFrom-Json
    if ($rc -ne 0 -or -not $report.ok) { throw "Probe $Verb failed: $json" }
    if (-not $report.task.EndsWith('-Probe-' + $probeId)) { throw 'Unexpected probe identifier' }
    return $report
}
if ((Invoke-DiskMarginProbe status).exists) { throw 'Probe name already taken' }
try {
    $first = Invoke-DiskMarginProbe arm 6
    if (-not $first.armed -or $first.next -ne $first.due) { throw 'First wake not scheduled' }
    $deadline = [DateTimeOffset]::UtcNow.AddSeconds(24)
    do {
        Start-Sleep -Milliseconds 300
        $candidate = Invoke-DiskMarginProbe status
    } until ($candidate.state -eq 'running' -or [DateTimeOffset]::UtcNow -gt $deadline)
    if ($candidate.state -ne 'running') { throw 'No running probe observed' }
    $second = Invoke-DiskMarginProbe arm 9
    if (-not $second.armed -or $second.next -ne $second.due -or $second.due -eq $first.due) {
        throw 'Could not update a running task'
    }
    $deadline = [DateTimeOffset]::UtcNow.AddSeconds(32)
    do {
        Start-Sleep -Milliseconds 750
        $candidate = Invoke-DiskMarginProbe status
        $finished = (-not $candidate.armed -and $candidate.result -eq 73 -and
                     $candidate.state -eq 'ready' -and $candidate.last -and
                     [DateTimeOffset]$candidate.last -ge [DateTimeOffset]$second.due)
    } until ($finished -or [DateTimeOffset]::UtcNow -gt $deadline)
    if (-not $finished) { throw 'Second wake was not observed' }
} finally {
    if ((Invoke-DiskMarginProbe cancel).exists) { throw 'Probe task was not removed' }
}
[ordered]@{ok=$true; first=$first.due; second=$second.due; last=$candidate.last; result=$candidate.result; removed=$true} | ConvertTo-Json -Compress
