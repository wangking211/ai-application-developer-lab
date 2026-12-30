# Test real Junctions on a Windows runner, but mock SCM lifecycle callbacks.
$ErrorActionPreference='Stop'
. "$PSScriptRoot/../deploy/agent-node/windows/upgrade-transaction.ps1"
function Assert-Equal($actual,$expected,$message){
  if($actual -ne $expected){throw "$message expected=$expected actual=$actual"}
}
foreach($mode in @('success','stopped','stop-fail','start-fail','health-fail','rollback-stop-fail','pending')){
  $root=Join-Path ([IO.Path]::GetTempPath()) "mindos-test-$([guid]::NewGuid().ToString('N'))"
  try{
    $old="$root/old";$new="$root/new";$a="$root/a";$b="$root/b"
    New-Item -ItemType Directory -Path $old,$new,$a,$b -Force | Out-Null
    Set-Content "$old/version.txt" 'old'; Set-Content "$new/version.txt" 'new'
    Set-Content "$a/state.db" 'preserve'; Set-Content "$b/state.db" 'preserve'
    $current="$a/current"
    New-Item -ItemType Junction -Path $current -Target $old | Out-Null
    New-Item -ItemType Junction -Path "$b/current" -Target $old | Out-Null
    if($mode -eq 'pending'){New-Item -ItemType Junction -Path "$current.rollback" -Target $old | Out-Null}
    $state=@{running=($mode -ne 'stopped')}
    $stop={
      if($mode -eq 'rollback-stop-fail' -and (Get-Content "$current/version.txt") -eq 'new'){throw 'Injected rollback stop failure'}
      $state.running=$false
      if($mode -eq 'stop-fail'){throw 'Injected stop failure'}
    }
    $start={
      if($mode -eq 'start-fail' -and (Get-Content "$current/version.txt") -eq 'new'){throw 'Injected start failure'}
      $state.running=$true
    }
    $wait={
      if($mode -in @('health-fail','rollback-stop-fail') -and (Get-Content "$current/version.txt") -eq 'new'){throw 'Injected liveness failure'}
      if(!$state.running){throw 'Expected running service'}
    }
    $failure=''
    try{
      Invoke-NodeUpgradeSwitch -Current $current -Release $new -WasRunning $state.running -StopSelected $stop -StartSelected $start -WaitRunning $wait
    }catch{$failure=$_.Exception.Message}
    $expectedNew=$mode -in @('success','stopped','rollback-stop-fail')
    $expectedVersion=if($expectedNew){'new'}else{'old'}
    Assert-Equal (Get-Content "$current/version.txt") $expectedVersion 'Instance A binding'
    Assert-Equal (Get-Content "$b/current/version.txt") 'old' 'Instance B isolation'
    Assert-Equal (Get-Content "$a/state.db") 'preserve' 'Instance A state'
    Assert-Equal (Get-Content "$b/state.db") 'preserve' 'Instance B state'
    Assert-Equal (Get-Content "$old/version.txt") 'old' 'Old release preserved'
    Assert-Equal (Get-Content "$new/version.txt") 'new' 'New release preserved'
    Assert-Equal $state.running ($mode -ne 'stopped') 'Prior service state'
    if($mode -in @('success','stopped')){Assert-Equal $failure '' 'Unexpected failure'}
    elseif(!$failure){throw "Expected failure for $mode"}
    if($mode -eq 'rollback-stop-fail'){
      if($failure -notmatch 'ROLLBACK INCOMPLETE'){throw "Rollback failure not reported: $failure"}
      Assert-Equal (Get-Content "$current.rollback/version.txt") 'old' 'Recovery binding retained'
    }
    if($mode -eq 'pending'){Assert-Equal (Get-Content "$current.rollback/version.txt") 'old' 'Existing recovery binding preserved'}
    Write-Host "PASS $mode"
  }finally{
    # Explicitly remove junctions before recursively removing fixture directories.
    foreach($link in @("$a/current","$a/current.rollback","$a/current.next","$a/current.failed","$b/current")){
      if(Get-Item -LiteralPath $link -Force -ErrorAction SilentlyContinue){Remove-Item -LiteralPath $link -Force}
    }
    if(Test-Path $root){Remove-Item -LiteralPath $root -Recurse -Force}
  }
}
