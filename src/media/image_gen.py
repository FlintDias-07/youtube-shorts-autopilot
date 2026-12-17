import hashlib
import os
import re
import time
import urllib.parse
from pathlib import Path
from typing import Optional

import requests
from src.state.series_registry import SeriesState


def build_keyframe_prompt(state: SeriesState, scene_action: str, speaker: str) -> str:
    char_focus = ""
    for c in state.characters:
        if c.get("role", "").lower() == speaker.lower():
            char_focus = f"{c['name']}, {c['appearance']}. "
            break
    if not char_focus and state.characters:
        c = state.characters[0]
        char_focus = f"{c['name']}, {c['appearance']}. "
    return f"{char_focus}{scene_action}. {state.style_tag}"


def _try_pollinations(
    prompt: str,
    out_path: Path,
    seed: int,
    width: int,
    height: int,
    retries: int = 2,
) -> bool:
    encoded = urllib.parse.quote(prompt, safe="")
    # Try turbo first, then default (no model param) to avoid flux 402 paywalls
    model_variants = ["&model=turbo", ""]

    for variant in model_variants:
        url = (
            f"https://image.pollinations.ai/prompt/{encoded}"
            f"?width={width}&height={height}&seed={seed}&nologo=true{variant}"
        )
        for attempt in range(1, retries + 1):
            try:
                resp = requests.get(url, timeout=45)
                if resp.status_code == 402:
                    print(
                        f"[WARN] Pollinations 402 Payment Required for variant '{variant or 'default'}', skipping retries.",
                        flush=True,
                    )
                    break
                resp.raise_for_status()
                if len(resp.content) < 5000:
                    raise RuntimeError(f"Image too small ({len(resp.content)} bytes)")
                out_path.write_bytes(resp.content)
                return True
            except Exception as exc:
                print(
                    f"[WARN] Pollinations attempt {attempt} failed ({variant or 'default'}): {exc}",
                    flush=True,
                )
                time.sleep(2 * attempt)
    return False


def _extract_pixabay_query(prompt: str) -> str:
    # Grab a short, descriptive 3-4 word query from the prompt
    words = re.findall(r"[A-Za-z]+", prompt)
    stop = {
        "the", "and", "with", "for", "from", "that", "this", "into", "over",
        "shot", "close", "wide", "cinematic", "realistic", "digital", "art",
        "moody", "dramatic", "lighting", "vertical", "composition", "text",
        "watermark", "depth", "field", "years", "old", "wearing",
    }
    filtered = [w.lower() for w in words if len(w) > 3 and w.lower() not in stop]
    return " ".join(filtered[:4]) or "dark moody neon"


def _try_pixabay(prompt: str, out_path: Path) -> bool:
    api_key = os.getenv("PIXABAY_API_KEY", "").strip()
    if not api_key:
        print("[WARN] PIXABAY_API_KEY not set, skipping Pixabay fallback.", flush=True)
        return False

    query = _extract_pixabay_query(prompt)
    try:
        resp = requests.get(
            "https://pixabay.com/api/",
            params={
                "key": api_key,
                "q": query,
                "image_type": "photo",
                "orientation": "vertical",
                "per_page": 5,
                "safesearch": "true",
            },
            timeout=20,
        )
        resp.raise_for_status()
        hits = resp.json().get("hits") or []
        if not hits:
            # Retry with a broader fallback query
            resp = requests.get(
                "https://pixabay.com/api/",
                params={
                    "key": api_key,
                    "q": "neon city night",
                    "image_type": "photo",
                    "orientation": "vertical",
                    "per_page": 5,
                    "safesearch": "true",
                },
                timeout=20,
            )
            resp.raise_for_status()
            hits = resp.json().get("hits") or []

        if not hits:
            return False

        img_url = hits[0].get("largeImageURL") or hits[0].get("webformatURL")
        if not img_url:
            return False

        img_resp = requests.get(img_url, timeout=30)
        img_resp.raise_for_status()
        if len(img_resp.content) < 5000:
            return False

        out_path.write_bytes(img_resp.content)
        print(f"[INFO] Keyframe fetched via Pixabay fallback (query='{query}').", flush=True)
        return True
    except Exception as exc:
        print(f"[WARN] Pixabay keyframe fallback failed: {exc}", flush=True)
        return False


def _generate_gradient_fallback(out_path: Path, width: int, height: int, seed: int) -> Path:
    from PIL import Image, ImageDraw

    # Pick a subtle dark moody palette deterministically from seed
    palettes = [
        ((15, 23, 42), (88, 28, 135)),   # deep slate -> purple
        ((17, 24, 39), (15, 118, 110)),  # charcoal -> teal
        ((24, 24, 27), (153, 27, 27)),   # zinc -> crimson
        ((12, 10, 29), (30, 64, 175)),   # midnight -> royal blue
    ]
    top_color, bottom_color = palettes[seed % len(palettes)]

    img = Image.new("RGB", (width, height), top_color)
    draw = ImageDraw.Draw(img)
    for y in range(height):
        ratio = y / max(height - 1, 1)
        r = int(top_color[0] + (bottom_color[0] - top_color[0]) * ratio)
        g = int(top_color[1] + (bottom_color[1] - top_color[1]) * ratio)
        b = int(top_color[2] + (bottom_color[2] - top_color[2]) * ratio)
        draw.line([(0, y), (width, y)], fill=(r, g, b))

    img.save(out_path, format="PNG")
    print(f"[WARN] Using Pillow gradient fallback keyframe: {out_path}", flush=True)
    return out_path


def generate_vertical_keyframe(
    prompt: str,
    out_path: Path,
    seed: Optional[int] = None,
    width: int = 720,
    height: int = 1280,
    retries: int = 2,
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if seed is None:
        seed = int(hashlib.md5(prompt.encode("utf-8")).hexdigest()[:8], 16) % 999999

    # 1. Pollinations (turbo -> default)
    if _try_pollinations(prompt, out_path, seed, width, height, retries=retries):
        return out_path

    # 2. Pixabay vertical stock photo
    if _try_pixabay(prompt, out_path):
        return out_path

    # 3. Clean vertical gradient fallback via Pillow
    return _generate_gradient_fallback(out_path, width, height, seed)
