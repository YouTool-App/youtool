"""Builds the Linux package: installer/Output/youtool-linux-<version>.tar.gz

    py -3 installer/build_linux.py [--version 1.1.0]      (Windows)
    python3 installer/build_linux.py                       (Linux/macOS)

The package holds the app and the install scripts only. install.sh makes YouTool's own Python
environment and downloads its packages and deno on the target machine, so one package works on
any distribution and CPU (x86_64 or ARM). Unpack it and run ./install.sh.
"""
import argparse
import io
import os
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LINUX = HERE / "linux"


def add(tar, arcname, data, mode=0o644):
    info = tarfile.TarInfo(arcname)
    info.size = len(data)
    info.mode = mode
    info.mtime = int(time.time())
    tar.addfile(info, io.BytesIO(data))


def lf(path):
    """Shell scripts must have Unix line endings, whatever the checkout uses."""
    return path.read_bytes().replace(b"\r\n", b"\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="1.1.0")
    a = ap.parse_args()

    # Check every module compiles before packing it (the target machine can't tell us).
    mods = sorted(ROOT.glob("*.py"))
    for m in mods:
        compile(m.read_text(encoding="utf-8"), str(m), "exec")
    if os.name == "nt":   # Git's bash: System32\bash.exe is WSL's, which can't read Windows paths
        git_bash = os.path.expandvars(r"%ProgramFiles%\Git\bin\bash.exe")
        found = shutil.which("bash")
        bash = git_bash if os.path.exists(git_bash) else (
            found if found and "system32" not in found.lower() else None)
    else:
        bash = shutil.which("bash")
    if bash:
        for s in sorted(LINUX.glob("*.sh")):
            r = subprocess.run([bash, "-n", str(s)], capture_output=True, text=True)
            if r.returncode:
                sys.exit(f"{s.name}: {r.stderr}")
    else:
        print("bash not found: shell scripts not syntax-checked")

    top = f"youtool-linux-{a.version}"
    out = HERE / "Output" / f"{top}.tar.gz"
    out.parent.mkdir(exist_ok=True)
    with tarfile.open(out, "w:gz") as tar:
        add(tar, f"{top}/install.sh", lf(LINUX / "install.sh"), 0o755)
        add(tar, f"{top}/README.txt", lf(LINUX / "README.txt"))
        for m in mods:                       # every module next to app.py, never user data
            add(tar, f"{top}/app/{m.name}", m.read_bytes())
        for f in ("index.html", "youtool.png"):
            add(tar, f"{top}/app/{f}", (ROOT / f).read_bytes())
        add(tar, f"{top}/app/version.txt", a.version.encode())   # reported by app and tray
        for s in ("install-ai.sh", "uninstall.sh"):
            add(tar, f"{top}/app/{s}", lf(LINUX / s), 0o755)
    print(f"{out}  {out.stat().st_size / 1e6:.2f} MB  ({len(mods)} modules)")


if __name__ == "__main__":
    main()
