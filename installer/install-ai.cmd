@echo off
rem Installs YouTool's optional AI tools into YouTool's own Python (about 1 GB download).
rem Run from the tray menu (Install AI tools...) or by setup when "AI tools" is ticked.
title YouTool - install AI tools
cd /d "%~dp0"
echo Installing PyTorch (CPU) + Transformers (style guess, thumbnail upscaling),
echo Beat This! (beat mapping) and pylibrb (Rubber Band time-stretching).
echo This downloads about 1 GB. The models themselves (about 400 MB) download
echo into %LOCALAPPDATA%\YouTool\models the first time they are used.
echo.
"%~dp0python\python.exe" -m pip install --no-warn-script-location --disable-pip-version-check -U ^
  torch transformers beat_this pylibrb
if errorlevel 1 (
  echo.
  echo Something went wrong. Check your internet connection and try again from the tray menu.
  if not "%1"=="/nopause" pause
  exit /b 1
)
echo.
echo Done. YouTool restarts its server to pick up the AI tools.
if not "%1"=="/nopause" timeout /t 5
exit /b 0
