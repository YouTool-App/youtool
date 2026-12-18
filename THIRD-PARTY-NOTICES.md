# Third-party software

YouTool's own code is MIT-licensed (see [LICENSE](LICENSE)). The installers include or download
the following programs, each under its own licence. They are run as separate programs or
libraries and are not modified.

## Bundled in the Windows installer

| Software | Licence | Source |
|---|---|---|
| Python (embeddable distribution) | Python Software Foundation License | https://www.python.org/downloads/source/ |
| FFmpeg (gyan.dev "essentials" build) | **GNU GPL v3** (this build includes GPL components) | https://ffmpeg.org/download.html, build scripts: https://www.gyan.dev/ffmpeg/builds/ |
| deno | MIT | https://github.com/denoland/deno |
| yt-dlp, yt-dlp-ejs | Unlicense | https://github.com/yt-dlp/yt-dlp |
| NumPy | BSD 3-Clause | https://github.com/numpy/numpy |
| Pillow | MIT-CMU (HPND) | https://github.com/python-pillow/Pillow |
| pystray | LGPL v3 | https://github.com/moses-palmer/pystray |
| six | MIT | https://github.com/benjaminp/six |
| truststore | MIT | https://github.com/sethmlarson/truststore |
| certifi | MPL 2.0 | https://github.com/certifi/python-certifi |
| requests, urllib3, charset-normalizer, idna | Apache 2.0 / MIT / BSD | https://pypi.org/project/requests/ (and their project pages) |
| websockets | BSD 3-Clause | https://github.com/python-websockets/websockets |
| Brotli | MIT | https://github.com/google/brotli |
| mutagen | GPL v2 or later | https://github.com/quodlibet/mutagen |
| pycryptodomex | BSD / Public Domain | https://github.com/Legrandin/pycryptodome |
| pip | MIT | https://github.com/pypa/pip |

The exact versions are the ones in the installer's `python\Lib\site-packages` folder, each with
its licence file in its `*.dist-info` folder.

**FFmpeg source:** FFmpeg is licensed under the GPL. Its complete source code for the bundled
version is available from https://ffmpeg.org/download.html (and the build configuration from
https://www.gyan.dev/ffmpeg/builds/). If you can't get it there, open an issue on this repository
and we will provide it.

## Downloaded during install

- **Linux installer:** the same Python packages from PyPI, deno from its GitHub releases, and, if
  the system has no ffmpeg, a static FFmpeg build (GPL v3) from https://johnvansickle.com/ffmpeg/
  or https://github.com/BtbN/FFmpeg-Builds.
- **Optional AI tools:** PyTorch (BSD 3-Clause), Transformers (Apache 2.0), Beat This! (MIT),
  pylibrb (GPL v2+, wraps Rubber Band) and their dependencies, from PyPI.
- **AI models** are downloaded from Hugging Face on first use, under their own model licences.
