"""
YouTool enrichment for DJ use (Seamless DJ reads artist, title, genre and cover art from the file):

  * clean artist / title, keeping the mix name ("Extended Mix") DJs need
  * official cover art from Cover Art Archive, iTunes or Deezer (free, no keys)
  * a cleaned-up YouTube thumbnail when no cover is found: letterbox bars trimmed, the real
    cover found inside "cover on a blurred background" thumbnails, small ones upscaled (Swin2SR)
  * a style guess from the audio (MAEST, a Hugging Face model trained on Discogs styles),
    used when no other genre is known

Models download once into ./models. Everything here is optional: without Pillow there is no
thumbnail cleanup, without torch + transformers no upscaling or style guess.
"""
import difflib
import importlib.util
import io
import json
import os
import re
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np

import tagger

ROOT = Path(__file__).resolve().parent
MODELS = Path(os.environ.get("YOUTOOL_DATA") or ROOT) / "models"
os.environ.setdefault("HF_HOME", str(MODELS))          # keep downloaded models inside YouTool
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")   # Windows: copies instead of links, fine

HAS_PIL = importlib.util.find_spec("PIL") is not None
HAS_AI = all(importlib.util.find_spec(m) is not None for m in ("torch", "transformers"))
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
UA = "YouTool/1.0 (local music library tool)"

COVER = "cover.jpg"            # best artwork, full size (embedded into the MP3 at 800 px)
THUMB = "poster_square.jpg"    # the YouTube thumbnail, cleaned up and squared
UPSCALE_MODEL = "caidas/swin2SR-classical-sr-x2-64"
STYLE_MODEL = "mtg-upf/discogs-maest-30s-pw-129e"   # Discogs styles, about 350 MB


# ------------------------------------------------------------ artist / title
MIX = re.compile(r"[\(\[]([^\)\]]*\b(?:mix|remix|edit|dub|version|rework|re-?cut|bootleg|vip|flip|"
                 r"instrumental|acapella|a cappella|re-?vocal)\b[^\)\]]*)[\)\]]", re.I)
BARE_MIX = re.compile(r"\b((?:extended|original|club|radio|vocal|dub|12\"?|12 inch|full)\s+"
                      r"(?:mix|version|edit|vocal mix))\s*$", re.I)


def mix_name(text):
    """'Levels (Extended Mix)' -> 'Extended Mix'."""
    m = MIX.search(text or "") or BARE_MIX.search(text or "")
    return m.group(1).strip() if m else None


CATALOGUE = r"[A-Z]{2,6}\d{2,5}"                       # label catalogue numbers: PRY009, CRM082
PIPE_JUNK = re.compile(r"full set|full mix|live|official|video|audio|visuali|lyric|out now|premiere", re.I)


def tidy_youtube_title(t):
    """Undo common YouTube title habits before splitting into artist and title."""
    t = re.sub(r"[\u200e\u200f\u200b]", "", t or "")
    t = re.sub(r"\s*[\(\[]\s*" + CATALOGUE + r"\s*[\)\]]", "", t)               # '[PRY009]'
    t = re.sub(r"^\s*" + CATALOGUE + r"\s+[-–—|]\s+", "", t)                    # 'CRM082 - '
    t = re.sub(r"(?i)\s*[\(\[]\s*full length\s*[\)\]]", "", t)
    t = re.sub(r"\s+(?:19|20)\d\d\s*$", "", t)                                  # '... Mix) 1997'
    t = re.sub(r"(\w)[-–—]\s+", r"\1 - ", t)                                    # 'Monica- Sideline Ho'
    t = t.replace(" • ", " - ")
    if " | " in t and not re.search(r"\s[-–—]\s", t):
        left, right = t.split(" | ", 1)
        t = left if PIPE_JUNK.search(right) else f"{left} - {right}"           # '| Full Set' vs 'Artist | Title'
    return t.strip()


def artist_title(meta, mb):
    """Clean artist + title for the tags, keeping the mix name that MusicBrainz leaves out."""
    yt = meta.get("title") or ""
    if mb and mb.get("title"):
        artist, title = mb.get("artist") or "", mb["title"]
    else:
        artist, title = tagger.guess_artist_title(tidy_youtube_title(yt), meta.get("channel"))
        if artist and title.lower().startswith(artist.lower() + " "):   # 'Sub Focus Live from ...'
            title = title[len(artist):].strip()
    mix = mix_name(yt)
    if mix and mix.lower() not in title.lower():
        title = f"{title} ({mix})"
    title = re.sub(r"\s*[\(\[]\s*(?:19|20)\d\d\s*[\)\]]", "", title)           # '(1998)' is not part of a title
    title = re.sub(r"\s+", " ", title).strip()
    if len(title) > 2 and title[0] in "'\"‘“" and title[-1] in "'\"’”":         # "'Dancing (Again!)'"
        title = title[1:-1].strip()
    return {"artist": artist.strip() or None, "title": title or None}


def _norm(s):
    s = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", (s or "").lower())       # drop (Extended Mix) etc.
    s = re.sub(r"\s+-\s+.*$", "", s)                                    # 'Levels - Radio Edit'
    s = re.sub(r"\b(feat|ft|featuring)\b.*$", "", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _like(a, b):
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 0.9
    return difflib.SequenceMatcher(None, a, b).ratio()


def _matches(artist, title, c_artist, c_title):
    return _like(tagger.main_artist(artist or ""), c_artist) >= 0.6 and _like(title, c_title) >= 0.7


# ------------------------------------------------------------ cover art lookup
def _ssl_context():
    """Check certificates against Windows' own store: Python's bundled list misses some CDNs
    (Deezer's image server, for one). Still fully verified, just a fuller list of authorities."""
    try:
        import ssl

        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        return None


SSL = _ssl_context()


def _get(url, timeout=20, accept="application/json"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout, context=SSL) as r:
        return r.read()


def _itunes(artist, title):
    q = urllib.parse.urlencode({"term": f"{tagger.main_artist(artist)} {_norm(title)}",
                                "media": "music", "entity": "song", "limit": 15})
    res = json.loads(_get("https://itunes.apple.com/search?" + q)).get("results", [])
    res = [r for r in res if _matches(artist, title, r.get("artistName"), r.get("trackName"))]
    res.sort(key=lambda r: "various" in (r.get("collectionArtistName") or "").lower())   # own releases first
    return [{"src": "iTunes", "label": r.get("collectionName"),
             "url": r["artworkUrl100"].replace("100x100bb", "1200x1200bb")}
            for r in res[:2] if r.get("artworkUrl100")]


def _deezer(artist, title):
    q = urllib.parse.urlencode({"q": f'artist:"{tagger.main_artist(artist)}" track:"{_norm(title)}"', "limit": 15})
    res = json.loads(_get("https://api.deezer.com/search?" + q)).get("data", [])
    res = [r for r in res if _matches(artist, title, (r.get("artist") or {}).get("name"), r.get("title"))]
    return [{"src": "Deezer", "label": (r.get("album") or {}).get("title"),
             "url": r["album"]["cover_xl"]} for r in res[:2] if (r.get("album") or {}).get("cover_xl")]


def find_covers(artist, title, mb):
    """Candidate covers, best first. Each lookup that fails is just skipped.
    iTunes and Deezer come first: official label artwork, and fast. Cover Art Archive serves its
    images from archive.org, which is often very slow, so it is the fallback."""
    out = []
    if artist and title:
        for look in (_itunes, _deezer):
            try:
                out += look(artist, title)
            except Exception as e:  # noqa: BLE001
                print(f"cover lookup ({look.__name__[1:]}) failed: {e}")
    if mb and mb.get("release_group_id"):
        out.append({"src": "Cover Art Archive", "label": mb.get("album"),
                    "url": f"https://coverartarchive.org/release-group/{mb['release_group_id']}/front-1200"})
    seen, uniq = set(), []
    for c in out:
        if c["url"] not in seen:
            seen.add(c["url"])
            uniq.append(c)
    return uniq


def save_cover(url, dest, min_side=400):
    """Download a cover to dest as JPEG. False if it is missing or too small."""
    try:
        data = _get(url, accept="image/*")
    except (urllib.error.URLError, TimeoutError, OSError):
        return False
    if HAS_PIL:
        from PIL import Image
        try:
            im = Image.open(io.BytesIO(data)).convert("RGB")
        except Exception:  # noqa: BLE001
            return False
        if min(im.size) < min_side:
            return False
        im.save(dest, "JPEG", quality=92)
    else:
        dest.write_bytes(data)
    return True


# ------------------------------------------------------------ thumbnail cleanup
def _trim_bars(a):
    """Bounds (top, bottom, left, right) without flat letterbox / pillarbox bars."""
    g = a.mean(2)
    h, w = g.shape

    def span(profile_std, profile_mean, n):
        flat = (profile_std < 6) & (np.abs(profile_mean - profile_mean[0]) < 10)
        lo = 0
        while lo < n // 3 and flat[lo]:
            lo += 1
        flat_end = (profile_std < 6) & (np.abs(profile_mean - profile_mean[-1]) < 10)
        hi = n
        while hi > n - n // 3 and flat_end[hi - 1]:
            hi -= 1
        return lo, hi

    t, b = span(g.std(1), g.mean(1), h)
    l, r = span(g[t:b].std(0), g[t:b].mean(0), w)
    return t, b, l, r


def _sharp_span(profile, min_frac=0.35):
    """The sharp middle of a sharpness profile: where a cover sits on a blurred copy of itself."""
    n = len(profile)
    k = max(3, n // 60)
    p = np.convolve(profile, np.ones(k) / k, mode="same")
    ref = np.median(p[int(n * 0.4):int(n * 0.6)])
    if ref <= 0:
        return 0, n
    sharp = p >= ref * min_frac
    lo, hi = n // 2, n // 2
    while lo > 0 and sharp[lo - 1]:
        lo -= 1
    while hi < n and sharp[hi]:
        hi += 1
    return lo, hi


def find_square(im):
    """Crop box for the cover inside a YouTube thumbnail, falling back to a centre square."""
    a = np.asarray(im.convert("RGB")).astype(np.float32)
    t, b, l, r = _trim_bars(a)
    a = a[t:b, l:r]
    h, w = a.shape[:2]
    if h < 32 or w < 32:
        return None
    g = a.mean(2)
    edges = np.zeros_like(g)
    edges[:, 1:] += np.abs(np.diff(g, axis=1))
    edges[1:, :] += np.abs(np.diff(g, axis=0))
    if w > h * 1.15:                       # wide: look for a sharp square in the middle
        cl, cr = _sharp_span(edges.mean(0))
        if abs((cr - cl) - h) / h < 0.2 or (0.45 * h < cr - cl < 0.95 * w):
            rl, rr = _sharp_span(edges[:, cl:cr].mean(1))
            side = min(cr - cl, rr - rl if rr - rl > 0.5 * h else h)
            cx, cy = (cl + cr) // 2, ((rl + rr) // 2 if rr - rl > 0.5 * h else h // 2)
        else:
            side, cx, cy = h, w // 2, h // 2
    else:
        side, cx, cy = min(h, w), w // 2, h // 2
    side = min(side, h, w)
    x0 = int(min(max(cx - side // 2, 0), w - side))
    y0 = int(min(max(cy - side // 2, 0), h - side))
    return (l + x0, t + y0, l + x0 + side, t + y0 + side)


_upscaler = {}
_ai_lock = threading.Lock()


def upscale(im):
    """2x super-resolution with Swin2SR (runs on CPU, a few seconds for a thumbnail)."""
    import torch
    from transformers import AutoImageProcessor, Swin2SRForImageSuperResolution
    with _ai_lock:
        if not _upscaler:
            _upscaler["proc"] = AutoImageProcessor.from_pretrained(UPSCALE_MODEL)
            _upscaler["model"] = Swin2SRForImageSuperResolution.from_pretrained(UPSCALE_MODEL).eval()
        proc, model = _upscaler["proc"], _upscaler["model"]
        with torch.no_grad():
            out = model(**proc(im, return_tensors="pt")).reconstruction
    arr = out.squeeze(0).clamp(0, 1).permute(1, 2, 0).numpy()
    arr = (arr * 255).round().astype(np.uint8)[: im.height * 2, : im.width * 2]
    from PIL import Image
    return Image.fromarray(arr)


def clean_thumbnail(src, dest, target=640, sharpen=True):
    """poster.jpg -> square cover-like image. Returns a short description, or None.
    sharpen=False skips the slow AI upscale (used when an official cover was found)."""
    if not HAS_PIL or not src.exists():
        return None
    from PIL import Image
    im = Image.open(src).convert("RGB")
    box = find_square(im)
    if not box:
        return None
    sq = im.crop(box)
    note = f"thumbnail {sq.width}px"
    if sharpen and 200 <= sq.width < target and HAS_AI:      # tinier ones can't be rescued: leave as they are
        try:
            sq = upscale(sq)
            note += f", upscaled to {sq.width}px"
        except Exception as e:  # noqa: BLE001
            print("upscale failed:", e)
    sq.save(dest, "JPEG", quality=92)
    return note


# ------------------------------------------------------------ style guess (MAEST)
# MAEST (Music Technology Group, UPF) is trained on the 400 Discogs styles, so it knows
# House vs UK Garage vs Drum n Bass. Its repo ships a small feature extractor as "remote code";
# the same steps are copied below so no downloaded code is ever run.
_maest = {}
SR16 = 16000
RENAME = {"Drum n Bass": "Drum & Bass", "Hip Hop": "Hip Hop", "RnB/Swing": "R&B"}


def _clip(path, start, seconds, sr):
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{max(0.0, start):.1f}", "-t", str(seconds), "-i", str(path),
           "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    raw = subprocess.run(cmd, capture_output=True, creationflags=NOWIN, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def _maest_input(y, max_frames=1876, mean=2.06755686098554, std=1.268292820667291):
    """Log-compressed 96-band mel spectrogram, as MAEST's own feature extractor makes it."""
    from transformers.audio_utils import mel_filter_bank, spectrogram, window_function
    if "fb" not in _maest:
        _maest["win"] = window_function(512, "hann")
        _maest["fb"] = mel_filter_bank(num_frequency_bins=257, num_mel_filters=96, min_frequency=0,
                                       max_frequency=SR16 / 2, sampling_rate=SR16, norm="slaney", mel_scale="slaney")
    mel = spectrogram(y, window=_maest["win"], frame_length=512, hop_length=256, power=2,
                      mel_filters=_maest["fb"], min_value=1e-30, mel_floor=1e-30, pad_mode="constant").T
    mel = np.log10(1 + mel * 10000)
    out = np.zeros((max_frames, 96), dtype=np.float32)
    n = min(max_frames, len(mel))
    out[:n] = mel[:n]
    return (out - mean) / (std * 2)


def style_name(label):
    """'Electronic---Drum n Bass' -> 'Drum & Bass'."""
    name = label.split("---")[-1]
    return RENAME.get(name, name)


def guess_style(path, duration):
    """Top styles from the audio, e.g. [{'style': 'Deep House', 'score': 0.41}, ...]."""
    if not HAS_AI:
        return None
    import torch
    from transformers import ASTForAudioClassification
    with _ai_lock:
        if "model" not in _maest:
            _maest["model"] = ASTForAudioClassification.from_pretrained(STYLE_MODEL).eval()
        model = _maest["model"]
        d = duration or 180
        clips = [_clip(path, d * f - 15, 30, SR16) for f in (0.35, 0.65)]
        clips = [c / max(1.0, float(np.abs(c).max())) for c in clips if len(c) > SR16 * 10]
        if not clips:
            return None
        x = torch.tensor(np.stack([_maest_input(c) for c in clips]))
        with torch.no_grad():
            p = model(input_values=x).logits.sigmoid().mean(0)
    top = torch.topk(p, 3)
    return [{"style": style_name(model.config.id2label[int(i)]), "score": round(float(v), 2)}
            for v, i in zip(top.values, top.indices)]


# ------------------------------------------------------------ all together
def enrich(folder, meta, mb):
    """Everything above for one track. Returns the dict stored as meta['auto'] extras."""
    out = {"clean": artist_title(meta, mb)}
    media = folder / meta.get("media", "")
    try:
        style = guess_style(media, meta.get("duration"))
        if style:
            out["style"] = style
    except Exception as e:  # noqa: BLE001
        out["style_error"] = str(e)[:200]
    covers = []
    if (meta.get("duration") or 0) <= 20 * 60:          # DJ sets have no official cover
        covers = find_covers(out["clean"]["artist"], out["clean"]["title"], mb)
    out["covers"] = covers

    def thumb(sharpen):      # the AI upscale is slow on CPU: only worth it when the thumbnail is the cover
        try:
            note = clean_thumbnail(folder / "poster.jpg", folder / THUMB, sharpen=sharpen)
            if note:
                out["thumb"] = note
        except Exception as e:  # noqa: BLE001
            out["thumb_error"] = str(e)[:200]

    if meta.get("cover_pick"):
        thumb((meta.get("auto") or {}).get("cover") == "thumbnail")    # you chose one yourself: keep it
        old = meta.get("auto") or {}
        out.update({k: old[k] for k in ("cover", "cover_i") if k in old})
        return out
    for i, c in enumerate(covers):
        if save_cover(c["url"], folder / COVER):
            out["cover"], out["cover_i"] = c["src"], i
            thumb(False)
            break
    else:
        thumb(True)       # nothing found this time: keep a cover from an earlier lookup, else the thumbnail
        earlier = (meta.get("auto") or {}).get("cover")
        out["cover"] = earlier if (folder / COVER).exists() and earlier not in (None, "thumbnail") else (
            "thumbnail" if (folder / THUMB).exists() else None)
        if out["cover"] in ("thumbnail", None):
            (folder / COVER).unlink(missing_ok=True)
    return out
