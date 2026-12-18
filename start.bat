@echo off
title YouTool
cd /d "%~dp0"
python -c "import yt_dlp" 2>nul || python -m pip install -U "yt-dlp[default]"
python app.py %*
pause
