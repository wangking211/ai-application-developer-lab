[CmdletBinding()]
param(
 [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$')][string]$Instance,
 [string]$Root='C:\MindOSAgent'
)
$ErrorActionPreference='Stop'
$who=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if(-not $who.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Run elevated.'}
$name="MindOSAgentNode-$Instance";$serviceDir="$Root\service";$exe="$serviceDir\$name.exe"
$s=Get-Service $name -ErrorAction SilentlyContinue
if($s -and $s.Status -ne 'Stopped'){Stop-Service $name -Force}
if(Test-Path $exe){Push-Location $serviceDir;try{& $exe uninstall;if($LASTEXITCODE -ne 0){Write-Warning 'WinSW uninstall returned non-zero.'}}finally{Pop-Location}}
if(Test-Path $exe){Remove-Item $exe -Force}
if(Test-Path "$serviceDir\$name.xml"){Remove-Item "$serviceDir\$name.xml" -Force}
$others=Get-Service -Name 'MindOSAgentNode-*' -ErrorAction SilentlyContinue
if($others){
 Write-Host 'Other Agent Node services remain; shared application releases were preserved.'
} else {
 if(Test-Path "$Root\current"){Remove-Item "$Root\current" -Force}
 if(Test-Path "$Root\releases"){Remove-Item "$Root\releases" -Recurse -Force}
 Write-Host 'Removed shared application releases.'
}
Write-Host 'Removed selected service registration.'
Write-Host "Preserved: $env:ProgramData\MindOSAgent\$Instance.json, Windows Credential Manager entries,"
Write-Host '           Node state/worktrees and registered Git checkouts. Review and remove separately if intended.'
