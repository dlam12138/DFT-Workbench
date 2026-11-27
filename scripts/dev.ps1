$ErrorActionPreference = "Stop"
if ([System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT) {
    throw "DFT Workbench development checks are supported only on Windows."
}
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "Create the virtual environment first: py -3.13 -m venv .venv"
}
& $python -m pytest -q
& $python -m ruff check src tests
& (Join-Path $root ".venv\Scripts\dftw.exe") doctor
