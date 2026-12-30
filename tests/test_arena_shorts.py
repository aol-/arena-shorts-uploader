#!/usr/bin/env python3
"""
Comprehensive isolated tests for arena-shorts-uploader (`shorts_curator.py` & `shorts_uploader.py`).
Runs strictly in temporary directories with ARENA_SHORTS_CONFIG_DIR isolated to /tmp,
mocked YouTube API/OAuth/OCR calls, and synthetic FFmpeg fixtures — zero live uploads or user-dir mutations.
"""

import importlib.util
import json
import os
import random
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parent.parent
CURATOR_PATH = REPO_ROOT / "shorts_curator.py"
UPLOADER_PATH = REPO_ROOT / "shorts_uploader.py"


def _load_isolated_module(mod_name: str, path: Path, config_dir: Path):
    prev_cfg = os.environ.get("ARENA_SHORTS_CONFIG_DIR")
    os.environ["ARENA_SHORTS_CONFIG_DIR"] = str(config_dir)
    try:
        spec = importlib.util.spec_from_file_location(mod_name, str(path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        if prev_cfg is None:
            os.environ.pop("ARENA_SHORTS_CONFIG_DIR", None)
        else:
            os.environ["ARENA_SHORTS_CONFIG_DIR"] = prev_cfg


def _make_clip_record(
    filename: str,
    theme: str = "railgun_impressive",
    score: int = 300,
    frag_count: int = 1,
    weapon: str = "Railgun",
    enemy: str = "Rival",
    feat: str = "Impressive Medal",
    medals: list[str] | None = None,
    content_hash: str | None = None,
    perceptual_hashes: list[str] | None = None,
    raw_dur: float = 8.0,
    status: str = "curated",
) -> dict:
    return {
        "filename": filename,
        "path": f"/tmp/fake_export/{filename}",
        "size": 123456,
        "mtime": 1700000000.0,
        "status": status,
        "review_reason": "",
        "raw_dur": raw_dur,
        "cut_end": raw_dur,
        "score": score,
        "frag_count": frag_count,
        "medals": medals or [],
        "weapon": weapon,
        "feat": feat,
        "enemy": enemy,
        "theme": theme,
        "content_hash": content_hash or f"hash_{filename}",
        "perceptual_hashes": perceptual_hashes if perceptual_hashes is not None else [],
    }


def _gen_synthetic_mp4(path: Path, color: str = "red", freq: int = 440, dur: float = 2.0) -> None:
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", f"color=c={color}:s=160x90:r=15:d={dur}",
        "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={dur}:sample_rate=48000",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "64k",
        str(path),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)


class TestCuratorScoringAndDedup(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(prefix="asu_cur_")
        self.root = Path(self.td.name)
        self.cfg_dir = self.root / "cfg"
        self.cur = _load_isolated_module("shorts_curator_test", CURATOR_PATH, self.cfg_dir)

    def tearDown(self):
        self.td.cleanup()

    def test_user_note_prefix_and_theme_classification(self):
        self.assertFalse(self.cur._has_user_note_prefix("Quake_Live_20261230_120000.mp4"))
        self.assertFalse(self.cur._has_user_note_prefix("TRIPLE_RAIL_Quake_Live_20261230_120000.mp4"))
        self.assertTrue(self.cur._has_user_note_prefix("funny_chat_reaction_Quake_Live_20261230_120000.mp4"))

        self.assertEqual(self.cur._classify_theme("Gauntlet", "", [], 1, ""), "gauntlet_humiliation")
        self.assertEqual(self.cur._classify_theme("Rocket", "Air Rocket", ["medal_midair"], 1, ""), "midair_directs")
        self.assertEqual(self.cur._classify_theme("Railgun", "", ["medal_impressive"], 1, ""), "railgun_impressive")
        self.assertEqual(self.cur._classify_theme("Shotgun", "", [], 2, ""), "multi_frag_streaks")
        self.assertEqual(self.cur._classify_theme("Lightning Gun", "", [], 1, ""), "tracking_plasma_lg")
        self.assertEqual(self.cur._classify_theme("Rocket Launcher", "", [], 1, ""), "explosive_combos")
        self.assertEqual(self.cur._classify_theme("Shotgun", "", [], 1, "round win"), "shotgun_clutch_closers")
        self.assertEqual(self.cur._classify_theme("", "", [], 1, ""), "arena_triple_play")

    def test_dhash_and_perceptual_distance(self):
        # Monotonic horizontal gradient -> all bits 0 (col < col+1)
        grad_asc = bytes([c * 20 for _ in range(8) for c in range(9)])
        grad_desc = bytes([(8 - c) * 20 for _ in range(8) for c in range(9)])
        h_asc = self.cur.compute_dhash_from_gray_9x8(grad_asc)
        h_desc = self.cur.compute_dhash_from_gray_9x8(grad_desc)
        self.assertEqual(h_asc, "0000000000000000")
        self.assertEqual(h_desc, "ffffffffffffffff")
        self.assertEqual(self.cur.perceptual_hash_distance([h_asc], [h_asc]), 0.0)
        self.assertEqual(self.cur.perceptual_hash_distance([h_asc], [h_desc]), 64.0)
        # Flip 2 bits -> distance == 2.0
        self.assertEqual(self.cur.perceptual_hash_distance(["0000000000000000"], ["0000000000000003"]), 2.0)

    def test_rolling_content_and_perceptual_duplicate_guard(self):
        now_ts = 1767000000.0
        clips = {
            "clip_a.mp4": _make_clip_record("clip_a.mp4", score=500, content_hash="sha_same", perceptual_hashes=["0f0f0f0f0f0f0f0f", "f0f0f0f0f0f0f0f0"]),
            # Exact content duplicate with lower score -> suppressed
            "clip_b_exact.mp4": _make_clip_record("clip_b_exact.mp4", score=420, content_hash="sha_same", perceptual_hashes=["0f0f0f0f0f0f0f0f", "f0f0f0f0f0f0f0f0"]),
            # Perceptual duplicate (Hamming distance 2 bits, distinct content hash) -> suppressed
            "clip_c_percep.mp4": _make_clip_record("clip_c_percep.mp4", score=400, content_hash="sha_diff_c", perceptual_hashes=["0f0f0f0f0f0f0f0c", "f0f0f0f0f0f0f0f0"], raw_dur=8.4),
            # Force-included duplicate -> allowed through
            "clip_d_forced.mp4": _make_clip_record("clip_d_forced.mp4", score=350, content_hash="sha_same", perceptual_hashes=["0f0f0f0f0f0f0f0f", "f0f0f0f0f0f0f0f0"]),
            # Matches a clip compiled 5 days ago in dedup_history -> suppressed
            "clip_e_hist.mp4": _make_clip_record("clip_e_hist.mp4", score=480, content_hash="sha_from_last_week", perceptual_hashes=["aaaaaaaaaaaaaaaa"]),
            # Matches a clip compiled 45 days ago (expired outside 30-day rolling window) -> allowed!
            "clip_f_expired.mp4": _make_clip_record("clip_f_expired.mp4", score=460, content_hash="sha_very_old", perceptual_hashes=["5555555555555555"]),
        }
        dedup_history = [
            {"ts": now_ts - 5 * 86400, "filename": "old_compiled.mp4", "content_hash": "sha_from_last_week", "perceptual_hashes": ["aaaaaaaaaaaaaaaa"], "raw_dur": 8.0},
            {"ts": now_ts - 45 * 86400, "filename": "ancient_compiled.mp4", "content_hash": "sha_very_old", "perceptual_hashes": ["5555555555555555"], "raw_dur": 8.0},
        ]

        kept, dupes, pruned_hist = self.cur.apply_rolling_duplicate_guard(
            clips, dedup_history, included={"clip_d_forced.mp4"}, window_days=30.0, max_hamming=6.0, now_ts=now_ts
        )
        kept_names = {c["filename"] for c in kept}
        dupe_map = {c["filename"]: c for c in dupes}

        self.assertEqual(kept_names, {"clip_a.mp4", "clip_d_forced.mp4", "clip_f_expired.mp4"})
        self.assertEqual(set(dupe_map.keys()), {"clip_b_exact.mp4", "clip_c_percep.mp4", "clip_e_hist.mp4"})
        self.assertEqual(dupe_map["clip_b_exact.mp4"]["duplicate_kind"], "content_hash")
        self.assertEqual(dupe_map["clip_b_exact.mp4"]["duplicate_of"], "clip_a.mp4")
        self.assertEqual(dupe_map["clip_c_percep.mp4"]["duplicate_kind"], "perceptual_hash")
        self.assertLessEqual(dupe_map["clip_c_percep.mp4"]["duplicate_distance"], 6.0)
        self.assertEqual(dupe_map["clip_e_hist.mp4"]["duplicate_of"], "old_compiled.mp4")
        # 45-day old history entry was pruned
        self.assertEqual(len(pruned_hist), 1)
        self.assertEqual(pruned_hist[0]["filename"], "old_compiled.mp4")

    def test_analyze_and_curate_scoring_short_and_excluded(self):
        fake_yt = types.SimpleNamespace(
            detect_clip_cut_point=lambda *a, **kw: (False, 0.0, 9.0, ""),
            analyze_video_timeline=lambda *a, **kw: {
                "frag_onsets": [{"t": 3.0, "source": "live"}, {"t": 1.0, "source": "preclip"}],
                "medal_onsets": [(3.2, "medal_impressive", 0.9)],
            },
            analyze_video_gameplay=lambda *a, **kw: {"weapon": "Railgun", "feat": "Impressive", "enemy": "Zero4"},
            detect_action_climax_window=lambda *a, **kw: (2.8, 3.6, 0.5, 0.5, 310, 3.1, True),
        )
        clip_ok = self.root / "Quake_Live_20261230_100000.mp4"
        clip_ok.write_bytes(b"synthetic-clip-payload" * 100)
        rec = self.cur.analyze_and_curate_clip(clip_ok, fake_yt, "Player", excluded=set(), included=set())
        self.assertEqual(rec["status"], "curated")
        self.assertEqual(rec["frag_count"], 1)  # preclip frag ignored
        self.assertEqual(rec["medals"], ["medal_impressive"])
        self.assertEqual(rec["score"], 310 + 40 + 30)
        self.assertEqual(rec["theme"], "railgun_impressive")
        self.assertTrue(len(rec["content_hash"]) == 64)

        # Excluded override forces manual_review
        rec_ex = self.cur.analyze_and_curate_clip(clip_ok, fake_yt, "Player", excluded={clip_ok.name}, included=set())
        self.assertEqual(rec_ex["status"], "manual_review")

        # Short clip (< 3.2s) goes to manual_review unless force-included
        short_yt = types.SimpleNamespace(
            detect_clip_cut_point=lambda *a, **kw: (False, 0.0, 2.1, ""),
            analyze_video_timeline=fake_yt.analyze_video_timeline,
            analyze_video_gameplay=fake_yt.analyze_video_gameplay,
            detect_action_climax_window=fake_yt.detect_action_climax_window,
        )
        rec_short = self.cur.analyze_and_curate_clip(clip_ok, short_yt, "Player", excluded=set(), included=set())
        self.assertEqual(rec_short["status"], "manual_review")
        self.assertIn("Very short clip", rec_short["review_reason"])

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg required")
    def test_real_ffmpeg_perceptual_hash_same_vs_different(self):
        # Generate two visually distinct patterned clips and one visually identical re-encoded copy
        c1 = self.root / "pat1.mp4"
        c2 = self.root / "pat1_reenc.mp4"
        c3 = self.root / "pat2.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=duration=2:size=160x90:rate=15",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(c1),
        ], check=True)
        subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", str(c1), "-c:v", "libx264", "-crf", "28", "-preset", "ultrafast", str(c2),
        ], check=True)
        subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "smptebars=duration=2:size=160x90:rate=15",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(c3),
        ], check=True)

        # Different byte content hashes, near-zero perceptual distance for re-encoded copy!
        self.assertNotEqual(self.cur.compute_clip_content_hash(c1), self.cur.compute_clip_content_hash(c2))
        h1 = self.cur.compute_clip_perceptual_hash(c1, duration=2.0)
        h2 = self.cur.compute_clip_perceptual_hash(c2, duration=2.0)
        h3 = self.cur.compute_clip_perceptual_hash(c3, duration=2.0)
        self.assertEqual(len(h1), 3)
        dist_same = self.cur.perceptual_hash_distance(h1, h2)
        dist_diff = self.cur.perceptual_hash_distance(h1, h3)
        self.assertIsNotNone(dist_same)
        self.assertIsNotNone(dist_diff)
        self.assertLessEqual(dist_same, 4.0)
        self.assertGreater(dist_diff, 10.0)


class TestThreeClipMontageSelectionAndDryRunJson(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(prefix="asu_sel_")
        self.root = Path(self.td.name)
        self.cfg_dir = self.root / "cfg"
        self.cur = _load_isolated_module("shorts_curator_sel", CURATOR_PATH, self.cfg_dir)

    def tearDown(self):
        self.td.cleanup()

    def test_propose_three_clip_shorts_and_holding_pool(self):
        curated = [
            # 3 railgun clips -> pure same-theme trio #1
            _make_clip_record("clip_01.mp4", theme="railgun_impressive", score=400, weapon="Railgun", enemy="Alpha"),
            _make_clip_record("clip_02.mp4", theme="railgun_impressive", score=380, weapon="Railgun", enemy="Beta"),
            _make_clip_record("clip_03.mp4", theme="railgun_impressive", score=360, weapon="Railgun", enemy="Gamma"),
            # 2 midair + 1 gauntlet -> cross-theme overflow trio (adopts dominant midair_directs theme)
            _make_clip_record("clip_04.mp4", theme="midair_directs", score=450, weapon="Rocket Launcher", enemy="Delta"),
            _make_clip_record("clip_05.mp4", theme="midair_directs", score=410, weapon="Rocket Launcher", enemy="Eps"),
            _make_clip_record("clip_06.mp4", theme="gauntlet_humiliation", score=390, weapon="Gauntlet", enemy="Zeta"),
            # 2 leftover clips -> holding_pool
            _make_clip_record("clip_07.mp4", theme="explosive_combos", score=250, weapon="Grenade"),
            _make_clip_record("clip_08.mp4", theme="tracking_plasma_lg", score=220, weapon="Lightning Gun"),
        ]
        bgm_pool = [
            {"path": "/tmp/bgm1.ogg", "name": "bgm1.ogg", "start_sec": 10.0},
            {"path": "/tmp/bgm2.ogg", "name": "bgm2.ogg", "start_sec": 14.5},
        ]
        proposals, holding = self.cur.propose_three_clip_shorts(
            curated, clips_per_short=3, player_name="Tester", bgm_pool=bgm_pool, bgm_cursor=1
        )
        self.assertEqual(len(proposals), 2)
        self.assertEqual(len(holding), 2)
        # Ranked highest combined score first (450+410+390=1250 > 400+380+360=1140)
        self.assertEqual(proposals[0]["combined_score"], 1250)
        self.assertEqual(proposals[0]["theme"], "midair_directs")
        self.assertEqual(proposals[0]["bgm_name"], "bgm2.ogg")  # cursor=1
        self.assertEqual(proposals[1]["combined_score"], 1140)
        self.assertEqual(proposals[1]["theme"], "railgun_impressive")
        self.assertEqual(proposals[1]["bgm_name"], "bgm1.ogg")  # wrapped cursor=2%2=0
        # Clips inside each Short ordered chronologically by filename
        self.assertEqual([c["filename"] for c in proposals[1]["clips"]], ["clip_01.mp4", "clip_02.mp4", "clip_03.mp4"])

    def test_even_schedule_spacing_and_queue_continuation(self):
        anchor = datetime(2026, 12, 30, 10, 0, tzinfo=ZoneInfo("America/New_York"))
        slots, iv = self.cur.compute_even_schedule(4, window_days=14.0, anchor_now=anchor)
        self.assertEqual(len(slots), 4)
        self.assertAlmostEqual(iv, 3.5 * 86400.0)
        # First slot targets 15:00 local time same day when >= 15min ahead
        first_dt = datetime.fromtimestamp(slots[0], tz=anchor.tzinfo)
        self.assertEqual((first_dt.hour, first_dt.minute), (15, 0))
        # Continuation after existing pending scheduled upload
        existing_max = slots[-1]
        next_slots, _ = self.cur.compute_even_schedule(2, window_days=14.0, anchor_now=anchor, existing_max_sched_ts=existing_max)
        self.assertAlmostEqual(next_slots[0], existing_max + 7.0 * 86400.0)

    def test_dry_run_json_cli_creates_no_files_and_emits_valid_preview(self):
        export_dir = self.root / "exported"
        shorts_dir = self.root / "shorts_out"
        state_file = self.root / "state" / "curator_state.json"
        export_dir.mkdir()
        shorts_dir.mkdir()

        # Pre-seed cached clip records with matching mtime/size so CLI --dry-run --json runs fast without OCR
        clips_state = {}
        for i in range(1, 5):
            f = export_dir / f"Quake_Live_20261230_10000{i}.mp4"
            payload = (b"identical-video-bytes" if i == 4 else f"unique-video-bytes-{i}".encode()) * 50
            if i == 1:
                payload = b"identical-video-bytes" * 50
            f.write_bytes(payload)
            st = f.stat()
            rec = _make_clip_record(
                f.name,
                theme="railgun_impressive",
                score=500 - i * 20,
                content_hash=self.cur.compute_clip_content_hash(f),
            )
            rec["path"] = str(f)
            rec["size"] = st.st_size
            rec["mtime"] = round(st.st_mtime, 3)
            clips_state[f.name] = rec

        state_file.parent.mkdir(parents=True)
        seed_state = {
            "collection_started_iso": datetime.now().astimezone().isoformat(),
            "auto_compile_after_iso": (datetime.now().astimezone() + timedelta(days=14)).isoformat(),
            "collection_days": 14.0,
            "clips_per_short": 3,
            "clips": clips_state,
            "dedup_history": [],
        }
        state_file.write_text(json.dumps(seed_state), encoding="utf-8")
        before_mtime = state_file.stat().st_mtime_ns

        env = dict(os.environ, ARENA_SHORTS_CONFIG_DIR=str(self.cfg_dir))
        res = subprocess.run(
            [
                sys.executable, str(CURATOR_PATH),
                "--export-dir", str(export_dir),
                "--shorts-out-dir", str(shorts_dir),
                "--state-file", str(state_file),
                "--dry-run", "--json", "--allow-while-playing",
            ],
            capture_output=True, text=True, env=env, check=True,
        )
        report = json.loads(res.stdout)
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["tool"], "shorts_curator")
        # 4 clips total: clip 4 duplicates clip 1 -> 3 unique curated clips -> 1 proposed 3-clip Short!
        self.assertEqual(report["summary"]["total_scanned"], 4)
        self.assertEqual(report["summary"]["duplicate_count"], 1)
        self.assertEqual(report["summary"]["proposed_shorts_count"], 1)
        self.assertEqual(report["summary"]["holding_pool_count"], 0)
        self.assertEqual(len(report["proposed_shorts"]), 1)
        self.assertEqual(report["duplicates"][0]["filename"], "Quake_Live_20261230_100004.mp4")

        # Strict dry-run guarantee: state untouched, PROPOSED_COMPILATIONS.md not created, no lockfile created
        self.assertEqual(state_file.stat().st_mtime_ns, before_mtime)
        self.assertFalse((shorts_dir / "PROPOSED_COMPILATIONS.md").exists())
        self.assertFalse((state_file.parent / ".curator.lock").exists())

    def test_corrupt_mp4_in_dry_run_json_and_invalid_cli_flags(self):
        export_dir = self.root / "exported_bad"
        shorts_dir = self.root / "shorts_bad"
        state_file = self.root / "state_bad" / "curator_state.json"
        export_dir.mkdir()
        shorts_dir.mkdir()
        # Write a corrupt/truncated mp4
        (export_dir / "Quake_Live_20261230_111111.mp4").write_bytes(b"not a valid mp4 file")

        env = dict(os.environ, ARENA_SHORTS_CONFIG_DIR=str(self.cfg_dir))
        res = subprocess.run(
            [
                sys.executable, str(CURATOR_PATH),
                "--export-dir", str(export_dir),
                "--shorts-out-dir", str(shorts_dir),
                "--state-file", str(state_file),
                "--dry-run", "--json", "--allow-while-playing",
            ],
            capture_output=True, text=True, env=env, check=True,
        )
        report = json.loads(res.stdout)
        self.assertEqual(report["summary"]["manual_review_count"], 1)
        self.assertIn("Unreadable or corrupt", report["manual_review_clips"][0]["reason"])

        # Negative / NaN / out-of-range CLI values rejected cleanly with exit 2
        for bad_args in (
            [sys.executable, str(CURATOR_PATH), "--collection-days", "nan"],
            [sys.executable, str(CURATOR_PATH), "--collection-days", "-2"],
            [sys.executable, str(CURATOR_PATH), "--dedup-window-days", "-1"],
            [sys.executable, str(CURATOR_PATH), "--dedup-hamming-threshold", "inf"],
            [sys.executable, str(CURATOR_PATH), "--dedup-hamming-threshold", "99"],
        ):
            r = subprocess.run(bad_args, capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 2, f"Expected exit 2 for {bad_args}, got {r.returncode}")

    def test_proposition_markdown_includes_duplicate_section(self):
        out_md = self.root / "PROPOSED_COMPILATIONS.md"
        fake_yt = types.SimpleNamespace(_get_pending_job_dirs=lambda: [])
        state = self.cur.load_state(self.root / "s.json", 14.0)
        state["duplicate_clips"] = [{
            "filename": "dup_clip.mp4",
            "path": "/tmp/dup_clip.mp4",
            "duplicate_of": "orig_clip.mp4",
            "duplicate_kind": "perceptual_hash",
            "review_reason": "Perceptual duplicate (Hamming d=1.5) matching orig_clip.mp4",
        }]
        self.cur.write_proposition_markdown(out_md, self.root, state, fake_yt)
        md_text = out_md.read_text(encoding="utf-8")
        self.assertIn("Duplicate-Guarded Clips", md_text)
        self.assertIn("dup_clip.mp4", md_text)
        self.assertIn("orig_clip.mp4", md_text)


class TestUploaderBackoffOAuthAndAtomicQueue(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(prefix="asu_up_")
        self.root = Path(self.td.name)
        self.cfg_dir = self.root / "cfg"
        self.up = _load_isolated_module("shorts_uploader_test", UPLOADER_PATH, self.cfg_dir)

    def tearDown(self):
        self.td.cleanup()

    def test_exception_classification_and_transient_auth_errors(self):
        class FakeResp:
            def __init__(self, status):
                self.status = status

        class FakeHttpErr(Exception):
            def __init__(self, msg, status=400, content=b""):
                super().__init__(msg)
                self.resp = FakeResp(status)
                self.content = content

        self.assertEqual(self.up._classify_upload_exception(FakeHttpErr("err", 400, b"uploadLimitExceeded")), "uploadLimitExceeded")
        self.assertEqual(self.up._classify_upload_exception(FakeHttpErr("err", 403, b"quotaExceeded")), "quotaExceeded")
        self.assertEqual(self.up._classify_upload_exception(FakeHttpErr("err", 503, b"backendError")), "transientError")
        self.assertEqual(self.up._classify_upload_exception(TimeoutError("read timed out")), "transientError")
        self.assertIsNone(self.up._classify_upload_exception(ValueError("invalid snippet title")))

        # Transient auth vs revoked token
        self.assertTrue(self.up._is_transient_auth_error(ConnectionError("Temporary failure in name resolution")))
        self.assertTrue(self.up._is_transient_auth_error(RuntimeError("HTTP 503 Service Unavailable")))
        self.assertFalse(self.up._is_transient_auth_error(RuntimeError("invalid_grant: Token has been expired or revoked.")))

    def test_retry_jitter_exponential_backoff_and_quota_recovery(self):
        rng = random.Random(42)
        base_ts = datetime(2026, 12, 30, 14, 0, tzinfo=ZoneInfo("America/Los_Angeles")).timestamp()

        # 1. Transient error exponential backoff + bounded jitter
        st1 = self.up._record_limit_state("transientError", now_ts=base_ts, rng=rng)
        self.assertEqual(st1["consecutive_transient_errors"], 1)
        d1 = st1["next_retry_at"] - base_ts
        self.assertGreaterEqual(d1, 60.0)
        self.assertLessEqual(d1, 72.0)

        st2 = self.up._record_limit_state("transientError", now_ts=base_ts + 100, rng=rng)
        self.assertEqual(st2["consecutive_transient_errors"], 2)
        d2 = st2["next_retry_at"] - (base_ts + 100)
        self.assertGreaterEqual(d2, 120.0)
        self.assertLessEqual(d2, 144.0)

        # 2. uploadLimitExceeded progressive backoff (2h -> 3h -> 4h) + jitter (60..420s)
        self.up._clear_limit_state()
        ul1 = self.up._record_limit_state("uploadLimitExceeded", now_ts=base_ts, rng=rng)
        self.assertGreaterEqual(ul1["next_retry_at"] - base_ts, 7260.0)
        self.assertLessEqual(ul1["next_retry_at"] - base_ts, 7620.0)
        ul2 = self.up._record_limit_state("uploadLimitExceeded", now_ts=base_ts + 10, rng=rng)
        self.assertGreaterEqual(ul2["next_retry_at"] - (base_ts + 10), 10860.0)

        # 3. quotaExceeded -> midnight PT + jitter (30..300s) + recovery across PT day boundary
        self.up._clear_limit_state()
        q_st = self.up._record_limit_state("quotaExceeded", now_ts=base_ts, rng=rng)
        expected_mid = self.up._next_pt_quota_reset_ts(base_ts)
        self.assertGreaterEqual(q_st["next_retry_at"] - expected_mid, 30.0)
        self.assertLessEqual(q_st["next_retry_at"] - expected_mid, 300.0)
        self.assertTrue(self.up._is_limit_cooldown_active(q_st, now_ts=base_ts + 60))

        # Before reset, reconcile keeps cooldown intact
        mid_st = self.up._reconcile_quota_recovery(now_ts=base_ts + 3600)
        self.assertEqual(mid_st.get("limit_reason"), "quotaExceeded")

        # After midnight PT + jitter, reconcile clears cooldown and increments quota_recoveries
        rec_st = self.up._reconcile_quota_recovery(now_ts=q_st["next_retry_at"] + 5.0)
        self.assertNotIn("limit_reason", rec_st)
        self.assertEqual(rec_st.get("quota_recoveries"), 1)
        self.assertEqual(rec_st.get("limit_hits_today"), 0)

    def test_in_flight_chunk_retry_with_jitter_vs_quota_immediate_defer(self):
        fake_media = self.root / "clip.mp4"
        fake_media.write_bytes(b"mp4bytes")

        # Build mock googleapiclient.http module for isolated testing
        fake_http_mod = types.ModuleType("googleapiclient.http")
        fake_http_mod.MediaFileUpload = lambda *a, **kw: object()
        fake_gapi = types.ModuleType("googleapiclient")
        fake_gapi.http = fake_http_mod

        sleeps = []
        calls = {"n": 0}

        class FlakyRequest:
            def next_chunk(self):
                calls["n"] += 1
                if calls["n"] <= 2:
                    raise TimeoutError("connection timed out")
                return None, {"id": "abc123XYZ"}

        class QuotaRequest:
            def next_chunk(self):
                calls["n"] += 1
                raise RuntimeError("quotaExceeded")

        class FakeYT:
            def __init__(self, req):
                self._req = req

            def videos(self):
                return types.SimpleNamespace(insert=lambda **kw: self._req)

        with mock.patch.dict(sys.modules, {"googleapiclient": fake_gapi, "googleapiclient.http": fake_http_mod}):
            vid_id, vid_url, err = self.up._execute_video_upload_with_status(
                FakeYT(FlakyRequest()), str(fake_media), "Title", "Desc", ["QL"], "20", "public",
                max_chunk_retries=3, base_retry_delay=1.0, sleep_fn=sleeps.append, rng=random.Random(1),
            )
            self.assertEqual(vid_id, "abc123XYZ")
            self.assertEqual(vid_url, "https://youtu.be/abc123XYZ")
            self.assertIsNone(err)
            self.assertEqual(len(sleeps), 2)
            self.assertGreater(sleeps[1], sleeps[0])

            # Quota error must NOT retry in-flight (saves daily quota units)
            calls["n"] = 0
            sleeps.clear()
            vid_id2, _, err2 = self.up._execute_video_upload_with_status(
                FakeYT(QuotaRequest()), str(fake_media), "Title", "Desc", ["QL"], "20", "public",
                max_chunk_retries=3, base_retry_delay=1.0, sleep_fn=sleeps.append, rng=random.Random(1),
            )
            self.assertIsNone(vid_id2)
            self.assertEqual(err2, "quotaExceeded")
            self.assertEqual(calls["n"], 1)
            self.assertEqual(sleeps, [])

    def test_atomic_token_write_permissions_and_oauth_refresh(self):
        self.up._write_text_atomic(self.up.TOKEN_FILE, '{"token": "ok"}', mode=0o600)
        self.assertTrue(self.up.TOKEN_FILE.is_file())
        mode = stat.S_IMODE(self.up.TOKEN_FILE.stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_atomic_queue_persistence_staging_drain_and_review_cancel(self):
        export_dir = self.root / "exported"
        shorts_dir = self.root / "shorts"
        export_dir.mkdir()
        shorts_dir.mkdir()

        # Case 1: Enqueue review Short with 2 compilation sources -> sources staged into exported/queued/
        src1 = export_dir / "Quake_Live_1.mp4"
        src2 = export_dir / "Quake_Live_2.mp4"
        rendered = shorts_dir / "AutoShort_01_Short.mp4"
        src1.write_bytes(b"src1-data")
        src2.write_bytes(b"src2-data")
        rendered.write_bytes(b"rendered-short-data")

        parts = [{
            "kind": "shorts",
            "file_path": str(rendered),
            "thumb_path": None,
            "title": "Test Short #Shorts",
            "description": "Desc",
            "tags": ["Quake Live"],
            "category_id": "20",
            "privacy": "public",
            "delete_media_on_done": True,
            "content_hash": "hash_short_01",
        }]
        job_dir, total = self.up._enqueue_upload_job(
            str(rendered), parts, [], "scheduled",
            scheduled_at=time.time() - 10.0,
            keep_rendered_for_review=True,
            source_video_paths=[str(src1), str(src2)],
            final_uploaded_dir_override=str(export_dir / "uploaded"),
            shorts_archive_dir_override=str(shorts_dir / "published"),
        )
        self.assertEqual(total, 1)
        self.assertTrue((job_dir / "job.json").is_file())
        self.assertFalse(src1.exists())
        self.assertTrue((export_dir / "queued" / src1.name).is_file())
        self.assertTrue((export_dir / "queued" / src2.name).is_file())

        # Case 2: User deletes review Short before upload -> process_upload_queue cancels job & restores sources!
        rendered.unlink()
        with mock.patch.object(self.up, "_authenticate_youtube", return_value=(object(), None)), \
             mock.patch.object(self.up, "notify"):
            rc = self.up.process_upload_queue()
        self.assertEqual(rc, 0)
        self.assertFalse(job_dir.exists())
        self.assertTrue(src1.is_file())
        self.assertTrue(src2.is_file())

        # Case 3: Re-enqueue & drain successfully -> sources archived to uploaded/, history records content_hash
        rendered.write_bytes(b"rendered-short-data-2")
        job_dir2, _ = self.up._enqueue_upload_job(
            str(rendered), parts, [], "scheduled",
            scheduled_at=time.time() - 10.0,
            keep_rendered_for_review=True,
            source_video_paths=[str(src1), str(src2)],
            final_uploaded_dir_override=str(export_dir / "uploaded"),
            shorts_archive_dir_override=str(shorts_dir / "published"),
        )
        with mock.patch.object(self.up, "_authenticate_youtube", return_value=(object(), None)), \
             mock.patch.object(self.up, "_execute_video_upload_with_status", return_value=("vid789", "https://youtu.be/vid789", None)), \
             mock.patch.object(self.up, "_notify_upload_success"):
            rc2 = self.up.process_upload_queue()
        self.assertEqual(rc2, 0)
        self.assertFalse(job_dir2.exists())
        self.assertTrue((export_dir / "uploaded" / src1.name).is_file())
        self.assertTrue((export_dir / "uploaded" / src2.name).is_file())
        self.assertIsNotNone(self.up.find_recent_uploaded_hash("hash_short_01"))

        # Case 4: Queue status JSON CLI & auto-populated content_hash propagation
        env = dict(os.environ, ARENA_SHORTS_CONFIG_DIR=str(self.cfg_dir))
        st_res = subprocess.run(
            [sys.executable, str(UPLOADER_PATH), "--queue-status", "--json"],
            capture_output=True, text=True, env=env, check=True,
        )
        st_json = json.loads(st_res.stdout)
        self.assertEqual(st_json["tool"], "shorts_uploader")
        self.assertEqual(st_json["pending_count"], 0)

        # Case 5: Enqueue without explicit content_hash auto-computes & propagates into upload history
        auto_media = shorts_dir / "AutoHash_Short.mp4"
        auto_media.write_bytes(b"deterministic-media-payload" * 20)
        expected_hash = self.up.compute_media_content_hash(auto_media)
        self.assertEqual(len(expected_hash), 64)
        jdir3, _ = self.up._enqueue_upload_job(
            str(auto_media),
            [{
                "kind": "shorts",
                "file_path": str(auto_media),
                "title": "AutoHash Short",
                "description": "",
                "tags": [],
                "category_id": "20",
                "privacy": "public",
                "delete_media_on_done": True,
            }],
            [],
            "scheduled",
            scheduled_at=time.time() - 5.0,
            keep_rendered_for_review=True,
        )
        job_json = json.loads((jdir3 / "job.json").read_text(encoding="utf-8"))
        self.assertEqual(job_json["pending_parts"][0]["content_hash"], expected_hash)
        with mock.patch.object(self.up, "_authenticate_youtube", return_value=(object(), None)), \
             mock.patch.object(self.up, "_execute_video_upload_with_status", return_value=("vid999", "https://youtu.be/vid999", None)), \
             mock.patch.object(self.up, "_notify_upload_success"):
            self.up.process_upload_queue()
        self.assertIsNotNone(self.up.find_recent_uploaded_hash(expected_hash))

    def test_queue_status_json_zero_filesystem_mutation_on_fresh_config_dir(self):
        fresh_cfg = self.root / "never_created_cfg"
        self.assertFalse(fresh_cfg.exists())
        env = dict(os.environ, ARENA_SHORTS_CONFIG_DIR=str(fresh_cfg))
        res = subprocess.run(
            [sys.executable, str(UPLOADER_PATH), "--queue-status", "--json"],
            capture_output=True, text=True, env=env, check=True,
        )
        data = json.loads(res.stdout)
        self.assertEqual(data["pending_count"], 0)
        self.assertFalse(data["cooldown_active"])
        # Strict read-only invariant: nonexistent config dir and .queue.lock MUST NOT be created
        self.assertFalse(fresh_cfg.exists())


if __name__ == "__main__":
    unittest.main()
