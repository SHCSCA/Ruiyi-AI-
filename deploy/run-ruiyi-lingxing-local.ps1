param(
    [Parameter(Mandatory = $true)]
    [string]$Config
)

$ErrorActionPreference = 'Stop'
$settings = Get-Content -LiteralPath $Config -Encoding UTF8 -Raw | ConvertFrom-Json
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONDONTWRITEBYTECODE = '1'
$arguments = @(
    $settings.Entry, 'daily',
    '--restricted',
    '--target', $settings.Target,
    '--port', [string]$settings.Port,
    '--identity-file', $settings.IdentityFile,
    '--known-hosts', $settings.KnownHosts,
    '--egress-ip', $settings.EgressIp,
    '--spool', $settings.Spool
)
$logDirectory = Join-Path (Split-Path -Parent $Config) 'logs'
New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
$logFile = Join-Path $logDirectory ((Get-Date -Format 'yyyy-MM-dd') + '.log')
$ErrorActionPreference = 'Continue'
$output = & $settings.Python @arguments 2>&1
$exitCode = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
Add-Content -LiteralPath $logFile -Encoding UTF8 -Value ((Get-Date -Format o) + ' exit=' + $exitCode)
if ($output) {
    $output | ForEach-Object { Add-Content -LiteralPath $logFile -Encoding UTF8 -Value ([string]$_) }
}
exit $exitCode
