$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot

Push-Location $root
try {
    python -m PyInstaller --clean --noconfirm --onefile --windowed --name Spyhop `
        --icon windows/spyhop.ico --collect-all webview `
        --add-data 'windows/codex_kanban.html:.' --add-data 'windows/codex_kanban.js:.' `
        windows/spyhop_portable.py
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller exited with code $LASTEXITCODE"
    }
}
finally {
    Pop-Location
}
