#!/usr/bin/env python3
from __future__ import annotations
import os
import sys
import re
import json
import time
import fcntl
import hashlib
import random
import shutil
import subprocess
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from collections import Counter
from zoneinfo import ZoneInfo

# Ensure site-packages with cv2, rapidocr_onnxruntime, etc. are available
dictate_site = os.path.expanduser("~/.local/share/dictate-env/lib/python3.14/site-packages")
if os.path.exists(dictate_site) and dictate_site not in sys.path:
    sys.path.insert(0, dictate_site)

# Limit OCR / ONNX / OpenMP thread explosion to keep system smooth
os.environ.setdefault("OMP_NUM_THREADS", "4")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "4")
os.environ.setdefault("MKL_NUM_THREADS", "4")
os.environ.setdefault("VECLIB_MAXIMUM_THREADS", "4")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "4")

VERSION = "1.8.0"

# Google API imports (loaded lazily if credentials present)
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube"
]

CONFIG_DIR = Path(os.environ.get("ARENA_SHORTS_CONFIG_DIR", str(Path.home() / ".config/youtube-upload"))).expanduser()
TOKEN_FILE = CONFIG_DIR / "token.json"
CLIENT_SECRETS_FILE = CONFIG_DIR / "client_secrets.json"
CONFIG_FILE = CONFIG_DIR / "config.json"
OVERRIDES_FILE = CONFIG_DIR / "clip_overrides.json"
QUEUE_DIR = CONFIG_DIR / "queue"
QUEUE_STATE_FILE = QUEUE_DIR / "state.json"
QUEUE_LOCK_FILE = CONFIG_DIR / ".queue.lock"
QUEUE_WORKER_LOCK_FILE = CONFIG_DIR / ".queue_worker.lock"
UPLOAD_HISTORY_FILE = CONFIG_DIR / "upload_history.json"
QUEUE_LOG_FILE = CONFIG_DIR / "queue.log"
PT_TZ = ZoneInfo("America/Los_Angeles")
RETRYABLE_UPLOAD_ERRORS = {"uploadLimitExceeded", "quotaExceeded", "transientError"}

TEMPLATES_WITH_ENEMY_AND_WEAPON = [
    "SICK {weapon} PLAY! ⚡💀 {player} vs {enemy}",
    "CLUTCH {weapon} FRAG! 🚀💥 {player} vs {enemy}",
    "INSANE {weapon} PREDICTION! 🎯🧠 {player} vs {enemy}",
    "POINT-BLANK {weapon} ELIMINATION! 💥🔥 {player} vs {enemy}",
    "CLEAN {weapon} DUEL WIN! 🎯⚡ {player} vs {enemy}",
    "NASTY {weapon} FLICK! 🚀💀 {player} vs {enemy}",
    "200 IQ {weapon} OUTPLAY! 🧠💥 {player} vs {enemy}",
    "GOD-TIER {weapon} HIT! 🎯🔥 {player} vs {enemy}"
]

TEMPLATES_WITH_ENEMY_ONLY = [
    "CLUTCH ARENA DUEL! 💀🔥 {player} vs {enemy}",
    "INSANE ROUND-ENDING FRAG! 🚀💥 {player} vs {enemy}",
    "CLEAN CLAN ARENA ELIMINATION! 🎯💀 {player} vs {enemy}",
    "UNREAL ARENA OUTPLAY! 🔥⚡ {player} vs {enemy}"
]

TEMPLATES_WITH_WEAPON_ONLY = [
    "DISGUSTING {weapon} FRAG! 🚀💥 {player}",
    "GOD-TIER {weapon} FLICK! 🎯🔥 {player}",
    "MELTING OPPONENTS WITH {weapon}! ⚡💀 {player}",
    "CLEANEST {weapon} SHOT! 💥🔥 {player}",
    "PURE FILTH WITH THE {weapon}! 🎯💀 {player}",
    "INSANE {weapon} PREDICTION! 🚀🔥 {player}"
]

TEMPLATES_TWO_FRAGS_GENERIC = [
    "DOUBLE FRAG! 💀⚡ {player} vs {enemy}",
    "2 FRAGS! 💀🔥 {player} vs {enemy}",
    "TWO DOWN! 🚀💥 {player} vs {enemy}",
    "NASTY DOUBLE FRAG! 💀⚡ {player} vs {enemy}",
    "CLEAN 2-FRAG HIGHLIGHT! 🎯💀 {player} vs {enemy}"
]

TEMPLATES_SPECIAL_FEATS = {
    "Impressive Medal": [
        "IMPRESSIVE MEDAL VIA CONSECUTIVE RAILS! 🎯⚡ {player} vs {enemy}",
        "IMPRESSIVE! BACK-TO-BACK RAILGUN HITS! 🎯💀 {player} vs {enemy}",
        "GOD-TIER RAIL ACCURACY! IMPRESSIVE MEDAL ⚡🎯 {player} vs {enemy}"
    ],
    "Two Frags in Two Seconds": [
        "TWO FRAGS IN TWO SECONDS! 💀⚡ {player} vs {enemy}",
        "2 FRAGS IN 2 SECONDS! 💀🔥 {player} vs {enemy}",
        "EXCELLENT AWARD! 2 FRAGS IN 2 SECONDS 💀⚡ {player} vs {enemy}"
    ],
    "Excellent Medal": [
        "EXCELLENT MEDAL! 2 FAST FRAGS 💀⚡ {player} vs {enemy}",
        "2 FRAGS IN 2 SECONDS! 💀🔥 {player} vs {enemy}"
    ],
    "Round-Ending Telefrag": [
        "ROUND-ENDING TELEFRAG! 🌀🏆 {player} vs {enemy}",
        "CLUTCH ROUND-ENDING TELEFRAG! 🌀🔥 {player} vs {enemy}",
        "INSANE ROUND-ENDING TELEFRAG! 🌀💀 {player} vs {enemy}"
    ],
    "Telefrag": [
        "DISGUSTING TELEFRAG! 🌀💀 {player} vs {enemy}",
        "WRONG PLACE, WRONG TIME TELEFRAG! 🌀💥 {player} vs {enemy}",
        "UNREAL TIMING TELEFRAG! 🌀⚡ {player} vs {enemy}"
    ],
    "Round-Ending Frag": [
        "CLUTCH ROUND-ENDING FRAG! 🏆🔥 {player} vs {enemy}",
        "SEALING THE ROUND VICTORY! 💥🏆 {player} vs {enemy}",
        "ROUND-ENDING CLUTCH! 🎯🏆 {player} vs {enemy}"
    ],
    "Back-to-Back Double Rails": [
        "BACK-TO-BACK DOUBLE RAILS! 🎯💥 {player} vs {enemy}",
        "4 SHOTS, 6 RAILS! UNREAL COLLATERALS 💀🔥 {player} vs {enemy}",
        "DOUBLE COLLATERAL RAILGUN STREAK! 🎯⚡ {player} vs {enemy}"
    ],
    "3 Rails in a Row": [
        "3 RAILS IN A ROW! SURGICAL ACCURACY 🎯⚡ {player} vs {enemy}",
        "3 RAILS IN A ROW & HEADSHOT FINISH! 🎯💀 {player} vs {enemy}",
        "GOD-TIER ACCURACY! 3 RAILS IN A ROW 🎯🔥 {player} vs {enemy}"
    ],
    "Double Rail / Collateral": [
        "DOUBLE RAIL COLLATERAL! 🎯💥 {player} vs {enemy}",
        "ONE SHOT, TWO KILLS! DOUBLE RAIL 💀⚡ {player} vs {enemy}",
        "PIERCING DOUBLE RAIL! 🎯🔥 {player} vs {enemy}"
    ],
    "Air Rocket / Direct": [
        "MIDAIR AIR-ROCKET PREDICTION! 🚀🎯 {player} vs {enemy}",
        "DELETED OUT OF THE SKY! AIR ROCKET 🚀💥 {player} vs {enemy}",
        "MIDAIR DIRECT HIT! 🚀🔥 {player} vs {enemy}"
    ],
    "Midair Railgun": [
        "MIDAIR RAIL FLICK! SNIPED OUT OF THE SKY 🎯⚡ {player} vs {enemy}",
        "SKEET SHOOTING MIDAIR RAIL! 🎯💀 {player} vs {enemy}"
    ],
    "Headshot Kill": [
        "HEADSHOT KILL! PINPOINT PRECISION 🎯💀 {player} vs {enemy}",
        "CLEAN HEADSHOT FINISH! 🎯⚡ {player} vs {enemy}"
    ],
    "First Frag": [
        "FIRST FRAG! INSTANT OPENING ELIMINATION ⚡💀 {player} vs {enemy}",
        "LIGHTNING-FAST FIRST FRAG! 🔥🎯 {player} vs {enemy}"
    ],
    "Perforated / Collateral": [
        "PERFORATED! PIERCING COLLATERAL RAIL 🎯💥 {player} vs {enemy}",
        "SHREDDED THROUGH THE TARGET! PERFORATED 💀⚡ {player} vs {enemy}"
    ],
    "Combo Kill": [
        "CLEAN COMBO KILL! MULTI-WEAPON FINISH 💥⚡ {player} vs {enemy}",
        "DEVASTATING WEAPON COMBO! 🔥🎯 {player} vs {enemy}"
    ],
    "Rampage": [
        "RAMPAGE! UNSTOPPABLE FRAG STREAK 🔥💀 {player} vs {enemy}",
        "ON A RAMPAGE IN ARENA! ⚡🔥 {player} vs {enemy}"
    ],
    "Revenge Frag": [
        "SWEET REVENGE FRAG! PAYBACK DELIVERED 💀🔥 {player} vs {enemy}",
        "INSTANT REVENGE ELIMINATION! ⚡🎯 {player} vs {enemy}"
    ],
    "Accuracy Medal": [
        "ACCURACY MEDAL! SURGICAL PRECISION 🎯⚡ {player} vs {enemy}",
        "PINPOINT ACCURACY! LASER AIM 🎯🔥 {player} vs {enemy}"
    ],
    "Double Frag": [
        "DOUBLE FRAG! TWO DOWN IN CLAN ARENA 💀⚡ {player} vs {enemy}",
        "BACK-TO-BACK ELIMINATIONS! DOUBLE FRAG 🔥💀 {player} vs {enemy}"
    ],
    "400 Damage Grenade": [
        "400 DAMAGE NADE! (100x4 AT ONCE) 😱🤯 {player} vs {enemy}",
        "MASSIVE 400 DMG QUAD-HIT GRENADE! 💥🤯 {player}"
    ],
    "2 Direct Rockets": [
        "2 DIRECT ROCKETS TO THE FACE! 🚀💥 {player} vs {enemy}",
        "DOUBLE DIRECT ROCKET ELIMINATION! 🚀💀 {player} vs {enemy}"
    ],
    "Clutch / Wipeout": [
        "1vX CLAN ARENA CLUTCH! UNREAL WIPEOUT 💀🔥 {player} vs {enemy}",
        "IMPOSSIBLE CLAN ARENA CLUTCH! 🚀🎯 {player} vs {enemy}"
    ],
    "Clutch Duel / Death": [
        "INTENSE ARENA DUEL! 💀🔥 {player} vs {enemy}",
        "CHAOTIC CLAN ARENA EXCHANGE! 💥⚡ {player} vs {enemy}"
    ]
}

TEMPLATES_GENERAL = [
    "{player} GOES FULL BEAST MODE IN CLAN ARENA! 🔥💀 [Quake Live 1440p]",
    "{player} WITH THE UNREAL FRAG HIGHLIGHT! 🚀🎯 (Quake Live)",
    "THE FASTEST SHOTS IN THE LOBBY! {player} QUAKE LIVE CLUTCH 💥⚡",
    "{player} SHOWS NO MERCY! INSANE ARENA PLAY 💀🔥 [Quake Live 1440p]",
    "PEAK QUAKE LIVE GAMEPLAY! {player} HIGHLIGHT 🚀💥 [1440p 60FPS]"
]

def notify(title, body="", icon="video-x-generic", expire_ms=3000):
    subprocess.Popen(
        ["notify-send", "-a", "YouTube Uploader", "-i", icon, "-t", str(expire_ms), title, body],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    )

def load_config():
    defaults = {
        "account_name": "YouTube",
        "email": "you@example.com",
        "chrome_profile": "Default",
        "player_name": "Player",
        "privacy_status": "public",  # "public", "unlisted", or "private"
        "category_id": "20",         # 20 = Gaming
        "shorts_mode": True,         # Automatically format <=60s clips as 9:16 YouTube Shorts
        "shorts_style": "crop",      # "crop" (full-screen vertical trim) or "blur" (blurred background)
        "dual_upload": False,        # Upload only 9:16 vertical Shorts by default (no widescreen duplicate)
        "cut_on_death": True,        # Stop video when player dies and do not show respawn
        "cut_before_respawn": True,  # Cut ending right before respawn countdown / scoreboard happens
        "cut_recording_chime": True, # Automatically detect and cut Steam Keypad + recording notification chime
        "display_left_chat": True,   # Display left-side chat and announcements at bottom of Shorts
        "death_cutoff_delay": 1.2,   # Extra seconds after death message to show fatal hit and comments
        "audio_loudness_i": -15.0,   # Integrated loudness target (LUFS)
        "audio_true_peak": -1.5,     # True peak ceiling (dBFS)
        "action_slowmo": True,       # Slow down and zoom in on action climax to extend excitement
        "action_slowmo_speed": 0.25, # Slow motion speed multiplier (0.25 = 4x slow motion)
        "action_zoom": True,         # Zoom in dynamically on the combat/frag action
        "action_emojis": True,       # Overlay fitting emojis and highlight banner
        "action_excitement_audio": True, # Layer iconic Quake announcer & impact audio
        "tags": ["Quake Live", "Quake", "FPS", "Gameplay", "Steam Recording"]
    }
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r") as f:
                defaults.update(json.load(f))
        except Exception:
            pass
    return defaults

IGNORE_WORDS = {
    'bridge', 'upper floor', 'lower floor', '2nd floor', 'rocket launcher', 'courtyard',
    'courtyard 2nd', 'shotgun', 'railgun', 'rocket stairwell', 'hyway', 'red team', 'blue team',
    'fight!', 'fight', 'round begins in', 'round', 'begins', 'fog pit', 'upper cou', 'hallway',
    'fps', '250fps', '250f', 'mega', 'quad', 'stairs', 'the', 'and', 'red', 'blue', 'draw',
    'k/d', 'score', 'score k/d', 'score k', 'teams are tied', 'ping', 'time', 'dmg', 'acc', 'lead', 'tied',
    'red wins the round', 'blue wins the round', 'matchinprogress', 'match in progress', 'players',
    'player stats', 'player', 'player (6/6)', 'dmg weap',
    'item to use', 'no item to use', 'item to u', 'noitem', 'noitemtouse',
    'dead and gone', 'dead and',
    'aerowalk', 'verticalvengeance', 'overkill', '12players', 'veap', 'the last s', 'last s',
    'grinder', 'beams', 'blood run', 'the last standing', 'last standing', 'you are the',
    'you are the last standing', 'live', 'quake live', 'quake', 'quakelive', 'dead', 'team',
    'madhouse', 'space chamber', 'campgrounds', 'trinity', 'electrichead', 'quarantine',
    'use personal teleporter', 'use personal', 'personal teleporter', 'teleporter',
    'warmup', 'spectators', 'vote now', 'voting ends', 'place with', '1st place', '2nd place', '3rd place',
    '000', '00', 'quak', 'quaki', 'guak', 'guake', 'cua', 'cuake', 'by'
}

def clean_player_name(raw: str, server_players: list = None, player_name: str = 'Player') -> str:
    s = raw.strip()
    s = re.sub(r'\s*\d+fps.*$', '', s, flags=re.I)
    s = re.sub(r'^(red|blue)\s+team\s*', '', s, flags=re.I)
    s = re.sub(r'^\d+/\d+$', '', s)
    s = re.sub(r'^\d+:\d+$', '', s)
    # Explicitly preserve valid Quake symbol gamer tags like '^'
    if s.rstrip('.') == '^':
        return '^'
    # Reject scoreboard table headers, placement lines, and UI indicators
    if re.search(r'\b(score\s*k/?d|k/?d|dmg\s*weap|player\s*\(\d+/\d+\))\b', s, re.I):
        return ''
    if re.search(r'\b(1st|2nd|3rd|\d+th)\s+place\b|\bplace\s+with\b', s, re.I):
        return ''
    if re.search(r'\b(joined\s+the|disconnected|entered\s+the\s+game|personal\s+teleporter)\b|no\s*item[\W_]*(?:to[\W_]*use)?', s, re.I):
        return ''
    if 'score' in s.lower() and ('k' in s.lower() or 'd' in s.lower()):
        return ''
    if s.lower().startswith('player') and ('(' in s or '/' in s or 'stats' in s.lower()):
        return ''
    s = re.sub(r'^[^\w\u4e00-\u9fff™\^]+|[^\w\u4e00-\u9fff™\^]+$', '', s)
    if s == '^':
        return '^'
    if not s or s.lower() in IGNORE_WORDS or s.isdigit():
        return ''
    if re.match(r'^[0Oo\[\]]+$', s):
        return ''
    if s.lower() in ['live', 'quake', 'quakelive', 'dead', 'loe', 'oe', 'joe', 'item', 'team']:
        return ''
    if re.search(r'\b(score\s+k/?d|k/?d|dmg\s+weap|player\s*\(\d+/\d+\))\b', s, re.I):
        return ''
    if re.match(r'^\d+(\.\d+)?[kK]$', s) or re.match(r'^\d+dmg$', s, re.I):
        return ''
    if re.match(r'^k/?d$', s, re.I):
        return ''
    p_low = (player_name or 'Player').lower().rstrip('_')
    if s.lower() in ['player', 'you'] or (p_low and s.lower().rstrip('_') == p_low):
        return ''
    if server_players:
        import difflib
        matches = difflib.get_close_matches(s, server_players, n=1, cutoff=0.72)
        if matches:
            return matches[0]
        if len(s) >= 3:
            for sp in server_players:
                if sp.lower().startswith(s.lower()):
                    return sp
    return s.strip()

def _names_similar(a: str, b: str) -> bool:
    na = re.sub(r'[^a-z0-9\^]', '', (a or '').lower())
    nb = re.sub(r'[^a-z0-9\^]', '', (b or '').lower())
    if not na or not nb:
        return False
    if na == nb:
        return True
    if na == '^' or nb == '^':
        return na == nb
    if min(len(na), len(nb)) >= 3 and (na in nb or nb in na):
        return True
    if min(len(na), len(nb)) >= 3:
        import difflib
        if difflib.SequenceMatcher(None, na, nb).ratio() >= 0.68:
            return True
    return False

def _pick_better_name(a: str, b: str, known_players: list = None) -> str:
    if not a:
        return b
    if not b:
        return a
    if known_players:
        kp_low = {k.lower(): k for k in known_players}
        if a.lower() in kp_low:
            return kp_low[a.lower()]
        if b.lower() in kp_low:
            return kp_low[b.lower()]
    # Prefer name without stray leading 'l ' artifact or longer clean name
    if re.match(r'^[lI1]\s+', b) and not re.match(r'^[lI1]\s+', a):
        return a
    if re.match(r'^[lI1]\s+', a) and not re.match(r'^[lI1]\s+', b):
        return b
    return a if len(a) >= len(b) else b
_OCR_ENGINE = None
_HUD_TEMPLATES = None
_SCALED_MEDAL_CACHE = {}
_SCALED_WEP_CACHE = {}
_TIMELINE_CACHE = {}
_SERVER_INFO_CACHE = {"ts": 0.0, "info": None}

def get_ocr_engine():
    global _OCR_ENGINE
    if _OCR_ENGINE is None:
        try:
            import onnxruntime as ort
            if not getattr(ort.SessionOptions.__init__, "_arena_patched", False):
                _orig_ort_init = ort.SessionOptions.__init__
                def _patched_ort_init(self, *args, **kwargs):
                    _orig_ort_init(self, *args, **kwargs)
                    self.intra_op_num_threads = 2
                    self.inter_op_num_threads = 2
                _patched_ort_init._arena_patched = True
                ort.SessionOptions.__init__ = _patched_ort_init
        except Exception:
            pass
        from rapidocr_onnxruntime import RapidOCR
        _OCR_ENGINE = RapidOCR(use_angle_cls=False)
    return _OCR_ENGINE

def discover_quake_pk3_path():
    env_pk3 = os.environ.get("QUAKE_PK3_PATH")
    if env_pk3 and Path(env_pk3).is_file():
        return Path(env_pk3)
    if QUAKE_PK3_PATH.is_file():
        return QUAKE_PK3_PATH
    import glob
    for cand in glob.glob(os.path.expanduser("~/.local/share/Steam/steamapps/common/Quake Live/baseq3/pak00.pk3")):
        if Path(cand).is_file():
            return Path(cand)
    return None

WEAPON_ICON_NAMES = {
    "iconw_rocket": "Rocket Launcher",
    "iconw_railgun": "Railgun",
    "iconw_lightning": "Lightning Gun",
    "iconw_plasma": "Plasma Gun",
    "iconw_shotgun": "Shotgun",
    "iconw_grenade": "Grenade Launcher",
    "iconw_machinegun": "Machinegun",
    "iconw_gauntlet": "Gauntlet",
    "iconw_bfg": "BFG",
    "teleporter": "Telefrag",
}

MEDAL_LABELS = {
    "medal_midair": "Midair",
    "medal_impressive": "Impressive",
    "medal_excellent": "Excellent",
    "medal_firstfrag": "First Frag",
    "medal_headshot": "Headshot",
    "medal_perforated": "Perforated",
    "medal_combokill": "Combo Kill",
    "medal_rampage": "Rampage",
    "medal_revenge": "Revenge",
    "medal_accuracy": "Accuracy",
    "medal_gauntlet": "Humiliation",
    "medal_quadgod": "Quad God",
    "medal_perfect": "Perfect",
}

def get_quake_hud_templates():
    global _HUD_TEMPLATES
    if _HUD_TEMPLATES is not None:
        return _HUD_TEMPLATES
    medals = {}
    weapons = {}
    specials = {}
    pk3 = discover_quake_pk3_path()
    if pk3:
        try:
            import zipfile
            import cv2
            import numpy as np
            with zipfile.ZipFile(pk3, "r") as zf:
                for n in zf.namelist():
                    if n.startswith("menu/medals/medal_") and n.endswith(".png"):
                        arr = np.frombuffer(zf.read(n), np.uint8)
                        im = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
                        if im is not None and im.ndim == 3 and im.shape[2] == 4:
                            medals[Path(n).stem] = im
                    elif (n.startswith("icons/iconw_") or n in ("icons/teleporter.png", "icons/headshot.png", "icons/skull_red.png", "icons/skull_blue.png")) and n.endswith(".png"):
                        arr = np.frombuffer(zf.read(n), np.uint8)
                        im = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
                        if im is not None and im.ndim == 3 and im.shape[2] == 4:
                            stem = Path(n).stem
                            nz = im[:, :, 3] > 60
                            mean_bgr = im[:, :, :3][nz].mean(axis=0) if np.any(nz) else np.array([128.0, 128.0, 128.0])
                            if stem in WEAPON_ICON_NAMES:
                                weapons[stem] = (im, WEAPON_ICON_NAMES[stem], mean_bgr)
                            else:
                                specials[stem] = (im, stem, mean_bgr)
        except Exception as e:
            print("Quake HUD template load notice:", e)
    _HUD_TEMPLATES = (medals, weapons, specials)
    return _HUD_TEMPLATES

def _get_scaled_medals(sz: int) -> list:
    if sz in _SCALED_MEDAL_CACHE:
        return _SCALED_MEDAL_CACHE[sz]
    medals, _, _ = get_quake_hud_templates()
    if not medals:
        _SCALED_MEDAL_CACHE[sz] = []
        return []
    import cv2
    import numpy as np
    out = []
    for m_name, tmpl in medals.items():
        tr = cv2.resize(tmpl, (sz, sz), interpolation=cv2.INTER_AREA)
        ta = tr[:, :, 3:4].astype(np.float32) / 255.0
        comp = (tr[:, :, :3].astype(np.float32) * ta).astype(np.uint8)
        out.append((m_name, comp))
    _SCALED_MEDAL_CACHE[sz] = out
    return out

def _get_scaled_weapons(sz: int) -> list:
    if sz in _SCALED_WEP_CACHE:
        return _SCALED_WEP_CACHE[sz]
    _, weapons, _ = get_quake_hud_templates()
    if not weapons:
        _SCALED_WEP_CACHE[sz] = []
        return []
    import cv2
    import numpy as np
    out = []
    for stem, (tmpl, wep_name, mean_bgr) in weapons.items():
        tr = cv2.resize(tmpl, (sz, sz), interpolation=cv2.INTER_AREA)
        ta = tr[:, :, 3:4].astype(np.float32) / 255.0
        comp = (tr[:, :, :3].astype(np.float32) * ta).astype(np.uint8)
        mask_sz = tr[:, :, 3] > 80
        out.append((stem, wep_name, mean_bgr, comp, mask_sz))
    _SCALED_WEP_CACHE[sz] = out
    return out

def _detect_award_medals(frame) -> list:
    import cv2
    import numpy as np
    h, w, _ = frame.shape
    award_roi = frame[int(h * 0.06):int(h * 0.18), int(w * 0.44):int(w * 0.56)]
    if award_roi.size == 0:
        return []
    sz = max(24, int(round(h * 96 / 1440)))
    scaled_medals = _get_scaled_medals(sz)
    if not scaled_medals or award_roi.shape[0] < sz or award_roi.shape[1] < sz:
        return []
    hits = []
    for m_name, comp in scaled_medals:
        res = cv2.matchTemplate(award_roi, comp, cv2.TM_CCOEFF_NORMED)
        _, mv, _, _ = cv2.minMaxLoc(res)
        if np.isfinite(mv) and mv >= 0.72:
            hits.append((m_name, float(mv)))
    hits.sort(key=lambda x: -x[1])
    return hits

def _match_weapon_in_patch(roi_bgr, sizes) -> tuple:
    import cv2
    import numpy as np
    if roi_bgr.size == 0:
        return None, 0.0, None
    best_wep = None
    best_score = 0.0
    best_loc = None
    for sz in sizes:
        if roi_bgr.shape[0] < sz or roi_bgr.shape[1] < sz:
            continue
        for stem, wep_name, mean_bgr, comp, mask_sz in _get_scaled_weapons(sz):
            res = cv2.matchTemplate(roi_bgr, comp, cv2.TM_CCOEFF_NORMED)
            _, mv, _, ml = cv2.minMaxLoc(res)
            if not np.isfinite(mv) or mv < 0.62:
                continue
            if np.sum(mask_sz) >= 10:
                patch = roi_bgr[ml[1]:ml[1] + sz, ml[0]:ml[0] + sz]
                p_bgr = patch[mask_sz].mean(axis=0)
                t_norm = np.linalg.norm(mean_bgr) + 1e-6
                p_norm = np.linalg.norm(p_bgr) + 1e-6
                cos_sim = float(np.dot(p_bgr, mean_bgr) / (p_norm * t_norm))
                if stem != "teleporter" and cos_sim < 0.78:
                    continue
                # Check HSV hue separation (prevents orange shotgun vs red rocket confusion)
                if stem != "teleporter":
                    p_hsv = cv2.cvtColor(np.uint8([[p_bgr]]), cv2.COLOR_BGR2HSV)[0, 0]
                    t_hsv = cv2.cvtColor(np.uint8([[mean_bgr]]), cv2.COLOR_BGR2HSV)[0, 0]
                    if t_hsv[1] > 80 and p_hsv[1] > 60:
                        dh = abs(int(p_hsv[0]) - int(t_hsv[0]))
                        dh = min(dh, 180 - dh)
                        if dh > 14:
                            continue
            if mv > best_score:
                best_score = float(mv)
                best_wep = wep_name
                best_loc = (ml[0], ml[1], sz)
    return best_wep, best_score, best_loc

def _detect_active_weapon_bc(frame) -> str:
    import cv2
    h, w, _ = frame.shape
    bc_tmpl_roi = frame[int(h * 0.87):int(h * 0.97), int(w * 0.41):int(w * 0.50)]
    sz = max(24, int(round(h * 60 / 1440)))
    wep, score, _ = _match_weapon_in_patch(bc_tmpl_roi, [sz, max(20, int(round(sz * 0.85)))])
    if wep and score >= 0.68:
        return wep

    bc = frame[int(h * 0.88):int(h * 0.97), int(w * 0.42):int(w * 0.49)]
    if bc.size == 0:
        return None
    hsv = cv2.cvtColor(bc, cv2.COLOR_BGR2HSV)
    c_purple = cv2.countNonZero(cv2.inRange(hsv, (120, 60, 60), (165, 255, 255)))
    c_bright_green = cv2.countNonZero(cv2.inRange(hsv, (42, 130, 165), (85, 255, 255)))
    c_dark_green = cv2.countNonZero(cv2.inRange(hsv, (42, 120, 60), (85, 255, 164)))
    c_red = cv2.countNonZero(cv2.bitwise_or(
        cv2.inRange(hsv, (0, 140, 120), (10, 255, 255)),
        cv2.inRange(hsv, (170, 140, 120), (180, 255, 255))
    ))
    c_orange = cv2.countNonZero(cv2.inRange(hsv, (11, 140, 140), (22, 255, 255)))
    c_lg = cv2.countNonZero(cv2.inRange(hsv, (23, 35, 185), (38, 140, 255)))
    c_mg = cv2.countNonZero(cv2.inRange(hsv, (22, 150, 150), (35, 255, 255)))
    c_cyan = cv2.countNonZero(cv2.inRange(hsv, (85, 120, 120), (105, 255, 255)))
    c_blue = cv2.countNonZero(cv2.inRange(hsv, (106, 140, 120), (125, 255, 255)))

    scale_px = max(80, int(200 * (h / 1440.0) ** 2))
    candidates = [
        (c_purple, "Plasma Gun"),
        (c_bright_green, "Railgun"),
        (c_dark_green, "Grenade Launcher"),
        (c_red, "Rocket Launcher"),
        (c_orange, "Shotgun"),
        (c_lg, "Lightning Gun"),
        (c_mg, "Machinegun"),
        (c_cyan, "Gauntlet"),
        (c_blue, "BFG"),
    ]
    best_cnt, best_name = max(candidates, key=lambda x: x[0])
    return best_name if best_cnt > scale_px else None

def _is_pov_name(raw_name: str, player_name: str) -> bool:
    s = re.sub(r'[^a-z0-9]', '', (raw_name or '').lower())
    p = re.sub(r'[^a-z0-9]', '', (player_name or 'Player').lower())
    if not s or not p:
        return False
    if s == p or p in s or (len(s) >= 3 and s in p):
        return True
    if len(p) >= 3 and len(s) >= 3:
        import difflib
        if difflib.SequenceMatcher(None, s, p).ratio() >= 0.72:
            return True
    return False

def _parse_killfeed_rows(frame, player_name: str, server_players: list, active_frag_victims: list = None, engine=None) -> list:
    """
    Parses top-left killfeed rows individually so bystander kills are NEVER mixed into POV kills.
    Returns list of dicts: {'attacker': str, 'victim': str, 'weapon': str|None, 'is_pov_kill': bool, 'is_pov_death': bool}
    """
    import difflib
    if engine is None:
        engine = get_ocr_engine()
    h, w, _ = frame.shape
    kf_x0 = int(w * 0.21)
    kf_y0 = int(h * 0.01)
    kf_roi = frame[kf_y0:int(h * 0.15), kf_x0:int(w * 0.49)]
    if kf_roi.size == 0:
        return []
    res, _ = engine(kf_roi)
    if not res:
        return []

    rows = []
    y_tol = max(12.0, h * 0.014)
    for box, txt, _ in res:
        tc = txt.strip()
        if not tc:
            continue
        x1 = min(p[0] for p in box)
        x2 = max(p[0] for p in box)
        y1 = min(p[1] for p in box)
        y2 = max(p[1] for p in box)
        ymid = (y1 + y2) * 0.5
        placed = False
        for r in rows:
            if abs(r["ymid"] - ymid) <= y_tol:
                r["items"].append((x1, x2, y1, y2, tc))
                placed = True
                break
        if not placed:
            rows.append({"ymid": ymid, "items": [(x1, x2, y1, y2, tc)]})
    rows.sort(key=lambda r: r["ymid"])

    icon_szs = [max(16, int(round(h * s / 1440))) for s in (28, 30, 32)]
    active_v_low = [v.lower() for v in (active_frag_victims or []) if v]
    parsed = []

    for r in rows:
        items = sorted(r["items"], key=lambda it: it[0])
        full_row_txt = " ".join(it[4] for it in items)
        if re.search(r'joined\s+the|disconnected|spectator|entered\s+the\s+game', full_row_txt, re.I):
            continue

        ry1 = max(0, int(min(it[2] for it in items)) - 6)
        ry2 = min(kf_roi.shape[0], int(max(it[3] for it in items)) + 6)
        # Only search for weapon icon after the attacker text start so left-edge noise can't flip attacker/victim
        min_icon_x = max(0, int(items[0][0]) + 14)
        icon_strip = kf_roi[ry1:ry2, min_icon_x:int(kf_roi.shape[1] * 0.72)]
        wep_name, wep_score, wep_loc = _match_weapon_in_patch(icon_strip, icon_szs)
        icon_cx = (min_icon_x + wep_loc[0] + wep_loc[2] * 0.5) if wep_loc else None

        attacker_raw = ""
        victim_raw = ""
        if icon_cx is not None:
            left_toks = [it[4] for it in items if (it[0] + it[1]) * 0.5 < icon_cx - 4]
            right_toks = [it[4] for it in items if (it[0] + it[1]) * 0.5 > icon_cx + 4]
            if not left_toks and not right_toks and len(items) == 1:
                parts = re.split(r'\s+[×xX人叫/\\]+\s+|\s{2,}', items[0][4], maxsplit=1)
                if len(parts) == 2:
                    attacker_raw, victim_raw = parts[0].strip(), parts[1].strip()
            else:
                attacker_raw = " ".join(left_toks).strip()
                victim_raw = " ".join(right_toks).strip()
                if not victim_raw and len(left_toks) == 1:
                    parts = re.split(r'\s+[×xX人叫/\\]+\s+|\s{2,}', left_toks[0], maxsplit=1)
                    if len(parts) == 2:
                        attacker_raw, victim_raw = parts[0].strip(), parts[1].strip()
                elif not attacker_raw and len(right_toks) >= 2:
                    attacker_raw = right_toks[0]
                    victim_raw = " ".join(right_toks[1:]).strip()
        elif len(items) >= 2:
            attacker_raw = items[0][4]
            victim_raw = " ".join(it[4] for it in items[1:]).strip()
        else:
            parts = re.split(r'\s+[×xX人叫/\\]+\s+|\s{2,}', items[0][4], maxsplit=1)
            if len(parts) == 2:
                attacker_raw, victim_raw = parts[0].strip(), parts[1].strip()

        att_is_pov = _is_pov_name(attacker_raw, player_name)
        vic_is_pov = bool(attacker_raw) and _is_pov_name(victim_raw, player_name)
        vic_clean = clean_player_name(victim_raw, server_players, player_name=player_name) if not vic_is_pov else ""
        att_clean = clean_player_name(attacker_raw, server_players, player_name=player_name) if not att_is_pov else player_name

        # Cross-confirm kill row if active 'You fragged <Victim>.' matches right-side victim
        if not att_is_pov and vic_clean and active_v_low:
            for av in active_v_low:
                if _names_similar(vic_clean, av):
                    if not attacker_raw or _is_pov_name(attacker_raw, player_name) or len(re.sub(r'[^a-z0-9]', '', attacker_raw.lower())) <= 4:
                        att_is_pov = True
                        att_clean = player_name
                    break

        parsed.append({
            "attacker": att_clean or attacker_raw,
            "victim": vic_clean,
            "victim_raw": victim_raw,
            "weapon": wep_name,
            "wep_score": wep_score,
            "is_pov_kill": att_is_pov and not vic_is_pov,
            "is_pov_death": vic_is_pov and not att_is_pov,
            "telefrag": (wep_name == "Telefrag") or bool(re.search(r'telefrag', full_row_txt, re.I)),
        })
    return parsed

def _extract_audio_envelope(video_path: str, bin_sec: float = 0.05) -> list:
    wav_path = f"/tmp/aud_env_{os.getpid()}_{int(time.time() * 1000)}.wav"
    try:
        res = subprocess.run(
            ["ffmpeg", "-y", "-i", video_path, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav_path],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        if res.returncode != 0 or not os.path.exists(wav_path):
            return []
        import wave, struct, math
        with wave.open(wav_path, "rb") as w:
            sr = w.getframerate() or 16000
            n = w.getnframes()
            if n < 160:
                return []
            samples = struct.unpack(f"<{n}h", w.readframes(n))
        step = max(1, int(round(sr * bin_sec)))
        env = []
        for i in range(0, len(samples), step):
            chunk = samples[i:i + step]
            if not chunk:
                break
            rms = math.sqrt(sum(x * x for x in chunk) / len(chunk))
            pk = max(abs(x) for x in chunk)
            env.append(((i + len(chunk) * 0.5) / sr, rms, pk))
        return env
    except Exception:
        return []
    finally:
        if os.path.exists(wav_path):
            try:
                os.remove(wav_path)
            except OSError:
                pass

def _slice_timeline_to_limit(tl: dict, limit_time: float) -> dict:
    """Slices a cached full-clip timeline dictionary down to `limit_time` without re-running OCR."""
    cutoff = limit_time + 0.05
    medal_detections = [m for m in tl.get("medal_detections", []) if m[0] <= cutoff]
    medal_onsets = [m for m in tl.get("medal_onsets", []) if m[0] <= cutoff]
    frag_onsets = [dict(fo) for fo in tl.get("frag_onsets", []) if fo["t"] <= cutoff]
    audio_env = [a for a in tl.get("audio_env", []) if a[0] <= cutoff]
    win_events = [w for w in tl.get("win_events", []) if w[0] <= cutoff]
    death_events = [d for d in tl.get("death_events", []) if d[0] <= cutoff]
    respawn_events = [r for r in tl.get("respawn_events", []) if r[0] <= cutoff]
    killfeed_events = [k for k in tl.get("killfeed_events", []) if k[0] <= cutoff]
    medal_keys = {m[1] for m in medal_onsets}
    frag_weps = [fo.get("weapon") for fo in frag_onsets]
    flags = dict(tl.get("ocr_flags", {}))
    flags["has_midair_text"] = "medal_midair" in medal_keys
    flags["has_excellent"] = "medal_excellent" in medal_keys
    flags["has_impressive"] = "medal_impressive" in medal_keys
    flags["has_humiliation"] = "medal_gauntlet" in medal_keys
    flags["has_telefrag"] = "Telefrag" in frag_weps
    return {
        **tl,
        "limit_time": min(tl.get("duration", limit_time), limit_time),
        "weapon_timeline": [w for w in tl.get("weapon_timeline", []) if w[0] <= cutoff],
        "medal_onsets": medal_onsets,
        "medal_detections": medal_detections,
        "visual_activity": [v for v in tl.get("visual_activity", []) if v[0] <= cutoff],
        "frag_onsets": frag_onsets,
        "frag_banner_events": [b for b in tl.get("frag_banner_events", []) if b[0] <= cutoff],
        "killfeed_events": killfeed_events,
        "damage_events": [d for d in tl.get("damage_events", []) if d[0] <= cutoff],
        "raw_damage_events": [d for d in tl.get("raw_damage_events", []) if d[0] <= cutoff],
        "death_events": death_events,
        "win_events": win_events,
        "respawn_events": respawn_events,
        "ocr_flags": flags,
        "audio_env": audio_env,
    }


def analyze_video_timeline(video_path: str, player_name: str = "Player", max_duration: float = None, server_players: list = None) -> dict:
    """
    Single sequential scan of the video extracting:
      - Exact frag announcement onsets ('You fragged <Victim>.')
      - Verified pak00.pk3 medal icon onsets (midair, impressive, excellent, firstfrag, accuracy, etc.)
      - Row-parsed killfeed kills & deaths with exact weapon icon matching
      - Active bottom-center weapon timeline
      - Deduplicated damage numbers + spatial coords (cx, cy) & visual flash spikes
      - Player death / round win / respawn countdown events (including FFA scoreboard footer deaths)
      - Audio RMS envelope for exact impact frame alignment
    Cached in memory per clip/limit/player so cut detection, gameplay analysis, and slow-mo climax share one pass.
    """
    import cv2
    import numpy as np

    p = Path(video_path)
    try:
        st = p.stat()
        base_sig = (str(p.resolve()), st.st_mtime_ns, st.st_size, player_name)
    except OSError:
        base_sig = (str(video_path), 0, 0, player_name)

    sig = base_sig + (round(float(max_duration), 2) if max_duration else None,)
    if sig in _TIMELINE_CACHE:
        return _TIMELINE_CACHE[sig]

    full_sig = base_sig + (None,)
    if max_duration is not None and full_sig in _TIMELINE_CACHE:
        sliced = _slice_timeline_to_limit(_TIMELINE_CACHE[full_sig], float(max_duration))
        _TIMELINE_CACHE[sig] = sliced
        return sliced

    if server_players is None:
        server_players = []
        try:
            now_s = time.time()
            if _SERVER_INFO_CACHE["info"] is not None and (now_s - _SERVER_INFO_CACHE["ts"]) < 60.0:
                server_players = _SERVER_INFO_CACHE["info"].get("players", [])
            else:
                s_info = get_quake_server_info()
                _SERVER_INFO_CACHE["ts"] = now_s
                _SERVER_INFO_CACHE["info"] = s_info
                server_players = s_info.get("players", [])
        except Exception:
            pass

    engine = get_ocr_engine()
    cap = cv2.VideoCapture(video_path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 60.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if total_frames <= 0:
        cap.release()
        return {"duration": 0.0, "fps": 60.0, "w": 2560, "h": 1440}

    dur = total_frames / fps
    limit_time = min(dur, float(max_duration)) if max_duration else dur
    limit_frames = min(total_frames, int(round(limit_time * fps)))
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

    step_fast = max(1, int(round(fps * 0.12)))
    ocr_every = max(1, int(round(0.40 / (step_fast / fps))))  # ~0.36-0.40s
    bot_every = ocr_every * 3

    weapon_timeline = []       # (t, wep_name)
    medal_detections = []      # (t, medal_key, score)
    visual_activity = []       # (t, vis_score, cx, cy)
    frag_banner_events = []    # (t, victim, raw_text, is_preclip)
    killfeed_events = []       # (t, victim, weapon, is_pov_kill, is_pov_death, attacker, telefrag)
    damage_events = []         # (t, dmg_val, cx, cy)
    combat_names = Counter()
    death_events = []          # (t, txt, source)
    win_events = []            # (t, txt)
    respawn_events = []        # (t, txt)
    roster_names = set()
    known_server_players = list(server_players)
    ocr_flags = {
        "has_excellent": False,
        "has_impressive": False,
        "has_humiliation": False,
        "has_telefrag": False,
        "has_midair_text": False,
    }

    last_medal_keys = set()
    active_banner_victims = []
    preclip_medals = set()
    preclip_kf_victims = []
    frame_idx = 0
    step_count = 0

    while frame_idx < limit_frames:
        ret, frame = cap.read()
        if not ret:
            break
        if frame_idx % step_fast == 0:
            t = frame_idx / fps

            # 1. Fast visual & medal checks every 0.12s (<3ms total)
            m_hits = _detect_award_medals(frame)
            cur_m_keys = {m[0] for m in m_hits}
            new_medal = bool(cur_m_keys - last_medal_keys)
            last_medal_keys = cur_m_keys
            if t <= 0.15:
                preclip_medals.update(cur_m_keys)
            else:
                preclip_medals &= cur_m_keys
            for mk, ms in m_hits:
                if mk in preclip_medals:
                    continue
                medal_detections.append((t, mk, ms))

            # Center visual flash/enemy centroid (explosions, rail beams, bright target models)
            c_patch = frame[int(h * 0.25):int(h * 0.75), int(w * 0.25):int(w * 0.75)]
            hsv_c = cv2.cvtColor(c_patch, cv2.COLOR_BGR2HSV)
            flash_mask = ((hsv_c[:, :, 1] > 110) & (hsv_c[:, :, 2] > 155)).astype(np.uint8)
            vis_px = int(cv2.countNonZero(flash_mask))
            vcx, vcy = w // 2, int(h * 0.48)
            if vis_px > 120:
                ys, xs = np.nonzero(flash_mask)
                vcx = int(np.mean(xs)) + int(w * 0.25)
                vcy = int(np.mean(ys)) + int(h * 0.25)
            visual_activity.append((t, vis_px, vcx, vcy))

            run_ocr = (step_count % ocr_every == 0) or new_medal or (frame_idx == 0)
            if run_ocr:
                wep_bc = _detect_active_weapon_bc(frame)
                if wep_bc:
                    weapon_timeline.append((t, wep_bc))

                # 2. Authoritative Frag / Win / Respawn / Death zone (group split horizontal boxes per row!)
                frag_roi = frame[int(h * 0.13):int(h * 0.36), int(w * 0.18):int(w * 0.82)]
                res_f, _ = engine(frag_roi)
                frag_lines = []
                f_ytol = max(14.0, h * 0.018)
                for box, txt, _ in sorted(res_f or [], key=lambda it: (min(p[1] for p in it[0]), min(p[0] for p in it[0]))):
                    tc = txt.strip()
                    if not tc:
                        continue
                    ym = (min(p[1] for p in box) + max(p[1] for p in box)) * 0.5
                    xm = min(p[0] for p in box)
                    placed_f = False
                    for fl in frag_lines:
                        if abs(fl["y"] - ym) <= f_ytol:
                            fl["items"].append((xm, tc))
                            placed_f = True
                            break
                    if not placed_f:
                        frag_lines.append({"y": ym, "items": [(xm, tc)]})
                joined_frag_texts = [
                    " ".join(t_part for _, t_part in sorted(fl["items"], key=lambda x: x[0])).strip()
                    for fl in frag_lines
                ]
                frame_banner_victims = []
                is_scoreboard_frame = False
                sb_re = r'\b(scoreboard|match\s*in\s*progress|match\s*summary|score\s*k/?d|dmg\s*weap|player\s*stats|most\s*damage|most\s*accurate|voting\s*ends|vote\s*for\s*next)\b'
                for tc in joined_frag_texts:
                    if re.search(sb_re, tc, re.I):
                        is_scoreboard_frame = True
                    if re.search(r'(?:red|blue)?\s*wins\s+.*round|roundlimit\s+hit|match\s*summary|wins\s+by\s+a\s+score', tc, re.I):
                        win_events.append((t, tc))
                    if re.search(r'round\s*begins\s+in|round\s*starts\s+in|begins\s+in|spectators:', tc, re.I):
                        respawn_events.append((t, tc))
                    if re.search(r'excellent|two\s+frags', tc, re.I):
                        ocr_flags["has_excellent"] = True
                    if re.search(r'\bimpressive\b', tc, re.I):
                        ocr_flags["has_impressive"] = True
                    if re.search(r'\bhumiliation\b', tc, re.I):
                        ocr_flags["has_humiliation"] = True
                    if re.search(r'\btelefrag\b', tc, re.I):
                        ocr_flags["has_telefrag"] = True
                    if re.search(r'\bmidair\b', tc, re.I):
                        ocr_flags["has_midair_text"] = True
                    if re.search(r'fragged\s+by|\bfollowing\s+|you\s*were\s*fragged|you\s*died', tc, re.I):
                        death_events.append((t, tc, "scoreboard_peek" if is_scoreboard_frame else "center_banner"))
                    # Require 'You fragged <Victim>' (never match 'Fragged by'!)
                    if not re.search(r'fragged\s+by', tc, re.I):
                        m_fr = re.search(r'you\s*fragged\s+([A-Za-z0-9_\u4e00-\u9fff™\.\-\^ ]+?)(?:\.|$)', tc, re.I)
                        if m_fr:
                            raw_v = m_fr.group(1).strip()
                            cn = clean_player_name(raw_v, known_server_players, player_name=player_name)
                            is_pre = (t <= 0.15)
                            if cn:
                                frag_banner_events.append((t, cn, tc, is_pre))
                                frame_banner_victims.append(cn)
                            elif raw_v:
                                frag_banner_events.append((t, "", tc, is_pre))
                active_banner_victims = frame_banner_victims

                # 3. Center combat zone (detect scoreboard tables BEFORE parsing damage numbers or killfeed!)
                center_roi = frame[int(h * 0.22):int(h * 0.76), int(w * 0.22):int(w * 0.78)]
                res_c, _ = engine(center_roi)
                c_digits = []
                for box, txt, _ in (res_c or []):
                    tc = txt.strip()
                    if not tc:
                        continue
                    if re.search(sb_re, tc, re.I):
                        is_scoreboard_frame = True
                    if tc.isdigit() and 15 <= int(tc) <= 200:
                        bx = int((min(p[0] for p in box) + max(p[0] for p in box)) * 0.5) + int(w * 0.22)
                        by = int((min(p[1] for p in box) + max(p[1] for p in box)) * 0.5) + int(h * 0.22)
                        c_digits.append((int(tc), bx, by))
                # Scoreboard tables contain >= 4 tabular numeric columns; skip damage numbers on scoreboard frames!
                if len(c_digits) >= 4:
                    is_scoreboard_frame = True

                # Check top summary banner when scoreboard is visible (catches 'Blue Team WINS by a score of 10 to 3')
                if is_scoreboard_frame:
                    top_sum_roi = frame[int(h * 0.05):int(h * 0.14), int(w * 0.28):int(w * 0.75)]
                    res_ts, _ = engine(top_sum_roi)
                    for _, tstxt, _ in (res_ts or []):
                        if re.search(r'wins\s+by\s+a\s+score|match\s*summary|roundlimit\s+hit|wins\s+the\s+round', tstxt, re.I):
                            win_events.append((t, tstxt.strip()))

                for box, txt, _ in (res_c or []):
                    tc = txt.strip()
                    if not tc:
                        continue
                    if re.search(r'fragged\s+by|\bfollowing\s+|you\s*died|you\s*were\s*fragged', tc, re.I):
                        death_events.append((t, tc, "scoreboard_peek" if is_scoreboard_frame else "center"))
                    if re.search(r'\bhumiliation\b', tc, re.I):
                        ocr_flags["has_humiliation"] = True
                    if re.search(r'\btelefrag\b', tc, re.I):
                        ocr_flags["has_telefrag"] = True
                    if re.search(r'wins\s+the\s+round|roundlimit\s+hit|match\s*summary|wins\s+by\s+a\s+score', tc, re.I):
                        win_events.append((t, tc))
                    if re.search(r'round\s*begins\s+in|round\s*starts\s+in|begins\s+in|spectators:', tc, re.I):
                        respawn_events.append((t, tc))
                    if not is_scoreboard_frame and not (tc.isdigit() and 15 <= int(tc) <= 200):
                        cn = clean_player_name(tc, list(roster_names), player_name=player_name)
                        if cn:
                            combat_names[cn] += 4 if t >= limit_time * 0.5 else 2

                if not is_scoreboard_frame:
                    for val, bx, by in c_digits:
                        damage_events.append((t, val, bx, by))

                # 4. Row-parsed top-left killfeed (sits above normal Tab scoreboard; only skip if Match Summary banner covers top)
                is_match_summary = any(re.search(r'match\s*summary|wins\s+by\s+a\s+score', x, re.I) for x in joined_frag_texts)
                if not is_match_summary:
                    kf_rows = _parse_killfeed_rows(frame, player_name, known_server_players, active_frag_victims=active_banner_victims, engine=engine)
                    for kr in kf_rows:
                        if kr["telefrag"] and kr["is_pov_kill"]:
                            ocr_flags["has_telefrag"] = True
                        if t <= 0.15 and kr["is_pov_kill"] and kr["victim"]:
                            preclip_kf_victims.append(kr["victim"])
                        if kr["is_pov_kill"] or kr["is_pov_death"]:
                            killfeed_events.append((t, kr["victim"], kr["weapon"], kr["is_pov_kill"], kr["is_pov_death"], kr["attacker"], kr["telefrag"]))
                        if kr["is_pov_death"] and kr["attacker"]:
                            death_events.append((t, f"Killfeed death by {kr['attacker']}", "killfeed"))

                # 5. Periodic roster name collection & FFA bottom death check
                if step_count % bot_every == 0 or is_scoreboard_frame:
                    rost_roi = frame[0:int(h * 0.12), int(w * 0.75):w]
                    res_r, _ = engine(rost_roi)
                    for _, rtxt, _ in (res_r or []):
                        rc = clean_player_name(re.sub(r'\bdead\b', '', rtxt, flags=re.I), None, player_name=player_name)
                        if rc and len(rc) >= 2:
                            roster_names.add(rc)

                    bot_roi = frame[int(h * 0.86):int(h * 0.98), int(w * 0.12):int(w * 0.50)]
                    res_b, _ = engine(bot_roi)
                    for _, btxt, _ in (res_b or []):
                        if re.search(r'fragged\s+by|you\s*were\s*fragged', btxt, re.I):
                            death_events.append((t, btxt.strip(), "scoreboard_footer"))

            step_count += 1
        frame_idx += 1

    cap.release()
    audio_env = _extract_audio_envelope(video_path, bin_sec=0.05)

    # Deduplicate frag banner events into discrete frag onsets (track last_t so continuous 3s banners stay 1 frag!)
    preclip_victims = [v for (t, v, _, is_pre) in frag_banner_events if is_pre and v]
    frag_onsets = []
    for t, v, raw_tc, is_pre in frag_banner_events:
        if is_pre:
            continue
        if v and any(_names_similar(v, pv) for pv in preclip_victims) and t < 2.8:
            continue
        merged_banner = False
        for fo in frag_onsets:
            if fo["source"] == "banner" and (t - fo.get("last_t", fo["t"])) <= 1.1:
                same_name = (not fo["victim"] and not v) or (fo["victim"] and v and _names_similar(fo["victim"], v))
                # Handle continuous fading center-banner text whose trailing characters blur
                fading_same = False
                if not same_name and fo["victim"] and v and (t - fo.get("last_t", fo["t"])) <= 0.65:
                    import difflib
                    if fo["victim"][0].lower() == v[0].lower() and difflib.SequenceMatcher(None, fo["victim"].lower(), v.lower()).ratio() >= 0.58:
                        has_new_kf = any(
                            is_k and abs(kt - t) <= 1.2 and kvic and not _names_similar(kvic, fo["victim"])
                            for kt, kvic, _, is_k, _, _, _ in killfeed_events
                        )
                        if not has_new_kf:
                            fading_same = True
                if same_name or fading_same:
                    if same_name:
                        fo["victim"] = _pick_better_name(fo["victim"], v, known_server_players)
                    fo["last_t"] = t
                    merged_banner = True
                    break
        if not merged_banner:
            frag_onsets.append({"t": t, "last_t": t, "victim": v, "weapon": None, "source": "banner"})

    # Merge killfeed POV kill onsets using fuzzy victim matching (filtering out pre-clip fading rows)
    kf_onsets_seen = []
    for t, vic, wep, is_kill, is_death, att, is_tf in killfeed_events:
        if not is_kill or t <= 0.15:
            continue
        if vic and any(_names_similar(vic, pv) for pv in (preclip_victims + preclip_kf_victims)) and t < 4.5:
            continue
        matched_banner = False
        for fo in frag_onsets:
            if abs(fo["t"] - t) <= 2.2:
                if (not fo["victim"] and not vic) or (not fo["victim"] and vic) or (fo["victim"] and not vic) or (fo["victim"] and vic and _names_similar(fo["victim"], vic)):
                    # Prefer clear 'banner' victim spelling unless known_server_players resolves one
                    if fo["source"] == "banner" and fo["victim"] and fo["victim"] not in known_server_players and vic not in known_server_players:
                        pass
                    else:
                        fo["victim"] = _pick_better_name(fo["victim"], vic, known_server_players)
                    if is_tf:
                        fo["weapon"] = "Telefrag"
                    elif wep and not fo["weapon"]:
                        fo["weapon"] = wep
                    fo["t"] = min(fo["t"], t)
                    matched_banner = True
                    break
        if matched_banner:
            continue

        # Check against previously added killfeed-only onsets (track last_t for ~4s killfeed fadeout)
        merged_kf = False
        for ko in kf_onsets_seen:
            if (t - ko.get("last_t", ko["t"])) <= 1.2 and ((not ko["victim"] and not vic) or (ko["victim"] and vic and _names_similar(ko["victim"], vic))):
                ko["victim"] = _pick_better_name(ko["victim"], vic, known_server_players)
                ko["last_t"] = t
                if wep and not ko["weapon"]:
                    ko["weapon"] = wep
                merged_kf = True
                break
        if not merged_kf and t >= 0.30:
            new_fo = {"t": t, "last_t": t, "victim": vic, "weapon": "Telefrag" if is_tf else wep, "source": "killfeed"}
            frag_onsets.append(new_fo)
            kf_onsets_seen.append(new_fo)

    frag_onsets.sort(key=lambda fo: fo["t"])

    # Fallback: if NO fresh frags occurred at all, use pre-clip banner if present
    if not frag_onsets and frag_banner_events:
        for t, v, _, _ in frag_banner_events:
            if v:
                frag_onsets.append({"t": t, "victim": v, "weapon": None, "source": "preclip"})
                break

    # Deduplicate medal onsets
    medal_onsets = []
    last_m_seen = {}
    for t, mk, ms in medal_detections:
        if t - last_m_seen.get(mk, -99.0) > 2.5:
            medal_onsets.append((t, mk, ms))
        last_m_seen[mk] = t

    # Deduplicate damage hits: Railgun 80 hits have 1.5s fire cooldown, other hits >= 0.75s
    dedup_damages = []
    last_dmg_by_val = {}
    for t, val, bx, by in damage_events:
        min_gap = 1.25 if val == 80 else 0.75
        prev_t = last_dmg_by_val.get(val, -99.0)
        if t - prev_t >= min_gap:
            dedup_damages.append((t, val, bx, by))
            last_dmg_by_val[val] = t

    timeline = {
        "duration": dur,
        "limit_time": limit_time,
        "fps": fps,
        "w": w,
        "h": h,
        "player_name": player_name,
        "server_players": list(roster_names),
        "weapon_timeline": weapon_timeline,
        "medal_onsets": medal_onsets,
        "medal_detections": medal_detections,
        "visual_activity": visual_activity,
        "frag_onsets": frag_onsets,
        "frag_banner_events": frag_banner_events,
        "killfeed_events": killfeed_events,
        "damage_events": dedup_damages,
        "raw_damage_events": damage_events,
        "combat_names": combat_names,
        "death_events": death_events,
        "win_events": win_events,
        "respawn_events": respawn_events,
        "ocr_flags": ocr_flags,
        "audio_env": audio_env,
    }
    _TIMELINE_CACHE[sig] = timeline
    return timeline

def analyze_video_gameplay(video_path: str, player_name: str = None, max_duration: float = None) -> dict:
    """
    Analyzes the clip situation using the unified timeline analyzer to accurately
    identify enemy victims, weapons used, earned medals, and special feats.
    Never hallucinates medals or invents enemies from bystander HUD rosters.
    """
    result = {"enemy": "", "weapon": "Railgun", "feat": ""}
    try:
        if not player_name:
            player_name = load_config().get("player_name", "Player")
        tl = analyze_video_timeline(video_path, player_name=player_name, max_duration=max_duration)
        if tl.get("duration", 0.0) <= 0:
            return result

        limit_time = tl["limit_time"]
        frag_onsets = tl["frag_onsets"]
        medal_onsets = tl["medal_onsets"]
        weapon_timeline = tl["weapon_timeline"]
        dedup_damages = tl["damage_events"]
        death_events = tl["death_events"]
        win_events = tl["win_events"]
        ocr_flags = tl["ocr_flags"]

        # Determine if player genuinely died (not just a brief mid-round Tab scoreboard peek!)
        relevant_death = None
        for t, txt, src in death_events:
            if t <= 2.2:
                continue
            if any(fo["t"] > t + 1.5 for fo in frag_onsets):
                continue
            if any(wt <= t + 0.5 for wt, _ in win_events):
                continue
            if src == "scoreboard_peek" and not any(
                src2 in ("killfeed", "center_banner") and abs(t2 - t) <= 1.5
                for t2, _, src2 in death_events
            ):
                continue
            if relevant_death is None or t < relevant_death[0]:
                relevant_death = (t, txt, src)
        player_died = relevant_death is not None
        is_game_ending = bool(win_events) and not player_died

        # Fill missing weapon on each frag from active weapon in [t_frag - 0.65, t_frag + 0.15]
        # (never letting post-frag weapon swaps like Gauntlet override the actual kill weapon!)
        for fo in frag_onsets:
            if not fo["weapon"]:
                tf = fo["t"]
                near_weps = Counter(
                    w_name for tw, w_name in weapon_timeline
                    if (tf - 0.70) <= tw <= (tf + 0.15) and w_name != "Gauntlet"
                )
                if near_weps:
                    fo["weapon"] = near_weps.most_common(1)[0][0]
                elif ocr_flags.get("has_humiliation"):
                    fo["weapon"] = "Gauntlet"

        # Build clean enemy list ordered chronologically (deduplicating fuzzy variants)
        top_enemies = []
        for fo in frag_onsets:
            v = fo["victim"]
            if v and not any(_names_similar(v, ex) for ex in top_enemies):
                top_enemies.append(v)
        if len(top_enemies) > 2:
            top_enemies = top_enemies[-2:]

        # If player died with no frags, identify the killer as opponent
        if not top_enemies and player_died:
            for t, txt, src in death_events:
                m_k = re.search(r'(?:fragged\s+by|killfeed\s+death\s+by)\s+(.+?)(?:\.|$)', txt, re.I)
                if m_k:
                    kn = clean_player_name(m_k.group(1), tl.get("server_players"), player_name=player_name)
                    if kn:
                        top_enemies.append(kn)
                        break

        # Last-resort Tier 4: sustained combat nameplate only when neither frag nor death occurred
        if not top_enemies and not frag_onsets and tl["combat_names"]:
            for e, score in tl["combat_names"].most_common(5):
                if e and score >= 6:
                    top_enemies.append(e)
                    break

        # Primary weapon determination
        kill_weps = [fo["weapon"] for fo in frag_onsets if fo["weapon"]]
        if kill_weps:
            wep = Counter(kill_weps).most_common(1)[0][0]
            unique_kill_weps = []
            for kw in kill_weps:
                if kw not in unique_kill_weps:
                    unique_kill_weps.append(kw)
            if len(unique_kill_weps) >= 2:
                wep = " & ".join(unique_kill_weps[:2])
        else:
            non_gauntlet = Counter(w_name for tw, w_name in weapon_timeline if w_name != "Gauntlet")
            if non_gauntlet:
                wep = non_gauntlet.most_common(1)[0][0]
            elif ocr_flags.get("has_humiliation"):
                wep = "Gauntlet"
            else:
                wep = "Railgun"

        # Verified medal set
        medal_keys = {mk for _, mk, _ in medal_onsets}
        is_telefrag = ocr_flags["has_telefrag"] or any(fo["weapon"] == "Telefrag" for fo in frag_onsets)

        # Mathematical multi-frag confirmation (requires genuinely distinct victims!)
        fresh_frags = [fo for fo in frag_onsets if fo["source"] != "preclip"]
        two_frags_in_two_sec = False
        distinct_fresh = []
        for fo in fresh_frags:
            if not any(fo["victim"] and df["victim"] and _names_similar(fo["victim"], df["victim"]) and abs(fo["t"] - df["t"]) <= 2.5 for df in distinct_fresh):
                distinct_fresh.append(fo)
        if len(distinct_fresh) >= 2:
            for i in range(len(distinct_fresh) - 1):
                if (distinct_fresh[i + 1]["t"] - distinct_fresh[i]["t"]) <= 2.1:
                    two_frags_in_two_sec = True
                    break

        # Deduplicated rail hits & direct rocket hits
        rail_hits = [d for d in dedup_damages if d[1] == 80]
        direct_100_hits = [d for d in dedup_damages if 98 <= d[1] <= 105]
        quad_400_hits = [d for d in dedup_damages if d[1] >= 380] if "Grenade" in wep else []

        feat = ""
        if is_telefrag:
            wep = "Telefrag"
            feat = "Round-Ending Telefrag" if is_game_ending else "Telefrag"
        elif "medal_midair" in medal_keys or (ocr_flags["has_midair_text"] and "Rocket" in wep):
            feat = "Midair Railgun" if wep == "Railgun" else "Air Rocket / Direct"
        elif ("medal_excellent" in medal_keys or ocr_flags["has_excellent"] or two_frags_in_two_sec) and not player_died:
            feat = "Two Frags in Two Seconds"
        elif "medal_headshot" in medal_keys and not player_died:
            feat = "Headshot Kill"
        elif "medal_perforated" in medal_keys and not player_died:
            feat = "Perforated / Collateral"
        elif "medal_impressive" in medal_keys or ocr_flags["has_impressive"]:
            feat = "3 Rails in a Row" if len(rail_hits) >= 3 else "Impressive Medal"
        elif "medal_combokill" in medal_keys and not player_died:
            feat = "Combo Kill"
        elif "medal_firstfrag" in medal_keys and not player_died:
            feat = "First Frag"
        elif "medal_rampage" in medal_keys and not player_died:
            feat = "Rampage"
        elif "medal_revenge" in medal_keys and not player_died:
            feat = "Revenge Frag"
        elif ("medal_gauntlet" in medal_keys or ocr_flags["has_humiliation"]) and wep == "Gauntlet":
            feat = "Humiliation / Gauntlet"
        elif quad_400_hits:
            feat = "400 Damage Grenade"
        elif is_game_ending and not player_died:
            feat = "Round-Ending Frag"
        elif "medal_accuracy" in medal_keys and not player_died:
            feat = "Accuracy Medal"
        elif len(distinct_fresh) >= 2 and not player_died:
            feat = "Double Frag"
        elif "Rocket" in wep and len(direct_100_hits) >= 2 and not player_died:
            feat = "2 Direct Rockets"
        elif wep == "Railgun" and len(rail_hits) >= 3 and not player_died:
            feat = "3 Rails in a Row"
        elif wep == "Railgun" and len(rail_hits) == 2 and not player_died:
            feat = "Back-to-Back Double Rails"
        elif player_died and not fresh_frags:
            feat = "Clutch Duel / Death"

        result["enemy"] = " & ".join(top_enemies) if top_enemies else ""
        result["weapon"] = wep
        result["feat"] = feat
    except Exception as e:
        print("Video analysis warning:", e)
    return result

def prompt_frag_details(video_path: str, player_name: str = "Player"):
    """Pops up a dialog asking for enemy, weapon, special play, or custom title."""
    p = Path(video_path)
    cmd = [
        "zenity", "--forms",
        f"--title=Export to YouTube ({player_name})",
        f"--text=<b>Clip: {p.name}</b>\nAdd frag details to build an exciting title:\n<i>(Leave blank to auto-generate)</i>",
        "--add-entry=Enemy Fragged (e.g. SnapWARP & The-Mangler, or blank to auto-detect)",
        "--add-combo=Weapon Used",
        "--combo-values=Railgun|Rocket Launcher|Lightning Gun|Shotgun|Gauntlet|Plasma Gun|Grenade Launcher|BFG",
        "--add-combo=Special Highlight / Feat",
        "--combo-values=Auto / Standard Frag|3 Rails in a Row|Two Frags in Two Seconds|Round-Ending Frag|Round-Ending Telefrag|Back-to-Back Double Rails|Double Rail / Collateral|Air Rocket / Direct|Midair Railgun|Clutch / Wipeout",
        "--add-entry=Custom Title Override (optional)",
        "--ok-label=Export & Upload",
        "--cancel-label=Cancel",
        "--width=520"
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        return None, None, None, None
    parts = res.stdout.strip().split("|")
    enemy = parts[0].strip() if len(parts) > 0 else ""
    weapon = parts[1].strip() if len(parts) > 1 else ""
    special_play = parts[2].strip() if len(parts) > 2 else ""
    custom_title = parts[3].strip() if len(parts) > 3 else ""
    return enemy, weapon, special_play, custom_title

def extract_action_thumbnail(video_path: str, output_path: str = None, focus_window: tuple = None) -> str:
    """
    Scans video frames to extract an action thumbnail featuring an upclose enemy,
    combat action, damage dealt/produced, and weapon discharge.
    When focus_window=(t_s, t_e) is provided, strongly biases selection toward
    the climax action window (while still allowing nearby intense frames).
    """
    if not output_path:
        output_path = f"/tmp/thumb_{int(time.time())}.jpg"
    duration = 10.0
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", video_path],
            capture_output=True,
            text=True,
            check=True
        )
        duration = float(res.stdout.strip())
    except Exception:
        pass

    try:
        import cv2
        import numpy as np

        cap = cv2.VideoCapture(video_path)
        fps = cap.get(cv2.CAP_PROP_FPS) or 60.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))

        best_t = max(1.0, duration * 0.5)
        best_score = -1.0
        best_frame = None

        step = max(1, int(fps * 0.12))
        if focus_window and len(focus_window) >= 2 and focus_window[1] > focus_window[0]:
            start_frame = max(0, int(fps * max(0.2, focus_window[0] - 0.5)))
            end_frame = min(total_frames, max(start_frame + 1, int(fps * min(duration, focus_window[1] + 0.8))))
        else:
            start_frame = int(fps * 0.8)
            end_frame = max(start_frame + 1, int(total_frames * 0.95))

        for fno in range(start_frame, end_frame, step):
            t = fno / fps
            cap.set(cv2.CAP_PROP_POS_FRAMES, fno)
            ret, frame = cap.read()
            if not ret:
                break
            h, w, _ = frame.shape

            # Focus on center 50% width and 60% height (crosshair & target duel area)
            center = frame[int(h * 0.20):int(h * 0.80), int(w * 0.25):int(w * 0.75)]
            hsv = cv2.cvtColor(center, cv2.COLOR_BGR2HSV)

            # High-saturation and bright enemy models (bright green, yellow, red, cyan)
            sat = hsv[:, :, 1]
            val = hsv[:, :, 2]
            enemy_mask = (sat > 95) & (val > 115)
            enemy_pixels = int(np.sum(enemy_mask))

            # Edge density (sparks, damage numbers, rail rings, weapon flashes, hit explosions)
            gray = cv2.cvtColor(center, cv2.COLOR_BGR2GRAY)
            edges = cv2.Canny(gray, 60, 160)
            edge_pixels = int(np.sum(edges > 0))

            score = (enemy_pixels * 1.8) + edge_pixels
            if focus_window and focus_window[0] <= t <= focus_window[1]:
                score *= 1.35
            if score > best_score:
                best_score = score
                best_t = t
                best_frame = frame

        cap.release()

        if best_frame is not None and best_score > 5000:
            cv2.imwrite(output_path, best_frame, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
            print(f"[Thumbnail] Selected enemy close-up action frame at {best_t:.2f}s (score: {int(best_score)}).")
            return output_path

    except Exception as e:
        print("Action thumbnail selection notice:", e)

    # Fallback if scanning fails
    seek_time = max(1.0, duration * 0.55)
    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{seek_time:.2f}",
        "-i", video_path,
        "-vf", "thumbnail=30",
        "-frames:v", "1",
        "-q:v", "2",
        output_path
    ]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    return output_path

CHIME_REFS = [
    os.path.expanduser("~/.local/share/Steam/steamui/sounds/desktop_toast_default.wav.orig"),
    os.path.expanduser("~/.local/share/Steam/steamui/sounds/desktop_toast_short.wav.orig"),
    os.path.expanduser("~/.local/share/Steam/steamui/sounds/recording_highlight.wav.orig"),
    os.path.expanduser("~/.local/share/Steam/steamui/sounds/deck_ui_toast.wav.orig"),
]

def detect_recording_chime(video_path: str, dur: float, threshold: float = 1200.0, scan_window: float = 1.8):
    """
    Scans the trailing end of the video audio (last 1.8s) for Steam Keypad + notification/recording chimes.
    Returns (t_event, corr_score, ref_name) if a chime is found, else None.
    """
    if dur < 2.0:
        return None
    start_t = max(0.0, dur - scan_window)
    wav_path = f"/tmp/chime_check_{os.getpid()}_{int(time.time() * 1000)}.wav"
    cmd = [
        "ffmpeg", "-y", "-ss", f"{start_t:.3f}",
        "-i", video_path,
        "-vn", "-ac", "2", "-ar", "44100",
        "-c:a", "pcm_s16le", wav_path
    ]
    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if res.returncode != 0 or not os.path.exists(wav_path):
        return None
    try:
        import wave, struct, math
        with wave.open(wav_path, "rb") as w:
            n_frames = w.getnframes()
            if n_frames < 4410:  # at least 0.1s
                return None
            samples = struct.unpack(f"<{n_frames * 2}h", w.readframes(n_frames))
            mono = [(samples[i] + samples[i+1]) / 2.0 for i in range(0, len(samples), 2)]
            audio_ds = mono[::8]

        detected_events = []
        for ref_path in CHIME_REFS:
            if not os.path.exists(ref_path):
                continue
            with wave.open(ref_path, "rb") as rw:
                r_ch = rw.getnchannels()
                r_sr = rw.getframerate()
                r_frames = rw.getnframes()
                r_samples = struct.unpack(f"<{r_frames * r_ch}h", rw.readframes(r_frames))
                if r_ch == 2:
                    r_mono = [(r_samples[i] + r_samples[i+1]) / 2.0 for i in range(0, len(r_samples), 2)]
                else:
                    r_mono = [float(s) for s in r_samples]
                r_ds = r_mono[::8]
                sub_sr = r_sr // 8
                r_energy = math.sqrt(sum(x * x for x in r_ds)) + 1e-9
                ref_norm = [x / r_energy for x in r_ds]

            L = len(ref_norm)
            if len(audio_ds) < L:
                continue
            best_corr = 0.0
            best_idx = 0
            for i in range(0, len(audio_ds) - L, 4):
                c = sum(audio_ds[i+j] * ref_norm[j] for j in range(0, L, 4))
                if abs(c) > best_corr:
                    best_corr = abs(c)
                    best_idx = i
            if best_corr >= threshold:
                t_event = start_t + (best_idx / sub_sr)
                detected_events.append((t_event, best_corr, os.path.basename(ref_path)))

        if detected_events:
            # Return the highest correlation detected event
            detected_events.sort(key=lambda x: -x[1])
            return detected_events[0]
    except Exception as e:
        print(f"Chime detection warning: {e}")
    finally:
        if os.path.exists(wav_path):
            try:
                os.remove(wav_path)
            except OSError:
                pass
    return None

def detect_clip_cut_point(video_path: str, player_name: str = "Player", cutoff_delay: float = 0.5, check_chime: bool = True, check_ocr: bool = True) -> tuple:
    """
    Analyzes clip using unified OCR timeline and audio cross-correlation to detect:
      1. Steam Keypad + recording notification chime (cuts immediately before the chime)
      2. Player death (Fragged by, Following, You were fragged, You died, killfeed death, scoreboard footer death)
      3. Round win / completion (wins the round, roundlimit hit, match summary)
      4. Respawn / scoreboard countdown (Round Begins in, Round starts in, Begins in, Spectators)
    Guards against brief mid-round Tab scoreboard peeks while the player is still alive.
    Maintains >= 1.2s aftermath after final action/win/death.
    Returns:
      (should_cut: bool, cut_duration: float, total_duration: float, reason: str)
    """
    try:
        import cv2

        cap = cv2.VideoCapture(video_path)
        fps = cap.get(cv2.CAP_PROP_FPS) or 60.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        cap.release()
        if total_frames <= 0:
            return False, 0.0, 0.0, "Could not open clip"

        dur = total_frames / fps
        if dur < 2.5:
            return False, dur, dur, "Clip very short"

        death_events = []
        frag_events = []
        win_events = []
        respawn_events = []

        if check_ocr:
            tl = analyze_video_timeline(video_path, player_name=player_name)
            death_events = [(t, txt, src) for (t, txt, src) in tl.get("death_events", [])]
            frag_events = [(fo["t"], fo["victim"] or "frag") for fo in tl.get("frag_onsets", []) if fo.get("source") != "preclip"]
            win_events = list(tl.get("win_events", []))
            respawn_events = list(tl.get("respawn_events", []))

        # Determine the initial countdown / warmup phase at the start of the clip
        initial_countdown_end = 0.0
        respawn_events.sort(key=lambda x: x[0])
        if respawn_events and respawn_events[0][0] <= 3.5:
            last_rc = respawn_events[0][0]
            for (t, txt) in respawn_events:
                if t - last_rc <= 2.0:
                    last_rc = t
                    initial_countdown_end = t
                else:
                    break

        # Filter win events: ignore stale wins if frags occur later!
        relevant_win = None
        for (t, txt) in win_events:
            if any(tf > t + 1.5 for (tf, _) in frag_events):
                continue
            if relevant_win is None or t < relevant_win[0]:
                relevant_win = (t, txt)

        # Filter deaths: ignore stale pre-round deaths & brief Tab scoreboard peeks while alive
        relevant_death = None
        for (t, txt, src) in death_events:
            if t <= max(2.5, initial_countdown_end + 1.0):
                continue
            if any(tf > t + 1.5 for (tf, _) in frag_events):
                continue
            if relevant_win and t >= relevant_win[0] - 0.5:
                continue
            if relevant_win and t < relevant_win[0]:
                continue
            if src == "scoreboard_peek":
                # Only treat a scoreboard 'Fragged by' as death if confirmed by killfeed/Following or sustained through end of clip
                sustained_end = any(t2 >= dur - 2.0 for t2, _, _ in death_events if t2 >= t)
                confirmed = any(src2 in ("killfeed", "center_banner") and abs(t2 - t) <= 1.5 for t2, _, src2 in death_events)
                if not confirmed and not sustained_end:
                    continue
            if relevant_death is None or t < relevant_death[0]:
                relevant_death = (t, txt)

        # Filter respawn countdowns: ignore initial pre-round countdown and any events before death/frags/wins
        first_respawn = None
        min_respawn_t = max(10.0, initial_countdown_end + 1.0)
        if relevant_death:
            min_respawn_t = max(min_respawn_t, relevant_death[0])
        if frag_events:
            min_respawn_t = max(min_respawn_t, max(tf for tf, _ in frag_events))
        if relevant_win:
            min_respawn_t = max(min_respawn_t, relevant_win[0])

        for (t, txt) in respawn_events:
            if t < min_respawn_t:
                continue
            if first_respawn is None or t < first_respawn[0]:
                first_respawn = (t, txt)

        cut_t = dur
        reason = "Full clip"
        should_cut = False

        # Keep at least 1.2s (or configured death_cutoff_delay) after death / action / round win to see chat comments
        effective_delay = max(1.2, float(cutoff_delay))

        if relevant_win:
            w_cut = max(2.5, min(dur, round(relevant_win[0] + max(3.5, effective_delay + 2.0), 2)))
            if first_respawn and first_respawn[0] > relevant_win[0]:
                r_cut = max(2.5, min(dur, round(max(first_respawn[0] - 0.2, relevant_win[0] + effective_delay), 2)))
                cut_t = min(w_cut, r_cut)
                reason = f"Round win: {relevant_win[1]}"
                should_cut = True
            elif w_cut < dur - 0.15:
                cut_t = w_cut
                reason = f"Round win: {relevant_win[1]}"
                should_cut = True
        elif relevant_death:
            d_cut = max(2.5, min(dur, round(relevant_death[0] + effective_delay, 2)))
            if d_cut < cut_t - 0.15:
                cut_t = d_cut
                reason = f"Player death: {relevant_death[1]}"
                should_cut = True
        elif first_respawn:
            last_frag_t = max([tf for (tf, _) in frag_events], default=0.0)
            min_post_action = last_frag_t + effective_delay
            r_cut = max(2.5, min(dur, round(max(first_respawn[0] - 0.2, min_post_action), 2)))
            if r_cut < cut_t and r_cut < dur - 0.2:
                cut_t = r_cut
                reason = f"Respawn countdown: {first_respawn[1]}"
                should_cut = True

        if check_chime:
            chime_res = detect_recording_chime(video_path, dur)
            if chime_res:
                t_chime, chime_score, chime_name = chime_res
                chime_cut = max(2.5, round(t_chime - 0.05, 2))
                if chime_cut < cut_t:
                    cut_t = chime_cut
                    reason = f"Recording chime ({chime_name}) at {t_chime:.2f}s"
                    should_cut = True

        return should_cut, cut_t, dur, reason

    except Exception as e:
        print(f"Cut detection warning on {video_path}: {e}")
        return False, 0.0, 0.0, str(e)

# Backward-compatibility alias
detect_clip_death = detect_clip_cut_point

QUAKE_COLOR_MAP = {
    '0': '&H000000&',  # Black
    '1': '&H0000FF&',  # Red
    '2': '&H00FF00&',  # Green
    '3': '&H00FFFF&',  # Yellow
    '4': '&HFF6633&',  # Blue
    '5': '&HFFFF00&',  # Cyan
    '6': '&HFF00FF&',  # Magenta / Pink
    '7': '&HFFFFFF&',  # White
    '8': '&H0080FF&',  # Orange
    '9': '&H7F7F7F&',  # Grey
}

def load_quake_chat_binds() -> dict:
    ql_root = Path.home() / '.local/share/Steam/steamapps/common/Quake Live'
    cfg_paths = sorted(list(ql_root.glob('*/baseq3/repconfig.cfg')) + list(ql_root.glob('*/baseq3/autoexec.cfg')))
    binds = {}
    for p in cfg_paths:
        if p.exists():
            try:
                with open(p, 'r', encoding='latin1', errors='ignore') as f:
                    for line in f:
                        m = re.search(r'bind\s+\S+\s+\"say(?:_team)?\s+(.+?)\"', line, re.I)
                        if m:
                            raw = m.group(1).strip()
                            clean = re.sub(r'\^[0-9a-zA-Z]', '', raw).strip().lower()
                            norm = re.sub(r'[^a-zA-Z0-9]', '', clean)
                            if norm:
                                binds[norm] = raw
            except Exception:
                pass
    return binds

def detect_crop_quake_color(crop) -> str:
    """
    Analyzes pixel HSV values in a cropped text region from Quake Live
    and maps the dominant text color to Quake color code ('0'-'9').
    """
    if crop is None or crop.size == 0:
        return "7"
    import cv2
    import numpy as np
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    v = hsv[:, :, 2]
    s = hsv[:, :, 1]
    h = hsv[:, :, 0]
    mask = v > 65
    if np.sum(mask) < 5:
        return "7"
    s_vals = s[mask]
    h_vals = h[mask]
    if np.median(s_vals) < 40:
        return "7"
    med_h = np.median(h_vals)
    if med_h <= 12 or med_h >= 165:
        return "1"  # Red
    elif 13 <= med_h <= 34:
        return "3"  # Yellow
    elif 35 <= med_h <= 85:
        return "2"  # Green
    elif 86 <= med_h <= 105:
        return "5"  # Cyan
    elif 106 <= med_h <= 135:
        return "4"  # Blue
    elif 136 <= med_h <= 164:
        return "6"  # Magenta
    return "7"

def enrich_detected_quake_text(raw_ocr_text: str, binds: dict, player_name: str = "Player", roi=None, boxes=None) -> str:
    txt = raw_ocr_text.strip()
    m_player = re.match(r'^' + re.escape(player_name) + r'\s*:\s*(.*)', txt, re.I)
    if m_player:
        p_name = player_name
        msg = m_player.group(2).strip()
        msg_norm = re.sub(r'[^a-zA-Z0-9]', '', msg.lower())
        if binds and msg_norm in binds:
            return f"^7{p_name}: {binds[msg_norm]}"
        if binds:
            for norm_key, raw_bind in binds.items():
                if norm_key in msg_norm or msg_norm in norm_key:
                    return f"^7{p_name}: {raw_bind}"

    m_rw = re.search(r'RED\s*TEAM[A-Za-z]?\s+WINS\s+the\s+round!?(.*)', txt, re.I)
    if m_rw:
        rem = m_rw.group(1).strip()
        rem_str = f" ^7{rem}" if rem else ""
        return f"^1RED TEAM ^3WINS the round!{rem_str}"

    m_bw = re.search(r'BLUE\s*TEAM[A-Za-z]?\s+WINS\s+the\s+round!?(.*)', txt, re.I)
    if m_bw:
        rem = m_bw.group(1).strip()
        rem_str = f" ^7{rem}" if rem else ""
        return f"^4BLUE TEAM ^3WINS the round!{rem_str}"

    if re.search(r'RED\s+TEAM\s+(leads|wins)', txt, re.I):
        return f"^1{txt}"
    if re.search(r'BLUE\s+TEAM\s+(leads|wins)', txt, re.I):
        return f"^4{txt}"
    if re.search(r'(round\s+draw|tie\s+match)', txt, re.I):
        return f"^3{txt}"
    if re.search(r'fight!?', txt, re.I):
        return "^1FIGHT!"
    if re.search(r'round\s+\d+', txt, re.I):
        return f"^3{txt}"

    crop = None
    if roi is not None and boxes:
        all_pts = [p for b in boxes for p in b]
        x_min = max(0, int(min(p[0] for p in all_pts)))
        x_max = min(roi.shape[1], int(max(p[0] for p in all_pts)))
        y_min = max(0, int(min(p[1] for p in all_pts)))
        y_max = min(roi.shape[0], int(max(p[1] for p in all_pts)))
        crop = roi[y_min:y_max, x_min:x_max]

    # Team chat: (Player) (Location): Message
    m_tc = re.match(r'^\(([^)]+)\)\s*\(([^)]+)\)\s*:\s*(.*)', txt)
    if m_tc:
        p_name, loc, msg = m_tc.group(1), m_tc.group(2), m_tc.group(3)
        if crop is not None and crop.shape[1] > 10:
            w_tot = crop.shape[1]
            p_end = int(w_tot * (len(p_name) + 2) / len(txt))
            loc_end = int(w_tot * (len(p_name) + len(loc) + 5) / len(txt))
            c_p = detect_crop_quake_color(crop[:, :p_end])
            c_loc = detect_crop_quake_color(crop[:, p_end:loc_end])
            c_msg = detect_crop_quake_color(crop[:, loc_end:])
        else:
            c_p, c_loc, c_msg = "7", "3", "5"
        c_loc = "3" if c_loc == "7" else c_loc
        c_msg = "5" if c_msg == "7" else c_msg
        return f"^{c_p}({p_name}) ^{c_loc}({loc}): ^{c_msg}{msg}"

    # Public say chat: Sender: Message
    if ":" in txt:
        colon_idx = txt.find(":")
        sender = txt[:colon_idx].strip()
        msg = txt[colon_idx + 1:].strip()
        if crop is not None and crop.shape[1] > 10:
            w_tot = crop.shape[1]
            split_x = int(w_tot * (colon_idx + 1) / len(txt))
            c_sender = detect_crop_quake_color(crop[:, :split_x])
            c_msg = detect_crop_quake_color(crop[:, split_x:])
        else:
            c_sender, c_msg = "7", "2"
        if c_msg == "7":
            c_msg = "2"  # Quake Live default say chat text is green
        return f"^{c_sender}{sender}: ^{c_msg}{msg}"

    c = detect_crop_quake_color(crop) if crop is not None else "7"
    return f"^{c}{txt}"

def format_quake_text_to_ass(raw_text: str, max_line_len: int = 36) -> str:
    """
    Parses Quake caret color codes (^0 to ^9) and produces an ASS formatted dialogue string.
    If longer than max_line_len characters, neatly wraps at word boundaries using \\N.
    Retains active font colors across line breaks, drop shadow, and typography.
    """
    chars_with_colors = []
    current_color = '7'
    i = 0
    while i < len(raw_text):
        if raw_text[i] == '^' and i + 1 < len(raw_text) and raw_text[i+1].isalnum():
            code = raw_text[i+1].lower()
            if code in QUAKE_COLOR_MAP:
                current_color = code
            i += 2
        else:
            chars_with_colors.append((raw_text[i], current_color))
            i += 1

    if not chars_with_colors:
        return ''

    plain_text = ''.join(c for c, _ in chars_with_colors)

    lines_char_slices = []
    if len(plain_text) <= max_line_len:
        lines_char_slices.append((0, len(plain_text)))
    else:
        words = []
        cur_word_start = 0
        for idx, (ch, _) in enumerate(chars_with_colors):
            if ch.isspace():
                if idx > cur_word_start:
                    words.append((cur_word_start, idx))
                cur_word_start = idx + 1
        if cur_word_start < len(chars_with_colors):
            words.append((cur_word_start, len(chars_with_colors)))

        line_start = 0
        last_end = 0
        for w_start, w_end in words:
            if last_end == 0:
                line_start = w_start
                last_end = w_end
            elif (w_end - line_start) <= max_line_len:
                last_end = w_end
            else:
                lines_char_slices.append((line_start, last_end))
                line_start = w_start
                last_end = w_end
        if last_end > line_start:
            lines_char_slices.append((line_start, last_end))

    ass_parts = []
    active_ass_color = None

    for line_idx, (s_idx, e_idx) in enumerate(lines_char_slices):
        if line_idx > 0:
            ass_parts.append(r'\N')
            active_ass_color = None

        for ch, col in chars_with_colors[s_idx:e_idx]:
            col_hex = QUAKE_COLOR_MAP.get(col, '&HFFFFFF&')
            if col_hex != active_ass_color:
                ass_parts.append(f'{{\\c{col_hex}}}')
                active_ass_color = col_hex
            if ch == '{':
                ass_parts.append(r'\{')
            elif ch == '}':
                ass_parts.append(r'\}')
            elif ch == '\\':
                ass_parts.append(r'\\')
            else:
                ass_parts.append(ch)

    return ''.join(ass_parts)

def generate_chat_subtitles(video_path: str, max_duration: float = None, player_name: str = "Player") -> str:
    """
    Scans the lower-left chat and system message region of the video.
    If chat or round announcements are detected (which would otherwise be cropped
    out in a 9:16 vertical YouTube Short), generates a temporary ASS subtitle file
    to display messages with the exact in-game font size, authentic Quake colors,
    and drop shadow, wrapping longer lines to fit the vertical Shorts format.
    Returns path to temporary .ass file, or None if no chat text found.
    """
    try:
        import cv2

        engine = get_ocr_engine()
        cap = cv2.VideoCapture(video_path)
        fps = cap.get(cv2.CAP_PROP_FPS) or 60.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if total_frames <= 0:
            cap.release()
            return None

        dur = total_frames / fps
        limit_time = min(dur, max_duration) if max_duration else dur

        step_frames = max(1, int(fps * 0.3))
        detections = []
        binds = load_quake_chat_binds()

        for fno in range(0, total_frames, step_frames):
            t = fno / fps
            if t > limit_time:
                break
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
            ret, frame = cap.read()
            if not ret:
                break
            h, w, _ = frame.shape

            # Left chat zone (lower-left quadrant)
            roi = frame[int(h * 0.70):int(h * 0.96), 0:int(w * 0.35)]
            res, _ = engine(roi)

            # Group items on the same horizontal line
            lines = []
            for box, txt, _ in sorted(res or [], key=lambda item: (min(p[1] for p in item[0]), min(p[0] for p in item[0]))):
                tc = txt.strip()
                if len(tc) < 2:
                    continue
                y_mid = (min(p[1] for p in box) + max(p[1] for p in box)) / 2
                x_min = min(p[0] for p in box)
                merged = False
                for line in lines:
                    if abs(line['y_mid'] - y_mid) < 25:
                        line['items'].append((x_min, tc, box))
                        merged = True
                        break
                if not merged:
                    lines.append({'y_mid': y_mid, 'items': [(x_min, tc, box)]})

            for line in lines:
                sorted_items = sorted(line['items'], key=lambda x: x[0])
                line_txt = ' '.join(t for _, t, _ in sorted_items).strip()
                if len(line_txt) < 3 or line_txt.isdigit() or not re.search(r'[A-Za-z]', line_txt):
                    continue
                # Skip spectator list, warmup, queue status, and chat typing prompt
                if re.match(r'^(spectators|warmup|\[s\]|queue|say\s*team|say\s*teah|say\b|\[\d+\])\b', line_txt, re.I):
                    continue
                boxes = [b for _, _, b in sorted_items]
                enriched = enrich_detected_quake_text(line_txt, binds, player_name, roi=roi, boxes=boxes)
                detections.append((t, enriched))

        cap.release()

        if not detections:
            return None

        # Group detections by unique active messages over time
        active_msgs = {}
        completed_msgs = []

        for t, txt in detections:
            norm_txt = re.sub(r'[^a-zA-Z0-9]', '', txt.lower())
            if not norm_txt:
                continue
            matched_key = None
            for k in active_msgs:
                if norm_txt == k or (len(norm_txt) >= 6 and norm_txt in k) or (len(k) >= 6 and k in norm_txt):
                    matched_key = k
                    break
            if matched_key:
                if t - active_msgs[matched_key]["last"] <= 2.0:
                    active_msgs[matched_key]["last"] = t
                    active_msgs[matched_key]["variants"][txt] += 1
                    continue
                else:
                    completed_msgs.append(active_msgs.pop(matched_key))

            active_msgs[norm_txt] = {"start": t, "last": t, "variants": Counter([txt])}

        for item in active_msgs.values():
            completed_msgs.append(item)

        events = []
        for c in completed_msgs:
            if c["last"] - c["start"] >= 0.2:
                best_txt = c["variants"].most_common(1)[0][0]
                if re.search(r'mapmanager|history\s*\(', best_txt, re.I):
                    continue
                events.append((c["start"], min(limit_time, max(c["start"] + 3.0, c["last"] + 1.5)), best_txt))

        events.sort(key=lambda x: x[0])

        if not events:
            return None

        # Prevent libass vertical stacking from climbing into the gameplay viewport:
        # cap concurrent active dialogues to at most 2 at any instant.
        capped_events = []
        for s_t, e_t, txt in events:
            active_idxs = [i for i, (cs, ce, _) in enumerate(capped_events) if ce > s_t + 0.02]
            while len(active_idxs) >= 2:
                oldest_i = active_idxs.pop(0)
                os_t, oe_t, otxt = capped_events[oldest_i]
                capped_events[oldest_i] = (os_t, max(os_t + 0.4, s_t), otxt)
            capped_events.append((s_t, e_t, txt))
        events = capped_events

        def format_ass_time(sec: float) -> str:
            h = int(sec // 3600)
            m = int((sec % 3600) // 60)
            s = sec % 60
            return f"{h}:{m:02d}:{s:05.2f}"

        ass_lines = [
            "[Script Info]",
            "ScriptType: v4.00+",
            "PlayResX: 1440",
            "PlayResY: 2560",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            "Style: Chat, Noto Sans, 56, &H00FFFFFF, &H000000FF, &H00000000, &H80000000, 1, 0, 0, 0, 100, 100, 0, 0, 1, 2.5, 2, 1, 60, 60, 225, 1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"
        ]

        for s_t, e_t, raw_val in events:
            ass_formatted = format_quake_text_to_ass(raw_val, max_line_len=36)
            ass_lines.append(f"Dialogue: 0, {format_ass_time(s_t)}, {format_ass_time(e_t)}, Chat, , 60, 60, 225, , {ass_formatted}")

        ass_path = f"/tmp/shorts_chat_{int(time.time() * 1000)}.ass"
        with open(ass_path, "w", encoding="utf-8") as f:
            f.write("\n".join(ass_lines) + "\n")

        print(f"[Chat Overlay] Generated subtitle overlay for {len(events)} chat event(s).")
        return ass_path

    except Exception as e:
        print(f"Chat subtitle extraction error on {video_path}: {e}")
        return None

QUAKE_PK3_PATH = Path.home() / ".local/share/Steam/steamapps/common/Quake Live/baseq3/pak00.pk3"

def extract_quake_sound_to_temp(rel_path: str, out_name: str = None) -> str:
    """Extracts an audio file directly from Quake Live pak00.pk3 to /tmp."""
    if not QUAKE_PK3_PATH.exists():
        return None
    try:
        import zipfile
        out_file = Path(f"/tmp/{out_name or Path(rel_path).name}")
        if out_file.exists() and out_file.stat().st_size > 100:
            return str(out_file)
        with zipfile.ZipFile(QUAKE_PK3_PATH, "r") as zf:
            if rel_path in zf.namelist():
                out_file.write_bytes(zf.read(rel_path))
                return str(out_file)
    except Exception as e:
        print(f"Quake PK3 sound extraction notice ({rel_path}): {e}")
    return None

def get_action_excitement_metadata(weapon: str = "", feat: str = "", title: str = "") -> dict:
    w = (weapon or "").lower()
    f = (feat or "").lower()
    t = (title or "").lower()

    vo = "sound/vo/holy_shit.ogg"
    emojis = ["😱", "🤯", "💥"]
    banner_main = "INSANE COMBAT PLAY!"
    banner_sub = "QUAKE LIVE HIGHLIGHT"

    if "400" in t or "400" in f or "quad" in t or "quad" in f:
        vo = "sound/vo/holy_shit.ogg"
        emojis = ["😱", "🤯", "💥"]
        banner_main = "400 DAMAGE! (100 x 4)"
        banner_sub = "QUAD-HIT GRENADE"
    elif "midair" in f or "midair" in t or "air rocket" in f or "air rocket" in t:
        vo = "sound/vo/midair1.ogg"
        emojis = ["🚀", "🎯", "💥"]
        banner_main = "MIDAIR PREDICTION!"
        banner_sub = "MIDAIR RAIL FLICK" if "rail" in w else "AIR DIRECT HIT"
    elif "headshot" in f or "headshot" in t:
        vo = "sound/vo/headshot.ogg"
        emojis = ["🎯", "💀", "🤯"]
        banner_main = "HEADSHOT KILL!"
        banner_sub = "PINPOINT PRECISION"
    elif "perforated" in f or "perforated" in t or "collateral" in f or "double rail" in f:
        vo = "sound/vo/perforated.ogg"
        emojis = ["🎯", "💥", "⚡"]
        banner_main = "PERFORATED!"
        banner_sub = "COLLATERAL RAILGUN HIT"
    elif "impressive" in f or "impressive" in t or "3 rails" in t or "consecutive rails" in f:
        vo = "sound/vo/impressive1.ogg"
        emojis = ["⚡", "🎯", "💀"]
        banner_main = "IMPRESSIVE ACCURACY!"
        banner_sub = "PINPOINT RAILGUN HIT"
    elif "first frag" in f or "first frag" in t:
        vo = "sound/vo/first_frag.ogg"
        emojis = ["⚡", "💀", "🔥"]
        banner_main = "FIRST FRAG!"
        banner_sub = "INSTANT OPENING ELIMINATION"
    elif "combo kill" in f or "combo kill" in t:
        vo = "sound/vo/combokill1.ogg"
        emojis = ["💥", "⚡", "🔥"]
        banner_main = "COMBO KILL!"
        banner_sub = "MULTI-WEAPON EXECUTION"
    elif "rampage" in f or "rampage" in t:
        vo = "sound/vo/rampage1.ogg"
        emojis = ["🔥", "💀", "⚡"]
        banner_main = "RAMPAGE!"
        banner_sub = "UNSTOPPABLE FRAG STREAK"
    elif "revenge" in f or "revenge" in t:
        vo = "sound/vo/revenge1.ogg"
        emojis = ["💀", "🔥", "⚡"]
        banner_main = "REVENGE FRAG!"
        banner_sub = "PAYBACK DELIVERED"
    elif "accuracy" in f or "accuracy" in t:
        vo = "sound/vo/accuracy.ogg"
        emojis = ["🎯", "⚡", "🔥"]
        banner_main = "ACCURACY MEDAL!"
        banner_sub = "SURGICAL PRECISION"
    elif "telefrag" in f or "telefrag" in t or "telefrag" in w:
        vo = "sound/vo/holy_shit.ogg"
        emojis = ["🌀", "💀", "🤯"]
        banner_main = "DISGUSTING TELEFRAG!"
        banner_sub = "WRONG PLACE, WRONG TIME"
    elif "gauntlet" in w or "humiliation" in f or "humiliation" in t:
        vo = "sound/vo/humiliation1.ogg"
        emojis = ["🥊", "💀", "🤣"]
        banner_main = "HUMILIATION!"
        banner_sub = "GAUNTLET MELEE FINISH"
    elif "two frags" in f or "excellent" in f or "excellent" in t:
        vo = "sound/vo/excellent1.ogg"
        emojis = ["💀", "⚡", "🔥"]
        banner_main = "EXCELLENT MEDAL!"
        banner_sub = "TWO FAST FRAGS"
    elif "double frag" in f or "double frag" in t:
        vo = "sound/vo/2_frags.ogg"
        emojis = ["💀", "⚡", "🔥"]
        banner_main = "DOUBLE FRAG!"
        banner_sub = "TWO ELIMINATIONS"
    elif "two direct rockets" in t or "2 direct rockets" in t or "rockets to the face" in t or "two direct rockets" in f or "2 direct rockets" in f or "rockets to the face" in f:
        vo = "sound/vo/holy_shit.ogg"
        emojis = ["🚀", "💥", "💀"]
        banner_main = "2 DIRECT ROCKETS TO THE FACE!"
        banner_sub = "ROCKET LAUNCHER (100 + 100 DMG)"
    elif "plasma" in w or "plasma" in t or "plasma" in f:
        vo = "sound/vo/holy_shit.ogg"
        emojis = ["🟣", "⚡", "💀"]
        banner_main = "MELTED BY PLASMA GUN!"
        banner_sub = "HUNTED DOWN AFTER RUNNING AWAY" if ("run" in t or "run" in f or "hunt" in t) else "PLASMA FINISH"
    elif "shotgun" in w:
        vo = "sound/vo/holy_shit.ogg"
        emojis = ["💥", "💀", "🔥"]
        banner_main = "POINT-BLANK SHOTGUN!"
        banner_sub = "CLEAN BUCKSHOT FINISH"
    elif "lightning" in w:
        vo = "sound/vo/holy_shit.ogg"
        emojis = ["⚡", "🔥", "💀"]
        banner_main = "LIGHTNING MELTDOWN!"
        banner_sub = "LASER SHAFT TRACKING"
    elif "grenade" in w:
        vo = "sound/vo/holy_shit.ogg"
        emojis = ["💣", "💥", "🎯"]
        banner_main = "DIRECT GRENADE HIT!"
        banner_sub = "GRENADE LAUNCHER"
    elif "rocket" in w or "rocket" in t:
        vo = "sound/vo/holy_shit.ogg"
        emojis = ["🚀", "💥", "🎯"]
        banner_main = "DIRECT ROCKET HIT!"
        banner_sub = "ROCKET LAUNCHER"
    elif "lava" in t or "lava" in f:
        vo = "sound/vo/holy_shit.ogg"
        emojis = ["🌋", "⚡", "💀"]
        banner_main = "KNOCKED INTO LAVA!"
        banner_sub = "ENVIRONMENTAL ELIMINATION"
    elif "clutch duel" in f:
        vo = "sound/vo/holy_shit.ogg"
        emojis = ["💀", "🔥", "⚡"]
        banner_main = "INTENSE ARENA DUEL!"
        banner_sub = "CLUTCH COMBAT EXCHANGE"
    elif "clutch" in t or "clutch" in f or "round-ending" in f or "game-ending" in t or "game-ending" in f:
        vo = "sound/vo/holy_shit.ogg"
        emojis = ["🔥", "🏆", "💀"]
        banner_main = "CLUTCH ROUND WIN!"
        banner_sub = "ARENA DUEL VICTORY"
    elif "railgun" in w:
        vo = "sound/vo/impressive1.ogg"
        emojis = ["⚡", "🎯", "💀"]
        banner_main = "CLEAN RAILGUN HIT!"
        banner_sub = "RAILGUN"

    return {
        "vo_path": vo,
        "emojis": emojis,
        "banner_main": banner_main,
        "banner_sub": banner_sub
    }

def render_emoji_image(char: str, size: int = 220) -> Image.Image:
    font_path = "/usr/share/fonts/noto/NotoColorEmoji.ttf"
    if not os.path.exists(font_path):
        return None
    try:
        from PIL import Image, ImageDraw, ImageFont
        img = Image.new("RGBA", (140, 140), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        font = ImageFont.truetype(font_path, 109)
        draw.text((10, 10), char, font=font, embedded_color=True)
        bbox = img.getbbox()
        if bbox:
            cropped = img.crop(bbox)
            return cropped.resize((size, size), Image.Resampling.LANCZOS)
        return img.resize((size, size))
    except Exception as e:
        print(f"Emoji render error ({char}): {e}")
        return None

def _refine_impact_moment(video_path: str, t_cand: float, limit_time: float, tl: dict, player_name: str) -> tuple:
    """
    Runs a quick targeted 0.05s scan in [t_cand - 0.60, t_cand + 0.25] to pinpoint
    the exact onset frame of the frag/medal/impact and compute an accurate combat zoom center (cx, cy).
    """
    import cv2
    import numpy as np

    w = tl.get("w", 2560)
    h = tl.get("h", 1440)
    fps = tl.get("fps", 60.0)
    cx, cy = w // 2, int(h * 0.48)

    # Start with best spatial center from timeline damages/visual activity near t_cand
    dmg_near = [d for d in tl.get("raw_damage_events", []) if (t_cand - 0.55) <= d[0] <= (t_cand + 0.25)]
    if dmg_near:
        top_d = max(dmg_near, key=lambda d: d[1])
        cx, cy = top_d[2], top_d[3]
    else:
        vis_near = [v for v in tl.get("visual_activity", []) if (t_cand - 0.40) <= v[0] <= (t_cand + 0.25)]
        if vis_near:
            best_v = max(vis_near, key=lambda v: v[1])
            if best_v[1] > 300:
                cx, cy = best_v[2], best_v[3]

    win_s = max(0.0, t_cand - 0.60)
    win_e = min(limit_time, t_cand + 0.25)
    t_impact = t_cand

    try:
        cap = cv2.VideoCapture(video_path)
        f_lo = max(0, int(win_s * fps))
        f_hi = min(int(limit_time * fps), int(win_e * fps))
        step = max(1, int(round(fps * 0.05)))
        cap.set(cv2.CAP_PROP_POS_FRAMES, f_lo)

        engine = get_ocr_engine()
        first_banner_t = None
        first_medal_t = None
        best_dmg_val = -1
        best_vis_val = -1
        vis_peak_t = None

        fno = f_lo
        while fno <= f_hi:
            ret, frame = cap.read()
            if not ret:
                break
            if (fno - f_lo) % step == 0:
                t = fno / fps
                if first_medal_t is None and _detect_award_medals(frame):
                    first_medal_t = t

                # Check frag banner exact onset
                if first_banner_t is None:
                    frag_roi = frame[int(h * 0.13):int(h * 0.30), int(w * 0.22):int(w * 0.78)]
                    res_f, _ = engine(frag_roi)
                    for _, txt, _ in (res_f or []):
                        if re.search(r'(?:you\s*)?fragged\s+\S+', txt, re.I):
                            first_banner_t = t
                            break

                # Check visual explosion/target intensity & damage coords
                c_patch = frame[int(h * 0.25):int(h * 0.75), int(w * 0.25):int(w * 0.75)]
                hsv_c = cv2.cvtColor(c_patch, cv2.COLOR_BGR2HSV)
                flash_mask = ((hsv_c[:, :, 1] > 120) & (hsv_c[:, :, 2] > 165)).astype(np.uint8)
                vis_px = int(cv2.countNonZero(flash_mask))
                if vis_px > best_vis_val:
                    best_vis_val = vis_px
                    vis_peak_t = t
                    if best_dmg_val < 0 and vis_px > 200:
                        ys, xs = np.nonzero(flash_mask)
                        cx = int(np.mean(xs)) + int(w * 0.25)
                        cy = int(np.mean(ys)) + int(h * 0.25)

                # Check damage box coords only on coarse 0.15s steps inside the window
                if (fno - f_lo) % (step * 3) == 0:
                    center_roi = frame[int(h * 0.25):int(h * 0.72), int(w * 0.25):int(w * 0.75)]
                    res_c, _ = engine(center_roi)
                    for box, txt, _ in (res_c or []):
                        tc = txt.strip()
                        if tc.isdigit() and 15 <= int(tc) <= 450:
                            val = int(tc)
                            if val >= best_dmg_val:
                                best_dmg_val = val
                                cx = int((min(p[0] for p in box) + max(p[0] for p in box)) * 0.5) + int(w * 0.25)
                                cy = int((min(p[1] for p in box) + max(p[1] for p in box)) * 0.5) + int(h * 0.25)

            fno += 1
        cap.release()

        # Align t_impact to earliest confirmation onset (banner/medal), nudged by audio RMS peak right at impact
        onset_candidates = [x for x in (first_banner_t, first_medal_t) if x is not None]
        if onset_candidates:
            t_impact = min(onset_candidates)
        elif vis_peak_t is not None and best_vis_val > 800:
            t_impact = vis_peak_t

        # Audio impact peak within [t_impact - 0.22, t_impact + 0.10] (instantaneous hit/explosion sound)
        aud = [a for a in tl.get("audio_env", []) if (t_impact - 0.22) <= a[0] <= (t_impact + 0.10)]
        if aud:
            peak_a = max(aud, key=lambda a: a[1])
            avg_rms = sum(a[1] for a in tl["audio_env"]) / max(1, len(tl["audio_env"]))
            if peak_a[1] > avg_rms * 1.35:
                t_impact = peak_a[0]
    except Exception as e:
        print("Climax refinement notice:", e)

    # Clamp zoom center to sensible combat bounds so crop never drifts onto edges/ceiling
    cx = max(int(w * 0.28), min(int(w * 0.72), int(cx)))
    cy = max(int(h * 0.34), min(int(h * 0.64), int(cy)))
    return t_impact, cx, cy

def detect_action_climax_window(video_path: str, max_duration: float = None, player_name: str = None, return_details: bool = False) -> tuple:
    """
    Identifies the true climax window (t_start, t_end, cx, cy, best_score) using
    confirmed frags, verified medals, round wins, deduplicated damage hits, and audio/visual impact peaks.
    Never lets static pre-existing scoreboard/roster 'DEAD' entries hijack slow-motion timing.
    """
    try:
        if not player_name:
            player_name = load_config().get("player_name", "Player")

        tl = analyze_video_timeline(video_path, player_name=player_name, max_duration=max_duration)
        dur = tl.get("duration", 0.0)
        if dur <= 0:
            return None
        limit_time = tl.get("limit_time", dur)
        w = tl.get("w", 2560)
        h = tl.get("h", 1440)

        frag_onsets = [fo for fo in tl.get("frag_onsets", []) if fo.get("source") != "preclip"]
        medal_onsets = tl.get("medal_onsets", [])
        win_events = tl.get("win_events", [])
        dedup_damages = tl.get("damage_events", [])
        death_events = tl.get("death_events", [])

        FRAG_MEDALS = {
            "medal_midair", "medal_excellent", "medal_perforated", "medal_headshot",
            "medal_combokill", "medal_gauntlet", "medal_firstfrag", "medal_rampage",
            "medal_revenge", "medal_quadgod",
        }
        MEDAL_WEIGHTS = {
            "medal_midair": 240,
            "medal_excellent": 230,
            "medal_perforated": 230,
            "medal_headshot": 220,
            "medal_combokill": 210,
            "medal_gauntlet": 210,
            "medal_impressive": 180,
            "medal_firstfrag": 170,
            "medal_quadgod": 200,
            "medal_rampage": 170,
            "medal_revenge": 160,
            "medal_accuracy": 110,
        }

        candidates = []

        # 1. Score every genuine frag onset
        for idx, fo in enumerate(frag_onsets):
            tf = fo["t"]
            if tf >= limit_time - 0.15:
                continue
            sc = 220.0
            # Early warmup/opening frags (< 1.5s) are slightly discounted when a later frag exists
            if tf < 1.5 and idx < len(frag_onsets) - 1:
                sc -= 60.0

            # Medal synergy near this frag
            has_special_medal = False
            for tm, mk, _ in medal_onsets:
                if (tf - 0.8) <= tm <= (tf + 1.0):
                    sc += MEDAL_WEIGHTS.get(mk, 90)
                    has_special_medal = True

            # Round-ending frag bonus
            if any((tf - 0.3) <= tw <= (tf + 2.0) for tw, _ in win_events):
                sc += 140.0

            # Multi-frag combo bonus (2nd/finishing kill within 2.5s of previous kill)
            paired_start = None
            if idx > 0 and 0.2 <= (tf - frag_onsets[idx - 1]["t"]) <= 2.4:
                sc += 120.0
                if (tf - frag_onsets[idx - 1]["t"]) <= 1.35:
                    paired_start = frag_onsets[idx - 1]["t"]

            # High-damage hits leading right into the frag
            for td, dval, _, _ in dedup_damages:
                if (tf - 1.2) <= td <= (tf + 0.3):
                    if dval >= 380:
                        sc += 180.0
                    elif dval >= 95:
                        sc += 65.0
                    elif dval == 80:
                        sc += 50.0
                    elif dval >= 40:
                        sc += 20.0

            # Prefer finishing climax over earlier filler frags when excitement is comparable
            sc += tf * 2.5
            candidates.append({
                "score": sc,
                "t": tf,
                "paired_start": paired_start,
                "weapon": fo.get("weapon") or "",
                "is_frag": True,
                "has_medal": has_special_medal,
            })

        # 2. Score standalone medals (e.g. Impressive without frag)
        for tm, mk, _ in medal_onsets:
            if tm >= limit_time - 0.15:
                continue
            if any(abs(c["t"] - tm) <= 1.1 for c in candidates):
                continue
            sc = 150.0 + MEDAL_WEIGHTS.get(mk, 80) * 0.7 + tm * 1.5
            candidates.append({"score": sc, "t": tm, "paired_start": None, "weapon": "", "is_frag": (mk in FRAG_MEDALS), "has_medal": True})

        # 3. Score standalone high-damage events (e.g. 400 dmg nade, direct 100 rocket without kill)
        for td, dval, _, _ in dedup_damages:
            if td < 0.8 or td >= limit_time - 0.25:
                continue
            if any(abs(c["t"] - td) <= 1.2 for c in candidates):
                continue
            sc = float(dval) + td * 1.2
            if dval >= 380:
                sc += 180.0
            candidates.append({"score": sc, "t": td, "paired_start": None, "weapon": "", "is_frag": False, "has_medal": False})

        # 4. Fallback: player death duel or mid-clip visual flash peak
        if not candidates:
            late_deaths = [t for t, _, _ in death_events if 2.5 <= t < limit_time - 0.2]
            if late_deaths:
                candidates.append({"score": 80.0, "t": late_deaths[0], "paired_start": None, "weapon": "", "is_frag": False, "has_medal": False})
            else:
                vis = [v for v in tl.get("visual_activity", []) if 1.0 <= v[0] < limit_time - 0.4]
                if vis:
                    bv = max(vis, key=lambda v: v[1])
                    candidates.append({"score": 40.0, "t": bv[0], "paired_start": None, "weapon": "", "is_frag": False, "has_medal": False})
                else:
                    t_mid = max(0.5, limit_time * 0.65)
                    candidates.append({"score": 10.0, "t": t_mid, "paired_start": None, "weapon": "", "is_frag": False, "has_medal": False})

        winner = max(candidates, key=lambda c: c["score"])
        t_impact, cx, cy = _refine_impact_moment(video_path, winner["t"], limit_time, tl, player_name)
        best_score = int(round(winner["score"]))

        # Determine active weapon around climax to tailor anticipation lead-in
        wep_climax = winner["weapon"]
        if not wep_climax:
            near_w = Counter(
                wn for tw, wn in tl.get("weapon_timeline", [])
                if (t_impact - 0.70) <= tw <= (t_impact + 0.15) and wn != "Gauntlet"
            )
            if near_w:
                wep_climax = near_w.most_common(1)[0][0]

        # Per-clip varied, snappy slow-motion timing focused cleanly on the frag moment
        rng = random.Random(f"{Path(video_path).name}|{dur:.3f}|{t_impact:.3f}")
        is_projectile = any(k in (wep_climax or "").lower() for k in ("rocket", "grenade", "plasma", "bfg"))
        pre_pad = rng.uniform(0.22, 0.32) if is_projectile else rng.uniform(0.16, 0.25)
        post_pad = rng.uniform(0.24, 0.36)

        if winner["paired_start"] is not None:
            pre_lead = rng.uniform(0.16, 0.24)
            max_paired_span = rng.uniform(0.82, 1.08)
            anchor_end_t = max(t_impact, winner["t"])
            t_start = max(0.30, winner["paired_start"] - pre_lead)
            t_end = min(limit_time - 0.35, anchor_end_t + rng.uniform(0.24, 0.36))
            if (t_end - t_start) > max_paired_span:
                t_start = max(0.30, t_end - max_paired_span)
            if t_impact < t_start + 0.12:
                t_start = max(0.30, min(t_start, t_impact - 0.20))
        else:
            t_start = max(0.30, t_impact - pre_pad)
            t_end = min(limit_time - 0.35, t_impact + post_pad)
            # Preserve at least 0.50s of normal-speed aftermath when clip has trailing footage
            if (limit_time - t_impact) >= 1.05:
                t_end = min(t_end, limit_time - 0.50)

        if t_end <= t_start + 0.42:
            min_span = rng.uniform(0.48, 0.68)
            t_start = max(0.25, min(t_start, limit_time - (min_span + 0.15)))
            t_end = min(limit_time - 0.15, t_start + min_span)

        if return_details:
            return t_start, t_end, cx, cy, best_score, t_impact, bool(winner.get("is_frag", False))
        return t_start, t_end, cx, cy, best_score
    except Exception as e:
        print(f"Action climax detection notice: {e}")
        return None

def adjust_ass_for_slowmo(ass_path: str, t_start: float, t_end: float, repeat_factor: int) -> str:
    """
    Linearly scales ASS subtitle event timestamps to match slow-motion video expansion.
    """
    if not ass_path or not os.path.exists(ass_path):
        return ass_path
    def time_to_sec(ts):
        parts = ts.strip().split(":")
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    def sec_to_time(s):
        s = max(0.0, s)
        h = int(s // 3600)
        m = int((s % 3600) // 60)
        sec = s % 60
        return f"{h}:{m:02d}:{sec:05.2f}"

    def remap_t(t):
        if t <= t_start:
            return t
        elif t <= t_end:
            return t_start + (t - t_start) * repeat_factor
        else:
            return t + (repeat_factor - 1) * (t_end - t_start)

    out_lines = []
    try:
        with open(ass_path, "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("Dialogue:"):
                    parts = line.split(",", 9)
                    if len(parts) >= 10:
                        st = time_to_sec(parts[1])
                        et = time_to_sec(parts[2])
                        parts[1] = sec_to_time(remap_t(st))
                        parts[2] = sec_to_time(remap_t(et))
                        line = ",".join(parts)
                out_lines.append(line)

        adj_path = f"/tmp/adj_{int(time.time()*1000)}_{Path(ass_path).name}"
        with open(adj_path, "w", encoding="utf-8") as f:
            f.writelines(out_lines)
        return adj_path
    except Exception as e:
        print("Subtitle slowmo adjust notice:", e)
        return ass_path

def _build_atempo_chain(speed: float) -> str:
    """Builds a valid FFmpeg atempo filter chain for any positive playback speed."""
    s = max(0.05, float(speed))
    parts = []
    while s < 0.5:
        parts.append("atempo=0.5")
        s *= 2.0
    while s > 2.0:
        parts.append("atempo=2.0")
        s /= 2.0
    parts.append(f"atempo={s:.6f}")
    return ",".join(parts)

def render_action_slowmo_short(
    video_path: str,
    output_path: str,
    max_duration: float = None,
    subtitles_ass_path: str = None,
    include_hud: bool = True,
    target_lufs: float = -15.0,
    true_peak: float = -1.5,
    weapon: str = "",
    feat: str = "",
    title: str = "",
    slowmo_speed: float = 0.25,
    enable_zoom: bool = True,
    enable_emojis: bool = True,
    enable_audio_sfx: bool = True,
    action_climax_window: tuple = None,
    zoom_scale: float = 0.78
) -> bool:
    try:
        import cv2
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont

        cap = cv2.VideoCapture(video_path)
        fps = cap.get(cv2.CAP_PROP_FPS) or 60.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if total_frames <= 0:
            cap.release()
            return False

        dur = total_frames / fps
        limit_time = min(dur, max_duration) if max_duration else dur
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

        climax_data = action_climax_window or detect_action_climax_window(video_path, max_duration=limit_time, return_details=True)
        if not climax_data:
            cap.release()
            return False

        is_frag = bool(climax_data[6]) if len(climax_data) >= 7 else True
        if len(climax_data) >= 6:
            t_start, t_end, cx, cy, score, t_impact = climax_data[:6]
        else:
            t_start, t_end, cx, cy, score = climax_data[:5]
            t_impact = t_start + (t_end - t_start) * 0.42

        if t_start >= limit_time - 0.4:
            cap.release()
            return False

        f_limit = min(total_frames, int(round(fps * limit_time)))
        f_start = max(1, int(round(fps * t_start)))
        f_end = min(f_limit - 1, int(round(fps * t_end)))
        if f_end <= f_start:
            cap.release()
            return False

        # Frame-exact segment timestamps keep audio/video & subtitles locked to zero drift
        t_a_start = f_start / fps
        t_a_end = (f_end + 1) / fps
        t_a_limit = f_limit / fps

        repeat_factor = max(2, int(round(1.0 / max(0.1, slowmo_speed))))

        # 9:16 master canvas with scaled-back 8:7 wide gameplay viewport (1440x1260 at y=540..1800)
        out_w, out_h = 1440, 2560
        vp_w, vp_h, vp_y = 1440, 1260, 540

        std_h = min(h, int(round(h * 1288 / 1440))) if include_hud else h
        std_w = min(w, int(round(std_h * vp_w / vp_h)))
        std_h = int(round(std_w * vp_h / vp_w))
        std_x = (w - std_w) // 2
        std_y = 0

        should_zoom = bool(enable_zoom and is_frag)
        if should_zoom:
            z_sc = max(0.65, min(0.95, float(zoom_scale)))
            zoom_w = max(320, min(std_w, int(round(std_w * z_sc))))
            zoom_h = max(280, min(std_h, int(round(zoom_w * vp_h / vp_w))))
            zoom_cx = max(zoom_w // 2, min(w - zoom_w // 2, int(cx)))
            zoom_cy = max(zoom_h // 2, min(std_h - zoom_h // 2, int(cy)))
        else:
            zoom_w, zoom_h = std_w, std_h
            zoom_cx = std_x + std_w // 2
            zoom_cy = std_y + std_h // 2

        temp_raw_video = f"/tmp/slowmo_raw_{int(time.time()*1000)}.mp4"
        fourcc = cv2.VideoWriter_fourcc(*'mp4v')
        writer = cv2.VideoWriter(temp_raw_video, fourcc, fps, (out_w, out_h))

        meta = get_action_excitement_metadata(weapon, feat, title)
        top_ov_bgr = None
        top_ov_alpha = None
        top_ov_h = 510
        if enable_emojis:
            try:
                ov_img = Image.new("RGBA", (out_w, top_ov_h), (0, 0, 0, 0))
                banner_img = Image.new("RGBA", (1160, 200), (0, 0, 0, 0))
                bdraw = ImageDraw.Draw(banner_img)
                bdraw.rounded_rectangle([(8, 8), (1152, 192)], radius=28, fill=(10, 10, 14, 210), outline=(255, 55, 55, 245), width=6)
                tfont = ImageFont.truetype("/usr/share/fonts/noto/NotoSans-Bold.ttf", 64)
                bdraw.text((580, 68), meta["banner_main"], font=tfont, fill=(255, 230, 40), anchor="mm")
                sfont = ImageFont.truetype("/usr/share/fonts/noto/NotoSans-Bold.ttf", 42)
                bdraw.text((580, 138), meta["banner_sub"], font=sfont, fill=(255, 95, 95), anchor="mm")
                ov_img.paste(banner_img, ((out_w - 1160) // 2, 120), banner_img)

                em_imgs = []
                for em in meta["emojis"][:2]:
                    em_img = render_emoji_image(em, size=136)
                    if em_img:
                        em_imgs.append(em_img)
                if len(em_imgs) >= 1:
                    ov_img.paste(em_imgs[0], (340, 355), em_imgs[0])
                if len(em_imgs) >= 2:
                    ov_img.paste(em_imgs[1], (out_w - 340 - 136, 355), em_imgs[1])

                ov_arr = np.array(ov_img)
                top_ov_bgr = cv2.cvtColor(ov_arr[:, :, :3], cv2.COLOR_RGB2BGR).astype(np.float32)
                top_ov_alpha = (ov_arr[:, :, 3:4].astype(np.float32)) / 255.0
            except Exception as e:
                print(f"Banner/emoji render notice: {e}")

        def _compose_frame(src_frame, vp_crop, border_bgr, show_top_scores: bool, show_climax_banner: bool):
            small = cv2.resize(src_frame, (90, 160), interpolation=cv2.INTER_AREA)
            small = cv2.GaussianBlur(small, (15, 15), 0)
            small = ((small.astype(np.uint16) * 88) >> 8).astype(np.uint8)
            canvas = cv2.resize(small, (out_w, out_h), interpolation=cv2.INTER_LINEAR)

            interp = cv2.INTER_AREA if vp_crop.shape[1] >= vp_w else cv2.INTER_LANCZOS4
            vp_scaled = cv2.resize(vp_crop, (vp_w, vp_h), interpolation=interp)
            canvas[vp_y:vp_y + vp_h, 0:out_w] = vp_scaled
            canvas[vp_y - 2:vp_y, :] = border_bgr
            canvas[vp_y + vp_h:vp_y + vp_h + 2, :] = border_bgr

            if show_climax_banner and top_ov_bgr is not None:
                roi = canvas[0:top_ov_h, 0:out_w].astype(np.float32)
                blended = roi * (1.0 - top_ov_alpha) + top_ov_bgr * top_ov_alpha
                canvas[0:top_ov_h, 0:out_w] = blended.astype(np.uint8)
            elif include_hud and show_top_scores:
                top_crop = src_frame[int(12*h/1440):int(134*h/1440), int(16*w/2560):int(565*w/2560)]
                top_scaled = cv2.resize(top_crop, (810, int(122 * 810 / 549)), interpolation=cv2.INTER_LANCZOS4)
                th, tw, _ = top_scaled.shape
                canvas[175:175+th, (out_w-tw)//2:(out_w-tw)//2+tw] = top_scaled

            if include_hud:
                bot_crop = src_frame[int(1290*h/1440):int(1435*h/1440), int(700*w/2560):int(1860*w/2560)]
                bot_scaled = cv2.resize(bot_crop, (1400, int(145 * 1400 / 1160)), interpolation=cv2.INTER_LANCZOS4)
                bh, bw, _ = bot_scaled.shape
                canvas[2350:2350+bh, (out_w-bw)//2:(out_w-bw)//2+bw] = bot_scaled

            return canvas

        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        frame_idx = 0
        last_action_frame = None
        has_aftermath = (f_end < f_limit - int(fps * 0.25))
        impact_frac = (t_impact - t_a_start) / max(0.05, (t_a_end - t_a_start))
        in_start = max(0.0, impact_frac - 0.34)
        in_peak = max(in_start + 0.12, impact_frac - 0.04)
        out_start = min(0.80, max(in_peak + 0.10, impact_frac + 0.22))
        border_normal = np.array([85, 75, 75], dtype=np.uint8)
        border_climax = np.array([70, 70, 235], dtype=np.uint8)

        while True:
            ret, frame = cap.read()
            if not ret or frame_idx >= f_limit:
                break

            if frame_idx < f_start:
                # 1. Buildup at normal 1.0x speed, wide 57.5% FOV, zero zoom
                cropped = frame[std_y:std_y + std_h, std_x:std_x + std_w]
                scaled = _compose_frame(frame, cropped, border_normal, show_top_scores=True, show_climax_banner=False)
                writer.write(scaled)

            elif frame_idx <= f_end:
                # 2. Action climax slow-mo with frag-only modest 1.28x smooth pulse zoom
                progress = (frame_idx - f_start) / float(max(1, f_end - f_start))
                if should_zoom:
                    if progress <= in_start:
                        z_amt = 0.0
                    elif progress < in_peak:
                        z_amt = (progress - in_start) / max(0.01, in_peak - in_start)
                    elif progress <= out_start:
                        z_amt = 1.0
                    else:
                        z_amt = max(0.0, (1.0 - progress) / max(0.05, 1.0 - out_start))
                    z_amt = z_amt * z_amt * (3.0 - 2.0 * z_amt)
                else:
                    z_amt = 0.0

                cur_w = int(round(std_w + (zoom_w - std_w) * z_amt))
                cur_h = int(round(cur_w * vp_h / vp_w))
                cur_cx = int(round(std_x + std_w / 2.0 + (zoom_cx - (std_x + std_w / 2.0)) * z_amt))
                cur_cy = int(round(std_y + std_h / 2.0 + (zoom_cy - (std_y + std_h / 2.0)) * z_amt))

                x1 = max(0, min(w - cur_w, cur_cx - cur_w // 2))
                y1 = max(0, min(std_h - cur_h, cur_cy - cur_h // 2))
                cropped = frame[y1:y1 + cur_h, x1:x1 + cur_w]
                scaled = _compose_frame(
                    frame, cropped, border_climax if should_zoom else border_normal,
                    show_top_scores=(top_ov_bgr is None),
                    show_climax_banner=(top_ov_bgr is not None),
                )

                last_action_frame = scaled
                for _ in range(repeat_factor):
                    writer.write(scaled)

            else:
                # 3. Aftermath at 1.0x normal speed, wide 57.5% FOV, zero zoom
                cropped = frame[std_y:std_y + std_h, std_x:std_x + std_w]
                scaled = _compose_frame(frame, cropped, border_normal, show_top_scores=True, show_climax_banner=False)
                writer.write(scaled)

            frame_idx += 1

        if not has_aftermath and last_action_frame is not None:
            for i in range(36):
                fade = 1.0 - (i / 36.0) * 0.35
                writer.write((last_action_frame * fade).astype(np.uint8))

        cap.release()
        writer.release()

        temp_normal_a = f"/tmp/slowmo_norm_a_{int(time.time()*1000)}.wav"
        temp_slow_a = f"/tmp/slowmo_slow_a_{int(time.time()*1000)}.wav"
        temp_after_a = f"/tmp/slowmo_after_a_{int(time.time()*1000)}.wav"
        temp_mixed_a = f"/tmp/slowmo_mixed_a_{int(time.time()*1000)}.wav"

        subprocess.run([
            "ffmpeg", "-y", "-ss", "0.0", "-to", f"{t_a_start:.6f}",
            "-i", video_path, "-vn", "-c:a", "pcm_s16le", temp_normal_a
        ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        atempo_chain = _build_atempo_chain(1.0 / repeat_factor)
        subprocess.run([
            "ffmpeg", "-y", "-ss", f"{t_a_start:.6f}", "-to", f"{t_a_end:.6f}",
            "-i", video_path, "-vn",
            "-af", f"{atempo_chain},lowpass=f=3500",
            "-c:a", "pcm_s16le", temp_slow_a
        ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        inputs = ["-i", temp_normal_a, "-i", temp_slow_a]
        n_concat = 2

        if has_aftermath:
            subprocess.run([
                "ffmpeg", "-y", "-ss", f"{t_a_end:.6f}", "-to", f"{t_a_limit:.6f}",
                "-i", video_path, "-vn", "-c:a", "pcm_s16le", temp_after_a
            ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            inputs.extend(["-i", temp_after_a])
            n_concat = 3

        concat_inputs_str = "".join([f"[{i}:a]" for i in range(n_concat)])
        filter_parts = [f"{concat_inputs_str}concat=n={n_concat}:v=0:a=1[game_full]"]
        in_count = n_concat

        impact_sfx = extract_quake_sound_to_temp("sound/feedback/impact6.ogg", "quake_impact6.ogg")
        announcer_vo = extract_quake_sound_to_temp(meta["vo_path"], f"quake_vo_{Path(meta['vo_path']).name}")

        # Trigger impact SFX & announcer VO right at the remapped impact frame inside slow-mo
        t_impact_clamped = max(t_a_start, min(t_a_end - 0.05, t_impact))
        impact_rendered_sec = t_a_start + (t_impact_clamped - t_a_start) * repeat_factor
        s_ms = max(0, int(round(impact_rendered_sec * 1000)))
        vo_ms = s_ms + 160

        if enable_audio_sfx and impact_sfx and os.path.exists(impact_sfx):
            inputs.extend(["-i", impact_sfx])
            filter_parts.append(f"[{in_count}:a]adelay={s_ms}|{s_ms},volume=1.5[sfx_impact]")
            in_count += 1

        if enable_audio_sfx and announcer_vo and os.path.exists(announcer_vo):
            inputs.extend(["-i", announcer_vo])
            filter_parts.append(f"[{in_count}:a]adelay={vo_ms}|{vo_ms},volume=2.2[sfx_vo]")
            in_count += 1

        mix_inputs = "[game_full]"
        if in_count == n_concat + 1:
            mix_inputs += "[sfx_impact]"
        elif in_count == n_concat + 2:
            mix_inputs += "[sfx_impact][sfx_vo]"
        num_mix = 1 + (1 if (enable_audio_sfx and impact_sfx and os.path.exists(impact_sfx)) else 0) + (1 if (enable_audio_sfx and announcer_vo and os.path.exists(announcer_vo)) else 0)
        filter_parts.append(f"{mix_inputs}amix=inputs={num_mix}:duration=first:dropout_transition=2[mixed]")

        aftermath_dur = (t_a_limit - t_a_end) if has_aftermath else (36.0 / fps)
        total_rendered_dur = t_a_start + (t_a_end - t_a_start) * repeat_factor + aftermath_dur
        fade_start = max(1.0, total_rendered_dur - 0.4)
        filter_parts.append(f"[mixed]afade=t=out:st={fade_start:.2f}:d=0.4,loudnorm=I={target_lufs}:LRA=7:TP={true_peak}[outa]")

        cmd_mix = ["ffmpeg", "-y"] + inputs + [
            "-filter_complex", ";".join(filter_parts),
            "-map", "[outa]",
            "-c:a", "pcm_s16le", temp_mixed_a
        ]
        subprocess.run(cmd_mix, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        adjusted_ass = None
        if subtitles_ass_path and os.path.exists(subtitles_ass_path):
            adjusted_ass = adjust_ass_for_slowmo(subtitles_ass_path, t_a_start, t_a_end, repeat_factor)

        vf_args = []
        if adjusted_ass and os.path.exists(adjusted_ass):
            vf_args = ["-vf", f"ass='{adjusted_ass}'"]

        cmd_nvenc = [
            "ffmpeg", "-y",
            "-i", temp_raw_video,
            "-i", temp_mixed_a,
        ] + vf_args + [
            "-c:v", "h264_nvenc",
            "-preset", "p5",
            "-tune", "hq",
            "-cq", "12",
            "-b:v", "45M",
            "-maxrate", "60M",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "256k",
            "-shortest",
            output_path
        ]
        res = subprocess.run(cmd_nvenc, capture_output=True, text=True)

        for tmp_f in [temp_raw_video, temp_normal_a, temp_slow_a, temp_after_a, temp_mixed_a, adjusted_ass]:
            if tmp_f and os.path.exists(tmp_f):
                try:
                    os.remove(tmp_f)
                except Exception:
                    pass

        if res.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 1000:
            print(f"[Action Slow-Mo] Rendered enhanced short ({t_a_start:.2f}s -> {t_a_end:.2f}s @ {repeat_factor}x slow-mo, impact={t_impact_clamped:.2f}s, zoom={should_zoom}, VO={Path(meta['vo_path']).stem}).")
            return True

        return False

    except Exception as e:
        print(f"Action slow-mo render notice on {video_path}: {e}")
        return False

def convert_to_shorts_format(video_path: str, output_path: str = None, style: str = "crop", max_duration: float = None, subtitles_ass_path: str = None, include_hud: bool = True, target_lufs: float = -15.0, true_peak: float = -1.5, weapon: str = "", feat: str = "", custom_title: str = "", enable_action_slowmo: bool = True, slowmo_speed: float = 0.25, enable_zoom: bool = True, enable_emojis: bool = True, enable_audio_sfx: bool = True, action_climax_window: tuple = None, zoom_scale: float = 0.78) -> str:
    """
    Converts 16:9 gameplay footage into 9:16 vertical YouTube Shorts format.
    Style B ('crop'):
      - 1440x2560 (2K Vertical @ 60FPS) master encode with scaled-back 1440x1260 (8:7) wide gameplay viewport
        over a darkened blurred ambient backdrop so normal gameplay preserves ~57.5% horizontal FOV.
      - Automatically detects action climax, adds frag-only modest 1.28x smooth pulse zoom, deep slow-motion,
        clean top-band highlight banner/emojis, and iconic Quake announcer excitement audio.
      - Encoded via NVENC High Quality with centered top scores & full bottom Health/Armor HUD overlays (when include_hud=True).
      - Forces YouTube to allocate premium high-bitrate VP09/AV01 1440p codecs.
    Trims before respawn countdown or player death if max_duration is specified.
    Displays left-side chat/announcement text in the bottom band if subtitles_ass_path is specified.
    """
    if not output_path:
        p = Path(video_path)
        output_path = f"/tmp/{p.stem}_shorts_{int(time.time())}.mp4"

    # Action slow-mo & excitement processing
    if style == "crop" and enable_action_slowmo:
        success = render_action_slowmo_short(
            video_path=video_path,
            output_path=output_path,
            max_duration=max_duration,
            subtitles_ass_path=subtitles_ass_path,
            include_hud=include_hud,
            target_lufs=target_lufs,
            true_peak=true_peak,
            weapon=weapon,
            feat=feat,
            title=custom_title,
            slowmo_speed=slowmo_speed,
            enable_zoom=enable_zoom,
            enable_emojis=enable_emojis,
            enable_audio_sfx=enable_audio_sfx,
            action_climax_window=action_climax_window,
            zoom_scale=zoom_scale,
        )
        if success and os.path.exists(output_path) and os.path.getsize(output_path) > 1000:
            return output_path

    trim_args = ["-t", f"{max_duration:.3f}"] if (max_duration is not None and max_duration > 0) else []
    # EBU R128 loudness normalization targeting -15 LUFS (comfortable, non-fatiguing volume)
    # with True Peak limit of -1.5 dBFS to ensure consistent clean audio without distortion
    af_norm = f"loudnorm=I={target_lufs}:LRA=7:TP={true_peak}"
    if trim_args and max_duration > 0.5:
        af_fade = f"afade=t=out:st={max_duration - 0.12:.3f}:d=0.12"
        audio_args = ["-af", f"{af_norm},{af_fade}", "-c:a", "aac", "-b:a", "256k"]
    else:
        audio_args = ["-af", af_norm, "-c:a", "aac", "-b:a", "256k"]
    ass_filter = f",ass='{subtitles_ass_path}'" if subtitles_ass_path and os.path.exists(subtitles_ass_path) else ""

    if style == "crop":
        if include_hud:
            filter_complex = (
                "[0:v]scale=90:160:force_original_aspect_ratio=increase,crop=90:160,gblur=sigma=4,"
                "eq=brightness=-0.25:contrast=0.85,scale=1440:2560:flags=bilinear,setsar=1[bg];"
                "[0:v]crop='min(iw,trunc(ih*1288/1440*1440/1260/2)*2)':'trunc(ih*1288/1440/2)*2':'(iw-ow)/2':0,"
                "scale=1440:1260:flags=lanczos,setsar=1[vp];"
                "[0:v]crop=549*iw/2560:122*ih/1440:16*iw/2560:12*ih/1440,scale=810:-1,setsar=1[top_scores];"
                "[0:v]crop=1160*iw/2560:145*ih/1440:700*iw/2560:1290*ih/1440,scale=1400:-1,setsar=1[bottom_hud];"
                "[bg][vp]overlay=0:540[v0];"
                "[v0][top_scores]overlay=(W-w)/2:175[v1];"
                f"[v1][bottom_hud]overlay=(W-w)/2:2350{ass_filter}"
            )
            cmd_nvenc = [
                "ffmpeg", "-y",
                "-threads", "4",
                "-i", video_path,
            ] + trim_args + [
                "-filter_complex", filter_complex,
                "-c:v", "h264_nvenc",
                "-preset", "p5",
                "-tune", "hq",
                "-cq", "12",
                "-b:v", "45M",
                "-maxrate", "60M",
            ] + audio_args + [
                output_path
            ]
            cmd_cpu = [
                "ffmpeg", "-y",
                "-threads", "4",
                "-i", video_path,
            ] + trim_args + [
                "-filter_complex", filter_complex,
                "-c:v", "libx264",
                "-preset", "fast",
                "-crf", "16",
            ] + audio_args + [
                output_path
            ]
        else:
            filter_complex = (
                "[0:v]scale=90:160:force_original_aspect_ratio=increase,crop=90:160,gblur=sigma=4,"
                "eq=brightness=-0.25:contrast=0.85,scale=1440:2560:flags=bilinear,setsar=1[bg];"
                "[0:v]crop='min(iw,trunc(ih*1440/1260/2)*2)':ih:'(iw-ow)/2':0,"
                "scale=1440:1260:flags=lanczos,setsar=1[vp];"
                f"[bg][vp]overlay=0:540{ass_filter}"
            )
            cmd_nvenc = [
                "ffmpeg", "-y",
                "-threads", "4",
                "-i", video_path,
            ] + trim_args + [
                "-filter_complex", filter_complex,
                "-c:v", "h264_nvenc",
                "-preset", "p5",
                "-tune", "hq",
                "-cq", "12",
                "-b:v", "45M",
                "-maxrate", "60M",
            ] + audio_args + [
                output_path
            ]
            cmd_cpu = [
                "ffmpeg", "-y",
                "-threads", "4",
                "-i", video_path,
            ] + trim_args + [
                "-filter_complex", filter_complex,
                "-c:v", "libx264",
                "-preset", "fast",
                "-crf", "16",
            ] + audio_args + [
                output_path
            ]
    else:
        filter_complex = (
            "[0:v]scale=180:320:force_original_aspect_ratio=increase,"
            "crop=180:320,avgblur=8,scale=1080:1920:flags=bicubic,setsar=1[bg];"
            "[0:v]scale=1080:608,setsar=1[fg];"
            f"[bg][fg]overlay=0:656{ass_filter}"
        )
        cmd_nvenc = [
            "ffmpeg", "-y",
            "-threads", "4",
            "-i", video_path,
        ] + trim_args + [
            "-filter_complex", filter_complex,
            "-c:v", "h264_nvenc",
            "-preset", "p5",
            "-tune", "hq",
            "-cq", "14",
        ] + audio_args + [
            output_path
        ]
        cmd_cpu = [
            "ffmpeg", "-y",
            "-i", video_path,
        ] + trim_args + [
            "-filter_complex", filter_complex,
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "18",
        ] + audio_args + [
            output_path
        ]

    try:
        res = subprocess.run(cmd_nvenc, capture_output=True, text=True)
        if res.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 1000:
            return output_path
    except Exception as e:
        print("NVENC conversion warning:", e)

    subprocess.run(cmd_cpu, check=True)
    return output_path

def clean_quake_string(s: str) -> str:
    s = re.sub(r'\^[0-9a-zA-Z]', '', s)
    s = re.sub(r'[\u263a\u263b]', '', s)
    return re.sub(r'\s+', ' ', s).strip()

def get_quake_server_info() -> dict:
    """
    Retrieves the connected server details (name, IP, map, mode, players)
    from Quake Live configs and live Steam A2S query protocol.
    """
    info = {
        'server_name': '',
        'server_ip': '',
        'map_name': '',
        'game_mode': '',
        'players': []
    }
    
    server_addr = ''
    # 1. Try repconfig.cfg
    rep_cfgs = sorted((Path.home() / ".local/share/Steam/steamapps/common/Quake Live").glob("*/baseq3/repconfig.cfg"))
    for rep_cfg in rep_cfgs[:1]:
        try:
            with open(rep_cfg, 'r', encoding='latin1', errors='ignore') as f:
                for line in f:
                    m = re.search(r'cl_currentServerAddress\s+\"([^\"]+)\"', line)
                    if m and m.group(1).strip():
                        server_addr = m.group(1).strip()
                        break
        except Exception:
            pass

    # 2. Try running process if repconfig didn't find it
    if not server_addr:
        try:
            p_out = subprocess.check_output(['ps', '-eo', 'args'], text=True)
            m = re.search(r'quakelive_steam\.exe.*?(\d+\.\d+\.\d+\.\d+:\d+)', p_out)
            if m:
                server_addr = m.group(1).strip()
        except Exception:
            pass

    if not server_addr:
        return info

    info['server_ip'] = server_addr

    # Query A2S (Source/Steam query protocol used by Quake Live)
    try:
        import socket
        host, port_str = server_addr.split(':')
        port = int(port_str)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(1.5)

        # A2S_INFO
        req_info = b'\xff\xff\xff\xffTSource Engine Query\x00'
        sock.sendto(req_info, (host, port))
        resp, _ = sock.recvfrom(4096)
        if len(resp) >= 9 and resp[4:5] == b'A':
            sock.sendto(req_info + resp[5:9], (host, port))
            resp, _ = sock.recvfrom(4096)

        idx = 6
        null_pos = resp.find(b'\x00', idx)
        info['server_name'] = clean_quake_string(resp[idx:null_pos].decode('utf-8', errors='replace'))
        idx = null_pos + 1
        null_pos = resp.find(b'\x00', idx)
        info['map_name'] = clean_quake_string(resp[idx:null_pos].decode('utf-8', errors='replace'))
        idx = null_pos + 1
        null_pos = resp.find(b'\x00', idx)
        idx = null_pos + 1
        null_pos = resp.find(b'\x00', idx)
        info['game_mode'] = clean_quake_string(resp[idx:null_pos].decode('utf-8', errors='replace'))

        # A2S_PLAYER
        sock.sendto(b'\xff\xff\xff\xff\x55\xff\xff\xff\xff', (host, port))
        resp_p, _ = sock.recvfrom(4096)
        if len(resp_p) >= 9 and resp_p[4:5] == b'A':
            sock.sendto(b'\xff\xff\xff\xff\x55' + resp_p[5:9], (host, port))
            resp_p, _ = sock.recvfrom(4096)

        idx = 5
        num_players = resp_p[idx]
        idx += 1
        players = []
        for _ in range(num_players):
            if idx >= len(resp_p):
                break
            idx += 1
            null_pos = resp_p.find(b'\x00', idx)
            p_name = clean_quake_string(resp_p[idx:null_pos].decode('utf-8', errors='replace'))
            idx = null_pos + 9
            if p_name and p_name not in players:
                players.append(p_name)
        info['players'] = players
    except Exception as e:
        print("A2S server query notice:", e)

    return info

def generate_metadata(video_path: str, config: dict, enemy: str = "", weapon: str = "", special_play: str = "", custom_title: str = "", is_shorts: bool = False, server_info: dict = None, player: str = None, custom_desc: str = ""):
    player = player or config.get("player_name", "Player")
    dt_str = datetime.now().strftime("%B %d, %Y")

    if server_info is None:
        try:
            server_info = get_quake_server_info()
        except Exception:
            server_info = {}

    has_multiple_enemies = " & " in enemy

    if custom_title:
        title = custom_title
    elif special_play and special_play in TEMPLATES_SPECIAL_FEATS:
        tpl = random.choice(TEMPLATES_SPECIAL_FEATS[special_play])
        if not enemy:
            tpl = re.sub(r'\s+vs\s+\{enemy\}', '', tpl)
        title = tpl.format(
            player=player, enemy=enemy, weapon=(weapon or "RAILGUN").upper()
        )
    elif has_multiple_enemies:
        title = random.choice(TEMPLATES_TWO_FRAGS_GENERIC).format(
            player=player, enemy=enemy, weapon=(weapon or "RAILGUN").upper()
        )
    elif enemy and weapon:
        title = random.choice(TEMPLATES_WITH_ENEMY_AND_WEAPON).format(
            player=player, enemy=enemy, weapon=weapon.upper()
        )
    elif enemy:
        title = random.choice(TEMPLATES_WITH_ENEMY_ONLY).format(
            player=player, enemy=enemy
        )
    elif weapon:
        title = random.choice(TEMPLATES_WITH_WEAPON_ONLY).format(
            player=player, weapon=weapon.upper()
        )
    else:
        title = random.choice(TEMPLATES_GENERAL).format(player=player)

    # Protect player and enemy names from being cut off if title exceeds 100 characters
    max_len = 92 if (is_shorts and "#Shorts" not in title and "#shorts" not in title) else 100
    if len(title) > max_len:
        # If names are at the end ('player vs enemy' or 'player'), preserve them fully
        names_suffix = f"{player} vs {enemy}" if enemy else player
        if title.endswith(names_suffix):
            allowed_prefix_len = max_len - len(names_suffix) - 1
            if allowed_prefix_len > 10:
                prefix = title[:-len(names_suffix)].rstrip(" :!-–")
                title = f"{prefix[:allowed_prefix_len].rstrip()} {names_suffix}"
            else:
                title = title[:max_len]
        else:
            title = title[:max_len]

    if is_shorts and "#Shorts" not in title and "#shorts" not in title:
        title = f"{title} #Shorts"

    if custom_desc:
        description = custom_desc
    else:
        frag_details = []
        if special_play and special_play != "Auto / Standard Frag":
            frag_details.append(f"🔥 Highlight Play: {special_play}")
        if enemy:
            target_label = "🎯 Targets Eliminated" if has_multiple_enemies else "🎯 Target Eliminated"
            frag_details.append(f"{target_label}: {enemy}")
        if weapon:
            frag_details.append(f"💥 Weapon Used: {weapon}")

        frag_section = "\n".join(frag_details) + "\n\n" if frag_details else "GGs in the chat!\n\n"
        shorts_footer = "\n\n#Shorts #QuakeLive #Gaming #FPS #Clip" if is_shorts else ""

        server_section = []
        if server_info.get("server_name"):
            server_section.append(f"🌐 Server: {server_info['server_name']}")
        if server_info.get("server_ip"):
            server_section.append(f"🔌 Server IP: {server_info['server_ip']}")
        if server_info.get("map_name"):
            server_section.append(f"🗺️ Map: {server_info['map_name']}")
        if server_info.get("game_mode"):
            server_section.append(f"🏆 Mode: {server_info['game_mode']}")
        if server_info.get("players"):
            lobby_str = ", ".join(server_info["players"][:12])
            if len(server_info["players"]) > 12:
                lobby_str += f" (+{len(server_info['players']) - 12} more)"
            server_section.append(f"👥 Lobby Players: {lobby_str}")

        server_block = "\n".join(server_section) + "\n" if server_section else ""

        description = f"""{title}

{player} bringing the heat in Quake Live!
{frag_section}🎮 Game: Quake Live
👤 Player: {player}
{server_block}📺 Resolution: {"1440x2560 @ 60FPS 2K (YouTube Short)" if is_shorts else "2560x1440 @ 60FPS"}
📅 Date: {dt_str}

Drop a like and subscribe for more Quake Live highlights and arena frags! 🔥

#QuakeLive #Quake #AFPS #FragClip #Gaming #PCGaming #RocketJump #Railgun #FPS #CompetitiveGaming{shorts_footer}"""

    enemy_tags = []
    if enemy:
        enemy_tags.append(enemy)
        if " & " in enemy:
            for en in enemy.split(" & "):
                if en.strip():
                    enemy_tags.append(en.strip())
            enemy_tags.extend(["Two Frags", "Double Kill"])

    player_tags = [player]
    if "(" in player and ")" in player:
        cleaned_pts = player.replace("(", " ").replace(")", " ").split()
        player_tags.extend(cleaned_pts)

    extra_tags = ["Shorts", "YouTube Shorts", "#Shorts"] if is_shorts else []
    server_tags = []
    if server_info.get("server_name"):
        server_tags.append(server_info["server_name"])
    if server_info.get("map_name"):
        server_tags.append(server_info["map_name"])

    tags = list(set(config.get("tags", []) + player_tags + [
        "Quake Live", "Quake", "Arena FPS", "Fragmovie", "Gameplay", "Clutch"
    ] + enemy_tags + ([weapon] if weapon else []) + ([special_play] if special_play else []) + extra_tags + server_tags))

    return title, description, tags

def handle_browser_upload(video_path: str, config: dict, enemy: str = "", weapon: str = "", special_play: str = "", custom_title: str = ""):
    """Fallback if token or credentials are not yet saved."""
    p = Path(video_path)
    thumb_path = p.with_name(f"{p.stem}_thumb.jpg")
    try:
        extract_action_thumbnail(video_path, output_path=str(thumb_path))
    except Exception as e:
        print("Thumbnail error:", e)

    title, description, tags = generate_metadata(video_path, config, enemy, weapon, special_play, custom_title)

    try:
        subprocess.run(["wl-copy", str(video_path)])
    except Exception:
        pass

    email = config.get("email", "you@example.com")
    profile = config.get("chrome_profile", "Default")

    msg = (
        f"<b>Export Video to YouTube</b>\n\n"
        f"<b>File:</b> {p.name}\n"
        f"<b>Account:</b> {email}\n"
        f"<b>Generated Title:</b> {title}\n"
        f"<b>Action Thumbnail:</b> Saved as <i>{thumb_path.name}</i>\n\n"
        f"<i>Video path has been copied to your clipboard.</i>\n\n"
        "Click <b>Open YouTube Studio</b> to upload now, or <b>Setup Background API</b> for 100% automated headless background uploads."
    )

    cmd = [
        "zenity", "--question",
        "--title=Export to YouTube",
        f"--text={msg}",
        "--ok-label=Open in YouTube Studio",
        "--cancel-label=Setup Background API",
        "--width=520"
    ]
    res = subprocess.run(cmd)
    chrome_bin = shutil.which("google-chrome-stable") or shutil.which("google-chrome") or "/opt/google/chrome/chrome"

    if res.returncode == 0:
        notify(
            "YouTube Studio",
            f"Opening studio for {email}...\nPath copied to clipboard!",
            icon="video-x-generic",
            expire_ms=4000
        )
        subprocess.Popen([
            chrome_bin,
            f"--profile-directory={profile}",
            "https://studio.youtube.com/channel/videos/upload?d=pt"
        ])
    else:
        setup_msg = (
            "<b>How to enable 100% Headless Background Uploads:</b>\n\n"
            "1. Google requires a one-time OAuth key to allow scripts to upload on your behalf.\n"
            "2. In Google Cloud Console, enable the <b>YouTube Data API v3</b>.\n"
            "3. Create an <b>OAuth Client ID (Desktop app)</b>.\n"
            "4. Download the JSON and save it to:\n"
            f"   <b>{CLIENT_SECRETS_FILE}</b>\n\n"
            "Opening Google Cloud Console in Chrome now..."
        )
        subprocess.Popen([
            chrome_bin,
            f"--profile-directory={profile}",
            "https://console.cloud.google.com/apis/credentials"
        ])
        subprocess.run([
            "zenity", "--info",
            "--title=Background API Setup",
            f"--text={setup_msg}",
            "--width=550"
        ])

def _read_json_file(path: Path, default):
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return default


def _write_json_atomic(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}")
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _write_text_atomic(path: Path, text: str, mode: int | None = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}")
    try:
        fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode if mode is not None else 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


@contextmanager
def _queue_lock():
    QUEUE_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(QUEUE_LOCK_FILE, "w", encoding="utf-8") as lock_f:
        fcntl.flock(lock_f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_f, fcntl.LOCK_UN)


def _log_queue(msg: str):
    ts_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts_str}] {msg}"
    print(line)
    try:
        QUEUE_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(QUEUE_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _record_successful_upload(video_id: str, title: str, content_hash: str | None = None):
    with _queue_lock():
        history = _read_json_file(UPLOAD_HISTORY_FILE, [])
        if not isinstance(history, list):
            history = []
        now_ts = time.time()
        entry = {
            "ts": now_ts,
            "iso": datetime.fromtimestamp(now_ts).astimezone().isoformat(),
            "video_id": video_id,
            "title": title,
        }
        if content_hash:
            entry["content_hash"] = content_hash
        history.append(entry)
        _write_json_atomic(UPLOAD_HISTORY_FILE, history[-200:])


def find_recent_uploaded_hash(content_hash: str, window_days: float = 30.0, now_ts: float | None = None) -> dict | None:
    """Return matching upload history entry if `content_hash` was uploaded within `window_days`."""
    if not content_hash:
        return None
    now = now_ts if now_ts is not None else time.time()
    cutoff = now - max(0.0, float(window_days)) * 86400.0
    history = _read_json_file(UPLOAD_HISTORY_FILE, [])
    if not isinstance(history, list):
        return None
    for item in reversed(history):
        if not isinstance(item, dict):
            continue
        if item.get("content_hash") == content_hash and float(item.get("ts") or 0.0) >= cutoff:
            return item
    return None


def _next_pt_quota_reset_ts(now_ts: float = None) -> float:
    now_ts = now_ts or time.time()
    pt_now = datetime.fromtimestamp(now_ts, PT_TZ)
    next_mid = datetime(pt_now.year, pt_now.month, pt_now.day, 0, 3, tzinfo=PT_TZ) + timedelta(days=1)
    return next_mid.timestamp()


def _compute_next_retry_at(reason: str, state: dict, now_ts: float = None, rng=None) -> tuple:
    """
    Compute jittered next retry timestamp and counters for upload backoff & quota recovery.
    Returns `(next_ts, pt_day, hits_today, jitter_sec, consecutive_transient)`.
    """
    now_ts = now_ts if now_ts is not None else time.time()
    rand = rng if rng is not None else random
    pt_day = datetime.fromtimestamp(now_ts, PT_TZ).strftime("%Y-%m-%d")
    prev_day = state.get("limit_hits_pt_day")
    hits_today = int(state.get("limit_hits_today", 0)) if prev_day == pt_day else 0
    prev_transient = int(state.get("consecutive_transient_errors", 0)) if state.get("limit_reason") == "transientError" else 0

    if reason == "quotaExceeded":
        jitter_sec = round(float(rand.uniform(30.0, 300.0)), 2)
        return _next_pt_quota_reset_ts(now_ts) + jitter_sec, pt_day, hits_today + 1, jitter_sec, 0

    if reason == "uploadLimitExceeded":
        hits_today += 1
        history = _read_json_file(UPLOAD_HISTORY_FILE, [])
        cutoff_24h = now_ts - 86400
        recent = sorted(
            float(item["ts"]) for item in history
            if isinstance(item, dict) and item.get("ts") and float(item["ts"]) >= cutoff_24h
        )
        candidate_slot_ts = None
        if len(recent) >= 6:
            slot_ts = recent[0] + 86400 + 180
            if (now_ts + 900) <= slot_ts <= (now_ts + 14400):
                candidate_slot_ts = slot_ts

        # Space out probes (2h -> 3h -> 4h) + bounded jitter so probes never cluster on exact hour marks
        backoff_sec = 7200 if hits_today == 1 else (10800 if hits_today == 2 else 14400)
        jitter_sec = round(float(rand.uniform(60.0, 420.0)), 2)
        base_ts = candidate_slot_ts if candidate_slot_ts is not None else (now_ts + backoff_sec)
        return base_ts + jitter_sec, pt_day, hits_today, jitter_sec, 0

    # Transient network / 5xx / 429 error: exponential backoff (60s -> 120s -> ... -> 3600s) + bounded jitter
    consecutive = prev_transient + 1
    base_delay = min(3600.0, 60.0 * (2 ** min(consecutive - 1, 6)))
    jitter_sec = round(float(rand.uniform(0.0, base_delay * 0.2)), 2)
    return now_ts + base_delay + jitter_sec, pt_day, hits_today, jitter_sec, consecutive


def compute_media_content_hash(path: str | Path, chunk_size: int = 65536) -> str:
    """Fast deterministic SHA-256 media fingerprint over size + head/mid/tail windows."""
    p = Path(path)
    if not p.is_file():
        return ""
    try:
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
    except OSError:
        return ""


def _read_queue_state() -> dict:
    if not QUEUE_STATE_FILE.is_file():
        return {}
    with _queue_lock():
        state = _read_json_file(QUEUE_STATE_FILE, {})
        return state if isinstance(state, dict) else {}


def _is_limit_cooldown_active(state: dict, now_ts: float = None) -> bool:
    now_ts = now_ts if now_ts is not None else time.time()
    return (
        state.get("limit_reason") in ("uploadLimitExceeded", "quotaExceeded", "transientError")
        and float(state.get("next_retry_at", 0) or 0) > now_ts
    )


def _reconcile_quota_recovery(now_ts: float = None) -> dict:
    """
    Detect expired cooldowns / Pacific midnight quota rollovers and clear stale limit fields
    while recording quota recovery telemetry. Active unexpired cooldowns are preserved.
    Short-circuits without acquiring locks or creating directories if no state file exists.
    """
    if not QUEUE_STATE_FILE.is_file():
        return {}
    now_ts = now_ts if now_ts is not None else time.time()
    with _queue_lock():
        state = _read_json_file(QUEUE_STATE_FILE, {})
        if not isinstance(state, dict):
            return {}
        reason = state.get("limit_reason")
        next_retry = float(state.get("next_retry_at", 0) or 0)
        if reason and next_retry > 0 and now_ts >= next_retry:
            pt_day = datetime.fromtimestamp(now_ts, PT_TZ).strftime("%Y-%m-%d")
            prev_day = state.get("limit_hits_pt_day")
            if reason == "quotaExceeded" and prev_day and prev_day != pt_day:
                state["quota_recoveries"] = int(state.get("quota_recoveries", 0)) + 1
                state["last_quota_recovery_iso"] = datetime.fromtimestamp(now_ts).astimezone().isoformat()
                state["limit_hits_today"] = 0
                state["limit_hits_pt_day"] = pt_day
            for k in (
                "limit_reason", "limit_hit_at", "limit_hit_iso",
                "next_retry_at", "next_retry_iso", "retry_jitter_sec",
            ):
                state.pop(k, None)
            state["consecutive_transient_errors"] = 0
            _write_json_atomic(QUEUE_STATE_FILE, state)
        return state


def _record_limit_state(reason: str, now_ts: float = None, rng=None) -> dict:
    now_ts = now_ts if now_ts is not None else time.time()
    with _queue_lock():
        state = _read_json_file(QUEUE_STATE_FILE, {})
        if not isinstance(state, dict):
            state = {}
        next_ts, pt_day, hits_today, jitter_sec, consecutive_transient = _compute_next_retry_at(
            reason, state, now_ts=now_ts, rng=rng
        )
        state.update({
            "limit_reason": reason,
            "limit_hit_at": now_ts,
            "limit_hit_iso": datetime.fromtimestamp(now_ts).astimezone().isoformat(),
            "next_retry_at": next_ts,
            "next_retry_iso": datetime.fromtimestamp(next_ts).astimezone().isoformat(),
            "retry_jitter_sec": jitter_sec,
            "limit_hits_pt_day": pt_day,
            "limit_hits_today": hits_today,
            "consecutive_transient_errors": consecutive_transient,
        })
        _write_json_atomic(QUEUE_STATE_FILE, state)
        return state


def _clear_limit_state():
    with _queue_lock():
        state = _read_json_file(QUEUE_STATE_FILE, {})
        if isinstance(state, dict) and any(
            k in state for k in ("limit_reason", "next_retry_at", "limit_hit_at", "consecutive_transient_errors")
        ):
            for k in (
                "limit_reason", "limit_hit_at", "limit_hit_iso",
                "next_retry_at", "next_retry_iso", "retry_jitter_sec",
            ):
                state.pop(k, None)
            state["consecutive_transient_errors"] = 0
            _write_json_atomic(QUEUE_STATE_FILE, state)


def _format_retry_time(ts: float) -> str:
    if not ts:
        return "next scheduled check"
    return datetime.fromtimestamp(ts).astimezone().strftime("%b %d %I:%M %p")


def _get_pending_job_dirs() -> list:
    if not QUEUE_DIR.exists():
        return []
    jobs = []
    for d in QUEUE_DIR.iterdir():
        if not d.is_dir() or d.name.startswith("_") or d.name.startswith("."):
            continue
        jf = d / "job.json"
        if jf.is_file():
            data = _read_json_file(jf, None)
            if isinstance(data, dict) and data.get("pending_parts"):
                sort_ts = float(data.get("scheduled_at") or data.get("created_at") or 0.0)
                jobs.append((sort_ts, d, data))
    jobs.sort(key=lambda item: (item[0], float(item[2].get("created_at", 0.0))))
    return jobs


def _safe_move_to_uploaded(src_path: Path, uploaded_dir: Path) -> Path:
    """Copies `src_path` safely to `uploaded_dir`, verifies integrity, then removes `src_path`."""
    uploaded_dir.mkdir(parents=True, exist_ok=True)
    dest_target = uploaded_dir / src_path.name
    src_size = src_path.stat().st_size
    if not (dest_target.is_file() and dest_target.stat().st_size == src_size):
        tmp_copy = uploaded_dir / f".copy_{os.getpid()}_{src_path.name}"
        try:
            shutil.copy2(str(src_path), str(tmp_copy))
            if tmp_copy.stat().st_size != src_size:
                raise IOError(f"Size mismatch copying {src_path.name} to uploaded/")
            os.replace(str(tmp_copy), str(dest_target))
        except Exception:
            if tmp_copy.exists():
                try:
                    tmp_copy.unlink()
                except OSError:
                    pass
            raise
    if src_path.resolve() != dest_target.resolve() and src_path.exists():
        src_path.unlink()
    return dest_target


def _archive_uploaded_sources(
    source_video_path: str,
    queued_source_path: str = None,
    shorts_archive_dir: str = None,
    final_uploaded_dir: str = None,
    source_video_paths: list = None,
):
    """
    Copies/moves the uploaded source clip(s) safely into 'uploaded/' and any companion
    *_Short.mp4 files into sibling '../shorts/'. Works from 'exported/' or 'exported/queued/'.
    """
    dest_moved_path = None
    try:
        if source_video_paths:
            for extra_raw in source_video_paths:
                if not extra_raw:
                    continue
                extra_p = Path(extra_raw).resolve()
                if not extra_p.is_file() and extra_p.parent.name not in ("queued", "uploaded"):
                    q_cand = extra_p.parent / "queued" / extra_p.name
                    if q_cand.is_file():
                        extra_p = q_cand.resolve()
                if extra_p.is_file():
                    prev_parent = extra_p.parent
                    extra_base = prev_parent.parent if prev_parent.name in ("queued", "uploaded") else prev_parent
                    extra_up = Path(final_uploaded_dir) if final_uploaded_dir else (extra_base / "uploaded")
                    if prev_parent != extra_up:
                        dest_moved_path = _safe_move_to_uploaded(extra_p, extra_up)
                        print(f"Archived constituent clip to uploaded folder: {dest_moved_path}")
                        if prev_parent.name == "queued" and prev_parent.is_dir():
                            try:
                                if not any(prev_parent.iterdir()):
                                    prev_parent.rmdir()
                            except OSError:
                                pass

        candidate = None
        for raw in (queued_source_path, source_video_path):
            if raw:
                p = Path(raw).resolve()
                if p.is_file():
                    candidate = p
                    break
        if not candidate:
            if source_video_path:
                src_p = Path(source_video_path)
                base_dir = src_p.parent.parent if src_p.parent.name in ("queued", "uploaded") else src_p.parent
                uploaded_dir = Path(final_uploaded_dir) if final_uploaded_dir else (base_dir / "uploaded")
                already_up = uploaded_dir / src_p.name
                if already_up.is_file():
                    return already_up
            return None

        base_export_dir = candidate.parent.parent if candidate.parent.name in ("queued", "uploaded") else candidate.parent
        uploaded_dir = Path(final_uploaded_dir) if final_uploaded_dir else (base_export_dir / "uploaded")
        shorts_dir = Path(shorts_archive_dir) if shorts_archive_dir else (base_export_dir.parent / "shorts")

        if candidate.name.lower().endswith("_short.mp4"):
            shorts_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(candidate), str(shorts_dir / candidate.name))
            print(f"Moved Short file out of exported: {shorts_dir / candidate.name}")
            base_stem = re.sub(r'(_telefrag)?_short$', '', candidate.stem, flags=re.I)
            for search_dir in (base_export_dir, base_export_dir / "queued"):
                base_orig = search_dir / f"{base_stem}.mp4"
                if base_orig.is_file():
                    dest_target = _safe_move_to_uploaded(base_orig, uploaded_dir)
                    dest_moved_path = dest_target
                    print(f"Archived original video to uploaded folder: {dest_target}")
                    break
        elif candidate.parent != uploaded_dir:
            dest_target = _safe_move_to_uploaded(candidate, uploaded_dir)
            dest_moved_path = dest_target
            print(f"Archived original video to uploaded folder: {dest_target}")
            for search_dir in (base_export_dir, base_export_dir / "queued"):
                for comp in search_dir.glob(f"{candidate.stem}*_Short.mp4"):
                    if comp.is_file():
                        shorts_dir.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(comp), str(shorts_dir / comp.name))
                        print(f"Moved companion Short out of exported: {shorts_dir / comp.name}")
        else:
            dest_moved_path = candidate
    except Exception as move_err:
        print(f"Notice: Could not archive uploaded video: {move_err}")
    return dest_moved_path


def _notify_upload_success(uploaded_links: list, dest_moved_path, privacy: str, from_queue: bool = False):
    if not uploaded_links:
        return
    primary_link = uploaded_links[0]
    try:
        subprocess.run(["wl-copy", "\n".join(uploaded_links)], check=True, timeout=2)
    except Exception:
        pass
    try:
        subprocess.Popen(["pw-play", "/usr/share/sounds/freedesktop/stereo/complete.oga"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass
    prefix = "Queued " if from_queue else ""
    subfolder_note = f"\nMoved clip to: {dest_moved_path.parent.name}/" if dest_moved_path else ""
    vis = str(privacy or "public").upper()
    if len(uploaded_links) > 1:
        notify(f"✅ {prefix}Dual YouTube Upload Complete! ({vis})", f"📱 Short: {uploaded_links[0]}\n🖥️ 1440p: {uploaded_links[1]}{subfolder_note}", icon="dialog-ok", expire_ms=8000)
    else:
        notify(f"✅ {prefix}YouTube Upload Complete! ({vis})", f"Link copied: {primary_link}{subfolder_note}", icon="dialog-ok", expire_ms=7000)


def _enqueue_upload_job(
    original_video_path: str,
    pending_specs: list,
    uploaded_links: list,
    reason: str,
    temp_trimmed_source: str = None,
    scheduled_at: float = None,
    keep_rendered_for_review: bool = False,
    source_video_paths: list = None,
    final_uploaded_dir_override: str = None,
    shorts_archive_dir_override: str = None,
) -> tuple:
    """
    Persists pre-rendered Short/Widescreen media, thumbnail, and metadata under
    ~/.config/youtube-upload/queue/. When `keep_rendered_for_review=True`, leaves
    the rendered review Short and original clip(s) untouched in their folder until
    the scheduled upload finishes.
    """
    orig_path = Path(original_video_path).resolve()
    orig_parent_name = orig_path.parent.name
    base_export_dir = orig_path.parent.parent if orig_parent_name in ("queued", "uploaded") else orig_path.parent
    final_uploaded_dir = Path(final_uploaded_dir_override) if final_uploaded_dir_override else (base_export_dir / "uploaded")
    shorts_archive_dir = Path(shorts_archive_dir_override) if shorts_archive_dir_override else (base_export_dir.parent / "shorts")
    safe_stem = re.sub(r'[^\w\-]', '_', orig_path.stem)[:48] or "clip"
    base_job_id = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{os.getpid()}_{safe_stem}"

    with _queue_lock():
        QUEUE_DIR.mkdir(parents=True, exist_ok=True)
        job_id = base_job_id
        job_dir = QUEUE_DIR / job_id
        suffix = 1
        while job_dir.exists():
            job_id = f"{base_job_id}_{suffix}"
            job_dir = QUEUE_DIR / job_id
            suffix += 1
        job_dir.mkdir(parents=True, exist_ok=True)
        queued_source = None
        if orig_path.is_file():
            if keep_rendered_for_review:
                queued_source = None
            elif orig_parent_name == "queued":
                queued_source = orig_path
            elif orig_parent_name != "uploaded":
                queued_dir = orig_path.parent / "queued"
                queued_dir.mkdir(parents=True, exist_ok=True)
                queued_source = queued_dir / orig_path.name
                shutil.move(str(orig_path), str(queued_source))
                print(f"[Queue] Moved source clip -> {queued_source}")

        staged_source_paths = None
        if source_video_paths:
            staged_source_paths = []
            for raw_sp in source_video_paths:
                if not raw_sp:
                    continue
                sp = Path(raw_sp).resolve()
                if sp.is_file() and sp.parent.name not in ("queued", "uploaded") and sp != orig_path:
                    q_dir = sp.parent / "queued"
                    q_dir.mkdir(parents=True, exist_ok=True)
                    dst_sp = q_dir / sp.name
                    shutil.move(str(sp), str(dst_sp))
                    print(f"[Queue] Staged compilation source clip -> {dst_sp}")
                    staged_source_paths.append(str(dst_sp))
                elif not sp.is_file() and sp.parent.name not in ("queued", "uploaded") and (sp.parent / "queued" / sp.name).is_file():
                    staged_source_paths.append(str((sp.parent / "queued" / sp.name).resolve()))
                else:
                    staged_source_paths.append(str(sp))

        moved_files = {}
        persisted_parts = []
        for idx, spec in enumerate(pending_specs):
            part = dict(spec)
            src_media = part.get("file_path")
            if src_media and not part.get("content_hash"):
                part["content_hash"] = compute_media_content_hash(src_media)
            if src_media:
                src_p = Path(src_media)
                if keep_rendered_for_review:
                    part["file_path"] = str(src_p.resolve()) if src_p.exists() else str(src_p)
                    part["keep_in_place"] = True
                elif queued_source and not part.get("delete_media_on_done") and src_p.resolve() == orig_path:
                    part["file_path"] = str(queued_source)
                elif part.get("delete_media_on_done") and src_p.is_file():
                    if src_media in moved_files:
                        part["file_path"] = moved_files[src_media]
                    else:
                        ext = src_p.suffix or ".mp4"
                        dst_media = job_dir / f"part{idx}_{part.get('kind', 'video')}{ext}"
                        shutil.move(str(src_p), str(dst_media))
                        moved_files[src_media] = str(dst_media)
                        part["file_path"] = str(dst_media)

            src_thumb = part.get("thumb_path")
            if src_thumb and os.path.isfile(src_thumb):
                if src_thumb in moved_files:
                    part["thumb_path"] = moved_files[src_thumb]
                else:
                    dst_thumb = job_dir / f"part{idx}_{part.get('kind', 'video')}_thumb.jpg"
                    shutil.move(src_thumb, str(dst_thumb))
                    moved_files[src_thumb] = str(dst_thumb)
                    part["thumb_path"] = str(dst_thumb)

            persisted_parts.append(part)

        if temp_trimmed_source and temp_trimmed_source not in moved_files and os.path.exists(temp_trimmed_source):
            try:
                os.remove(temp_trimmed_source)
            except OSError:
                pass

        now_ts = time.time()
        job_data = {
            "id": job_id,
            "created_at": now_ts,
            "created_iso": datetime.fromtimestamp(now_ts).astimezone().isoformat(),
            "scheduled_at": float(scheduled_at) if scheduled_at else None,
            "scheduled_iso": datetime.fromtimestamp(scheduled_at).astimezone().isoformat() if scheduled_at else None,
            "keep_rendered_for_review": bool(keep_rendered_for_review),
            "reason": reason,
            "attempts": 0 if scheduled_at else 1,
            "source_video_path": str(orig_path),
            "source_video_paths": staged_source_paths,
            "queued_source_path": str(queued_source) if queued_source else None,
            "final_uploaded_dir": str(final_uploaded_dir),
            "shorts_archive_dir": str(shorts_archive_dir),
            "uploaded_links": list(uploaded_links),
            "pending_parts": persisted_parts,
        }
        _write_json_atomic(job_dir / "job.json", job_data)

        # Deduplicate older pending jobs pointing to the same clip & destination
        for _, old_dir, old_data in _get_pending_job_dirs():
            if old_dir == job_dir:
                continue
            if (
                old_data.get("final_uploaded_dir") == str(final_uploaded_dir)
                and Path(old_data.get("source_video_path", "")).name == orig_path.name
            ):
                shutil.rmtree(old_dir, ignore_errors=True)

        total_pending = len(_get_pending_job_dirs())

    sched_note = f", scheduled={_format_retry_time(scheduled_at)}" if scheduled_at else ""
    _log_queue(f"Enqueued {orig_path.name} ({len(persisted_parts)} part(s), reason={reason}{sched_note}). Queue size: {total_pending}")
    return job_dir, total_pending


def _is_transient_auth_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    if any(k in msg for k in ("invalid_grant", "unauthorized_client", "invalid_client", "token has been expired or revoked")):
        return False
    return any(k in msg for k in (
        "name resolution", "temporary failure", "timed out", "connectionerror",
        "max retries exceeded", "connection reset", "connection aborted",
        "remote end closed", "network is unreachable", "ssl", "eof occurred",
        "429", "500", "502", "503", "504",
    ))


def _authenticate_youtube(headless: bool = False):
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    creds = None
    if TOKEN_FILE.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
        except Exception as e:
            print("Token load error:", e)
            creds = None

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                _write_text_atomic(TOKEN_FILE, creds.to_json(), mode=0o600)
            except Exception as e:
                print("Token refresh failed:", e)
                if headless and _is_transient_auth_error(e):
                    return None, "transient"
                creds = None

        if not creds:
            if headless:
                return None, "auth_required"
            if not CLIENT_SECRETS_FILE.exists():
                return None, "missing_secrets"

            notify("Authentication Required", "Please approve access in your browser for YouTube.", expire_ms=5000)
            flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRETS_FILE), SCOPES)
            creds = flow.run_local_server(port=0)
            _write_text_atomic(TOKEN_FILE, creds.to_json(), mode=0o600)
            notify("Authentication Successful!", "Saved credentials for YouTube.", expire_ms=3000)

    return build("youtube", "v3", credentials=creds), None


def get_authenticated_service(headless: bool = False):
    service, _ = _authenticate_youtube(headless=headless)
    return service


def _classify_upload_exception(exc: Exception):
    text_parts = [str(exc)]
    content = getattr(exc, "content", None)
    if isinstance(content, (bytes, bytearray)):
        text_parts.append(content.decode("utf-8", errors="ignore"))
    elif content is not None:
        text_parts.append(str(content))
    details = getattr(exc, "error_details", None)
    if details:
        text_parts.append(str(details))
    msg_lower = " ".join(text_parts).lower()

    if "uploadlimitexceeded" in msg_lower:
        return "uploadLimitExceeded"
    if "quotaexceeded" in msg_lower or "dailylimitexceeded" in msg_lower:
        return "quotaExceeded"

    status = getattr(getattr(exc, "resp", None), "status", None)
    if status in (429, 500, 502, 503, 504):
        return "transientError"
    if isinstance(exc, (ConnectionError, TimeoutError, OSError)) or any(
        k in msg_lower for k in (
            "timed out", "temporary failure in name resolution", "name resolution",
            "connection reset", "connection aborted", "broken pipe", "ssl", "eof occurred",
        )
    ):
        return "transientError"
    return None


def _execute_video_upload_with_status(
    youtube,
    file_path: str,
    title: str,
    description: str,
    tags: list,
    category_id: str,
    privacy: str,
    thumb_path: str = None,
    max_chunk_retries: int = 3,
    base_retry_delay: float = 2.0,
    sleep_fn=time.sleep,
    rng=None,
) -> tuple:
    from googleapiclient.http import MediaFileUpload
    rand = rng if rng is not None else random
    body = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tags,
            "categoryId": str(category_id)
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False
        }
    }

    media = MediaFileUpload(file_path, chunksize=10 * 1024 * 1024, resumable=True)
    request = youtube.videos().insert(
        part=",".join(body.keys()),
        body=body,
        media_body=media
    )

    response = None
    chunk_retries = 0
    while response is None:
        try:
            status, response = request.next_chunk()
            chunk_retries = 0
            if status:
                progress = int(status.progress() * 100)
                print(f"Uploading ({Path(file_path).name}): {progress}%")
        except Exception as e:
            err_kind = _classify_upload_exception(e)
            if err_kind == "transientError" and chunk_retries < max(0, int(max_chunk_retries)):
                chunk_retries += 1
                delay = (float(base_retry_delay) * (2 ** (chunk_retries - 1))) + float(rand.uniform(0.0, 1.0))
                print(
                    f"[Upload Retry {chunk_retries}/{max_chunk_retries}] transientError on "
                    f"{Path(file_path).name}; backing off {delay:.2f}s: {e}"
                )
                sleep_fn(delay)
                continue
            if err_kind:
                print(f"[Upload Deferred] {err_kind}: {e}")
                return None, None, err_kind
            raise

    if not response or "id" not in response:
        return None, None, "transientError"

    video_id = response.get("id")
    video_url = f"https://youtu.be/{video_id}"
    print(f"Upload complete for {Path(file_path).name}. Video ID: {video_id}")

    if thumb_path and os.path.exists(thumb_path):
        try:
            youtube.thumbnails().set(
                videoId=video_id,
                media_body=MediaFileUpload(thumb_path)
            ).execute()
            print("Thumbnail uploaded successfully!")
        except Exception as e:
            print("Thumbnail upload warning:", e)
        finally:
            if os.path.exists(thumb_path):
                try:
                    os.remove(thumb_path)
                except OSError:
                    pass

    return video_id, video_url, None


def _execute_video_upload(youtube, file_path: str, title: str, description: str, tags: list, category_id: str, privacy: str, thumb_path: str = None) -> tuple:
    vid_id, vid_url, err_kind = _execute_video_upload_with_status(
        youtube, file_path, title, description, tags, category_id, privacy, thumb_path
    )
    if err_kind == "uploadLimitExceeded":
        notify("⚠️ YouTube Daily Upload Limit Reached", "YouTube limits standard channels to 10 uploads/day.\nYour quota will reset in ~24 hours.", icon="dialog-warning", expire_ms=8000)
    elif err_kind == "quotaExceeded":
        notify("⚠️ YouTube API Quota Reached", "YouTube API daily quota exceeded.\nWill retry after midnight PT reset.", icon="dialog-warning", expire_ms=8000)
    return vid_id, vid_url


def _cleanup_temp_files(paths: list):
    for p in paths:
        if p and os.path.exists(p):
            try:
                os.remove(p)
            except OSError:
                pass


def process_upload_queue(force: bool = False, ignore_schedule: bool = False) -> int:
    """
    Processes queued YouTube uploads FIFO once each job's scheduled upload time arrives
    and any daily upload/API limit cooldown has elapsed (unless force/ignore_schedule).
    """
    QUEUE_WORKER_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(QUEUE_WORKER_LOCK_FILE, "w", encoding="utf-8") as worker_lock:
        try:
            fcntl.flock(worker_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("[Queue] Another queue worker is already running; skipping.")
            return 0

        now_ts = time.time()
        state = _reconcile_quota_recovery(now_ts=now_ts)

        jobs = _get_pending_job_dirs()
        if not jobs:
            return 0

        due_jobs = [
            item for item in jobs
            if ignore_schedule or float(item[2].get("scheduled_at") or 0.0) <= now_ts
        ]
        if not due_jobs:
            next_sched = min(float(item[2].get("scheduled_at") or 0.0) for item in jobs)
            print(f"[Queue] {len(jobs)} scheduled item(s) waiting; next upload at {_format_retry_time(next_sched)}.")
            return 0

        if not force and float(state.get("next_retry_at", 0) or 0) > now_ts:
            print(
                f"[Queue] {len(due_jobs)} due item(s) waiting ({state.get('limit_reason', 'cooldown')}); "
                f"next retry at {_format_retry_time(state['next_retry_at'])}."
            )
            return 0

        youtube, auth_err = _authenticate_youtube(headless=True)
        if not youtube:
            if auth_err == "transient":
                state = _record_limit_state("transientError")
                _log_queue(f"Network/DNS error refreshing OAuth token; retrying at {_format_retry_time(state['next_retry_at'])}.")
                return 0
            _log_queue(f"Authentication required ({auth_err}); waiting for interactive sign-in.")
            notify(
                "🔐 YouTube Re-Auth Needed",
                f"{len(due_jobs)} queued clip(s) waiting. Export one clip manually or sign in to refresh token.",
                icon="dialog-warning",
                expire_ms=9000,
            )
            return 1

        _log_queue(f"Processing {len(due_jobs)} due upload job(s) ({len(jobs)} total queued)...")
        succeeded_jobs = 0

        for _, job_dir, job in due_jobs:
            pending_parts = list(job.get("pending_parts") or [])
            uploaded_links = list(job.get("uploaded_links") or [])
            last_privacy = "public"
            review_mode = bool(job.get("keep_rendered_for_review"))

            while pending_parts:
                part = pending_parts[0]
                last_privacy = part.get("privacy", last_privacy)
                media_path = part.get("file_path")

                # Fall back to archived/source clip path if a non-temporary media path was moved
                if (not media_path or not os.path.exists(media_path)) and not part.get("delete_media_on_done"):
                    for cand in (job.get("queued_source_path"), job.get("source_video_path")):
                        if cand and os.path.exists(cand):
                            media_path = cand
                            break

                if not media_path or not os.path.exists(media_path):
                    if review_mode and part.get("keep_in_place"):
                        # Restore any staged compilation sources from queued/ back to exported/ if unused by other jobs
                        other_refs = set()
                        for _, o_dir, o_job in _get_pending_job_dirs():
                            if o_dir == job_dir:
                                continue
                            for o_sp in (o_job.get("source_video_paths") or []):
                                if o_sp:
                                    other_refs.add(str(Path(o_sp).resolve()))
                        restored_n = 0
                        for sp_raw in (job.get("source_video_paths") or []):
                            if not sp_raw:
                                continue
                            sp_p = Path(sp_raw).resolve()
                            if str(sp_p) in other_refs:
                                continue
                            if sp_p.is_file() and sp_p.parent.name == "queued":
                                restore_dst = sp_p.parent.parent / sp_p.name
                                if not restore_dst.exists():
                                    shutil.move(str(sp_p), str(restore_dst))
                                    restored_n += 1
                                try:
                                    if sp_p.parent.is_dir() and not any(sp_p.parent.iterdir()):
                                        sp_p.parent.rmdir()
                                except OSError:
                                    pass
                        _log_queue(
                            f"[Queue Cancelled] Review Short missing/removed by user ({Path(media_path).name if media_path else job_dir.name}); restored {restored_n} staged source clip(s) to exported/."
                        )
                        _cleanup_temp_files([part.get("thumb_path")])
                        shutil.rmtree(job_dir, ignore_errors=True)
                    else:
                        _log_queue(f"[Queue Warn] Missing media for {job_dir.name}; moving job to _failed.")
                        failed_dir = QUEUE_DIR / "_failed"
                        failed_dir.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(job_dir), str(failed_dir / job_dir.name))
                    pending_parts = None
                    break

                thumb_path = part.get("thumb_path")
                if thumb_path and not os.path.exists(thumb_path):
                    thumb_path = None

                try:
                    vid_id, vid_url, err_kind = _execute_video_upload_with_status(
                        youtube,
                        media_path,
                        part.get("title", "Quake Live Highlight"),
                        part.get("description", ""),
                        part.get("tags") or [],
                        str(part.get("category_id", "20")),
                        part.get("privacy", "public"),
                        thumb_path,
                    )
                except Exception as exc:
                    attempts = int(job.get("attempts", 0)) + 1
                    job["attempts"] = attempts
                    job["last_error"] = str(exc)
                    job["last_attempt_at"] = time.time()
                    _write_json_atomic(job_dir / "job.json", job)
                    _log_queue(f"[Queue Error] Unexpected failure on {job_dir.name} (attempt {attempts}): {exc}")
                    if attempts >= 5:
                        failed_dir = QUEUE_DIR / "_failed"
                        failed_dir.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(job_dir), str(failed_dir / job_dir.name))
                    pending_parts = None
                    break

                if vid_id:
                    _record_successful_upload(vid_id, part.get("title", ""), content_hash=part.get("content_hash"))
                    _clear_limit_state()
                    link = f"https://www.youtube.com/shorts/{vid_id}" if part.get("kind") == "shorts" else vid_url
                    uploaded_links.append(link)
                    pending_parts.pop(0)
                    if review_mode and not pending_parts:
                        dest_moved = _archive_uploaded_sources(
                            job.get("source_video_path"),
                            queued_source_path=job.get("queued_source_path"),
                            shorts_archive_dir=job.get("shorts_archive_dir"),
                            final_uploaded_dir=job.get("final_uploaded_dir"),
                            source_video_paths=job.get("source_video_paths"),
                        )
                        job["_archived_dest"] = str(dest_moved) if dest_moved else None
                    if part.get("delete_media_on_done"):
                        _cleanup_temp_files([media_path, thumb_path])
                    job["pending_parts"] = pending_parts
                    job["uploaded_links"] = uploaded_links
                    _write_json_atomic(job_dir / "job.json", job)
                    _log_queue(f"[Queue Uploaded] {part.get('kind', 'video')} -> {link}")
                    continue

                if err_kind in RETRYABLE_UPLOAD_ERRORS:
                    job["attempts"] = int(job.get("attempts", 0)) + 1
                    job["reason"] = err_kind
                    job["last_attempt_at"] = time.time()
                    _write_json_atomic(job_dir / "job.json", job)
                    state = _record_limit_state(err_kind)
                    remaining = len(_get_pending_job_dirs())
                    _log_queue(
                        f"[Queue Paused] Hit {err_kind}; {remaining} clip(s) remain queued. "
                        f"Next retry: {_format_retry_time(state['next_retry_at'])}"
                    )
                    return 0

            if pending_parts is None:
                continue

            dest_moved = Path(job["_archived_dest"]) if job.get("_archived_dest") else _archive_uploaded_sources(
                job.get("source_video_path"),
                queued_source_path=job.get("queued_source_path"),
                shorts_archive_dir=job.get("shorts_archive_dir"),
                final_uploaded_dir=job.get("final_uploaded_dir"),
                source_video_paths=job.get("source_video_paths"),
            )
            shutil.rmtree(job_dir, ignore_errors=True)
            _notify_upload_success(uploaded_links, dest_moved, last_privacy, from_queue=True)
            succeeded_jobs += 1

        if not _get_pending_job_dirs():
            _clear_limit_state()
            _log_queue(f"Queue drain complete ({succeeded_jobs} job(s) uploaded, 0 remaining).")
        else:
            _log_queue(f"Queue pass complete ({succeeded_jobs} job(s) uploaded).")
        return 0


def get_queue_status_dict(now_ts: float | None = None) -> dict:
    now = now_ts if now_ts is not None else time.time()
    state = _reconcile_quota_recovery(now_ts=now)
    jobs = _get_pending_job_dirs()
    serialized = []
    for idx, (_, job_dir, data) in enumerate(jobs, 1):
        sched_ts = data.get("scheduled_at")
        serialized.append({
            "index": idx,
            "id": data.get("id", job_dir.name),
            "source_name": Path(data.get("source_video_path", job_dir.name)).name,
            "parts": [p.get("kind", "video") for p in data.get("pending_parts", [])],
            "scheduled_at": float(sched_ts) if sched_ts else None,
            "scheduled_iso": data.get("scheduled_iso"),
            "due": (float(sched_ts) <= now) if sched_ts else True,
            "attempts": int(data.get("attempts", 0)),
            "reason": data.get("reason"),
            "review_mode": bool(data.get("keep_rendered_for_review")),
        })
    return {
        "tool": "shorts_uploader",
        "version": VERSION,
        "timestamp": now,
        "pending_count": len(serialized),
        "cooldown_active": _is_limit_cooldown_active(state, now_ts=now),
        "limit_state": state,
        "jobs": serialized,
    }


def print_queue_status(as_json: bool = False):
    report = get_queue_status_dict()
    if as_json:
        print(json.dumps(report, indent=2))
        return
    state = report["limit_state"]
    print(f"Pending queued clips: {report['pending_count']}")
    if state.get("limit_reason"):
        print(
            f"Active limit state  : {state['limit_reason']} "
            f"(hit {_format_retry_time(state.get('limit_hit_at'))}, "
            f"next retry {_format_retry_time(state.get('next_retry_at'))}, "
            f"jitter={state.get('retry_jitter_sec', 0)}s)"
        )
    else:
        print("Active limit state  : none")
    for item in report["jobs"]:
        parts_str = ", ".join(item["parts"])
        if item["scheduled_at"]:
            sched_str = "due now" if item["due"] else f"scheduled {_format_retry_time(item['scheduled_at'])}"
        else:
            sched_str = "immediate"
        print(f"  {item['index']}. {item['source_name']} [{parts_str}] | {sched_str} | attempts={item['attempts']} | reason={item['reason']}")


def upload_video(video_path: str, enemy: str = None, weapon: str = None, special_play: str = None, custom_title: str = None, prompt: bool = False, shorts: bool = None, shorts_style: str = None, dual_upload: bool = None, cut_on_death: bool = None, include_hud: bool = None, player: str = None, custom_desc: str = None, action_slowmo: bool = None, slowmo_speed: float = None, action_zoom: bool = None, action_emojis: bool = None, action_audio: bool = None, start_time: float = None, force_upload: bool = False, output_short_path: str = None, schedule_at: float = None, queue_only: bool = False, keep_rendered_for_review: bool = False):
    if not os.path.exists(video_path):
        notify("Upload Failed", f"File not found: {video_path}", icon="dialog-error")
        return

    config = load_config()

    stem = Path(video_path).stem
    overrides = {}
    if OVERRIDES_FILE.exists():
        try:
            with open(OVERRIDES_FILE, "r") as f:
                all_overrides = json.load(f)
                overrides = all_overrides.get(stem, {})
        except Exception as e:
            print("Error loading clip overrides:", e)

    start_time = start_time if start_time is not None else float(overrides.get("start_time", 0.0))
    temp_trimmed_source = None
    original_video_to_move = video_path
    if start_time > 0.05:
        temp_trimmed_source = f"/tmp/{stem}_start_{start_time:.2f}_{int(time.time())}.mp4"
        cmd_trim = [
            "ffmpeg", "-y", "-ss", str(start_time),
            "-i", video_path,
            "-c:v", "h264_nvenc", "-preset", "p4", "-cq", "14",
            "-c:a", "aac", "-b:a", "320k",
            temp_trimmed_source
        ]
        res_trim = subprocess.run(cmd_trim, capture_output=True, text=True)
        if res_trim.returncode == 0 and os.path.exists(temp_trimmed_source) and os.path.getsize(temp_trimmed_source) > 1000:
            print(f"[Clip Trim] Cut beginning from 0.0s to {start_time:.2f}s as requested.")
            video_path = temp_trimmed_source
        else:
            _cleanup_temp_files([temp_trimmed_source])
            temp_trimmed_source = None

    player_name = player or overrides.get("player") or config.get("player_name", "Player")
    enemy = enemy or overrides.get("enemy")
    weapon = weapon or overrides.get("weapon")
    special_play = special_play or overrides.get("special_play")
    custom_title = custom_title or overrides.get("custom_title")
    custom_desc = custom_desc or overrides.get("custom_desc")

    dur = 15.0
    try:
        dur_res = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", video_path],
            capture_output=True, text=True
        )
        dur = float(dur_res.stdout.strip())
    except Exception:
        pass

    should_cut = cut_on_death if cut_on_death is not None else config.get("cut_before_respawn", config.get("cut_on_death", True))
    cut_chime_enabled = config.get("cut_recording_chime", True)
    cutoff_delay = float(config.get("death_cutoff_delay", 0.5))

    cut_duration = None
    if should_cut or cut_chime_enabled:
        has_cut, cut_t, total_d, reason = detect_clip_cut_point(
            video_path,
            player_name=player_name,
            cutoff_delay=cutoff_delay,
            check_chime=cut_chime_enabled,
            check_ocr=should_cut
        )
        if has_cut and cut_t < dur - 0.1:
            cut_duration = cut_t
            print(f"[Clip Cut] Ending trimmed to {cut_duration:.2f}s ({reason}) to cut out erroneous post-round/respawn/chime footage.")

    if prompt:
        e, w, s, c = prompt_frag_details(video_path, player_name)
        if e is None and w is None and s is None and c is None:
            print("Upload cancelled by user.")
            _cleanup_temp_files([temp_trimmed_source])
            return
        enemy = e or enemy or ""
        weapon = w or weapon or ""
        special_play = s or special_play or ""
        custom_title = c or custom_title or ""
    elif not enemy or not weapon:
        notify("🔍 Analyzing Video...", f"{Path(video_path).name}\nDetecting enemy frags & weapons...", icon="video-x-generic", expire_ms=3000)
        auto_data = analyze_video_gameplay(video_path, player_name=player_name, max_duration=cut_duration)
        enemy = enemy or auto_data.get("enemy", "")
        weapon = weapon or auto_data.get("weapon", "")
        special_play = special_play or auto_data.get("feat", "")
        custom_title = custom_title or ""

    is_shorts = (shorts is True) or (shorts is None and config.get("shorts_mode", True) and dur <= 60.0)
    shorts_style = shorts_style or config.get("shorts_style", "crop")
    should_dual = dual_upload if dual_upload is not None else config.get("dual_upload", True)
    should_include_hud = include_hud if include_hud is not None else config.get("include_hud_overlays", True)

    enable_action_slowmo = action_slowmo if action_slowmo is not None else config.get("action_slowmo", True)
    speed_action_slowmo = slowmo_speed if slowmo_speed is not None else float(config.get("action_slowmo_speed", 0.25))
    enable_zoom = action_zoom if action_zoom is not None else config.get("action_zoom", True)
    enable_emojis = action_emojis if action_emojis is not None else config.get("action_emojis", True)
    enable_audio_sfx = action_audio if action_audio is not None else config.get("action_excitement_audio", True)

    subtitles_ass = None
    if is_shorts and config.get("display_left_chat", True):
        subtitles_ass = generate_chat_subtitles(video_path, max_duration=cut_duration, player_name=player_name)

    if not TOKEN_FILE.exists() and not CLIENT_SECRETS_FILE.exists():
        _cleanup_temp_files([subtitles_ass])
        handle_browser_upload(video_path, config, enemy, weapon, special_play, custom_title)
        _cleanup_temp_files([temp_trimmed_source])
        return

    privacy = config.get("privacy_status", "public")
    cat_id = str(config.get("category_id", "20"))
    server_info = get_quake_server_info()
    upload_parts = []

    if is_shorts:
        style_desc = "full-screen vertical trim" if shorts_style == "crop" else "blurred background"
        cut_notice = f"\nStopping at {cut_duration:.1f}s (cut before respawn)" if cut_duration else ""
        chat_notice = "\nChat text displayed at bottom" if subtitles_ass else ""
        hud_notice = "\nHUD (Scores & Health/Armor) included" if should_include_hud else ""
        slowmo_notice = f"\nAction Climax Slow-Mo ({speed_action_slowmo}x) & SFX" if (shorts_style == "crop" and enable_action_slowmo) else ""
        notify("📱 Creating YouTube Short (9:16)...", f"{Path(video_path).name}{cut_notice}{chat_notice}{hud_notice}{slowmo_notice}\nFormatting {style_desc} with NVENC...", icon="video-x-generic", expire_ms=3500)

        climax_details = None
        if shorts_style == "crop" and enable_action_slowmo:
            climax_details = detect_action_climax_window(video_path, max_duration=cut_duration, player_name=player_name, return_details=True)

        shorts_target = None
        target_lufs = float(config.get("audio_loudness_i", -15.0))
        target_tp = float(config.get("audio_true_peak", -1.5))
        try:
            shorts_target = convert_to_shorts_format(
                video_path,
                style=shorts_style,
                max_duration=cut_duration,
                subtitles_ass_path=subtitles_ass,
                include_hud=should_include_hud,
                target_lufs=target_lufs,
                true_peak=target_tp,
                weapon=weapon or "",
                feat=special_play or "",
                custom_title=custom_title or "",
                enable_action_slowmo=enable_action_slowmo,
                slowmo_speed=speed_action_slowmo,
                enable_zoom=enable_zoom,
                enable_emojis=enable_emojis,
                enable_audio_sfx=enable_audio_sfx,
                action_climax_window=climax_details,
            )
        except Exception as e:
            print("Shorts conversion failed:", e)
        finally:
            _cleanup_temp_files([subtitles_ass])

        if shorts_target and os.path.exists(shorts_target):
            if output_short_path:
                dest_short = Path(output_short_path)
                dest_short.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(shorts_target, str(dest_short))
                shorts_target = str(dest_short)
            s_title, s_desc, s_tags = generate_metadata(video_path, config, enemy, weapon, special_play, custom_title, is_shorts=True, server_info=server_info, player=player_name, custom_desc=custom_desc)
            thumb_focus = None
            if climax_details and len(climax_details) >= 2:
                repeat_f = max(2, int(round(1.0 / max(0.1, speed_action_slowmo))))
                cs, ce = climax_details[0], climax_details[1]
                thumb_focus = (cs, cs + (ce - cs) * repeat_f)
            s_thumb = None
            try:
                s_thumb = extract_action_thumbnail(shorts_target, focus_window=thumb_focus)
            except Exception:
                pass
            upload_parts.append({
                "kind": "shorts",
                "file_path": shorts_target,
                "thumb_path": s_thumb,
                "title": s_title,
                "description": s_desc,
                "tags": s_tags,
                "category_id": cat_id,
                "privacy": privacy,
                "delete_media_on_done": True,
                "content_hash": compute_media_content_hash(shorts_target),
            })

        if should_dual:
            w_title, w_desc, w_tags = generate_metadata(video_path, config, enemy, weapon, special_play, custom_title, is_shorts=False, server_info=server_info, player=player_name, custom_desc=custom_desc)
            w_thumb = None
            try:
                w_thumb = extract_action_thumbnail(video_path)
            except Exception:
                pass
            upload_parts.append({
                "kind": "widescreen",
                "file_path": video_path,
                "thumb_path": w_thumb,
                "title": w_title,
                "description": w_desc,
                "tags": w_tags,
                "category_id": cat_id,
                "privacy": privacy,
                "delete_media_on_done": bool(temp_trimmed_source and video_path == temp_trimmed_source),
                "content_hash": compute_media_content_hash(video_path),
            })
    else:
        w_title, w_desc, w_tags = generate_metadata(video_path, config, enemy, weapon, special_play, custom_title, is_shorts=False, server_info=server_info, player=player_name, custom_desc=custom_desc)
        w_thumb = None
        try:
            w_thumb = extract_action_thumbnail(video_path)
        except Exception:
            pass
        upload_parts.append({
            "kind": "widescreen",
            "file_path": video_path,
            "thumb_path": w_thumb,
            "title": w_title,
            "description": w_desc,
            "tags": w_tags,
            "category_id": cat_id,
            "privacy": privacy,
            "delete_media_on_done": bool(temp_trimmed_source and video_path == temp_trimmed_source),
            "content_hash": compute_media_content_hash(video_path),
        })

    if not upload_parts:
        _cleanup_temp_files([temp_trimmed_source])
        return

    if queue_only or (schedule_at is not None and float(schedule_at) > time.time()):
        sched_ts = float(schedule_at) if schedule_at is not None else time.time()
        _, total_pending = _enqueue_upload_job(
            original_video_to_move,
            upload_parts,
            [],
            "scheduled" if schedule_at else "queued",
            temp_trimmed_source=temp_trimmed_source,
            scheduled_at=sched_ts,
            keep_rendered_for_review=keep_rendered_for_review,
        )
        print(
            f"[Scheduled #{total_pending}] {Path(upload_parts[0]['file_path']).name} -> "
            f"{_format_retry_time(sched_ts)}"
        )
        return upload_parts[0]["file_path"]

    # If a daily limit cooldown is already active, queue right away without wasting API quota
    queue_state = _reconcile_quota_recovery()
    if not force_upload and _is_limit_cooldown_active(queue_state):
        limit_reason = queue_state.get("limit_reason", "uploadLimitExceeded")
        _, total_pending = _enqueue_upload_job(
            original_video_to_move, upload_parts, [], limit_reason, temp_trimmed_source=temp_trimmed_source,
            keep_rendered_for_review=keep_rendered_for_review,
        )
        notify(
            f"⏳ Queued for Auto-Upload (#{total_pending})",
            f"{Path(original_video_to_move).name}\nYouTube limit active — auto-retry at {_format_retry_time(queue_state.get('next_retry_at'))}.",
            icon="dialog-information",
            expire_ms=7000,
        )
        return

    youtube = get_authenticated_service()
    if not youtube:
        _cleanup_temp_files([p.get("thumb_path") for p in upload_parts] + [p.get("file_path") for p in upload_parts if p.get("delete_media_on_done")])
        handle_browser_upload(video_path, config, enemy, weapon, special_play, custom_title)
        _cleanup_temp_files([temp_trimmed_source])
        return

    uploaded_links = []
    for idx, part in enumerate(upload_parts):
        if part["kind"] == "shorts":
            detail_line = f"Target: {enemy} | Weapon: {weapon}" if enemy else f"Weapon: {weapon}"
            notify("⏳ Uploading YouTube Short...", f"{part['title']}\n{detail_line}\nVisibility: {privacy.upper()}", icon="emblem-synchronizing", expire_ms=4000)
        elif is_shorts:
            notify("🖥️ Uploading 1440p Widescreen Version...", f"Original 2560x1440 60FPS for {Path(video_path).name}...", icon="emblem-synchronizing", expire_ms=4000)
        else:
            detail_line = f"Target: {enemy} | Weapon: {weapon}" if enemy else f"Weapon: {weapon}"
            notify("⏳ Uploading Video to YouTube...", f"{part['title']}\n{detail_line}\nVisibility: {privacy.upper()}", icon="emblem-synchronizing", expire_ms=5000)

        vid_id, vid_url, err_kind = _execute_video_upload_with_status(
            youtube,
            part["file_path"],
            part["title"],
            part["description"],
            part["tags"],
            part["category_id"],
            part["privacy"],
            part.get("thumb_path"),
        )

        if vid_id:
            _record_successful_upload(vid_id, part["title"], content_hash=part.get("content_hash"))
            _clear_limit_state()
            link = f"https://www.youtube.com/shorts/{vid_id}" if part["kind"] == "shorts" else vid_url
            uploaded_links.append(link)
            if part.get("delete_media_on_done"):
                _cleanup_temp_files([part.get("file_path")])
            continue

        if err_kind in RETRYABLE_UPLOAD_ERRORS:
            state = _record_limit_state(err_kind)
            _, total_pending = _enqueue_upload_job(
                original_video_to_move,
                upload_parts[idx:],
                uploaded_links,
                err_kind,
                temp_trimmed_source=temp_trimmed_source,
            )
            retry_str = _format_retry_time(state.get("next_retry_at"))
            if err_kind == "uploadLimitExceeded":
                notify(
                    f"⏳ Daily Limit Reached — Queued (#{total_pending})",
                    f"{Path(original_video_to_move).name}\nWill auto-upload once an opening frees up.\nNext check: {retry_str}",
                    icon="dialog-warning",
                    expire_ms=9000,
                )
            elif err_kind == "quotaExceeded":
                notify(
                    f"⏳ API Quota Reached — Queued (#{total_pending})",
                    f"{Path(original_video_to_move).name}\nWill auto-upload after midnight PT reset.\nNext check: {retry_str}",
                    icon="dialog-warning",
                    expire_ms=9000,
                )
            else:
                notify(
                    f"⏳ Upload Deferred — Queued (#{total_pending})",
                    f"{Path(original_video_to_move).name}\nTemporary network error — next retry: {retry_str}",
                    icon="dialog-warning",
                    expire_ms=8000,
                )
            return

    _cleanup_temp_files([temp_trimmed_source])
    if uploaded_links:
        dest_moved = _archive_uploaded_sources(original_video_to_move)
        _notify_upload_success(uploaded_links, dest_moved, privacy, from_queue=False)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Quake Live / Arena FPS YouTube Shorts Uploader")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("video", nargs="?", default=None, help="Path to video file")
    parser.add_argument("--process-queue", action="store_true", help="Upload pending queued clips whose scheduled time and cooldown are due")
    parser.add_argument("--queue-status", action="store_true", help="Display pending upload queue status")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output for --queue-status")
    parser.add_argument("--force-queue", "--force-upload", dest="force_queue", action="store_true", help="Ignore cooldown backoff when uploading or draining queue")
    parser.add_argument("--ignore-schedule", action="store_true", help="Process future-scheduled queued items immediately")
    parser.add_argument("--queue-only", action="store_true", help="Render and enqueue clip without uploading immediately")
    parser.add_argument("--schedule-at", default=None, help="Schedule upload at ISO datetime or Unix epoch timestamp")
    parser.add_argument("--output-short", default=None, help="Write rendered Short MP4 to this exact file path")
    parser.add_argument("--review", action="store_true", help="Keep rendered Short and original in place for review until uploaded, then delete Short and archive original")
    parser.add_argument("--enemy", default=None, help="Enemy player name(s)")
    parser.add_argument("--weapon", default=None, help="Weapon used")
    parser.add_argument("--feat", default=None, help="Special feat / highlight")
    parser.add_argument("--title", default=None, help="Custom YouTube title")
    parser.add_argument("--player", default=None, help="POV player name (default from config: Player)")
    parser.add_argument("--desc", default=None, help="Custom YouTube description")
    parser.add_argument("--prompt", "--manual", action="store_true", help="Prompt interactive GUI dialog instead of auto-analyzing")
    parser.add_argument("--shorts", action="store_true", default=None, help="Force formatting and uploading as a 9:16 vertical YouTube Short")
    parser.add_argument("--horizontal", "--widescreen", dest="shorts", action="store_false", help="Force 16:9 widescreen upload instead of Short")
    parser.add_argument("--shorts-style", choices=["crop", "blur"], default=None, help="Shorts layout: 'crop' (full vertical trim) or 'blur' (blurred background)")
    parser.add_argument("--dual", dest="dual_upload", action="store_true", default=None, help="Upload both 9:16 Short and 16:9 widescreen versions")
    parser.add_argument("--no-dual", dest="dual_upload", action="store_false", help="Upload only one version")
    parser.add_argument("--cut-on-death", "--cut-respawn", "--cut-before-respawn", dest="cut_on_death", action="store_true", default=None, help="Stop video before respawn/scoreboard (whether died or survived)")
    parser.add_argument("--no-cut-on-death", "--no-cut-respawn", dest="cut_on_death", action="store_false", help="Do not cut video before respawn")
    parser.add_argument("--include-hud", dest="include_hud", action="store_true", default=None, help="Include top scores and full bottom Health/Armor HUD overlay")
    parser.add_argument("--no-include-hud", dest="include_hud", action="store_false", help="Do not overlay HUD elements")
    parser.add_argument("--slowmo", dest="action_slowmo", action="store_true", default=None, help="Enable action climax slow-motion zoom & highlights")
    parser.add_argument("--no-slowmo", dest="action_slowmo", action="store_false", help="Disable action climax slow-motion")
    parser.add_argument("--slowmo-speed", type=float, default=None, help="Action slow-motion playback speed (default: 0.25)")
    parser.add_argument("--zoom", dest="action_zoom", action="store_true", default=None, help="Enable dynamic action zoom on climax/frags")
    parser.add_argument("--no-zoom", dest="action_zoom", action="store_false", help="Disable dynamic action zoom")
    parser.add_argument("--emojis", dest="action_emojis", action="store_true", default=None, help="Enable excitement/weapon emoji overlays")
    parser.add_argument("--no-emojis", dest="action_emojis", action="store_false", help="Disable emoji overlays")
    parser.add_argument("--excitement-audio", dest="action_audio", action="store_true", default=None, help="Enable iconic Quake announcer & excitement audio")
    parser.add_argument("--no-excitement-audio", dest="action_audio", action="store_false", help="Disable excitement audio")
    parser.add_argument("--start-time", "--ss", type=float, default=None, help="Start time in seconds to cut off beginning of video")
    args = parser.parse_args()

    if args.queue_status:
        print_queue_status(as_json=args.as_json)
        sys.exit(0)
    if args.process_queue:
        sys.exit(process_upload_queue(force=args.force_queue, ignore_schedule=args.ignore_schedule))
    if not args.video:
        parser.error("the following arguments are required: video (or use --process-queue / --queue-status)")

    sched_at = None
    if args.schedule_at:
        try:
            sched_at = float(args.schedule_at)
        except ValueError:
            sched_at = datetime.fromisoformat(args.schedule_at).timestamp()

    upload_video(
        video_path=args.video,
        enemy=args.enemy,
        weapon=args.weapon,
        special_play=args.feat,
        custom_title=args.title,
        prompt=args.prompt,
        shorts=args.shorts,
        shorts_style=args.shorts_style,
        dual_upload=args.dual_upload,
        cut_on_death=args.cut_on_death,
        include_hud=args.include_hud,
        player=args.player,
        custom_desc=args.desc,
        action_slowmo=args.action_slowmo,
        slowmo_speed=args.slowmo_speed,
        action_zoom=args.action_zoom,
        action_emojis=args.action_emojis,
        action_audio=args.action_audio,
        start_time=args.start_time,
        force_upload=args.force_queue,
        output_short_path=args.output_short,
        schedule_at=sched_at,
        queue_only=args.queue_only,
        keep_rendered_for_review=args.review,
    )
