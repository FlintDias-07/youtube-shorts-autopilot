import hashlib
import io
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

import imagehash
import requests
from PIL import Image

from src.state.event_store import EventStore

BAD_PIXABAY_TAGS = {
    "animation",
    "animated",
    "cartoon",
    "anime",
    "3d",
    "cgi",
    "abstract",
    "loop",
    "render",
    "illustration",
    "vector",
    "motion graphics",
    "background loop",
    "green screen",
    "chroma key",
}


@dataclass
class BrollAsset:
    asset_id: str
    source: str
    download_url: str
    preview_url: str
    local_path: Path
    sha256: str
    dhash: str
    penalty: float
    attribution: str


def _compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _compute_dhash_from_url(url: str) -> str:
    if not url:
        return ""
    try:
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        img = Image.open(io.BytesIO(resp.content)).convert("RGB")
        return str(imagehash.dhash(img))
    except Exception:
        return ""


def _tag_relevance_bonus(tags_str: str, query: str) -> float:
    """Returns a small negative adjustment (better sort priority) when tags match query words."""
    if not tags_str:
        return 0.0
    tags_lower = tags_str.lower()
    words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 2]
    if not words:
        return 0.0
    hits = sum(1 for w in words if w in tags_lower)
    return -0.1 * hits


def _has_bad_tags(tags_str: str) -> bool:
    if not tags_str:
        return False
    tags_lower = tags_str.lower()
    return any(bad in tags_lower for bad in BAD_PIXABAY_TAGS)


def _search_pexels(query: str, per_page: int = 8) -> List[dict]:
    api_key = os.getenv("PEXELS_API_KEY", "").strip()
    if not api_key:
        return []
    try:
        resp = requests.get(
            "https://api.pexels.com/videos/search",
            headers={"Authorization": api_key},
            params={"query": query, "orientation": "portrait", "per_page": per_page},
            timeout=12,
        )
        resp.raise_for_status()
        results = []
        for vid in resp.json().get("videos", []):
            files = sorted(
                [vf for vf in vid.get("video_files", []) if vf.get("file_type") == "video/mp4"],
                key=lambda vf: abs((vf.get("height") or 0) - 1920),
            )
            if not files:
                continue
            results.append(
                {
                    "asset_id": f"pexels:{vid['id']}",
                    "source": "pexels",
                    "download_url": files[0]["link"],
                    "preview_url": vid.get("image", ""),
                    "attribution": f"Video by {vid.get('user', {}).get('name', 'Pexels')} on Pexels",
                    "relevance_bonus": -0.05,
                }
            )
        return results
    except Exception as exc:
        print(f"[WARN] Pexels search failed for '{query}': {exc}")
        return []


def _search_pixabay(query: str, per_page: int = 10) -> List[dict]:
    api_key = os.getenv("PIXABAY_API_KEY", "").strip()
    if not api_key:
        return []
    try:
        resp = requests.get(
            "https://pixabay.com/api/videos/",
            params={
                "key": api_key,
                "q": query,
                "video_type": "film",
                "safesearch": "true",
                "per_page": per_page,
            },
            timeout=12,
        )
        resp.raise_for_status()
        results = []
        for hit in resp.json().get("hits", []):
            tags_str = hit.get("tags", "")
            if _has_bad_tags(tags_str):
                continue
            videos = hit.get("videos", {})
            chosen = videos.get("large") or videos.get("medium") or {}
            dl_url = chosen.get("url")
            if not dl_url:
                continue
            results.append(
                {
                    "asset_id": f"pixabay:{hit['id']}",
                    "source": "pixabay",
                    "download_url": dl_url,
                    "preview_url": chosen.get("thumbnail", ""),
                    "attribution": f"Video by {hit.get('user', 'Pixabay')} on Pixabay",
                    "relevance_bonus": _tag_relevance_bonus(tags_str, query),
                }
            )
        return results
    except Exception as exc:
        print(f"[WARN] Pixabay search failed for '{query}': {exc}")
        return []


def fetch_broll_clips(
    queries: List[str],
    out_dir: Path,
    store: EventStore,
    job_id: str,
    target_count: int = 4,
) -> List[BrollAsset]:
    """
    Fetches vertical B-roll clips using Pexels -> Pixabay (film-only, tag-filtered).
    Applies policy-safe select-or-skip tiered dHash scoring (no flip/crop evasion).
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    selected: List[BrollAsset] = []
    seen_ids = set()

    for query in queries:
        if len(selected) >= target_count:
            break
        raw_candidates = _search_pexels(query) + _search_pixabay(query)
        scored = []

        for item in raw_candidates:
            if item["asset_id"] in seen_ids:
                continue
            dhash_val = _compute_dhash_from_url(item["preview_url"])
            allowed, penalty = store.score_broll_candidate(sha256="", dhash=dhash_val)
            if not allowed:
                continue
            sort_score = penalty + item.get("relevance_bonus", 0.0)
            scored.append((sort_score, penalty, dhash_val, item))

        # Prefer fresh, tag-matching clips over penalized or generic ones
        scored.sort(key=lambda x: x[0])

        for _sort_score, penalty, dhash_val, item in scored:
            dest = out_dir / f"clip_{len(selected):02d}.mp4"
            try:
                with requests.get(item["download_url"], stream=True, timeout=25) as r:
                    r.raise_for_status()
                    with dest.open("wb") as f:
                        for chunk in r.iter_content(chunk_size=65536):
                            f.write(chunk)

                sha = _compute_sha256(dest)
                allowed_sha, _ = store.score_broll_candidate(sha256=sha, dhash=dhash_val)
                if not allowed_sha:
                    dest.unlink(missing_ok=True)
                    continue

                seen_ids.add(item["asset_id"])
                asset = BrollAsset(
                    asset_id=item["asset_id"],
                    source=item["source"],
                    download_url=item["download_url"],
                    preview_url=item["preview_url"],
                    local_path=dest,
                    sha256=sha,
                    dhash=dhash_val,
                    penalty=penalty,
                    attribution=item["attribution"],
                )
                selected.append(asset)
                store.append_and_push_event(
                    "BROLL_USED",
                    job_id=job_id,
                    payload={
                        "asset_id": asset.asset_id,
                        "sha256": asset.sha256,
                        "dhash": asset.dhash,
                    },
                )
                break
            except Exception as exc:
                dest.unlink(missing_ok=True)
                print(f"[WARN] Failed downloading {item['asset_id']}: {exc}")

    return selected

