# Windows: first run creates a virtual env and installs packages.
# Keep this file ASCII-only: Windows PowerShell 5.1 misreads UTF-8 without BOM.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$py = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    $cmd = $null
    $pre = @()
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $cmd = "py"
        $pre = @("-3")
    } else {
        $p = Get-Command python -ErrorAction SilentlyContinue
        if ($p -and ($p.Source -notlike "*WindowsApps*")) { $cmd = "python" }
    }
    if (-not $cmd) {
        Write-Error "Python not found. Install Python 3.10+ from https://www.python.org/downloads/ and tick 'Add python.exe to PATH'."
    }
    if (Test-Path .venv) { Remove-Item -Recurse -Force .venv }
    & $cmd @pre -m venv .venv
    if (-not (Test-Path $py)) { Write-Error "Failed to create .venv" }
    & $py -m pip install -r requirements.txt
}
# Exit code 3 means "updated, start the new version" (see app/updater.py).
$env:STS2_SUPERVISED = "1"
while ($true) {
    & $py -m uvicorn app.main:app --host 127.0.0.1 --port 8765
    if ($LASTEXITCODE -ne 3) { exit $LASTEXITCODE }
    Write-Host "Restarting after update..."
}
