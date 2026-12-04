<#
.SYNOPSIS
  Registers (or removes) the Windows Task Scheduler jobs for the eval snapshots.

.DESCRIPTION
  TradingSkills-EvalSnapshot-Quotes: weekdays, every 30 minutes from 15:00 to 22:30 local time.
  TradingSkills-EvalSnapshot-Odds:   daily at 22:30 local time.
  Each task runs `uv run --project <repo> python scripts/evals/data_source_eval.py snapshot
  --what <kind>` with the repo as working directory. API keys must be user environment variables.

.PARAMETER RepoPath
  Path of the repository checkout.

.PARAMETER Unregister
  Remove both tasks instead of creating them.
#>
param(
    [Parameter(Mandatory = $true)][string]$RepoPath,
    [switch]$Unregister
)

$ErrorActionPreference = "Stop"
$quotesTask = "TradingSkills-EvalSnapshot-Quotes"
$oddsTask = "TradingSkills-EvalSnapshot-Odds"

if ($Unregister) {
    foreach ($name in @($quotesTask, $oddsTask)) {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
        Write-Host "Removed $name (if it existed)"
    }
    return
}

$repo = (Resolve-Path -LiteralPath $RepoPath).Path
$uv = (Get-Command uv -ErrorAction Stop).Source

function New-SnapshotAction([string]$kind) {
    $arguments = "run --project `"$repo`" python scripts/evals/data_source_eval.py snapshot --what $kind"
    New-ScheduledTaskAction -Execute $uv -Argument $arguments -WorkingDirectory $repo
}

$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 10)

# Quotes: weekdays, first run 15:00, then every 30 minutes for 7.5 hours (last run 22:30).
$quotesTrigger = New-ScheduledTaskTrigger -Weekly `
    -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At "15:00"
$repetition = (New-ScheduledTaskTrigger -Once -At "15:00" `
        -RepetitionInterval (New-TimeSpan -Minutes 30) `
        -RepetitionDuration (New-TimeSpan -Hours 7 -Minutes 31)).Repetition
$quotesTrigger.Repetition = $repetition
Register-ScheduledTask -TaskName $quotesTask -Action (New-SnapshotAction "quotes") `
    -Trigger $quotesTrigger -Settings $settings -Force | Out-Null
Write-Host "Registered $quotesTask"

# Odds: daily at 22:30.
$oddsTrigger = New-ScheduledTaskTrigger -Daily -At "22:30"
Register-ScheduledTask -TaskName $oddsTask -Action (New-SnapshotAction "odds") `
    -Trigger $oddsTrigger -Settings $settings -Force | Out-Null
Write-Host "Registered $oddsTask"
