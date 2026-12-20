"""
YouTool - a small local web page around yt-dlp.

Run:  python app.py            (opens http://127.0.0.1:8765)
      python app.py --lan      (also reachable from other PCs on the network)

Each video is saved to downloads/[Genre/]<Title_id>/ as:
    <Title>.mp4/.mp3  H.264/AAC MP4 (plays in every browser, offline) or MP3
    poster.jpg        thumbnail for the <video poster="...">
    captions.en.vtt   subtitles (if requested and available)
    embed.html        a copy-paste <video> snippet using relative paths
    meta.json         title, channel, source URL, licence (for attribution)
"""
import argparse
import io
import json
import mimetypes
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
import webbrowser
import zipfile
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

ROOT = Path(__file__).resolve().parent
try:    # written by the installer builds; a source checkout reports "dev"
    APP_VERSION = (ROOT / "version.txt").read_text(encoding="utf-8").strip() or "dev"
except OSError:
    APP_VERSION = "dev"
# The installed copy (tray.py) keeps its data out of the program folder: YOUTOOL_DATA holds the
# log and models, YOUTOOL_DOWNLOADS the library. Unset, everything stays next to app.py.
DATA = Path(os.environ.get("YOUTOOL_DATA") or ROOT)
DOWNLOADS = Path(os.environ.get("YOUTOOL_DOWNLOADS") or DATA / "downloads")
DOWNLOADS.mkdir(parents=True, exist_ok=True)
# Setlists are mirrored into this one folder, which is the only thing Seamless DJ needs adding.
SETS_DIR = Path(os.environ.get("YOUTOOL_SETS") or DOWNLOADS.parent / "Seamless Sets")

# Started without a console window (pythonw / desktop shortcut): log to a file instead.
if sys.stdout is None or sys.stderr is None:
    _log = open(DATA / "youtool.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
    sys.stdout = sys.stderr = _log

try:
    import yt_dlp
except ImportError:
    print("yt-dlp is not installed. Run:  python -m pip install -U \"yt-dlp[default]\"")
    sys.exit(1)

HAS_FFMPEG = shutil.which("ffmpeg") is not None
PARALLEL = 3          # downloads that run at the same time
QUALITIES = ("360", "480", "720", "1080", "mp3-96", "mp3-128", "mp3-192", "mp3-256", "mp3-320")
ITEM_DIR = re.compile(r"_[\w-]{11}(_mp3-\d+k)?$")   # how a single video's folder name ends


AUDIO_EXT = {".mp3", ".m4a", ".opus", ".ogg", ".wav", ".aac", ".flac", ".webm_audio"}


def clean_cat(name):
    """Folder/genre name that is safe on disk and in website URLs: 'Hip Hop!' -> 'Hip-Hop'."""
    name = re.sub(r"\s+", "-", str(name or "").strip())
    name = re.sub(r"[^\w-]+", "", name).strip("-_")
    return name[:40]

# ---------------------------------------------------------------- jobs
jobs = {}            # id -> dict
jobs_lock = threading.Lock()
work_q = queue.Queue()


def set_job(jid, **kw):
    with jobs_lock:
        jobs[jid].update(kw)


def video_format(quality):
    """Prefer H.264 + AAC in MP4 so the file plays in any browser."""
    if quality.startswith("mp3"):
        return "ba/b"
    h = int(quality)
    if not HAS_FFMPEG:  # can't merge separate streams: single-file MP4 only
        return f"b[ext=mp4][height<={h}]/b[ext=mp4]/b"
    return (
        f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/"
        f"bv*[height<={h}][ext=mp4]+ba[ext=m4a]/"
        f"b[height<={h}][ext=mp4]/bv*[height<={h}]+ba/b[height<={h}]/b"
    )


def build_opts(job):
    q = job["quality"]
    is_audio = q.startswith("mp3")
    # no spaces or brackets, so the folder name is safe in website URLs
    folder = "%(title).60B_%(id)s" + (f"_mp3-{q[4:]}k" if is_audio else "")
    base = "%(title).80B"   # media file is named after the video, e.g. My_Song.mp3
    root = DOWNLOADS / job["category"] if job["category"] else DOWNLOADS
    opts = {
        "format": video_format(q),
        "outtmpl": {
            "default": str(root / folder / f"{base}.%(ext)s"),
            "thumbnail": str(root / folder / "poster.%(ext)s"),
            "subtitle": str(root / folder / "captions.%(ext)s"),
        },
        "restrictfilenames": True,
        "windowsfilenames": True,
        "noplaylist": not job["playlist"],
        "writethumbnail": True,
        "quiet": True,
        "no_warnings": False,
        "noprogress": True,
        "progress_hooks": [lambda d: on_progress(job["id"], d)],
        "postprocessors": [],
        "logger": JobLogger(job["id"]),
    }
    if HAS_FFMPEG:
        opts["postprocessors"].append({"key": "FFmpegThumbnailsConvertor", "format": "jpg"})
        if not is_audio:
            opts["merge_output_format"] = "mp4"
    if is_audio and HAS_FFMPEG:
        opts["postprocessors"].insert(0, {"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                                          "preferredquality": q[4:]})
        opts["postprocessors"].append({"key": "FFmpegMetadata"})
    if job["subs"] and not is_audio:
        opts.update({
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": [job["sublang"] or "en", f"{job['sublang'] or 'en'}-orig"],
            "subtitlesformat": "vtt/best",
        })
        if HAS_FFMPEG:
            opts["postprocessors"].append({"key": "FFmpegSubtitlesConvertor", "format": "vtt"})
    return opts


class JobLogger:
    def __init__(self, jid):
        self.jid = jid

    def debug(self, msg):
        if msg.startswith("[download] Downloading item"):
            set_job(self.jid, status=msg.replace("[download] ", ""))

    def info(self, msg):
        pass

    def warning(self, msg):
        with jobs_lock:
            jobs[self.jid]["warnings"].append(msg)

    def error(self, msg):
        with jobs_lock:
            jobs[self.jid]["warnings"].append(msg)


def on_progress(jid, d):
    if d["status"] == "downloading":
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        pct = (d.get("downloaded_bytes", 0) / total * 100) if total else 0
        name = Path(d.get("filename", "")).parent.name
        set_job(jid, progress=round(pct, 1), status=f"Downloading {name[:70]}",
                speed=d.get("_speed_str", "").strip(), eta=d.get("_eta_str", "").strip())
    elif d["status"] == "finished":
        set_job(jid, progress=100, status="Processing (merging / converting)...")


def finish_entry(info, quality):
    """Write meta.json + embed.html next to the downloaded media."""
    reqs = info.get("requested_downloads") or []
    if not reqs:
        return None
    media = Path(reqs[-1]["filepath"])
    folder = media.parent
    if not folder.exists():
        return None
    meta = {
        "title": info.get("title"),
        "channel": info.get("channel") or info.get("uploader"),
        "channel_url": info.get("channel_url") or info.get("uploader_url"),
        "source_url": info.get("webpage_url"),
        "license": info.get("license"),
        "duration": info.get("duration"),
        "upload_date": info.get("upload_date"),
        "bitrate": int(quality[4:]) if quality.startswith("mp3") else None,
        "width": reqs[-1].get("width"),
        "height": reqs[-1].get("height"),
        "media": media.name,
        "kind": "audio" if media.suffix.lower() in AUDIO_EXT else "video",
        "downloaded": time.strftime("%Y-%m-%d %H:%M"),
    }
    (folder / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    (folder / "embed.html").write_text(make_snippet(folder, meta), encoding="utf-8")
    if meta["kind"] == "audio":
        tag_mp3(folder, meta, genre_of(folder))
    return folder.relative_to(DOWNLOADS).as_posix()


def make_snippet(folder, meta, prefix=""):
    p = prefix
    title = escape(meta.get("title") or "")
    credit = escape(meta.get("channel") or "")
    src = escape(meta.get("source_url") or "")
    lic = f" Licence: {escape(meta['license'])}." if meta.get("license") else ""
    media = meta.get("media", "video.mp4")
    is_audio = Path(media).suffix.lower() in AUDIO_EXT
    caption = (f'  <figcaption>{title} &mdash; {credit}. '
               f'Source: <a href="{src}">{src}</a>.{lic}</figcaption>\n')
    if is_audio:
        ext = media.rsplit(".", 1)[-1]
        mime = "audio/mpeg" if ext == "mp3" else f"audio/{ext}"
        return (f'<figure>\n  <audio controls preload="metadata" src="{p}{media}" type="{mime}"></audio>\n'
                f'{caption}</figure>\n')
    poster = f' poster="{p}poster.jpg"' if (folder / "poster.jpg").exists() else ""
    tracks = ""
    for vtt in sorted(folder.glob("captions.*.vtt")):
        lang = vtt.name.split(".")[1].replace("-orig", "")
        tracks += (f'    <track kind="captions" src="{p}{vtt.name}" srclang="{lang}" '
                   f'label="{lang.upper()}"{" default" if not tracks else ""}>\n')
    return (f'<figure>\n  <video controls preload="metadata" playsinline{poster} '
            f'style="max-width:100%;height:auto">\n'
            f'    <source src="{p}{media}" type="video/mp4">\n{tracks}'
            f'  </video>\n{caption}</figure>\n')


def media_name(title, ext, folder):
    """'Me at the zoo!' -> 'Me_at_the_zoo.mp3' (web-safe, no clash with other files)."""
    stem = re.sub(r"[^\w-]+", "_", title or "").strip("_")[:80] or "media"
    name = f"{stem}{ext}"
    return name if name not in ("poster.jpg", "embed.html", "meta.json") else f"{stem}_media{ext}"


def effective_tags(meta, folder_genre=""):
    """What goes into the file. Title/artist: your edits > cleaned up > MusicBrainz > YouTube.
    Genre: your edits > AI style guess (if fairly sure) > folder > MusicBrainz."""
    mine, auto = meta.get("tags") or {}, meta.get("auto") or {}
    mb, clean = auto.get("mb") or {}, auto.get("clean") or {}
    top = (auto.get("style") or [{}])[0]
    style = top.get("style") if top.get("score", 0) >= 0.3 else None    # unsure guesses stay out
    g = re.sub(r"[-_\s]+", " ", folder_genre).strip() if folder_genre else None   # '1995---2000-Crate' -> '1995 2000 Crate'
    pick = lambda *v: next((x for x in v if x not in (None, "", [])), None)  # noqa: E731
    return {
        "title": pick(mine.get("title"), clean.get("title"), mb.get("title"), meta.get("title")),
        "artist": pick(mine.get("artist"), clean.get("artist"), mb.get("artist"), meta.get("channel")),
        "album": pick(mine.get("album"), mb.get("album")),
        "year": pick(mine.get("year"), mb.get("year"), (meta.get("upload_date") or "")[:4]),
        "genre": pick(mine.get("genre"), style, g, (mb.get("genres") or [None])[0]),
        "bpm": str(pick(mine.get("bpm"), auto.get("bpm")) or "") or None,
        "key": pick(mine.get("key"), auto.get("key")),
        "camelot": auto.get("camelot") if not mine.get("key") else None,
    }


def whole_bpm(v):
    """ID3 BPM is a whole number: '127.89' -> '128'."""
    try:
        return str(round(float(v))) if v else None
    except ValueError:
        return v


def cover_file(folder):
    """The artwork to use for an item: official cover > cleaned thumbnail > thumbnail."""
    for name in ("cover.jpg", "poster_square.jpg", "poster.jpg"):
        if (folder / name).exists():
            return folder / name
    return None


def tag_mp3(folder, meta, genre=""):
    """Write ID3 tags + cover art into the MP3: the official cover if one was found, else the
    cleaned-up thumbnail, else the raw thumbnail cropped square. Embedded at most 800 px, which
    DJ software and players handle well."""
    mp3 = folder / meta.get("media", "")
    if not HAS_FFMPEG or mp3.suffix.lower() != ".mp3" or not mp3.is_file():
        return False
    tmp = mp3.with_name(mp3.stem + ".tagging.mp3")
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(mp3)]
    art = cover_file(folder)
    if art:
        cmd += ["-i", str(art), "-filter_complex",
                "[1:v]crop='min(iw,ih)':'min(iw,ih)',scale='min(800,iw)':-2[c]",
                "-map", "0:a", "-map", "[c]", "-c:v", "mjpeg", "-q:v", "3", "-disposition:v", "attached_pic",
                "-metadata:s:v", "title=Album cover", "-metadata:s:v", "comment=Cover (front)"]
    else:
        cmd += ["-map", "0:a"]
    t = effective_tags(meta, genre)
    tags = {"title": t["title"], "artist": t["artist"], "album_artist": t["artist"],
            "album": t["album"], "genre": t["genre"], "date": t["year"],
            "TBPM": whole_bpm(t["bpm"]), "TKEY": t["key"],
            "comment": meta.get("source_url"), "encoded_by": "YouTool"}
    for k, v in tags.items():
        if v:
            cmd += ["-metadata", f"{k}={v}"]
    cmd += ["-c:a", "copy", "-id3v2_version", "3", str(tmp)]
    r = subprocess.run(cmd, capture_output=True, text=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0:
        print("tagging failed:", r.stderr[-500:])
        tmp.unlink(missing_ok=True)
        return False
    for attempt in range(8):   # the MP3 may be open in a player for a moment
        try:
            os.replace(tmp, mp3)
            break
        except PermissionError:
            if attempt == 7:
                tmp.unlink(missing_ok=True)
                print(f"tagging skipped, file in use: {mp3.name}")
                return False
            time.sleep(1)
    meta["tagged"] = genre or True
    (folder / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return True


# ---------------------------------------------------------------- auto-tagging
try:
    import tagger
except Exception:  # noqa: BLE001
    tagger = None
    traceback.print_exc()
try:
    import enrich      # artwork, clean artist/title, AI style guess
except Exception:  # noqa: BLE001
    enrich = None
    traceback.print_exc()
import setlists        # noqa: E402  (ordered track lists, synced into SETS_DIR)
try:
    import beats       # beat map (Beat This!) and steady-tempo fix (Rubber Band)
except Exception:  # noqa: BLE001
    beats = None
    traceback.print_exc()
HAS_BEATS = bool(beats and beats.HAS_BEATS)
HAS_FIX = bool(HAS_BEATS and beats.HAS_FIX)

tag_q = queue.Queue()
tag_state = {"pending": set(), "current": None, "done": 0, "failed": 0}
tag_lock = threading.Lock()


def queue_autotag(rel, mode="full"):
    """mode: full (everything), upgrade (keep BPM/key, redo lookups and artwork),
    beats (beat map only), fix / unfix (steady-tempo copy, or put the original back)."""
    with tag_lock:
        if rel in tag_state["pending"] or rel == tag_state["current"]:
            return False
        tag_state["pending"].add(rel)
    tag_q.put((rel, mode))
    return True


ANALYSIS_KEYS = ("bpm", "bpm_candidates", "key", "name", "camelot", "confidence")


def map_beats(folder, meta):
    """Beat map for one track: Beat This! beats, tempo, and whether it drifts."""
    media = folder / meta.get("media", "")
    if not HAS_BEATS or (meta.get("duration") or 0) > 20 * 60:     # DJ sets: not worth it
        return None
    return beats.beat_map(media, meta.get("duration"), folder)


def autotag(folder, keep_analysis=False):
    """Work out BPM + key, map the beats, look the track up on MusicBrainz, find artwork and a
    style, then rewrite the MP3 tags."""
    mf = folder / "meta.json"
    meta = json.loads(mf.read_text(encoding="utf-8"))
    media = folder / meta.get("media", "")
    old = meta.get("auto") or {}
    auto = {"tagged_at": time.strftime("%Y-%m-%d %H:%M")}
    if old.get("beatmap") and (keep_analysis or meta.get("tempo_fixed")):
        auto["beatmap"] = old["beatmap"]          # a fixed track keeps its record of the fix
    elif HAS_BEATS:
        try:
            auto["beatmap"] = map_beats(folder, meta)
        except Exception as e:  # noqa: BLE001
            auto["beatmap_error"] = str(e)[:200]
            traceback.print_exc()
    if keep_analysis and old.get("bpm"):
        auto.update({k: old[k] for k in ANALYSIS_KEYS if k in old})
    else:
        try:
            auto.update(tagger.analyse(media, meta.get("duration")))
        except Exception as e:  # noqa: BLE001
            auto["analyse_error"] = str(e)[:200]
    try:
        auto["mb"] = tagger.musicbrainz(meta.get("title"), meta.get("channel"), meta.get("duration"))
    except Exception as e:  # noqa: BLE001
        auto["mb_error"] = str(e)[:200]
    # drum & bass detected at half speed? use the genre (MusicBrainz or the folder name) to fix it
    genre_text = " ".join(((auto.get("mb") or {}).get("genres") or []) + [genre_of(folder), meta.get("title") or ""])
    if enrich:
        try:
            auto.update(enrich.enrich(folder, {**meta, "auto": old}, auto.get("mb")))
        except Exception as e:  # noqa: BLE001
            auto["enrich_error"] = str(e)[:200]
            traceback.print_exc()
        genre_text += " " + " ".join(s["style"] for s in auto.get("style") or [] if s["score"] >= 0.5)
    if (auto.get("beatmap") or {}).get("bpm"):
        auto["bpm"] = auto["beatmap"]["bpm"]       # beat map is far more exact than the quick estimate
    else:
        auto["bpm"] = tagger.fix_bpm_for_genre(auto.get("bpm"), auto.get("bpm_candidates") or [], genre_text)
    meta = json.loads(mf.read_text(encoding="utf-8"))   # re-read: may have been edited meanwhile
    meta["auto"] = auto
    mf.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    tag_mp3(folder, meta, genre_of(folder))


def beatmap_only(folder):
    mf = folder / "meta.json"
    meta = json.loads(mf.read_text(encoding="utf-8"))
    bm = map_beats(folder, meta)
    meta = json.loads(mf.read_text(encoding="utf-8"))
    auto = meta.setdefault("auto", {})
    if meta.get("tempo_fixed") and auto.get("beatmap"):
        bm = {**bm, "fixed": auto["beatmap"].get("fixed")} if bm else auto["beatmap"]
    auto["beatmap"] = bm
    if bm and bm.get("bpm"):
        auto["bpm"] = bm["bpm"]
    mf.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    tag_mp3(folder, meta, genre_of(folder))


ORIGINAL = ".original"     # the untouched file is kept as '<name>.mp3.original' (Seamless ignores it)


def fix_track_tempo(folder):
    """Replace the MP3 with a steady-tempo copy, keeping the original beside it."""
    mf = folder / "meta.json"
    meta = json.loads(mf.read_text(encoding="utf-8"))
    media = folder / meta.get("media", "")
    orig = media.with_name(media.name + ORIGINAL)
    src = orig if orig.exists() else media
    bfile = folder / beats.BEATS_FILE
    if not bfile.exists() or orig.exists():          # beats must describe the original audio
        beats.beat_map(src, meta.get("duration"), folder)
    beat_times = json.loads(bfile.read_text(encoding="utf-8"))["beats"]
    before = (meta.get("auto") or {}).get("beatmap") or {}
    tmp = media.with_name(media.stem + ".steady.mp3")
    new_bpm = beats.fix_tempo(src, tmp, beat_times, bitrate=320)
    if not orig.exists():
        os.replace(media, orig)
    os.replace(tmp, media)
    meta = json.loads(mf.read_text(encoding="utf-8"))
    auto = meta.setdefault("auto", {})
    auto["beatmap"] = {**before, "bpm": new_bpm, "tempo": "fixed", "steady": True,
                       "fixed": {"at": time.strftime("%Y-%m-%d %H:%M"), "bpm": new_bpm,
                                 "was_range": before.get("tempo_range"), "was_drift_ms": before.get("drift_ms")}}
    auto["bpm"] = new_bpm
    if not meta.get("tempo_fixed"):
        meta["bitrate_before_fix"] = meta.get("bitrate")
    meta["tempo_fixed"] = True
    meta["bitrate"] = 320
    mf.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    tag_mp3(folder, meta, genre_of(folder))


def unfix_track_tempo(folder):
    """Put the original MP3 back."""
    mf = folder / "meta.json"
    meta = json.loads(mf.read_text(encoding="utf-8"))
    media = folder / meta.get("media", "")
    orig = media.with_name(media.name + ORIGINAL)
    if orig.exists():
        os.replace(orig, media)
    if meta.pop("tempo_fixed", None) and "bitrate_before_fix" in meta:
        meta["bitrate"] = meta.pop("bitrate_before_fix")
    mf.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    beatmap_only(folder)


def tag_worker():
    while True:
        rel, mode = tag_q.get()
        with tag_lock:
            tag_state["pending"].discard(rel)
            tag_state["current"] = rel
        try:
            folder = safe_folder(rel, item=True) or find_item(Path(rel).name)
            if folder and mode == "beats" and HAS_BEATS:
                beatmap_only(folder)
                tag_state["done"] += 1
            elif folder and mode == "fix" and HAS_FIX:
                fix_track_tempo(folder)
                tag_state["done"] += 1
            elif folder and mode == "unfix":
                unfix_track_tempo(folder)
                tag_state["done"] += 1
            elif folder and tagger:
                autotag(folder, mode == "upgrade")
                tag_state["done"] += 1
        except Exception:  # noqa: BLE001
            tag_state["failed"] += 1
            traceback.print_exc()
        with tag_lock:
            tag_state["current"] = None
        setlists.schedule_sync()


def find_item(rel_name):
    """Items can move folder while queued: find one by its own folder name."""
    for d in [DOWNLOADS] + [c for c in DOWNLOADS.iterdir() if c.is_dir()]:
        if (d / rel_name / "meta.json").exists():
            return d / rel_name
    return None


def genre_of(folder):
    return folder.parent.name if folder.parent != DOWNLOADS else ""


def retag(folder):
    """Refresh an MP3's genre tag after it moves folder."""
    try:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        if meta.get("media", "").lower().endswith(".mp3"):
            tag_mp3(folder, meta, genre_of(folder))
    except Exception:  # noqa: BLE001
        traceback.print_exc()


def migrate_names():
    """Older YouTool versions saved every file as audio.mp3 / video.mp4: rename to the title."""
    for mf in list(DOWNLOADS.glob("*/meta.json")) + list(DOWNLOADS.glob("*/*/meta.json")):
        try:
            meta = json.loads(mf.read_text(encoding="utf-8"))
            old = mf.parent / meta.get("media", "")
            if not old.is_file() or old.stem not in ("audio", "video"):
                continue
            new = mf.parent / media_name(meta.get("title"), old.suffix, mf.parent)
            if new.exists():
                continue
            old.rename(new)
            meta["media"] = new.name
            meta["kind"] = "audio" if new.suffix.lower() in AUDIO_EXT else "video"
            mf.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            (mf.parent / "embed.html").write_text(make_snippet(mf.parent, meta), encoding="utf-8")
            print(f"Renamed {old.name} -> {new.name} in {mf.parent.name}")
        except Exception:  # noqa: BLE001
            traceback.print_exc()
    # MP3s from older versions: add tags + cover art once
    for mf in list(DOWNLOADS.glob("*/meta.json")) + list(DOWNLOADS.glob("*/*/meta.json")):
        try:
            meta = json.loads(mf.read_text(encoding="utf-8"))
            if not meta.get("tagged") and meta.get("media", "").lower().endswith(".mp3"):
                tag_mp3(mf.parent, meta, genre_of(mf.parent))
        except Exception:  # noqa: BLE001
            traceback.print_exc()


# ---------------------------------------------------------------- YouTube's "not a bot" check
# When one connection asks YouTube for a lot in a short time, YouTube answers every request with
# "Sign in to confirm you're not a bot" for a while (hours, usually). Retrying only extends it, so
# YouTool then stops asking: no background lookups at all, and at most one request you start
# yourself (a preview, search or grab) every few minutes to see whether it has lifted.
YT_PAUSE = 30 * 60        # how long to stay quiet after YouTube says "not a bot"
YT_PROBE = 5 * 60         # while paused, at most one request you start yourself per this long
_YT_BLOCK_RE = re.compile(r"not a bot|confirm you.re not|HTTP Error 429|Too Many Requests", re.I)
# YouTube pauses the two kinds of request separately: often video lookups (previews, grabs) are
# refused while searches still work, so each kind has its own pause.
_yt = {k: {"until": 0.0, "probe": 0.0} for k in ("video", "search")}
_yt_lock = threading.Lock()


def yt_paused(kind="video"):
    """Seconds left in YouTube's pause for this kind of request (0 = ask freely)."""
    return max(0, int(_yt[kind]["until"] - time.time()))


def yt_message(kind="video"):
    left = yt_paused(kind)
    retry = min(left, max(0, int(_yt[kind]["probe"] - time.time())))
    when = (f"YouTool will try again in about {max(1, round(retry / 60))} min" if retry > 30
            else "your next one will check whether it has lifted")
    what = "previews and grabs" if kind == "video" else "searches"
    also = " Searching still works." if kind == "video" and not yt_paused("search") else ""
    return (f"YouTube has paused {what} from this internet connection because it thinks they're "
            f"automated. It usually clears within a few hours; {when}.{also}")


def yt_gate(kind="video"):
    """Call before a request you start yourself; raises while YouTube's pause is on (except for an
    occasional check whether it has lifted)."""
    with _yt_lock:
        st, now = _yt[kind], time.time()
        if st["until"] <= now:
            return
        if st["probe"] > now:
            raise RuntimeError(yt_message(kind))
        st["probe"] = now + YT_PROBE        # this request is the check


def yt_result(err=None, kind="video"):
    """Report how a YouTube request went. Returns True if it was YouTube's "not a bot" answer."""
    with _yt_lock:
        st = _yt[kind]
        if err is None:
            st["until"] = 0.0               # it worked: the pause is over
            return False
        if not _YT_BLOCK_RE.search(str(err)):
            return False
        if st["until"] <= time.time():
            print(f"YouTube says 'not a bot' ({kind}): pausing those requests for {YT_PAUSE // 60} min")
        st["until"] = time.time() + YT_PAUSE
        st["probe"] = time.time() + YT_PROBE
        return True


def worker():
    while True:
        jid = work_q.get()
        with jobs_lock:
            job = jobs.get(jid)
            if not job or job["state"] != "queued":   # cancelled while waiting
                work_q.task_done()
                continue
            job["state"] = "running"
        set_job(jid, status="Fetching video info...")
        try:
            yt_gate()
            with yt_dlp.YoutubeDL(build_opts(job)) as ydl:
                info = ydl.extract_info(job["url"], download=True)
            yt_result()
            entries = info.get("entries") if info.get("_type") == "playlist" else [info]
            done = [f for e in (entries or []) if e for f in [finish_entry(e, job["quality"])] if f]
            if not done:
                raise RuntimeError("Nothing was downloaded. " + " ".join(job["warnings"][-2:]))
            set_job(jid, state="done", progress=100, folders=done,
                    status=f"Done - {len(done)} item(s) saved")
            if job.get("setlist"):
                try:
                    setlists.add(job["setlist"], done)
                except KeyError:
                    pass
            if job.get("autotag") and job["quality"].startswith("mp3"):
                for rel in done:
                    queue_autotag(rel)
        except Exception as e:  # noqa: BLE001
            msg = yt_message() if yt_result(e) else str(e).replace("\x1b[0;31mERROR:\x1b[0m ", "")
            set_job(jid, state="error", status=msg[:500])
            if not yt_paused():
                traceback.print_exc()
        work_q.task_done()


# ---------------------------------------------------------------- library
def is_category(d):
    """A genre folder: holds video folders but no files of its own."""
    return (d.is_dir() and not (d / "meta.json").exists() and not ITEM_DIR.search(d.name)
            and not any(f.is_file() for f in d.iterdir()))


def read_item(d, category):
    mf = d / "meta.json"
    try:
        m = json.loads(mf.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    files = [f for f in d.iterdir() if f.is_file()]
    m["folder"] = d.relative_to(DOWNLOADS).as_posix()
    m["category"] = category
    m["kind"] = m.get("kind") or ("audio" if Path(m.get("media", "")).suffix.lower() in AUDIO_EXT else "video")
    m["size_mb"] = round(sum(f.stat().st_size for f in files) / 1e6, 1)
    m["files"] = sorted(f.name for f in files)
    m["has_poster"] = (d / "poster.jpg").exists()
    art = cover_file(d)
    m["cover"] = art.name if art else None
    m["cover_v"] = int(art.stat().st_mtime) if art else 0     # so the page reloads a changed cover
    m["mtime"] = mf.stat().st_mtime
    m["eff"] = effective_tags(m, category)
    return m


def library():
    items, cats = [], []
    for d in DOWNLOADS.iterdir():
        if (d / "meta.json").exists():
            items.append(read_item(d, ""))
        elif is_category(d):
            n = 0
            for sub in d.iterdir():
                if (sub / "meta.json").exists():
                    items.append(read_item(sub, d.name))
                    n += 1
            cats.append({"name": d.name, "count": n})
    items = sorted((m for m in items if m), key=lambda m: m["mtime"], reverse=True)
    return {"items": items, "categories": sorted(cats, key=lambda c: c["name"].lower())}


def library_ids():
    """YouTube ids already in the library, e.g. {'<11-character id>': ['mp3-192', ...]}."""
    have = {}
    for mf in list(DOWNLOADS.glob("*/meta.json")) + list(DOWNLOADS.glob("*/*/meta.json")):
        m = re.search(r"_([\w-]{11})(?:_mp3-(\d+)k)?$", mf.parent.name)
        if m:
            have.setdefault(m.group(1), []).append(f"mp3-{m.group(2)}" if m.group(2) else "video")
    return have


def playlist_url(url):
    """'watch?v=X&list=PL..' -> the playlist page, so we get every song, not just the one video."""
    lid = (parse_qs(urlparse(url).query).get("list") or [""])[0]
    return f"https://www.youtube.com/playlist?list={lid}" if re.fullmatch(r"[\w-]+", lid) else url


def list_playlist(url, limit=1000):
    """Every video in a playlist (titles only, nothing downloaded)."""
    opts = {"extract_flat": "in_playlist", "quiet": True, "no_warnings": True,
            "playlistend": limit, "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(playlist_url(url), download=False)
    if info.get("_type") != "playlist":
        raise RuntimeError("That link isn't a playlist.")
    have, songs, seen = library_ids(), [], set()
    for e in info.get("entries") or []:
        vid = (e or {}).get("id")
        title = e.get("title") or "" if e else ""
        if not vid or vid in seen or title in ("[Private video]", "[Deleted video]"):
            continue
        seen.add(vid)
        songs.append({"id": vid, "title": title, "duration": e.get("duration"),
                      "channel": e.get("channel") or e.get("uploader"),
                      "url": f"https://www.youtube.com/watch?v={vid}", "have": have.get(vid, [])})
    return {"title": info.get("title") or "Playlist", "count": len(songs), "songs": songs}


# ---------------------------------------------------------------- recycle bin, duplicates, similar
def to_recycle_bin(path):
    """Delete a folder by moving it to the Windows Recycle Bin, so a mistake can be undone."""
    if os.name != "nt":
        try:   # Linux/macOS: the desktop's Trash (send2trash is installed with YouTool there)
            from send2trash import send2trash
            send2trash(str(path))
        except ImportError:
            shutil.rmtree(path)
        return
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_uint16),
                    ("fAnyOperationsAborted", wintypes.BOOL), ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", wintypes.LPCWSTR)]
    # FO_DELETE with FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    op = SHFILEOPSTRUCTW(None, 3, str(Path(path).resolve()) + "\0", None, 0x40 | 0x10 | 0x4 | 0x400, False, None, None)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc or op.fAnyOperationsAborted or Path(path).exists():
        raise RuntimeError(f"Couldn't move it to the Recycle Bin (code {rc}).")


def _song_key(m):
    """'Avicii - Levels (Extended Mix)' -> 'aviciilevelsextendedmix', to spot the same song."""
    t = effective_tags(m)
    return re.sub(r"[^a-z0-9]", "", f"{t.get('artist') or ''}{t.get('title') or ''}".lower())


def duplicates():
    """Groups of copies of the same track: the same YouTube video saved twice, or the same
    artist + title at (nearly) the same length. The first in each group is the one to keep."""
    items = [m for m in library()["items"] if m.get("kind") == "audio" or m.get("kind") == "video"]
    parent = list(range(len(items)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    seen = {}
    for i, m in enumerate(items):
        vid = re.search(r"_([\w-]{11})(?:_mp3-\d+k)?$", m["folder"])
        keys = [("id", m["kind"], vid.group(1))] if vid else []
        sk = _song_key(m)
        if len(sk) > 6:
            keys.append(("song", m["kind"], sk))
        for k in keys:
            for j in seen.get(k, []):
                if abs((items[j].get("duration") or 0) - (m.get("duration") or 0)) <= 2:
                    parent[root(i)] = root(j)
            seen.setdefault(k, []).append(i)
    groups = {}
    for i in range(len(items)):
        groups.setdefault(root(i), []).append(items[i])

    def keep_score(m):      # the copy most worth keeping comes first
        a = m.get("auto") or {}
        return (bool(m.get("tempo_fixed")), bool(m.get("tags")), m.get("bitrate") or 0,
                bool(a.get("cover")) and a.get("cover") != "thumbnail", bool(m.get("category")),
                bool(a), -m.get("mtime", 0))
    out = []
    for g in groups.values():
        if len(g) > 1:
            g.sort(key=keep_score, reverse=True)
            out.append([{"folder": m["folder"], "category": m.get("category") or "", "title": effective_tags(m)["title"]
                         if m.get("kind") == "audio" else m.get("title"), "duration": m.get("duration"),
                         "bitrate": m.get("bitrate"), "kind": m.get("kind"), "cover": m.get("cover"),
                         "cover_v": m.get("cover_v"), "fixed": bool(m.get("tempo_fixed")),
                         "edited": bool(m.get("tags"))} for m in g])
    out.sort(key=lambda g: g[0]["title"] or "")
    return out


def _flat(url, limit):
    opts = {"extract_flat": "in_playlist", "quiet": True, "no_warnings": True,
            "playlistend": limit, "skip_download": True, "noplaylist": False}
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False).get("entries") or []


def yt_search(q):
    """A YouTube search for single tracks: only videos of 4-20 minutes, so no hour-long DJ sets."""
    return "https://www.youtube.com/results?search_query=" + quote(q) + "&sp=EgIYAw%253D%253D"


def similar(folder=None, query=None):
    """Songs on YouTube like one of yours: YouTube's own Mix for that track (what it plays next),
    plus a search for its style. Songs already in your library are left out."""
    sources, skip_title = [], ""
    if folder:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        vid = re.search(r"_([\w-]{11})(?:_mp3-\d+k)?$", folder.name)
        auto = meta.get("auto") or {}
        tags = effective_tags(meta, folder.parent.name if folder.parent != DOWNLOADS else "")
        style = ((auto.get("style") or [{}])[0]).get("style") or tags.get("genre")
        if vid:
            v = vid.group(1)
            sources.append(("YouTube's mix for this track", f"https://www.youtube.com/watch?v={v}&list=RD{v}", 50))
        artist = tagger.main_artist(tags.get("artist") or "") or tags.get("artist")
        if artist:
            sources.append((f"More from {artist}", yt_search(f"{artist} extended mix"), 25))
        core = re.sub(r"\(.*?\)|\[.*?\]", "", tags.get("title") or "")     # 'Do It To It (Extended Mix)' -> 'Do It To It'
        skip_title = re.sub(r"[^a-z0-9]", "", core.lower())
        if style:
            sources.append((f"More {style}", yt_search(f"{style} extended mix"), 30))
    if query:
        sources.append((f"Search: {query}", yt_search(query), 40))
    lib = library()["items"]
    have_ids = library_ids()
    have_songs = {_song_key(m) for m in lib if m.get("kind") == "audio"}
    groups, shown = [], set()
    try:
        yt_gate("search")
    except RuntimeError as e:
        return [{"label": "YouTube", "error": str(e), "songs": []}]
    for label, url, limit in sources:
        if yt_paused("search"):                   # an earlier group just hit the pause: stop asking
            groups.append({"label": label, "error": yt_message("search"), "songs": []})
            continue
        try:
            entries = _flat(url, limit)
            yt_result(kind="search")
        except Exception as e:  # noqa: BLE001
            groups.append({"label": label, "error": (yt_message("search") if yt_result(e, "search") else str(e))[:300], "songs": []})
            continue
        songs = []
        for e in entries:
            vid, title, dur = (e or {}).get("id"), (e or {}).get("title") or "", (e or {}).get("duration")
            if not vid or vid in shown or vid in have_ids or title in ("[Private video]", "[Deleted video]"):
                continue
            if dur and not 90 <= dur <= 15 * 60:          # skip short clips and hour-long DJ sets
                continue
            norm = re.sub(r"[^a-z0-9]", "", title.lower())
            if norm in have_songs or (len(skip_title) > 3 and skip_title in norm):   # other uploads of this song
                continue
            shown.add(vid)
            songs.append({"id": vid, "title": title, "duration": dur,
                          "channel": e.get("channel") or e.get("uploader"),
                          "url": f"https://www.youtube.com/watch?v={vid}"})
        groups.append({"label": label, "songs": songs})
    return groups


_preview_cache = {}     # YouTube id -> (expires, stream url, title, usable from)
_preview_busy = {}      # YouTube id -> Event while a lookup for it is running
_preview_lock = threading.Lock()
_warm_queue = []        # YouTube ids to look up in the background; newest (hovered) first
_warm_wake = threading.Condition(_preview_lock)
_WARM_WORKERS = 1       # background lookups at once (each runs yt-dlp + deno)
_WARM_GAP = 4.0         # seconds between background lookups, so YouTool never floods YouTube


def _resolve_preview(vid):
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True,
            "format": "bestaudio[ext=m4a]/bestaudio[acodec^=mp4a]/bestaudio/best"}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)
    except Exception as e:  # noqa: BLE001
        if yt_result(e):
            raise RuntimeError(yt_message()) from None
        raise
    yt_result()
    url = info.get("url") or ((info.get("requested_formats") or [{}])[0]).get("url")
    if not url:
        raise RuntimeError("No audio stream found.")
    # The address works for a few hours ('expire' in it); YouTube also refuses it (403) until
    # 'available_at', a few seconds after it was handed out.
    m = re.search(r"[?&]expire=(\d+)", url)
    expires = min(int(m.group(1)) - 600, time.time() + 3 * 3600) if m else time.time() + 3 * 3600
    ready = float(info.get("available_at") or 0)
    return expires, url, info.get("title") or "", ready


def preview_url(vid, fresh=False, wait=True):
    """A direct audio stream for a YouTube video, so YouTool's own player can preview it before
    downloading. The address only works from this computer and for a few hours, so it's cached
    briefly and never stored. Lookups for the same video share one yt-dlp run, and with wait=True
    this returns only once YouTube will actually serve the address."""
    while True:
        with _preview_lock:
            hit = _preview_cache.get(vid)
            if fresh and hit:
                _preview_cache.pop(vid, None)
                hit, fresh = None, False
            if hit and hit[0] > time.time():
                break
            ev = _preview_busy.get(vid)
            if ev is None:            # nobody is looking this one up: we do it
                ev = _preview_busy[vid] = threading.Event()
                mine = True
            else:
                mine = False
        if not mine:
            ev.wait(60)
            with _preview_lock:
                hit = _preview_cache.get(vid)
            if hit:
                break
            raise RuntimeError(yt_message() if yt_paused() else "YouTube wouldn't give a preview for this one.")
        try:
            yt_gate()
            entry = _resolve_preview(vid)
            with _preview_lock:
                if len(_preview_cache) > 300:
                    _preview_cache.clear()
                _preview_cache[vid] = entry
        finally:
            with _preview_lock:
                _preview_busy.pop(vid, None)
            ev.set()
    expires, url, title, ready = hit
    if wait and ready > time.time():
        time.sleep(min(ready - time.time(), 15))
    return url, title


def warm_previews(ids):
    """Look up previews in the background (search results, hovered items) so a click plays at once.
    The newest request goes first, so the result under the pointer beats a page of search results.
    A click never waits for these: it does its own lookup (or joins the one already running)."""
    if yt_paused():                       # YouTube asked us to slow down: no background lookups
        return
    with _warm_wake:
        if not getattr(warm_previews, "started", False):
            warm_previews.started = True
            for _ in range(_WARM_WORKERS):
                threading.Thread(target=_warm_worker, daemon=True).start()
        for vid in reversed(ids[:4]):     # ids[0] ends up first in line
            if vid in _warm_queue:
                _warm_queue.remove(vid)
            _warm_queue.append(vid)
        del _warm_queue[:-8]              # forget old requests nobody is looking at any more
        _warm_wake.notify_all()


def _warm_worker():
    while True:
        with _warm_wake:
            while not _warm_queue:
                _warm_wake.wait()
            vid = _warm_queue.pop()
            hit = _preview_cache.get(vid)
            if (hit and hit[0] > time.time()) or vid in _preview_busy:
                continue
        if yt_paused():                   # never probe in the background: only a click may
            with _warm_wake:
                _warm_queue.clear()
            continue
        try:
            preview_url(vid, wait=False)
        except Exception:  # noqa: BLE001  a click will report it if it still fails
            pass
        time.sleep(_WARM_GAP)


def setlist_track(rel):
    """For the setlist sync: a library track's audio file, artist and title (or None)."""
    folder = safe_folder(rel, item=True)
    if not folder:
        return None
    try:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    media = folder / meta.get("media", "")
    if not media.is_file() or media.suffix.lower() not in setlists.AUDIO_EXT:
        return None
    t = effective_tags(meta, folder.parent.name if folder.parent != DOWNLOADS.resolve() else "")
    return media, t.get("artist") or "", t.get("title") or meta.get("title") or media.stem


def setlists_info():
    return {"folder": str(SETS_DIR), "sets": setlists.all_sets(), "error": setlists.STATE["last_error"]}


def safe_folder(rel, item=False):
    """Resolve 'Item' or 'Genre/Item' inside downloads/, refusing anything outside it."""
    rel = str(rel or "").strip("/")
    if not rel:
        return None
    p = (DOWNLOADS / rel).resolve()
    try:
        depth = len(p.relative_to(DOWNLOADS.resolve()).parts)
    except ValueError:
        return None
    if not 1 <= depth <= 2 or not p.is_dir():
        return None
    if item and not (p / "meta.json").exists():
        return None
    return p


# ---------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, download_name=None, no_cache=False):
        size = path.stat().st_size
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix == ".vtt":
            ctype = "text/vtt"
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a) if a else max(0, size - int(b))
            end = int(b) if a and b else size - 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if no_cache:   # the page itself: always ask, so an update is never hidden by the browser cache
            self.send_header("Cache-Control", "no-cache")
        if download_name:
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(download_name)}")
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    chunk = f.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                pass

    def do_GET(self):
        u = urlparse(self.path)
        path, qs = unquote(u.path), parse_qs(u.query)
        if path in ("/", "/index.html"):
            return self.send_file(ROOT / "index.html", no_cache=True)
        if path == "/api/status":
            with jobs_lock:
                js = sorted(jobs.values(), key=lambda j: j["created"], reverse=True)
            with tag_lock:
                tags = {"pending": len(tag_state["pending"]), "current": tag_state["current"],
                        "done": tag_state["done"], "failed": tag_state["failed"],
                        "available": tagger is not None,
                        "bpm_key": bool(tagger and tagger.HAS_LIBROSA),
                        "artwork": bool(enrich),
                        "beats": HAS_BEATS, "fix": HAS_FIX,
                        "ai": bool(enrich and enrich.HAS_AI)}
            return self.send_json({"jobs": js, "ffmpeg": HAS_FFMPEG, "tagging": tags,
                                   "ytdlp": yt_dlp.version.__version__,
                                   "app": "youtool", "version": APP_VERSION, "root": str(ROOT),
                                   "yt_paused": yt_paused(),
                                   "yt_message": yt_message() if yt_paused() else "",
                                   "yt_search_paused": yt_paused("search")})
        if path == "/api/library":
            return self.send_json(library())
        if path == "/api/setlists":
            return self.send_json(setlists_info())
        if path == "/api/preview/warm":   # ?ids=a,b,c -> look these up in the background
            ids = [v for v in qs.get("ids", [""])[0].split(",") if re.fullmatch(r"[\w-]{11}", v)]
            warm_previews(ids)
            return self.send_json({"ok": True, "warming": len(ids)})
        if path == "/api/preview":     # ?id=YouTubeId -> redirect to its audio stream
            vid = qs.get("id", [""])[0]
            if not re.fullmatch(r"[\w-]{11}", vid):
                return self.send_json({"error": "bad id"}, 400)
            try:
                url, _ = preview_url(vid, fresh=qs.get("fresh", [""])[0] == "1")
            except Exception as e:  # noqa: BLE001
                return self.send_json({"error": str(e).replace("\x1b[0;31mERROR:\x1b[0m ", "")[:300]}, 502)
            self.send_response(302)
            self.send_header("Location", url)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if path == "/api/zip":
            folder = safe_folder(qs.get("folder", [""])[0], item=True)
            if not folder:
                return self.send_json({"error": "not found"}, 404)
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
                for f in folder.iterdir():
                    if f.is_file() and f.name != "meta.json":
                        z.write(f, f"{folder.name}/{f.name}")
            data = buf.getvalue()
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition",
                             f"attachment; filename*=UTF-8''{quote(folder.name)}.zip")
            self.end_headers()
            self.wfile.write(data)
            return
        if path.startswith("/files/"):
            parts = path[7:].split("/")
            if 2 <= len(parts) <= 3:
                folder = safe_folder("/".join(parts[:-1]), item=True)
                if folder:
                    f = (folder / parts[-1]).resolve()
                    if f.parent == folder and f.is_file():
                        return self.send_file(f, parts[-1] if "dl" in qs else None)
        self.send_json({"error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self.send_json({"error": "bad json"}, 400)
        path = urlparse(self.path).path
        if path == "/api/playlist":   # list the songs in a playlist so each can be its own download
            url = str(data.get("url", "")).strip()
            if not url.startswith("http"):
                return self.send_json({"error": "Paste a playlist link."}, 400)
            try:
                yt_gate("search")
                out = list_playlist(url)
                yt_result(kind="search")
                return self.send_json(out)
            except Exception as e:  # noqa: BLE001
                if yt_result(e, "search") or yt_paused("search"):
                    return self.send_json({"error": yt_message("search")}, 429)
                msg = str(e).replace("\x1b[0;31mERROR:\x1b[0m ", "")
                return self.send_json({"error": f"Couldn't read that playlist. {msg[:300]}"}, 400)
        if path == "/api/download":
            # items: [{"url": ..., "category": ...}]  (a batch, processed PARALLEL at a time)
            items = data.get("items") or [{"url": u} for u in str(data.get("urls", "")).split()]
            seen, todo = set(), []
            for it in items:
                url = str(it.get("url", "")).strip()
                if url and url not in seen:
                    seen.add(url)
                    todo.append((url, clean_cat(it.get("category") or data.get("category"))))
            if not todo:
                return self.send_json({"error": "Paste at least one link."}, 400)
            quality = str(data.get("quality", "720"))
            if quality not in QUALITIES:
                quality = "720"
            batch, created, now = uuid.uuid4().hex[:6], [], time.time()
            for i, (url, cat) in enumerate(todo):
                if cat:
                    (DOWNLOADS / cat).mkdir(exist_ok=True)
                jid = uuid.uuid4().hex[:8]
                with jobs_lock:
                    jobs[jid] = {"id": jid, "url": url, "quality": quality, "category": cat,
                                 "batch": batch, "subs": bool(data.get("subs")),
                                 "sublang": str(data.get("sublang") or "en")[:10],
                                 "playlist": bool(data.get("playlist")),
                                 "autotag": bool(data.get("autotag", True)),
                                 "setlist": str(it.get("setlist") or data.get("setlist") or "") or None,
                                 "state": "queued", "status": "Waiting...", "progress": 0,
                                 "warnings": [], "folders": [], "created": now + i / 1000}
                work_q.put(jid)
                created.append(jid)
            return self.send_json({"jobs": created, "batch": batch})
        if path == "/api/autotag":
            if not tagger:
                return self.send_json({"error": "Auto-tagging isn't installed."}, 400)
            upgrade = bool(data.get("upgrade"))   # tagged before artwork existed: keep BPM/key, add the rest
            if data.get("all"):   # every MP3 not tagged yet (or all of them with force)
                lib = library()["items"]
                rels = [m["folder"] for m in lib if m["kind"] == "audio" and (
                    data.get("force") or not m.get("auto")
                    or (upgrade and "covers" not in m["auto"]))]
            else:
                rels = [str(data.get("folder", ""))]
            n = sum(queue_autotag(r, "upgrade" if upgrade else "full") for r in rels if safe_folder(r, item=True))
            return self.send_json({"ok": True, "queued": n})
        if path == "/api/beats":   # {folder} or {all: true}: map the beats; {folder, fix|unfix: true}
            if not HAS_BEATS:
                return self.send_json({"error": "Beat mapping isn't installed. Run install-ai.bat."}, 400)
            if data.get("fix") or data.get("unfix"):
                if data.get("fix") and not HAS_FIX:
                    return self.send_json({"error": "Tempo fixing isn't installed. Run install-ai.bat."}, 400)
                mode = "fix" if data.get("fix") else "unfix"
                if data.get("all"):     # every track whose tempo drifts (and isn't fixed yet)
                    rels = [m["folder"] for m in library()["items"] if m["kind"] == "audio"
                            and ((m.get("auto") or {}).get("beatmap") or {}).get("tempo") == "drifts"]
                else:
                    rels = [str(data.get("folder", ""))]
            else:
                mode = "beats"
                if data.get("all"):
                    rels = [m["folder"] for m in library()["items"] if m["kind"] == "audio"
                            and not (m.get("auto") or {}).get("beatmap") and (m.get("duration") or 0) <= 1200]
                else:
                    rels = [str(data.get("folder", ""))]
            n = sum(queue_autotag(r, mode) for r in rels if safe_folder(r, item=True))
            return self.send_json({"ok": True, "queued": n})
        if path == "/api/cover":   # pick the artwork: {folder, choice: index into auto.covers | "thumbnail"}
            folder = safe_folder(str(data.get("folder", "")), item=True)
            if not folder or not enrich:
                return self.send_json({"error": "not found"}, 404)
            mf = folder / "meta.json"
            meta = json.loads(mf.read_text(encoding="utf-8"))
            auto, choice = meta.get("auto") or {}, data.get("choice")
            if choice == "thumbnail":
                (folder / enrich.COVER).unlink(missing_ok=True)
                auto["cover"] = "thumbnail"
                if "upscaled" not in (auto.get("thumb") or ""):     # sharpen it now it's the cover
                    note = enrich.clean_thumbnail(folder / "poster.jpg", folder / enrich.THUMB)
                    if note:
                        auto["thumb"] = note
            else:
                covers = auto.get("covers") or []
                if not isinstance(choice, int) or not 0 <= choice < len(covers):
                    return self.send_json({"error": "Unknown cover."}, 400)
                if not enrich.save_cover(covers[choice]["url"], folder / enrich.COVER, min_side=1):
                    return self.send_json({"error": "Couldn't download that cover."}, 502)
                auto["cover"], auto["cover_i"] = covers[choice]["src"], choice
            meta["auto"], meta["cover_pick"] = auto, True
            mf.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            tag_mp3(folder, meta, genre_of(folder))
            setlists.schedule_sync()
            return self.send_json({"ok": True})
        if path == "/api/tags":   # your own edits, which always win over the automatic ones
            folder = safe_folder(str(data.get("folder", "")), item=True)
            if not folder:
                return self.send_json({"error": "not found"}, 404)
            mf = folder / "meta.json"
            meta = json.loads(mf.read_text(encoding="utf-8"))
            keep = ("title", "artist", "album", "year", "genre", "bpm", "key")
            # only remember what you actually changed, so a later auto-tag can still fill the rest
            base = effective_tags({**meta, "tags": {}}, genre_of(folder))
            meta["tags"] = {k: str(v).strip()[:200] for k, v in (data.get("tags") or {}).items()
                            if k in keep and str(v).strip() and str(v).strip() != str(base.get(k) or "")}
            mf.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            if meta.get("kind") == "audio" or meta.get("media", "").lower().endswith(".mp3"):
                tag_mp3(folder, meta, genre_of(folder))
            setlists.schedule_sync()
            return self.send_json({"ok": True})
        if path == "/api/retry":
            with jobs_lock:
                ids = [j["id"] for j in jobs.values() if j["state"] == "error"
                       and (not data.get("id") or j["id"] == data.get("id"))]
                for jid in ids:
                    jobs[jid].update(state="queued", status="Waiting...", progress=0, warnings=[])
            for jid in ids:
                work_q.put(jid)
            return self.send_json({"ok": True, "count": len(ids)})
        if path == "/api/cancel":
            with jobs_lock:
                for k in [k for k, j in jobs.items() if j["state"] == "queued"]:
                    del jobs[k]
            return self.send_json({"ok": True})
        if path == "/api/delete":
            folder = safe_folder(str(data.get("folder", "")), item=True)
            if folder:
                try:
                    to_recycle_bin(folder)
                except Exception as e:  # noqa: BLE001
                    return self.send_json({"error": str(e)}, 500)
                setlists.forget([str(data.get("folder", "")).strip("/")])
                return self.send_json({"ok": True})
            return self.send_json({"error": "not found"}, 404)
        if path == "/api/duplicates":   # {} -> groups; {remove: [folders]} -> to the Recycle Bin
            if "remove" not in data:
                return self.send_json({"groups": duplicates()})
            gone, failed = [], []
            for rel in data.get("remove") or []:
                folder = safe_folder(str(rel), item=True)
                try:
                    if not folder:
                        raise RuntimeError("not found")
                    to_recycle_bin(folder)
                    gone.append(rel)
                except Exception as e:  # noqa: BLE001
                    failed.append({"folder": rel, "error": str(e)})
            setlists.forget(gone)
            return self.send_json({"removed": gone, "failed": failed})
        if path == "/api/setlists":
            act, sid = data.get("action"), str(data.get("id") or "")
            try:
                if act == "create":
                    s = setlists.create(data.get("name"))
                    if data.get("tracks"):
                        s = setlists.set_tracks(s["id"], data["tracks"])
                    return self.send_json({"set": s, **setlists_info()})
                if act == "rename":
                    setlists.rename(sid, data.get("name"))
                elif act == "delete":
                    setlists.delete(sid)
                elif act == "tracks":
                    setlists.set_tracks(sid, data.get("tracks") or [])
                elif act == "add":
                    setlists.add(sid, data.get("tracks") or [])
                elif act == "open":
                    s = next((x for x in setlists.all_sets() if x["id"] == sid), None)
                    target = SETS_DIR / s["dir"] if s else SETS_DIR
                    target.mkdir(parents=True, exist_ok=True)
                    if os.name == "nt":
                        os.startfile(target)  # noqa: S606
                    else:
                        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(target)])
                else:
                    return self.send_json({"error": "unknown action"}, 400)
            except (KeyError, ValueError) as e:
                return self.send_json({"error": str(e).strip("'")}, 400)
            return self.send_json(setlists_info())
        if path == "/api/similar":   # {folder} or {query}: songs on YouTube like it
            folder = safe_folder(str(data.get("folder", "")), item=True) if data.get("folder") else None
            query = str(data.get("query") or "").strip()[:120]
            if not folder and not query:
                return self.send_json({"error": "Pick a track or type a search."}, 400)
            return self.send_json({"groups": similar(folder, query)})
        if path == "/api/move":
            folder = safe_folder(str(data.get("folder", "")), item=True)
            cat = clean_cat(data.get("category"))
            if not folder:
                return self.send_json({"error": "not found"}, 404)
            dest_dir = DOWNLOADS / cat if cat else DOWNLOADS
            dest_dir.mkdir(exist_ok=True)
            dest = dest_dir / folder.name
            if dest.resolve() == folder:
                return self.send_json({"ok": True})
            if dest.exists():
                return self.send_json({"error": "That folder already has this item."}, 409)
            shutil.move(str(folder), str(dest))
            retag(dest)
            old_rel, new_rel = folder.relative_to(DOWNLOADS.resolve()).as_posix(), dest.relative_to(DOWNLOADS).as_posix()
            setlists.remap(lambda t: new_rel if t == old_rel else t)
            return self.send_json({"ok": True})
        if path == "/api/category":
            act, name = data.get("action"), clean_cat(data.get("name"))
            if not name:
                return self.send_json({"error": "Give the folder a name."}, 400)
            d = DOWNLOADS / name
            if act == "create":
                if d.exists() and not is_category(d):
                    return self.send_json({"error": "That name is taken."}, 409)
                d.mkdir(exist_ok=True)
                return self.send_json({"ok": True, "name": name})
            if not is_category(d):
                return self.send_json({"error": "Folder not found."}, 404)
            if act == "rename":
                new = clean_cat(data.get("new"))
                if not new or (DOWNLOADS / new).exists():
                    return self.send_json({"error": "Pick a different name."}, 409)
                d.rename(DOWNLOADS / new)
                for sub in (DOWNLOADS / new).iterdir():
                    retag(sub)
                setlists.remap(lambda t: new + t[len(name):] if t.startswith(name + "/") else t)
                return self.send_json({"ok": True, "name": new})
            if act == "delete":   # items go back to "Unsorted", nothing is lost
                for sub in list(d.iterdir()):
                    if not (DOWNLOADS / sub.name).exists():
                        shutil.move(str(sub), str(DOWNLOADS / sub.name))
                        retag(DOWNLOADS / sub.name)
                        setlists.remap(lambda t, a=f"{name}/{sub.name}", b=sub.name: b if t == a else t)
                if not any(d.iterdir()):
                    d.rmdir()
                return self.send_json({"ok": True})
            return self.send_json({"error": "unknown action"}, 400)
        if path == "/api/open":
            folder = safe_folder(str(data.get("folder", ""))) or DOWNLOADS
            if sys.platform == "win32":
                os.startfile(folder)  # noqa: S606
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])
            return self.send_json({"ok": True})
        if path == "/api/clear":
            with jobs_lock:
                for k in [k for k, j in jobs.items() if j["state"] in ("done", "error")]:
                    del jobs[k]
            return self.send_json({"ok": True})
        if path == "/api/update":
            r = subprocess.run([sys.executable, "-m", "pip", "install", "-U", "yt-dlp[default]"],
                               capture_output=True, text=True)
            return self.send_json({"ok": r.returncode == 0,
                                   "output": (r.stdout + r.stderr)[-1500:],
                                   "note": "Restart the app to use the new version."})
        if path == "/api/quit":
            self.send_json({"ok": True})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        self.send_json({"error": "not found"}, 404)


class Server(ThreadingHTTPServer):
    # On Windows "reuse address" lets a second copy grab the same port; never allow that.
    allow_reuse_address = sys.platform != "win32"
    allow_reuse_port = False
    daemon_threads = True


def already_running(port):
    """True if a YouTool is already answering on this port."""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=1.5) as r:
            return "ytdlp" in r.read().decode()
    except Exception:  # noqa: BLE001
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--lan", action="store_true", help="listen on all network interfaces")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    url = f"http://127.0.0.1:{a.port}"
    # Launched twice (e.g. double-clicked the shortcut again)? Just show the open one.
    if already_running(a.port):
        webbrowser.open(url)
        return
    threading.Thread(target=migrate_names, daemon=True).start()   # one-off tidy-up of older downloads
    threading.Thread(target=tag_worker, daemon=True).start()
    setlists.setup(DATA, SETS_DIR, setlist_track)
    for _ in range(PARALLEL):
        threading.Thread(target=worker, daemon=True).start()
    host = "0.0.0.0" if a.lan else "127.0.0.1"
    try:
        srv = Server((host, a.port), Handler)
    except OSError:   # port taken (another YouTool starting at the same moment): show that one
        webbrowser.open(url)
        return
    print(f"YouTool running at {url}  (Ctrl+C to stop)")
    print(f"yt-dlp {yt_dlp.version.__version__} | ffmpeg: {'found' if HAS_FFMPEG else 'NOT FOUND'}")
    print(f"Saving to {DOWNLOADS}")
    if not a.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
