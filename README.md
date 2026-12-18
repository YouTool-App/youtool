# YouTool

A small local web app for building a DJ music library: find music, preview it, grab it, and have it
tagged, given artwork and organised into crates and setlists, all from your browser. It runs on
your own computer (http://127.0.0.1:8765) with a system-tray icon, and is built around
[yt-dlp](https://github.com/yt-dlp/yt-dlp) and [ffmpeg](https://ffmpeg.org).

**Please use it only for content you have the right to download**, such as your own uploads,
Creative Commons or public-domain material, or anything the rights holder allows. Respect the
terms of the sites you use it with. YouTool doesn't host or distribute any media.

## Features

- Search and "find similar" with instant audio previews in the built-in player
- One-click grab into crates (folders), with tagging, cleaned-up titles and artwork
- Setlists, mirrored into one folder you can add to Seamless DJ
- Optional AI tools: style guess, artwork upscaling, beat maps and steady-tempo fix
- Video downloads with a ready-made `<video>` embed snippet

## Install

Download the latest installer from the **Releases** page.

### Windows 10/11 (64-bit)

Run `YouTool-Setup-x.y.z.exe`. It installs for your user only (no admin needed) and brings its
own Python, ffmpeg and deno, so nothing else is required. Choose where your music goes during
setup. The installer isn't code-signed yet, so Windows SmartScreen may warn: click
**More info → Run anyway**.

### Linux, including SteamOS

```sh
tar xzf youtool-linux-x.y.z.tar.gz
cd youtool-linux-x.y.z
./install.sh
```

It installs into your home folder and offers to add any missing system packages (ffmpeg, tray
support). On SteamOS, use Desktop Mode: the installer makes no system changes there and
downloads its own ffmpeg. `./install.sh --no-sudo` does the same on any distribution.
See [installer/linux/README.txt](installer/linux/README.txt).

### Optional AI tools

About 1 GB (PyTorch CPU, Transformers, Beat This!, pylibrb). Tick them during setup, or use
**Install AI tools…** in the tray menu later.

## Run from source

Needs Python 3.10+ and ffmpeg on your PATH.

```sh
python -m pip install "yt-dlp[default]" numpy pillow truststore pystray
python app.py          # opens http://127.0.0.1:8765
python tray.py         # the same, with a tray icon
```

## Build the installers

```powershell
# Windows installer (needs the py launcher and Inno Setup 6)
powershell -ExecutionPolicy Bypass -File installer\build.ps1 -Version 1.2.2
# Linux package
py -3 installer\build_linux.py --version 1.2.3
```

Output goes to `installer/Output/`. Publish it as a GitHub Release rather than committing it.

## Where things are kept

| | Windows | Linux |
|---|---|---|
| Program | `%LOCALAPPDATA%\Programs\YouTool` | `~/.local/share/youtool/app` |
| Settings, models, logs, setlists | `%LOCALAPPDATA%\YouTool` | `~/.local/share/youtool` |
| Music | the folder you choose (default `Music\YouTool`) | the folder you choose (default `~/Music/YouTool`) |

Uninstalling never deletes your music or setlists.

## Licence

YouTool's own code is under the [MIT licence](LICENSE). The Windows installer bundles third-party
programs under their own licences (ffmpeg is GPL): see
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
