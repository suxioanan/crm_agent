param(
    [ValidateRange(1,65535)][int]$Port = 8000,
    [switch]$Build
)
$ErrorActionPreference = "Stop"
Push-Location $PSScriptRoot
try {
    $cli = Join-Path $PSScriptRoot ".venv/Scripts/lead-agent.exe"
    if (-not (Test-Path -LiteralPath $cli)) {
        throw "Install the Python environment first. See README.md."
    }
    if ($Build -or -not (Test-Path -LiteralPath "frontend/dist/index.html")) {
        Push-Location "frontend"
        try {
            npm.cmd ci --no-audit --no-fund
            if ($LASTEXITCODE -ne 0) { throw "npm ci failed" }
            npm.cmd run build
            if ($LASTEXITCODE -ne 0) { throw "Frontend build failed" }
        } finally {
            Pop-Location
        }
    }
    Write-Host "Open http://127.0.0.1:$Port   (Ctrl+C to stop)"
    Write-Host "Run .\.venv\Scripts\lead-agent.exe worker in a second terminal."
    & $cli serve --host 127.0.0.1 --port $Port
    if ($LASTEXITCODE -ne 0) { throw "Workbench exited with code $LASTEXITCODE" }
} finally {
    Pop-Location
}
