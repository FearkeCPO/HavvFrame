#Requires -Version 5.1
<#
.SYNOPSIS
    Fallback per-user installer for HavvFrame from the portable zip (no admin rights).

.DESCRIPTION
    The primary installer is dist\HavvFrame-<version>-setup.exe (Inno Setup: shortcuts,
    uninstall entry, launch after install). Use this script if the Inno installer is
    unavailable: it unpacks the portable zip into %LOCALAPPDATA%\Programs\HavvFrame,
    creates Start Menu + Desktop shortcuts and registers a per-user uninstall entry.

    No admin rights, no system-wide changes. User data in %LOCALAPPDATA%\HavvFrame
    (DB, logs, config) is never touched.

.EXAMPLE
    pwsh -File scripts\install.ps1
    pwsh -File scripts\install.ps1 -ZipPath dist\HavvFrame-0.9.0-beta.1-portable.zip
    pwsh -File scripts\install.ps1 -Uninstall
    pwsh -File scripts\install.ps1 -InstallDir "$env:LOCALAPPDATA\Programs\HavvFrame" -NoLaunch
#>
[CmdletBinding()]
param(
    [string]$Version = '',
    [string]$ZipPath = '',
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\HavvFrame'),
    [switch]$NoDesktopShortcut,
    [switch]$NoStartMenuShortcut,
    [switch]$NoLaunch,
    [switch]$Uninstall,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$AppName = 'HavvFrame'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\HavvFrame'

function Write-Step([string]$m) { Write-Host "[*] $m" -ForegroundColor Cyan }
function Write-Ok([string]$m) { Write-Host "[+] $m" -ForegroundColor Green }
function Stop-Install([string]$m) { throw $m }

function Get-ShortcutPaths {
    $paths = @()
    if (-not $NoStartMenuShortcut) {
        $paths += (Join-Path ([Environment]::GetFolderPath('Programs')) "$AppName.lnk")
    }
    if (-not $NoDesktopShortcut) {
        $paths += (Join-Path ([Environment]::GetFolderPath('Desktop')) "$AppName.lnk")
    }
    return $paths
}

function New-Shortcut([string]$LinkPath, [string]$Target, [string]$WorkDir) {
    $shell = New-Object -ComObject WScript.Shell
    $sc = $shell.CreateShortcut($LinkPath)
    $sc.TargetPath = $Target
    $sc.WorkingDirectory = $WorkDir
    $sc.IconLocation = "$Target,0"
    $sc.Description = "$AppName - Warframe relic reward HUD"
    $sc.Save()
    [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($shell)
}

function Find-Zip([string]$Requested) {
    if ($Requested) {
        if (-not (Test-Path -LiteralPath $Requested)) { Stop-Install "zip not found: $Requested" }
        return (Resolve-Path -LiteralPath $Requested).Path
    }
    $dist = Join-Path $RepoRoot 'dist'
    if ($Version) {
        $candidate = Join-Path $dist "$AppName-$Version-portable.zip"
        if (Test-Path -LiteralPath $candidate) { return $candidate }
        Stop-Install "portable zip not found: $candidate (build it with scripts\release.ps1 or pass -ZipPath)"
    }
    $zips = @(Get-ChildItem -LiteralPath $dist -Filter "$AppName-*-portable.zip" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending)
    if ($zips.Count -eq 0) {
        Stop-Install "no $AppName-*-portable.zip in $dist - build it first (scripts\release.ps1) or pass -ZipPath"
    }
    return $zips[0].FullName
}

if ($Uninstall) {
    Write-Step "Uninstalling $AppName from $InstallDir"
    foreach ($link in (Get-ShortcutPaths)) {
        if (Test-Path -LiteralPath $link) { Remove-Item -LiteralPath $link -Force; Write-Ok "removed shortcut: $link" }
    }
    if (Test-Path -LiteralPath $UninstallKey) { Remove-Item -LiteralPath $UninstallKey -Recurse -Force; Write-Ok 'removed per-user uninstall entry' }
    if (Test-Path -LiteralPath $InstallDir) {
        $running = Get-Process -Name $AppName -ErrorAction SilentlyContinue
        if ($running -and -not $Force) { Stop-Install "$AppName is running. Exit it from the tray menu (Vykhod / Exit) and run -Uninstall again, or pass -Force." }
        if ($running) { $running | Stop-Process -Force }
        $scriptHere = $PSCommandPath -and ($PSCommandPath.StartsWith($InstallDir, [System.StringComparison]::OrdinalIgnoreCase))
        try {
            Remove-Item -LiteralPath $InstallDir -Recurse -Force
            Write-Ok "removed install folder: $InstallDir"
        } catch {
            if ($scriptHere) {
                # The running uninstall script lives inside the folder; let cmd finish the cleanup.
                Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', "timeout /t 2 /nobreak >nul & rmdir /s /q `"$InstallDir`"" -WindowStyle Hidden
                Write-Ok 'cleanup scheduled (the uninstall script removes its own folder in a moment)'
            } else {
                throw
            }
        }
    } else {
        Write-Ok 'install folder already absent'
    }
    Write-Host "User data is kept in $env:LOCALAPPDATA\$AppName (DB, logs, config). Delete that folder manually if you want a clean slate."
    return
}

# ------------------------------------------------------------------- install
$zip = Find-Zip $ZipPath
if (-not $Version) {
    $m = [regex]::Match((Split-Path -Leaf $zip), "$AppName-(\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)\.\d+)?)-portable\.zip")
    if ($m.Success) { $Version = $m.Groups[1].Value } else { $Version = 'unknown' }
}
$running = Get-Process -Name $AppName -ErrorAction SilentlyContinue
if ($running -and -not $Force) {
    Stop-Install "$AppName is running. Exit it from the tray menu first (or pass -Force)."
}
if ($running) { $running | Stop-Process -Force }

Write-Step "Installing $AppName $Version from $zip"
$temp = Join-Path $env:TEMP ("$AppName-install-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $temp | Out-Null
try {
    Expand-Archive -LiteralPath $zip -DestinationPath $temp -Force
    $exeSrc = Join-Path $temp "$AppName.exe"
    if (-not (Test-Path -LiteralPath $exeSrc)) {
        $sub = Get-ChildItem -LiteralPath $temp -Directory | Select-Object -First 1
        if ($sub) { $exeSrc = Join-Path $sub.FullName "$AppName.exe" }
    }
    if (-not (Test-Path -LiteralPath $exeSrc)) { Stop-Install "unexpected zip layout: $AppName.exe not found after extraction" }
    $srcRoot = Split-Path -Parent $exeSrc

    $parent = Split-Path -Parent $InstallDir
    if (-not (Test-Path -LiteralPath $parent)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    if (Test-Path -LiteralPath $InstallDir) {
        Write-Step "replacing existing install: $InstallDir"
        Remove-Item -LiteralPath $InstallDir -Recurse -Force
    }
    New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
    Copy-Item -Path (Join-Path $srcRoot '*') -Destination $InstallDir -Recurse -Force
    Write-Ok "files installed to $InstallDir"

    # copy this script as the per-user uninstaller
    $uninstaller = Join-Path $InstallDir 'uninstall.ps1'
    Copy-Item -LiteralPath $PSCommandPath -Destination $uninstaller -Force

    $exe = Join-Path $InstallDir "$AppName.exe"
    if (-not $NoStartMenuShortcut) {
        $link = Join-Path ([Environment]::GetFolderPath('Programs')) "$AppName.lnk"
        New-Shortcut $link $exe $InstallDir
        Write-Ok "Start Menu shortcut: $link"
    }
    if (-not $NoDesktopShortcut) {
        $link = Join-Path ([Environment]::GetFolderPath('Desktop')) "$AppName.lnk"
        New-Shortcut $link $exe $InstallDir
        Write-Ok "Desktop shortcut: $link"
    }

    # per-user "Apps & features" entry (HKCU only, no admin)
    New-Item -Path $UninstallKey -Force | Out-Null
    $sizeKb = [int]((Get-ChildItem -LiteralPath $InstallDir -Recurse -File | Measure-Object Length -Sum).Sum / 1KB)
    $props = @{
        DisplayName     = "$AppName $Version"
        DisplayVersion  = $Version
        Publisher       = 'HavvFrame contributors'
        InstallLocation = $InstallDir
        DisplayIcon     = $exe
        UninstallString = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$uninstaller`" -Uninstall"
        EstimatedSize   = $sizeKb
        NoModify        = 1
        NoRepair        = 1
    }
    foreach ($k in $props.Keys) {
        $propType = if ($props[$k] -is [int]) { 'DWord' } else { 'String' }
        New-ItemProperty -Path $UninstallKey -Name $k -Value $props[$k] -PropertyType $propType -Force | Out-Null
    }
    Write-Ok 'registered per-user uninstall entry (Settings -> Apps)'

    Write-Host ''
    Write-Ok "$AppName $Version installed to $InstallDir"
    Write-Host "    Uninstall: $uninstaller -Uninstall  (or Settings -> Apps -> $AppName)"
    Write-Host "    User data stays in $env:LOCALAPPDATA\$AppName"
    if (-not $NoLaunch) {
        Start-Process -FilePath $exe -WorkingDirectory $InstallDir
        Write-Ok 'launched HavvFrame (look for the tray icon; closing the window hides it to the tray)'
    }
} finally {
    if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue }
}
