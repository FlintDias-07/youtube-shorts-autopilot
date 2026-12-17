from pathlib import Path
from typing import Optional
from faster_whisper import WhisperModel

_MODEL: Optional[WhisperModel] = None

# Format-varied ASS primary colors (&HAABBGGRR) for visual diversity
FORMAT_COLORS = {
    "myth_vs_fact": "&H0000D4FF",          # Amber Gold
    "data_breakdown": "&H00FFCC00",        # Cyan
    "sixty_second_timeline": "&H00FFFFFF", # Crisp White
    "contrarian_hook": "&H0066FF99",       # Mint Green
}


def _get_whisper_model() -> WhisperModel:
    global _MODEL
    if _MODEL is None:
        _MODEL = WhisperModel("base.en", device="cpu", compute_type="int8")
    return _MODEL


def _fmt_ass_time(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def generate_ass_subtitles(
    audio_path: Path,
    out_path: Path,
    blueprint: str = "data_breakdown",
    words_per_chunk: int = 4,
) -> Path:
    """Transcribes audio with word-level timestamps and writes a 1080x1920 .ass file."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    model = _get_whisper_model()
    segments, _ = model.transcribe(str(audio_path), word_timestamps=True)

    primary_color = FORMAT_COLORS.get(blueprint, "&H00FFFFFF")
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,68,{primary_color},&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,5,2,2,80,80,260,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    words = []
    for seg in segments:
        if getattr(seg, "words", None):
            for w in seg.words:
                token = w.word.strip()
                if token:
                    words.append((w.start, w.end, token))

    lines = [header]
    for i in range(0, len(words), words_per_chunk):
        chunk = words[i : i + words_per_chunk]
        start_ts = _fmt_ass_time(chunk[0][0])
        end_ts = _fmt_ass_time(chunk[-1][1])
        text = " ".join(tok for _, _, tok in chunk).upper().replace("{", "").replace("}", "")
        lines.append(f"Dialogue: 0,{start_ts},{end_ts},Default,,0,0,0,,{text}\n")

    out_path.write_text("".join(lines), encoding="utf-8")
    return out_path
