# Build the Windows programs, and with -Installer the setup program too.
#
#   scripts\build_win.ps1                build dist\Freefall\ (Freefall.exe + freefall-cli.exe)
#   scripts\build_win.ps1 -Installer     also dist\Freefall-<version>.exe (portable, one file)
#                                        and dist\Freefall-Setup-<version>.exe (installer)
#   scripts\build_win.ps1 -Clean         remove build\ and dist\ first
#
# The build machine needs Python 3.11+ (the project's .venv is used when it
# exists) with the project installed and PyInstaller in it:
#
#   python -m venv .venv
#   .venv\Scripts\python -m pip install -e . pyinstaller
#
# No further toolchain: the installer is itself a PyInstaller program
# (scripts\windows\setup_app.py) carrying dist\Freefall\ as a zip, so there is
# nothing to download and nothing to install first.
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
    foreach ($dir in @("build\windows", "build\installer", "dist\Freefall")) {
        if (Test-Path $dir) { Remove-Item -Recurse -Force $dir }
    }
}

# ---------------------------------------------------------------- icon
Step "Icon (app/Resources/AppIcon.icns -> scripts\windows\freefall.ico)"
& $Python scripts\windows\make_icon.py
if ($LASTEXITCODE -ne 0) { throw "could not write the icon" }

# ---------------------------------------------------------------- programs
Step "PyInstaller (dist\Freefall)"
if (Test-Path "dist\Freefall") { Remove-Item -Recurse -Force "dist\Freefall" }  # no stale files from the last build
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

# ---------------------------------------------------------------- installer
if ($Installer) {
    # The version the installer and the uninstaller report. Generated so the
    # frozen scripts cannot drift away from pyproject.toml.
    'VERSION = "{0}"' -f $Version | Set-Content -LiteralPath "scripts\windows\_setup_version.py" -Encoding utf8

    Step "PyInstaller (Uninstall.exe)"
    & $Python -m PyInstaller --noconfirm --clean --distpath dist --workpath build\uninstaller `
        scripts\windows\freefall-uninstall.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed (uninstaller)" }
    $Uninstaller = Join-Path $Root "dist\Uninstall.exe"
    if (-not (Test-Path $Uninstaller)) { throw "the build produced no dist\Uninstall.exe" }

    Step "Payload (build\installer\payload.zip)"
    $Payload = Join-Path $Root "build\installer\payload\Freefall"
    $Zip = Join-Path $Root "build\installer\payload.zip"
    if (Test-Path (Split-Path -Parent $Payload)) { Remove-Item -Recurse -Force (Split-Path -Parent $Payload) }
    New-Item -ItemType Directory -Path $Payload -Force | Out-Null
    Copy-Item -Path "dist\Freefall\*" -Destination $Payload -Recurse -Force
    Copy-Item -LiteralPath $Uninstaller -Destination (Join-Path $Payload "Uninstall.exe") -Force
    Remove-Item -LiteralPath $Uninstaller -Force
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    if (Test-Path $Zip) { Remove-Item -LiteralPath $Zip -Force }  # the zip itself cannot be overwritten
    [System.IO.Compression.ZipFile]::CreateFromDirectory(
        $Payload, $Zip, [System.IO.Compression.CompressionLevel]::Optimal, $false)
    $ZipMb = [math]::Round((Get-Item $Zip).Length / 1MB, 1)
    Step "Payload $ZipMb MB"

    Step "PyInstaller (dist\Freefall-Setup-$Version.exe)"
    & $Python -m PyInstaller --noconfirm --clean --distpath dist --workpath build\setup `
        scripts\windows\freefall-setup.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed (installer)" }
    $Setup = Join-Path $Root "dist\Freefall-Setup-$Version.exe"
    Move-Item -LiteralPath (Join-Path $Root "dist\Freefall-Setup.exe") -Destination $Setup -Force
    Step "Built $Setup ($([math]::Round((Get-Item $Setup).Length / 1MB, 1)) MB)"
}

# ---------------------------------------------------------------- one file
Step "PyInstaller (dist\Freefall-$Version.exe, no install needed)"
& $Python -m PyInstaller --noconfirm --clean --distpath dist --workpath build\windows `
    scripts\windows\freefall-onefile.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed (single file)" }
$OneFile = Join-Path $Root "dist\Freefall-$Version.exe"
Move-Item -LiteralPath (Join-Path $Root "dist\Freefall.exe") -Destination $OneFile -Force
Step "Built dist\Freefall-$Version.exe ($([math]::Round((Get-Item $OneFile).Length / 1MB, 1)) MB)"
