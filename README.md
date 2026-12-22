# Arena Shorts Uploader (`arena-shorts-uploader`)

AI-assisted YouTube Shorts formatter, gameplay highlight analyzer, NVENC montage builder, and quota-aware upload queue for Linux arena FPS clips (Quake Live).

## Components

- **`shorts_uploader.py`**:
  - Single-pass HUD timeline analyzer (`RapidOCR` with angle classification disabled + `OpenCV`) featuring local Quake `pak00.pk3` medal/weapon template matching (discovered dynamically when present), row-grouped killfeed parsing, `Tab`/Match-Summary scoreboard gating, pre-clip state filtering, damage cooldown deduplication, and HSV-accurate chat extraction (`^1`–`^8`).
  - Renders 1440x2560 @ 60fps vertical Shorts with a scaled-back `8:7` (`1440x1260`) wide gameplay viewport over a darkened blurred ambient backdrop (~57.5% horizontal FOV), frag-gated `1.28x` smooth impact pulse zoom (unzoomed on non-frag moments), non-overlapping top/bottom HUD & 2-row capped ASS chat subtitles, dynamic `atempo`/SFX alignment, audio loudness normalization (`-15 LUFS`), and respawn/death/chime tail trimming (with mid-round `Tab`-peek guard) via NVIDIA NVENC (`h264_nvenc`).
  - Queries live Steam A2S server metadata (`map`, `mode`, `server_name`) dynamically from `repconfig.cfg` or running process.
  - Persistent queue (`--process-queue`, `--queue-status`, `--schedule-at`, `--queue-only`, `--output-short`, `--review`) catches YouTube `uploadLimitExceeded` / `quotaExceeded`, supports scheduled review-mode Shorts (including multi-clip compilations via `source_video_paths` that immediately stage used source clips out of `exported/` into `exported/queued/` while queued, archive them to `uploaded/` and move published Shorts to `shorts/` once uploaded, and restore staged clips back to `exported/` if a review Short is manually removed before upload), and drains FIFO automatically every 5 minutes without exhausting API quota.
- **`montage_builder.py`**:
  - Consolidates all un-montaged clips from `uploaded/` into a smooth NVENC `xfade`/`acrossfade` montage, trimming post-death tail footage and rotating pure-instrumental background tracks underneath gameplay SFX.

## Quick Setup

```bash
pip install opencv-python rapidocr-onnxruntime google-api-python-client google-auth-oauthlib
install -Dm755 shorts_uploader.py montage_builder.py upload-to-youtube.sh ~/.local/bin/
mkdir -p ~/.config/youtube-upload && cp config.example.json ~/.config/youtube-upload/config.json
# Place your Google Desktop OAuth client_secrets.json in ~/.config/youtube-upload/
install -Dm644 systemd/youtube-upload-queue.* ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now youtube-upload-queue.timer
```

## License

GPL-3.0-or-later — [labs.yuup.com](https://yuup.com/labs)
