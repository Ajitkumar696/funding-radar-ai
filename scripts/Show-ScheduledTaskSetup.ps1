param(
    [string]$ProjectDirectory = (Split-Path -Parent $PSScriptRoot),
    [string]$TaskName = 'Funding Radar AI Daily'
)

$python = Join-Path $ProjectDirectory '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw "Project virtualenv Python not found: $python" }
$timeZoneId = [TimeZoneInfo]::Local.Id
if ($timeZoneId -ne 'India Standard Time') {
    throw "Windows timezone is '$timeZoneId'. Set the account machine to 'India Standard Time' before scheduling 09:00 IST. No task was created."
}
$runner = Join-Path $ProjectDirectory 'scripts\Run-FundingRadar.ps1'
if (-not (Test-Path -LiteralPath $runner)) { throw "Scheduled-run wrapper not found: $runner" }
$taskCommand = 'schtasks.exe /Create /TN "{0}" /SC DAILY /ST 09:00 /TR "powershell.exe -NoProfile -NonInteractive -File `"{1}`" -ProjectDirectory `"{2}`"" /F' -f $TaskName, $runner, $ProjectDirectory
Write-Output 'No scheduled task was created.'
Write-Output "Timezone verified: $timeZoneId (09:00 IST)."
Write-Output 'Review the command below. The wrapper sets the working directory and captures logs.'
Write-Output $taskCommand
Write-Output "Inspect: schtasks.exe /Query /TN `"$TaskName`" /V /FO LIST"
Write-Output "Disable: schtasks.exe /Change /TN `"$TaskName`" /DISABLE"
Write-Output "Enable:  schtasks.exe /Change /TN `"$TaskName`" /ENABLE"
Write-Output "Delete:  schtasks.exe /Delete /TN `"$TaskName`" /F"
