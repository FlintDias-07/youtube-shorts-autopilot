import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

REGISTRY_PATH = Path("state/series_registry.json")

DEFAULT_VOICE_POOL = {
    "narrator": "en-US-AndrewNeural",
    "protagonist": "en-US-AvaNeural",
    "antagonist": "en-US-GuyNeural",
    "supporting": "en-US-EmmaNeural",
}


@dataclass
class CharacterProfile:
    role: str
    name: str
    appearance: str  # Injected into EVERY image prompt for visual consistency
    voice_id: str


@dataclass
class SeriesState:
    series_id: str
    series_title: str
    genre: str
    premise: str
    episode_number: int = 1
    max_episodes: int = 5
    last_cliffhanger: str = ""
    style_tag: str = (
        "cinematic 3d realistic digital art, moody dramatic lighting, "
        "shallow depth of field, vertical 9:16 composition, no text, no watermark"
    )
    characters: List[Dict[str, str]] = field(default_factory=list)


def load_series_state() -> Optional[SeriesState]:
    if not REGISTRY_PATH.exists():
        return None
    data = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    if not data:
        return None
    return SeriesState(**data)


def save_series_state(state: SeriesState) -> None:
    REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    REGISTRY_PATH.write_text(json.dumps(asdict(state), indent=2), encoding="utf-8")


def advance_or_reset_series(state: SeriesState, new_cliffhanger: str) -> None:
    """Advance episode counter after publishing; clear after finale so next run starts a fresh arc."""
    if state.episode_number >= state.max_episodes:
        REGISTRY_PATH.write_text("{}", encoding="utf-8")
    else:
        state.episode_number += 1
        state.last_cliffhanger = new_cliffhanger
        save_series_state(state)
