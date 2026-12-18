#!/usr/bin/env bash
# Installs YouTool's optional AI tools into YouTool's own Python environment (about 1 GB).
# Run from the tray menu (Install AI tools...) or by install.sh. --yes: don't wait for Enter.
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/youtool"
PY="$DATA/venv/bin/python"
pause() { [ "${1:-}" = "--yes" ] || read -rp "Press Enter to close. " _ || true; }

echo "Installing PyTorch (CPU) + Transformers (style guess, thumbnail upscaling),"
echo "Beat This! (beat mapping) and pylibrb (Rubber Band time-stretching)."
echo "This downloads about 1 GB. The models themselves (about 400 MB) download"
echo "into $DATA/models the first time they are used."
echo
# PyPI's Linux torch includes CUDA (several GB); the CPU build is much smaller.
if ! "$PY" -m pip install --disable-pip-version-check -U torch --index-url https://download.pytorch.org/whl/cpu; then
  echo; echo "PyTorch didn't install. Check your internet connection and try again from the tray menu."
  pause "$@"; exit 1
fi
ok=1
"$PY" -m pip install --disable-pip-version-check -U transformers beat_this || ok=0
"$PY" -m pip install --disable-pip-version-check -U pylibrb \
  || echo "pylibrb (tempo fix) isn't available for this system; everything else still works."
echo
if [ $ok = 1 ]; then
  echo "Done. YouTool restarts its server to pick up the AI tools."
else
  echo "Some AI tools didn't install; try again from the tray menu."
fi
pause "$@"
[ $ok = 1 ]
