# Code signing policy

Free code signing provided by [SignPath.io](https://about.signpath.io/), certificate by
[SignPath Foundation](https://signpath.org/).

## What is signed

The Windows installer (`YouTool-Setup-<version>.exe`) published on this repository's
[Releases](https://github.com/YouTool-App/youtool/releases) page. It is built from the code in this
repository by GitHub Actions ([`.github/workflows/release.yml`](.github/workflows/release.yml)),
from a version tag, and sent to SignPath from that build. Nothing built on a personal computer is
signed.

The installer contains third-party programs that are not built here (the Python embeddable
distribution, signed by the Python Software Foundation; FFmpeg; deno; and Python packages from
PyPI). They are listed in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

## Team roles

| Role | Members |
|---|---|
| Committers and reviewers | [@youtoolapp](https://github.com/youtoolapp) |
| Approvers (approve each release signing request) | [@youtoolapp](https://github.com/youtoolapp) |

All members use multi-factor authentication for GitHub and SignPath.

## Privacy policy

YouTool runs on your own computer and has no server of its own. It collects no analytics or
telemetry and sends no information about you to the YouTool project.

To do what you ask, it connects to these services:

- **YouTube** (through yt-dlp): searching, previews and downloads you start, and thumbnails.
- **MusicBrainz**, **Cover Art Archive**, **iTunes Search** and **Deezer**: looking up track
  details and artwork for the files in your library.
- **Hugging Face**: downloading AI models, only if you install the optional AI tools (telemetry
  is turned off).
- **Google Fonts**: the fonts used by the YouTool page.

Each service handles requests under its own privacy policy. Your library, settings and logs stay
on your computer.
