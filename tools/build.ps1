# Build WeChatBot.exe (single file) and the Inno Setup installer.
# Usage:
#   powershell -ExecutionPolicy Bypass -File tools\build.ps1
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

Write-Host '== WeChatBot build ==' -ForegroundColor Cyan
$python = (Get-Command python).Source
Write-Host "Python: $python"

# Ensure required build tools exist.
python -c "import PySide6, PyInstaller, PIL; print('PySide6', PySide6.__version__, '| PyInstaller', PyInstaller.__version__)" | Out-Host

# Regenerate icon assets if needed.
if (-not (Test-Path 'assets\app.ico')) {
    python tools\make_icon.py | Out-Host
}

# Refresh the data snapshot that seeds %LOCALAPPDATA%\WeChatBot on first run.
python tools\prepare_defaults.py | Out-Host

# Build the single-file executable.
# PROJECT_NAME is required by wxautox4_wechatbot's import-time project licence
# check while PyInstaller analyses/imports binary dependencies.
Write-Host "`n== PyInstaller (single-file) ==" -ForegroundColor Cyan
$env:PROJECT_NAME = 'iwyxdxl/WeChatBot_WXAUTO_SE'
python -m PyInstaller --clean --noconfirm WeChatBot.spec | Out-Host
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }
if (-not (Test-Path 'dist\WeChatBot.exe')) { throw 'dist\WeChatBot.exe was not produced' }
$exe = Get-Item 'dist\WeChatBot.exe'
Write-Host ("Built: {0} ({1:N1} MB)" -f $exe.FullName, ($exe.Length / 1MB))

# Build the installer.
$isccCandidates = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 7\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "C:\Program Files (x86)\Inno Setup 7\ISCC.exe",
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 7\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
)
$iscc = $isccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
    throw 'ISCC.exe (Inno Setup) not found. Install Inno Setup 6/7 first.'
}
Write-Host "`n== Inno Setup ==" -ForegroundColor Cyan
Write-Host "Using: $iscc"
& $iscc 'installer.iss' | Out-Host
if ($LASTEXITCODE -ne 0) { throw "ISCC failed with exit code $LASTEXITCODE" }

$setup = Get-ChildItem 'release\WeChatBot_Setup_*.exe' | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $setup) { throw 'Installer was not produced' }
Write-Host ("`nInstaller: {0} ({1:N1} MB)" -f $setup.FullName, ($setup.Length / 1MB)) -ForegroundColor Green
