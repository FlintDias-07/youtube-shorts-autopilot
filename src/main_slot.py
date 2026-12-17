import json
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from src.config import is_pipeline_paused, load_config
from src.intelligence.scorer import score_and_select_topic
from src.intelligence.trends import collect_all_trends
from src.llm.prompts import build_script_prompt, pick_next_blueprint
from src.llm.router import generate_script_with_failover
from src.media.broll import fetch_broll_clips
from src.media.compositor import render_vertical_short, validate_rendered_video
from src.media.subtitles import generate_ass_subtitles
from src.media.tts import pick_voice, synthesize_narration
from src.quality.policy_gate import run_policy_gate
from src.state.event_store import EventStore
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
        # Stage 3: Trend Intelligence & Scoring
        candidates = collect_all_trends(geo="IN")
        selected = score_and_select_topic(candidates, config, store, slot_index)
        if not selected:
            raise RuntimeError("No candidate topic passed scoring and similarity checks.")

        cur = store.conn.cursor()
        cur.execute(
            "SELECT blueprint FROM jobs WHERE blueprint IS NOT NULL ORDER BY updated_at DESC LIMIT 1"
        )
        last_bp_row = cur.fetchone()
        blueprint = pick_next_blueprint(
            config["media"]["blueprints"],
            last_bp_row["blueprint"] if last_bp_row else None,
        )

        # Stage 4: Dual-LLM Script Generation
        prompt = build_script_prompt(
            topic_title=selected.candidate.title,
            topic_summary=selected.candidate.summary,
            source_url=selected.candidate.url,
            category_type=selected.category_type,
            blueprint=blueprint,
        )
        script, provider, model = generate_script_with_failover(prompt)
        (work_dir / "script.json").write_text(script.model_dump_json(indent=2), encoding="utf-8")

        store.append_and_push_event(
            "STATE_CHANGED",
            job_id=job_id,
            payload={
                "status": "SCRIPTED",
                "slot_date": slot_date,
                "slot_index": slot_index,
                "category": selected.category_name,
                "blueprint": blueprint,
                "topic": selected.candidate.title,
            },
        )
        store.append_and_push_event(
            "TOPIC_RECORDED",
            job_id=job_id,
            payload={
                "category": selected.category_name,
                "topic": selected.candidate.title,
                "embedding_model": selected.embedding_model_tag,
                "embedding": selected.embedding,
            },
        )

        # Stage 4: TTS, B-Roll (policy-safe dHash), Subtitles
        voice = pick_voice(config["media"]["tts_voices"])
        audio_path, tts_used = synthesize_narration(
            script.narration, work_dir / "narration.mp3", voice=voice
        )
        assets = fetch_broll_clips(
            script.broll_queries, work_dir / "broll", store, job_id, target_count=4
        )
        if not assets:
            raise RuntimeError("No policy-safe B-roll clips available.")

        ass_path = generate_ass_subtitles(
            audio_path, work_dir / "subtitles.ass", blueprint=blueprint
        )

        # Stage 5: FFmpeg Render & FFprobe Technical Gate
        output_mp4 = work_dir / "final_short.mp4"
        render_vertical_short(
            [a.local_path for a in assets], audio_path, ass_path, output_mp4
        )
        store.append_and_push_event(
            "STATE_CHANGED", job_id=job_id, payload={"status": "RENDERED"}
        )

        dur_cfg = config["media"]["duration_bounds_sec"]
        res_cfg = config["media"]["resolution"]
        ok_tech, tech_msg = validate_rendered_video(
            output_mp4,
            min_duration=dur_cfg["min"],
            max_duration=dur_cfg["max"],
            expected_w=res_cfg["width"],
            expected_h=res_cfg["height"],
        )
        if not ok_tech:
            raise RuntimeError(f"FFprobe gate failed: {tech_msg}")

        # Stage 5: 4-Layer Content & Factuality Gate
        attributions = [a.attribution for a in assets]
        ok_policy, policy_msg = run_policy_gate(
            script=script,
            source_summary=selected.candidate.summary,
            category_type=selected.category_type,
            recent_hooks=[],
            broll_attributions=attributions,
        )
        if not ok_policy:
            raise RuntimeError(f"Policy gate failed: {policy_msg}")

        store.append_and_push_event(
            "STATE_CHANGED", job_id=job_id, payload={"status": "VALIDATED"}
        )

        # Append B-roll attributions to video description
        description_with_credits = (
            f"{script.description}\n\nCredits:\n" + "\n".join(attributions)
        )
        metadata = {
            "title": script.title,
            "description": description_with_credits,
            "tags": script.tags,
            "contains_synthetic_media": script.contains_synthetic_media,
        }

        # Stage 6: Pre-Upload Idempotency, Resumable Upload + finally: Flush
        video_id = upload_and_verify_short(
            store=store,
            job_id=job_id,
            video_path=output_mp4,
            metadata=metadata,
            privacy_status="public",
        )
        print(f"[SUCCESS] {job_id} published as https://youtube.com/shorts/{video_id} ({provider}/{model}, {tts_used})")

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
