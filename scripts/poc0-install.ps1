param(
    [string]$Config = "Debug",
    [string]$Platform = "x64"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$driverDir = Join-Path $root "driver\$Platform\$Config\NetPickerWfp"
if (-not (Test-Path $driverDir)) {
    $driverDir = Join-Path $root "driver\$Platform\$Config"
}
$inf = Join-Path $driverDir "NetPickerWfp.inf"
$sys = Join-Path $driverDir "NetPickerWfp.sys"

if (-not (Test-Path $inf)) { throw "INF not found: $inf (build the driver first)" }
if (-not (Test-Path $sys)) { throw "SYS not found: $sys (build the driver first)" }

Write-Host "Installing NetPickerWfp from $driverDir"
Write-Host "NOTE: PoC requires test signing / appropriate signing for your machine."

# Copy to driver store and create service (legacy install for PoC)
& pnputil /add-driver $inf /install
if ($LASTEXITCODE -ne 0) { throw "pnputil failed ($LASTEXITCODE)" }

# Create/start kernel service if needed
$svc = Get-Service -Name "NetPickerWfp" -ErrorAction SilentlyContinue
if (-not $svc) {
    Write-Host "Service not auto-created by pnputil; using sc.exe create as fallback."
    & sc.exe create NetPickerWfp type= kernel start= demand binPath= $sys
    if ($LASTEXITCODE -ne 0) { throw "sc.exe create failed ($LASTEXITCODE)" }
}

& sc.exe start NetPickerWfp
if ($LASTEXITCODE -ne 0) {
    Write-Warning "sc.exe start returned $LASTEXITCODE. Check: test signing, signature, BFE service, and DebugView/WinDbg logs."
} else {
    Write-Host "NetPickerWfp started."
}