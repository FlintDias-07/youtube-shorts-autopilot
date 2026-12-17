import json
import subprocess
from pathlib import Path
from typing import Dict, List


def probe_media(path: Path) -> Dict:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def get_duration(path: Path) -> float:
    info = probe_media(path)
    return float(info.get("format", {}).get("duration", 0.0))


def _escape_ass_path(path: Path) -> str:
    # FFmpeg subtitles filter requires forward slashes and escaped drive colon on Windows
    return str(path.resolve()).replace("\\", "/").replace(":", "\\:")


def render_vertical_short(
    clip_paths: List[Path],
    audio_path: Path,
    ass_subtitle_path: Path,
    out_path: Path,
) -> Path:
    """
    Normalizes clips to 1080x1920@30fps, loops/concatenates to match narration length,
    burns .ass kinetic subtitles, and outputs a YouTube-ready H.264/AAC MP4.
    """
    if not clip_paths:
        raise ValueError("No B-roll clips provided for rendering.")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    work_dir = out_path.parent

    audio_dur = get_duration(audio_path)
    if audio_dur <= 0:
        raise ValueError(f"Invalid narration audio duration: {audio_dur}")

    per_clip_dur = max(3.0, audio_dur / len(clip_paths))
    normalized: List[Path] = []

    for idx, clip in enumerate(clip_paths):
        norm_path = work_dir / f"norm_{idx:02d}.mp4"
        vf = (
            "scale=1080:1920:force_original_aspect_ratio=increase,"
            "crop=1080:1920,fps=30,format=yuv420p"
        )
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-stream_loop", "-1",
                "-i", str(clip),
                "-t", f"{per_clip_dur:.2f}",
                "-vf", vf,
                "-an",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                str(norm_path),
            ],
            check=True,
        )
        normalized.append(norm_path)

    concat_list = work_dir / "concat.txt"
    concat_list.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in normalized),
        encoding="utf-8",
    )

    esc_ass = _escape_ass_path(ass_subtitle_path)
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0", "-i", str(concat_list),
            "-i", str(audio_path),
            "-vf", f"ass='{esc_ass}'",
            "-shortest",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100",
            "-movflags", "+faststart",
            str(out_path),
        ],
        check=True,
    )
    return out_path


def validate_rendered_video(
    video_path: Path,
    min_duration: float = 15.0,
    max_duration: float = 58.0,
    expected_w: int = 1080,
    expected_h: int = 1920,
) -> tuple[bool, str]:
    """Stage 5 FFprobe Technical Gate."""
    if not video_path.exists() or video_path.stat().st_size < 100_000:
        return False, "Video file missing or suspiciously small (<100 KB)"

    try:
        info = probe_media(video_path)
    except Exception as exc:
        return False, f"FFprobe failed to decode video: {exc}"

    duration = float(info.get("format", {}).get("duration", 0.0))
    if not (min_duration <= duration <= max_duration):
        return False, f"Duration {duration:.1f}s outside bounds [{min_duration}, {max_duration}]"

    streams = info.get("streams", [])
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    if not v_stream:
        return False, "Missing video stream"
    if not a_stream:
        return False, "Missing audio stream"

    w, h = int(v_stream.get("width", 0)), int(v_stream.get("height", 0))
    if (w, h) != (expected_w, expected_h):
        return False, f"Resolution {w}x{h} != expected {expected_w}x{expected_h}"

    return True, f"PASS ({w}x{h}, {duration:.1f}s)"
