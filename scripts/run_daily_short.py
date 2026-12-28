"""24/7 Cloud Roblox Shorts Generator (Queue-Backed, Zero YouTube Bot Blocks).

Runs in GitHub Actions at 18:00, 20:00, and 22:00 Europe/Istanbul:
- Reads the active 3-part story from queue/stories.json (staged legitimately from PC
  into GitHub Release 'source-queue', so GitHub Actions NEVER scrapes YouTube).
- Downloads the pre-staged MP4 directly from GitHub Releases.
- Synthesizes natural Turkish neural voiceover (edge-tts tr-TR-AhmetNeural),
  atmospheric winter/horror BGM + SFX (numpy), opaque dark caption mask covering
  burned-in English words, yellow-highlighted Montserrat ASS karaoke captions,
  cinematic color grade + vignette, and renders:
    * build/out_youtube.mp4 (1080x1920, 30fps, -14 LUFS)
    * build/out_tiktok.mp4  (720x1280,  30fps, <35 MB for Zapier/Buffer)
    * build/metadata.json
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import math
import os
import subprocess
import tempfile
import wave
from pathlib import Path
from zoneinfo import ZoneInfo

import edge_tts
import numpy as np
import requests

ROOT = Path(__file__).resolve().parent.parent
QUEUE_FILE = ROOT / "queue" / "stories.json"
STATE_FILE = ROOT / "state" / "posted_history.json"
BUILD_DIR = ROOT / "build"
SR = 44100
SPEED = 1.25
VOICE = "tr-TR-AhmetNeural"
VOICE_RATE = "+28%"
VOICE_PITCH = "-2Hz"


def run_cmd(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    print(">", " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=check, capture_output=False)


def load_json(path: Path, default: dict) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def determine_part() -> int:
    override = os.environ.get("PART_OVERRIDE", "auto").strip().lower()
    if override in {"1", "2", "3"}:
        return int(override)
    sched = os.environ.get("GITHUB_EVENT_SCHEDULE", "").strip()
    sched_map = {
        "0 15 * * *": 1,
        "0 17 * * *": 2,
        "0 19 * * *": 3,
    }
    if sched in sched_map:
        return sched_map[sched]
    now_tr = dt.datetime.now(ZoneInfo("Europe/Istanbul"))
    if now_tr.hour < 19:
        return 1
    if now_tr.hour < 21:
        return 2
    return 3


def pick_story_and_part(queue: dict, state: dict, part_num: int) -> tuple[dict, dict]:
    stories = queue.get("stories", [])
    if not stories:
        raise RuntimeError("queue/stories.json has no staged stories.")

    story_override = os.environ.get("STORY_ID_OVERRIDE", "").strip()
    part_override = os.environ.get("PART_OVERRIDE", "auto").strip().lower()
    if story_override:
        active = next((s for s in stories if s["story_id"] == story_override), None)
        if active is None:
            raise RuntimeError(f"STORY_ID_OVERRIDE '{story_override}' not found in queue.")
        part_plan = next(
            (p for p in active["parts"] if int(p["part"]) == part_num),
            active["parts"][0],
        )
        return active, part_plan

    used_ids = set(state.get("used_story_ids", []))
    # Prefer current_story if it still has unposted parts
    cur = state.get("current_story")
    active = None
    if cur:
        active = next((s for s in stories if s["story_id"] == cur.get("story_id")), None)
        if active and len(set(cur.get("posted_parts", []))) >= len(active.get("parts", [])):
            active = None

    if active is None:
        active = next((s for s in stories if s["story_id"] not in used_ids), None)
    if active is None:
        raise RuntimeError(
            "All staged stories in queue/stories.json have been published. "
            "Stage a fresh story pack from PC into source/."
        )

    # Guarantee sequential Part 1 -> 2 -> 3 order on auto runs even if GitHub cron delays >60m
    if part_override not in {"1", "2", "3"}:
        if cur and cur.get("story_id") == active["story_id"]:
            posted = {int(x) for x in cur.get("posted_parts", [])}
            all_parts = sorted(int(p["part"]) for p in active["parts"])
            unposted = [p for p in all_parts if p not in posted]
            if unposted and (part_num in posted or unposted[0] < part_num):
                part_num = unposted[0]
        else:
            part_num = 1

    part_plan = next(
        (p for p in active["parts"] if int(p["part"]) == part_num),
        active["parts"][0],
    )
    return active, part_plan


def download_release_asset(asset_name: str, dest: Path) -> None:
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if not repo:
        raise RuntimeError("Missing GITHUB_REPOSITORY env var.")
    url = f"https://github.com/{repo}/releases/download/source-queue/{asset_name}"
    print(f"Downloading pre-staged source asset: {url}", flush=True)
    with requests.get(url, stream=True, timeout=180) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    f.write(chunk)
    print(f"Downloaded {dest.stat().st_size / (1024*1024):.2f} MB", flush=True)


async def _tts_to_file(text: str, out_mp3: Path) -> None:
    last_err: Exception | None = None
    for attempt in range(1, 5):
        try:
            comm = edge_tts.Communicate(text, VOICE, rate=VOICE_RATE, pitch=VOICE_PITCH)
            await comm.save(str(out_mp3))
            if out_mp3.exists() and out_mp3.stat().st_size > 200:
                return
            raise RuntimeError("Empty TTS output file.")
        except Exception as exc:
            last_err = exc
            if attempt < 4:
                await asyncio.sleep(1.5 * (2 ** (attempt - 1)))
    raise RuntimeError(f"TTS failed after 4 attempts: {last_err}")


def mp3_to_mono_pcm(mp3_path: Path, wav_path: Path) -> np.ndarray:
    run_cmd(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(mp3_path),
            "-ac",
            "1",
            "-ar",
            str(SR),
            "-sample_fmt",
            "s16",
            str(wav_path),
        ]
    )
    with wave.open(str(wav_path), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0


def write_wav(path: Path, samples: np.ndarray) -> None:
    clipped = np.tanh(samples)
    pcm = np.round(clipped * 31500.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())


def make_sfx(kind: str) -> np.ndarray:
    rng = np.random.default_rng(11 if kind == "boom" else 77)
    if kind == "boom":
        n = int(SR * 1.2)
        t = np.arange(n) / SR
        freq = 34.0 + 110.0 * np.exp(-t * 14.0)
        ph = 2 * np.pi * np.cumsum(freq) / SR
        env = np.minimum(1.0, t / 0.004) * np.exp(-t * 2.6)
        snap = rng.uniform(-1, 1, n) * np.exp(-t * 48.0) * 0.35
        return (np.sin(ph) * 1.2 + np.sin(ph * 2) * 0.25 + snap) * env
    if kind == "bell":
        n = int(SR * 1.5)
        t = np.arange(n) / SR
        out = np.zeros(n)
        for t0 in (0.0, 0.28):
            dt_ = np.maximum(0.0, t - t0)
            mask = t >= t0
            env = np.where(mask, np.minimum(1.0, dt_ / 0.002) * np.exp(-dt_ * 4.2), 0.0)
            wave_ = sum(
                np.sin(2 * np.pi * f * dt_) / (i + 1.2)
                for i, f in enumerate((1760.0, 2637.0, 3520.0, 5274.0))
            )
            out += wave_ * env * 0.32
        return out
    if kind == "slam":
        n = int(SR * 0.9)
        t = np.arange(n) / SR
        freq = 42.0 + 180.0 * np.exp(-t * 22.0)
        ph = 2 * np.pi * np.cumsum(freq) / SR
        nse = rng.uniform(-1, 1, n) * np.exp(-t * 16.0) * 0.7
        return (np.sin(ph) * 1.25 + nse) * np.exp(-t * 4.2)
    n = int(SR * 0.48)
    t = np.arange(n) / SR
    env = np.sin(np.pi * t / 0.48)
    nse = rng.uniform(-1, 1, n)
    out = np.zeros(n)
    lp = 0.0
    for i in range(n):
        lp += (0.04 + 0.32 * env[i]) * (nse[i] - lp)
        out[i] = lp * env[i] * 1.05
    return out


def mix_at(dst: np.ndarray, src: np.ndarray, at_sec: float, gain: float) -> None:
    off = int(max(0.0, at_sec) * SR)
    end = min(dst.shape[0], off + src.shape[0])
    if end > off:
        dst[off:end] += src[: end - off] * gain


def build_audio_and_cues(
    part_plan: dict, base_target_dur: float, work_dir: Path
) -> tuple[Path, list[dict], float]:
    raw_start = float(part_plan["raw_start"])
    prev_end = 0.0
    placed: list[tuple[np.ndarray, float, float, str, str]] = []
    sfx_bank = {k: make_sfx(k) for k in ("boom", "bell", "whoosh", "slam")}

    for idx, seg in enumerate(part_plan["segments"], start=1):
        text = seg["text"].strip()
        if not text:
            continue
        mp3 = work_dir / f"seg_{idx:02d}.mp3"
        wav = work_dir / f"seg_{idx:02d}.wav"
        asyncio.run(_tts_to_file(text, mp3))
        samples = mp3_to_mono_pcm(mp3, wav)
        seg_dur = samples.shape[0] / SR

        ideal_t = max(0.0, (float(seg.get("raw_t", raw_start)) - raw_start) / SPEED)
        st = max(ideal_t, prev_end + 0.06)
        en = st + seg_dur
        prev_end = en
        placed.append((samples, st, en, seg.get("sfx", ""), text))

    actual_dur = max(base_target_dur, prev_end + 0.45)
    total_n = int(math.ceil(actual_dur * SR))
    vo = np.zeros(total_n, dtype=np.float64)
    bgm = np.zeros(total_n, dtype=np.float64)
    cues: list[dict] = []

    for samples, st, en, sfx_key, text in placed:
        mix_at(vo, samples, st, 0.98)
        if sfx_key in sfx_bank:
            mix_at(bgm, sfx_bank[sfx_key], max(0.0, st - 0.04), 0.52)
        cues.append({"start": st, "end": en, "text": text})

    # Creepy minor music-box + subtle winter drone
    motif = [
        659.25, 622.25, 659.25, 493.88, 587.33, 523.25, 440.0, 0,
        523.25, 587.33, 659.25, 0, 493.88, 523.25, 440.0, 0,
    ]
    step = 0.42
    for st_i in range(int(actual_dur / step) + 1):
        f = motif[st_i % len(motif)]
        if f <= 0:
            continue
        idx0 = int(st_i * step * SR)
        ln = min(int(SR * 0.85), total_n - idx0)
        if ln <= 0:
            continue
        t = np.arange(ln) / SR
        env = np.minimum(1.0, t / 0.004) * np.exp(-t * 4.8)
        mb = (
            np.sin(2 * np.pi * f * t) * 0.55
            + np.sin(2 * np.pi * f * 2 * t) * 0.22
            + np.sin(2 * np.pi * f * 3 * t) * 0.08
        )
        bgm[idx0 : idx0 + ln] += mb * env * 0.12

    t_all = np.arange(total_n) / SR
    fade = np.minimum(1.0, t_all / 0.3) * np.minimum(1.0, (actual_dur - t_all) / 0.5)
    drone = (
        np.sin(2 * np.pi * 55.0 * t_all) * 0.08
        + np.sin(2 * np.pi * 82.41 * t_all) * 0.05
    ) * fade
    bgm += drone

    final_mix = vo + np.tanh(bgm) * 0.38
    mix_path = work_dir / "mixed_audio.wav"
    write_wav(mix_path, final_mix)
    return mix_path, cues, actual_dur


def fmt_ass_time(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - math.floor(sec)) * 100))
    if cs >= 100:
        cs = 99
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def ass_escape(text: str) -> str:
    return text.replace("\\", " ").replace("{", "(").replace("}", ")")


def split_chunks(words: list[str], max_chunk_chars: int = 44) -> list[list[str]]:
    chunks: list[list[str]] = []
    cur: list[str] = []
    cur_len = 0
    for w in words:
        add = len(w) + (1 if cur else 0)
        if cur and (cur_len + add > max_chunk_chars or len(cur) >= 7):
            chunks.append(cur)
            cur = [w]
            cur_len = len(w)
        else:
            cur.append(w)
            cur_len += add
    if cur:
        chunks.append(cur)
    return chunks


def wrap_karaoke_lines(words: list[str], k_tokens: list[str], max_line_chars: int = 24) -> str:
    lines: list[str] = []
    cur_tokens: list[str] = []
    cur_len = 0
    for w, tok in zip(words, k_tokens):
        add = len(w) + (1 if cur_tokens else 0)
        if cur_tokens and cur_len + add > max_line_chars:
            lines.append(" ".join(cur_tokens))
            cur_tokens = [tok]
            cur_len = len(w)
        else:
            cur_tokens.append(tok)
            cur_len += add
    if cur_tokens:
        lines.append(" ".join(cur_tokens))
    return "\\N".join(lines)


def write_ass_subtitles(
    cues: list[dict], badge_text: str, total_dur: float, ass_path: Path, caption_y: int = 1620
) -> None:
    """Create 1080x1920 ASS subtitles with yellow karaoke highlight + top red badge."""
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,Montserrat,46,&H0000E6FF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,4,2,5,80,80,0,1
Style: Badge,Montserrat,32,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,3,2,5,60,60,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    raw_badge = badge_text.upper()
    if "|" in raw_badge:
        b1, b2 = [p.strip() for p in raw_badge.split("|", 1)]
        badge_formatted = f"{ass_escape(b1)}\\N{ass_escape(b2)}"
    else:
        badge_formatted = ass_escape(raw_badge)
    lines.append(
        f"Dialogue: 2,{fmt_ass_time(0.0)},{fmt_ass_time(min(7.5, total_dur))},Badge,,0,0,0,,"
        f"{{\\pos(540,242)}}{badge_formatted}\n"
    )
    for cue in cues:
        words = cue["text"].split()
        if not words:
            continue
        chunks = split_chunks(words, max_chunk_chars=44)
        total_chars = sum(len(" ".join(c)) for c in chunks) or 1
        cur_t = cue["start"]
        span = cue["end"] - cue["start"]
        for ch in chunks:
            ch_txt = " ".join(ch)
            ch_dur = span * (len(ch_txt) / total_chars)
            ch_end = cur_t + ch_dur
            w_chars = sum(len(w) for w in ch) or 1
            k_parts = []
            for w in ch:
                w_cs = max(8, int(round((ch_dur * (len(w) / w_chars)) * 100)))
                k_parts.append(f"{{\\kf{w_cs}}}{ass_escape(w)}")
            wrapped = wrap_karaoke_lines(ch, k_parts, max_line_chars=24)
            lines.append(
                f"Dialogue: 1,{fmt_ass_time(cur_t)},{fmt_ass_time(ch_end)},Caption,,0,0,0,,"
                f"{{\\pos(540,{caption_y})}}{wrapped}\n"
            )
            cur_t = ch_end

    ass_path.write_text("".join(lines), encoding="utf-8")


def render_outputs(
    src_video: Path,
    raw_start: float,
    raw_end: float,
    actual_dur: float,
    mixed_audio: Path,
    ass_path: Path,
    out_yt: Path,
    out_tt: Path,
    caption_y: int = 1620,
) -> None:
    """Render cinematic 1080x1920 YouTube MP4 + lightweight 720x1280 TikTok MP4."""
    ass_escaped = str(ass_path).replace("\\", "/").replace(":", "\\:")
    box_y = max(900, min(1650, caption_y - 105))
    clip_raw_dur = max(1.0, raw_end - raw_start)
    eff_speed = max(0.85, min(SPEED, clip_raw_dur / max(1.0, actual_dur)))
    vf = (
        f"setpts=(PTS-STARTPTS)/{eff_speed:.4f},"
        f"crop=min(iw\\,ih*9/16):ih,"
        f"scale=1080:1920:flags=lanczos,"
        f"fps=30,"
        f"eq=contrast=1.08:saturation=1.18:brightness=0.01,"
        f"vignette=PI/5,"
        f"tpad=stop_mode=clone:stop_duration=5,"
        f"drawbox=x=70:y={box_y}:w=940:h=210:color=0x0b0d14@1.0:t=fill,"
        f"drawbox=x=70:y={box_y}:w=940:h=5:color=0xfacc15@0.95:t=fill,"
        f"drawbox=x=40:y=176:w=1000:h=132:color=0xb91c1c@0.95:t=fill:enable='between(t,0,7.5)',"
        f"ass='{ass_escaped}'"
    )
    run_cmd(
        [
            "ffmpeg",
            "-y",
            "-ss",
            f"{raw_start:.3f}",
            "-to",
            f"{raw_end:.3f}",
            "-i",
            str(src_video),
            "-i",
            str(mixed_audio),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-vf",
            vf,
            "-af",
            "loudnorm=I=-14:TP=-1.5:LRA=11",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-t",
            f"{actual_dur:.3f}",
            "-movflags",
            "+faststart",
            str(out_yt),
        ]
    )
    run_cmd(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(out_yt),
            "-vf",
            "scale=720:1280:flags=lanczos",
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "26",
            "-maxrate",
            "1800k",
            "-bufsize",
            "3600k",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(out_tt),
        ]
    )


def main() -> None:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    queue = load_json(QUEUE_FILE, {"stories": []})
    state = load_json(STATE_FILE, {"used_video_ids": [], "used_story_ids": [], "current_story": None, "history": []})
    part_num = determine_part()
    dry_run = os.environ.get("DRY_RUN", "false").strip().lower() == "true"

    story, part_plan = pick_story_and_part(queue, state, part_num)
    print(
        f"=== Rendering {story['story_id']} Part {part_num} (dry_run={dry_run}) ===",
        flush=True,
    )

    with tempfile.TemporaryDirectory() as tmp:
        work_dir = Path(tmp)
        source_rel = part_plan.get("source_file", "")
        if source_rel:
            src_vid = ROOT / source_rel
            if not src_vid.exists():
                raise RuntimeError(f"Pre-staged source clip missing: {src_vid}")
            clip_start = 0.0
            clip_end = max(10.0, float(part_plan["raw_end"]) - float(part_plan["raw_start"]))
        else:
            src_vid = work_dir / story["asset_name"]
            download_release_asset(story["asset_name"], src_vid)
            clip_start = float(part_plan["raw_start"])
            clip_end = float(part_plan["raw_end"])

        raw_start = float(part_plan["raw_start"])
        raw_end = float(part_plan["raw_end"])
        target_dur = max(10.0, (raw_end - raw_start) / SPEED)
        caption_y = int(story.get("caption_y", 1620))

        mix_wav, cues, actual_dur = build_audio_and_cues(part_plan, target_dur, work_dir)
        ass_path = work_dir / "captions.ass"
        write_ass_subtitles(
            cues, part_plan.get("badge_text", f"PART {part_num}"), actual_dur, ass_path, caption_y
        )

        out_yt = BUILD_DIR / "out_youtube.mp4"
        out_tt = BUILD_DIR / "out_tiktok.mp4"
        render_outputs(src_vid, clip_start, clip_end, actual_dur, mix_wav, ass_path, out_yt, out_tt, caption_y)

        meta = {
            "date": dt.datetime.now(ZoneInfo("Europe/Istanbul")).strftime("%Y-%m-%d"),
            "story_id": story["story_id"],
            "part": int(part_plan["part"]),
            "video_id": story["source_video_id"],
            "source_channel": story["source_channel"],
            "story_title_tr": story["story_title_tr"],
            "yt_title": part_plan["yt_title"],
            "yt_description": part_plan["yt_description"],
            "yt_tags": part_plan.get("yt_tags", ["roblox", "hikaye", "shorts"]),
            "tiktok_caption": part_plan["tiktok_caption"],
            "youtube_file_mb": round(out_yt.stat().st_size / (1024 * 1024), 2),
            "tiktok_file_mb": round(out_tt.stat().st_size / (1024 * 1024), 2),
        }
        (BUILD_DIR / "metadata.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print("Build complete:", json.dumps(meta, ensure_ascii=False), flush=True)

        if not dry_run:
            state.setdefault("used_video_ids", [])
            if story["source_video_id"] not in state["used_video_ids"]:
                state["used_video_ids"].append(story["source_video_id"])
            cur = state.get("current_story")
            if not cur or cur.get("story_id") != story["story_id"]:
                state["current_story"] = {
                    "story_id": story["story_id"],
                    "video_id": story["source_video_id"],
                    "posted_parts": [],
                }
            save_json(STATE_FILE, state)


if __name__ == "__main__":
    main()
