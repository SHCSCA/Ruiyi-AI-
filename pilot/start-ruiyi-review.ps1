$ErrorActionPreference = 'Stop'
$python = Join-Path $env:LOCALAPPDATA 'RuiyiPilot\client-env\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'Ruiyi PC environment missing. Use the client environment with PostgreSQL dependencies.'
}
& $python -B (Join-Path $PSScriptRoot 'v6_pc_test.py') --review
exit $LASTEXITCODE
