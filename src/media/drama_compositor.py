import subprocess
from pathlib import Path
from typing import List
from src.media.drama_tts import TimedBeat


def _ass_time(sec: float) -> str:
    hrs = int(sec // 3600)
    mins = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - int(sec)) * 100))
    return f"{hrs}:{mins:02d}:{s:02d}.{cs:02d}"


def build_drama_ass(
    hook_banner: str,
    episode_num: int,
    timed_beats: List[TimedBeat],
    out_ass: Path,
) -> Path:
    total_dur = timed_beats[-1].start_sec + timed_beats[-1].duration_sec
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: TopHook,DejaVu Sans,54,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,4,2,8,60,60,120,1
Style: Dialogue,DejaVu Sans,50,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,-1,-1,0,0,100,100,0,0,1,4,2,2,70,70,280,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    top_text = f"EP {episode_num} | {hook_banner}"
    lines.append(
        f"Dialogue: 1,0:00:00.00,{_ass_time(total_dur)},TopHook,,0,0,0,,{top_text}"
    )

    for b in timed_beats:
        start = _ass_time(b.start_sec)
        end = _ass_time(b.start_sec + b.duration_sec)
        clean_text = b.text.replace("\n", " ").strip()
        lines.append(
            f"Dialogue: 0,{start},{end},Dialogue,,0,0,0,,{clean_text}"
        )

    out_ass.write_text("\n".join(lines), encoding="utf-8")
    return out_ass


def render_drama_episode(
    keyframe_paths: List[Path],
    timed_beats: List[TimedBeat],
    merged_audio: Path,
    ass_path: Path,
    output_mp4: Path,
    fps: int = 30,
) -> Path:
    clips_dir = output_mp4.parent / "scene_clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    clip_files: List[Path] = []

    for idx, (img_path, beat) in enumerate(zip(keyframe_paths, timed_beats)):
        frames = max(1, int(round(beat.duration_sec * fps)))
        clip_out = clips_dir / f"clip_{idx:02d}.mp4"
        # Alternate gentle zoom-in and zoom-out for dynamic cinematic motion
        zoom_expr = (
            "min(zoom+0.0012,1.12)" if idx % 2 == 0 else "if(eq(on,1),1.12,max(1.0,zoom-0.0012))"
        )
        vf = (
            f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
            f"zoompan=z='{zoom_expr}':d={frames}:"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps={fps},"
            f"format=yuv420p"
        )
        subprocess.run(
            [
                "ffmpeg", "-y", "-loop", "1", "-i", str(img_path),
                "-vf", vf,
                "-t", f"{beat.duration_sec:.3f}",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                "-an", str(clip_out),
            ],
            check=True,
            capture_output=True,
        )
        clip_files.append(clip_out)

    concat_txt = clips_dir / "clips.txt"
    concat_txt.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in clip_files),
        encoding="utf-8",
    )
    silent_video = output_mp4.parent / "silent_episode.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0",
            "-i", str(concat_txt),
            "-c", "copy", str(silent_txt := silent_video),
        ],
        check=True,
        capture_output=True,
    )

    escaped_ass = str(ass_path.resolve()).replace("\\", "/").replace(":", "\\:")
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-i", str(silent_txt),
            "-i", str(merged_audio),
            "-vf", f"ass='{escaped_ass}'",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest", str(output_mp4),
        ],
        check=True,
        capture_output=True,
    )
    return output_mp4
