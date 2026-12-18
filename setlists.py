"""
Setlists: ordered lists of library tracks, each mirrored into its own folder under
"Seamless Sets" so Seamless DJ only ever needs that one folder adding.

The folder is kept in step automatically: add, remove or reorder tracks and the files follow,
numbered in play order ("01 - Artist - Title.mp3"). Files are hard links to the library MP3s,
so they take no extra space (a plain copy is made only if a hard link isn't possible, e.g.
another drive). Seamless's own files (its analysis .json) are never touched.
"""
import json
import os
import re
import shutil
import threading
import time
import traceback
import uuid
from pathlib import Path

AUDIO_EXT = {".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg"}
_lock = threading.RLock()
_wake = threading.Event()
STATE = {"file": None, "dir": None, "lookup": None, "last_error": None}


def setup(data_dir, sets_dir, lookup):
    """data_dir: where setlists.json lives. sets_dir: the folder Seamless watches.
    lookup(rel) -> (media Path, artist, title) or None for a library track."""
    STATE["file"] = Path(data_dir) / "setlists.json"
    STATE["dir"] = Path(sets_dir)
    STATE["lookup"] = lookup
    STATE["dir"].mkdir(parents=True, exist_ok=True)
    threading.Thread(target=_syncer, daemon=True).start()
    schedule_sync()


# ---------------------------------------------------------------- storage
def _load():
    try:
        return json.loads(STATE["file"].read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {"sets": []}


def _save(d):
    tmp = STATE["file"].with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=2), encoding="utf-8")
    os.replace(tmp, STATE["file"])


def safe_name(s, n=80):
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", str(s or "")).strip(" .")
    return re.sub(r"\s+", " ", s)[:n].strip(" .")


def _dir_name(name, sets, skip_id=None):
    base = safe_name(name) or "Setlist"
    taken = {s["dir"].lower() for s in sets if s["id"] != skip_id}
    d, i = base, 2
    while d.lower() in taken:
        d, i = f"{base} ({i})", i + 1
    return d


def all_sets():
    with _lock:
        return _load()["sets"]


def _find(d, sid):
    for s in d["sets"]:
        if s["id"] == sid:
            return s
    raise KeyError("Setlist not found.")


def create(name):
    with _lock:
        d = _load()
        name = safe_name(name) or "New setlist"
        s = {"id": uuid.uuid4().hex[:8], "name": name, "dir": _dir_name(name, d["sets"]),
             "tracks": [], "created": time.time()}
        d["sets"].append(s)
        _save(d)
    schedule_sync()
    return s


def rename(sid, name):
    with _lock:
        d = _load()
        s = _find(d, sid)
        name = safe_name(name)
        if not name:
            raise ValueError("Give the setlist a name.")
        new_dir = _dir_name(name, d["sets"], skip_id=sid)
        old, new = STATE["dir"] / s["dir"], STATE["dir"] / new_dir
        if old.exists() and old != new:
            old.rename(new)
        s["name"], s["dir"] = name, new_dir
        _save(d)
    schedule_sync()
    return s


def delete(sid):
    """Removes the setlist and its folder. Only links/copies live there, never the library files."""
    with _lock:
        d = _load()
        s = _find(d, sid)
        d["sets"].remove(s)
        _save(d)
        folder = (STATE["dir"] / s["dir"]).resolve()
        if folder.parent == STATE["dir"].resolve() and folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)


def set_tracks(sid, tracks):
    with _lock:
        d = _load()
        s = _find(d, sid)
        seen, out = set(), []
        for t in tracks:
            t = str(t).strip("/")
            if t and t not in seen:
                seen.add(t)
                out.append(t)
        s["tracks"] = out
        _save(d)
    schedule_sync()
    return s


def add(sid, folders):
    with _lock:
        s = _find(_load(), sid)
        return set_tracks(sid, s["tracks"] + [f for f in folders if f not in s["tracks"]])


def remap(fn):
    """A library item moved or its crate was renamed: fn(old_rel) -> new_rel (or the same)."""
    with _lock:
        d = _load()
        changed = False
        for s in d["sets"]:
            new = [fn(t) for t in s["tracks"]]
            if new != s["tracks"]:
                s["tracks"], changed = new, True
        if changed:
            _save(d)
    schedule_sync()


def forget(rels):
    """Library items deleted: take them out of every setlist."""
    rels = set(rels)
    with _lock:
        d = _load()
        for s in d["sets"]:
            s["tracks"] = [t for t in s["tracks"] if t not in rels]
        _save(d)
    schedule_sync()


# ---------------------------------------------------------------- folder sync
def schedule_sync():
    _wake.set()


def _syncer():
    while True:
        _wake.wait()
        time.sleep(0.4)            # let a burst of edits settle
        _wake.clear()
        try:
            if sync():                      # a file was in use: try again in a few seconds
                time.sleep(5)
                _wake.set()
            STATE["last_error"] = None
        except Exception as e:  # noqa: BLE001
            STATE["last_error"] = str(e)[:300]
            traceback.print_exc()


def _same(dst, src):
    try:
        if os.path.samefile(dst, src):
            return True
        a, b = dst.stat(), src.stat()       # a copy (no hard link possible): same size and time
        return a.st_size == b.st_size and int(a.st_mtime) == int(b.st_mtime)
    except OSError:
        return False


def _place(src, dst):
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def sync():
    """Make every setlist folder match its list: right files, right numbers, current audio.
    Returns True if something couldn't be done yet (a file in use)."""
    retry = False
    with _lock:
        sets = _load()["sets"]
    root = STATE["dir"]
    root.mkdir(parents=True, exist_ok=True)
    for s in sets:
        folder = root / s["dir"]
        folder.mkdir(exist_ok=True)
        want, n = {}, 0
        for rel in s["tracks"]:
            info = STATE["lookup"](rel)
            if not info:
                continue                    # missing from the library: skip, keep its place
            media, artist, title = info
            n += 1
            label = safe_name(f"{artist} - {title}" if artist else title, 110) or media.stem
            want[f"{n:02d} - {label}{media.suffix.lower()}"] = media
        for f in folder.iterdir():          # out with anything no longer in the list
            if f.is_file() and f.suffix.lower() in AUDIO_EXT and f.name not in want:
                try:
                    f.unlink()
                except OSError:
                    retry = True            # in use (Seamless playing it?): try again later
        for name, src in want.items():
            dst = folder / name
            if dst.exists() and _same(dst, src):
                continue
            try:
                dst.unlink(missing_ok=True)
                _place(src, dst)
            except OSError:
                retry = True
    return retry
