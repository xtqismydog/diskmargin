# Single, on-demand Windows timer for DiskMargin. The controller decides when
# to request the next wake-up. No resident service, password or elevated task.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidateSet('arm','status','cancel')][string]$Action,
    [string]$Due,
    [string]$Pythonw,
    [ValidatePattern('^[a-f0-9]{32}$')][string]$ProbeId
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

function Format-DiskMarginUtc([DateTimeOffset]$Value) {
    return $Value.UtcDateTime.ToString('yyyy-MM-ddTHH:mm:ssZ', [Globalization.CultureInfo]::InvariantCulture)
}

function Convert-DiskMarginLocalTime([DateTime]$Value) {
    # Task Scheduler uses a local Automation date, including zero-date
    # placeholders for tasks that have not yet run.
    if ($Value.Year -lt 2000) { return $null }
    return Format-DiskMarginUtc ([DateTimeOffset]$Value)
}

function Get-DiskMarginOwnedTask {
    try {
        $t = $folder.GetTask($name)
    } catch {
        if ($_.Exception.GetBaseException().HResult -eq -2147024894) { return $null }
        throw
    }
    $def = $t.Definition
    if ($def.RegistrationInfo.Source -ne $source -or
        $def.Principal.LogonType -ne 3 -or $def.Principal.RunLevel -ne 0 -or
        $def.Actions.Count -ne 1 -or $def.Triggers.Count -ne 1 -or
        $def.Triggers.Item(1).Type -ne 1 -or $def.Actions.Item(1).Type -ne 0 -or
        $def.Actions.Item(1).Arguments -ne $arguments -or
        $def.Actions.Item(1).WorkingDirectory -ne $PSScriptRoot -or
        [IO.Path]::GetFileName($def.Actions.Item(1).Path) -ne 'pythonw.exe') {
        throw 'Unrecognized task with matching name. No change made.'
    }
    return $t
}

function Get-DiskMarginState {
    $task = Get-DiskMarginOwnedTask
    $out = [ordered]@{
        ok=$true; task=$name; exists=$false; armed=$false; state='absent'
        due=$null; next=$null; last=$null; result=$null
    }
    if ($null -ne $task) {
        $out.exists = $true
        $out.state = @('unknown','disabled','queued','ready','running')[[int]$task.State]
        $trigger = $task.Definition.Triggers.Item(1)
        $out.due = Format-DiskMarginUtc ([DateTimeOffset]::Parse($trigger.StartBoundary, [Globalization.CultureInfo]::InvariantCulture))
        $out.next = Convert-DiskMarginLocalTime $task.NextRunTime
        $out.last = Convert-DiskMarginLocalTime $task.LastRunTime
        $out.result = [int64]$task.LastTaskResult
        $out.armed = $task.Enabled -and $trigger.Enabled -and ($null -ne $out.next)
    }
    return $out
}

try {
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $name = 'DiskMargin-Local-' + $sid
    $source = 'DiskMargin.Local.v1:' + $sid
    $worker = Join-Path $PSScriptRoot 'personal.py'
    $arguments = '-B -S -X utf8 "' + $worker + '" wake'
    if ($ProbeId) {
        # No file access, no user-supplied command. A distinctive exit code
        # proves this probe was actually invoked by the scheduler.
        $name += '-Probe-' + $ProbeId
        $source += '.Probe.' + $ProbeId
        $arguments = '-B -S -X utf8 -c "import sys,time; time.sleep(5); sys.exit(73)"'
    }
    $service = New-Object -ComObject 'Schedule.Service'
    $service.Connect()
    $folder = $service.GetFolder('\')
    if ($Action -eq 'arm') {
        if (-not $ProbeId -and -not [IO.File]::Exists($worker)) { throw 'Missing personal.py' }
        if ($Pythonw -notmatch '^[A-Za-z]:[\\/]' -or [IO.Path]::GetFileName($Pythonw) -ne 'pythonw.exe' -or -not [IO.File]::Exists($Pythonw)) {
            throw 'Pass the absolute path to a local pythonw.exe'
        }
        if ($Due -notmatch '(Z|[+-][0-9]{2}:[0-9]{2})$') { throw 'Due must include its time zone' }
        $when = [DateTimeOffset]::Parse($Due, [Globalization.CultureInfo]::InvariantCulture)
        if ($when -le [DateTimeOffset]::UtcNow.AddSeconds(1)) { throw 'Due must be in the future' }
        if ($when.Ticks % [TimeSpan]::TicksPerSecond) {
            $when = $when.AddTicks([TimeSpan]::TicksPerSecond - ($when.Ticks % [TimeSpan]::TicksPerSecond))
        }
        $d = $service.NewTask(0)
        $d.RegistrationInfo.Source = $source
        $d.RegistrationInfo.Author = [Security.Principal.WindowsIdentity]::GetCurrent().Name
        $d.RegistrationInfo.Description = 'DiskMargin: one local read-only project review. No file deletion.'
        $d.Principal.UserId = $sid
        $d.Principal.LogonType = 3
        $d.Principal.RunLevel = 0
        $d.Settings.Enabled = $true
        $d.Settings.AllowDemandStart = $false
        $d.Settings.StartWhenAvailable = $true
        $d.Settings.DisallowStartIfOnBatteries = $false
        $d.Settings.StopIfGoingOnBatteries = $false
        $d.Settings.WakeToRun = $false
        $d.Settings.MultipleInstances = 2
        $d.Settings.ExecutionTimeLimit = 'PT2H'
        $d.Settings.DeleteExpiredTaskAfter = 'PT1H'
        $tr = $d.Triggers.Create(1)
        $tr.StartBoundary = Format-DiskMarginUtc $when
        $tr.EndBoundary = Format-DiskMarginUtc $when.AddDays(30)
        $tr.Enabled = $true
        $a = $d.Actions.Create(0)
        $a.Path = [IO.Path]::GetFullPath($Pythonw)
        $a.WorkingDirectory = $PSScriptRoot
        $a.Arguments = $arguments
        # TASK_CREATE (2) fails closed if another owner wins a creation race.
        # TASK_UPDATE (4) only after checking the current registered definition.
        $mode = if ($null -eq (Get-DiskMarginOwnedTask)) {2} else {4}
        [void]$folder.RegisterTaskDefinition($name, $d, $mode, $sid, $null, 3, $null)
    } elseif ($Action -eq 'cancel') {
        if ($null -ne (Get-DiskMarginOwnedTask)) { $folder.DeleteTask($name, 0) }
    }
    $report = Get-DiskMarginState
    if ($Action -eq 'arm' -and $report.due -ne (Format-DiskMarginUtc $when)) { throw 'Wake-up time readback failed' }
    if ($Action -eq 'cancel' -and $report.exists) { throw 'Task still exists' }
    [Console]::WriteLine(($report | ConvertTo-Json -Compress))
    exit 0
} catch {
    [Console]::WriteLine((@{ok=$false; error=$_.Exception.Message; line=$_.InvocationInfo.ScriptLineNumber} | ConvertTo-Json -Compress))
    exit 1
}
