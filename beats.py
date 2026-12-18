"""
YouTool beat map + steady-tempo fix.

  * Beat This! (CPJKU, small model, 8 MB) finds every beat and bar start.
  * The beats are numbered (skipping doubled beats, filling gaps in breakdowns) and a straight
    line is fitted through them: its slope is the BPM, and how far the beats wander from that line
    shows whether the tempo is steady (programmed) or drifts (live drummer, old edits).
  * fix_tempo() writes a copy where every beat sits exactly on an even grid at a whole-number BPM,
    using Rubber Band (the time-stretcher pro audio software uses) so the pitch does not change.

Optional: without beat_this / pylibrb installed the rest of YouTool works as before.
"""
import importlib.util
import json
import os
import subprocess
import threading
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
os.environ.setdefault("TORCH_HOME", str(Path(os.environ.get("YOUTOOL_DATA") or ROOT) / "models" / "torch"))   # checkpoint lands in ./models

HAS_BEATS = importlib.util.find_spec("beat_this") is not None
HAS_FIX = importlib.util.find_spec("pylibrb") is not None
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SR_BEATS = 22050
SR_OUT = 44100
BEATS_FILE = "beats.json"
STEADY_MS = 35          # beats stay within this of an even grid: steady
MIN_MAPPED = 0.75       # fewer beats than this on the grid: too unsure to judge
_model = {}
_lock = threading.Lock()


def _decode(path, sr, channels):
    cmd = ["ffmpeg", "-v", "error", "-i", str(path), "-ac", str(channels), "-ar", str(sr), "-f", "f32le", "-"]
    raw = subprocess.run(cmd, capture_output=True, creationflags=NOWIN, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32).reshape(-1, channels)


def detect(path):
    """Beat and downbeat times in seconds."""
    from beat_this.inference import Audio2Beats
    y = _decode(path, SR_BEATS, 1)[:, 0]
    with _lock:
        if "a2b" not in _model:
            _model["a2b"] = Audio2Beats(checkpoint_path="small0", device="cpu", dbn=False)
        beats, downs = _model["a2b"](y, SR_BEATS)
    return np.asarray(beats, float), np.asarray(downs, float)


def _runs(beats, tol=0.12, min_len=8):
    """Stretches of evenly spaced beats (no gaps, no doubled or skipped beats)."""
    ibi = np.diff(beats)
    med = np.median(ibi)
    runs, cur = [], [0]
    for i, d in enumerate(ibi):
        ref = np.median(ibi[max(0, i - 8):i + 9])
        if abs(d - ref) <= tol * ref and abs(d - med) < 0.3 * med:
            cur.append(i + 1)
        else:
            if len(cur) >= min_len:
                runs.append(np.array(cur))
            cur = [i + 1]
    if len(cur) >= min_len:
        runs.append(np.array(cur))
    return runs


def number_beats(beats):
    """Give each beat its position on the bar grid (0, 1, 2, ...).

    Beats are taken in solid stretches. Starting from the longest stretch, each neighbouring
    stretch is joined only if it lands a whole number of beats away; a stretch where the tracker
    followed the off-beats (half a beat out) is left out rather than trusted."""
    beats = np.asarray(beats, float)
    if len(beats) < 16:
        return np.array([]), np.array([], int)
    runs = _runs(beats)
    if not runs:
        return np.array([]), np.array([], int)
    period = [np.polyfit(np.arange(len(r)), beats[r], 1)[0] for r in runs]
    anchor = int(np.argmax([len(r) for r in runs]))
    start = {anchor: 0}

    def join(j, ref, forward):
        p = (period[ref] + period[j]) / 2
        gap = (beats[runs[j][0]] - beats[runs[ref][-1]]) if forward else (beats[runs[ref][0]] - beats[runs[j][-1]])
        nb = gap / p
        if round(nb) < 1 or abs(nb - round(nb)) > 0.25:
            return False
        start[j] = (start[ref] + len(runs[ref]) - 1 + round(nb)) if forward else (start[ref] - round(nb) - (len(runs[j]) - 1))
        return True

    ref = anchor
    for j in range(anchor + 1, len(runs)):
        if join(j, ref, True):
            ref = j
    ref = anchor
    for j in range(anchor - 1, -1, -1):
        if join(j, ref, False):
            ref = j
    keep = sorted(start)
    times = np.concatenate([beats[runs[j]] for j in keep])
    idx = np.concatenate([start[j] + np.arange(len(runs[j])) for j in keep])
    return times, idx - idx.min()


def _smooth(x, n=9):
    """Running median: ignores the tracker's own 20 ms jitter."""
    if len(x) < n:
        return x
    pad = np.pad(x, n // 2, mode="edge")
    return np.median(np.lib.stride_tricks.sliding_window_view(pad, n), axis=1)


def analyse_beats(beats, downs, duration):
    times, idx = number_beats(beats)
    if len(times) < 16:
        return None
    period, start = np.polyfit(idx, times, 1)
    bpm = 60 / period
    # Drift: inside each solid stretch of beats, how far they wander from an even grid at the
    # track's tempo. Measured per stretch, so a miscounted breakdown can't fake a drift.
    worst = []
    b = np.asarray(beats, float)
    for r in _runs(b):
        if len(r) < 16:
            continue
        k = np.arange(len(r))
        off = b[r] - period * k
        off = _smooth(off - np.median(off))
        worst.append(np.percentile(np.abs(off), 98))
    drift_ms = float(max(worst) * 1000) if worst else 0.0
    local = []
    for i in range(0, len(idx) - 32, 8):                       # tempo bar by bar (32-beat windows)
        if idx[i + 32] - idx[i] == 32:                         # only where no beats are missing
            local.append(60 / np.polyfit(idx[i:i + 33], times[i:i + 33], 1)[0])
    lo, hi = (np.percentile(local, [5, 95]) if local else (bpm, bpm))
    bpm = float(bpm)
    bpm_r = round(bpm) if abs(bpm - round(bpm)) < 0.05 else round(bpm, 2)
    return {
        "bpm": bpm_r,
        "steady": drift_ms <= STEADY_MS,
        "tempo": "steady" if drift_ms <= STEADY_MS else ("unsure" if len(times) / len(beats) < MIN_MAPPED else "drifts"),
        "drift_ms": round(drift_ms),
        "tempo_range": [round(float(lo), 1), round(float(hi), 1)],
        "first_beat": round(float(times[0]), 3),
        "first_downbeat": round(float(downs[0]), 3) if len(downs) else None,
        "beats": len(beats),
        "mapped": round(len(times) / len(beats), 2),           # share of beats on the trusted grid
        "bars": len(downs),
    }


def beat_map(path, duration, folder=None):
    """Detect beats, save them next to the track (beats.json) and return the summary."""
    beats, downs = detect(path)
    info = analyse_beats(beats, downs, duration)
    if folder is not None and info:
        (folder / BEATS_FILE).write_text(json.dumps({
            "beats": [round(float(b), 3) for b in beats],
            "downbeats": [round(float(d), 3) for d in downs]}), encoding="utf-8")
    return info


def _smoothed(times, idx, half=8):
    """Beat times with the tracker's 20 ms steps ironed out: each beat is placed on a line fitted
    through its numbered neighbours (about two bars either side)."""
    out = np.empty_like(times)
    for i in range(len(times)):
        m = np.abs(idx - idx[i]) <= half
        if m.sum() >= 4:
            k, c = np.polyfit(idx[m], times[m], 1)
            out[i] = k * idx[i] + c
        else:
            out[i] = times[i]
    return out


def _stretch(x, ratio, out_len):
    """Offline Rubber Band stretch of x (channels, samples) to exactly out_len samples."""
    import pylibrb
    O = pylibrb.Option
    rb = pylibrb.RubberBandStretcher(SR_OUT, 2, O.PROCESS_OFFLINE | O.ENGINE_FINER | O.CHANNELS_TOGETHER,
                                     initial_time_ratio=float(ratio))
    n = x.shape[1]
    block = min(n, 1 << 18)
    rb.set_expected_input_duration(n)
    rb.set_max_process_size(block)
    for i in range(0, n, block):
        rb.study(x[:, i:i + block], final=i + block >= n)
    out = []
    for i in range(0, n, block):
        rb.process(np.ascontiguousarray(x[:, i:i + block]), final=i + block >= n)
        while rb.available() > 0:
            out.append(rb.retrieve(rb.available()))
    while True:
        av = rb.available()
        if av <= 0:
            break
        out.append(rb.retrieve(av))
    y = np.concatenate(out, axis=1) if out else np.zeros((2, 0), np.float32)
    if y.shape[1] < out_len:
        y = np.pad(y, ((0, 0), (0, out_len - y.shape[1])))
    return y[:, :out_len]


def fix_tempo(src, dst, beats, target_bpm=None, bitrate=320):
    """Write dst with every bar moved onto an even grid (pitch unchanged). Returns the new BPM.

    Each bar (4 beats) is stretched on its own with Rubber Band's offline engine, so it comes out
    at exactly the right length, then the bars are joined with a 6 ms crossfade placed just before
    the beat, where it can't smear the kick."""
    times, idx = number_beats(np.asarray(beats, float))
    period, _ = np.polyfit(idx, times, 1)
    target_bpm = target_bpm or round(60 / period)
    tp = 60 / target_bpm
    audio = np.ascontiguousarray(_decode(src, SR_OUT, 2).T)    # (channels, samples)
    n = audio.shape[1]
    sm = _smoothed(times, idx)
    target = sm[0] + (idx - idx[0]) * tp                        # where each beat should be
    lead = 0.03                                                 # cut 30 ms before the beat
    keep = (idx - idx[0]) % 4 == 0                              # one anchor per bar
    src_pts = [0] + list(np.round((sm[keep] - lead) * SR_OUT).astype(int))
    tgt_pts = [0] + list(np.round((target[keep] - lead) * SR_OUT).astype(int))
    tail = n - src_pts[-1]
    src_pts.append(n)
    tgt_pts.append(tgt_pts[-1] + int(round(tail * tp / period)))
    pts = [(0, 0)]
    for sp, tq in zip(src_pts[1:], tgt_pts[1:]):
        if sp > pts[-1][0] + 256 and tq > pts[-1][1] + 256:
            pts.append((sp, tq))
    pts[-1] = (n, pts[-1][1])
    total = pts[-1][1]
    y = np.zeros((2, total + 4096), np.float32)
    xf = int(0.006 * SR_OUT)                                    # crossfade length
    margin = int(0.25 * SR_OUT)                                 # context either side of each bar
    for (s0, t0), (s1, t1) in zip(pts[:-1], pts[1:]):
        ratio = (t1 - t0) / (s1 - s0)
        a, b = max(0, s0 - margin), min(n, s1 + margin)
        seg = _stretch(np.ascontiguousarray(audio[:, a:b]), ratio, int(round((b - a) * ratio)))
        off = int(round((s0 - a) * ratio))                      # where this bar starts inside seg
        lo = max(0, off - xf)
        hi = min(seg.shape[1], off + (t1 - t0) + xf)
        piece = seg[:, lo:hi].copy()
        start = t0 - (off - lo)
        if start < 0:
            piece, start = piece[:, -start:], 0
        fade = min(xf, piece.shape[1] // 2)
        if fade and t0 > 0:
            piece[:, :2 * fade] *= np.linspace(0, 1, 2 * fade, dtype=np.float32)
        if fade and t1 < total:
            piece[:, -2 * fade:] *= np.linspace(1, 0, 2 * fade, dtype=np.float32)
        y[:, start:start + piece.shape[1]] += piece[:, :y.shape[1] - start]
    y = y[:, :total].T
    peak = float(np.abs(y).max()) if len(y) else 0
    if peak > 1:                                                # stretching can overshoot slightly
        y = y / peak
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "f32le", "-ar", str(SR_OUT), "-ac", "2", "-i", "-",
           "-c:a", "libmp3lame", "-b:a", f"{bitrate}k", str(dst)]
    subprocess.run(cmd, input=np.ascontiguousarray(y, dtype=np.float32).tobytes(),
                   capture_output=True, creationflags=NOWIN, check=True)
    return target_bpm


def grid_error_ms(beats, target_bpm):
    """After a fix: how far (95th percentile) the beats sit from one even grid, ignoring a constant offset."""
    b = np.asarray(beats, float)
    tp = 60 / target_bpm
    phase = (b - b[0]) / tp
    err = (phase - np.round(phase)) * tp
    err = err - np.median(err)
    return round(float(np.percentile(np.abs(err), 95) * 1000))
