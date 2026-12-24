#Requires -Version 5.1
<#
.SYNOPSIS
    Build and package a HavvFrame release: version bump, PII audit, tests,
    PyInstaller onedir build, clean staging, portable zip, SHA256, Inno Setup installer.

.DESCRIPTION
    Run from anywhere:
        powershell -NoProfile -ExecutionPolicy Bypass -File scripts\release.ps1 -Version 0.1.1
        powershell -NoProfile -ExecutionPolicy Bypass -File scripts\release.ps1 -Version 0.9.0-beta.1

    Steps:
      1. -Version X.Y.Z or X.Y.Z-beta.N (also -alpha.N / -rc.N; default: current
         havvframe.__version__) -> updates src\havvframe\__init__.py with the version
         as given and pyproject.toml with its PEP 440 form (0.9.0-beta.1 -> 0.9.0b1)
         unless -NoBump. Inno's numeric version is the base X.Y.Z + ".0" (0.9.0.0).
      2. PII/fixture audit: scripts\sanitize_fixtures.py --check + scripts\check_release.py.
      3. Full pytest (.venv) unless -SkipTests.
      4. PyInstaller (HavvFrame.spec) unless -SkipBuild -> dist\HavvFrame\.
      5. Clean staging in build\release_stage\HavvFrame: the onedir build plus ONLY
         public docs/screenshots (docs\dev, research, live, tests are removed and
         never shipped); audit of the staging folder.
      6. Portable zip dist\HavvFrame-<version>-portable.zip (unless -SkipZip).
      7. Inno Setup -> dist\HavvFrame-<version>-setup.exe (unless -SkipInstaller;
         needs ISCC.exe from "winget install --id JRSoftware.InnoSetup -e").
      8. dist\SHA256SUMS.txt + printed summary.

    Does NOT commit, tag or push anything.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\release.ps1 -Version 0.1.1
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\release.ps1 -Version 0.9.0-beta.1
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\release.ps1 -ChecksOnly
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\release.ps1 -SkipTests -SkipBuild -SkipInstaller   # re-stage + zip existing build
#>
[CmdletBinding()]
param(
    [string]$Version,
    [switch]$SkipTests,
    [switch]$SkipBuild,
    [switch]$SkipZip,
    [switch]$SkipInstaller,
    [switch]$NoBump,
    [switch]$AllowDirty,
    [switch]$ChecksOnly
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root '.venv\Scripts\python.exe'
$PyInstaller = Join-Path $Root '.venv\Scripts\pyinstaller.exe'
$Dist = Join-Path $Root 'dist'
$StageRoot = Join-Path $Root 'build\release_stage'
$Stage = Join-Path $StageRoot 'HavvFrame'

function Write-Step([string]$Message) { Write-Host "[*] $Message" -ForegroundColor Cyan }
function Write-Ok([string]$Message) { Write-Host "[+] $Message" -ForegroundColor Green }
function Stop-Release([string]$Message) { throw $Message }

function Write-Utf8NoBom([string]$Path, [string]$Text) {
    [System.IO.File]::WriteAllText($Path, $Text, (New-Object System.Text.UTF8Encoding($false)))
}

function ConvertTo-Pep440Version([string]$Version) {
    # pyproject.toml must use a PEP 440 version: 0.9.0-beta.1 -> 0.9.0b1,
    # 0.9.0-alpha.1 -> 0.9.0a1, 0.9.0-rc.1 -> 0.9.0rc1; plain X.Y.Z is unchanged.
    if ($Version -match '^(\d+\.\d+\.\d+)-(alpha|beta|rc)\.(\d+)$') {
        $tag = switch ($Matches[2]) {
            'alpha' { 'a' }
            'beta'  { 'b' }
            'rc'    { 'rc' }
        }
        return "$($Matches[1])$tag$($Matches[3])"
    }
    return $Version
}

function ConvertTo-NumericVersion([string]$Version) {
    # Inno Setup version resources accept only numeric X.Y.Z.W: 0.9.0-beta.1 -> 0.9.0.0,
    # plain 0.8.3 -> 0.8.3.0.
    return "$(($Version -split '-', 2)[0]).0"
}

if (-not (Test-Path -LiteralPath $Python)) { Stop-Release "venv not found: $Python (create .venv and pip install -r requirements-dev.txt)" }

Push-Location $Root
try {
    # ------------------------------------------------------------------ version
    $Current = (& $Python -c "import sys; sys.path.insert(0,'src'); import havvframe; print(havvframe.__version__)").Trim()
    if (-not $Version) { $Version = $Current }
    if ($Version -notmatch '^\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)\.\d+)?$') { Stop-Release "invalid -Version '$Version' (expected X.Y.Z or X.Y.Z-beta.N, e.g. 0.1.1 or 0.9.0-beta.1)" }

    # -------------------------------------------------------------- git hygiene
    # Checked BEFORE the version bump: bumping __init__.py/pyproject.toml would otherwise
    # make a clean tree dirty and block the release. ChecksOnly never blocks on dirty state.
    $IsGit = Test-Path -LiteralPath (Join-Path $Root '.git')
    if ($IsGit -and -not $ChecksOnly) {
        $dirty = & git -C $Root status --porcelain 2>$null
        if ($dirty -and -not $AllowDirty) {
            Stop-Release "git working tree is dirty: commit the release sources first, then run release.ps1 (it will bump the version files). Or pass -AllowDirty for a local-only build. Build outputs stay untracked/ignored."
        }
        $head = (& git -C $Root rev-parse --short HEAD 2>$null)
        Write-Step "git: commit $head before bump (do not forget tag v$Version later)"
    } elseif (-not $IsGit) {
        Write-Warning 'not a git repository: tag/commit steps are up to you (see docs\PUBLISHING.md)'
    }

    if ($Version -ne $Current) {
        if ($NoBump) {
            Write-Warning "version files stay at $Current; artifacts will be labelled $Version (-NoBump)"
        } else {
            Write-Step "bumping version: $Current -> $Version"
            $initPath = Join-Path $Root 'src\havvframe\__init__.py'
            $initText = [System.IO.File]::ReadAllText($initPath)
            $initNew = [regex]::Replace($initText, '__version__\s*=\s*"[^"]+"', "__version__ = `"$Version`"")
            if ($initNew -eq $initText -and $initText -notmatch '__version__') { Stop-Release "cannot find __version__ in $initPath" }
            Write-Utf8NoBom $initPath $initNew
            $projPath = Join-Path $Root 'pyproject.toml'
            $projText = [System.IO.File]::ReadAllText($projPath)
            $projVersion = ConvertTo-Pep440Version $Version
            $projNew = [regex]::Replace($projText, '(?m)^version\s*=\s*"[^"]+"', "version = `"$projVersion`"")
            if ($projNew -eq $projText) { Write-Warning "could not update version in pyproject.toml (pattern not found)" }
            Write-Utf8NoBom $projPath $projNew
            $check = (& $Python -c "import sys; sys.path.insert(0,'src'); import havvframe; print(havvframe.__version__)").Trim()
            if ($check -ne $Version) { Stop-Release "version bump failed: havvframe.__version__ is '$check'" }
            Write-Ok "version is now $Version (src\havvframe\__init__.py, pyproject.toml: $projVersion)"
        }
    } else {
        Write-Step "version: $Version"
    }

    # ------------------------------------------------------------ PII / audits
    Write-Step 'fixture & PII audit'
    & $Python (Join-Path $Root 'scripts\sanitize_fixtures.py') --check
    if ($LASTEXITCODE -ne 0) { Stop-Release 'fixture audit failed (see above); run scripts\sanitize_fixtures.py' }
    & $Python (Join-Path $Root 'scripts\check_release.py')
    if ($LASTEXITCODE -ne 0) { Stop-Release 'release audit failed (see above)' }
    Write-Ok 'PII/fixture audit passed'

    if ($ChecksOnly) { Write-Ok 'ChecksOnly: done (no tests, no build)'; return }

    # -------------------------------------------------------------------- tests
    if (-not $SkipTests) {
        Write-Step 'running full pytest'
        & $Python -m pytest -q
        if ($LASTEXITCODE -ne 0) { Stop-Release "pytest failed (exit $LASTEXITCODE)" }
        Write-Ok 'pytest passed'
    } else {
        Write-Warning 'pytest skipped (-SkipTests)'
    }

    # -------------------------------------------------------------------- build
    if (-not $SkipBuild) {
        if (-not (Test-Path -LiteralPath (Join-Path $Root '.venv\Scripts\pyinstaller.exe'))) {
            Stop-Release "pyinstaller not found: $PyInstaller (pip install -r requirements-dev.txt)"
        }
        if (-not (Test-Path -LiteralPath (Join-Path $Root 'assets\havvframe.ico'))) {
            Write-Step 'generating assets\havvframe.ico'
            & $Python (Join-Path $Root 'tools\make_icon.py') | Out-Host
        }
        Write-Step 'running PyInstaller (HavvFrame.spec)'
        & $PyInstaller --noconfirm --clean 'HavvFrame.spec' | Out-Host
        if ($LASTEXITCODE -ne 0) { Stop-Release "PyInstaller failed (exit $LASTEXITCODE)" }
        Write-Ok 'built dist\HavvFrame\HavvFrame.exe'
    } else {
        Write-Warning 'PyInstaller skipped (-SkipBuild): packaging the existing dist\HavvFrame'
    }
    $BuiltExe = Join-Path $Dist 'HavvFrame\HavvFrame.exe'
    if (-not (Test-Path -LiteralPath $BuiltExe)) { Stop-Release "build output missing: $BuiltExe (drop -SkipBuild or run build.ps1 first)" }

    # ------------------------------------------------------------------ staging
    Write-Step 'staging clean release folder (public docs only)'
    if (Test-Path -LiteralPath $StageRoot) { Remove-Item -LiteralPath $StageRoot -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $Stage | Out-Null
    Copy-Item -Path (Join-Path $Dist 'HavvFrame\*') -Destination $Stage -Recurse -Force
    # Never ship docs/dev, research, live or test scratch that an older build script may have copied.
    foreach ($junk in 'docs', 'research', 'live', 'tests', 'tests_tmp', 'build', 'build_new', 'dist', '.venv', '.pytest_cache') {
        $junkPath = Join-Path $Stage $junk
        if (Test-Path -LiteralPath $junkPath) { Remove-Item -LiteralPath $junkPath -Recurse -Force }
    }
    # Sync the assets embedded into the onedir bundle with the sanitised repo copies, so a
    # stale build (or an old build.ps1 run) can never ship the unblurred demo screenshot.
    $EmbeddedAssets = Join-Path $Stage '_internal\assets'
    if (Test-Path -LiteralPath $EmbeddedAssets) {
        Copy-Item -LiteralPath (Join-Path $Root 'assets\havvframe_catalog.sqlite') -Destination (Join-Path $EmbeddedAssets 'havvframe_catalog.sqlite') -Force
        Copy-Item -LiteralPath (Join-Path $Root 'assets\havvframe_game_items.json.gz') -Destination (Join-Path $EmbeddedAssets 'havvframe_game_items.json.gz') -Force
        $EmbeddedFixtures = Join-Path $EmbeddedAssets 'fixtures'
        if (-not (Test-Path -LiteralPath $EmbeddedFixtures)) { New-Item -ItemType Directory -Force -Path $EmbeddedFixtures | Out-Null }
        Copy-Item -LiteralPath (Join-Path $Root 'assets\fixtures\reward_user_0324.png') -Destination (Join-Path $EmbeddedFixtures 'reward_user_0324.png') -Force
    }
    foreach ($f in 'README.md', 'LICENSE', 'CHANGELOG.md', 'CREDITS.md', 'THIRD_PARTY.md') {
        Copy-Item -LiteralPath (Join-Path $Root $f) -Destination (Join-Path $Stage $f) -Force
    }
    $StageDocs = Join-Path $Stage 'docs'
    New-Item -ItemType Directory -Force -Path $StageDocs | Out-Null
    foreach ($f in 'SAFETY.md', 'ACCEPTANCE.md', 'PUBLISHING.md') {
        Copy-Item -LiteralPath (Join-Path $Root "docs\$f") -Destination (Join-Path $StageDocs $f) -Force
    }
    Copy-Item -LiteralPath (Join-Path $Root 'docs\screenshots') -Destination (Join-Path $StageDocs 'screenshots') -Recurse -Force
    # The public screenshots in the stage must be byte-identical to the audited ones in docs\screenshots.
    foreach ($shot in 'hud_demo.png', 'hud_live.png', 'main_window.png') {
        $srcHash = (Get-FileHash -LiteralPath (Join-Path $Root "docs\screenshots\$shot") -Algorithm SHA256).Hash
        $dstHash = (Get-FileHash -LiteralPath (Join-Path $StageDocs "screenshots\$shot") -Algorithm SHA256).Hash
        if ($srcHash -ne $dstHash) { Stop-Release "staged screenshot differs from docs\screenshots\$shot" }
    }
    # The plain PyInstaller build must not contain proxy/MITM or test tooling.
    foreach ($forbidden in 'mitmproxy', 'havvframe\proxy', '_internal\havvframe\proxy') {
        $hit = Get-ChildItem -LiteralPath (Join-Path $Stage '_internal') -Recurse -ErrorAction SilentlyContinue | Where-Object { $_.FullName -like "*$forbidden*" } | Select-Object -First 1
        if ($hit) { Stop-Release "forbidden component in build: $($hit.FullName)" }
    }
    Write-Step 'auditing staging folder for PII leaks'
    & $Python (Join-Path $Root 'scripts\check_release.py') --scan-dir $Stage
    if ($LASTEXITCODE -ne 0) { Stop-Release 'staging audit failed: release folder is not clean' }
    Write-Ok 'staging is clean'

    # ---------------------------------------------------------------------- zip
    $Zip = Join-Path $Dist "HavvFrame-$Version-portable.zip"
    if (-not $SkipZip) {
        Write-Step "zipping -> $Zip"
        if (Test-Path -LiteralPath $Zip) { Remove-Item -LiteralPath $Zip -Force }
        Compress-Archive -Path (Join-Path $Stage '*') -DestinationPath $Zip -CompressionLevel Optimal
        if (-not (Test-Path -LiteralPath $Zip)) { Stop-Release "zip was not created: $Zip" }
        Write-Ok "zip: $Zip ($([math]::Round((Get-Item -LiteralPath $Zip).Length / 1MB, 1)) MB)"
    } else {
        Write-Warning 'portable zip skipped (-SkipZip)'
    }

    # ----------------------------------------------------------------- installer
    $Setup = Join-Path $Dist "HavvFrame-$Version-setup.exe"
    if (-not $SkipInstaller) {
        $Iscc = $null
        $candidates = @(
            $env:ISCC_PATH,
            (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
            'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
            'C:\Program Files\Inno Setup 6\ISCC.exe'
        )
        foreach ($cand in $candidates) {
            if ($cand -and (Test-Path -LiteralPath $cand)) { $Iscc = $cand; break }
        }
        if (-not $Iscc) {
            $cmd = Get-Command iscc.exe -ErrorAction SilentlyContinue
            if ($cmd) { $Iscc = $cmd.Source }
        }
        if (-not $Iscc) {
            Write-Warning 'Inno Setup (ISCC.exe) not found: installer skipped. Install with "winget install --id JRSoftware.InnoSetup -e", or use scripts\install.ps1 with the portable zip (see docs\PUBLISHING.md).'
        } else {
            Write-Step "Inno Setup -> $Setup"
            $Numeric = ConvertTo-NumericVersion $Version
            & $Iscc "/DMyAppVersion=$Version" "/DMyAppVersionNumeric=$Numeric" "/DStageDir=$Stage" (Join-Path $Root 'installer\HavvFrame.iss') | Out-Host
            if ($LASTEXITCODE -ne 0) { Stop-Release "ISCC failed (exit $LASTEXITCODE)" }
            if (-not (Test-Path -LiteralPath $Setup)) { Stop-Release "installer output missing: $Setup" }
            Write-Ok "installer: $Setup ($([math]::Round((Get-Item -LiteralPath $Setup).Length / 1MB, 1)) MB)"
        }
    } else {
        Write-Warning 'installer skipped (-SkipInstaller)'
    }

    # ------------------------------------------------------------------ SHA256
    $sums = Join-Path $Dist 'SHA256SUMS.txt'
    $lines = New-Object System.Collections.Generic.List[string]
    foreach ($f in @($Zip, $Setup)) {
        if (Test-Path -LiteralPath $f) {
            $h = (Get-FileHash -LiteralPath $f -Algorithm SHA256).Hash.ToLowerInvariant()
            $lines.Add("$h  $(Split-Path -Leaf $f)")
        }
    }
    if ($lines.Count -gt 0) {
        Write-Utf8NoBom $sums (($lines -join "`n") + "`n")
        Write-Ok "SHA256: $sums"
    } else {
        Write-Warning 'no zip/installer artifacts to hash'
    }

    # ----------------------------------------------------------------- summary
    Write-Host ''
    Write-Ok "HavvFrame $Version release artifacts:"
    foreach ($f in $Zip, $Setup, $sums) {
        if (Test-Path -LiteralPath $f) {
            $size = [math]::Round((Get-Item -LiteralPath $f).Length / 1MB, 2)
            Write-Host ("    {0}  ({1} MB)" -f (Split-Path -Leaf $f), $size)
        }
    }
    Write-Host ''
    Write-Host "Next: commit the version bump, tag v$Version, push, create a GitHub Release and upload the zip + setup + SHA256SUMS.txt."
    Write-Host 'See docs\PUBLISHING.md for the full checklist (including the PII audit and installer notes).'
} finally {
    Pop-Location
}
