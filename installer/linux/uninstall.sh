#!/usr/bin/env bash
# Removes YouTool. Keeps your downloads folder and your set lists; asks about the AI models.
#   ~/.local/share/youtool/app/uninstall.sh [--yes]     (--yes: keep the models, don't ask)
set -uo pipefail
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/youtool"
PROG="$DATA/app"

pkill -f "$PROG/tray.py" 2>/dev/null
pkill -f "$PROG/app.py" 2>/dev/null
sleep 1

rm -rf "$PROG" "$DATA/venv"
rm -f "$HOME/.local/bin/youtool" \
      "${XDG_DATA_HOME:-$HOME/.local/share}/applications/youtool.desktop" \
      "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/256x256/apps/youtool.png" \
      "${XDG_CONFIG_HOME:-$HOME/.config}/autostart/youtool.desktop" \
      "$DATA/settings.ini" "$DATA"/*.log "$DATA"/tray-*.lock
command -v update-desktop-database >/dev/null && update-desktop-database -q "${XDG_DATA_HOME:-$HOME/.local/share}/applications" 2>/dev/null

if [ -d "$DATA/models" ]; then
  if [ "${1:-}" != "--yes" ] && [ -t 0 ]; then
    read -rp "Also delete the AI models YouTool downloaded ($DATA/models)? [y/N] " a || true
    [[ "${a:-n}" =~ ^[Yy] ]] && rm -rf "$DATA/models"
  fi
fi
rmdir "$DATA" 2>/dev/null

echo "YouTool is uninstalled. Your downloads folder was not touched."
[ -f "$DATA/setlists.json" ] && echo "Your set lists are kept in $DATA/setlists.json."
exit 0
