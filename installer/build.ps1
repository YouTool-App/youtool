# Builds the YouTool installer: installer\Output\YouTool-Setup-<version>.exe
#
#   powershell -ExecutionPolicy Bypass -File installer\build.ps1
#
# Needs: the Python launcher (py) with the same minor version as $PyVersion (used only to run pip),
#        Inno Setup 6 (winget install JRSoftware.InnoSetup --scope user), internet access.
# Downloads (cached in installer\cache): the Python embeddable zip, ffmpeg (gyan.dev essentials)
# and deno (yt-dlp's JavaScript runtime for YouTube).
param(
  [string]$PyVersion = '3.14.11',
  [string]$Version   = '1.0.0',
  [switch]$Clean
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$here  = Split-Path -Parent $MyInvocation.MyCommand.Path
$root  = Split-Path -Parent $here
$cache = Join-Path $here 'cache'
$stage = Join-Path $here 'build\app'
New-Item -ItemType Directory -Force $cache | Out-Null
if ($Clean -or (Test-Path $stage)) { Remove-Item -Recurse -Force (Join-Path $here 'build') -ErrorAction SilentlyContinue }
New-Item -ItemType Directory -Force $stage, "$stage\bin" | Out-Null

function Get-Cached($url, $name) {
  $f = Join-Path $cache $name
  if (-not (Test-Path $f)) { Write-Host "Downloading $url"; Invoke-WebRequest $url -OutFile "$f.part"; Move-Item "$f.part" $f }
  return $f
}
function Expand-To($zip, $name) {
  $d = Join-Path $cache $name
  if (-not (Test-Path $d)) { Expand-Archive $zip -DestinationPath $d }
  return $d
}

# 1. Private Python (embeddable distribution)
$pyZip = Get-Cached "https://www.python.org/ftp/python/$PyVersion/python-$PyVersion-embed-amd64.zip" "python-$PyVersion-embed-amd64.zip"
Expand-Archive $pyZip -DestinationPath "$stage\python"
$pth = Get-ChildItem "$stage\python" -Filter 'python*._pth' | Select-Object -First 1
$zipName = (Get-ChildItem "$stage\python" -Filter 'python*.zip' | Select-Object -First 1).Name
# With a ._pth file only these folders are on sys.path (user site-packages stay off, so the
# user's own Python packages never leak in). '..' is the app folder, for 'import tagger' etc.
Set-Content $pth.FullName -Encoding ascii -Value @($zipName, '.', 'Lib\site-packages', '..', 'import site')
# 'import site' still adds the user's %APPDATA%\Python\PythonXY\site-packages; take it back out so
# nothing from the user's own Python is ever imported (or treated as installed by pip).
New-Item -ItemType Directory -Force "$stage\python\Lib\site-packages" | Out-Null
Set-Content "$stage\python\Lib\site-packages\sitecustomize.py" -Encoding ascii -Value @(
  'import os, site, sys',
  'if site.USER_SITE:',
  '    sys.path[:] = [p for p in sys.path if os.path.normcase(p) != os.path.normcase(site.USER_SITE)]',
  'site.ENABLE_USER_SITE = False')

# 2. Packages, installed by the host pip into the private Python's site-packages
$mm = ($PyVersion -split '\.')[0..1] -join '.'
$site = "$stage\python\Lib\site-packages"
# The host Python that runs pip: the py launcher if present (a desktop), else 'python' when it is
# the same minor version (GitHub's build machines, set up by actions/setup-python).
if (Get-Command py -ErrorAction SilentlyContinue) { $hostExe = 'py'; $hostArgs = @("-$mm") } else { $hostExe = 'python'; $hostArgs = @() }
$hostVer = & $hostExe @hostArgs -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ($hostVer -ne $mm) { throw "Need Python $mm to run pip (found $hostVer)" }
& $hostExe @hostArgs -m pip install --disable-pip-version-check --no-warn-script-location --only-binary=:all: `
  --target $site pip 'yt-dlp[default]' numpy pillow truststore pystray
if ($LASTEXITCODE) { throw 'pip install failed' }
Remove-Item -Recurse -Force "$site\bin" -ErrorAction SilentlyContinue   # --target script shims point at the host Python

# 3. ffmpeg + ffprobe, deno
$ff = Expand-To (Get-Cached 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip' 'ffmpeg-release-essentials.zip') 'ffmpeg'
Get-ChildItem $ff -Recurse -Include ffmpeg.exe, ffprobe.exe | Copy-Item -Destination "$stage\bin"
$dn = Expand-To (Get-Cached 'https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip' 'deno-x86_64-pc-windows-msvc.zip') 'deno'
Copy-Item "$dn\deno.exe" "$stage\bin"

# 4. The app itself
# Every module next to app.py (new ones are picked up automatically), the page and the icons.
# User data (downloads, setlists.json, Seamless Sets, models, logs) is never copied.
Get-ChildItem $root -File -Filter '*.py' | Copy-Item -Destination $stage
foreach ($f in 'index.html', 'youtool.ico', 'youtool.png') {
  Copy-Item (Join-Path $root $f) $stage
}
Copy-Item (Join-Path $here 'install-ai.cmd') $stage
# The version the app and tray report (the tray uses it to spot an older copy on the same port)
[IO.File]::WriteAllText((Join-Path $stage 'version.txt'), $Version)

# 5. Smoke test the staged app: imports work with only the private Python
& "$stage\python\python.exe" -c "import yt_dlp, numpy, PIL, pystray, truststore, tagger, enrich, beats, setlists; print('staged python ok', yt_dlp.version.__version__)"
if ($LASTEXITCODE) { throw 'staged Python cannot import the app' }

# 6. Compile the installer
$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe") |
  Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw 'Inno Setup 6 not found: winget install JRSoftware.InnoSetup --scope user' }
& $iscc "/DAppVersion=$Version" "/DStage=$stage" "/DRoot=$root" (Join-Path $here 'youtool.iss')
if ($LASTEXITCODE) { throw 'ISCC failed' }
Get-ChildItem (Join-Path $here 'Output') | Select-Object Name, @{n='MB'; e={[math]::Round($_.Length / 1MB, 1)}}
