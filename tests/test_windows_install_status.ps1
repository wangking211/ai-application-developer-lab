# Actual NTFS fixture; intentionally no registered SCM service.
$ErrorActionPreference='Stop'
$PSNativeCommandUseErrorActionPreference=$false
$instance="test-$([guid]::NewGuid().ToString('N'))"
$root=Join-Path ([IO.Path]::GetTempPath()) "mindos-status-$instance"
$release=Join-Path $root 'releases\abcdef123456'
$current=Join-Path $root "instances\$instance\current"
$oldProgramData=$env:ProgramData
$lock=$null
try {
  $env:ProgramData=Join-Path $root 'programdata'
  New-Item -ItemType Directory -Force -Path (Join-Path $release 'venv\Scripts'),(Split-Path $current),(Join-Path $env:ProgramData 'MindOSAgent') | Out-Null
  New-Item -ItemType File -Path (Join-Path $release '.install-complete'),(Join-Path $release 'venv\Scripts\python.exe') | Out-Null
  New-Item -ItemType Junction -Path $current -Target $release | Out-Null
  $cfg=Join-Path $env:ProgramData "MindOSAgent\$instance.json"
  Set-Content -LiteralPath $cfg '{"password":"not-for-status-output"}'
  $script=Join-Path $PSScriptRoot '../deploy/agent-node/windows/status.ps1'
  function Read-Status {
    $raw=& pwsh -NoProfile -File $script -Instance $instance -Root $root
    if($LASTEXITCODE -ne 2){throw 'Unregistered fixture must not pass installation checks.'}
    $json=$raw -join "`n"
    if($json.Contains('not-for-status-output')){throw 'Config content was exposed.'}
    return $json | ConvertFrom-Json
  }
  $r=Read-Status
  if($r.current.status -ne 'valid' -or $r.current.release_id -ne 'abcdef123456' -or !$r.current.install_complete){throw 'Valid Junction was not recognized.'}
  if($r.service.status -ne 'not_registered' -or $r.installation_checks_passed -or !$r.config_present){throw 'Unregistered fixture status incorrect.'}
  $pending=Join-Path (Split-Path -Parent $current) 'upgrade.pending.json'
  Set-Content -LiteralPath $pending 'untrusted journal contents'
  $r=Read-Status
  if(!$r.upgrade_journal_pending -or !$r.recovery_required -or $r.installation_checks_passed){throw 'Pending journal not detected.'}
  if((Get-Content -LiteralPath $pending) -ne 'untrusted journal contents'){throw 'Status changed journal.'}
  New-Item -ItemType Junction -Path "$current.rollback" -Target $release | Out-Null
  $lock=[IO.File]::Open((Join-Path $root 'lifecycle.lock'),[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
  $r=Read-Status
  if(!$r.recovery_required -or $r.recovery_artifacts.rollback.status -ne 'valid' -or $r.lifecycle_lock -ne 'held_or_unavailable'){throw 'Pending recovery or held lock not detected.'}
  if(!(Test-Path "$current.rollback") -or (Get-Content -Raw $cfg) -notmatch 'not-for-status-output'){throw 'Read-only inspection changed evidence.'}
  Write-Host 'PASS Windows status / recovery evidence / held lock / config redaction'
} finally {
  if($lock){$lock.Dispose()}
  $env:ProgramData=$oldProgramData
  foreach($link in @($current,"$current.rollback")){
    if(Get-Item -LiteralPath $link -Force -ErrorAction SilentlyContinue){Remove-Item -LiteralPath $link -Force}
  }
  if(Test-Path $root){Remove-Item -LiteralPath $root -Recurse -Force}
}

# The inspected child intentionally returns 2 for the unregistered fixture.
# A successful harness must reset that expected child exit status for Actions.
exit 0
