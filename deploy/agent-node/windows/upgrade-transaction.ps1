# Dot-sourced by upgrade.ps1. Service callbacks are injected to allow a real
# NTFS junction test without installing or controlling a system service.
function Invoke-NodeUpgradeSwitch {
  param(
    [Parameter(Mandatory)][string]$Current,
    [Parameter(Mandatory)][string]$Release,
    [Parameter(Mandatory)][bool]$WasRunning,
    [Parameter(Mandatory)][scriptblock]$StopSelected,
    [Parameter(Mandatory)][scriptblock]$StartSelected,
    [Parameter(Mandatory)][scriptblock]$WaitRunning,
    [Parameter(Mandatory)][scriptblock]$JournalStep,
    [Parameter(Mandatory)][scriptblock]$JournalArchive
  )
  $ErrorActionPreference='Stop'
  $backup="$Current.rollback"
  $candidate="$Current.next"
  $failed="$Current.failed"
  $old=Get-Item -LiteralPath $Current -Force
  if($old.LinkType -ne 'Junction' -or !(Test-Path -LiteralPath $Current -PathType Container)){
    throw 'Current binding is not a valid Junction.'
  }
  foreach($path in @($backup,$candidate,$failed)){
    if(Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue){
      throw "Pending recovery artifact: $path; inspect before retrying."
    }
  }
  try {
    New-Item -ItemType Junction -Path $candidate -Target $Release | Out-Null
    & $JournalStep stop_intent
    if($WasRunning){& $StopSelected}
    & $JournalStep stopped
    & $JournalStep switch_intent
    Rename-Item -LiteralPath $Current -NewName 'current.rollback'
    Rename-Item -LiteralPath $candidate -NewName 'current'
    & $JournalStep switched
    & $JournalStep start_intent
    if($WasRunning){
      & $StartSelected
      & $WaitRunning
    }
    & $JournalStep verified
    & $JournalStep committed
  } catch {
    $original=$_.Exception.Message
    try {
      & $JournalStep rollback_intent
      if(Get-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue){
        # Stop the candidate first; never restore a binding under a running process.
        & $StopSelected
        if(Get-Item -LiteralPath $Current -Force -ErrorAction SilentlyContinue){
          Rename-Item -LiteralPath $Current -NewName 'current.failed'
        }
        Rename-Item -LiteralPath $backup -NewName 'current'
      }
      if($WasRunning){
        & $StartSelected
        & $WaitRunning
      }
      & $JournalStep rolled_back
      if(Get-Item -LiteralPath $candidate -Force -ErrorAction SilentlyContinue){
        Remove-Item -LiteralPath $candidate -Force
      }
      & $JournalArchive
    } catch {
      throw "ROLLBACK INCOMPLETE: $($_.Exception.Message); original upgrade error: $original. Preserve recovery artifacts."
    }
    throw "Upgrade failed and previous binding was restored: $original"
  }
  # Cleanup is after commit. A cleanup failure keeps recovery evidence for review.
  Remove-Item -LiteralPath $backup -Force
  & $JournalArchive
}

