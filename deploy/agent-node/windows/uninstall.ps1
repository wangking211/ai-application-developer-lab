[CmdletBinding()]
param(
 [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$')][string]$Instance,
 [string]$Root='C:\MindOSAgent'
)
$ErrorActionPreference='Stop'
$who=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if(-not $who.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Run elevated.'}
$name="MindOSAgentNode-$Instance";$serviceDir="$Root\service";$exe="$serviceDir\$name.exe";$instanceRoot="$Root\instances\$Instance"
$s=Get-Service $name -ErrorAction SilentlyContinue
if($s -and $s.Status -ne 'Stopped'){Stop-Service $name -Force}
if(Test-Path $exe){Push-Location $serviceDir;try{& $exe uninstall;if($LASTEXITCODE -ne 0){Write-Warning 'WinSW uninstall returned non-zero.'}}finally{Pop-Location}}
if(Test-Path $exe){Remove-Item $exe -Force}
if(Test-Path "$serviceDir\$name.xml"){Remove-Item "$serviceDir\$name.xml" -Force}
if(Test-Path "$instanceRoot\current"){Remove-Item "$instanceRoot\current" -Force}
if(Test-Path $instanceRoot){Remove-Item $instanceRoot -Recurse -Force}
$otherInstances=@()
if(Test-Path "$Root\instances"){$otherInstances=@(Get-ChildItem "$Root\instances" -Directory -ErrorAction SilentlyContinue)}
if($otherInstances.Count -gt 0){
 Write-Host 'Other Agent Node services remain; shared application releases were preserved.'
} else {
 if(Test-Path "$Root\releases"){Remove-Item "$Root\releases" -Recurse -Force}
 Write-Host 'Removed shared application releases.'
}
Write-Host 'Removed selected service registration.'
Write-Host "Preserved: $env:ProgramData\MindOSAgent\$Instance.json, Windows Credential Manager entries,"
Write-Host '           Node state/worktrees and registered Git checkouts. Review and remove separately if intended.'
