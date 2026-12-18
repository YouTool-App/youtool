"""YouTool system-tray launcher (Windows and Linux; macOS paths are ready for a later .app).

Starts the YouTool server (app.py) in the background and puts an icon in the notification area
with: Open YouTool, Open downloads folder, Install AI tools, Start when I sign in, Quit.
If the desktop has no tray (stock GNOME without the AppIndicator extension, a headless box), the
server still runs and the page opens; quitting from the page then stops everything.

Run:  pythonw tray.py [--port 8765] [--no-browser]        (Windows)
      ~/.local/share/youtool/venv/bin/python tray.py     (Linux; the installer adds 'youtool')

Settings come from <data>/settings.ini (written by the installer):
    [YouTool]
    Downloads=/home/me/Music/YouTool
    Port=8765
<data> is %LOCALAPPDATA%\\YouTool on Windows, $XDG_DATA_HOME/youtool (~/.local/share/youtool)
on Linux. Models, logs and set lists live there, never in the program folder.
"""
import argparse
import configparser
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

WIN = sys.platform == "win32"
MAC = sys.platform == "darwin"
HERE = Path(__file__).resolve().parent


def data_dir():
    if WIN:
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "YouTool"
    if MAC:
        return Path.home() / "Library" / "Application Support" / "YouTool"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "youtool"


DATA = data_dir()
SETTINGS = DATA / "settings.ini"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def load_settings():
    cfg = configparser.ConfigParser()
    try:
        raw = SETTINGS.read_bytes()
    except OSError:
        raw = b""
    # Windows setup writes the INI through Windows (ANSI, or UTF-16 if the file already was);
    # a hand-edited copy may be UTF-8 with or without a BOM.
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("mbcs" if WIN else "latin-1", errors="replace")
    cfg.read_string(text)
    sec = cfg["YouTool"] if cfg.has_section("YouTool") else {}
    downloads = Path(os.path.expanduser(sec.get("Downloads") or str(DATA / "downloads")))
    port = int(sec.get("Port") or 8765)
    return downloads, port


def port_open(port):
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def pythonw():
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return str(w if WIN and w.exists() else exe)


def child_env(downloads):
    env = dict(os.environ)
    env["YOUTOOL_DATA"] = str(DATA)
    env["YOUTOOL_DOWNLOADS"] = str(downloads)
    # Bundled ffmpeg and deno (yt-dlp's JavaScript runtime for YouTube) come first on PATH.
    extra = [str(HERE / "bin")] if (HERE / "bin").is_dir() else []
    env["PATH"] = os.pathsep.join(extra + [env.get("PATH", "")])
    return env


def open_folder(path):
    Path(path).mkdir(parents=True, exist_ok=True)
    if WIN:
        os.startfile(path)  # noqa: S606
    else:
        subprocess.Popen(["open" if MAC else "xdg-open", str(path)])


# ---------------------------------------------------------------- start when I sign in
AUTOSTART_LABEL = "Start with Windows" if WIN else "Start when I sign in"


def autostart_command():
    if WIN:
        return f'"{pythonw()}" "{HERE / "tray.py"}" --no-browser'
    return f'"{sys.executable}" "{HERE / "tray.py"}" --no-browser'


if WIN:
    import winreg
    RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

    def autostart_enabled():
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                return bool(winreg.QueryValueEx(k, "YouTool")[0])
        except OSError:
            return False

    def set_autostart(on):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, "YouTool", 0, winreg.REG_SZ, autostart_command())
            else:
                try:
                    winreg.DeleteValue(k, "YouTool")
                except FileNotFoundError:
                    pass
else:
    # freedesktop autostart (GNOME, KDE, XFCE, Cinnamon, MATE...); macOS would use a LaunchAgent.
    AUTOSTART = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart" / "youtool.desktop"

    def autostart_enabled():
        return AUTOSTART.exists()

    def set_autostart(on):
        if on:
            AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
            AUTOSTART.write_text(
                "[Desktop Entry]\nType=Application\nName=YouTool\n"
                f"Exec={autostart_command()}\nIcon=youtool\nX-GNOME-Autostart-enabled=true\n",
                encoding="utf-8")
        else:
            AUTOSTART.unlink(missing_ok=True)


# ---------------------------------------------------------------- one copy per port
def single_instance(port):
    """Return a handle to keep alive, or None if another tray already owns this port."""
    if WIN:
        import ctypes
        h = ctypes.windll.kernel32.CreateMutexW(None, False, f"Local\\YouTool-tray-{port}")
        return None if ctypes.windll.kernel32.GetLastError() == 183 else h  # ERROR_ALREADY_EXISTS
    import fcntl
    f = open(DATA / f"tray-{port}.lock", "w")  # noqa: SIM115
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


# ---------------------------------------------------------------- the tray
class Tray:
    def __init__(self, port, downloads, open_browser):
        self.port = port
        self.downloads = downloads
        self.url = f"http://127.0.0.1:{port}"
        self.proc = None
        self.stopping = False
        self.open_browser = open_browser
        self.icon = None
        try:
            import pystray
            from PIL import Image
            img = Image.open(HERE / ("youtool.ico" if WIN else "youtool.png"))
            self.icon = pystray.Icon("YouTool", img, "YouTool", self.menu(pystray))
        except Exception as e:  # noqa: BLE001  no tray on this desktop: run without the icon
            print(f"No tray icon ({e!r}); running without it. Quit from the YouTool page.")

    def notify(self, msg):
        print(msg)
        try:
            if self.icon is not None:
                self.icon.notify(msg, "YouTool")
        except Exception:  # noqa: BLE001  some Linux tray backends can't show notifications
            pass

    # ---- server ----
    def start_server(self):
        DATA.mkdir(parents=True, exist_ok=True)
        self.downloads.mkdir(parents=True, exist_ok=True)
        if port_open(self.port):          # something (another YouTool) already serves this port
            return
        log = open(DATA / "youtool.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        self.proc = subprocess.Popen(
            [pythonw(), str(HERE / "app.py"), "--port", str(self.port), "--no-browser"],
            cwd=str(HERE), env=child_env(self.downloads), stdout=log, stderr=log,
            stdin=subprocess.DEVNULL, creationflags=NOWIN)

    def wait_ready(self, timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            if port_open(self.port):
                return True
            if self.proc and self.proc.poll() is not None:
                return False
            time.sleep(0.2)
        return False

    def watch(self):
        """Start the server, open the browser once it answers, and restart it if it crashes."""
        self.start_server()
        ok = self.wait_ready()
        if self.open_browser:
            webbrowser.open(self.url)
        if not ok:
            self.notify("YouTool didn't start. See youtool.log in " + str(DATA))
        while not self.stopping:
            time.sleep(2)
            if self.stopping or not self.proc:
                continue
            rc = self.proc.poll()
            if rc is None:
                continue
            if rc == 0:                   # Quit from the YouTool page: stop the whole app
                self.quit()
                return
            self.notify("YouTool stopped; restarting it.")
            time.sleep(1)
            self.start_server()

    # ---- menu ----
    def menu(self, pystray):
        M = pystray.MenuItem
        return pystray.Menu(
            M("Open YouTool", lambda: webbrowser.open(self.url), default=True),
            M("Open downloads folder", lambda: open_folder(self.downloads)),
            M("Install AI tools…", self.install_ai, visible=ai_script() is not None),
            pystray.Menu.SEPARATOR,
            M(AUTOSTART_LABEL, lambda: set_autostart(not autostart_enabled()),
              checked=lambda _: autostart_enabled()),
            M("Quit", self.quit))

    def install_ai(self):
        p = run_in_terminal(ai_script())
        if p is None:
            return

        def restart_when_done():   # the server checks for the AI packages when it starts
            p.wait()
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()   # watch() starts it again (non-zero exit)
        threading.Thread(target=restart_when_done, daemon=True).start()

    def quit(self):
        self.stopping = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self.icon is not None:
            self.icon.stop()

    def run(self):
        if self.icon is None:
            self.watch()               # no tray: run until the server is quit from the page
            return
        threading.Thread(target=self.watch, daemon=True).start()
        try:
            self.icon.run()
        except Exception as e:  # noqa: BLE001  backend imported but the tray itself isn't there
            if self.stopping:   # some Linux backends raise while closing (e.g. no notification service)
                return
            print(f"Tray failed ({e!r}); running without it. Quit from the YouTool page.")
            self.icon = None
            while not self.stopping:
                time.sleep(1)


def ai_script():
    p = HERE / ("install-ai.cmd" if WIN else "install-ai.sh")
    return p if p.exists() else None


def run_in_terminal(script):
    """Run a setup script where the user can watch it; returns the process (None if impossible)."""
    if WIN:
        return subprocess.Popen(["cmd", "/c", str(script)], cwd=str(HERE),
                                creationflags=subprocess.CREATE_NEW_CONSOLE)
    cmd = ["bash", str(script)]
    for term, args in (("x-terminal-emulator", ["-e"]), ("gnome-terminal", ["--wait", "--"]),
                       ("konsole", ["-e"]), ("xfce4-terminal", ["-x"]), ("kitty", []),
                       ("alacritty", ["-e"]), ("xterm", ["-e"])):
        if shutil.which(term):
            return subprocess.Popen([term, *args, *cmd], cwd=str(HERE))
    # No terminal found: run it quietly and log the output.
    log = open(DATA / "install-ai.log", "a", encoding="utf-8")  # noqa: SIM115
    return subprocess.Popen(cmd + ["--yes"], cwd=str(HERE), stdout=log, stderr=log,
                            stdin=subprocess.DEVNULL)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    DATA.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None or not sys.stdout.isatty():
        # pythonw / desktop launcher: keep tray messages in a log
        sys.stdout = sys.stderr = open(DATA / "tray.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
    downloads, port = load_settings()
    port = a.port or port
    # One tray per port: a second launch (shortcut clicked again) just opens the page.
    handle = single_instance(port)
    if handle is None:
        webbrowser.open(f"http://127.0.0.1:{port}")
        return
    Tray(port, downloads, not a.no_browser).run()
    del handle


if __name__ == "__main__":
    main()
