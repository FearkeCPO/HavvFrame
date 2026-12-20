#Requires -Version 5.1
<#
.SYNOPSIS
    Build HavvFrame.exe with PyInstaller (onedir) and zip the portable distribution.

.EXAMPLE
    pwsh -File build.ps1
    # -> dist\HavvFrame\HavvFrame.exe
    # -> dist\HavvFrame-<version>-portable.zip
#>
[CmdletBinding()]
param(
    [switch]$NoZip,
    [switch]$SkipTests
)

$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$PyInstaller = Join-Path $Root '.venv\Scripts\pyinstaller.exe'
if (-not (Test-Path $Python)) { throw "venv not found: $Python" }
if (-not (Test-Path $PyInstaller)) { throw "pyinstaller not found: $PyInstaller (pip install -r requirements-dev.txt)" }

Push-Location $Root
try {
    if (-not $SkipTests) {
        Write-Host '[*] running test suite ...'
        & $Python -m pytest -q
        if ($LASTEXITCODE -ne 0) { throw "tests failed (exit $LASTEXITCODE)" }
    }
    if (-not (Test-Path 'assets\havvframe.ico')) {
        Write-Host '[*] generating icon ...'
        & $Python 'tools\make_icon.py' | Out-Host
    }
    Write-Host '[*] running PyInstaller ...'
    & $PyInstaller --noconfirm --clean 'HavvFrame.spec' | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed (exit $LASTEXITCODE)" }
    $Exe = Join-Path $Root 'dist\HavvFrame\HavvFrame.exe'
    if (-not (Test-Path $Exe)) { throw "build output missing: $Exe" }
    Write-Host "[+] built: $Exe"
    # Ship ONLY public docs and sanitised screenshots (never docs/dev raw images with
    # nicknames).  For a full release with PII audit use scripts\release.ps1 instead.
    foreach ($d in 'README.md','LICENSE','CHANGELOG.md','CREDITS.md','THIRD_PARTY.md') {
        $src = Join-Path $Root $d
        if (Test-Path $src) { Copy-Item -LiteralPath $src -Destination (Join-Path $Root "dist\HavvFrame\$d") -Force }
    }
    $publicDocs = 'docs\SAFETY.md','docs\ACCEPTANCE.md','docs\PUBLISHING.md',
                  'docs\screenshots\hud_demo.png','docs\screenshots\hud_live.png','docs\screenshots\main_window.png'
    foreach ($d in $publicDocs) {
        $src = Join-Path $Root $d
        $dst = Join-Path $Root "dist\HavvFrame\$d"
        if (Test-Path $src) {
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dst) | Out-Null
            Copy-Item -LiteralPath $src -Destination $dst -Force
        }
    }
    $staleDev = Join-Path $Root 'dist\HavvFrame\docs\dev'
    if (Test-Path $staleDev) { Remove-Item -LiteralPath $staleDev -Recurse -Force }

    if (-not $NoZip) {
        $Version = (& $Python -c "import sys; sys.path.insert(0,'src'); import havvframe; print(havvframe.__version__)").Trim()
        $Zip = Join-Path $Root "dist\HavvFrame-$Version-portable.zip"
        if (Test-Path $Zip) { Remove-Item -LiteralPath $Zip -Force }
        Write-Host "[*] zipping -> $Zip"
        Compress-Archive -Path (Join-Path $Root 'dist\HavvFrame\*') -DestinationPath $Zip -CompressionLevel Optimal
        Write-Host "[+] zip: $Zip ($([math]::Round((Get-Item $Zip).Length / 1MB, 1)) MB)"
    }
} finally {
    Pop-Location
}
