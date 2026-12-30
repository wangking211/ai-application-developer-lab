[CmdletBinding()]
param(
  [Parameter(Mandatory=$true)][string]$Source,
  [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$')][string]$Instance,
  [string]$Root='C:\MindOSAgent',
  [ValidateRange(5,300)][int]$HealthTimeoutSeconds=30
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
$lockPath="$Root\upgrade-$Instance.lock"
$lock=$null
try{$lock=[IO.File]::Open($lockPath,[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)}catch{throw "Another upgrade is running for $Instance"}
try {
  if(!(Get-Command git -ErrorAction SilentlyContinue)){throw 'Git is required to create reproducible release identifiers.'}
  $dirty=git -C $Source status --porcelain
  if($LASTEXITCODE -ne 0){throw 'Could not inspect source repository status.'}
  if($dirty){throw 'Source checkout has uncommitted changes; commit or clean it before upgrading.'}
  $sha=(git -C $Source rev-parse --short=12 HEAD 2>$null)
  if($LASTEXITCODE -ne 0 -or !$sha){throw 'Could not resolve source commit SHA.'}else{$sha=$sha.Trim()}
  $release="$Root\releases\$sha"
  $marker="$release\.install-complete"
  $oldItem=Get-Item $current -Force
  $oldTarget=[string]$oldItem.Target
  if(!$oldTarget){throw 'Could not resolve current Junction target; refusing non-reversible upgrade.'}
  $oldService=Get-Service $serviceName
  $wasRunning=$oldService.Status -eq 'Running'
  $backup="$instanceRoot\current.rollback"
  $candidate="$instanceRoot\current.next"
  $failed="$instanceRoot\current.failed"
  if(Test-Path $backup){throw "Rollback binding already exists: $backup; inspect before retrying."}
  if(Test-Path $candidate){Remove-Item $candidate -Force}
  if(Test-Path $failed){Remove-Item $failed -Force}
  if(!(Test-Path $marker)){
    if(Test-Path $release){Remove-Item $release -Recurse -Force}
    New-Item -ItemType Directory -Force $release | Out-Null
    Get-ChildItem -Force $Source | Where-Object {$_.Name -notin @('.git','.venv','venv','__pycache__')} | Copy-Item -Destination $release -Recurse -Force
    python -m venv "$release\venv"
    & "$release\venv\Scripts\python.exe" -m pip install -r "$release\requirements.txt"
    if($LASTEXITCODE -ne 0){throw 'New release dependency installation failed.'}
    & "$release\venv\Scripts\python.exe" -m compileall -q "$release\lab_app"
    if($LASTEXITCODE -ne 0){throw 'New release compile check failed.'}
    New-Item -ItemType File $marker | Out-Null
  }
  $cfg="$env:ProgramData\MindOSAgent\$Instance.json"
  if(!(Test-Path $cfg)){throw "Instance config missing: $cfg"}
  # Do not run node_cli check as the elevated installer identity: Windows Credential
  # Manager is per-user. The real service process must prove it can read its own
  # credential after start; this script verifies service liveness, not API readiness.
  New-Item -ItemType Junction -Path $candidate -Target $release | Out-Null

  try {
    if($wasRunning){Stop-Service $serviceName -Force}
    $deadline=(Get-Date).AddSeconds(20)
    do { Start-Sleep -Milliseconds 250; $svc=Get-Service $serviceName } while($svc.Status -ne 'Stopped' -and (Get-Date) -lt $deadline)
    if($svc.Status -ne 'Stopped'){throw 'Service did not stop cleanly.'}
    Rename-Item -Path $current -NewName 'current.rollback'
    Rename-Item -Path $candidate -NewName 'current'
    if($wasRunning){
      Start-Service $serviceName
      $deadline=(Get-Date).AddSeconds($HealthTimeoutSeconds)
      do { Start-Sleep -Seconds 1; $svc=Get-Service $serviceName } while($svc.Status -ne 'Running' -and (Get-Date) -lt $deadline)
      if($svc.Status -ne 'Running'){throw 'Service failed to reach Running state after upgrade.'}
      Start-Sleep -Seconds 10
      $svc=Get-Service $serviceName
      if($svc.Status -ne 'Running'){throw 'Service exited during post-start stability window.'}
    }
    Remove-Item $backup -Force
    Write-Warning 'Service liveness passed. Confirm Node heartbeat and task-claim readiness from MindOS before closing the maintenance window.'
    Write-Output "Upgrade succeeded: instance=$Instance release=$sha previous=$oldTarget"
  } catch {
    $upgradeError=$_.Exception.Message
    if((Get-Service $serviceName).Status -ne 'Stopped'){Stop-Service $serviceName -Force -ErrorAction SilentlyContinue}
    if(Test-Path $backup){
      if(Test-Path $current){Rename-Item -Path $current -NewName 'current.failed' -ErrorAction SilentlyContinue}
      Rename-Item -Path $backup -NewName 'current' -ErrorAction Stop
    }
    if($wasRunning){
      if((Get-Service $serviceName).Status -ne 'Running'){Start-Service $serviceName -ErrorAction Stop}
      $deadline=(Get-Date).AddSeconds($HealthTimeoutSeconds)
      do { Start-Sleep -Seconds 1; $svc=Get-Service $serviceName } while($svc.Status -ne 'Running' -and (Get-Date) -lt $deadline)
      if($svc.Status -ne 'Running'){throw "Upgrade failed ($upgradeError); rollback restored old binding but service did not recover."}
    }
    throw "Upgrade failed and previous binding was restored: $upgradeError"
  }
} finally {
  if($lock){$lock.Dispose()}
}
