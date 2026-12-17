import hashlib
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


def generate_vertical_keyframe(
    prompt: str,
    out_path: Path,
    seed: Optional[int] = None,
    width: int = 720,
    height: int = 1280,
    retries: int = 3,
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if seed is None:
        seed = int(hashlib.md5(prompt.encode("utf-8")).hexdigest()[:8], 16) % 999999

    encoded = urllib.parse.quote(prompt, safe="")
    url = (
        f"https://image.pollinations.ai/prompt/{encoded}"
        f"?width={width}&height={height}&seed={seed}&nologo=true&model=flux"
    )

    last_err = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, timeout=60)
            resp.raise_for_status()
            if len(resp.content) < 5000:
                raise RuntimeError(f"Image too small ({len(resp.content)} bytes)")
            out_path.write_bytes(resp.content)
            return out_path
        except Exception as exc:
            last_err = exc
            time.sleep(2 * attempt)

    raise RuntimeError(f"Keyframe generation failed after {retries} attempts: {last_err}")
