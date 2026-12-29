"""Build 14-day 9-page Turkish manga/comic swipeable packs (CC-BY 4.0 Pepper&Carrot).

Outputs per day (1..14) uploaded to GitHub Release 'comic-queue':
  - dayXX_page1.jpg .. dayXX_page9.jpg  (1080x1920 framed vertical swipe pages for TikTok Photo Mode)
  - comic_dayXX_yt.mp4                  (1080x1920 60fps swipe-animated YouTube Short with warm ambient BGM)

Attribution: David Revoy (Pepper&Carrot, CC-BY 4.0).
"""

from __future__ import annotations

import math
import os
import re
import subprocess
import tempfile
import time
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import requests
from deep_translator import GoogleTranslator
from PIL import Image, ImageDraw, ImageFont

BASE_URL = "https://www.peppercarrot.com/0_sources"
TOTAL_DAYS = 14
PAGES_PER_DAY = 9
TOTAL_NEEDED = TOTAL_DAYS * PAGES_PER_DAY  # 126 pages

PREFERRED_TR_EPISODES = [
    "ep01_Potion-of-Flight",
    "ep02_Rainbow-potions",
    "ep03_The-secret-ingredients",
    "ep04_Stroke-of-genius",
    "ep06_The-Potion-Contest",
    "ep07_The-Wish",
    "ep32_The-Battlefield",
    "ep33_Spell-of-War",
]

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "roblox-shorts-cloud-comic-builder/1.0"})


def fetch_text(url: str, timeout: int = 25) -> str:
    last_err: Exception | None = None
    for attempt in range(4):
        try:
            headers = {"Connection": "close"} if attempt > 0 else {}
            r = SESSION.get(url, timeout=timeout, headers=headers)
            r.raise_for_status()
            return r.text
        except Exception as exc:
            last_err = exc
            time.sleep(1.5 * (attempt + 1))
    raise last_err  # type: ignore[misc]


def download_file(url: str, dest: Path, timeout: int = 60) -> Path:
    last_err: Exception | None = None
    for attempt in range(4):
        try:
            headers = {"Connection": "close"} if attempt > 0 else {}
            with SESSION.get(url, stream=True, timeout=timeout, headers=headers) as r:
                r.raise_for_status()
                with open(dest, "wb") as fh:
                    for chunk in r.iter_content(chunk_size=256 * 1024):
                        if chunk:
                            fh.write(chunk)
            return dest
        except Exception as exc:
            last_err = exc
            time.sleep(1.5 * (attempt + 1))
    raise last_err  # type: ignore[misc]


def list_all_episodes() -> list[str]:
    html = fetch_text(f"{BASE_URL}/")
    found = set(re.findall(r"ep\d+_[^/\"'<>]+", html))
    numbered: list[tuple[int, str]] = []
    for ep in found:
        m = re.match(r"^ep(\d+)_", ep)
        if not m:
            continue
        num = int(m.group(1))
        if num <= 0:
            continue
        numbered.append((num, ep))
    numbered.sort(key=lambda x: (x[0], x[1]))
    return [ep for _, ep in numbered]


def discover_episode_pages(ep: str) -> list[dict]:
    """Return ordered story/cover page descriptors for an episode (excluding credits-only last page)."""
    # 1) Try native Turkish hi-res first, then low-res
    for tier in ("hi-res", "low-res"):
        try:
            html = fetch_text(f"{BASE_URL}/{ep}/{tier}/", timeout=15)
        except Exception:
            continue
        tr_imgs = sorted(
            set(re.findall(r"tr_Pepper-and-Carrot_by-David-Revoy_E\d+P\d+\.jpg", html))
        )
        if tr_imgs:
            if len(tr_imgs) >= 4:
                tr_imgs = tr_imgs[:-1]  # drop credits-only final page
            return [
                {
                    "mode": "native_tr",
                    "ep": ep,
                    "img_url": f"{BASE_URL}/{ep}/{tier}/{name}",
                    "name": name,
                }
                for name in tr_imgs
            ]

    # 2) Fallback: hi-res textless gfx + English SVG speech bubbles translated to Turkish
    try:
        gfx_html = fetch_text(f"{BASE_URL}/{ep}/hi-res/gfx-only/", timeout=15)
        svg_html = fetch_text(f"{BASE_URL}/{ep}/lang/en/", timeout=15)
    except Exception:
        return []

    gfx_imgs = sorted(
        set(re.findall(r"gfx_Pepper-and-Carrot_by-David-Revoy_E\d+P\d+\.(?:jpg|png)", gfx_html))
    )
    svgs = sorted(set(re.findall(r"E\d+P\d+\.svg", svg_html)))
    if not gfx_imgs:
        return []

    svg_by_key = {re.search(r"E\d+P\d+", s).group(0): s for s in svgs if re.search(r"E\d+P\d+", s)}
    if len(gfx_imgs) >= 4:
        gfx_imgs = gfx_imgs[:-1]  # drop credits-only final page

    pages: list[dict] = []
    for g in gfx_imgs:
        m = re.search(r"E\d+P\d+", g)
        key = m.group(0) if m else ""
        svg_name = svg_by_key.get(key)
        pages.append(
            {
                "mode": "svg_translate" if svg_name else "gfx_only",
                "ep": ep,
                "gfx_url": f"{BASE_URL}/{ep}/hi-res/gfx-only/{g}",
                "svg_url": f"{BASE_URL}/{ep}/lang/en/{svg_name}" if svg_name else "",
                "name": g,
            }
        )
    return pages


def translate_en_to_tr(text: str, cache: dict[str, str]) -> str:
    clean = " ".join(text.split())
    if not clean or len(clean) <= 1 or not any(ch.isalpha() for ch in clean):
        return text
    if clean in cache:
        return cache[clean]
    for attempt in range(3):
        try:
            out = GoogleTranslator(source="en", target="tr").translate(clean)
            if out:
                cache[clean] = out
                return out
        except Exception:
            time.sleep(0.6 * (attempt + 1))
    cache[clean] = clean
    return clean


def render_svg_translated_page(desc: dict, work_dir: Path, idx: int, cache: dict[str, str]) -> Path:
    gfx_ext = Path(desc["name"]).suffix or ".jpg"
    gfx_path = work_dir / f"gfx_{idx:03d}{gfx_ext}"
    download_file(desc["gfx_url"], gfx_path)

    if desc["mode"] != "svg_translate" or not desc.get("svg_url"):
        return gfx_path

    svg_raw = fetch_text(desc["svg_url"], timeout=20)
    try:
        root = ET.fromstring(svg_raw)
    except ET.ParseError:
        return gfx_path

    # Point embedded artwork <image> to local gfx file and translate speech bubbles
    for el in root.iter():
        tag = el.tag.split("}")[-1].lower()
        if tag == "image":
            for attr in list(el.attrib.keys()):
                if attr.endswith("href"):
                    el.attrib[attr] = gfx_path.name
        if tag in ("flowpara", "tspan", "text"):
            if el.text and el.text.strip():
                el.text = translate_en_to_tr(el.text, cache)
            if el.tail and el.tail.strip():
                el.tail = translate_en_to_tr(el.tail, cache)
        style = el.attrib.get("style", "")
        if "font-family:" in style:
            el.attrib["style"] = re.sub(
                r"font-family:[^;]+",
                "font-family:DejaVu Sans",
                style,
            )

    svg_path = work_dir / f"page_{idx:03d}.svg"
    svg_path.write_text(ET.tostring(root, encoding="unicode"), encoding="utf-8")
    out_png = work_dir / f"page_{idx:03d}.png"
    res = subprocess.run(
        ["rsvg-convert", "-w", "1400", "-o", str(out_png), str(svg_path)],
        cwd=str(work_dir),
        capture_output=True,
        text=True,
    )
    if res.returncode == 0 and out_png.exists() and out_png.stat().st_size > 10_000:
        return out_png
    return gfx_path


def load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        str(Path.home() / ".local/share/fonts/Montserrat-Black.ttf"),
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    for p in candidates:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def frame_comic_page(raw_img_path: Path, out_jpg: Path, day_num: int, page_num: int) -> None:
    canvas = Image.new("RGB", (1080, 1920), (11, 13, 20))
    draw = ImageDraw.Draw(canvas)

    # Top header accent bar
    draw.rectangle([0, 0, 1080, 118], fill=(17, 20, 31))
    draw.rectangle([0, 116, 1080, 121], fill=(250, 204, 21))
    title_font = load_font(38, bold=True)
    sub_font = load_font(28, bold=False)

    header = f"GECE ÇİZGİ ROMANI  •  BÖLÜM {day_num}  •  SAYFA {page_num}/9"
    bbox = draw.textbbox((0, 0), header, font=title_font)
    tw = bbox[2] - bbox[0]
    draw.text(((1080 - tw) // 2, 38), header, font=title_font, fill=(255, 255, 255))

    # Center comic page scaled cleanly inside 1044x1644 safe box (no cropped bubbles)
    with Image.open(raw_img_path) as im:
        im_rgb = im.convert("RGB")
        max_w, max_h = 1044, 1644
        scale = min(max_w / im_rgb.width, max_h / im_rgb.height)
        new_w = max(1, int(round(im_rgb.width * scale)))
        new_h = max(1, int(round(im_rgb.height * scale)))
        resized = im_rgb.resize((new_w, new_h), Image.Resampling.LANCZOS)
        x0 = (1080 - new_w) // 2
        y0 = 132 + (1644 - new_h) // 2
        # Subtle golden border around page
        draw.rectangle([x0 - 3, y0 - 3, x0 + new_w + 2, y0 + new_h + 2], outline=(250, 204, 21), width=3)
        canvas.paste(resized, (x0, y0))

    # Bottom bar with swipe CTA & CC-BY 4.0 attribution
    draw.rectangle([0, 1796, 1080, 1920], fill=(17, 20, 31))
    footer_cta = (
        "Sola kaydır  >>>   (Pepper&Carrot • David Revoy, CC-BY 4.0)"
        if page_num < PAGES_PER_DAY
        else "Devamı yarın gece 00:00'da! Takip et!  (David Revoy, CC-BY 4.0)"
    )
    fb = draw.textbbox((0, 0), footer_cta, font=sub_font)
    fw = fb[2] - fb[0]
    draw.text(
        ((1080 - fw) // 2, 1842),
        footer_cta,
        font=sub_font,
        fill=(250, 204, 21) if page_num == PAGES_PER_DAY else (226, 232, 240),
    )

    canvas.save(out_jpg, format="JPEG", quality=92, optimize=True)


def synthesize_ambient_bgm(duration_sec: float, out_wav: Path, sr: int = 44100) -> None:
    """Generate cozy warm lo-fi fantasy pad audio (zero external dependencies)."""
    n = int(math.ceil(duration_sec * sr))
    t = np.linspace(0.0, duration_sec, n, endpoint=False)
    chords = [
        (220.00, 261.63, 329.63, 392.00),  # Am7
        (174.61, 220.00, 261.63, 329.63),  # Fmaj7
        (196.00, 246.94, 293.66, 392.00),  # G6
        (164.81, 196.00, 246.94, 329.63),  # Em7
    ]
    seg_dur = 4.0
    left = np.zeros(n, dtype=np.float64)
    right = np.zeros(n, dtype=np.float64)

    for idx, start_s in enumerate(np.arange(0.0, duration_sec, seg_dur)):
        i0 = int(start_s * sr)
        i1 = min(n, int((start_s + seg_dur) * sr))
        if i1 <= i0:
            continue
        lt = t[i0:i1] - start_s
        env = np.minimum(1.0, lt / 0.5) * np.minimum(1.0, np.maximum(0.0, (seg_dur - lt) / 0.6))
        freqs = chords[idx % len(chords)]
        pad_l = sum(np.sin(2.0 * math.pi * f * lt) for f in freqs) / len(freqs)
        pad_r = sum(np.sin(2.0 * math.pi * (f * 1.003) * lt + 0.4) for f in freqs) / len(freqs)
        shimmer = 0.20 * np.sin(2.0 * math.pi * (freqs[-1] * 2.0) * lt) * np.exp(-lt * 1.1)
        left[i0:i1] += (0.28 * pad_l + shimmer) * env
        right[i0:i1] += (0.28 * pad_r + shimmer * 0.85) * env

    # Gentle fade in / out
    fade = min(int(1.2 * sr), n // 4)
    if fade > 0:
        ramp = np.linspace(0.0, 1.0, fade)
        left[:fade] *= ramp
        right[:fade] *= ramp
        left[-fade:] *= ramp[::-1]
        right[-fade:] *= ramp[::-1]

    stereo = np.stack([left, right], axis=1)
    peak = float(np.max(np.abs(stereo))) or 1.0
    pcm = np.clip(stereo / peak * 0.35, -1.0, 1.0)
    int16 = (pcm * 32767.0).astype(np.int16)
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(int16.tobytes())


def render_youtube_short(page_jpgs: list[Path], out_mp4: Path, work_dir: Path) -> None:
    """Stitch 9 vertical pages into a smooth 1080x1920 60fps swipe-animated YouTube Short (~46s)."""
    page_dur = 5.5
    trans_dur = 0.45
    total_dur = len(page_jpgs) * page_dur - (len(page_jpgs) - 1) * trans_dur

    bgm_wav = work_dir / "bgm.wav"
    synthesize_ambient_bgm(total_dur + 0.5, bgm_wav)

    cmd = ["ffmpeg", "-y"]
    for p in page_jpgs:
        cmd.extend(["-loop", "1", "-t", f"{page_dur:.2f}", "-i", str(p)])
    cmd.extend(["-i", str(bgm_wav)])

    fc_parts: list[str] = []
    for i in range(len(page_jpgs)):
        fc_parts.append(f"[{i}:v]fps=30,format=yuv420p,setsar=1[v{i}]")

    prev = "v0"
    for i in range(1, len(page_jpgs)):
        offset = i * (page_dur - trans_dur)
        nxt = f"xf{i}"
        fc_parts.append(
            f"[{prev}][v{i}]xfade=transition=slideleft:duration={trans_dur:.2f}:offset={offset:.2f}[{nxt}]"
        )
        prev = nxt
    fc_parts.append(f"[{prev}]fps=60,format=yuv420p[vout]")

    audio_idx = len(page_jpgs)
    cmd.extend(
        [
            "-filter_complex",
            ";".join(fc_parts),
            "-map",
            "[vout]",
            "-map",
            f"{audio_idx}:a:0",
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
            "21",
            "-maxrate",
            "4500k",
            "-bufsize",
            "9000k",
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
            "192k",
            "-t",
            f"{total_dur:.2f}",
            "-movflags",
            "+faststart",
            str(out_mp4),
        ]
    )
    subprocess.run(cmd, check=True)


def main() -> None:
    start_day = max(1, int(os.environ.get("START_DAY", "1").strip() or "1"))
    end_day = min(TOTAL_DAYS, int(os.environ.get("END_DAY", str(TOTAL_DAYS)).strip() or str(TOTAL_DAYS)))

    print(f"Discovering Pepper&Carrot (CC-BY 4.0) episodes for Days {start_day}..{end_day}...", flush=True)
    episodes = list_all_episodes()
    all_pages: list[dict] = []
    for ep in episodes:
        ep_pages = discover_episode_pages(ep)
        if ep_pages:
            all_pages.extend(ep_pages)
            print(f"  + {ep}: {len(ep_pages)} pages ({ep_pages[0]['mode']}) -> total {len(all_pages)}", flush=True)
        if len(all_pages) >= TOTAL_NEEDED:
            break

    if len(all_pages) < TOTAL_NEEDED:
        raise RuntimeError(f"Only discovered {len(all_pages)} comic pages; need {TOTAL_NEEDED}.")

    dist_dir = Path("dist_comic")
    dist_dir.mkdir(parents=True, exist_ok=True)
    tr_cache: dict[str, str] = {}

    for day in range(start_day, end_day + 1):
        day_slice = all_pages[(day - 1) * PAGES_PER_DAY : day * PAGES_PER_DAY]
        print(f"=== Building Comic Day {day:02d} (9 pages) ===", flush=True)
        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp)
            framed_jpgs: list[Path] = []
            for p_idx, desc in enumerate(day_slice, start=1):
                if desc["mode"] == "native_tr":
                    raw_path = work_dir / f"raw_{p_idx:02d}.jpg"
                    download_file(desc["img_url"], raw_path)
                else:
                    raw_path = render_svg_translated_page(desc, work_dir, p_idx, tr_cache)

                out_jpg = dist_dir / f"day{day:02d}_page{p_idx}.jpg"
                frame_comic_page(raw_path, out_jpg, day, p_idx)
                framed_jpgs.append(out_jpg)
                print(f"  Framed day{day:02d}_page{p_idx}.jpg ({out_jpg.stat().st_size // 1024} KB)", flush=True)

            out_mp4 = dist_dir / f"comic_day{day:02d}_yt.mp4"
            render_youtube_short(framed_jpgs, out_mp4, work_dir)
            print(f"  Rendered {out_mp4.name} ({out_mp4.stat().st_size / (1024*1024):.2f} MB)", flush=True)

            upload_files = [str(p) for p in framed_jpgs] + [str(out_mp4)]
            subprocess.run(
                ["gh", "release", "upload", "comic-queue", *upload_files, "--clobber"],
                check=True,
            )
            print(f"=== Uploaded Day {day:02d} (9 JPGs + 1 MP4) to comic-queue ===", flush=True)
            for f in upload_files:
                if os.path.exists(f):
                    os.remove(f)


if __name__ == "__main__":
    main()
