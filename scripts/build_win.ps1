# Build the Windows programs and, when Inno Setup is installed, the installer.
#
#   scripts\build_win.ps1                build dist\Freefall\ (Freefall.exe + freefall.exe)
#   scripts\build_win.ps1 -Installer     then dist\Freefall-Setup-<version>.exe
#   scripts\build_win.ps1 -Clean         remove build\ and dist\ first
#
# The build machine needs Python 3.11+ (the project's .venv is used when it
# exists) with the project installed and PyInstaller in it:
#
#   python -m venv .venv
#   .venv\Scripts\python -m pip install -e . pyinstaller
#
# The installer step needs Inno Setup 6 (winget install JRSoftware.InnoSetup).
# Without it the folder build still works: zipping dist\Freefall\ is a portable
# copy of the app.
[CmdletBinding()]
param(
    [switch]$Installer,
    [switch]$Clean
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
Set-Location $Root

function Step($Message) { Write-Host ""; Write-Host "==> $Message" }

$Python = if (Test-Path ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "python" }
& $Python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if ($LASTEXITCODE -ne 0) { throw "Python 3.11+ is needed to build (got: $(& $Python -V 2>&1))" }
& $Python -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) { throw "PyInstaller is missing: $Python -m pip install pyinstaller" }

$Version = (& $Python -c "from freefall import __version__ as v; print(v)").Trim()
if (-not $Version) { $Version = "0.2.0" }

if ($Clean) {
    Step "Clean"
    foreach ($dir in @("build\windows", "dist\Freefall")) {
        if (Test-Path $dir) { Remove-Item -Recurse -Force $dir }
    }
}

# ---------------------------------------------------------------- icon
Step "Icon (app/Resources/AppIcon.icns -> scripts\windows\freefall.ico)"
& $Python scripts\windows\make_icon.py
if ($LASTEXITCODE -ne 0) { throw "could not write the icon" }

# ---------------------------------------------------------------- programs
Step "PyInstaller (dist\Freefall)"
& $Python -m PyInstaller --noconfirm --clean --distpath dist --workpath build\windows `
    scripts\windows\freefall.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$Exe = Join-Path $Root "dist\Freefall\Freefall.exe"
$Cli = Join-Path $Root "dist\Freefall\freefall-cli.exe"
foreach ($f in @($Exe, $Cli)) {
    if (-not (Test-Path $f)) { throw "the build produced no $f" }
}
$SizeMb = [math]::Round(((Get-ChildItem "dist\Freefall" -Recurse -File | Measure-Object Length -Sum).Sum / 1MB), 1)
Step "Built dist\Freefall ($SizeMb MB): Freefall.exe (app), freefall-cli.exe (CLI)"

# ---------------------------------------------------------------- one file
Step "PyInstaller (dist\Freefall-$Version.exe, no install needed)"
& $Python -m PyInstaller --noconfirm --clean --distpath dist --workpath build\windows `
    scripts\windows\freefall-onefile.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed (single file)" }
$OneFile = Join-Path $Root "dist\Freefall-$Version.exe"
Move-Item -LiteralPath (Join-Path $Root "dist\Freefall.exe") -Destination $OneFile -Force
Step "Built dist\Freefall-$Version.exe ($([math]::Round((Get-Item $OneFile).Length / 1MB, 1)) MB)"

# ---------------------------------------------------------------- installer
if ($Installer) {
    Step "Inno Setup ($Version)"
    $Candidates = @(
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
    ) | Where-Object { Test-Path $_ }
    $Iscc = $Candidates | Select-Object -First 1
    if (-not $Iscc) {
        throw "Inno Setup 6 is not installed: winget install JRSoftware.InnoSetup (or rerun without -Installer)"
    }
    & $Iscc "/DAppVersion=$Version" "scripts\windows\freefall.iss"
    if ($LASTEXITCODE -ne 0) { throw "ISCC failed" }
    $Setup = "dist\Freefall-Setup-$Version.exe"
    if (-not (Test-Path $Setup)) { throw "ISCC produced no $Setup" }
    Step "Built $Setup ($([math]::Round((Get-Item $Setup).Length / 1MB, 1)) MB)"
}
