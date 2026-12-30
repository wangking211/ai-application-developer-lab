[CmdletBinding()]
param(
 [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$')][string]$Instance,
 [string]$Root='C:\MindOSAgent'
)
$ErrorActionPreference='Stop'
$who=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if(-not $who.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Run elevated.'}
New-Item -ItemType Directory -Force $Root | Out-Null
$lock=[IO.File]::Open("$Root\lifecycle.lock",[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
try {
$name="MindOSAgentNode-$Instance";$serviceDir="$Root\service";$exe="$serviceDir\$name.exe";$instanceRoot="$Root\instances\$Instance"
if(Get-Item -LiteralPath "$instanceRoot\upgrade.pending.json" -Force -ErrorAction SilentlyContinue){throw "Pending upgrade journal; inspect before uninstall."}
foreach($suffix in @('rollback','next','failed')){
 if(Get-Item -LiteralPath "$instanceRoot\current.$suffix" -Force -ErrorAction SilentlyContinue){throw 'Pending upgrade recovery artifact; inspect before uninstall.'}
}
$s=Get-Service $name -ErrorAction SilentlyContinue
if($s -and $s.Status -ne 'Stopped'){Stop-Service $name; (Get-Service $name).WaitForStatus('Stopped',[TimeSpan]::FromSeconds(30))}
if(Test-Path $exe){Push-Location $serviceDir;try{& $exe uninstall;if($LASTEXITCODE -ne 0){throw 'WinSW uninstall returned non-zero.'}}finally{Pop-Location}}
if(Get-Service $name -ErrorAction SilentlyContinue){throw 'Service remains registered; refusing to remove its files.'}
if(Test-Path $exe){Remove-Item $exe -Force}
if(Test-Path "$serviceDir\$name.xml"){Remove-Item "$serviceDir\$name.xml" -Force}
if(Get-Item -LiteralPath "$instanceRoot\current" -Force -ErrorAction SilentlyContinue){
 if((Get-Item -LiteralPath "$instanceRoot\current" -Force).LinkType -ne 'Junction'){throw 'Current binding is not a Junction.'}
 Remove-Item -LiteralPath "$instanceRoot\current" -Force
}
if((Test-Path $instanceRoot) -and !(Get-ChildItem -LiteralPath $instanceRoot -Force)){Remove-Item -LiteralPath $instanceRoot}
Write-Host 'Other Agent Node services remain unaffected; all application releases were preserved for explicit cleanup.'
Write-Host 'Removed selected service registration.'
Write-Host "Preserved: $env:ProgramData\MindOSAgent\$Instance.json, Windows Credential Manager entries,"
Write-Host '           Node state/worktrees and registered Git checkouts. Review and remove separately if intended.'
} finally { $lock.Dispose() }

