"""24/7 Cloud Roblox Shorts Generator (Part 1 / Part 2 / Part 3).

Runs in GitHub Actions at 18:00, 20:00, and 22:00 Europe/Istanbul:
- Part 1 (18:00): finds a fresh high-view "In This Town" Roblox story, downloads
  HLS video + audio, asks Gemini to split it into 3 cinematic Turkish parts
  (~1.5 min each at 1.25x) with viral titles/descriptions/CTAs/hashtags and
  saves the plan in state/posted_history.json.
- Part 1/2/3: synthesizes Turkish neural voiceover (edge-tts tr-TR-AhmetNeural),
  atmospheric winter/horror BGM + SFX (numpy), word-highlighted ASS captions
  over an opaque dark mask hiding burned-in English captions, and renders:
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
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

import edge_tts
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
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


def ffprobe_duration(path: Path) -> float:
    out = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        text=True,
    ).strip()
    return float(out)


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"used_video_ids": [], "current_story": None, "history": []}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def determine_part() -> int:
    override = os.environ.get("PART_OVERRIDE", "auto").strip().lower()
    if override in {"1", "2", "3"}:
        return int(override)
    now_tr = dt.datetime.now(ZoneInfo("Europe/Istanbul"))
    if now_tr.hour < 19:
        return 1
    if now_tr.hour < 21:
        return 2
    return 3


def search_new_story(used_ids: set[str]) -> dict:
    """Search YouTube for a high-view unused 'In This Town' Roblox story."""
    raw = subprocess.check_output(
        [
            sys.executable,
            "-m",
            "yt_dlp",
            "--flat-playlist",
            "--dump-single-json",
            "--no-warnings",
            'ytsearch25:"In This Town" roblox story',
        ],
        text=True,
    )
    data = json.loads(raw)
    candidates = []
    for entry in data.get("entries", []) or []:
        vid = entry.get("id")
        dur = entry.get("duration") or 0
        views = entry.get("view_count") or 0
        if not vid or vid in used_ids:
            continue
        # Target 4.5 to 12 minute videos (easy to split into 3 x ~1.5 min @ 1.25x)
        if 270 <= dur <= 720:
            candidates.append(
                {
                    "id": vid,
                    "title": entry.get("title") or vid,
                    "channel": entry.get("channel") or entry.get("uploader") or "Unknown",
                    "duration": float(dur),
                    "views": int(views),
                }
            )
    if not candidates:
        raise RuntimeError("No unused 4.5–12 minute 'In This Town' Roblox stories found.")
    candidates.sort(key=lambda x: x["views"], reverse=True)
    return candidates[0]


def download_source(video_id: str, out_dir: Path) -> tuple[Path, Path]:
    """Download video (<=1080p) and audio preferring HLS to avoid YouTube 403."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    vid_path = out_dir / f"{video_id}_src.mp4"
    aud_path = out_dir / f"{video_id}_src.m4a"
    run_cmd(
        [
            sys.executable,
            "-m",
            "yt_dlp",
            "-f",
            "bv*[height<=1080][protocol^=m3u8]/bv*[height<=1080]/best[height<=1080]",
            "-o",
            str(vid_path),
            "--merge-output-format",
            "mp4",
            "--no-playlist",
            url,
        ]
    )
    run_cmd(
        [
            sys.executable,
            "-m",
            "yt_dlp",
            "-f",
            "ba[protocol^=m3u8]/ba/bestaudio",
            "-o",
            str(aud_path),
            "--extract-audio",
            "--audio-format",
            "m4a",
            "--no-playlist",
            url,
        ]
    )
    return vid_path, aud_path


def extract_part_audio(aud_path: Path, out_mp3: Path, max_sec: float = 420.0) -> None:
    run_cmd(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(aud_path),
            "-t",
            f"{max_sec:.2f}",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "48k",
            str(out_mp3),
        ]
    )


def plan_three_parts_free(story: dict) -> dict:
    """Zero-API-key fallback using youtube-transcript-api + deep-translator."""
    from deep_translator import GoogleTranslator
    from youtube_transcript_api import YouTubeTranscriptApi

    transcript = None
    try:
        tlist = YouTubeTranscriptApi().list(story["id"])
        for lang_group in (["en", "en-US", "en-GB"],):
            try:
                transcript = tlist.find_transcript(lang_group).fetch()
                break
            except Exception:
                continue
        if transcript is None:
            transcript = next(iter(tlist)).fetch()
    except Exception:
        transcript = YouTubeTranscriptApi.get_transcript(story["id"], languages=["en", "en-US"])

    entries = []
    for item in transcript:
        if isinstance(item, dict):
            s_t, s_d, txt = float(item["start"]), float(item.get("duration", 2.0)), str(item["text"])
        else:
            s_t, s_d, txt = float(item.start), float(getattr(item, "duration", 2.0)), str(item.text)
        clean = re.sub(r"\s+", " ", txt).strip()
        if clean:
            entries.append((s_t, s_d, clean))

    if not entries:
        raise RuntimeError(f"No transcript entries found for {story['id']}")

    translator = GoogleTranslator(source="en", target="tr")
    max_raw = min(story["duration"], max(280.0, entries[-1][0] + entries[-1][1]))
    chunk_span = min(115.0, max_raw / 3.0)
    short_title = translator.translate(story["title"][:90]) if story.get("title") else "Korkunç Roblox Hikayesi"

    sfx_cycle = ["boom", "", "whoosh", "", "bell", "", "slam", ""]
    cta_yt = {
        1: "Part 2 saat 20:00'de yayında, kaçırmamak için abone ol!",
        2: "Part 1'i izlemediysen profile bak! Final saat 22:00'de yayında!",
        3: "Final seni de şok etti mi? Sen olsan ne yapardın? Yorumlara yaz!",
    }
    cta_tt = {
        1: "Part 2 saat 20:00'de! Kaçırmamak için takip et!",
        2: "Devamı finalde (22:00)! Part 1 profilde!",
        3: "Sen olsan ne yapardın? Yorumlara yaz!",
    }
    badges = {
        1: "PART 1 | SONUNA KADAR İZLE!",
        2: "PART 2 | OLAYLAR KARIŞIYOR!",
        3: "PART 3 - FİNAL | ŞOK SON!",
    }
    part_labels = {1: "Part 1", 2: "Part 2", 3: "Part 3 - FİNAL"}

    parts = []
    for p in (1, 2, 3):
        p_start = round((p - 1) * chunk_span, 2)
        p_end = round(min(max_raw, p * chunk_span), 2)
        bucket = [e for e in entries if p_start <= e[0] < p_end]
        if not bucket:
            continue

        # Merge short caption lines into ~12-16 natural narration segments
        segs_raw = []
        buf_t, buf_words = bucket[0][0], []
        for s_t, _, txt in bucket:
            if not buf_words:
                buf_t = s_t
            buf_words.append(txt)
            joined = " ".join(buf_words)
            if len(joined) >= 120 or joined.endswith((".", "!", "?")):
                segs_raw.append((buf_t, joined))
                buf_words = []
        if buf_words:
            segs_raw.append((buf_t, " ".join(buf_words)))

        segments = []
        for i, (st, en_txt) in enumerate(segs_raw):
            try:
                tr_txt = translator.translate(en_txt)
            except Exception:
                tr_txt = en_txt
            segments.append(
                {
                    "raw_t": round(st, 2),
                    "sfx": sfx_cycle[i % len(sfx_cycle)] if i in (0, len(segs_raw) // 2, len(segs_raw) - 1) else "",
                    "text": tr_txt,
                }
            )

        pl = part_labels[p]
        parts.append(
            {
                "part": p,
                "raw_start": p_start,
                "raw_end": p_end,
                "badge_text": badges[p],
                "yt_title": f"{short_title[:65]} ({pl}) #roblox #hikaye #shorts",
                "yt_description": (
                    f"{short_title} — {pl}!\n"
                    f"{cta_yt[p]}\n\n"
                    f"Orijinal hikâye: {story['channel']}\n"
                    f"#roblox #inthistown #hikaye #türkçedublaj #shorts #keşfet"
                ),
                "yt_tags": ["roblox", "in this town", "roblox hikaye", "türkçe dublaj", "shorts", f"part {p}"],
                "tiktok_caption": (
                    f"{short_title[:80]} ({pl}) 😱🔥 {cta_tt[p]} "
                    f"Kaynak: {story['channel']} #roblox #hikaye #inthistown #part{p} #keşfet #türkçedublaj"
                ),
                "segments": segments,
            }
        )

    if len(parts) < 3:
        raise RuntimeError(f"Could only build {len(parts)} parts from free transcript.")
    return {"story_title_tr": short_title, "parts": parts}


def plan_three_parts_with_gemini(story: dict, aud_path: Path, work_dir: Path) -> dict:
    """Use Gemini 2.5 Flash to transcribe, translate, and split into 3 viral Turkish parts."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("Missing GEMINI_API_KEY environment variable.")

    from google import genai
    from google.genai import types

    sample_mp3 = work_dir / "story_audio_16k.mp3"
    max_raw = min(story["duration"], 420.0)
    extract_part_audio(aud_path, sample_mp3, max_sec=max_raw)

    client = genai.Client(api_key=api_key)
    uploaded = client.files.upload(file=str(sample_mp3))

    prompt = f"""
Listen to this English Roblox "In This Town" story video ("{story['title']}" by {story['channel']}, raw duration {story['duration']:.1f}s).

Choose a dramatic continuous story arc spanning about 320–360 raw seconds (or all available time up to {max_raw:.1f}s if shorter) and split it into 3 consecutive parts:
- Part 1 (18:00): Strong hook + rising tension, ending on a cliffhanger.
- Part 2 (20:00): Escalation + major twist/danger, ending on a bigger cliffhanger.
- Part 3 (22:00): Climax + shock ending + discussion question.

Each part at 1.25x speed should be ~75–100 seconds (so each raw slice should be ~95–125 seconds).
Return STRICT JSON ONLY (no markdown fences) matching this exact schema:
{{
  "story_title_tr": "Short catchy Turkish title of the whole story",
  "parts": [
    {{
      "part": 1,
      "raw_start": 0.0,
      "raw_end": 112.0,
      "badge_text": "PART 1 | KISA MERAK KANCASI",
      "yt_title": "Punchy Turkish curiosity title (Part 1) #roblox #hikaye #shorts",
      "yt_description": "2-3 sentence engaging Turkish description with cliffhanger CTA ('Part 2 saat 20:00\\'de yayında, kaçırmamak için abone ol!'), credit line 'Orijinal hikâye: {story['channel']}', and hashtags #roblox #inthistown #hikaye #türkçedublaj #shorts #keşfet",
      "yt_tags": ["roblox", "in this town", "roblox hikaye", "türkçe dublaj", "shorts", "korku hikayesi"],
      "tiktok_caption": "Punchy Turkish caption with emojis, PART 1 label, cliffhanger CTA, credit 'Kaynak: {story['channel']}', and hashtags #roblox #hikaye #inthistown #part1 #keşfet #türkçedublaj",
      "segments": [
        {{
          "raw_t": 0.0,
          "sfx": "boom",
          "text": "Natural, dramatic spoken Turkish line (1–2 short sentences)."
        }}
      ]
    }}
  ]
}}

Rules for "sfx": only use one of "", "boom", "bell", "whoosh", "slam".
Rules for Turkish text: fluent, spooky, TikTok storytelling style. NO English words left untranslated. Every segment's raw_t must be strictly inside [raw_start, raw_end] and ordered chronologically. Aim for 14–18 crisp segments per part so the narration flows continuously with 1.25x pacing.
"""

    resp = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=[uploaded, prompt],
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    raw_text = (resp.text or "").strip()
    raw_text = re.sub(r"^```json\s*|\s*```$", "", raw_text, flags=re.IGNORECASE)
    plan = json.loads(raw_text)

    if len(plan.get("parts", [])) != 3:
        raise RuntimeError(f"Expected 3 parts from Gemini, got {len(plan.get('parts', []))}")
    return plan


async def _tts_to_file(text: str, out_mp3: Path) -> None:
    comm = edge_tts.Communicate(text, VOICE, rate=VOICE_RATE, pitch=VOICE_PITCH)
    await comm.save(str(out_mp3))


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
    import wave

    with wave.open(str(wav_path), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0


def write_wav(path: Path, samples: np.ndarray) -> None:
    import wave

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
    # whoosh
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
    part_plan: dict, target_dur: float, work_dir: Path
) -> tuple[Path, list[dict]]:
    total_n = int(math.ceil(target_dur * SR))
    vo = np.zeros(total_n, dtype=np.float64)
    bgm = np.zeros(total_n, dtype=np.float64)

    raw_start = float(part_plan["raw_start"])
    prev_end = 0.0
    cues: list[dict] = []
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
        if st + 0.5 > target_dur:
            continue
        mix_at(vo, samples, st, 0.98)
        en = min(target_dur, st + seg_dur)
        prev_end = en

        sfx_key = seg.get("sfx", "")
        if sfx_key in sfx_bank:
            mix_at(bgm, sfx_bank[sfx_key], max(0.0, st - 0.04), 0.52)

        cues.append({"start": st, "end": en, "text": text})

    # Creepy minor music-box + subtle winter drone
    motif = [
        659.25, 622.25, 659.25, 493.88, 587.33, 523.25, 440.0, 0,
        523.25, 587.33, 659.25, 0, 493.88, 523.25, 440.0, 0,
    ]
    step = 0.42
    for st_i in range(int(target_dur / step) + 1):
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
    fade = np.minimum(1.0, t_all / 0.3) * np.minimum(1.0, (target_dur - t_all) / 0.5)
    drone = (np.sin(2 * np.pi * 55.0 * t_all) * 0.08 + np.sin(2 * np.pi * 82.41 * t_all) * 0.05) * fade
    bgm += drone

    final_mix = vo + np.tanh(bgm) * 0.38
    mix_path = work_dir / "mixed_audio.wav"
    write_wav(mix_path, final_mix)
    return mix_path, cues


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


def write_ass_subtitles(cues: list[dict], badge_text: str, total_dur: float, ass_path: Path) -> None:
    """Create 1080x1920 ASS subtitles with karaoke yellow highlight + top badge."""
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,Montserrat,46,&H0000E6FF,&H00FFFFFF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,4,2,5,80,80,0,1
Style: Badge,Montserrat,36,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,3,2,5,60,60,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    # Top hook badge (0..7.5s)
    lines.append(
        f"Dialogue: 2,{fmt_ass_time(0.0)},{fmt_ass_time(min(7.5, total_dur))},Badge,,0,0,0,,"
        f"{{\\pos(540,240)}}{ass_escape(badge_text.upper())}\n"
    )
    # Split long cues into <= 2 balanced chunks with word-by-word karaoke timing
    for cue in cues:
        words = cue["text"].split()
        if not words:
            continue
        chunks = [words]
        if len(cue["text"]) > 64 and len(words) >= 6:
            mid = len(words) // 2
            chunks = [words[:mid], words[mid:]]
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
            lines.append(
                f"Dialogue: 1,{fmt_ass_time(cur_t)},{fmt_ass_time(ch_end)},Caption,,0,0,0,,"
                f"{{\\pos(540,1340)}}{' '.join(k_parts)}\n"
            )
            cur_t = ch_end

    ass_path.write_text("".join(lines), encoding="utf-8")


def render_outputs(
    src_video: Path,
    raw_start: float,
    raw_end: float,
    mixed_audio: Path,
    ass_path: Path,
    out_yt: Path,
    out_tt: Path,
) -> None:
    """Render cinematic 1080x1920 YouTube MP4 + lightweight 720x1280 TikTok MP4."""
    ass_escaped = str(ass_path).replace("\\", "/").replace(":", "\\:")
    vf = (
        f"setpts=(PTS-STARTPTS)/{SPEED},"
        f"crop=min(iw\\,ih*9/16):ih,"
        f"scale=1080:1920:flags=lanczos,"
        f"fps=30,"
        f"eq=contrast=1.08:saturation=1.18:brightness=0.01,"
        f"vignette=PI/5,"
        f"drawbox=x=50:y=1200:w=980:h=280:color=0x0b0d14@1.0:t=fill,"
        f"drawbox=x=40:y=182:w=1000:h=116:color=0xb91c1c@0.95:t=fill:enable='between(t,0,7.5)',"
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
            "-shortest",
            "-movflags",
            "+faststart",
            str(out_yt),
        ]
    )
    # Create lightweight 720x1280 copy (<35 MB) for reliable Zapier/Buffer transfer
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
    state = load_state()
    part_num = determine_part()
    print(f"=== Running Part {part_num} (Europe/Istanbul) ===", flush=True)

    with tempfile.TemporaryDirectory() as tmp:
        work_dir = Path(tmp)
        story = state.get("current_story")

        # Start a brand-new unique story on Part 1 (or if no active story exists)
        if part_num == 1 or not story or not story.get("parts"):
            used = set(state.get("used_video_ids", []))
            picked = search_new_story(used)
            print(f"Picked new story: {picked['id']} - {picked['title']} ({picked['views']} views)", flush=True)
            src_vid, src_aud = download_source(picked["id"], work_dir)
            if os.environ.get("GEMINI_API_KEY", "").strip():
                plan = plan_three_parts_with_gemini(picked, src_aud, work_dir)
            else:
                print("GEMINI_API_KEY not set; using free transcript+translator fallback.", flush=True)
                plan = plan_three_parts_free(picked)
            story = {
                "date": dt.datetime.now(ZoneInfo("Europe/Istanbul")).strftime("%Y-%m-%d"),
                "video_id": picked["id"],
                "source_title": picked["title"],
                "source_channel": picked["channel"],
                "story_title_tr": plan.get("story_title_tr", picked["title"]),
                "parts": plan["parts"],
                "posted_parts": [],
            }
            state.setdefault("used_video_ids", [])
            if picked["id"] not in state["used_video_ids"]:
                state["used_video_ids"].append(picked["id"])
            state["current_story"] = story
            save_state(state)
        else:
            src_vid, _ = download_source(story["video_id"], work_dir)

        part_plan = next((p for p in story["parts"] if int(p["part"]) == part_num), story["parts"][0])
        raw_start = float(part_plan["raw_start"])
        raw_end = float(part_plan["raw_end"])
        target_dur = max(10.0, (raw_end - raw_start) / SPEED)

        mix_wav, cues = build_audio_and_cues(part_plan, target_dur, work_dir)
        ass_path = work_dir / "captions.ass"
        write_ass_subtitles(cues, part_plan.get("badge_text", f"PART {part_num}"), target_dur, ass_path)

        out_yt = BUILD_DIR / "out_youtube.mp4"
        out_tt = BUILD_DIR / "out_tiktok.mp4"
        render_outputs(src_vid, raw_start, raw_end, mix_wav, ass_path, out_yt, out_tt)

        meta = {
            "date": story["date"],
            "part": part_num,
            "video_id": story["video_id"],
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


if __name__ == "__main__":
    main()
