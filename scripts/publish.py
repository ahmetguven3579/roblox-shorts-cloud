"""Publish rendered YouTube + TikTok Shorts from GitHub Actions."""

from __future__ import annotations

import json
import os
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / "state" / "posted_history.json"
BUILD_DIR = ROOT / "build"
META_FILE = BUILD_DIR / "metadata.json"


def upload_youtube_api(meta: dict, video_path: Path) -> str:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    creds = Credentials(
        token=None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
        scopes=["https://www.googleapis.com/auth/youtube.upload"],
    )
    creds.refresh(Request())
    yt = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": meta["yt_title"][:100],
            "description": meta["yt_description"],
            "tags": meta.get("yt_tags", []),
            "categoryId": "22",
            "defaultLanguage": "tr",
            "defaultAudioLanguage": "tr",
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video_path), chunksize=8 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    vid_id = resp["id"]
    return f"https://www.youtube.com/watch?v={vid_id}"


def post_zapier_webhook(url: str, payload: dict) -> dict:
    r = requests.post(url, json=payload, timeout=120)
    r.raise_for_status()
    try:
        return r.json()
    except ValueError:
        return {"status": r.status_code, "text": r.text[:200]}


def main() -> None:
    meta = json.loads(META_FILE.read_text(encoding="utf-8"))
    state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    results: dict = {}

    unified_webhook = os.environ.get("ZAPIER_PUBLISH_WEBHOOK_URL", "").strip()
    yt_client_id = os.environ.get("YT_CLIENT_ID", "").strip()
    yt_client_secret = os.environ.get("YT_CLIENT_SECRET", "").strip()
    yt_refresh = os.environ.get("YT_REFRESH_TOKEN", "").strip()
    yt_webhook = os.environ.get("ZAPIER_YOUTUBE_WEBHOOK_URL", "").strip()
    tt_webhook = os.environ.get("ZAPIER_TIKTOK_WEBHOOK_URL", "").strip()

    if unified_webhook:
        # Single Zapier Catch Hook workflow publishes to both YouTube + TikTok (Buffer)
        payload = {
            "video_url_youtube": os.environ.get("YOUTUBE_VIDEO_URL", ""),
            "video_url_tiktok": os.environ.get("TIKTOK_VIDEO_URL", ""),
            "yt_title": meta["yt_title"],
            "yt_description": meta["yt_description"],
            "yt_tags": meta.get("yt_tags", []),
            "tiktok_caption": meta["tiktok_caption"],
            "part": int(meta["part"]),
        }
        resp = post_zapier_webhook(unified_webhook, payload)
        results["zapier_unified"] = resp
        print("Published to YouTube + TikTok via unified Zapier webhook:", resp, flush=True)
    else:
        # Separate YouTube / TikTok publishers
        if yt_client_id and yt_client_secret and yt_refresh:
            yt_url = upload_youtube_api(meta, BUILD_DIR / "out_youtube.mp4")
            results["youtube"] = yt_url
            print("YouTube uploaded via API:", yt_url, flush=True)
        elif yt_webhook:
            resp = post_zapier_webhook(
                yt_webhook,
                {
                    "video_url": os.environ["YOUTUBE_VIDEO_URL"],
                    "title": meta["yt_title"],
                    "description": meta["yt_description"],
                    "tags": ",".join(meta.get("yt_tags", [])),
                },
            )
            results["youtube"] = resp
            print("YouTube triggered via Zapier webhook:", resp, flush=True)
        else:
            print("WARNING: No YouTube credentials configured; skipping YouTube.", flush=True)

        if tt_webhook:
            resp = post_zapier_webhook(
                tt_webhook,
                {
                    "video_url": os.environ["TIKTOK_VIDEO_URL"],
                    "text": meta["tiktok_caption"],
                    "part": meta["part"],
                },
            )
            results["tiktok"] = resp
            print("TikTok triggered via Zapier->Buffer webhook:", resp, flush=True)
        else:
            print("WARNING: No ZAPIER_TIKTOK_WEBHOOK_URL configured; skipping TikTok.", flush=True)

    # Record progress in posted_history.json & advance queue once all parts are posted
    story = state.get("current_story")
    if not story or story.get("story_id") != meta["story_id"]:
        story = {
            "story_id": meta["story_id"],
            "video_id": meta["video_id"],
            "posted_parts": [],
        }
        state["current_story"] = story
    posted = {int(x) for x in story.get("posted_parts", [])}
    posted.add(int(meta["part"]))
    story["posted_parts"] = sorted(posted)
    if len(story["posted_parts"]) >= 3:
        used_stories = set(state.get("used_story_ids", []))
        used_stories.add(meta["story_id"])
        state["used_story_ids"] = sorted(used_stories)
        state["current_story"] = None
    state.setdefault("history", []).append(
        {
            "date": meta["date"],
            "story_id": meta["story_id"],
            "part": meta["part"],
            "video_id": meta["video_id"],
            "title": meta["yt_title"],
            "results": results,
        }
    )
    STATE_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
