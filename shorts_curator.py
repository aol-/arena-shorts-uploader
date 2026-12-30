#!/usr/bin/env python3
"""
Arena Shorts Autonomous 2-Week Curator, 3-Clip Proposition Catalog & Even-Interval Auto-Compiler.

Workflow:
  1. Continuously scans exported Quake Live clips (strictly skipping while the game is running
     to protect 250 FPS frame times), analyzing each clip once and caching results.
  2. Separates standout frag/medal clips from manual-review clips (0-frag/no-medal clips,
     <3.2s stubs, or user-note prefixed clips stay untouched in exported/ for manual review).
  3. Organizes standout clips into themed 3-clip Short propositions and writes a live human-
     readable catalog at ~/Videos/Shorts/PROPOSED_COMPILATIONS.md.
  4. Once the 2-week (14-day) collection window elapses (or --compile-now is passed), renders
     all complete 3-clip Shorts using the v1.6.4 scaled-back 8:7 wide-viewport + frag-only 1.28x
     smooth pulse zoom pipeline with rotated pure-instrumental BGM tracks, verifies decode
     integrity, stages used raw clips into exported/queued/, schedules auto-uploads at an
     exact even interval across the next 14-day window, and rolls into the next 2-week cycle.

License: GPL-3.0-or-later
"""

import os
import sys

# Limit ONNX / OpenMP / MKL thread explosion to keep desktop and GPU responsive
os.environ["OMP_NUM_THREADS"] = "2"
os.environ["OPENBLAS_NUM_THREADS"] = "2"
os.environ["MKL_NUM_THREADS"] = "2"
os.environ["VECLIB_MAXIMUM_THREADS"] = "2"
os.environ["NUMEXPR_NUM_THREADS"] = "2"

# Allow running under system python when optional ML/CV packages live in dictate-env
for _site_cand in (
    os.path.expanduser("~/.local/share/dictate-env/lib/python3.14/site-packages"),
    os.path.expanduser("~/.local/share/dictate-env/lib/python3.13/site-packages"),
    os.path.expanduser("~/.local/share/dictate-env/lib/python3.12/site-packages"),
):
    if os.path.isdir(_site_cand) and _site_cand not in sys.path:
        sys.path.append(_site_cand)

try:
    import onnxruntime as _ort
    _orig_ort_init = _ort.SessionOptions.__init__

    def _patched_ort_init(self, *args, **kwargs):
        _orig_ort_init(self, *args, **kwargs)
        self.intra_op_num_threads = 2
        self.inter_op_num_threads = 2

    _ort.SessionOptions.__init__ = _patched_ort_init
except Exception:
    pass

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import fcntl
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import zipfile

VERSION = "1.8.0"
CONFIG_DIR = Path(os.environ.get("ARENA_SHORTS_CONFIG_DIR", str(Path.home() / ".config/youtube-upload"))).expanduser()
STATE_FILE_DEFAULT = CONFIG_DIR / "curator_state.json"
LOCK_FILE = CONFIG_DIR / ".curator.lock"
MUSIC_DIR = CONFIG_DIR / "music"
PK3_MUSIC_DIR = MUSIC_DIR / "quake_pk3"
SPOKEN_INTRO_SKIP = {"cru_l_t_-_krull.mp3"}
DEFAULT_DEDUP_WINDOW_DAYS = 30.0
DEFAULT_DEDUP_MAX_HAMMING = 6.0

PK3_INSTRUMENTAL_TRACKS = [
    "music/sonic1.ogg",
    "music/sonic2.ogg",
    "music/sonic3.ogg",
    "music/sonic4.ogg",
    "music/sonic5.ogg",
    "music/sonic6.ogg",
    "music/fla22k_02.ogg",
    "music/fla22k_03.ogg",
    "music/fla22k_04_loop.ogg",
    "music/fla22k_05.ogg",
    "music/fla22k_06.ogg",
    "music/fla_mp01.ogg",
    "music/fla_mp02.ogg",
    "music/fla_mp03.ogg",
]

THEMES = {
    "gauntlet_humiliation": {
        "label": "Gauntlet Humiliation & Melee Combos",
        "slug": "Gauntlet_Humiliation_Combos",
        "banner": "GAUNTLET HUMILIATION & MELEE COMBOS! 🥊⚡",
        "default_feat": "Humiliation / Gauntlet",
        "priority": 1,
    },
    "midair_directs": {
        "label": "Midair & Direct Rocket Predictions",
        "slug": "Midair_Direct_Predictions",
        "banner": "MIDAIR & DIRECT ROCKET PREDICTIONS! 🚀🎯",
        "default_feat": "Air Rocket / Direct",
        "priority": 2,
    },
    "railgun_impressive": {
        "label": "Surgical Railgun & Impressive Streaks",
        "slug": "Railgun_Impressive_Streaks",
        "banner": "SURGICAL RAILGUN & IMPRESSIVE STREAKS! 🎯⚡",
        "default_feat": "Impressive Medal",
        "priority": 3,
    },
    "multi_frag_streaks": {
        "label": "Multi-Frag Excellent Streaks",
        "slug": "Multi_Frag_Excellent_Streaks",
        "banner": "MULTI-FRAG EXCELLENT STREAKS! 💀🔥",
        "default_feat": "Two Frags in Two Seconds",
        "priority": 4,
    },
    "tracking_plasma_lg": {
        "label": "Lightning & Plasma Meltdowns",
        "slug": "Lightning_Plasma_Meltdowns",
        "banner": "LIGHTNING & PLASMA MELTDOWNS! ⚡🔥",
        "default_feat": "Arena Tracking Streak",
        "priority": 5,
    },
    "explosive_combos": {
        "label": "Rocket & Grenade Arena Combos",
        "slug": "Rocket_Grenade_Combos",
        "banner": "ROCKET & GRENADE ARENA COMBOS! 🚀💥",
        "default_feat": "Direct Explosive Frag",
        "priority": 6,
    },
    "shotgun_clutch_closers": {
        "label": "Clutch Arena Round Closers",
        "slug": "Clutch_Arena_Closers",
        "banner": "CLUTCH ARENA ROUND CLOSERS! 💥🏆",
        "default_feat": "Round-Ending Frag",
        "priority": 7,
    },
    "arena_triple_play": {
        "label": "Arena Highlight Triple Play",
        "slug": "Arena_Highlight_Triple_Play",
        "banner": "ARENA HIGHLIGHT TRIPLE PLAY! 🔥⚡",
        "default_feat": "Arena Triple Highlights",
        "priority": 8,
    },
}


def notify(title: str, body: str = "", icon: str = "video-x-generic", expire_ms: int = 5000):
    try:
        subprocess.Popen(
            ["notify-send", "-a", "Arena Shorts Curator", "-i", icon, "-t", str(expire_ms), title, body],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def is_game_running() -> bool:
    for pattern in ("quakelive_steam", "quakelive_steam.exe"):
        try:
            res = subprocess.run(["pgrep", "-f", pattern], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if res.returncode == 0:
                return True
        except Exception:
            pass
    return False


def discover_export_dir(explicit: str = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env_dir = os.environ.get("STEAM_EXPORT_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    svc = Path.home() / ".config/systemd/user/steam-extract-clips.service"
    if svc.is_file():
        try:
            text = svc.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r"--output-dir\s+(\"[^\"]+\"|'[^']+'|\S+)", text)
            if m:
                raw = m.group(1).strip("\"'")
                p = Path(raw).expanduser()
                if p.is_dir():
                    return p.resolve()
        except OSError:
            pass
    return (Path.home() / "Videos/SteamClips").resolve()


def load_uploader_module():
    candidates = []
    env_path = os.environ.get("ARENA_SHORTS_UPLOADER_PATH")
    if env_path:
        candidates.append(Path(env_path).expanduser())
    candidates.extend([
        Path(__file__).resolve().parent / "shorts_uploader.py",
        Path.home() / ".local/bin/shorts_uploader.py",
        Path.home() / ".local/bin/youtube-upload-tool.py",
    ])
    for cand in candidates:
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("arena_shorts_uploader", str(cand))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    raise FileNotFoundError("Could not locate shorts_uploader.py or youtube-upload-tool.py")


def write_json_atomic(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp), str(path))
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def compute_clip_content_hash(path: Path, chunk_size: int = 65536) -> str:
    """
    Fast deterministic SHA-256 media fingerprint over file size + head/middle/tail windows
    (hashes entire file when size <= 3 * chunk_size).
    """
    p = Path(path)
    size = p.stat().st_size
    h = hashlib.sha256()
    h.update(f"size:{size}:".encode("ascii"))
    with open(p, "rb") as fh:
        if size <= chunk_size * 3:
            h.update(fh.read())
        else:
            h.update(fh.read(chunk_size))
            mid_offset = max(0, (size // 2) - (chunk_size // 2))
            fh.seek(mid_offset)
            h.update(fh.read(chunk_size))
            fh.seek(max(0, size - chunk_size))
            h.update(fh.read(chunk_size))
    return h.hexdigest()


def compute_dhash_from_gray_9x8(pixels: bytes) -> str:
    """Compute a 64-bit horizontal difference hash (dHash) from 72 raw 9x8 grayscale bytes."""
    if len(pixels) < 72:
        raise ValueError(f"Expected 72 grayscale bytes for 9x8 dHash, got {len(pixels)}")
    bits = 0
    for row in range(8):
        base = row * 9
        for col in range(8):
            bits = (bits << 1) | (1 if pixels[base + col] > pixels[base + col + 1] else 0)
    return f"{bits:016x}"


def compute_clip_perceptual_hash(
    path: Path,
    duration: float | None = None,
    sample_fractions: tuple[float, ...] = (0.2, 0.5, 0.8),
) -> list[str]:
    """
    Compute 64-bit visual dHash fingerprints across representative frame offsets.
    Uses OpenCV when installed, with a zero-dependency FFmpeg rawvideo gray8 fallback.
    Returns [] cleanly if frames cannot be decoded.
    """
    p = Path(path)
    if not p.is_file() or p.stat().st_size == 0:
        return []

    hashes: list[str] = []
    # Fast path: OpenCV if available
    try:
        import cv2
        cap = cv2.VideoCapture(str(p))
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total_frames > 0:
            for frac in sample_fractions:
                f_idx = max(0, min(total_frames - 1, int(round(total_frames * frac))))
                cap.set(cv2.CAP_PROP_POS_FRAMES, f_idx)
                ok, frame = cap.read()
                if not ok or frame is None:
                    continue
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
                hashes.append(compute_dhash_from_gray_9x8(small.tobytes()))
        cap.release()
        if hashes:
            return hashes
    except Exception:
        pass

    # Fallback: FFmpeg 9x8 gray8 extraction
    if not shutil.which("ffmpeg"):
        return []
    dur = duration
    if dur is None or dur <= 0:
        try:
            dur = get_stream_safe_duration(str(p))
        except Exception:
            dur = 0.0
    if dur <= 0:
        return []

    for frac in sample_fractions:
        ts = max(0.0, min(max(0.0, dur - 0.05), dur * frac))
        try:
            raw = subprocess.check_output(
                [
                    "ffmpeg", "-v", "error",
                    "-ss", f"{ts:.3f}",
                    "-i", str(p),
                    "-frames:v", "1",
                    "-vf", "scale=9:8:flags=area,format=gray",
                    "-f", "rawvideo",
                    "-",
                ],
                stderr=subprocess.DEVNULL,
                timeout=8,
            )
            if len(raw) >= 72:
                hashes.append(compute_dhash_from_gray_9x8(raw[:72]))
        except Exception:
            continue
    return hashes


def perceptual_hash_distance(hashes_a: list[str] | None, hashes_b: list[str] | None) -> float | None:
    """Return average per-frame 64-bit Hamming distance (0..64) across paired dHashes."""
    if not hashes_a or not hashes_b:
        return None
    n = min(len(hashes_a), len(hashes_b))
    if n == 0:
        return None
    total = 0
    for ha, hb in zip(hashes_a[:n], hashes_b[:n]):
        try:
            total += (int(ha, 16) ^ int(hb, 16)).bit_count()
        except (ValueError, TypeError):
            return None
    return round(total / n, 3)


def prune_dedup_history(
    dedup_history: list[dict],
    window_days: float = DEFAULT_DEDUP_WINDOW_DAYS,
    now_ts: float | None = None,
    max_entries: int = 500,
) -> list[dict]:
    """Keep rolling duplicate history entries within `window_days` (capped at `max_entries`)."""
    now = now_ts if now_ts is not None else time.time()
    cutoff = now - max(0.0, float(window_days)) * 86400.0
    kept = [
        e for e in (dedup_history or [])
        if isinstance(e, dict) and float(e.get("ts") or 0.0) >= cutoff
    ]
    return kept[-max_entries:]


def apply_rolling_duplicate_guard(
    clips_map: dict[str, dict],
    dedup_history: list[dict],
    included: set[str],
    window_days: float = DEFAULT_DEDUP_WINDOW_DAYS,
    max_hamming: float = DEFAULT_DEDUP_MAX_HAMMING,
    duration_tolerance_sec: float = 2.5,
    now_ts: float | None = None,
) -> tuple[list[dict], list[dict], list[dict]]:
    """
    Filter curated clips through a rolling content-hash and perceptual-dHash duplicate guard.
    Checks against both historical compiled/uploaded entries in `dedup_history` (within `window_days`)
    and earlier higher-scoring canonical clips in the current batch.
    Force-included filenames (`included`) bypass duplicate suppression.
    Returns `(kept_curated, duplicate_clips, pruned_history)`.
    """
    history = prune_dedup_history(dedup_history, window_days=window_days, now_ts=now_ts)
    curated_candidates = [
        c for c in clips_map.values()
        if c.get("status") in ("curated", "duplicate")
    ]
    # Re-evaluate deterministically: highest score first, then chronological filename
    curated_candidates.sort(key=lambda c: (-int(c.get("score", 0)), c["filename"]))

    seen_content: dict[str, dict] = {}
    seen_perceptual: list[dict] = []
    for h_entry in history:
        ch = h_entry.get("content_hash")
        if ch and ch not in seen_content:
            seen_content[ch] = h_entry
        if h_entry.get("perceptual_hashes"):
            seen_perceptual.append(h_entry)

    kept: list[dict] = []
    duplicates: list[dict] = []

    for clip in curated_candidates:
        fname = clip["filename"]
        # Clear any stale duplicate annotation before re-evaluating
        clip.pop("duplicate_of", None)
        clip.pop("duplicate_kind", None)
        clip.pop("duplicate_distance", None)

        if fname in included:
            clip["status"] = "curated"
            clip["review_reason"] = ""
            kept.append(clip)
            continue

        ch = clip.get("content_hash") or ""
        ph = clip.get("perceptual_hashes") or []
        dur = float(clip.get("raw_dur") or clip.get("cut_end") or 0.0)

        match_name = None
        match_kind = None
        match_dist = 0.0

        if ch and ch in seen_content:
            match_name = seen_content[ch].get("filename") or "prior_clip"
            match_kind = "content_hash"
            match_dist = 0.0
        elif ph:
            best_dist = None
            best_ref = None
            for ref in seen_perceptual:
                ref_dur = float(ref.get("raw_dur") or ref.get("cut_end") or 0.0)
                if dur > 0 and ref_dur > 0 and abs(dur - ref_dur) > duration_tolerance_sec:
                    continue
                dist = perceptual_hash_distance(ph, ref.get("perceptual_hashes"))
                if dist is not None and dist <= max_hamming:
                    if best_dist is None or dist < best_dist:
                        best_dist = dist
                        best_ref = ref
            if best_ref is not None and best_dist is not None:
                match_name = best_ref.get("filename") or "prior_clip"
                match_kind = "perceptual_hash"
                match_dist = best_dist

        if match_name is not None:
            clip["status"] = "duplicate"
            clip["duplicate_of"] = match_name
            clip["duplicate_kind"] = match_kind
            clip["duplicate_distance"] = match_dist
            if match_kind == "content_hash":
                clip["review_reason"] = f"Duplicate content hash matching {match_name}"
            else:
                clip["review_reason"] = f"Perceptual duplicate (Hamming d={match_dist:.1f}) matching {match_name}"
            duplicates.append(clip)
        else:
            clip["status"] = "curated"
            clip["review_reason"] = ""
            kept.append(clip)
            ref_rec = {
                "filename": fname,
                "content_hash": ch,
                "perceptual_hashes": ph,
                "raw_dur": dur,
            }
            if ch:
                seen_content[ch] = ref_rec
            if ph:
                seen_perceptual.append(ref_rec)

    duplicates.sort(key=lambda c: c["filename"])
    return kept, duplicates, history


def record_compiled_dedup_entries(
    state: dict,
    compiled_clips: list[dict],
    window_days: float = DEFAULT_DEDUP_WINDOW_DAYS,
    now_ts: float | None = None,
) -> None:
    """Append compiled clip fingerprints into the rolling dedup history."""
    now = now_ts if now_ts is not None else time.time()
    history = prune_dedup_history(state.get("dedup_history") or [], window_days=window_days, now_ts=now)
    iso = datetime.fromtimestamp(now).astimezone().isoformat()
    for c in compiled_clips:
        if not isinstance(c, dict):
            continue
        if not c.get("content_hash") and not c.get("perceptual_hashes"):
            continue
        history.append({
            "ts": now,
            "iso": iso,
            "filename": c.get("filename", ""),
            "content_hash": c.get("content_hash", ""),
            "perceptual_hashes": c.get("perceptual_hashes") or [],
            "raw_dur": float(c.get("raw_dur") or c.get("cut_end") or 0.0),
        })
    state["dedup_history"] = prune_dedup_history(history, window_days=window_days, now_ts=now)


def load_state(state_path: Path, collection_days: float, init_start_iso: str = None) -> dict:
    now = datetime.now().astimezone()
    state = {}
    if state_path.is_file():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            state = {}

    if init_start_iso:
        start_dt = datetime.fromisoformat(init_start_iso)
        if start_dt.tzinfo is None:
            start_dt = start_dt.astimezone()
        state["collection_started_iso"] = start_dt.isoformat()
        state["auto_compile_after_iso"] = (start_dt + timedelta(days=collection_days)).isoformat()
    elif not state.get("collection_started_iso") or not state.get("auto_compile_after_iso"):
        state["collection_started_iso"] = now.isoformat()
        state["auto_compile_after_iso"] = (now + timedelta(days=collection_days)).isoformat()

    state.setdefault("collection_days", float(collection_days))
    state.setdefault("clips_per_short", 3)
    state.setdefault("bgm_cursor", 0)
    state.setdefault("bgm_offsets", {})
    state.setdefault("excluded_clips", [])
    state.setdefault("included_clips", [])
    state.setdefault("clips", {})
    state.setdefault("proposed_shorts", [])
    state.setdefault("holding_pool", [])
    state.setdefault("duplicate_clips", [])
    state.setdefault("manual_review_clips", [])
    state.setdefault("dedup_history", [])
    state.setdefault("compiled_batches", [])
    return state


def probe_media(path: str) -> dict:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration,size,bit_rate:stream=codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate,pix_fmt,sample_rate,channels,duration",
            "-of", "json",
            str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    return json.loads(res.stdout)


def get_stream_safe_duration(path: str) -> float:
    info = probe_media(path)
    durs = []
    for s in info.get("streams", []):
        if s.get("duration"):
            try:
                durs.append(float(s["duration"]))
            except ValueError:
                pass
    fmt_d = float(info.get("format", {}).get("duration", 0.0) or 0.0)
    if durs:
        return min(durs + ([fmt_d] if fmt_d > 0 else []))
    return fmt_d


def ensure_bgm_pool(yt, state: dict, allow_mutate: bool = True) -> list[dict]:
    """
    Maintains a permanent pure-instrumental BGM pool combining ~/.config/youtube-upload/music/
    and extracted official Quake Live pak00.pk3 arena tracks (excluding spoken-intro tracks),
    alternating electronic tracks with Quake OST tracks and caching energetic RMS drop offsets.
    """
    if allow_mutate:
        MUSIC_DIR.mkdir(parents=True, exist_ok=True)
        pk3_path = getattr(yt, "QUAKE_PK3_PATH", None)
        if pk3_path and Path(pk3_path).is_file():
            PK3_MUSIC_DIR.mkdir(parents=True, exist_ok=True)
            try:
                with zipfile.ZipFile(pk3_path, "r") as zf:
                    names = set(zf.namelist())
                    for rel in PK3_INSTRUMENTAL_TRACKS:
                        if rel in names:
                            dest = PK3_MUSIC_DIR / Path(rel).name
                            if not dest.is_file() or dest.stat().st_size < 10000:
                                dest.write_bytes(zf.read(rel))
            except Exception as e:
                print(f"[BGM notice] Could not sync pk3 music tracks: {e}", flush=True)

    ext_tracks = sorted(
        p for p in MUSIC_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in (".mp3", ".ogg", ".wav")
        and p.name.lower() not in SPOKEN_INTRO_SKIP
    ) if MUSIC_DIR.is_dir() else []
    pk3_tracks = sorted(
        p for p in PK3_MUSIC_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in (".ogg", ".mp3", ".wav")
    ) if PK3_MUSIC_DIR.is_dir() else []

    # Interleave external instrumental tracks with Quake Live OST tracks for maximum variety
    ordered = []
    max_len = max(len(ext_tracks), len(pk3_tracks))
    for i in range(max_len):
        if i < len(ext_tracks):
            ordered.append(ext_tracks[i])
        if i < len(pk3_tracks):
            ordered.append(pk3_tracks[i])

    offsets = state.setdefault("bgm_offsets", {})
    pool = []
    for p in ordered:
        key = str(p)
        cached = offsets.get(key)
        st_size = p.stat().st_size
        if cached and cached.get("size") == st_size:
            start_sec = float(cached["start_sec"])
        elif allow_mutate:
            start_sec = _compute_peak_rms_start(p)
            offsets[key] = {"size": st_size, "start_sec": start_sec}
        else:
            start_sec = float(cached.get("start_sec", 12.0)) if cached else 12.0
        pool.append({
            "path": str(p),
            "name": p.name,
            "start_sec": start_sec,
        })
    return pool


def _compute_peak_rms_start(track_path: Path) -> float:
    try:
        import numpy as np
        raw = subprocess.check_output(
            [
                "ffmpeg", "-v", "error", "-i", str(track_path),
                "-f", "s16le", "-acodec", "pcm_s16le", "-ar", "16000", "-ac", "1", "-",
            ],
            stderr=subprocess.DEVNULL,
        )
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        dur = len(arr) / 16000.0
        if dur <= 40.0:
            return 0.0
        best_t, best_rms = 8.0, 0.0
        for sec in range(8, max(9, int(dur - 36)), 2):
            sl = arr[sec * 16000:(sec + 30) * 16000]
            rms = float(np.sqrt(np.mean(sl * sl))) if len(sl) else 0.0
            if rms > best_rms:
                best_rms = rms
                best_t = float(sec)
        return round(best_t, 1)
    except Exception:
        return 12.0


def _has_user_note_prefix(filename: str) -> bool:
    stem = Path(filename).stem
    if re.match(r"^quake_live_\d{8}_\d{6}", stem, re.I):
        return False
    m = re.search(r"quake_live_\d{8}_\d{6}", stem, re.I)
    prefix = stem[:m.start()].rstrip("_- ") if m else stem
    words = [w for w in re.split(r"[_\-\s]+", prefix) if w]
    # Keep uppercase highlight tags like TRIPLE_RAIL_Quake_Live_... eligible;
    # flag lowercase descriptive notes like make_questioning_faces_about_noises_... for manual review.
    lowercase_words = [w for w in words if w.islower() and len(w) >= 2]
    return len(lowercase_words) >= 3


def _classify_theme(weapon: str, feat: str, medals: list[str], frag_count: int, cut_reason: str) -> str:
    w_low = (weapon or "").lower()
    f_low = (feat or "").lower()
    m_set = {m.lower() for m in (medals or [])}

    if "gauntlet" in w_low or "humiliation" in f_low or "medal_gauntlet" in m_set:
        return "gauntlet_humiliation"
    if "medal_midair" in m_set or "midair" in f_low or "air rocket" in f_low:
        return "midair_directs"
    if (
        "medal_impressive" in m_set
        or "medal_perforated" in m_set
        or "medal_headshot" in m_set
        or "rail" in w_low
    ):
        return "railgun_impressive"
    if (
        frag_count >= 2
        or "medal_excellent" in m_set
        or "medal_rampage" in m_set
        or "medal_combokill" in m_set
        or "medal_quadgod" in m_set
        or "two frags" in f_low
        or "combo" in f_low
        or "rampage" in f_low
    ):
        return "multi_frag_streaks"
    if "lightning" in w_low or "plasma" in w_low:
        return "tracking_plasma_lg"
    if "rocket" in w_low or "grenade" in w_low:
        return "explosive_combos"
    if "shotgun" in w_low or "machinegun" in w_low or "round win" in (cut_reason or "").lower():
        return "shotgun_clutch_closers"
    return "arena_triple_play"


def analyze_and_curate_clip(clip_path: Path, yt, player_name: str, excluded: set[str], included: set[str]) -> dict:
    st = clip_path.stat()
    content_hash = ""
    try:
        content_hash = compute_clip_content_hash(clip_path)
    except OSError:
        pass
    base = {
        "filename": clip_path.name,
        "path": str(clip_path),
        "size": st.st_size,
        "mtime": round(st.st_mtime, 3),
        "content_hash": content_hash,
        "perceptual_hashes": [],
        "analyzed_iso": datetime.now().astimezone().isoformat(),
    }

    if clip_path.name in excluded:
        return {
            **base,
            "status": "manual_review",
            "review_reason": "Manually excluded via --exclude",
            "score": 0,
            "frag_count": 0,
            "medals": [],
            "weapon": "",
            "feat": "",
            "enemy": "",
            "theme": "arena_triple_play",
        }

    if clip_path.name not in included and _has_user_note_prefix(clip_path.name):
        dur = 0.0
        try:
            dur = get_stream_safe_duration(str(clip_path))
        except Exception:
            pass
        return {
            **base,
            "status": "manual_review",
            "review_reason": "User note filename prefix (kept for manual review)",
            "raw_dur": round(dur, 3),
            "cut_end": round(dur, 3),
            "score": 0,
            "frag_count": 0,
            "medals": [],
            "weapon": "",
            "feat": "",
            "enemy": "",
            "theme": "arena_triple_play",
        }

    src = str(clip_path)
    try:
        has_cut, cut_t, total_d, cut_reason = yt.detect_clip_cut_point(
            src, player_name=player_name, cutoff_delay=1.2, check_chime=True, check_ocr=True
        )
        if total_d <= 0.0:
            total_d = get_stream_safe_duration(src)
    except Exception as exc:
        return {
            **base,
            "status": "manual_review",
            "review_reason": f"Unreadable or corrupt media ({type(exc).__name__})",
            "raw_dur": 0.0,
            "cut_end": 0.0,
            "score": 0,
            "frag_count": 0,
            "medals": [],
            "weapon": "",
            "feat": "",
            "enemy": "",
            "theme": "arena_triple_play",
        }
    cut_end = cut_t if (has_cut and 0.5 < cut_t < total_d - 0.1) else total_d

    if clip_path.name not in included and (total_d < 3.2 or cut_end < 2.8):
        return {
            **base,
            "status": "manual_review",
            "review_reason": f"Very short clip ({total_d:.1f}s raw / {cut_end:.1f}s active)",
            "raw_dur": round(total_d, 3),
            "cut_end": round(cut_end, 3),
            "cut_reason": cut_reason,
            "score": 0,
            "frag_count": 0,
            "medals": [],
            "weapon": "",
            "feat": "",
            "enemy": "",
            "theme": "arena_triple_play",
        }

    try:
        tl = yt.analyze_video_timeline(src, player_name=player_name, max_duration=cut_end)
        info = yt.analyze_video_gameplay(src, player_name=player_name, max_duration=cut_end)
        climax = yt.detect_action_climax_window(src, max_duration=cut_end, player_name=player_name, return_details=True)
    except Exception as exc:
        return {
            **base,
            "status": "manual_review",
            "review_reason": f"Analysis failed on media ({type(exc).__name__})",
            "raw_dur": round(total_d, 3),
            "cut_end": round(cut_end, 3),
            "score": 0,
            "frag_count": 0,
            "medals": [],
            "weapon": "",
            "feat": "",
            "enemy": "",
            "theme": "arena_triple_play",
        }

    frag_onsets = [fo for fo in tl.get("frag_onsets", []) if fo.get("source") != "preclip"]
    frag_count = len(frag_onsets)
    medals = sorted({mk for _, mk, _ in tl.get("medal_onsets", [])})

    climax_score = int(climax[4]) if (climax and len(climax) >= 5) else 0
    climax_is_frag = bool(climax[6]) if (climax and len(climax) >= 7) else (frag_count > 0)
    climax_tuple = [round(float(x), 3) if isinstance(x, float) else x for x in climax] if climax else None

    weapon = info.get("weapon") or ""
    feat = info.get("feat") or ""
    enemy = info.get("enemy") or ""

    is_standout = (
        clip_path.name in included
        or frag_count >= 1
        or bool(medals)
        or (climax_is_frag and climax_score >= 220)
    )

    theme = _classify_theme(weapon, feat, medals, frag_count, cut_reason)
    status = "curated" if is_standout else "manual_review"
    review_reason = "" if is_standout else "No confirmed player frag or combat medal (kept for manual review)"
    perceptual_hashes = compute_clip_perceptual_hash(clip_path, duration=total_d) if is_standout else []

    return {
        **base,
        "perceptual_hashes": perceptual_hashes,
        "status": status,
        "review_reason": review_reason,
        "raw_dur": round(total_d, 3),
        "cut_end": round(cut_end, 3),
        "cut_reason": cut_reason,
        "score": climax_score + frag_count * 40 + len(medals) * 30,
        "climax_score": climax_score,
        "climax_is_frag": climax_is_frag,
        "climax": climax_tuple,
        "frag_count": frag_count,
        "medals": medals,
        "weapon": weapon,
        "feat": feat,
        "enemy": enemy,
        "theme": theme,
    }


def _summarize_group_metadata(clips: list[dict], theme_key: str, player_name: str) -> dict:
    tinfo = THEMES.get(theme_key, THEMES["arena_triple_play"])

    # Aggregate weapons cleanly
    wep_counts = Counter()
    for c in clips:
        for part in re.split(r"\s*[&,+/]\s*", c.get("weapon") or ""):
            part = part.strip()
            if part:
                wep_counts[part] += 1
    top_weps = [w for w, _ in wep_counts.most_common(3)]
    weapon_str = " & ".join(top_weps[:2]) if len(top_weps) <= 2 else f"{top_weps[0]}, {top_weps[1]} & {top_weps[2]}"
    if not weapon_str:
        weapon_str = "Arena Arsenal"

    # Aggregate distinct enemy names
    enemies = []
    seen_e = set()
    for c in clips:
        for e in re.split(r"\s*[,&]\s*", c.get("enemy") or ""):
            e = e.strip()
            if e and e.lower() not in seen_e and e.lower() != (player_name or "").lower():
                seen_e.add(e.lower())
                enemies.append(e)
    if len(enemies) >= 3:
        enemy_str = f"{enemies[0]}, {enemies[1]} & {enemies[2]}"
    elif len(enemies) == 2:
        enemy_str = f"{enemies[0]} & {enemies[1]}"
    elif len(enemies) == 1:
        enemy_str = enemies[0]
    else:
        enemy_str = "Arena Rivals"

    feats = [c.get("feat") for c in clips if c.get("feat")]
    feat_str = Counter(feats).most_common(1)[0][0] if feats else tinfo["default_feat"]

    banner = tinfo["banner"]
    title = f"{banner} {player_name} vs {enemy_str} #Shorts"
    if len(title) > 98:
        short_enemy = enemies[0] if enemies else "Rivals"
        title = f"{banner} {player_name} vs {short_enemy} #Shorts"

    return {
        "theme": theme_key,
        "theme_label": tinfo["label"],
        "slug": tinfo["slug"],
        "weapon": weapon_str,
        "feat": feat_str,
        "enemy": enemy_str,
        "title": title,
        "combined_score": sum(int(c.get("score", 0)) for c in clips),
        "total_frags": sum(int(c.get("frag_count", 0)) for c in clips),
    }


def propose_three_clip_shorts(
    curated_clips: list[dict],
    clips_per_short: int,
    player_name: str,
    bgm_pool: list[dict],
    bgm_cursor: int,
) -> tuple[list[dict], list[dict]]:
    """
    Groups curated standout clips into complete 3-clip Shorts:
      1. Pure same-theme trios first (ranked by score, ordered chronologically inside each Short).
      2. Cross-theme arena highlight trios from any remaining curated clips once >=3 exist.
      3. Remainder (<3 clips) held in holding_pool awaiting upcoming clips.
    """
    by_theme = defaultdict(list)
    for c in curated_clips:
        by_theme[c.get("theme", "arena_triple_play")].append(c)

    proposals = []
    leftovers = []

    ordered_themes = sorted(
        by_theme.keys(),
        key=lambda k: THEMES.get(k, THEMES["arena_triple_play"])["priority"],
    )

    for tkey in ordered_themes:
        bucket = sorted(by_theme[tkey], key=lambda c: (-int(c.get("score", 0)), c["filename"]))
        while len(bucket) >= clips_per_short:
            chosen = sorted(bucket[:clips_per_short], key=lambda c: c["filename"])
            bucket = bucket[clips_per_short:]
            meta = _summarize_group_metadata(chosen, tkey, player_name)
            proposals.append({"clips": chosen, **meta})
        leftovers.extend(bucket)

    # Group remaining curated clips across themes into complete 3-clip Arena Highlight trios
    leftovers.sort(key=lambda c: (THEMES.get(c.get("theme", "arena_triple_play"), THEMES["arena_triple_play"])["priority"], -int(c.get("score", 0)), c["filename"]))
    while len(leftovers) >= clips_per_short:
        chosen = sorted(leftovers[:clips_per_short], key=lambda c: c["filename"])
        leftovers = leftovers[clips_per_short:]
        # If 2+ clips share a theme, adopt that theme; otherwise Arena Highlight Triple Play
        tc = Counter(c.get("theme", "arena_triple_play") for c in chosen)
        dom_theme, dom_cnt = tc.most_common(1)[0]
        group_theme = dom_theme if dom_cnt >= 2 else "arena_triple_play"
        meta = _summarize_group_metadata(chosen, group_theme, player_name)
        proposals.append({"clips": chosen, **meta})

    # Rank proposed Shorts highest combined excitement first, assign rotated BGM preview
    proposals.sort(key=lambda g: (-int(g["combined_score"]), g["clips"][0]["filename"]))
    for idx, prop in enumerate(proposals):
        prop["proposal_index"] = idx + 1
        if bgm_pool:
            track = bgm_pool[(bgm_cursor + idx) % len(bgm_pool)]
            prop["bgm_track"] = track["path"]
            prop["bgm_name"] = track["name"]
            prop["bgm_start_sec"] = track["start_sec"]
        else:
            prop["bgm_track"] = None
            prop["bgm_name"] = "(gameplay audio only)"
            prop["bgm_start_sec"] = 0.0

    holding_pool = sorted(leftovers, key=lambda c: c["filename"])
    return proposals, holding_pool


def compute_even_schedule(
    num_shorts: int,
    window_days: float = 14.0,
    anchor_now: datetime = None,
    existing_max_sched_ts: float = None,
) -> tuple[list[float], float]:
    """
    Computes evenly spaced upload timestamps across `window_days` for `num_shorts` Shorts,
    clamped between 6 hours and 7 days per interval, starting cleanly after any existing
    pending scheduled queue items (or at the next clean daytime slot if the queue is empty).
    """
    if num_shorts <= 0:
        return [], 0.0
    now_dt = anchor_now or datetime.now().astimezone()
    now_ts = now_dt.timestamp()
    interval_sec = max(6.0 * 3600.0, min(7.0 * 86400.0, (float(window_days) * 86400.0) / float(num_shorts)))

    if existing_max_sched_ts and existing_max_sched_ts > now_ts:
        first_ts = existing_max_sched_ts + interval_sec
    else:
        today_15 = now_dt.replace(hour=15, minute=0, second=0, microsecond=0)
        if today_15.timestamp() >= now_ts + 900.0:
            first_ts = today_15.timestamp()
        else:
            # Round up cleanly to the next half-hour slot at least 30 minutes ahead
            first_ts = ((int(now_ts + 1800) + 1799) // 1800) * 1800.0

    slots = [first_ts + i * interval_sec for i in range(num_shorts)]
    return slots, interval_sec


def render_single_segment(clip_path: Path, group: dict, seg_out: Path, work_dir: Path, yt, player_name: str, max_window: float = 7.2) -> dict:
    src = str(clip_path)
    has_cut, cut_t, total_d, cut_reason = yt.detect_clip_cut_point(
        src, player_name=player_name, cutoff_delay=1.2, check_chime=True, check_ocr=True
    )
    cut_end = cut_t if (has_cut and cut_t < total_d - 0.1) else total_d
    info = yt.analyze_video_gameplay(src, player_name=player_name, max_duration=cut_end)
    climax = yt.detect_action_climax_window(src, max_duration=cut_end, player_name=player_name, return_details=True)

    start_time = 0.0
    shifted_climax = None
    is_frag = False

    if climax and len(climax) >= 5:
        t_s, t_e, cx, cy, score = climax[:5]
        t_imp = climax[5] if len(climax) >= 6 else (t_s + (t_e - t_s) * 0.42)
        is_frag = bool(climax[6]) if len(climax) >= 7 else True
        target_end = min(cut_end, max(t_e + 2.3, cut_end if (cut_end - t_e) <= 2.5 else t_e + 2.3))
        if target_end < t_e + 0.65:
            target_end = cut_end
        cut_end = target_end
        desired_start = max(0.0, min(t_s - 2.3, cut_end - max_window))
        if cut_end - desired_start > max_window:
            desired_start = max(0.0, min(t_s - 1.6, cut_end - max_window))
        if cut_end - desired_start < 4.4 and cut_end >= 4.4:
            desired_start = max(0.0, cut_end - 4.8)
        start_time = round(max(0.0, min(desired_start, max(0.0, t_s - 0.55))), 3)
        trimmed_dur = cut_end - start_time

        s_st = max(0.35, t_s - start_time)
        s_en = min(trimmed_dur - 0.35, t_e - start_time)
        if s_en > s_st + 0.12:
            s_imp = max(s_st + 0.04, min(s_en - 0.04, t_imp - start_time))
            shifted_climax = (s_st, s_en, cx, cy, score, s_imp, is_frag)
    else:
        if cut_end > max_window:
            start_time = round(cut_end - max_window, 3)

    trimmed_dur = max(2.0, cut_end - start_time)
    trimmed_src = work_dir / f"trim_{clip_path.stem}.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-ss", f"{start_time:.3f}",
            "-t", f"{trimmed_dur:.3f}",
            "-i", src,
            "-c:v", "h264_nvenc", "-preset", "p4", "-cq", "16",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-b:a", "256k",
            str(trimmed_src),
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )

    subtitles_ass = None
    try:
        subtitles_ass = yt.generate_chat_subtitles(str(trimmed_src), max_duration=trimmed_dur, player_name=player_name)
    except Exception as e:
        print(f"    [chat warning] {clip_path.name}: {e}", flush=True)

    clip_weapon = info.get("weapon") or group["weapon"]
    clip_feat = info.get("feat") or group["feat"]

    ok = False
    if shifted_climax is not None:
        ok = yt.render_action_slowmo_short(
            video_path=str(trimmed_src),
            output_path=str(seg_out),
            max_duration=trimmed_dur,
            subtitles_ass_path=subtitles_ass,
            include_hud=True,
            target_lufs=-15.0,
            true_peak=-1.5,
            weapon=clip_weapon,
            feat=clip_feat,
            title=group["title"],
            slowmo_speed=0.25,
            enable_zoom=True,
            enable_emojis=True,
            enable_audio_sfx=True,
            action_climax_window=shifted_climax,
            zoom_scale=0.78,
        )

    if not ok or not seg_out.is_file() or seg_out.stat().st_size < 10000:
        yt.convert_to_shorts_format(
            video_path=str(trimmed_src),
            output_path=str(seg_out),
            style="crop",
            max_duration=trimmed_dur,
            subtitles_ass_path=subtitles_ass,
            include_hud=True,
            target_lufs=-15.0,
            true_peak=-1.5,
            weapon=clip_weapon,
            feat=clip_feat,
            custom_title=group["title"],
            enable_action_slowmo=False,
        )

    for tmp in (trimmed_src, Path(subtitles_ass) if subtitles_ass else None):
        if tmp and tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass

    seg_dur = get_stream_safe_duration(str(seg_out))
    return {
        "clip": clip_path.name,
        "start_time": round(start_time, 3),
        "cut_end": round(cut_end, 3),
        "trimmed_dur": round(trimmed_dur, 3),
        "rendered_dur": round(seg_dur, 3),
        "weapon": clip_weapon,
        "feat": clip_feat,
        "slowmo_used": bool(ok),
        "zoom_used": bool(ok and is_frag),
    }


def join_segments_to_short(
    seg_paths: list[Path],
    out_path: Path,
    music_track: Path = None,
    music_start_sec: float = 0.0,
    transition_dur: float = 0.5,
) -> dict:
    seg_durs = [get_stream_safe_duration(str(p)) for p in seg_paths]
    inputs = []
    v_filters = []
    a_filters = []

    for i, p in enumerate(seg_paths):
        inputs.extend(["-i", str(p)])
        v_filters.append(f"[{i}:v]settb=AVTB,fps=60,scale=1440:2560,setsar=1,format=yuv420p[v{i}];")
        a_filters.append(f"[{i}:a]aresample=48000,aformat=sample_rates=48000:channel_layouts=stereo[a{i}];")

    has_music = music_track is not None and music_track.is_file()
    music_idx = len(seg_paths)
    if has_music:
        inputs.extend(["-stream_loop", "-1", "-ss", f"{music_start_sec:.2f}", "-i", str(music_track)])

    chain = []
    last_v = "v0"
    last_a = "a0"
    running_dur = seg_durs[0]

    for i in range(1, len(seg_paths)):
        offset = max(0.0, running_dur - transition_dur)
        chain.append(f"[{last_v}][v{i}]xfade=transition=fade:duration={transition_dur}:offset={offset:.3f}[vm{i}];")
        chain.append(f"[{last_a}][a{i}]acrossfade=d={transition_dur}[am{i}];")
        last_v = f"vm{i}"
        last_a = f"am{i}"
        running_dur = offset + seg_durs[i]

    total_dur = running_dur
    if has_music:
        fade_out_st = max(0.5, total_dur - 1.5)
        chain.append(
            f"[{music_idx}:a]aresample=48000,aformat=sample_rates=48000:channel_layouts=stereo,"
            f"volume=0.19,afade=t=in:ss=0:d=0.8,afade=t=out:st={fade_out_st:.2f}:d=1.5[bgm];"
        )
        chain.append(f"[{last_a}]volume=0.92[gameplay];")
        chain.append(
            "[gameplay][bgm]amix=inputs=2:duration=first:dropout_transition=2,"
            "loudnorm=I=-15.0:LRA=7:TP=-1.5,aresample=48000,"
            "aformat=sample_rates=48000:channel_layouts=stereo[a_final]"
        )
    else:
        chain.append(
            f"[{last_a}]loudnorm=I=-15.0:LRA=7:TP=-1.5,aresample=48000,"
            "aformat=sample_rates=48000:channel_layouts=stereo[a_final]"
        )

    filter_str = "".join(v_filters) + "".join(a_filters) + "".join(chain)
    tmp_out = out_path.with_suffix(".tmp.mp4")

    cmd = [
        "ffmpeg", "-y",
        "-threads", "4",
        *inputs,
        "-filter_complex", filter_str,
        "-map", f"[{last_v}]",
        "-map", "[a_final]",
        "-c:v", "h264_nvenc",
        "-preset", "p5",
        "-tune", "hq",
        "-rc", "vbr",
        "-cq", "21",
        "-b:v", "0",
        "-maxrate", "17M",
        "-bufsize", "34M",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-ar", "48000",
        "-b:a", "192k",
        "-movflags", "+faststart",
        "-shortest",
        str(tmp_out),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg join failed for {out_path.name}:\n{res.stderr[-1000:]}")

    # Full decode integrity verification before replacing target
    dec = subprocess.run(["ffmpeg", "-v", "error", "-i", str(tmp_out), "-f", "null", "-"], capture_output=True, text=True)
    if dec.returncode != 0 or dec.stderr.strip():
        tmp_out.unlink(missing_ok=True)
        raise RuntimeError(f"Decode verification failed for {out_path.name}: {dec.stderr.strip()}")

    os.replace(str(tmp_out), str(out_path))
    info = probe_media(str(out_path))
    fmt = info.get("format", {})
    v_stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    a_stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "audio"), {})
    dur = round(float(fmt.get("duration", 0.0)), 3)
    if dur <= 3.0 or dur >= 60.0:
        raise RuntimeError(f"Invalid Short duration ({dur}s) for {out_path.name}")
    return {
        "duration": dur,
        "size_mb": round(int(fmt.get("size", 0)) / (1024 * 1024), 2),
        "width": v_stream.get("width"),
        "height": v_stream.get("height"),
        "v_codec": v_stream.get("codec_name"),
        "a_codec": a_stream.get("codec_name"),
    }


def compile_and_schedule_proposals(
    proposals: list[dict],
    export_dir: Path,
    shorts_out_dir: Path,
    state: dict,
    yt,
    player_name: str,
    window_days: float = 14.0,
) -> list[dict]:
    if not proposals:
        return []

    shorts_out_dir.mkdir(parents=True, exist_ok=True)
    config = yt.load_config()
    server_info = yt.get_quake_server_info()
    privacy = config.get("privacy_status", "public")
    cat_id = str(config.get("category_id", "20"))
    date_tag = datetime.now().astimezone().strftime("%Y%m%d")

    rendered_items = []
    for idx, prop in enumerate(proposals, 1):
        out_name = f"AutoShort_{date_tag}_{idx:02d}_{prop['slug']}_Short.mp4"
        out_path = shorts_out_dir / out_name
        work_dir = Path(tempfile.mkdtemp(prefix=f"ql_auto_{idx:02d}_"))
        try:
            src_paths = [Path(c["path"]) for c in prop["clips"]]
            if not all(p.is_file() for p in src_paths):
                print(f"[Compile skip] Missing source clip in proposal #{idx}", flush=True)
                continue

            max_win = 7.2
            for attempt in range(2):
                seg_paths = []
                seg_meta = []
                for c_i, cpath in enumerate(src_paths, 1):
                    seg_out = work_dir / f"seg_{c_i:02d}_{cpath.stem}.mp4"
                    sm = render_single_segment(cpath, prop, seg_out, work_dir, yt, player_name, max_window=max_win)
                    seg_paths.append(seg_out)
                    seg_meta.append(sm)
                est_total = sum(s["rendered_dur"] for s in seg_meta) - 0.5 * max(0, len(seg_meta) - 1)
                if est_total <= 57.5 or attempt == 1:
                    break
                max_win = 5.6
                print(f"[Duration guard] Tightening trim window to {max_win}s for {out_name} (est {est_total:.1f}s)", flush=True)

            bgm_path = Path(prop["bgm_track"]) if prop.get("bgm_track") else None
            stats = join_segments_to_short(
                seg_paths,
                out_path,
                music_track=bgm_path,
                music_start_sec=float(prop.get("bgm_start_sec", 0.0)),
                transition_dur=0.5,
            )
            rendered_items.append({
                "output_path": str(out_path),
                "source_paths": [str(p) for p in src_paths],
                "proposal": prop,
                "segments": seg_meta,
                "media": stats,
            })
            state["bgm_cursor"] = int(state.get("bgm_cursor", 0)) + 1
            print(f"[Auto-Rendered {idx:02d}/{len(proposals)}] {out_name} ({stats['duration']:.1f}s, {stats['size_mb']:.1f} MB, BGM={prop['bgm_name']})", flush=True)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    if not rendered_items:
        return []

    # Determine latest currently scheduled upload timestamp so new even-interval slots follow cleanly
    existing_jobs = yt._get_pending_job_dirs()
    existing_max_sched = max((float(j.get("scheduled_at") or 0.0) for _, _, j in existing_jobs), default=0.0)
    slots, interval_sec = compute_even_schedule(
        len(rendered_items),
        window_days=window_days,
        existing_max_sched_ts=existing_max_sched if existing_max_sched > 0 else None,
    )

    scheduled_summary = []
    for item, slot_ts in zip(rendered_items, slots):
        p = Path(item["output_path"])
        prop = item["proposal"]
        s_title, s_desc, s_tags = yt.generate_metadata(
            str(p),
            config,
            enemy=prop["enemy"],
            weapon=prop["weapon"],
            special_play=prop["feat"],
            custom_title=prop["title"],
            is_shorts=True,
            server_info=server_info,
            player=player_name,
        )
        s_desc = f"{s_desc}\n\n🎬 Auto-curated {len(item['source_paths'])}-play highlight Short."
        thumb_path = yt.extract_action_thumbnail(str(p))
        upload_parts = [{
            "kind": "shorts",
            "file_path": str(p),
            "thumb_path": thumb_path,
            "title": s_title,
            "description": s_desc,
            "tags": s_tags,
            "category_id": cat_id,
            "privacy": privacy,
            "delete_media_on_done": True,
            "content_hash": compute_clip_content_hash(p) if p.is_file() else "",
        }]
        _, total_pending = yt._enqueue_upload_job(
            str(p),
            upload_parts,
            [],
            "scheduled",
            scheduled_at=slot_ts,
            keep_rendered_for_review=True,
            source_video_paths=item["source_paths"],
            final_uploaded_dir_override=str(export_dir / "uploaded"),
            shorts_archive_dir_override=str(export_dir.parent / "shorts"),
        )
        sched_iso = datetime.fromtimestamp(slot_ts).astimezone().isoformat()
        scheduled_summary.append({
            "filename": p.name,
            "output_path": str(p),
            "scheduled_iso": sched_iso,
            "interval_hours": round(interval_sec / 3600.0, 2),
            "bgm_name": prop["bgm_name"],
            "duration": item["media"]["duration"],
            "size_mb": item["media"]["size_mb"],
            "clips": [Path(sp).name for sp in item["source_paths"]],
        })
        print(f"[Auto-Queued #{total_pending:02d}] {p.name} -> {sched_iso} (interval={interval_sec/3600.0:.1f}h)", flush=True)

    return scheduled_summary


def write_proposition_markdown(
    out_md: Path,
    export_dir: Path,
    state: dict,
    yt,
):
    now = datetime.now().astimezone()
    start_dt = datetime.fromisoformat(state["collection_started_iso"])
    target_dt = datetime.fromisoformat(state["auto_compile_after_iso"])
    remaining = target_dt - now
    if remaining.total_seconds() > 0:
        days_left = remaining.days
        hrs_left = remaining.seconds // 3600
        phase_str = f"Collecting & Curating — **{days_left}d {hrs_left}h** until automatic 3-clip montage build & even-interval upload"
    else:
        phase_str = "**2-week collection window reached** — auto-compiling complete 3-clip Shorts on next non-gaming run"

    pending_jobs = yt._get_pending_job_dirs()
    proposals = state.get("proposed_shorts", [])
    holding = state.get("holding_pool", [])
    duplicates = state.get("duplicate_clips", [])
    manual_rev = state.get("manual_review_clips", [])
    batches = state.get("compiled_batches", [])

    lines = [
        "# Quake Live Curated Clips & Proposed 3-Clip Shorts",
        "",
        f"- **Last Updated**: `{now.strftime('%Y-%m-%d %H:%M %Z')}`",
        f"- **Exported Folder**: [{export_dir.name}](file://{export_dir})",
        f"- **Collection Window**: `{start_dt.strftime('%Y-%m-%d %H:%M %Z')}` → **`{target_dt.strftime('%Y-%m-%d %H:%M %Z')}`** (`{int(round(float(state.get('collection_days', 14))))}` days)",
        f"- **Current Phase**: {phase_str}",
        f"- **Active YouTube Upload Queue**: `{len(pending_jobs)}` scheduled Short(s) pending",
        f"- **Current Exported Inventory**: `{len(proposals)}` proposed 3-clip Short(s) (`{len(proposals) * int(state.get('clips_per_short', 3))}` clips), `{len(holding)}` curated clip(s) waiting in holding pool, `{len(duplicates)}` duplicate-guarded clip(s), `{len(manual_rev)}` clip(s) held for manual review",
        "",
        "---",
        "",
        "## Proposed 3-Clip Shorts (Ready for Batch Compilation on Schedule)",
        "",
    ]

    if not proposals:
        lines.append("_No complete 3-clip Shorts ready yet — keep recording clips and they will automatically organize here._")
        lines.append("")
    else:
        for prop in proposals:
            idx = prop["proposal_index"]
            lines.append(f"### Proposed Short #{idx:02d}: {prop['theme_label']}")
            lines.append(f"- **Proposed Title**: `{prop['title']}`")
            lines.append(f"- **Theme / Weapon / Feat**: `{prop['theme']}` | `{prop['weapon']}` | `{prop['feat']}`")
            lines.append(f"- **Assigned Instrumental BGM**: `{prop['bgm_name']}` (drop start `{prop['bgm_start_sec']:.1f}s`)")
            lines.append(f"- **Combined Score / Frags**: `{prop['combined_score']}` pts | `{prop['total_frags']}` confirmed frag(s)")
            lines.append("")
            lines.append("| # | Clip | Weapon | Feat | Enemy | Frags | Score | Active Window |")
            lines.append("|---:|---|---|---|---|---:|---:|---|")
            for ci, c in enumerate(prop["clips"], 1):
                meds = f" ({', '.join(c['medals'])})" if c.get("medals") else ""
                lines.append(
                    f"| {ci} | [{c['filename']}](file://{c['path']}) | {c.get('weapon') or '-'} | "
                    f"{(c.get('feat') or '-') + meds} | {c.get('enemy') or '-'} | "
                    f"{c.get('frag_count', 0)} | {c.get('score', 0)} | `0.0s..{c.get('cut_end', 0):.1f}s` |"
                )
            lines.append("")

    lines.extend([
        "---",
        "",
        "## Curated Pool Waiting for 3rd Clip (< 3 Standout Clips)",
        "",
    ])
    if not holding:
        lines.append("_None — every curated clip fits cleanly into a proposed 3-clip Short above._")
    else:
        lines.append("| Clip | Theme | Weapon | Feat | Enemy | Frags | Score |")
        lines.append("|---|---|---|---|---|---:|---:|")
        for c in holding:
            lines.append(
                f"| [{c['filename']}](file://{c['path']}) | `{c.get('theme')}` | {c.get('weapon') or '-'} | "
                f"{c.get('feat') or '-'} | {c.get('enemy') or '-'} | {c.get('frag_count', 0)} | {c.get('score', 0)} |"
            )
    lines.append("")

    if duplicates:
        lines.extend([
            "---",
            "",
            "## Duplicate-Guarded Clips (Suppressed from Auto-Compilation)",
            "",
            "| Clip | Matched | Method | Reason |",
            "|---|---|---|---|",
        ])
        for c in duplicates:
            lines.append(
                f"| [{c['filename']}](file://{c['path']}) | `{c.get('duplicate_of') or '-'}` | "
                f"`{c.get('duplicate_kind') or '-'}` | {c.get('review_reason') or 'Duplicate'} |"
            )
        lines.append("")

    lines.extend([
        "---",
        "",
        "## Left in `exported/` for Manual Review (Excluded from Auto-Compilation)",
        "",
    ])
    if not manual_rev:
        lines.append("_None._")
    else:
        lines.append("| Clip | Duration | Reason |")
        lines.append("|---|---:|---|")
        for c in manual_rev:
            dur_s = f"{c.get('raw_dur', 0.0):.1f}s" if c.get("raw_dur") else "-"
            lines.append(f"| [{c['filename']}](file://{c['path']}) | {dur_s} | {c.get('review_reason') or 'Manual review'} |")
    lines.append("")

    if batches:
        lines.extend([
            "---",
            "",
            "## Recently Auto-Compiled & Scheduled Batches",
            "",
        ])
        for b in batches[-5:][::-1]:
            lines.append(f"- **`{b['compiled_iso']}`**: Compiled `{len(b['shorts'])}` three-clip Short(s) spaced every `{b['interval_hours']:.1f}h`")
            for s in b["shorts"]:
                lines.append(f"  - [{s['filename']}](file://{s['output_path']}) → `{s['scheduled_iso']}` ({s['duration']:.1f}s, BGM `{s['bgm_name']}`)")
        lines.append("")

    lines.extend([
        "---",
        "",
        "## Quick Controls",
        "",
        "- **Check status**: `shorts_curator.py --status`",
        "- **JSON dry-run curation preview**: `shorts_curator.py --dry-run --json`",
        "- **Exclude a clip from auto-compilation**: `shorts_curator.py --exclude <clip.mp4>` (or move/delete it from `exported/`)",
        "- **Force-include a manual-review clip**: `shorts_curator.py --include <clip.mp4>`",
        "- **Compile & evenly schedule proposed 3-clip Shorts early**: `shorts_curator.py --compile-now`",
        "",
    ])

    out_md.parent.mkdir(parents=True, exist_ok=True)
    tmp_md = out_md.with_name(f".{out_md.name}.tmp.{os.getpid()}")
    with open(tmp_md, "w", encoding="utf-8") as mf:
        mf.write("\n".join(lines))
        mf.flush()
        os.fsync(mf.fileno())
    os.replace(str(tmp_md), str(out_md))


def build_curation_preview_report(
    state: dict,
    export_dir: Path,
    shorts_out_dir: Path,
    yt,
    dry_run: bool = True,
    now_dt: datetime | None = None,
) -> dict:
    """Build a structured JSON-serializable curation & schedule preview report."""
    now = now_dt or datetime.now().astimezone()
    start_dt = datetime.fromisoformat(state["collection_started_iso"])
    target_dt = datetime.fromisoformat(state["auto_compile_after_iso"])
    remaining_sec = max(0.0, (target_dt - now).total_seconds())

    proposals = state.get("proposed_shorts", [])
    holding = state.get("holding_pool", [])
    duplicates = state.get("duplicate_clips", [])
    manual_rev = state.get("manual_review_clips", [])
    pending_jobs = yt._get_pending_job_dirs()
    existing_max_sched = max((float(j.get("scheduled_at") or 0.0) for _, _, j in pending_jobs), default=0.0)

    slots, interval_sec = compute_even_schedule(
        len(proposals),
        window_days=float(state.get("collection_days", 14.0)),
        anchor_now=now,
        existing_max_sched_ts=existing_max_sched if existing_max_sched > 0 else None,
    )
    slots_iso = [datetime.fromtimestamp(ts).astimezone().isoformat() for ts in slots]

    proposal_summaries = []
    for prop, sched_iso in zip(proposals, slots_iso):
        proposal_summaries.append({
            "proposal_index": prop["proposal_index"],
            "theme": prop["theme"],
            "theme_label": prop["theme_label"],
            "title": prop["title"],
            "weapon": prop["weapon"],
            "feat": prop["feat"],
            "enemy": prop["enemy"],
            "combined_score": prop["combined_score"],
            "total_frags": prop["total_frags"],
            "bgm_name": prop["bgm_name"],
            "bgm_start_sec": prop["bgm_start_sec"],
            "predicted_schedule_iso": sched_iso,
            "clips": [
                {
                    "filename": c["filename"],
                    "score": c.get("score", 0),
                    "frag_count": c.get("frag_count", 0),
                    "weapon": c.get("weapon", ""),
                    "enemy": c.get("enemy", ""),
                    "theme": c.get("theme", ""),
                    "content_hash": c.get("content_hash", ""),
                }
                for c in prop["clips"]
            ],
        })

    clips_per_short = int(state.get("clips_per_short", 3))
    return {
        "schema_version": 1,
        "tool": "shorts_curator",
        "version": VERSION,
        "dry_run": bool(dry_run),
        "generated_iso": now.isoformat(),
        "export_dir": str(export_dir),
        "shorts_out_dir": str(shorts_out_dir),
        "window": {
            "collection_started_iso": state["collection_started_iso"],
            "auto_compile_after_iso": state["auto_compile_after_iso"],
            "collection_days": float(state.get("collection_days", 14.0)),
            "window_due": remaining_sec <= 0.0,
            "remaining_seconds": round(remaining_sec, 1),
        },
        "summary": {
            "total_scanned": len(state.get("clips") or {}),
            "curated_count": len(proposals) * clips_per_short + len(holding),
            "proposed_shorts_count": len(proposals),
            "holding_pool_count": len(holding),
            "duplicate_count": len(duplicates),
            "manual_review_count": len(manual_rev),
            "pending_queue_count": len(pending_jobs),
            "dedup_history_entries": len(state.get("dedup_history") or []),
        },
        "schedule_preview": {
            "interval_hours": round(interval_sec / 3600.0, 2) if interval_sec else 0.0,
            "slots_iso": slots_iso,
        },
        "proposed_shorts": proposal_summaries,
        "holding_pool": [
            {"filename": c["filename"], "theme": c.get("theme", ""), "score": c.get("score", 0), "frag_count": c.get("frag_count", 0)}
            for c in holding
        ],
        "duplicates": [
            {
                "filename": c["filename"],
                "duplicate_of": c.get("duplicate_of"),
                "duplicate_kind": c.get("duplicate_kind"),
                "duplicate_distance": c.get("duplicate_distance"),
                "reason": c.get("review_reason", ""),
            }
            for c in duplicates
        ],
        "manual_review_clips": [
            {"filename": c["filename"], "raw_dur": c.get("raw_dur", 0.0), "reason": c.get("review_reason", "")}
            for c in manual_rev
        ],
    }


def print_status(state: dict, export_dir: Path, shorts_out_dir: Path, yt):
    now = datetime.now().astimezone()
    start_dt = datetime.fromisoformat(state["collection_started_iso"])
    target_dt = datetime.fromisoformat(state["auto_compile_after_iso"])
    rem = target_dt - now
    proposals = state.get("proposed_shorts", [])
    holding = state.get("holding_pool", [])
    duplicates = state.get("duplicate_clips", [])
    manual_rev = state.get("manual_review_clips", [])
    pending_jobs = yt._get_pending_job_dirs()
    clips_per_short = int(state.get("clips_per_short", 3))

    print("=== Arena Shorts 2-Week Curator Status ===")
    print(f"Export dir         : {export_dir}")
    print(f"Proposition report : {shorts_out_dir / 'PROPOSED_COMPILATIONS.md'}")
    print(f"Collection started : {start_dt.strftime('%Y-%m-%d %H:%M %Z')}")
    print(f"Auto-compile after : {target_dt.strftime('%Y-%m-%d %H:%M %Z')} ({max(0, rem.days)}d {max(0, rem.seconds // 3600)}h remaining)" if rem.total_seconds() > 0 else f"Auto-compile after : {target_dt.strftime('%Y-%m-%d %H:%M %Z')} (DUE NOW)")
    print(f"Proposed 3-clip    : {len(proposals)} Short(s) ({len(proposals) * clips_per_short} curated clips)")
    print(f"Holding pool (<{clips_per_short})  : {len(holding)} curated clip(s)")
    print(f"Duplicate guarded  : {len(duplicates)} clip(s) suppressed")
    print(f"Manual review      : {len(manual_rev)} clip(s) untouched in exported/")
    print(f"Active YT queue    : {len(pending_jobs)} pending upload(s)")
    for p in proposals:
        names = ", ".join(c["filename"] for c in p["clips"])
        print(f"  [Proposed #{p['proposal_index']:02d}] {p['theme_label']} | BGM={p['bgm_name']} | clips=[{names}]")


def _finite_positive_float(raw: str) -> float:
    try:
        val = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected number, got {raw!r}") from exc
    if not math.isfinite(val) or val <= 0.0:
        raise argparse.ArgumentTypeError(f"Value must be finite and > 0, got {raw!r}")
    return val


def _finite_non_negative_float(raw: str) -> float:
    try:
        val = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected number, got {raw!r}") from exc
    if not math.isfinite(val) or val < 0.0:
        raise argparse.ArgumentTypeError(f"Value must be finite and >= 0, got {raw!r}")
    return val


def _hamming_threshold_float(raw: str) -> float:
    val = _finite_non_negative_float(raw)
    if val > 64.0:
        raise argparse.ArgumentTypeError(f"Hamming threshold must be in [0, 64], got {raw!r}")
    return val


def _min_two_int(raw: str) -> int:
    try:
        val = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected integer, got {raw!r}") from exc
    if val < 2:
        raise argparse.ArgumentTypeError(f"Value must be >= 2, got {val}")
    return val


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description="Autonomous 2-week Quake Live clip curator, 3-clip proposer & even-interval Short compiler")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("--export-dir", default=None, help="Exported clips directory (auto-discovered if omitted)")
    parser.add_argument("--shorts-out-dir", default=str(Path.home() / "Videos/Shorts"), help="Output directory for Shorts and PROPOSED_COMPILATIONS.md")
    parser.add_argument("--state-file", default=str(STATE_FILE_DEFAULT), help="Persistent JSON curator state path")
    parser.add_argument("--collection-days", type=_finite_positive_float, default=14.0, help="Collection window length in days before auto-compiling (default: 14)")
    parser.add_argument("--clips-per-short", type=_min_two_int, default=3, help="Clips combined per compiled Short (default: 3)")
    parser.add_argument("--dedup-window-days", type=_finite_non_negative_float, default=DEFAULT_DEDUP_WINDOW_DAYS, help="Rolling duplicate guard window in days (default: 30)")
    parser.add_argument("--dedup-hamming-threshold", type=_hamming_threshold_float, default=DEFAULT_DEDUP_MAX_HAMMING, help="Max 64-bit dHash Hamming distance to treat two clips as perceptual duplicates (default: 6)")
    parser.add_argument("--init-start", default=None, help="Set/reset collection start ISO datetime (computes +collection-days target)")
    parser.add_argument("--curate-only", action="store_true", help="Analyze, curate, and update PROPOSED_COMPILATIONS.md without compiling")
    parser.add_argument("--dry-run", action="store_true", help="Preview curation, deduplication, 3-clip grouping, and schedule without modifying state or rendering")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON curation/status/schedule report")
    parser.add_argument("--compile-now", action="store_true", help="Immediately compile and evenly schedule all proposed 3-clip Shorts")
    parser.add_argument("--dry-run-schedule", type=int, default=None, metavar="N", help="Print simulated even-interval upload schedule for N Shorts and exit")
    parser.add_argument("--exclude", action="append", default=[], help="Exclude clip filename(s) into manual_review")
    parser.add_argument("--include", action="append", default=[], help="Force-include clip filename(s) into curated pool")
    parser.add_argument("--status", action="store_true", help="Display curator status and proposed 3-clip Shorts")
    parser.add_argument("--allow-while-playing", action="store_true", help="Run even if Quake Live is active")
    args = parser.parse_args(argv)

    yt = load_uploader_module()

    if args.dry_run_schedule is not None:
        existing_jobs = yt._get_pending_job_dirs()
        existing_max = max((float(j.get("scheduled_at") or 0.0) for _, _, j in existing_jobs), default=0.0)
        slots, iv = compute_even_schedule(
            args.dry_run_schedule,
            window_days=args.collection_days,
            existing_max_sched_ts=existing_max if existing_max > 0 else None,
        )
        if args.as_json:
            print(json.dumps({
                "tool": "shorts_curator",
                "version": VERSION,
                "num_shorts": args.dry_run_schedule,
                "window_days": float(args.collection_days),
                "interval_hours": round(iv / 3600.0, 2) if iv else 0.0,
                "slots_iso": [datetime.fromtimestamp(ts).astimezone().isoformat() for ts in slots],
            }, indent=2))
            return
        print(f"Dry-run even schedule for N={args.dry_run_schedule} Shorts over {args.collection_days:.0f} days: interval = {iv/3600.0:.2f} hours ({iv/86400.0:.2f} days)")
        for i, ts in enumerate(slots, 1):
            print(f"  #{i:02d} -> {datetime.fromtimestamp(ts).astimezone().strftime('%Y-%m-%d %I:%M %p %Z')}")
        return

    export_dir = discover_export_dir(args.export_dir)
    shorts_out_dir = Path(args.shorts_out_dir).expanduser().resolve()
    state_path = Path(args.state_file).expanduser().resolve()
    prop_md = shorts_out_dir / "PROPOSED_COMPILATIONS.md"

    if args.status and not args.dry_run and not args.exclude and not args.include and not args.init_start:
        state = load_state(state_path, args.collection_days)
        if args.as_json:
            print(json.dumps(build_curation_preview_report(state, export_dir, shorts_out_dir, yt, dry_run=True), indent=2))
        else:
            print_status(state, export_dir, shorts_out_dir, yt)
        return

    if not args.allow_while_playing and not args.status and not args.dry_run and is_game_running():
        print("[Curator] Quake Live is currently running — deferring curation/rendering to protect 250 FPS.", flush=True)
        return

    def _run_curation_body():
        state = load_state(state_path, args.collection_days, init_start_iso=args.init_start)
        state["collection_days"] = float(args.collection_days)
        state["clips_per_short"] = max(2, int(args.clips_per_short))

        excluded = set(state.get("excluded_clips") or [])
        included = set(state.get("included_clips") or [])
        for fn in args.exclude:
            excluded.add(Path(fn).name)
            included.discard(Path(fn).name)
        for fn in args.include:
            included.add(Path(fn).name)
            excluded.discard(Path(fn).name)
        state["excluded_clips"] = sorted(excluded)
        state["included_clips"] = sorted(included)

        config = yt.load_config()
        player_name = config.get("player_name", "Player")
        bgm_pool = ensure_bgm_pool(yt, state, allow_mutate=not args.dry_run)

        # Scan top-level *.mp4 in export_dir
        current_files = {}
        if export_dir.is_dir():
            for p in sorted(export_dir.glob("*.mp4")):
                low = p.name.lower()
                if "_short.mp4" in low or "montage" in low:
                    continue
                current_files[p.name] = p

        cached_clips = dict(state.get("clips") or {})
        # Drop stale entries for clips already moved to queued/uploaded or deleted
        cached_clips = {k: v for k, v in cached_clips.items() if k in current_files}

        newly_analyzed = 0
        for fname, cpath in current_files.items():
            st = cpath.stat()
            prev = cached_clips.get(fname)
            override_changed = (
                (fname in excluded and (not prev or prev.get("status") != "manual_review"))
                or (fname in included and (not prev or prev.get("status") != "curated"))
            )
            if (
                prev
                and prev.get("size") == st.st_size
                and prev.get("mtime") == round(st.st_mtime, 3)
                and not override_changed
            ):
                # Backfill fast content hash & perceptual hashes if upgrading from pre-v1.8.0 cached state
                if not prev.get("content_hash"):
                    try:
                        prev["content_hash"] = compute_clip_content_hash(cpath)
                    except OSError:
                        pass
                if prev.get("status") in ("curated", "duplicate") and not prev.get("perceptual_hashes"):
                    try:
                        prev["perceptual_hashes"] = compute_clip_perceptual_hash(
                            cpath, duration=float(prev.get("raw_dur") or 0.0) or None
                        )
                    except Exception:
                        pass
                continue
            if not args.as_json:
                print(f"[Curator] Analyzing {fname}...", flush=True)
            cached_clips[fname] = analyze_and_curate_clip(cpath, yt, player_name, excluded, included)
            newly_analyzed += 1

        state["clips"] = cached_clips
        curated_clips, duplicate_clips, pruned_dedup = apply_rolling_duplicate_guard(
            cached_clips,
            state.get("dedup_history") or [],
            included=included,
            window_days=args.dedup_window_days,
            max_hamming=args.dedup_hamming_threshold,
        )
        state["dedup_history"] = pruned_dedup
        manual_review_clips = sorted(
            [c for c in cached_clips.values() if c.get("status") == "manual_review"],
            key=lambda c: c["filename"],
        )

        proposals, holding_pool = propose_three_clip_shorts(
            curated_clips,
            clips_per_short=state["clips_per_short"],
            player_name=player_name,
            bgm_pool=bgm_pool,
            bgm_cursor=int(state.get("bgm_cursor", 0)),
        )
        state["proposed_shorts"] = proposals
        state["holding_pool"] = holding_pool
        state["duplicate_clips"] = duplicate_clips
        state["manual_review_clips"] = manual_review_clips
        state["last_curated_iso"] = datetime.now().astimezone().isoformat()

        if args.dry_run:
            report = build_curation_preview_report(state, export_dir, shorts_out_dir, yt, dry_run=True)
            if args.as_json:
                print(json.dumps(report, indent=2))
            else:
                print_status(state, export_dir, shorts_out_dir, yt)
            return

        write_json_atomic(state_path, state)
        write_proposition_markdown(prop_md, export_dir, state, yt)

        if newly_analyzed > 0:
            notify(
                "🎬 Arena Clips Curated",
                f"Analyzed {newly_analyzed} new clip(s).\nProposed 3-clip Shorts ready: {len(proposals)} | Holding: {len(holding_pool)} | Dupes: {len(duplicate_clips)} | Manual review: {len(manual_review_clips)}",
                expire_ms=5000,
            )

        # Phase 2: check 2-week auto-compile gate
        now = datetime.now().astimezone()
        target_dt = datetime.fromisoformat(state["auto_compile_after_iso"])
        should_compile = (not args.curate_only) and (args.compile_now or now >= target_dt)

        if should_compile and proposals:
            if not args.as_json:
                print(f"[Curator] 2-week window reached (or --compile-now): compiling {len(proposals)} three-clip Short(s)...", flush=True)
            scheduled = compile_and_schedule_proposals(
                proposals=proposals,
                export_dir=export_dir,
                shorts_out_dir=shorts_out_dir,
                state=state,
                yt=yt,
                player_name=player_name,
                window_days=float(state.get("collection_days", 14.0)),
            )
            if scheduled:
                used_names = {cn for s in scheduled for cn in s["clips"]}
                compiled_clip_records = [state["clips"][un] for un in used_names if un in state["clips"]]
                record_compiled_dedup_entries(state, compiled_clip_records, window_days=args.dedup_window_days)
                for un in used_names:
                    state["clips"].pop(un, None)

                state.setdefault("compiled_batches", []).append({
                    "compiled_iso": now.isoformat(),
                    "interval_hours": scheduled[0]["interval_hours"],
                    "shorts": scheduled,
                })
                # Advance to next 2-week collection cycle
                state["collection_started_iso"] = now.isoformat()
                state["auto_compile_after_iso"] = (now + timedelta(days=float(state.get("collection_days", 14.0)))).isoformat()

                # Refresh remaining proposals/holding/duplicate/manual lists & report
                rem_curated, rem_dupes, rem_hist = apply_rolling_duplicate_guard(
                    state["clips"],
                    state.get("dedup_history") or [],
                    included=included,
                    window_days=args.dedup_window_days,
                    max_hamming=args.dedup_hamming_threshold,
                )
                state["dedup_history"] = rem_hist
                rem_manual = sorted(
                    [c for c in state["clips"].values() if c.get("status") == "manual_review"],
                    key=lambda c: c["filename"],
                )
                rem_props, rem_hold = propose_three_clip_shorts(
                    rem_curated,
                    clips_per_short=state["clips_per_short"],
                    player_name=player_name,
                    bgm_pool=bgm_pool,
                    bgm_cursor=int(state.get("bgm_cursor", 0)),
                )
                state["proposed_shorts"] = rem_props
                state["holding_pool"] = rem_hold
                state["duplicate_clips"] = rem_dupes
                state["manual_review_clips"] = rem_manual
                write_json_atomic(state_path, state)
                write_proposition_markdown(prop_md, export_dir, state, yt)

                notify(
                    "🚀 3-Clip Shorts Auto-Scheduled!",
                    f"Built {len(scheduled)} three-clip Short(s) spaced every {scheduled[0]['interval_hours']:.1f}h.\nNext 2-week compilation cycle: {state['auto_compile_after_iso'][:10]}",
                    icon="dialog-ok",
                    expire_ms=8000,
                )

        if args.as_json:
            print(json.dumps(build_curation_preview_report(state, export_dir, shorts_out_dir, yt, dry_run=False), indent=2))
        else:
            print_status(state, export_dir, shorts_out_dir, yt)

    if args.dry_run:
        _run_curation_body()
        return

    lock_path = state_path.parent / ".curator.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as lock_fh:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("[Curator] Another curator instance is already running; exiting.", flush=True)
            return
        _run_curation_body()


if __name__ == "__main__":
    main()
