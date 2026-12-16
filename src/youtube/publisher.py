import json
import os
import time
from pathlib import Path
from typing import Any, Dict, Optional

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from src.state.event_store import EventStore

TOKEN_URI = "https://oauth2.googleapis.com/token"
POLL_INTERVALS_SEC = [15, 30, 60, 120, 300, 300]


class QuotaExhaustedError(RuntimeError):
    """Raised when YouTube Data API returns HTTP 403 quotaExceeded."""


class OAuthTokenInvalidError(RuntimeError):
    """Raised when OAuth refresh token is expired or revoked."""


def build_youtube_credentials() -> Credentials:
    client_id = os.getenv("YT_CLIENT_ID", "").strip()
    client_secret = os.getenv("YT_CLIENT_SECRET", "").strip()
    refresh_token = os.getenv("YT_REFRESH_TOKEN", "").strip()

    if not (client_id and client_secret and refresh_token):
        raise OAuthTokenInvalidError(
            "Missing YT_CLIENT_ID, YT_CLIENT_SECRET, or YT_REFRESH_TOKEN in environment."
        )

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=TOKEN_URI,
        client_id=client_id,
        client_secret=client_secret,
    )
    try:
        creds.refresh(Request())
    except RefreshError as exc:
        raise OAuthTokenInvalidError(
            f"OAuth refresh failed (verify consent screen is 'In Production'): {exc}"
        ) from exc
    return creds


def get_youtube_client():
    creds = build_youtube_credentials()
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def _is_quota_exceeded(err: HttpError) -> bool:
    if err.resp.status != 403:
        return False
    try:
        body = json.loads(err.content.decode("utf-8"))
        reasons = [
            item.get("reason", "")
            for item in body.get("error", {}).get("errors", [])
        ]
        return "quotaExceeded" in reasons or "dailyLimitExceeded" in reasons
    except Exception:
        return "quotaExceeded" in str(err)


def upload_and_verify_short(
    store: EventStore,
    job_id: str,
    video_path: Path,
    metadata: Dict[str, Any],
    privacy_status: str = "public",
) -> str:
    """
    Executes an idempotent resumable upload to YouTube Shorts:
    1. Checks pre-upload idempotency & 3-bucket Pacific quota caps.
    2. Runs chunked videos.insert and flushes VIDEO_ID_ASSIGNED inside finally:.
    3. Polls videos.list(part='status') with exponential backoff (max 6 checks).
    """
    allowed, reason = store.can_upload_video(job_id)
    if not allowed:
        raise RuntimeError(f"Upload blocked for {job_id}: {reason}")

    if not video_path.exists() or video_path.stat().st_size == 0:
        raise FileNotFoundError(f"Validated video missing or empty: {video_path}")

    youtube = get_youtube_client()

    body = {
        "snippet": {
            "title": metadata["title"][:100],
            "description": metadata["description"][:5000],
            "tags": metadata.get("tags", [])[:15],
            "categoryId": str(metadata.get("category_id", "28")),
        },
        "status": {
            "privacyStatus": privacy_status,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": bool(metadata.get("contains_synthetic_media", True)),
        },
    }

    media = MediaFileUpload(
        str(video_path),
        mimetype="video/mp4",
        chunksize=4 * 1024 * 1024,
        resumable=True,
    )

    video_id: Optional[str] = None
    try:
        store.append_and_push_event(
            "STATE_CHANGED",
            job_id=job_id,
            payload={"status": "UPLOADING"},
        )
        store.append_and_push_event(
            "QUOTA_CONSUMED",
            job_id=job_id,
            payload={"videos_insert": 1},
        )

        request = youtube.videos().insert(
            part="snippet,status",
            body=body,
            media_body=media,
        )

        response = None
        while response is None:
            _, response = request.next_chunk()

        video_id = response.get("id")
        if not video_id:
            raise RuntimeError("YouTube videos.insert succeeded but returned no video ID.")

    except HttpError as err:
        if _is_quota_exceeded(err):
            store.append_and_push_event("QUOTA_EXHAUSTED", job_id=job_id)
            raise QuotaExhaustedError("YouTube API 403 quotaExceeded — halting all slots today.") from err
        raise

    finally:
        if video_id:
            store.append_and_push_event(
                "VIDEO_ID_ASSIGNED",
                job_id=job_id,
                payload={"video_id": video_id},
                unique_guard_key=f'"video_id":"{video_id}"',
            )

    # Exponential backoff verification polling (max 6 checks = 6 shared units)
    for attempt, wait_sec in enumerate(POLL_INTERVALS_SEC, start=1):
        time.sleep(wait_sec)
        try:
            store.append_and_push_event(
                "QUOTA_CONSUMED",
                job_id=job_id,
                payload={"shared_units": 1},
            )
            status_resp = (
                youtube.videos()
                .list(part="status", id=video_id)
                .execute()
            )
        except HttpError as err:
            if _is_quota_exceeded(err):
                store.append_and_push_event("QUOTA_EXHAUSTED", job_id=job_id)
                raise QuotaExhaustedError("YouTube API 403 quotaExceeded during polling.") from err
            continue

        items = status_resp.get("items", [])
        if not items:
            continue

        upload_status = items[0].get("status", {}).get("uploadStatus")
        if upload_status == "processed":
            store.append_and_push_event(
                "STATE_CHANGED",
                job_id=job_id,
                payload={"status": "PUBLISHED"},
            )
            return video_id

        if upload_status in ("failed", "rejected"):
            failure_reason = items[0].get("status", {}).get("failureReason", upload_status)
            raise RuntimeError(f"YouTube processing rejected video {video_id}: {failure_reason}")

    raise TimeoutError(
        f"Video {video_id} uploaded but still processing after {len(POLL_INTERVALS_SEC)} polls."
    )