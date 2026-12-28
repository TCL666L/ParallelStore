param(
    [ValidateRange(1, 65535)]
    [int]$Port = 8010
)

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $python = Get-Command python -CommandType Application -ErrorAction Stop | Select-Object -First 1
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $Port)
    try {
        $listener.Start()
    } catch {
        throw "Port $Port is already in use or unavailable. Check netstat -ano or specify -Port."
    } finally {
        $listener.Stop()
    }
    & $python.Source -c "import fastapi, uvicorn, pydantic, dotenv, httpx; assert pydantic.__version__.split('.')[0] == '2'"
    if ($LASTEXITCODE -ne 0) { throw 'The current Python is missing a compatible dependency. See README.md.' }
    & $python.Source -m scripts.backup_database
    if ($LASTEXITCODE -ne 0) { throw 'Database check or pre-migration backup failed.' }
    & $python.Source -m backend.seed
    if ($LASTEXITCODE -ne 0) { throw 'Could not initialize the project database.' }
    & $python.Source -m scripts.refresh_demo
    if ($LASTEXITCODE -ne 0) { throw 'Could not safely update synthetic operating data.' }
    & $python.Source -m backend.pilot_seed
    if ($LASTEXITCODE -ne 0) { throw 'Could not initialize verified pilot demos.' }
    Write-Host "ParallelStore | http://127.0.0.1:$Port"
    & $python.Source -m uvicorn backend.app:app --host 127.0.0.1 --port $Port
    if ($LASTEXITCODE -ne 0) { throw "Uvicorn exited with code $LASTEXITCODE." }
} finally {
    Pop-Location
}
