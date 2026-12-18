import difflib
import re
from pathlib import Path
from typing import List, Optional, Tuple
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


def _norm_token(tok: str) -> str:
    return re.sub(r"[^a-z0-9]", "", tok.lower())


def _align_to_script(
    whisper_words: List[Tuple[float, float, str]],
    script_text: str,
) -> List[Tuple[float, float, str]]:
    """
    Replaces Whisper-recognized tokens with the exact words from script_text
    while preserving Whisper's word-level timestamps.
    """
    script_tokens = [t for t in script_text.split() if t.strip()]
    if not script_tokens or not whisper_words:
        return whisper_words

    w_norm = [_norm_token(tok) for _, _, tok in whisper_words]
    s_norm = [_norm_token(tok) for tok in script_tokens]

    matcher = difflib.SequenceMatcher(a=w_norm, b=s_norm, autojunk=False)
    aligned: List[Tuple[float, float, str]] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for wi, si in zip(range(i1, i2), range(j1, j2)):
                start, end, _ = whisper_words[wi]
                aligned.append((start, end, script_tokens[si]))
        elif tag == "replace":
            span_start = whisper_words[i1][0]
            span_end = whisper_words[i2 - 1][1]
            count = j2 - j1
            step = max(span_end - span_start, 0.05) / max(count, 1)
            for k, si in enumerate(range(j1, j2)):
                aligned.append((span_start + k * step, span_start + (k + 1) * step, script_tokens[si]))
        elif tag == "insert":
            # Distribute inserted script words briefly at the previous end timestamp
            anchor = aligned[-1][1] if aligned else whisper_words[min(i1, len(whisper_words) - 1)][0]
            for si in range(j1, j2):
                aligned.append((anchor, anchor + 0.12, script_tokens[si]))
                anchor += 0.12
        # tag == "delete": drop extra hallucinated Whisper tokens

    return aligned or whisper_words


def generate_ass_subtitles(
    audio_path: Path,
    out_path: Path,
    blueprint: str = "data_breakdown",
    words_per_chunk: int = 4,
    script_text: Optional[str] = None,
) -> Path:
    """Transcribes audio with word-level timestamps and writes a 1080x1920 .ass file."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    model = _get_whisper_model()

    transcribe_kwargs = {
        "language": "en",
        "word_timestamps": True,
        "temperature": 0.0,
    }
    if script_text:
        # Whisper reads the trailing ~224 tokens of initial_prompt; keep it concise
        transcribe_kwargs["initial_prompt"] = script_text.strip()[:700]

    segments, _ = model.transcribe(str(audio_path), **transcribe_kwargs)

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
    words: List[Tuple[float, float, str]] = []
    for seg in segments:
        if getattr(seg, "words", None):
            for w in seg.words:
                token = w.word.strip()
                if token:
                    words.append((w.start, w.end, token))

    if script_text:
        words = _align_to_script(words, script_text)

    lines = [header]
    for i in range(0, len(words), words_per_chunk):
        chunk = words[i : i + words_per_chunk]
        start_ts = _fmt_ass_time(chunk[0][0])
        end_ts = _fmt_ass_time(chunk[-1][1])
        text = " ".join(tok for _, _, tok in chunk).upper().replace("{", "").replace("}", "")
        lines.append(f"Dialogue: 0,{start_ts},{end_ts},Default,,0,0,0,,{text}\n")

    out_path.write_text("".join(lines), encoding="utf-8")
    return out_path
