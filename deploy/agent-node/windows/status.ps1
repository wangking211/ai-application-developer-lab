[CmdletBinding()]
param(
  [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$')][string]$Instance,
  [string]$Root='C:\MindOSAgent',
  [string]$ExpectedServiceAccount=''
)
$ErrorActionPreference='Stop'
if($PSVersionTable.PSVersion.Major -lt 7){throw 'PowerShell 7 or later is required.'}
function Get-BindingStatus([string]$Path,[string]$Releases){
  $result=[ordered]@{status='missing';release_id=$null;install_complete=$false}
  try{
    $item=Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    if(!$item){return $result}
    if($item.LinkType -ne 'Junction'){$result.status='not_junction';return $result}
    $target=Get-Item -LiteralPath ([string]$item.Target) -Force
    if(!$target.PSIsContainer -or $target.LinkType -or $target.Parent.FullName -ne [IO.Path]::GetFullPath($Releases)){
      $result.status='outside_release_root_or_invalid';return $result
    }
    $result.status='valid'
    $result.release_id=if($target.Name -match '^[a-f0-9]{12,64}(-upgrade-[a-f0-9]{32})?$'){$target.Name}else{'nonstandard'}
    $marker=Get-Item -LiteralPath (Join-Path $target.FullName '.install-complete') -Force -ErrorAction SilentlyContinue
    $result.install_complete=[bool]($marker -and !$marker.PSIsContainer -and !$marker.LinkType)
    if(!(Test-Path -LiteralPath (Join-Path $target.FullName 'venv\Scripts\python.exe') -PathType Leaf)){$result.status='python_missing'}
  }catch{$result.status='unresolved'}
  return $result
}
function Resolve-ServiceSid([string]$Account){
  if(!$Account){return $null}
  switch -Regex ($Account){
    '^(LocalSystem|NT AUTHORITY\\SYSTEM)$'{return 'S-1-5-18'}
    '^(LocalService|NT AUTHORITY\\LOCAL ?SERVICE)$'{return 'S-1-5-19'}
    '^(NetworkService|NT AUTHORITY\\NETWORK ?SERVICE)$'{return 'S-1-5-20'}
  }
  if($Account.StartsWith('.\')){$Account="$env:COMPUTERNAME\"+$Account.Substring(2)}
  try{return ([Security.Principal.NTAccount]::new($Account)).Translate([Security.Principal.SecurityIdentifier]).Value}
  catch{return $null}
}
$Root=[IO.Path]::GetFullPath($Root)
$name="MindOSAgentNode-$Instance"
$current=Join-Path $Root "instances\$Instance\current"
$releases=Join-Path $Root 'releases'
$exe=Join-Path $Root "service\$name.exe"
$xml=Join-Path $Root "service\$name.xml"
$config=Join-Path $env:ProgramData "MindOSAgent\$Instance.json"
$cfgItem=Get-Item -LiteralPath $config -Force -ErrorAction SilentlyContinue
$report=[ordered]@{
  schema_version=1;kind='agent_node_installation_status';platform='windows';instance=$Instance
  current=(Get-BindingStatus $current $releases);recovery_artifacts=[ordered]@{};lifecycle_lock='not_present'
  config_present=[bool]($cfgItem -and !$cfgItem.PSIsContainer -and !$cfgItem.LinkType);wrapper_config_valid=$false
  registered_account_sid=$null;identity_non_builtin=$false;identity_match='not_requested'
  service=[ordered]@{status='query_unavailable';pid=$null;wrapper_path_match=$false}
  credential_probe='not_checked';server_readiness='not_checked'
}
foreach($suffix in @('rollback','next','failed')){
  $artifact="$current.$suffix"
  if(Get-Item -LiteralPath $artifact -Force -ErrorAction SilentlyContinue){
    $report.recovery_artifacts[$suffix]=Get-BindingStatus $artifact $releases
  }
}
$lockPath=Join-Path $Root 'lifecycle.lock'
if(Test-Path -LiteralPath $lockPath){
  try{
    $lock=[IO.File]::Open($lockPath,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::ReadWrite)
    $lock.Dispose();$report.lifecycle_lock='not_held_at_snapshot'
  }catch{$report.lifecycle_lock='held_or_unavailable'}
}
try{
  $svc=Get-CimInstance -ClassName Win32_Service -Filter "Name='$name'"
  if($svc){
    $report.service.status=[string]$svc.State
    if($svc.ProcessId -gt 0){$report.service.pid=[int]$svc.ProcessId}
    $report.service.wrapper_path_match=([string]$svc.PathName).Trim('"') -eq $exe
    $sid=Resolve-ServiceSid $svc.StartName
    $report.registered_account_sid=$sid
    $report.identity_non_builtin=[bool]($sid -and $sid -notin @('S-1-5-18','S-1-5-19','S-1-5-20'))
    if($ExpectedServiceAccount){
      $expected=Resolve-ServiceSid $ExpectedServiceAccount
      $report.identity_match=if(!$sid -or !$expected){'unavailable'}elseif($sid -eq $expected){'match'}else{'mismatch'}
    }
  }else{$report.service.status='not_registered'}
}catch{}
if($ExpectedServiceAccount -and $report.identity_match -eq 'not_requested'){$report.identity_match='unavailable'}
try{
  $xmlItem=Get-Item -LiteralPath $xml -Force
  $exeItem=Get-Item -LiteralPath $exe -Force
  if($xmlItem.PSIsContainer -or $xmlItem.LinkType -or $exeItem.PSIsContainer -or $exeItem.LinkType){throw 'Invalid wrapper artifacts.'}
  $settings=[Xml.XmlReaderSettings]::new()
  $settings.DtdProcessing=[Xml.DtdProcessing]::Prohibit
  $settings.XmlResolver=$null
  $reader=[Xml.XmlReader]::Create($xml,$settings)
  try{$doc=[Xml.XmlDocument]::new();$doc.XmlResolver=$null;$doc.Load($reader)}finally{$reader.Dispose()}
  $report.wrapper_config_valid=($doc.service.id -eq $name -and
    $doc.service.executable -eq (Join-Path $current 'venv\Scripts\python.exe') -and
    $doc.service.workingdirectory -eq $current -and
    $doc.service.arguments -eq ('-m lab_app.agent.node_cli run --config "'+$config+'"'))
}catch{}
$report.upgrade_journal_pending=[bool](Get-Item -LiteralPath (Join-Path (Split-Path -Parent $current) "upgrade.pending.json") -Force -ErrorAction SilentlyContinue)
$report.recovery_required=($report.recovery_artifacts.Count -gt 0 -or $report.upgrade_journal_pending)
$report.installation_checks_passed=(
  $report.current.status -eq 'valid' -and $report.current.install_complete -and
  $report.config_present -and $report.wrapper_config_valid -and $report.identity_non_builtin -and
  $report.service.wrapper_path_match -and $report.identity_match -in @('match','not_requested') -and
  !$report.recovery_required -and $report.lifecycle_lock -ne 'held_or_unavailable'
)
$report | ConvertTo-Json -Depth 6
if(!$report.installation_checks_passed){exit 2}
exit 0
