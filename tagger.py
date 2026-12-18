"""
YouTool auto-tagger: BPM + musical key (librosa, runs offline) and
artist / title / album / year / genre from MusicBrainz (free, no key needed).
"""
import json
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import numpy as np

import importlib.util

# librosa is slow to import, so load it the first time a track is analysed.
# Without it, tagging still does the MusicBrainz part.
HAS_LIBROSA = importlib.util.find_spec("librosa") is not None
librosa = None


def _librosa():
    global librosa
    if librosa is None and HAS_LIBROSA:
        import librosa as _l
        librosa = _l
    return librosa

NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PITCHES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
CAMELOT_MINOR = ["5A", "12A", "7A", "2A", "9A", "4A", "11A", "6A", "1A", "8A", "3A", "10A"]
CAMELOT_MAJOR = ["8B", "3B", "10B", "5B", "12B", "7B", "2B", "9B", "4B", "11B", "6B", "1B"]
# Krumhansl-Kessler key profiles
MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


# ------------------------------------------------------------ audio analysis
def load_clip(path, duration, seconds=60, sr=22050):
    """Decode ~60 s from the middle of the track with ffmpeg (fast, any format)."""
    start = max(0.0, (duration or 0) / 2 - seconds / 2)
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.1f}", "-t", str(seconds), "-i", str(path),
           "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    raw = subprocess.run(cmd, capture_output=True, creationflags=NOWIN, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32), sr


def detect_bpm(y, sr, hop=128):
    """Comb filter over the onset autocorrelation, searched in 0.1 BPM steps.
    Returns (best bpm, other likely tempos) so genre can settle half/double-speed mix-ups."""
    o = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop, aggregate=np.median)
    o = o - o.mean()
    ac = np.correlate(o, o, mode="full")[len(o) - 1:]
    if not len(ac) or ac[0] <= 0:
        return None, []
    ac /= ac[0]
    fps, idx = sr / hop, np.arange(len(ac))
    bpms = np.arange(70, 190, 0.1)
    score = sum(np.interp(k * 60 * fps / bpms, idx, ac) / k ** 0.5 for k in (1, 2, 3, 4, 6, 8))
    top = []
    for i in np.argsort(-score):
        if all(abs(bpms[i] - b) > 4 for b in top):
            top.append(float(bpms[i]))
        if len(top) == 3:
            break
    fold = lambda b: b * 2 if b < 78 else b  # noqa: E731  (slow rock is usually felt at double time)
    return round(fold(top[0])), [round(fold(b)) for b in top[1:]]


FAST_GENRES = re.compile(r"drum.?(and|n|&).?bass|\bdnb\b|\bd&b\b|jungle|neurofunk|liquid funk|breakcore", re.I)


def fix_bpm_for_genre(bpm, candidates, genre_text):
    """Drum & bass is ~160-180 BPM but often detected at half (87) or two-thirds (116) speed."""
    if not bpm or not FAST_GENRES.search(genre_text or "") or bpm >= 150:
        return bpm
    for b in [bpm * 2, bpm * 1.5] + candidates:
        if 155 <= b <= 185:
            return round(b)
    return bpm


def detect_key(y, sr):
    chroma = librosa.feature.chroma_cqt(y=y, sr=sr).mean(axis=1)
    best = (-2.0, None, None)
    for i in range(12):
        for mode, prof in (("major", MAJOR), ("minor", MINOR)):
            r = np.corrcoef(chroma, np.roll(prof, i))[0, 1]
            if r > best[0]:
                best = (r, i, mode)
    r, i, mode = best
    if i is None:
        return None
    return {
        "key": PITCHES[i] + ("m" if mode == "minor" else ""),        # ID3 TKEY style: Am, F#, Eb
        "name": f"{PITCHES[i]} {mode}",
        "camelot": (CAMELOT_MINOR if mode == "minor" else CAMELOT_MAJOR)[i],
        "confidence": round(float(r), 2),
    }


def analyse(path, duration):
    if _librosa() is None:
        return {}
    y, sr = load_clip(path, duration, seconds=90)
    if len(y) < sr * 5:
        return {}
    bpm, cands = detect_bpm(y, sr)
    out = {"bpm": bpm, "bpm_candidates": cands}
    k = detect_key(y, sr)
    if k:
        out.update(k)
    return out


# ------------------------------------------------------------ MusicBrainz
MB = "https://musicbrainz.org/ws/2/"
UA = "YouTool/1.0 (offline classroom media tool)"
_mb_lock = threading.Lock()
_mb_last = [0.0]
JUNK = re.compile(r"official|video|audio|lyric|visuali[sz]er|\bhd\b|\b4k\b|remaster|\bmv\b|"
                  r"music video|explicit|full song|clip|out now|free download|\bhq\b", re.I)


def mb_get(path, **params):
    """GET from MusicBrainz, keeping to their limit of one request per second."""
    params["fmt"] = "json"
    url = MB + path + "?" + urllib.parse.urlencode(params)
    for attempt in range(5):
        with _mb_lock:
            wait = 1.5 - (time.time() - _mb_last[0])
            if wait > 0:
                time.sleep(wait)
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    return json.loads(r.read().decode())
            except urllib.error.HTTPError as e:
                if e.code not in (429, 502, 503) or attempt == 4:
                    raise
            finally:
                _mb_last[0] = time.time()
        time.sleep(2 * (attempt + 1))   # MusicBrainz is busy: back off and retry


def guess_artist_title(yt_title, channel):
    """'Kings Of Leon - Sex on Fire (Official Video)' -> ('Kings Of Leon', 'Sex on Fire')."""
    t = yt_title or ""
    t = re.sub(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]", lambda m: "" if JUNK.search(m.group(1)) else m.group(0), t)
    t = re.sub(r"\s+", " ", t).strip(" -|")
    parts = re.split(r"\s+[-–—|]\s+", t, maxsplit=1)
    if len(parts) == 2:
        artist, title = parts
    else:
        artist = re.sub(r"(?i)\s*(-\s*topic|vevo|official)$", "", channel or "").strip()
        title = t
    return artist.strip(), title.strip()


def _q(s):
    return re.sub(r'[\\"+\-!(){}\[\]^~*?:/]|&&|\|\|', " ", s).strip()


def main_artist(a):
    return re.split(r"(?i)\s+(?:ft\.?|feat\.?|featuring|x|&|vs\.?|and)\s+|,", a)[0].strip()


def bare_title(t):
    return re.sub(r"(?i)\s*[\(\[]?\s*(?:ft\.?|feat\.?|featuring)\s+[^\)\]]*[\)\]]?", "", t).strip()


def year_of(d):
    return (d or "")[:4] or None


COMPILATION = re.compile(r"promo|now that|hits|various|best of|the best|anthems|club beats|volume|\bvol\b|"
                         r"series|\blive at\b| at edc|mixed by|essential|ministry of sound|clubland|top \d+", re.I)


def rel_rank(r):
    """Lower is better: the artist's own album, then EP, then single; compilations and DJ mixes last."""
    rg = r.get("release-group") or {}
    not_original = {"Compilation", "DJ-mix", "Live", "Mixtape/Street", "Demo"}   # remix albums are fine
    secondary = bool(not_original & set(rg.get("secondary-types") or [])) or bool(COMPILATION.search(r.get("title", "")))
    kind = {"Album": 0, "EP": 1, "Single": 2}.get(rg.get("primary-type") or "", 3)
    official = r.get("status", "Official") == "Official"
    return (secondary, not official, kind, r.get("date") or "9999")


def best_release(releases):
    rels = sorted(releases or [], key=rel_rank)
    return (rel_rank(rels[0]), rels[0]) if rels else ((True, True, 9, "9999"), {})


def musicbrainz(yt_title, channel, duration):
    """Best MusicBrainz match for a YouTube upload, or None."""
    if duration and duration > 20 * 60:     # DJ sets / live streams aren't single recordings
        return None
    artist, title = guess_artist_title(yt_title, channel)
    if not title:
        return None
    query = f'recording:"{_q(bare_title(title))}"'
    if artist:
        query += f' AND artist:"{_q(main_artist(artist))}"'
    live = re.search(r"(?i)\blive\b|session|concert|festival", yt_title or "")
    res = mb_get("recording", query=query if live else query + " AND NOT secondarytype:live",
                 limit=40).get("recordings", [])
    if not res and not live:
        res = mb_get("recording", query=query, limit=40).get("recordings", [])

    def length_ok(rec, tol):
        L = (rec.get("length") or 0) / 1000
        return duration and L and abs(L - duration) / duration <= tol

    good = [r for r in res if r.get("score", 0) >= 80]
    pick = [r for r in good if length_ok(r, 0.06)] or [r for r in good if r.get("score") == 100 and length_ok(r, 0.25)]
    if not pick:
        return None
    # prefer a recording that is on the artist's own album / single, then the earliest one
    pick.sort(key=lambda r: (best_release(r.get("releases"))[0][:3], r.get("first-release-date") or "9999",
                             -r.get("score", 0)))
    rec = mb_get(f"recording/{pick[0]['id']}", inc="releases+release-groups+genres+tags+artist-credits")
    rank, rel = best_release(rec.get("releases"))
    if rank[0]:     # only on compilations / DJ mixes: better no album than the wrong one
        rel = {"date": rel.get("date")}

    genres = [g["name"] for g in sorted(rec.get("genres", []), key=lambda g: -g.get("count", 0))]
    credits = rec.get("artist-credit") or []
    if not genres and credits:      # fall back to the artist's genres
        a = mb_get(f"artist/{credits[0]['artist']['id']}", inc="genres")
        genres = [g["name"] for g in sorted(a.get("genres", []), key=lambda g: -g.get("count", 0))]
    return {
        "recording_id": rec["id"],
        "title": rec.get("title"),
        "artist": "".join(c.get("name", "") + c.get("joinphrase", "") for c in credits) or None,
        "album": rel.get("title"),
        "year": year_of(rec.get("first-release-date") or rel.get("date")),
        "genres": [g.title() for g in genres[:5]],
        "release_id": rel.get("id"),
        "release_group_id": (rel.get("release-group") or {}).get("id"),
        "url": f"https://musicbrainz.org/recording/{rec['id']}",
    }
