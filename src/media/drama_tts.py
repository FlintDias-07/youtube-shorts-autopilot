import asyncio
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Tuple
import edge_tts
from src.llm.story_prompts import StoryBeat, resolve_voice
from src.state.series_registry import SeriesState


@dataclass
class TimedBeat:
    index: int
    speaker: str
    text: str
    scene_action: str
    audio_path: Path
    start_sec: float
    duration_sec: float


def _probe_duration(media_path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(media_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return float(res.stdout.strip())


async def _synth_line(text: str, voice: str, out_path: Path) -> None:
    try:
        communicate = edge_tts.Communicate(text, voice=voice, rate="+6%")
        await communicate.save(str(out_path))
    except Exception as exc:
        print(f"[WARN] edge-tts failed ({exc}), falling back to gTTS...", flush=True)
        from gtts import gTTS
        gTTS(text=text, lang="en", slow=False).save(str(out_path))


def synthesize_episode_audio(
    state: SeriesState,
    beats: List[StoryBeat],
    work_dir: Path,
) -> Tuple[Path, List[TimedBeat]]:
    tts_dir = work_dir / "beats_audio"
    tts_dir.mkdir(parents=True, exist_ok=True)

    timed: List[TimedBeat] = []
    concat_file = tts_dir / "concat.txt"
    concat_lines: List[str] = []
    cursor = 0.0

    for idx, beat in enumerate(beats):
        voice = resolve_voice(state, beat.speaker)
        mp3_path = tts_dir / f"beat_{idx:02d}.mp3"
        asyncio.run(_synth_line(beat.text, voice, mp3_path))
        dur = _probe_duration(mp3_path)

        timed.append(
            TimedBeat(
                index=idx,
                speaker=beat.speaker,
                text=beat.text,
                scene_action=beat.scene_action,
                audio_path=mp3_path,
                start_sec=cursor,
                duration_sec=dur,
            )
        )
        concat_lines.append(f"file '{mp3_path.resolve().as_posix()}'")
        cursor += dur

    concat_file.write_text("\n".join(concat_lines), encoding="utf-8")
    merged_audio = work_dir / "episode_audio.mp3"
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0",
            "-i", str(concat_file),
            "-c:a", "libmp3lame", "-q:a", "2",
            str(merged_audio),
        ],
        check=True,
        capture_output=True,
    )
    return merged_audio, timed
