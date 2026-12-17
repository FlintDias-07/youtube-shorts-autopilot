import asyncio
from pathlib import Path
from typing import List, Optional, Tuple

import edge_tts
from gtts import gTTS


async def _synthesize_edge(text: str, voice: str, out_path: Path) -> None:
    communicate = edge_tts.Communicate(text=text, voice=voice)
    await communicate.save(str(out_path))


def pick_voice(voices: List[str], last_voice: Optional[str] = None) -> str:
    pool = [v for v in voices if v != last_voice] or voices
    return pool[0]


def synthesize_narration(
    text: str,
    out_path: Path,
    voice: str = "en-US-AndrewNeural",
) -> Tuple[Path, str]:
    """
    Generates narration MP3 via Edge-TTS primary, falling back to gTTS.
    Verifies the output file exists and has a plausible byte size (> 4 KB).
    Returns (audio_path, provider_used).
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cleaned_text = text.strip()
    if not cleaned_text:
        raise ValueError("Cannot synthesize empty narration text.")

    # Primary: Edge-TTS
    try:
        asyncio.run(_synthesize_edge(cleaned_text, voice, out_path))
        if out_path.exists() and out_path.stat().st_size > 4096:
            return out_path, f"edge-tts:{voice}"
    except Exception as exc:
        print(f"[WARN] Edge-TTS failed ({voice}): {exc}")

    # Secondary: gTTS
    try:
        tts = gTTS(text=cleaned_text, lang="en", slow=False)
        tts.save(str(out_path))
        if out_path.exists() and out_path.stat().st_size > 4096:
            return out_path, "gtts:en"
    except Exception as exc:
        raise RuntimeError(f"Both Edge-TTS and gTTS failed: {exc}") from exc

    raise RuntimeError(f"TTS produced an empty or corrupt audio file: {out_path}")
