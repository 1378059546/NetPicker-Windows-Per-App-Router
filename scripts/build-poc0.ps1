param(
    [string]$Configuration = "Debug"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$driver = Join-Path $root "driver"
$build = Join-Path $root "build\poc0"
New-Item -ItemType Directory -Force -Path $build | Out-Null

$cl = "C:\Program Files (x86)\Microsoft Visual Studio\2019\BuildTools\VC\Tools\MSVC\14.29.30133\bin\Hostx64\x64\cl.exe"
$link = "C:\Program Files (x86)\Microsoft Visual Studio\2019\BuildTools\VC\Tools\MSVC\14.29.30133\bin\Hostx64\x64\link.exe"
$msvc = "C:\Program Files (x86)\Microsoft Visual Studio\2019\BuildTools\VC\Tools\MSVC\14.29.30133"
$kit = "C:\Program Files (x86)\Windows Kits\10"
$kitVer = "10.0.19041.0"
$kitInc = Join-Path $kit "Include\$kitVer"
$wdfInc = Join-Path $kit "Include\wdf\kmdf\1.15"
$kmLib = Join-Path $kit "Lib\$kitVer\km\x64"
$umLib = Join-Path $kit "Lib\$kitVer\um\x64"
$wdfLib = Join-Path $kit "Lib\wdf\kmdf\x64\1.15"
$bin = Join-Path $kit "bin\$kitVer\x64"
$stampinf = Join-Path $bin "stampinf.exe"
$signtool = Join-Path $bin "signtool.exe"
$inf2cat = Join-Path $bin "inf2cat.exe"

if (-not (Test-Path $cl)) { throw "cl.exe not found: $cl" }
if (-not (Test-Path $link)) { throw "link.exe not found: $link" }

$commonIncludes = @(
    "/I$kitInc\km",
    "/I$kitInc\km\crt",
    "/I$kitInc\shared",
    "/I$wdfInc",
    "/I$root\shared"
)

$cflags = @(
    '/nologo','/W4','/WX','/Zi','/Od','/GF','/Gm-',
    '/D_AMD64_','/D_WIN64','/D_KERNEL_MODE=1','/DWINNT=1',
    "/DNTDDI_VERSION=0x0A000008", '/D_WIN32_WINNT=0x0A00',
    '/DKMDF_VERSION_MAJOR=1','/DKMDF_VERSION_MINOR=15',
    '/DNDIS60=1','/DNDIS_SUPPORT_NDIS60=1',
    '/kernel','/GS-','/Gy','/Zp8','/Zc:wchar_t-','/FC','/c',
    '/wd4201','/wd4324'
)

Write-Host "== Compiling driver.c =="
& $cl @cflags @commonIncludes (Join-Path $driver 'driver.c') "/Fo$build\driver.obj"
if ($LASTEXITCODE -ne 0) { throw "compile driver.c failed ($LASTEXITCODE)" }

Write-Host "== Compiling callout.c =="
& $cl @cflags @commonIncludes (Join-Path $driver 'callout.c') "/Fo$build\callout.obj"
if ($LASTEXITCODE -ne 0) { throw "compile callout.c failed ($LASTEXITCODE)" }

$sys = Join-Path $build "NetPickerWfp.sys"
Write-Host "== Linking $sys =="
$linkArgs = @(
    '/nologo','/DRIVER','/SUBSYSTEM:NATIVE','/ENTRY:FxDriverEntry',
    "/OUT:$sys",
    '/NODEFAULTLIB',
    "/LIBPATH:$kmLib",
    "/LIBPATH:$wdfLib",
    "$build\driver.obj",
    "$build\callout.obj",
    'BufferOverflowFastFailK.lib',
    'ntoskrnl.lib',
    'hal.lib',
    'wmilib.lib',
    'wdmsec.lib',
    'WdfDriverEntry.lib',
    'WdfLdr.lib',
    'fwpkclnt.lib',
    'ndis.lib'
)
& $link @linkArgs
if ($LASTEXITCODE -ne 0) { throw "link failed ($LASTEXITCODE)" }

# Copy/package INF
$infSrc = Join-Path $driver 'NetPickerWfp.inf'
$infDst = Join-Path $build 'NetPickerWfp.inf'
Copy-Item $infSrc $infDst -Force

if (Test-Path $stampinf) {
    Write-Host "== Stampinf =="
    & $stampinf -f $infDst -d 12/11/2026 -v 0.1.0.0 -a amd64 -k 1.15
    if ($LASTEXITCODE -ne 0) { Write-Warning "stampinf failed ($LASTEXITCODE); continuing with un-stamped inf" }
} else {
    Write-Warning "stampinf not found at $stampinf"
}

# Create/sign a local test cert if needed (test signing mode is expected on target)
$certName = "NetPickerWfpTestCert"
$cert = Get-ChildItem Cert:\CurrentUser\My | Where-Object { $_.Subject -eq "CN=$certName" } | Select-Object -First 1
if (-not $cert) {
    Write-Host "== Creating local test certificate =="
    $cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject "CN=$certName" -CertStoreLocation Cert:\CurrentUser\My
}
Write-Host "Using cert: $($cert.Thumbprint) $($cert.Subject)"

if (Test-Path $signtool) {
    Write-Host "== Signing SYS =="
    & $signtool sign /fd SHA256 /sha1 $cert.Thumbprint $sys
    if ($LASTEXITCODE -ne 0) { throw "signtool sign sys failed ($LASTEXITCODE)" }
} else {
    throw "signtool not found at $signtool"
}

# inf2cat (best effort - may fail without full driver package layout, not required for sc create test)
if (Test-Path $inf2cat) {
    Write-Host "== Inf2Cat (best effort) =="
    & $inf2cat /driver:$build /os:10_X64 /uselocaltime 2>&1 | Select-Object -Last 20
    if ($LASTEXITCODE -ne 0) { Write-Warning "inf2cat failed ($LASTEXITCODE). SYS is signed; local test install may still work via sc.exe." }
}

# Sign cat if produced
$cat = Join-Path $build 'netpickerwfp.cat'
if (Test-Path $cat) {
    Write-Host "== Signing CAT =="
    & $signtool sign /fd SHA256 /sha1 $cert.Thumbprint $cat
    if ($LASTEXITCODE -ne 0) { Write-Warning "signtool sign cat failed ($LASTEXITCODE)" }
}

Write-Host "== Build output =="
Get-ChildItem $build | Select-Object Name,Length,LastWriteTime | Format-Table -AutoSize
Write-Host "DONE"