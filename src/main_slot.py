import os
import sys
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from src.config import is_pipeline_paused, load_config
from src.intelligence.trends import collect_all_trends
from src.llm.router import generate_script_with_failover
from src.llm.story_prompts import (
    EpisodeScript,
    NewSeriesPitch,
    build_episode_prompt,
    build_new_series_prompt,
)
from src.media.compositor import validate_rendered_video
from src.media.drama_compositor import build_drama_ass, render_drama_episode
from src.media.drama_tts import synthesize_episode_audio
from src.media.image_gen import build_keyframe_prompt, generate_vertical_keyframe
from src.state.event_store import EventStore
from src.state.series_registry import (
    DEFAULT_VOICE_POOL,
    SeriesState,
    advance_or_reset_series,
    load_series_state,
    save_series_state,
)
from src.youtube.publisher import QuotaExhaustedError, upload_and_verify_short

CRON_TO_SLOT = {
    "0 3 * * *": 1,
    "0 6 * * *": 2,
    "0 9 * * *": 3,
    "0 12 * * *": 4,
    "0 15 * * *": 5,
}


def resolve_slot_index() -> int:
    manual = os.getenv("MANUAL_SLOT_INDEX", "").strip()
    if manual.isdigit():
        return int(manual)
    cron_expr = os.getenv("SCHEDULE_CRON", "").strip()
    return CRON_TO_SLOT.get(cron_expr, 1)


def _generate_json_with_llm(prompt: str, schema_cls):
    """
    Uses your existing LLM router with failover.
    If generate_script_with_failover returns a ShortScript or raw string/dict,
    we parse it cleanly into the target Pydantic schema.
    """
    raw, provider, model = generate_script_with_failover(prompt)
    if isinstance(raw, schema_cls):
        return raw, provider, model
    if isinstance(raw, str):
        return schema_cls.model_validate_json(raw), provider, model
    if hasattr(raw, "model_dump"):
        return schema_cls.model_validate(raw.model_dump()), provider, model
    return schema_cls.model_validate(raw), provider, model


def _ensure_active_series(job_id: str) -> SeriesState:
    state = load_series_state()
    if state is not None:
        return state

    # Pull a light trend hint for the new 5-episode arc (optional)
    trend_hint = ""
    try:
        candidates = collect_all_trends(geo="IN")
        if candidates:
            trend_hint = candidates[0].title
    except Exception:
        trend_hint = ""

    pitch_prompt = build_new_series_prompt(trend_hint=trend_hint)
    pitch, provider, model = _generate_json_with_llm(pitch_prompt, NewSeriesPitch)

    characters = []
    for c in pitch.characters:
        role = str(c.get("role", "supporting")).lower()
        characters.append(
            {
                "role": role,
                "name": str(c.get("name", "Alex")),
                "appearance": str(c.get("appearance", "casual dark jacket, expressive face")),
                "voice_id": DEFAULT_VOICE_POOL.get(role, DEFAULT_VOICE_POOL["supporting"]),
            }
        )

    state = SeriesState(
        series_id=f"series-{job_id}",
        series_title=pitch.series_title,
        genre=pitch.genre,
        premise=pitch.premise,
        episode_number=1,
        max_episodes=5,
        last_cliffhanger="",
        characters=characters,
    )
    save_series_state(state)
    print(f"[NEW SERIES] {state.series_title} ({state.genre}) via {provider}/{model}")
    return state


def main() -> None:
    paused, pause_reason = is_pipeline_paused()
    if paused:
        print(f"[PAUSED] Kill-switch active: {pause_reason}")
        sys.exit(0)

    config = load_config()
    store = EventStore()

    if store.is_circuit_breaker_tripped():
        print("[PAUSED] Circuit breaker is tripped. Clear via reconciliation/reset event.")
        sys.exit(0)

    slot_index = resolve_slot_index()
    tz = ZoneInfo(config["project"].get("quota_timezone", "America/Los_Angeles"))
    slot_date = datetime.now(tz).strftime("%Y-%m-%d")
    job_id = f"{slot_date}-short-{slot_index:02d}"
    work_dir = Path("runtime") / job_id
    work_dir.mkdir(parents=True, exist_ok=True)

    allowed, reason = store.can_upload_video(job_id)
    if not allowed:
        print(f"[SKIP] {job_id}: {reason}")
        sys.exit(0)

    try:
        # 1. Load or create active 5-episode series arc
        series = _ensure_active_series(job_id)

        # 2. Generate multi-voice episode script (6-8 beats)
        ep_prompt = build_episode_prompt(series)
        episode, provider, model = _generate_json_with_llm(ep_prompt, EpisodeScript)
        (work_dir / "episode_script.json").write_text(
            episode.model_dump_json(indent=2), encoding="utf-8"
        )

        store.append_and_push_event(
            "STATE_CHANGED",
            job_id=job_id,
            payload={
                "status": "SCRIPTED",
                "slot_date": slot_date,
                "slot_index": slot_index,
                "category": series.genre,
                "blueprint": f"drama_ep_{series.episode_number}",
                "topic": f"{series.series_title} - EP {series.episode_number}",
            },
        )

        # 3. Synthesize multi-voice Edge-TTS audio & capture exact beat timestamps
        merged_audio, timed_beats = synthesize_episode_audio(
            series, episode.beats, work_dir
        )

        # 4. Generate consistent 9:16 vertical AI keyframes (one per beat)
        kf_dir = work_dir / "keyframes"
        keyframe_paths = []
        for b in timed_beats:
            kf_prompt = build_keyframe_prompt(series, b.scene_action, b.speaker)
            kf_path = kf_dir / f"beat_{b.index:02d}.jpg"
            generate_vertical_keyframe(kf_prompt, kf_path)
            keyframe_paths.append(kf_path)

        # 5. Build top hook banner + italic lower-third .ass subtitles
        ass_path = build_drama_ass(
            hook_banner=episode.hook_banner,
            episode_num=series.episode_number,
            timed_beats=timed_beats,
            out_ass=work_dir / "drama.ass",
        )

        # 6. Render Ken Burns vertical MP4
        output_mp4 = work_dir / "final_short.mp4"
        render_drama_episode(
            keyframe_paths=keyframe_paths,
            timed_beats=timed_beats,
            merged_audio=merged_audio,
            ass_path=ass_path,
            output_mp4=output_mp4,
        )
        store.append_and_push_event(
            "STATE_CHANGED", job_id=job_id, payload={"status": "RENDERED"}
        )

        # 7. FFprobe technical gate
        res_cfg = config["media"]["resolution"]
        ok_tech, tech_msg = validate_rendered_video(
            output_mp4,
            min_duration=15,
            max_duration=59,
            expected_w=res_cfg["width"],
            expected_h=res_cfg["height"],
        )
        if not ok_tech:
            raise RuntimeError(f"FFprobe gate failed: {tech_msg}")

        store.append_and_push_event(
            "STATE_CHANGED", job_id=job_id, payload={"status": "VALIDATED"}
        )

        # 8. Upload idempotently to YouTube Shorts
        title = f"{series.series_title} | EP {series.episode_number}: {episode.episode_title}"[:98]
        description = (
            f"{episode.description}\n\n"
            f"Series: {series.series_title} (Episode {series.episode_number}/{series.max_episodes})\n"
            f"Follow for Episode {series.episode_number + 1 if series.episode_number < series.max_episodes else 'the next series'}!\n"
            f"#shorts #aidrama #shortdrama #storytime"
        )
        metadata = {
            "title": title,
            "description": description,
            "tags": episode.tags or ["shorts", "aidrama", "shortdrama", "storytime"],
            "contains_synthetic_media": True,
        }

        video_id = upload_and_verify_short(
            store=store,
            job_id=job_id,
            video_path=output_mp4,
            metadata=metadata,
            privacy_status="public",
        )

        # 9. Advance episode counter & save cliffhanger for the next slot
        advance_or_reset_series(series, episode.cliffhanger_summary)
        print(
            f"[SUCCESS] {job_id} ({series.series_title} EP {series.episode_number}) "
            f"published as https://youtube.com/shorts/{video_id} ({provider}/{model})"
        )

    except QuotaExhaustedError as exc:
        print(f"[QUOTA_STOP] {exc}")
        sys.exit(0)

    except Exception as exc:
        err_text = str(exc)
        (work_dir / "error.log").write_text(err_text, encoding="utf-8")
        store.append_and_push_event(
            "STATE_CHANGED",
            job_id=job_id,
            payload={"status": "NEEDS_REVIEW", "error": err_text[:500]},
        )
        print(f"[NEEDS_REVIEW] {job_id}: {err_text}")
        sys.exit(1)


if __name__ == "__main__":
    main()
    

