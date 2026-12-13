param(
    [string]$ProjectDirectory = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = 'Stop'
$resolvedProject = (Resolve-Path -LiteralPath $ProjectDirectory).Path
$python = Join-Path $resolvedProject '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw "Project virtualenv Python not found: $python" }

Set-Location -LiteralPath $resolvedProject
$logDirectory = Join-Path $resolvedProject 'data\logs'
New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$logPath = Join-Path $logDirectory "pipeline-$stamp.log"

"Funding Radar run started: $(Get-Date -Format o)" | Set-Content -LiteralPath $logPath -Encoding utf8
& $python main.py *>> $logPath
$exitCode = $LASTEXITCODE
"Funding Radar run finished: $(Get-Date -Format o); exit_code=$exitCode" |
    Add-Content -LiteralPath $logPath -Encoding utf8
exit $exitCode
