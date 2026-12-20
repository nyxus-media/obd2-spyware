$ErrorActionPreference = 'Stop'

$WorkDir = 'C:\Users\alaph\.gemini\antigravity\scratch\delivery gas notifs'
$ExePath = Join-Path $WorkDir '.venv\Scripts\mazda-fuel-server.exe'
$HealthUrl = 'http://127.0.0.1:8742/health'

function Test-ServerHealth {
    try {
        $resp = Invoke-WebRequest -Uri $HealthUrl -UseBasicParsing -TimeoutSec 2
        return ($resp.StatusCode -eq 200)
    } catch {
        return $false
    }
}

if (Test-ServerHealth) {
    Write-Output "ALREADY_RUNNING: $HealthUrl OK"
    exit 0
}

if (-not (Test-Path $ExePath)) {
    Write-Error "Server executable not found: $ExePath"
    exit 1
}

$launchedPid = $null
try {
    $startup = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ ShowWindow = [uint16]0 }
    $res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine = "`"$ExePath`""
        CurrentDirectory = $WorkDir
        ProcessStartupInformation = $startup
    }
    if ($res.ReturnValue -eq 0) {
        $launchedPid = $res.ProcessId
    }
} catch {
    $launchedPid = $null
}

if (-not $launchedPid) {
    $taskName = 'MazdaFuelAdvisorServer'
    $taskCmd = "powershell -NoProfile -WindowStyle Hidden -Command `"Set-Location '$WorkDir'; & '$ExePath'`""
    & schtasks /Create /F /TN $taskName /TR $taskCmd /SC ONCE /ST 00:00 | Out-Null
    & schtasks /Run /TN $taskName | Out-Null
}

for ($i = 0; $i -lt 10; $i++) {
    Start-Sleep -Seconds 1
    if (Test-ServerHealth) {
        $pidSuffix = if ($launchedPid) { " (PID $launchedPid)" } else { "" }
        Write-Output "STARTED: $HealthUrl HTTP 200$pidSuffix"
        exit 0
    }
}

Write-Error "Server failed to respond at $HealthUrl after startup"
exit 1
