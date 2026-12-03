param(
    [switch]$Clean
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$python = Join-Path $root "server\.venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "No se encontró $python. Creá/activá el venv del server primero."
}

if ($Clean) {
    Remove-Item -Recurse -Force (Join-Path $root "build") -ErrorAction SilentlyContinue
    Remove-Item -Recurse -Force (Join-Path $root "dist") -ErrorAction SilentlyContinue
}

& $python -m PyInstaller `
    --noconfirm `
    --clean `
    --name MakakinhoServer `
    --console `
    --paths . `
    --collect-all sounddevice `
    run_server.py

if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "Build listo: dist\MakakinhoServer\MakakinhoServer.exe"
