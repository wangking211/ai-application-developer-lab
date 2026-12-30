# Dot-sourced by upgrade.ps1. Service callbacks are injected to allow a real
# NTFS junction test without installing or controlling a system service.
function Invoke-NodeUpgradeSwitch {
  param(
    [Parameter(Mandatory)][string]$Current,
    [Parameter(Mandatory)][string]$Release,
    [Parameter(Mandatory)][bool]$WasRunning,
    [Parameter(Mandatory)][scriptblock]$StopSelected,
    [Parameter(Mandatory)][scriptblock]$StartSelected,
    [Parameter(Mandatory)][scriptblock]$WaitRunning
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
  New-Item -ItemType Junction -Path $candidate -Target $Release | Out-Null
  try {
    if($WasRunning){& $StopSelected}
    Rename-Item -LiteralPath $Current -NewName 'current.rollback'
    Rename-Item -LiteralPath $candidate -NewName 'current'
    if($WasRunning){
      & $StartSelected
      & $WaitRunning
    }
  } catch {
    $original=$_.Exception.Message
    try {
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
      if(Get-Item -LiteralPath $candidate -Force -ErrorAction SilentlyContinue){
        Remove-Item -LiteralPath $candidate -Force
      }
    } catch {
      throw "ROLLBACK INCOMPLETE: $($_.Exception.Message); original upgrade error: $original. Preserve recovery artifacts."
    }
    throw "Upgrade failed and previous binding was restored: $original"
  }
  # Cleanup is after commit. A cleanup failure keeps recovery evidence for review.
  Remove-Item -LiteralPath $backup -Force
}
