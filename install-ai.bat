@echo off
title YouTool - install artwork and AI tools
cd /d "%~dp0"
echo Installs Pillow (artwork cleanup), truststore (secure downloads of covers),
echo PyTorch + Transformers (style guess, thumbnail upscaling), Beat This! (beat mapping)
echo and pylibrb (Rubber Band time-stretching, for fixing unsteady tempo).
echo The models themselves (about 400 MB) download into the "models" folder the first time they are used.
echo.
python -m pip install --user -U pillow truststore torch transformers beat_this pylibrb
pause
