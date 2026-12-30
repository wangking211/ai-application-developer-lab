[CmdletBinding()]
param(
  [Parameter(Mandatory=$true)][string]$Source,
  [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$')][string]$Instance,
  [string]$Root='C:\MindOSAgent',
  [ValidateRange(5,300)][int]$HealthTimeoutSeconds=30,
  [ValidatePattern('^[a-f0-9]{32}$')][string]$MaintenanceId,
  [switch]$DrainConfirmedByOperator
)
$ErrorActionPreference='Stop'
if($PSVersionTable.PSVersion.Major -lt 7){throw 'PowerShell 7 or later is required for reliable Junction target inspection.'}
$principal=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if(-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Run elevated.'}
$Source=(Resolve-Path $Source).Path
if(!(Test-Path "$Source\requirements.txt") -or !(Test-Path "$Source\lab_app\agent\node_cli.py")){throw 'Invalid Agent Node source directory.'}
$serviceName="MindOSAgentNode-$Instance"
$serviceDir="$Root\service"
$serviceExe="$serviceDir\$serviceName.exe"
$instanceRoot="$Root\instances\$Instance"
$current="$instanceRoot\current"
if(!(Test-Path $serviceExe) -or !(Get-Service $serviceName -ErrorAction SilentlyContinue)){throw "Installed service not found: $serviceName"}
if(!(Test-Path $current)){throw "Current instance release binding not found: $current"}
$lockPath="$Root\lifecycle.lock"
$lock=$null
try{$lock=[IO.File]::Open($lockPath,[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)}catch{throw "Another Agent Node lifecycle operation is running"}
try {
  if(!(Get-Command git -ErrorAction SilentlyContinue)){throw 'Git is required to create reproducible release identifiers.'}
  $dirty=git -C $Source status --porcelain
  if($LASTEXITCODE -ne 0){throw 'Could not inspect source repository status.'}
  if($dirty){throw 'Source checkout has uncommitted changes; commit or clean it before upgrading.'}
  $sha=(git -C $Source rev-parse HEAD)
  if($LASTEXITCODE -ne 0 -or $sha -notmatch '^[a-f0-9]{40,64}$'){throw 'Could not resolve source commit SHA.'}
  $top=(git -C $Source rev-parse --show-toplevel)
  if($LASTEXITCODE -ne 0 -or (Resolve-Path $top).Path -ne $Source){throw 'Source must be the Git checkout root.'}
  $cfg="$env:ProgramData\MindOSAgent\$Instance.json"
  if(!(Test-Path -LiteralPath $cfg -PathType Leaf)){throw "Instance config missing: $cfg"}
  if(Get-Item -LiteralPath "$instanceRoot\upgrade.pending.json" -Force -ErrorAction SilentlyContinue){throw "Pending upgrade journal; run read-only repair planner."}
  foreach($suffix in @('rollback','next','failed')){
    if(Get-Item -LiteralPath "$current.$suffix" -Force -ErrorAction SilentlyContinue){throw "Pending recovery artifact: $current.$suffix"}
  }
  if(!(Get-Command tar.exe -ErrorAction SilentlyContinue)){throw 'tar.exe is required.'}
  # Unique final directory: do not delete or rebuild an existing shared release.
  # A venv cannot be moved after creation.
  $release="$Root\releases\$sha-upgrade-$([guid]::NewGuid().ToString('N'))"
  $archive="$release.tar"
  New-Item -ItemType Directory $release | Out-Null
  git -C $Source archive --format=tar -o $archive $sha
  if($LASTEXITCODE -ne 0){throw 'Git archive failed.'}
  & tar.exe -xf $archive -C $release
  if($LASTEXITCODE -ne 0){throw 'Git archive extraction failed.'}
  Remove-Item -LiteralPath $archive -Force
  python -m venv "$release\venv"
  if($LASTEXITCODE -ne 0){throw 'New release venv creation failed.'}
  & "$release\venv\Scripts\python.exe" -m pip install -r "$release\requirements.txt"
  if($LASTEXITCODE -ne 0){throw 'New release dependency installation failed.'}
  & "$release\venv\Scripts\python.exe" -m compileall -q "$release\lab_app"
  if($LASTEXITCODE -ne 0){throw 'New release compile check failed.'}
  New-Item -ItemType File "$release\.install-complete" | Out-Null
  # Credential Manager is per-user. The elevated installer must not inspect secrets.
  # Check only service liveness; verify actual service identity and MindOS readiness separately.
  $oldService=Get-Service $serviceName
  if($oldService.Status -notin @('Running','Stopped')){throw 'Service must be Running or Stopped before upgrade.'}
  $wasRunning=$oldService.Status -eq 'Running'
  # Elevated Windows installer cannot read another user's Credential Manager.
  # Require an explicit operator attestation of a matching drained API result.
  # This is not an automated verification; never pass secrets to the installer.
  if($wasRunning -and (!$MaintenanceId -or !$DrainConfirmedByOperator)){
    throw 'Running service requires MaintenanceId and DrainConfirmedByOperator after verifying the matching server drain status. No service was stopped.'
  }
  $stopSelected={
    if((Get-Service $serviceName).Status -ne 'Stopped'){Stop-Service $serviceName}
    $deadline=(Get-Date).AddSeconds(30)
    do { Start-Sleep -Milliseconds 250; $svc=Get-Service $serviceName } while($svc.Status -ne 'Stopped' -and (Get-Date) -lt $deadline)
    if($svc.Status -ne 'Stopped'){throw 'Service did not stop cleanly.'}
  }
  $startSelected={
    if((Get-Service $serviceName).Status -ne 'Running'){Start-Service $serviceName}
  }
  $waitRunning={
    $deadline=(Get-Date).AddSeconds($HealthTimeoutSeconds)
    do { Start-Sleep -Seconds 1; $svc=Get-Service $serviceName } while($svc.Status -ne 'Running' -and (Get-Date) -lt $deadline)
    if($svc.Status -ne 'Running'){throw 'Service failed to reach Running state.'}
    Start-Sleep -Seconds 10
    if((Get-Service $serviceName).Status -ne 'Running'){throw 'Service exited during stability window.'}
  }
  . "$PSScriptRoot\upgrade-transaction.ps1"
  $journal=Join-Path $PSScriptRoot '../upgrade_journal.py'
  $runningFlag=if($wasRunning){'1'}else{'0'}
  $journalArgs=@('--root',$Root,'--instance',$Instance)
  $beginArgs=@('begin','--candidate',(Split-Path -Leaf $release),'--was-running',$runningFlag)
  if($MaintenanceId){$beginArgs+=@('--maintenance-id',$MaintenanceId)}
  $journalId=python $journal @journalArgs @beginArgs
  if($LASTEXITCODE -ne 0 -or $journalId -notmatch '^[a-f0-9]{32}$'){throw 'Unable to persist upgrade journal; service not stopped.'}
  $journalStep={
    param([string]$Phase)
    python $journal @journalArgs stage $journalId $Phase
    if($LASTEXITCODE -ne 0){throw 'Could not persist journal phase.'}
  }
  $journalArchive={
    python $journal @journalArgs archive $journalId
    if($LASTEXITCODE -ne 0){throw 'Could not archive journal; inspect pending recovery evidence.'}
  }
  Invoke-NodeUpgradeSwitch -Current $current -Release $release -WasRunning $wasRunning -StopSelected $stopSelected -StartSelected $startSelected -WaitRunning $waitRunning -JournalStep $journalStep -JournalArchive $journalArchive
  if($wasRunning){
    Write-Warning 'Service liveness passed. Confirm Node heartbeat and task-claim readiness from MindOS before closing the maintenance window.'
  }else{
    Write-Warning 'Instance was stopped; only the release binding was updated. Start and verify readiness separately.'
  }
  Write-Output "Upgrade binding committed: instance=$Instance commit=$sha release=$release"
} finally {
  if($lock){$lock.Dispose()}
}


