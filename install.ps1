# Gensh installer: creates Desktop + Start Menu shortcuts and launches the app.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$vbs  = Join-Path $root "Gensh.vbs"
$ico  = Join-Path $root "web\img\gensh.ico"

if (-not (Test-Path $ico)) {
  try { python (Join-Path $root "gen_icon.py") | Out-Null } catch {}
}

$ws = New-Object -ComObject WScript.Shell
function New-GenshLink([string]$path) {
  $dir = Split-Path -Parent $path
  if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
  $sc = $ws.CreateShortcut($path)
  $sc.TargetPath = Join-Path $env:WINDIR "System32\wscript.exe"
  $sc.Arguments = '"' + $vbs + '"'
  $sc.WorkingDirectory = $root
  if (Test-Path $ico) { $sc.IconLocation = "$ico,0" }
  $sc.Description = "Gensh - Movies and Series"
  $sc.Save()
  Write-Host "shortcut: $path"
}

$desktop = [Environment]::GetFolderPath("Desktop")
$start   = [Environment]::GetFolderPath("Programs")
New-GenshLink (Join-Path $desktop "Gensh.lnk")
New-GenshLink (Join-Path $start "Gensh.lnk")

Write-Host "Gensh installed. Launching..."
Start-Process -FilePath (Join-Path $env:WINDIR "System32\wscript.exe") -ArgumentList ('"' + $vbs + '"')
