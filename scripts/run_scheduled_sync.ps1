param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("incremental", "reconcile", "audit")]
    [string]$Mode
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonScript = Join-Path $projectRoot "src\sdp_sync.py"
$localPython = Join-Path $env:LOCALAPPDATA "Python\pythoncore-3.14-64\python.exe"

$venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $venvPython) {
    $python = $venvPython
} elseif (Test-Path -LiteralPath $localPython) {
    $python = $localPython
} else {
    $pythonCommand = Get-Command python -ErrorAction Stop
    $python = $pythonCommand.Source
}

switch ($Mode) {
    "incremental" { $pythonArguments = @("--run-once", "--notify-start") }
    "reconcile" { $pythonArguments = @("--reconcile", "--notify-start") }
    "audit" { $pythonArguments = @("--reconcile-ids") }
}

Push-Location -LiteralPath $projectRoot
try {
    & $python $pythonScript @pythonArguments
    $exitCode = $LASTEXITCODE
} finally {
    Pop-Location
}

exit $exitCode
