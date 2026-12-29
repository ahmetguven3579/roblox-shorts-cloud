"""Publish the daily 00:00 (Midnight TR) 9-page Turkish Comic/Manga Short directly to YouTube Data API v3.

Runs on GitHub Actions (~25s total) with ZERO Zapier tasks and ZERO middleman limits.
"""

from __future__ import annotations

import datetime as dt
import os
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

START_DATE = dt.date(2026, 12, 30)  # First midnight (00:00 TR tonight)
TOTAL_DAYS = 14


def resolve_day() -> tuple[int, str]:
    raw_day = os.environ.get("DAY_NUM", "").strip()
    raw_date = os.environ.get("DATE_KEY", "").strip()

    if raw_day:
        day_num = int(raw_day)
        date_key = (START_DATE + dt.timedelta(days=day_num - 1)).isoformat()
        return day_num, date_key

    if raw_date:
        target_date = dt.date.fromisoformat(raw_date)
    else:
        # +3h shift ensures both 23:45 TR (Dec 29) and 00:15 TR (Dec 30) resolve cleanly to 2026-12-30 (Day 1)
        target_date = (dt.datetime.now(ZoneInfo("Europe/Istanbul")) + dt.timedelta(hours=3)).date()

    day_num = (target_date - START_DATE).days + 1
    return day_num, target_date.isoformat()


def download_comic_mp4(repo: str, day_num: int, dest: Path) -> None:
    asset = f"comic_day{day_num:02d}_yt.mp4"
    url = f"https://github.com/{repo}/releases/download/comic-queue/{asset}"
    print(f"Downloading comic Short master: {url}", flush=True)
    with requests.get(url, stream=True, timeout=180) as r:
        r.raise_for_status()
        with open(dest, "wb") as fh:
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    fh.write(chunk)
    print(f"Downloaded {asset} ({dest.stat().st_size / (1024*1024):.2f} MB)", flush=True)


def upload_to_youtube(day_num: int, video_path: Path) -> str:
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

    yt = build("youtube", "v3", credentials=creds)
    title = f"Gece Çizgi Romanı — Bölüm {day_num} (9 Sayfa Türkçe!) 📖✨ #çizgiroman #manga #shorts"
    description = (
        f"Her gece saat 00:00'da 9 sayfalık yeni Türkçe çizgi roman bölümü! 📖✨\n"
        f"Bölüm {day_num} seni de sardı mı? Yarın gece 00:00'daki devamını kaçırmamak için abone ol!\n\n"
        f"Çizer & Orijinal Seri: David Revoy — Pepper&Carrot (CC-BY 4.0, peppercarrot.com)\n"
        f"#çizgiroman #manga #webcomic #türkçe #shorts #keşfet #pepperandcarrot"
    )
    body = {
        "snippet": {
            "title": title[:100],
            "description": description,
            "tags": [
                "çizgi roman",
                "manga",
                "türkçe manga",
                "webcomic",
                "pepper and carrot",
                "shorts",
                f"bölüm {day_num}",
            ],
            "categoryId": "24",
            "defaultLanguage": "tr",
            "defaultAudioLanguage": "tr",
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(str(video_path), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status is not None:
            print(f"Upload progress: {int(status.progress() * 100)}%", flush=True)

    vid_id = resp["id"]
    print(f"YouTube Comic Short SUCCESS: https://www.youtube.com/shorts/{vid_id}", flush=True)
    return vid_id


def main() -> None:
    repo = os.environ.get("GITHUB_REPOSITORY", "ahmetguven3579/roblox-shorts-cloud").strip()
    day_num, date_key = resolve_day()
    if day_num < 1 or day_num > TOTAL_DAYS:
        print(f"Skipping: resolved day={day_num} ({date_key}) outside 1..{TOTAL_DAYS}.", flush=True)
        return

    print(f"=== Publishing Comic Day {day_num:02d} ({date_key}) to YouTube ===", flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        mp4 = Path(tmp) / f"comic_day{day_num:02d}_yt.mp4"
        download_comic_mp4(repo, day_num, mp4)
        upload_to_youtube(day_num, mp4)


if __name__ == "__main__":
    main()
