YouTool for Linux
=================

Install (as your normal user, not root):

    tar xzf youtool-linux-*.tar.gz
    cd youtool-linux-*/
    ./install.sh

The installer:
  - checks for Python 3.10+, ffmpeg and tray-icon support, and offers to install any that are
    missing with your package manager (apt, dnf, pacman or zypper; asks for your password)
  - asks where to save your music (default ~/Music/YouTool)
  - installs YouTool for you only, with its own Python environment, in ~/.local/share/youtool
  - adds YouTool to your applications menu and a "youtool" command
  - optionally installs the AI tools (about 1 GB) and starts YouTool when you sign in

YouTool runs in your web browser at http://127.0.0.1:8765, with an icon in the system tray.
On GNOME the tray icon needs the "AppIndicator and KStatusNotifierItem Support" extension;
without it YouTool still runs: open it from the applications menu, and quit it from the page.

SteamOS (Steam Deck and other SteamOS devices)
  Switch to Desktop Mode, open Konsole, and run the same three commands. The installer notices
  SteamOS and installs everything in your home folder: no sudo password, no system changes, and
  nothing is lost when SteamOS updates. It downloads its own ffmpeg (about 45 MB).
  YouTool runs in Desktop Mode in your browser. The tray icon may not appear (SteamOS's desktop
  has no tray support for it by default); open YouTool from the applications menu and quit it
  from the page.

Without root on any distribution:  ./install.sh --no-sudo
  Skips system packages and downloads ffmpeg into YouTool's own folder instead.

Uninstall:  ~/.local/share/youtool/app/uninstall.sh
It keeps your downloads folder and set lists, and asks before deleting the AI models.
