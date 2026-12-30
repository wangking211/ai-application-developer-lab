[CmdletBinding()]
param(
 [Parameter(Mandatory=$true)][string]$Source,
 [Parameter(Mandatory=$true)][string]$Config,
 [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$')][string]$Instance,
 [string]$Root='C:\MindOSAgent',
 [string]$WinSW='',
 [string]$ServiceAccount=''
)
$ErrorActionPreference='Stop'
$who=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if(-not $who.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Run elevated.'}
New-Item -ItemType Directory -Force $Root | Out-Null
$lock=[IO.File]::Open("$Root\lifecycle.lock",[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
try {
$instanceRoot="$Root\instances\$Instance"
$serviceName="MindOSAgentNode-$Instance"
if(Get-Service $serviceName -ErrorAction SilentlyContinue){throw 'Service is already registered; use upgrade.ps1 to preserve the service identity.'}
if(Get-Item -LiteralPath "$instanceRoot\upgrade.pending.json" -Force -ErrorAction SilentlyContinue){throw "Pending upgrade journal; inspect before install."}
foreach($suffix in @('rollback','next','failed')){
 if(Get-Item -LiteralPath "$instanceRoot\current.$suffix" -Force -ErrorAction SilentlyContinue){throw 'Pending upgrade recovery artifact; inspect before install.'}
}
$Source=(Resolve-Path $Source).Path
$Config=(Resolve-Path $Config).Path
if(!(Test-Path "$Source\requirements.txt") -or !(Test-Path "$Source\lab_app\agent\node_cli.py")){throw 'Invalid Agent Node source directory.'}
$d=Get-Content -Raw $Config | ConvertFrom-Json
foreach($k in @('server_url','tenant_id','runtime_id','runtime_version','capabilities','workspace_root','state_db','repositories','coding_agent')){if($null -eq $d.$k){throw "Missing config field: $k"}}
if($d.node_secret -or $d.password){throw 'Do not put secrets in JSON config.'}
if(!(Get-Command python -ErrorAction SilentlyContinue) -or !(Get-Command git -ErrorAction SilentlyContinue)){throw 'Python 3.11+ and Git are required.'}
$v=python -c "import sys;print('%d.%d'%sys.version_info[:2])"
if([version]$v -lt [version]'3.11'){throw 'Python 3.11+ required.'}
$releases="$Root\releases";$cfgDir="$env:ProgramData\MindOSAgent";$dataDir="$cfgDir\data\$Instance";$serviceDir="$Root\service"
New-Item -ItemType Directory -Force -Path $releases,$cfgDir,$dataDir,$serviceDir | Out-Null
$nodeConfig="$cfgDir\$Instance.json"
if(!(Test-Path $nodeConfig)){Copy-Item $Config $nodeConfig}else{Write-Host "Preserving existing config: $nodeConfig"}
if($ServiceAccount){
  & icacls $nodeConfig /grant "$ServiceAccount`:F" | Out-Null
  if($LASTEXITCODE -ne 0){throw 'Could not grant service account access to this Node config.'}
  & icacls $dataDir /grant "$ServiceAccount`:(OI)(CI)M" /T | Out-Null
  if($LASTEXITCODE -ne 0){throw 'Could not grant service account access to this Node instance data directory.'}
} else { Write-Warning 'Pass -ServiceAccount DOMAIN\\user (or .\\user) and grant it access to the config/data directory before enrollment.' }
$sha='';try{$sha=(git -C $Source rev-parse --short=12 HEAD).Trim()}catch{}
if(!$sha){$sha=Get-Date -Format yyyyMMddHHmmss}
$release="$releases\$sha";$marker="$release\.install-complete"
if(!(Test-Path $marker)){
 if(Test-Path $release){throw 'Incomplete existing release; inspect before retrying. Do not overwrite a shared release.'}
 New-Item -ItemType Directory -Force $release | Out-Null
 Get-ChildItem -Force $Source | Where-Object {$_.Name -notin @('.git','.venv','venv','__pycache__')} | Copy-Item -Destination $release -Recurse -Force
 python -m venv "$release\venv"
 if($LASTEXITCODE -ne 0){throw 'Venv creation failed.'}
 & "$release\venv\Scripts\python.exe" -m pip install -r "$release\requirements.txt"
 if($LASTEXITCODE -ne 0){throw 'Dependency installation failed.'}
 & "$release\venv\Scripts\python.exe" -m compileall -q "$release\lab_app"
 if($LASTEXITCODE -ne 0){throw 'Python compile check failed.'}
 New-Item -ItemType File $marker | Out-Null
}
$instanceRoot="$Root\instances\$Instance";$current="$instanceRoot\current";$serviceName="MindOSAgentNode-$Instance"
New-Item -ItemType Directory -Force $instanceRoot | Out-Null
$serviceExe="$serviceDir\$serviceName.exe";$serviceXml="$serviceDir\$serviceName.xml"
if(Test-Path $current){Remove-Item $current -Force}
New-Item -ItemType Junction -Path $current -Target $release | Out-Null
if(!$WinSW -or !(Test-Path $WinSW)){
 Write-Warning 'Release installed; WinSW service registration skipped. Supply an approved, signature-verified WinSW binary with -WinSW.'
 exit 0
}
Copy-Item $WinSW $serviceExe -Force
$xml=@"
<service>
 <id>$serviceName</id>
 <name>MindOS Agent Node ($Instance)</name>
 <description>MindOS Agent Node worker</description>
 <executable>$current\venv\Scripts\python.exe</executable>
 <arguments>-m lab_app.agent.node_cli run --config "$nodeConfig"</arguments>
 <workingdirectory>$current</workingdirectory>
 <startmode>Manual</startmode>
 <onfailure action="restart" delay="10 sec"/>
 <stoptimeout>30 sec</stoptimeout>
 <logpath>$dataDir\logs</logpath>
 <log mode="roll-by-size"><sizeThreshold>10240</sizeThreshold><keepFiles>8</keepFiles></log>
</service>
"@
Set-Content $serviceXml $xml -Encoding UTF8
New-Item -ItemType Directory -Force "$dataDir\logs" | Out-Null
Push-Location $serviceDir
try{& $serviceExe install;if($LASTEXITCODE -ne 0){throw 'WinSW install failed.'}}finally{Pop-Location}
if(!$d.node_id -or !$d.instance_id){
 Write-Host 'Installed but not started. Configure the Windows service Log On identity to match -ServiceAccount before enrollment/start.'
 Write-Host "Enroll using the same identity that will run the service: $current\venv\Scripts\python.exe -m lab_app.agent.node_cli enroll --config $nodeConfig"
 exit 0
}
Write-Warning 'Service registered but not started. Verify service Log On identity matches Windows Credential Manager identity before starting.'
Write-Host "Installed service: $serviceName"
} finally { $lock.Dispose() }

