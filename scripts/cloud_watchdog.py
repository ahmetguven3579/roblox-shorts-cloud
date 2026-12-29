"""Nightly Zero-Quota Cloud Watchdog for YouTube ('Bilmesen de olur').

- Costs 0 Zapier tasks (runs 100% on GitHub Actions).
- Costs 0 YouTube API quota units on normal checks (reads YouTube's public Atom/RSS feed).
- Zero retry loops: if a due video is genuinely missing, attempts at most 1 upload
  (capped at MAX_REPAIRS_PER_RUN = 2) and aborts immediately on any 403/429/quota error.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

ROOT = Path(__file__).resolve().parent.parent
QUEUE_FILE = ROOT / "queue" / "stories.json"
CHANNEL_ID = "UCADNIHS9oK32fpoZgsBoArA"
RSS_URL = f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL_ID}"

ROBLOX_START_DATE = dt.date(2026, 12, 29)
COMIC_START_DATE = dt.date(2026, 12, 30)
TOTAL_DAYS = 14
MAX_REPAIRS_PER_RUN = 2
TZ_TR = ZoneInfo("Europe/Istanbul")


def norm(text: str) -> str:
    return " ".join(text.lower().split())


def fetch_channel_rss_titles() -> list[tuple[str, str]]:
    """Fetch latest ~15 public videos via YouTube public RSS feed (0 API quota units)."""
    r = requests.get(RSS_URL, timeout=30, headers={"User-Agent": "roblox-shorts-watchdog/1.0"})
    r.raise_for_status()
    root = ET.fromstring(r.text)
    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
    }
    videos: list[tuple[str, str]] = []
    for entry in root.findall("atom:entry", ns):
        vid_el = entry.find("yt:videoId", ns)
        title_el = entry.find("atom:title", ns)
        if vid_el is not None and title_el is not None and title_el.text:
            videos.append((vid_el.text.strip(), title_el.text.strip()))
    return videos


def build_youtube_client():
    client_id = os.environ.get("YT_CLIENT_ID", "").strip()
    client_secret = os.environ.get("YT_CLIENT_SECRET", "").strip()
    refresh_token = os.environ.get("YT_REFRESH_TOKEN", "").strip()
    if not (client_id and client_secret and refresh_token):
        raise RuntimeError("Missing YT_CLIENT_ID / YT_CLIENT_SECRET / YT_REFRESH_TOKEN secrets.")
    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds)


def download_asset(url: str, dest: Path) -> None:
    print(f"  Downloading {url}", flush=True)
    with requests.get(url, stream=True, timeout=180) as r:
        r.raise_for_status()
        with open(dest, "wb") as fh:
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    fh.write(chunk)


def upload_once(yt, video_path: Path, body: dict) -> str:
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    return resp["id"]


def main() -> None:
    repo = os.environ.get("GITHUB_REPOSITORY", "ahmetguven3579/roblox-shorts-cloud").strip()
    dry_run = os.environ.get("DRY_RUN", "false").strip().lower() == "true"
    now_tr = dt.datetime.now(TZ_TR)
    print(f"=== Cloud Watchdog Check at {now_tr.isoformat()} (dry_run={dry_run}) ===", flush=True)

    rss_videos = fetch_channel_rss_titles()
    print(f"Fetched {len(rss_videos)} recent channel videos via RSS (0 YouTube API quota units).", flush=True)
    norm_titles = [(vid, title, norm(title)) for vid, title in rss_videos]

    stories = json.loads(QUEUE_FILE.read_text(encoding="utf-8")).get("stories", [])

    if now_tr.hour < 12:
        roblox_date = now_tr.date() - dt.timedelta(days=1)
        comic_date = now_tr.date()
    else:
        roblox_date = now_tr.date()
        comic_date = now_tr.date()

    expected: list[dict] = []

    # 1) Roblox Shorts (18:00, 20:00, 22:00 TR -> +25m grace)
    r_day = (roblox_date - ROBLOX_START_DATE).days + 1
    if 1 <= r_day <= len(stories):
        story = stories[r_day - 1]
        slot_hours = {1: (18, 25), 2: (20, 25), 3: (22, 25)}
        for part_num in (1, 2, 3):
            part_plan = next((p for p in story["parts"] if int(p["part"]) == part_num), None)
            if not part_plan:
                continue
            hh, mm = slot_hours[part_num]
            if roblox_date == dt.date(2026, 12, 29) and part_num == 1:
                hh, mm = 12, 0  # Day 1 Part 1 already published early today
            due_dt = dt.datetime(roblox_date.year, roblox_date.month, roblox_date.day, hh, mm, tzinfo=TZ_TR)
            needle = norm(part_plan["yt_title"][:36])
            expected.append(
                {
                    "label": f"Roblox Day {r_day:02d} ({roblox_date}) Part {part_num}",
                    "due_dt": due_dt,
                    "needle": needle,
                    "asset_url": f"https://github.com/{repo}/releases/download/rendered-queue/day{r_day:02d}_p{part_num}_yt.mp4",
                    "body": {
                        "snippet": {
                            "title": part_plan["yt_title"][:100],
                            "description": part_plan["yt_description"],
                            "tags": part_plan.get("yt_tags", []),
                            "categoryId": "20",
                            "defaultLanguage": "tr",
                            "defaultAudioLanguage": "tr",
                        },
                        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
                    },
                }
            )

    # 2) Midnight 00:00 Comic Short (+25m grace)
    c_day = (comic_date - COMIC_START_DATE).days + 1
    if 1 <= c_day <= TOTAL_DAYS:
        due_dt = dt.datetime(comic_date.year, comic_date.month, comic_date.day, 0, 25, tzinfo=TZ_TR)
        c_title = f"Gece Çizgi Romanı — Bölüm {c_day} (9 Sayfa Türkçe!) 📖✨ #çizgiroman #manga #shorts"
        c_desc = (
            f"Her gece saat 00:00'da 9 sayfalık yeni Türkçe çizgi roman bölümü! 📖✨\n"
            f"Bölüm {c_day} seni de sardı mı? Yarın gece 00:00'daki devamını kaçırmamak için abone ol!\n\n"
            f"Çizer & Orijinal Seri: David Revoy — Pepper&Carrot (CC-BY 4.0, peppercarrot.com)\n"
            f"#çizgiroman #manga #webcomic #türkçe #shorts #keşfet #pepperandcarrot"
        )
        expected.append(
            {
                "label": f"Comic Day {c_day:02d} ({comic_date}) 00:00",
                "due_dt": due_dt,
                "needle": norm(f"Gece Çizgi Romanı — Bölüm {c_day}"),
                "asset_url": f"https://github.com/{repo}/releases/download/comic-queue/comic_day{c_day:02d}_yt.mp4",
                "body": {
                    "snippet": {
                        "title": c_title[:100],
                        "description": c_desc,
                        "tags": ["çizgi roman", "manga", "türkçe manga", "webcomic", "pepper and carrot", "shorts"],
                        "categoryId": "24",
                        "defaultLanguage": "tr",
                        "defaultAudioLanguage": "tr",
                    },
                    "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
                },
            }
        )

    missing_due: list[dict] = []
    for item in expected:
        if now_tr < item["due_dt"]:
            print(f"  [NOT DUE YET] {item['label']} (due at {item['due_dt'].strftime('%Y-%m-%d %H:%M TR')})", flush=True)
            continue
        match = next((vid for vid, _t, nt in norm_titles if item["needle"] in nt), None)
        if match:
            print(f"  [PRESENT]     {item['label']} -> https://www.youtube.com/shorts/{match}", flush=True)
        else:
            print(f"  [MISSING]     {item['label']}", flush=True)
            missing_due.append(item)

    if not missing_due:
        print("ALL CLEAR — 0 missing due videos, 0 YouTube API quota units spent.", flush=True)
        return

    if dry_run:
        print(f"DRY_RUN=true — would repair {len(missing_due)} missing video(s).", flush=True)
        return

    yt = build_youtube_client()
    repaired = 0
    with tempfile.TemporaryDirectory() as tmp:
        for item in missing_due[:MAX_REPAIRS_PER_RUN]:
            print(f"Repairing {item['label']} (single attempt, no retry loop)...", flush=True)
            mp4 = Path(tmp) / f"repair_{repaired}.mp4"
            download_asset(item["asset_url"], mp4)
            try:
                vid_id = upload_once(yt, mp4, item["body"])
                print(f"  REPAIRED SUCCESS: https://www.youtube.com/shorts/{vid_id}", flush=True)
                repaired += 1
            except HttpError as exc:
                err_str = str(exc)
                print(f"  ABORTING REPAIRS (quota/rate guard): {err_str}", flush=True)
                if any(k in err_str.lower() for k in ("403", "429", "quota", "limit")):
                    break
                raise


if __name__ == "__main__":
    main()
