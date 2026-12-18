# Creates "YouTool" shortcuts on the Desktop and in the Start menu.
# Run again if you move this folder:  right-click > Run with PowerShell
$here    = Split-Path -Parent $MyInvocation.MyCommand.Path
# Find the real pythonw.exe (no console window). The "python" in WindowsApps is only a
# Microsoft Store stub, so ask the py launcher first and skip anything in WindowsApps.
$pythonw = $null
if (Get-Command py.exe -ErrorAction SilentlyContinue) {
  $exe = (& py.exe -3 -c "import sys; print(sys.executable)" 2>$null)
  if ($exe) { $cand = Join-Path (Split-Path $exe) 'pythonw.exe'; if (Test-Path $cand) { $pythonw = $cand } }
}
if (-not $pythonw) {
  $pythonw = Get-Command pythonw.exe -All -ErrorAction SilentlyContinue |
    Where-Object { $_.Source -notmatch 'WindowsApps' } | Select-Object -First 1 -ExpandProperty Source
}
if (-not $pythonw) { Write-Host "Python isn't installed (pythonw.exe not found)."; exit 1 }
Write-Host "Using $pythonw"

$shell = New-Object -ComObject WScript.Shell
$places = @(
  [Environment]::GetFolderPath('Desktop'),
  (Join-Path ([Environment]::GetFolderPath('Programs')) '')
)
foreach ($dir in $places) {
  $lnk = $shell.CreateShortcut((Join-Path $dir 'YouTool.lnk'))
  $lnk.TargetPath       = $pythonw
  $lnk.Arguments        = "`"$here\app.py`""
  $lnk.WorkingDirectory = $here
  $lnk.IconLocation     = "$here\youtool.ico,0"
  $lnk.Description      = 'YouTool - grab YouTube videos for offline sites'
  $lnk.Save()
  Write-Host "Created $dir\YouTool.lnk"
}
