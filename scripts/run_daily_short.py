"""24/7 Cloud Roblox Shorts Generator (Queue-Backed, Zero YouTube Bot Blocks).

Runs in GitHub Actions at 18:00, 20:00, and 22:00 Europe/Istanbul:
- Reads the active 3-part story from queue/stories.json (staged legitimately from PC
  into GitHub Release 'source-queue', so GitHub Actions NEVER scrapes YouTube).
- Downloads the pre-staged MP4 directly from GitHub Releases.
- Synthesizes natural Turkish neural voiceover (edge-tts tr-TR-AhmetNeural),
  atmospheric winter/horror BGM + SFX (numpy), opaque dark caption mask covering
  burned-in English words, yellow-highlighted Montserrat ASS karaoke captions,
  cinematic color grade + vignette, and renders:
    * build/out_youtube.mp4 (1080x1920, 60fps, High@L4.2, BT.709, 48kHz stereo -14 LUFS)
    * build/out_tiktok.mp4  (1080x1920, 60fps, High@L4.2, BT.709, 6 Mbps HD for TikTok/Buffer)
    * build/metadata.json
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import math
import os
import re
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

VOICE_PROFILES: dict[str, tuple[str, int, int, int]] = {
    # role: (neural_voice, base_rate_pct, base_pitch_hz, base_vol_pct)
    "male": ("tr-TR-AhmetNeural", 23, 0, 0),
    "female_narrator": ("tr-TR-EmelNeural", 21, 3, 0),
    "girl": ("tr-TR-EmelNeural", 21, 7, 3),
    "woman": ("tr-TR-EmelNeural", 16, -2, 2),
    "elder_female": ("tr-TR-EmelNeural", 11, -7, 2),
    "elder_male": ("tr-TR-AhmetNeural", 12, -9, 3),
    "villain": ("tr-TR-AhmetNeural", 15, -12, 8),
    "boy_side": ("tr-TR-AhmetNeural", 26, 6, 4),
}

MOOD_DELTAS: dict[str, tuple[int, int, int]] = {
    "hook": (5, 3, 6),
    "shock": (6, 5, 8),
    "shout": (7, 6, 10),
    "suspense": (-6, -4, -2),
    "whisper": (-8, -5, -3),
    "emotional": (-7, -2, 0),
    "tender": (-6, -1, 0),
    "happy": (2, 4, 3),
    "question": (-2, 4, 3),
    "nar_a": (0, 0, 0),
    "nar_b": (3, 2, 2),
}


def infer_mood(sentence: str, is_first: bool, sent_idx: int) -> str:
    low = sentence.lower()
    if is_first:
        return "hook"
    if (
        "?!" in sentence
        or any(w.isupper() and len(w) >= 3 for w in sentence.split())
        or any(
            k in low
            for k in (
                "patladı",
                "çığlık",
                "fırladı",
                "kükredi",
                "dehşet",
                "bağırdı",
                "tuzla buz",
                "çıldırdı",
                "koptu",
                "alarm",
                "ezeceğim",
                "atın şunu",
            )
        )
    ):
        return "shock"
    if "..." in sentence or any(
        k in low
        for k in (
            "fısıldadı",
            "fısıltı",
            "gizlice",
            "karanlık",
            "nefesim kesildi",
            "donup kaldı",
            "gölge",
            "sır",
            "yasak",
            "korkunç",
            "bomboş",
            "sessiz",
        )
    ):
        return "suspense"
    if any(
        k in low
        for k in (
            "ağla",
            "gözyaş",
            "sarıldı",
            "sevgi",
            "özür",
            "huzur",
            "gülümsedi",
            "fedakâr",
            "kalbim",
            "kıpkırmızı",
            "kahkaha",
            "mutlu",
            "torunum",
            "sevildiğini",
        )
    ):
        return "emotional"
    if "?" in sentence:
        return "question"
    return "nar_a" if sent_idx % 2 == 0 else "nar_b"


def resolve_prosody(role: str, mood: str) -> tuple[str, str, str, str]:
    voice, r0, p0, v0 = VOICE_PROFILES.get(role, VOICE_PROFILES["male"])
    dr, dp, dv = MOOD_DELTAS.get(mood, (0, 0, 0))
    r = max(-15, min(40, r0 + dr))
    p = max(-20, min(18, p0 + dp))
    v = max(-15, min(20, v0 + dv))
    return voice, f"{r:+d}%", f"{p:+d}Hz", f"{v:+d}%"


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
        "2 8 29 12 *": 1,
        "43 14 * * *": 1,
        "43 16 * * *": 2,
        "43 18 * * *": 3,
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


async def _tts_to_file(
    text: str,
    out_mp3: Path,
    voice: str = "tr-TR-AhmetNeural",
    rate: str = "+23%",
    pitch: str = "+0Hz",
    volume: str = "+0%",
) -> None:
    last_err: Exception | None = None
    for attempt in range(1, 5):
        try:
            comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, volume=volume)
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
    story: dict, part_plan: dict, base_target_dur: float, work_dir: Path
) -> tuple[Path, list[dict], float]:
    raw_start = float(part_plan["raw_start"])
    narrator_role = story.get("narrator_voice", "male")
    sfx_bank = {k: make_sfx(k) for k in ("boom", "bell", "whoosh", "slam")}

    # Expand each segment into multi-voice, emotionally styled sub-utterances
    seg_jobs: list[tuple[dict, list[tuple[Path, Path, str, str, str, str, str]]]] = []
    flat_tasks: list[tuple[Path, str, str, str, str, str]] = []
    for seg_idx, seg in enumerate(part_plan["segments"], start=1):
        lines = seg.get("lines")
        utts: list[tuple[str, str, str]] = []
        if lines:
            for u_idx, item in enumerate(lines):
                u_text = item.get("text", "").strip()
                if not u_text:
                    continue
                role = item.get("role") or narrator_role
                mood = item.get("mood") or infer_mood(u_text, seg_idx == 1 and u_idx == 0, u_idx)
                utts.append((role, mood, u_text))
        else:
            full_text = seg.get("text", "").strip()
            if full_text:
                sents = [s.strip() for s in re.split(r"(?<=[.!?…])\s+", full_text) if s.strip()]
                for u_idx, s_text in enumerate(sents):
                    mood = infer_mood(s_text, seg_idx == 1 and u_idx == 0, u_idx)
                    utts.append((narrator_role, mood, s_text))
        if not utts:
            continue
        cur_entries: list[tuple[Path, Path, str, str, str, str, str]] = []
        for u_idx, (role, mood, u_text) in enumerate(utts, start=1):
            mp3 = work_dir / f"seg_{seg_idx:02d}_{u_idx:02d}.mp3"
            wav = work_dir / f"seg_{seg_idx:02d}_{u_idx:02d}.wav"
            voice, rate, pitch, vol = resolve_prosody(role, mood)
            cur_entries.append((mp3, wav, u_text, voice, rate, pitch, vol))
            flat_tasks.append((mp3, u_text, voice, rate, pitch, vol))
        seg_jobs.append((seg, cur_entries))

    async def _synth_all() -> None:
        sem = asyncio.Semaphore(3)

        async def _one(mp3: Path, u_text: str, voice: str, rate: str, pitch: str, vol: str) -> None:
            async with sem:
                await _tts_to_file(u_text, mp3, voice=voice, rate=rate, pitch=pitch, volume=vol)

        await asyncio.gather(*[_one(*t) for t in flat_tasks])

    asyncio.run(_synth_all())

    prev_end = 0.0
    placed: list[tuple[np.ndarray, float, float, str, str]] = []
    sfx_events: list[tuple[str, float]] = []

    for seg, entries in seg_jobs:
        ideal_t = max(0.0, (float(seg.get("raw_t", raw_start)) - raw_start) / SPEED)
        seg_st = max(ideal_t, prev_end + 0.08)
        sfx_key = seg.get("sfx", "")
        if sfx_key in sfx_bank:
            sfx_events.append((sfx_key, max(0.0, seg_st - 0.04)))

        cur_t = seg_st
        for idx_u, (mp3, wav, u_text, _v, _r, _p, _vol) in enumerate(entries):
            samples = mp3_to_mono_pcm(mp3, wav)
            u_dur = samples.shape[0] / SR
            u_st = cur_t if idx_u == 0 else cur_t + 0.07
            u_en = u_st + u_dur
            placed.append((samples, u_st, u_en, "", u_text))
            cur_t = u_en
        prev_end = cur_t

    actual_dur = max(base_target_dur, prev_end + 0.45)
    total_n = int(math.ceil(actual_dur * SR))
    vo = np.zeros(total_n, dtype=np.float64)
    bgm = np.zeros(total_n, dtype=np.float64)
    cues: list[dict] = []

    for sfx_key, at_t in sfx_events:
        mix_at(bgm, sfx_bank[sfx_key], at_t, 0.52)

    for samples, st, en, _sfx, text in placed:
        mix_at(vo, samples, st, 0.98)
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
    """Render max-quality Full HD 1080x1920 60fps masters for YouTube Shorts & TikTok."""
    ass_escaped = str(ass_path).replace("\\", "/").replace(":", "\\:")
    box_y = max(900, min(1640, caption_y - 135))
    clip_raw_dur = max(1.0, raw_end - raw_start)
    eff_speed = max(0.85, min(SPEED, clip_raw_dur / max(1.0, actual_dur)))
    vf = (
        f"setpts=(PTS-STARTPTS)/{eff_speed:.4f},"
        f"crop=min(iw\\,ih*9/16):ih,"
        f"hqdn3d=1.2:1.2:2:2,"
        f"scale=1080:1920:flags=lanczos+accurate_rnd+full_chroma_int,"
        f"unsharp=5:5:0.75:3:3:0.0,"
        f"fps=60,"
        f"eq=contrast=1.08:saturation=1.18:brightness=0.01,"
        f"vignette=PI/5,"
        f"tpad=stop_mode=clone:stop_duration=5,"
        f"drawbox=x=70:y={box_y}:w=940:h=260:color=0x0b0d14@1.0:t=fill,"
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
            "-profile:v",
            "high",
            "-level",
            "4.2",
            "-preset",
            "fast",
            "-crf",
            "20",
            "-maxrate",
            "4800k",
            "-bufsize",
            "9600k",
            "-pix_fmt",
            "yuv420p",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-colorspace",
            "bt709",
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-b:a",
            "256k",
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
            "-c:v",
            "libx264",
            "-profile:v",
            "high",
            "-level",
            "4.2",
            "-preset",
            "fast",
            "-crf",
            "21",
            "-maxrate",
            "4200k",
            "-bufsize",
            "8400k",
            "-pix_fmt",
            "yuv420p",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-colorspace",
            "bt709",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            str(out_tt),
        ]
    )


def main() -> None:
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    (BUILD_DIR / "skip.txt").unlink(missing_ok=True)
    queue = load_json(QUEUE_FILE, {"stories": []})
    state = load_json(STATE_FILE, {"used_video_ids": [], "used_story_ids": [], "current_story": None, "history": []})
    part_num = determine_part()
    dry_run = os.environ.get("DRY_RUN", "false").strip().lower() == "true"

    part_override = os.environ.get("PART_OVERRIDE", "auto").strip().lower()
    sched = os.environ.get("GITHUB_EVENT_SCHEDULE", "").strip()
    today_tr = dt.datetime.now(ZoneInfo("Europe/Istanbul")).strftime("%Y-%m-%d")
    today_posted = [
        h for h in state.get("history", [])
        if h.get("date") == today_tr and h.get("story_id")
    ]
    if not dry_run and part_override not in {"1", "2", "3"}:
        if len(today_posted) >= 3:
            (BUILD_DIR / "skip.txt").write_text("already-posted-3-today\n", encoding="utf-8")
            print(f"Skipping scheduled run: already posted {len(today_posted)} parts on {today_tr}.", flush=True)
            return
        if sched in {"2 8 29 12 *", "43 14 * * *", "0 15 * * *"} and len(today_posted) >= 1:
            (BUILD_DIR / "skip.txt").write_text("part-1-already-posted-today\n", encoding="utf-8")
            print(f"Skipping Part-1 scheduled slot: Part 1 already posted earlier on {today_tr}.", flush=True)
            return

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

        mix_wav, cues, actual_dur = build_audio_and_cues(story, part_plan, target_dur, work_dir)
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
