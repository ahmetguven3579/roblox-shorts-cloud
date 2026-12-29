"""Publish a pre-rendered YouTube Short from GitHub Release 'rendered-queue' via YouTube Data API v3.

Runs inside GitHub Actions (~25s total) with zero Zapier/Buffer middleman limits.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

ROOT = Path(__file__).resolve().parent.parent
QUEUE_FILE = ROOT / "queue" / "stories.json"
START_DATE = dt.date(2026, 12, 29)


def resolve_day_and_part(stories_count: int) -> tuple[int, int, str]:
    raw_day = os.environ.get("DAY_NUM", "").strip()
    raw_date = os.environ.get("DATE_KEY", "").strip()
    raw_part = os.environ.get("PART_NUM", "1").strip() or "1"

    if raw_day:
        day_num = int(raw_day)
        date_key = (START_DATE + dt.timedelta(days=day_num - 1)).isoformat()
    else:
        if raw_date:
            target_date = dt.date.fromisoformat(raw_date)
        else:
            target_date = dt.datetime.now(ZoneInfo("Europe/Istanbul")).date()
        day_num = (target_date - START_DATE).days + 1
        date_key = target_date.isoformat()

    if day_num < 1 or day_num > stories_count:
        raise RuntimeError(
            f"Day {day_num} (date={date_key}) is outside queued range 1..{stories_count}."
        )

    part_num = int(raw_part)
    if part_num not in {1, 2, 3}:
        raise RuntimeError(f"Invalid PART_NUM '{raw_part}'; expected 1, 2, or 3.")

    return day_num, part_num, date_key


def download_rendered_mp4(repo: str, day_num: int, part_num: int, dest: Path) -> None:
    asset = f"day{day_num:02d}_p{part_num}_yt.mp4"
    url = f"https://github.com/{repo}/releases/download/rendered-queue/{asset}"
    print(f"Downloading pre-rendered YouTube master: {url}", flush=True)
    with requests.get(url, stream=True, timeout=180) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    f.write(chunk)
    mb = dest.stat().st_size / (1024 * 1024)
    print(f"Downloaded {asset} ({mb:.2f} MB)", flush=True)


def upload_to_youtube(part_plan: dict, video_path: Path) -> str:
    client_id = os.environ.get("YT_CLIENT_ID", "").strip()
    client_secret = os.environ.get("YT_CLIENT_SECRET", "").strip()
    refresh_token = os.environ.get("YT_REFRESH_TOKEN", "").strip()

    missing = [
        name
        for name, val in (
            ("YT_CLIENT_ID", client_id),
            ("YT_CLIENT_SECRET", client_secret),
            ("YT_REFRESH_TOKEN", refresh_token),
        )
        if not val
    ]
    if missing:
        raise RuntimeError(
            f"Missing required YouTube OAuth secrets: {', '.join(missing)}. "
            "Add them in GitHub Repository Settings -> Secrets and variables -> Actions."
        )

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
    body = {
        "snippet": {
            "title": part_plan["yt_title"][:100],
            "description": part_plan["yt_description"],
            "tags": part_plan.get("yt_tags", []),
            "categoryId": "20",
            "defaultLanguage": "tr",
            "defaultAudioLanguage": "tr",
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(
        str(video_path),
        mimetype="video/mp4",
        chunksize=8 * 1024 * 1024,
        resumable=True,
    )
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status is not None:
            print(f"Upload progress: {int(status.progress() * 100)}%", flush=True)

    vid_id = resp["id"]
    print(f"YouTube upload SUCCESS: https://www.youtube.com/watch?v={vid_id}", flush=True)
    print(f"Shorts URL: https://www.youtube.com/shorts/{vid_id}", flush=True)
    return vid_id


def main() -> None:
    repo = os.environ.get("GITHUB_REPOSITORY", "ahmetguven3579/roblox-shorts-cloud").strip()
    queue = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
    stories = queue.get("stories", [])
    if not stories:
        raise RuntimeError("queue/stories.json has no stories.")

    day_num, part_num, date_key = resolve_day_and_part(len(stories))
    story = stories[day_num - 1]
    part_plan = next(
        (p for p in story["parts"] if int(p["part"]) == part_num),
        None,
    )
    if part_plan is None:
        raise RuntimeError(f"Part {part_num} not found for story {story['story_id']}.")

    print(
        f"=== Publishing Day {day_num:02d} ({date_key}) {story['story_id']} Part {part_num} to YouTube ===",
        flush=True,
    )
    with tempfile.TemporaryDirectory() as tmp:
        mp4_path = Path(tmp) / f"day{day_num:02d}_p{part_num}_yt.mp4"
        download_rendered_mp4(repo, day_num, part_num, mp4_path)
        upload_to_youtube(part_plan, mp4_path)


if __name__ == "__main__":
    main()
