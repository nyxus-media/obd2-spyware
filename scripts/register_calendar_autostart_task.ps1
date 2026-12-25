$ErrorActionPreference = 'Stop'

$TaskName = 'MazdaFuelCalendarAutostart'
$WorkDir = 'C:\Users\alaph\.gemini\antigravity\scratch\delivery gas notifs'
$PythonwExe = Join-Path $WorkDir '.venv\Scripts\pythonw.exe'

if (-not (Test-Path $PythonwExe)) {
    Write-Error "pythonw.exe not found: $PythonwExe"
    exit 1
}

$nextHour = (Get-Date -Minute 0 -Second 0).AddHours(1)

$action = New-ScheduledTaskAction `
    -Execute $PythonwExe `
    -Argument '-m mazda_fuel_advisor.calendar_autostart' `
    -WorkingDirectory $WorkDir

$trigger = New-ScheduledTaskTrigger `
    -Once `
    -At $nextHour `
    -RepetitionInterval (New-TimeSpan -Hours 1)

# Ensure indefinite repetition (no finite Duration cap)
$trigger.Repetition.Duration = ''
$trigger.Repetition.StopAtDurationEnd = $false

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -Hidden `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5) `
    -MultipleInstances IgnoreNew

$currentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal `
    -UserId $currentUser `
    -LogonType Interactive `
    -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description 'Silently checks Google Calendar hourly and starts mazda-fuel-server if a Shift or Shopping Run is active or starting within 75 minutes.' `
    -Force | Out-Null

$registered = Get-ScheduledTask -TaskName $TaskName
$rep = $registered.Triggers[0].Repetition
Write-Output ("REGISTERED: " + $registered.TaskName + " | State=" + $registered.State + " | Interval=" + $rep.Interval + " | Duration='" + $rep.Duration + "' | StopAtDurationEnd=" + $rep.StopAtDurationEnd)
