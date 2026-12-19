[CmdletBinding()]
param(
    [string]$Python = "py -3.11",
    [switch]$SkipInstall
)
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

function Invoke-Python {
    param([string[]]$Arguments)
    if ($Python -eq "py -3.11") {
        & py -3.11 @Arguments
    } else {
        & $Python @Arguments
    }
    if ($LASTEXITCODE -ne 0) { throw "Python command failed: $Arguments" }
}

if (-not $SkipInstall) {
    Invoke-Python @("-m", "pip", "install", "--upgrade", "pip")
    Invoke-Python @("-m", "pip", "install", "-r", "requirements.txt")
    Invoke-Python @("-m", "pip", "install", "pyinstaller==6.16.0")
}

# Validate real GUI dependency imports without opening a window.
Invoke-Python @("-c", "import tkinter; tkinter.Tcl(); import matplotlib; matplotlib.use('TkAgg'); import gui.gui_main; from gui.splash_screen import SplashScreen; print('GUI import smoke test passed')")

# Build the portable onedir distribution.
Invoke-Python @("-m", "PyInstaller", "--noconfirm", "--clean", "CryptoScanTrader.spec")
$AppDir = Join-Path $RepoRoot "dist/CryptoScanTrader"
$Exe = Join-Path $AppDir "CryptoScanTrader.exe"
if (-not (Test-Path $Exe)) { throw "Expected executable was not created: $Exe" }

# Exercise the frozen executable's version/config import path.
& $Exe --self-check
if ($LASTEXITCODE -ne 0) { throw "Frozen executable GUI/import self-check failed." }
& $Exe --version
if ($LASTEXITCODE -ne 0) { throw "Frozen executable version smoke test failed." }

# Include operator documentation, license, and a dependency build manifest.
Copy-Item (Join-Path $RepoRoot "README.md") $AppDir
Copy-Item (Join-Path $RepoRoot "LICENSE") $AppDir
Copy-Item (Join-Path $RepoRoot "CHANGELOG.md") $AppDir
Copy-Item (Join-Path $RepoRoot "docs") (Join-Path $AppDir "docs") -Recurse
$Freeze = & py -3.11 -m pip freeze
if ($LASTEXITCODE -ne 0) { throw "Could not capture build dependency manifest." }
$Freeze | Set-Content -Encoding UTF8 (Join-Path $AppDir "BUILD-DEPENDENCIES.txt")
$BuildInfo = @("Version: 6.1.0", "Python: $(& py -3.11 --version)", "Commit: $(& git rev-parse HEAD)")
$BuildInfo | Set-Content -Encoding UTF8 (Join-Path $AppDir "BUILD-INFO.txt")

$Zip = Join-Path $RepoRoot "dist/CryptoScanTrader-6.1.0-Windows-x64.zip"
if (Test-Path $Zip) { Remove-Item $Zip -Force }
Compress-Archive -Path (Join-Path $AppDir "*") -DestinationPath $Zip -CompressionLevel Optimal
$Checksum = (Get-FileHash -Path $Zip -Algorithm SHA256).Hash.ToLowerInvariant()
"$Checksum  $(Split-Path -Leaf $Zip)" | Set-Content -Encoding ASCII "$Zip.sha256"
Write-Host "Created portable package: $Zip"
Get-Item $Zip, "$Zip.sha256" | Select-Object FullName, Length
