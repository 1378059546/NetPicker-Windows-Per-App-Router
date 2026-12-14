$ErrorActionPreference = "Continue"
$svc = Get-Service -Name "NetPickerWfp" -ErrorAction SilentlyContinue
if ($svc) {
    Write-Host "Stopping NetPickerWfp..."
    & sc.exe stop NetPickerWfp | Out-Host
    Start-Sleep -Seconds 1
    Write-Host "Deleting NetPickerWfp service..."
    & sc.exe delete NetPickerWfp | Out-Host
} else {
    Write-Host "NetPickerWfp service not found."
}

# Best-effort: remove oem driver package (user may need to pick correct oem#.inf)
Write-Host "If needed, remove the driver package manually:"
Write-Host "  pnputil /enum-drivers | findstr NetPickerWfp"
Write-Host "  pnputil /delete-driver oemXX.inf /uninstall /force"