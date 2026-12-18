#!/usr/bin/env bash
# YouTool installer for Linux. Installs for the current user only (no root needed, except to add
# missing system packages, which it asks about first).
#
#   ./install.sh            interactive
#   ./install.sh --yes      accept the defaults (no AI tools, no autostart, don't start)
#   ./install.sh --no-sudo  never ask for root: missing system packages are skipped, and ffmpeg
#                           is downloaded into YouTool's own folder instead (automatic on SteamOS)
#   YOUTOOL_BUNDLE_FFMPEG=1 ./install.sh   use YouTool's own ffmpeg even if the system has one
#
# Program:    ~/.local/share/youtool/app   + its own Python environment in .../venv
# Data:       ~/.local/share/youtool       (settings, models, logs, set lists)
# Downloads:  the folder you choose (default ~/Music/YouTool); uninstalling never deletes it.
# Uninstall:  ~/.local/share/youtool/app/uninstall.sh
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
YES=0; NOSUDO=0
for arg in "$@"; do case $arg in
  --yes) YES=1;; --no-sudo) NOSUDO=1;;
  *) echo "Unknown option: $arg"; exit 2;;
esac; done
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/youtool"
PROG="$DATA/app"
VENV="$DATA/venv"
BIN="$HOME/.local/bin"
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICONS="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/256x256/apps"
AUTOSTART="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/youtool.desktop"

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
ask()  { # ask "question" default(y/n) -> returns 0 for yes
  local q="$1" d="$2" a
  if [ "$YES" = 1 ] || [ ! -t 0 ]; then [ "$d" = y ]; return; fi
  read -rp "$q [$( [ "$d" = y ] && echo Y/n || echo y/N )] " a || true
  a="${a:-$d}"; [[ "$a" =~ ^[Yy] ]]
}

if [ "$(id -u)" = 0 ]; then
  echo "Run this as your normal user, not with sudo: YouTool installs into your home folder."
  exit 1
fi

# SteamOS: the system is read-only, there's no sudo password by default, and updates wipe
# anything installed with pacman. So never touch system packages there; YouTool brings its own.
OS_ID="$( . /etc/os-release 2>/dev/null; echo "${ID:-}" )"
if [ "$OS_ID" = steamos ]; then
  NOSUDO=1
  say "SteamOS detected"
  echo "YouTool installs entirely in your home folder here (no system changes, survives SteamOS updates)."
  echo "Use it in Desktop Mode. It runs in your web browser."
fi

# ---------------------------------------------------------------- system packages
py_ok() { command -v python3 >/dev/null && python3 - <<'EOF' 2>/dev/null
import sys, venv, ensurepip
sys.exit(0 if sys.version_info >= (3, 10) else 1)
EOF
}
gi_ok() { python3 -c "import gi; gi.require_version('Gtk', '3.0')" 2>/dev/null; }

need=()
py_ok || need+=(python)
command -v ffmpeg >/dev/null || need+=(ffmpeg)
gi_ok || need+=(tray)

if [ ${#need[@]} -gt 0 ] && [ "$NOSUDO" = 1 ]; then
  echo "Not installing system packages (${need[*]}): no root access will be asked for."
elif [ ${#need[@]} -gt 0 ]; then
  pkgs=()
  if command -v apt-get >/dev/null; then
    for n in "${need[@]}"; do case $n in
      python) pkgs+=(python3 python3-venv python3-pip);;
      ffmpeg) pkgs+=(ffmpeg);;
      tray)   pkgs+=(python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1);;
    esac; done
    install_cmd=(sudo apt-get install -y "${pkgs[@]}"); pre=(sudo apt-get update)
  elif command -v dnf >/dev/null; then
    for n in "${need[@]}"; do case $n in
      python) pkgs+=(python3 python3-pip);;
      ffmpeg) pkgs+=(ffmpeg-free);;
      tray)   pkgs+=(python3-gobject gtk3 libayatana-appindicator-gtk3);;
    esac; done
    install_cmd=(sudo dnf install -y "${pkgs[@]}"); pre=(true)
  elif command -v pacman >/dev/null; then
    for n in "${need[@]}"; do case $n in
      python) pkgs+=(python python-pip);;
      ffmpeg) pkgs+=(ffmpeg);;
      tray)   pkgs+=(python-gobject gtk3 libayatana-appindicator);;
    esac; done
    install_cmd=(sudo pacman -S --needed --noconfirm "${pkgs[@]}"); pre=(true)
  elif command -v zypper >/dev/null; then
    for n in "${need[@]}"; do case $n in
      python) pkgs+=(python3 python3-pip);;
      ffmpeg) pkgs+=(ffmpeg);;
      tray)   pkgs+=(python3-gobject typelib-1_0-Gtk-3_0 typelib-1_0-AyatanaAppIndicator3-0_1);;
    esac; done
    install_cmd=(sudo zypper install -y "${pkgs[@]}"); pre=(true)
  else
    install_cmd=(); pre=(true)
  fi
  say "YouTool needs some system packages: ${need[*]}"
  if [ ${#install_cmd[@]} -gt 0 ]; then
    echo "  ${install_cmd[*]}"
    if ask "Install them now (asks for your password)?" y; then
      "${pre[@]}" || true
      "${install_cmd[@]}" || echo "Some packages didn't install; carrying on with what's there."
    fi
  else
    echo "Install them with your package manager: Python 3.10+ with venv, ffmpeg, and (for the tray icon) PyGObject + AyatanaAppIndicator."
  fi
fi
py_ok || { echo "Python 3.10 or newer with the venv module is required."; exit 1; }
# No system ffmpeg (or asked not to use it): download a standalone one into YouTool's folder.
BUNDLE_FFMPEG="${YOUTOOL_BUNDLE_FFMPEG:-0}"
command -v ffmpeg >/dev/null || BUNDLE_FFMPEG=1
gi_ok || echo "Note: no PyGObject, so the tray icon uses a basic fallback that may not show on every desktop (often not on Wayland). YouTool still works: open it from the applications menu, and quit it from the page."

# ---------------------------------------------------------------- downloads folder
existing=""
[ -f "$DATA/settings.ini" ] && existing="$(sed -n 's/^Downloads *= *//p' "$DATA/settings.ini" | head -1)"
music="$(xdg-user-dir MUSIC 2>/dev/null || true)"
[ -z "$music" ] || [ "$music" = "$HOME" ] && music="$HOME/Music"
default="${existing:-$music/YouTool}"
downloads="$default"
if [ "$YES" = 0 ] && [ -t 0 ]; then
  say "Where should YouTool save your music?"
  echo "Pick an existing library folder to keep using it. Uninstalling never deletes this folder."
  read -rp "Downloads folder [$default]: " d || true
  downloads="${d:-$default}"
fi
downloads="${downloads/#\~/$HOME}"
mkdir -p "$downloads"

# ---------------------------------------------------------------- program + Python environment
say "Installing YouTool into $PROG"
pkill -f "$PROG/tray.py" 2>/dev/null || true
pkill -f "$PROG/app.py" 2>/dev/null || true
mkdir -p "$DATA"
rm -rf "$PROG"
cp -R "$SRC/app" "$PROG"
chmod +x "$PROG"/*.sh

if [ ! -x "$VENV/bin/python" ]; then
  # --system-site-packages lets the tray use the system's PyGObject (it can't be pip-installed
  # without a compiler); everything else is installed into the venv itself.
  python3 -m venv --system-site-packages "$VENV"
fi
"$VENV/bin/python" -m pip install --disable-pip-version-check -q -U pip
say "Downloading YouTool's Python packages"
"$VENV/bin/python" -m pip install --disable-pip-version-check -U \
  "yt-dlp[default]" numpy pillow truststore pystray python-xlib send2trash

# deno: yt-dlp's JavaScript runtime, needed for most YouTube formats
case "$(uname -m)" in
  x86_64|amd64)  deno_arch=x86_64-unknown-linux-gnu;;
  aarch64|arm64) deno_arch=aarch64-unknown-linux-gnu;;
  *) deno_arch="";;
esac
if command -v deno >/dev/null; then
  echo "Using the deno already on this system."
elif [ -n "$deno_arch" ]; then
  say "Downloading deno (yt-dlp's JavaScript runtime for YouTube)"
  mkdir -p "$PROG/bin"
  "$VENV/bin/python" - "$deno_arch" "$PROG/bin" <<'EOF' || echo "Couldn't download deno; some YouTube videos may fail. Install deno and YouTool will use it."
import io, os, sys, urllib.request, zipfile
arch, dest = sys.argv[1], sys.argv[2]
url = f"https://github.com/denoland/deno/releases/latest/download/deno-{arch}.zip"
data = urllib.request.urlopen(url, timeout=120).read()
zipfile.ZipFile(io.BytesIO(data)).extract("deno", dest)
os.chmod(os.path.join(dest, "deno"), 0o755)
EOF
else
  echo "No deno build for $(uname -m); install deno yourself for full YouTube support."
fi

# ffmpeg: a standalone (static) build, when the system has none or can't install one
if [ "$BUNDLE_FFMPEG" = 1 ]; then
  case "$(uname -m)" in x86_64|amd64) ff_arch=x86_64;; aarch64|arm64) ff_arch=aarch64;; *) ff_arch="";; esac
  if [ -n "$ff_arch" ]; then
    say "Downloading ffmpeg (about 45 MB) into YouTool's folder"
    mkdir -p "$PROG/bin"
    "$VENV/bin/python" - "$ff_arch" "$PROG/bin" <<'EOF' || echo "Couldn't download ffmpeg. Downloads still work, but tagging, artwork and conversions need it; run the installer again later."
import io, os, sys, tarfile, urllib.request
arch, dest = sys.argv[1], sys.argv[2]
urls = {
    "x86_64": ["https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz",
               "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linux64-gpl.tar.xz"],
    "aarch64": ["https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-arm64-static.tar.xz",
                "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linuxarm64-gpl.tar.xz"],
}[arch]
for url in urls:
    try:
        print("  from", url.split("/")[2])
        data = urllib.request.urlopen(url, timeout=300).read()
        got = set()
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as t:
            for m in t.getmembers():
                name = os.path.basename(m.name)
                if m.isfile() and name in ("ffmpeg", "ffprobe") and name not in got:
                    path = os.path.join(dest, name)
                    with open(path, "wb") as f:
                        f.write(t.extractfile(m).read())
                    os.chmod(path, 0o755)
                    got.add(name)
        if got == {"ffmpeg", "ffprobe"}:
            sys.exit(0)
        print("  that archive had no ffmpeg in it")
    except Exception as e:  # noqa: BLE001  try the next source
        print("  failed:", e)
sys.exit(1)
EOF
    [ -x "$PROG/bin/ffmpeg" ] && echo "  $("$PROG/bin/ffmpeg" -hide_banner -version | head -1)"
  else
    echo "No standalone ffmpeg for $(uname -m); install ffmpeg yourself for tagging and artwork."
  fi
fi

# ---------------------------------------------------------------- settings, launcher, menu entry
if [ -f "$DATA/settings.ini" ]; then
  "$VENV/bin/python" - "$DATA/settings.ini" "$downloads" <<'EOF'
import configparser, sys
c = configparser.ConfigParser(); c.optionxform = str; c.read(sys.argv[1], encoding="utf-8-sig")
if not c.has_section("YouTool"): c.add_section("YouTool")
c["YouTool"]["Downloads"] = sys.argv[2]
with open(sys.argv[1], "w", encoding="utf-8") as f: c.write(f)
EOF
else
  printf '[YouTool]\nDownloads = %s\n' "$downloads" > "$DATA/settings.ini"
fi

mkdir -p "$BIN" "$APPS" "$ICONS"
cat > "$BIN/youtool" <<EOF
#!/bin/sh
# YouTool launcher (made by install.sh)
exec "$VENV/bin/python" "$PROG/tray.py" "\$@"
EOF
chmod +x "$BIN/youtool"
cp "$PROG/youtool.png" "$ICONS/youtool.png"
cat > "$APPS/youtool.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=YouTool
Comment=Download and tag music for your DJ library
Exec="$BIN/youtool"
Icon=youtool
Terminal=false
Categories=AudioVideo;Audio;Network;
StartupNotify=false
EOF
command -v update-desktop-database >/dev/null && update-desktop-database -q "$APPS" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q -t "${ICONS%/256x256/apps}" 2>/dev/null || true

# ---------------------------------------------------------------- optional extras
if ask "Install the AI tools now (style guess, artwork upscaling, beat maps; about 1 GB)? You can also do this later from the tray menu." n; then
  bash "$PROG/install-ai.sh" --yes || echo "AI tools didn't install; try again later from the tray menu."
fi
if ask "Start YouTool automatically when you sign in?" n; then
  mkdir -p "$(dirname "$AUTOSTART")"
  printf '[Desktop Entry]\nType=Application\nName=YouTool\nExec="%s" "%s" --no-browser\nIcon=youtool\nX-GNOME-Autostart-enabled=true\n' \
    "$VENV/bin/python" "$PROG/tray.py" > "$AUTOSTART"
fi

say "YouTool is installed."
echo "  Start it from your applications menu, or run: youtool"
case ":$PATH:" in *":$BIN:"*) ;; *) echo "  ($BIN isn't on your PATH yet; sign out and in, or run $BIN/youtool)";; esac
echo "  Downloads: $downloads"
echo "  Uninstall: $PROG/uninstall.sh"
if ask "Start YouTool now?" y && [ "$YES" = 0 ]; then
  nohup "$BIN/youtool" >/dev/null 2>&1 &
fi
