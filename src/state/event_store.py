import hashlib
import json
import os
import random
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

PACIFIC_TZ = ZoneInfo("America/Los_Angeles")
STATE_DIR = Path("state")
EPHEMERAL_DB_PATH = Path("/tmp/pipeline_state.db") if os.name != "nt" else Path("runtime/pipeline_state.db")

SIMILARITY_CEILINGS = {
    "news": 0.78,
    "trending": 0.78,
    "opinion": 0.82,
    "story": 0.82,
    "explainer": 0.85,
    "evergreen": 0.85,
}

QUOTA_CAPS = {
    "videos_insert": 10,
    "search_list": 20,
    "shared_units_soft": 7000,
    "shared_units_hard": 9000,
}


def pacific_today() -> str:
    return datetime.now(PACIFIC_TZ).strftime("%Y-%m-%d")


def current_log_file() -> Path:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    month_tag = datetime.now(PACIFIC_TZ).strftime("%Y-%m")
    return STATE_DIR / f"events_{month_tag}.jsonl"


def hamming_distance(hex1: str, hex2: str) -> int:
    return bin(int(hex1, 16) ^ int(hex2, 16)).count("1")


class EventStore:
    def __init__(self, db_path: Path = EPHEMERAL_DB_PATH):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self._init_schema()
        self.rebuild_from_jsonl()

    def _init_schema(self) -> None:
        cur = self.conn.cursor()
        cur.executescript(
            """
            DROP TABLE IF EXISTS jobs;
            DROP TABLE IF EXISTS quota_ledger;
            DROP TABLE IF EXISTS broll_history;
            DROP TABLE IF EXISTS topic_history;
            DROP TABLE IF EXISTS system_flags;

            CREATE TABLE jobs (
                job_id TEXT PRIMARY KEY,
                slot_date TEXT NOT NULL,
                slot_index INTEGER NOT NULL,
                status TEXT NOT NULL,
                category TEXT,
                blueprint TEXT,
                topic TEXT,
                video_id TEXT,
                retry_count INTEGER DEFAULT 0,
                last_error TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE quota_ledger (
                pacific_date TEXT PRIMARY KEY,
                videos_insert_calls INTEGER DEFAULT 0,
                search_list_calls INTEGER DEFAULT 0,
                shared_units INTEGER DEFAULT 0,
                quota_exhausted INTEGER DEFAULT 0
            );

            CREATE TABLE broll_history (
                asset_id TEXT,
                sha256 TEXT,
                dhash TEXT,
                job_id TEXT,
                used_at TEXT
            );

            CREATE TABLE topic_history (
                job_id TEXT PRIMARY KEY,
                category TEXT,
                topic TEXT,
                embedding_model TEXT,
                embedding_json TEXT,
                created_at TEXT
            );

            CREATE TABLE system_flags (
                flag_key TEXT PRIMARY KEY,
                flag_value TEXT,
                updated_at TEXT
            );
            """
        )
        self.conn.commit()

    def rebuild_from_jsonl(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        for log_path in sorted(STATE_DIR.glob("events_*.jsonl")):
            with log_path.open("r", encoding="utf-8") as f:
                for line_num, raw_line in enumerate(f, start=1):
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                        self._apply_event(event)
                    except json.JSONDecodeError:
                        print(f"[WARN] Skipping malformed JSON at {log_path}:{line_num}")
        self.conn.commit()

    def _apply_event(self, ev: Dict[str, Any]) -> None:
        cur = self.conn.cursor()
        etype = ev.get("event_type")
        job_id = ev.get("job_id")
        ts = ev.get("ts", "")
        p_date = ev.get("pacific_date", pacific_today())
        payload = ev.get("payload", {})

        if job_id:
            cur.execute("SELECT 1 FROM jobs WHERE job_id = ?", (job_id,))
            if not cur.fetchone():
                cur.execute(
                    """
                    INSERT INTO jobs (job_id, slot_date, slot_index, status, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        job_id,
                        payload.get("slot_date", job_id[:10]),
                        payload.get("slot_index", 0),
                        "PENDING",
                        ts,
                    ),
                )

        if etype == "STATE_CHANGED":
            cur.execute(
                """
                UPDATE jobs
                SET status = ?,
                    category = COALESCE(?, category),
                    blueprint = COALESCE(?, blueprint),
                    topic = COALESCE(?, topic),
                    last_error = ?,
                    retry_count = retry_count + ?,
                    updated_at = ?
                WHERE job_id = ?
                """,
                (
                    payload["status"],
                    payload.get("category"),
                    payload.get("blueprint"),
                    payload.get("topic"),
                    payload.get("error"),
                    1 if payload["status"] in ("FAILED_ATTEMPT", "NEEDS_REVIEW") else 0,
                    ts,
                    job_id,
                ),
            )

        elif etype in ("VIDEO_ID_ASSIGNED", "VIDEO_ID_CORRECTED"):
            cur.execute(
                "UPDATE jobs SET video_id = ?, updated_at = ? WHERE job_id = ?",
                (payload["video_id"], ts, job_id),
            )

        elif etype == "QUOTA_CONSUMED":
            cur.execute(
                """
                INSERT INTO quota_ledger (pacific_date, videos_insert_calls, search_list_calls, shared_units)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(pacific_date) DO UPDATE SET
                    videos_insert_calls = videos_insert_calls + excluded.videos_insert_calls,
                    search_list_calls = search_list_calls + excluded.search_list_calls,
                    shared_units = shared_units + excluded.shared_units
                """,
                (
                    p_date,
                    payload.get("videos_insert", 0),
                    payload.get("search_list", 0),
                    payload.get("shared_units", 0),
                ),
            )

        elif etype == "QUOTA_EXHAUSTED":
            cur.execute(
                """
                INSERT INTO quota_ledger (pacific_date, quota_exhausted)
                VALUES (?, 1)
                ON CONFLICT(pacific_date) DO UPDATE SET quota_exhausted = 1
                """,
                (p_date,),
            )

        elif etype == "BROLL_USED":
            cur.execute(
                """
                INSERT INTO broll_history (asset_id, sha256, dhash, job_id, used_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    payload.get("asset_id"),
                    payload.get("sha256"),
                    payload.get("dhash"),
                    job_id,
                    ts,
                ),
            )

        elif etype == "TOPIC_RECORDED":
            cur.execute(
                """
                INSERT OR REPLACE INTO topic_history
                (job_id, category, topic, embedding_model, embedding_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    payload.get("category"),
                    payload.get("topic"),
                    payload.get("embedding_model", ""),
                    json.dumps(payload.get("embedding", [])),
                    ts,
                ),
            )

        elif etype == "CIRCUIT_BREAKER_TRIPPED":
            cur.execute(
                """
                INSERT OR REPLACE INTO system_flags (flag_key, flag_value, updated_at)
                VALUES ('circuit_breaker_paused', 'true', ?)
                """,
                (ts,),
            )

        elif etype == "CIRCUIT_BREAKER_RESET":
            cur.execute(
                """
                INSERT OR REPLACE INTO system_flags (flag_key, flag_value, updated_at)
                VALUES ('circuit_breaker_paused', 'false', ?)
                """,
                (ts,),
            )

    def is_circuit_breaker_tripped(self) -> bool:
        cur = self.conn.cursor()
        cur.execute(
            "SELECT flag_value FROM system_flags WHERE flag_key = 'circuit_breaker_paused'"
        )
        row = cur.fetchone()
        return bool(row and row["flag_value"] == "true")

    def append_and_push_event(
        self,
        event_type: str,
        job_id: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
        unique_guard_key: Optional[str] = None,
        max_push_retries: int = 6,
    ) -> bool:
        payload = payload or {}
        event_record = {
            "event_id": hashlib.sha256(
                f"{event_type}:{job_id}:{json.dumps(payload, sort_keys=True)}".encode()
            ).hexdigest()[:16],
            "ts": datetime.now(PACIFIC_TZ).isoformat(),
            "pacific_date": pacific_today(),
            "event_type": event_type,
            "job_id": job_id,
            "payload": payload,
        }
        serialized_line = json.dumps(event_record, separators=(",", ":"))
        log_path = current_log_file()

        self._apply_event(event_record)
        self.conn.commit()

        if os.getenv("GITHUB_ACTIONS") != "true":
            with log_path.open("a", encoding="utf-8") as f:
                f.write(serialized_line + "\n")
            return True

        # Jitter reduces simultaneous push collisions across matrix runners
        time.sleep(random.uniform(0.5, 4.0))

        for attempt in range(1, max_push_retries + 1):
            subprocess.run(["git", "pull", "--rebase", "origin", "main"], check=False)

            if log_path.exists():
                remote_text = log_path.read_text(encoding="utf-8")
                if event_record["event_id"] in remote_text:
                    return True
                if unique_guard_key and unique_guard_key in remote_text:
                    return True

            with log_path.open("a", encoding="utf-8") as f:
                f.write(serialized_line + "\n")

            subprocess.run(["git", "add", str(log_path)], check=True)
            subprocess.run(
                ["git", "commit", "-m", f"state({event_type}): {job_id or 'system'}"],
                check=False,
            )
            push_res = subprocess.run(["git", "push", "origin", "main"], check=False)
            if push_res.returncode == 0:
                return True

            subprocess.run(["git", "reset", "--hard", "origin/main"], check=True)
            time.sleep(1.5 * attempt + random.uniform(0.2, 1.5))

        raise RuntimeError(f"Failed to push event {event_type} after {max_push_retries} retries")

    def can_upload_video(self, job_id: str) -> tuple[bool, str]:
        if self.is_circuit_breaker_tripped():
            return False, "Circuit breaker is tripped (3 consecutive failures)"

        cur = self.conn.cursor()
        cur.execute("SELECT status, video_id FROM jobs WHERE job_id = ?", (job_id,))
        job = cur.fetchone()
        if job and (job["video_id"] or job["status"] == "PUBLISHED"):
            return False, f"Idempotency block: job {job_id} already has video_id={job['video_id']}"

        cur.execute("SELECT * FROM quota_ledger WHERE pacific_date = ?", (pacific_today(),))
        q = cur.fetchone()
        if q:
            if q["quota_exhausted"]:
                return False, "Terminal block: QUOTA_EXHAUSTED flagged for today (Pacific)"
            if q["videos_insert_calls"] >= QUOTA_CAPS["videos_insert"]:
                return False, f"Bucket 1 cap reached ({q['videos_insert_calls']}/10)"
            if q["shared_units"] >= QUOTA_CAPS["shared_units_hard"]:
                return False, f"Bucket 3 hard cap reached ({q['shared_units']}/9000)"
        return True, "OK"

    def score_broll_candidate(
        self, sha256: str, dhash: str, hard_window_days: int = 30, soft_window_days: int = 7
    ) -> tuple[bool, float]:
        now = datetime.now(PACIFIC_TZ)
        hard_cutoff = (now - timedelta(days=hard_window_days)).isoformat()
        soft_cutoff = (now - timedelta(days=soft_window_days)).isoformat()

        cur = self.conn.cursor()
        cur.execute(
            "SELECT sha256, dhash, used_at FROM broll_history WHERE used_at >= ?",
            (hard_cutoff,),
        )

        penalty = 0.0
        for row in cur.fetchall():
            if row["sha256"] == sha256:
                return False, 1.0
            if row["dhash"] and dhash:
                dist = hamming_distance(row["dhash"], dhash)
                if dist <= 2:
                    return False, 1.0
                if dist <= 6:
                    if row["used_at"] >= soft_cutoff:
                        return False, 1.0
                    penalty = max(penalty, 0.5)

        return True, penalty

    def is_topic_too_similar(
        self, category: str, candidate_vec: List[float], model_tag: str, days: int = 7
    ) -> bool:
        ceiling = SIMILARITY_CEILINGS.get(category.lower(), 0.78)
        cutoff = (datetime.now(PACIFIC_TZ) - timedelta(days=days)).isoformat()
        cur = self.conn.cursor()
        cur.execute(
            """
            SELECT embedding_json FROM topic_history
            WHERE created_at >= ? AND embedding_model = ?
            """,
            (cutoff, model_tag),
        )
        for row in cur.fetchall():
            past_vec = json.loads(row["embedding_json"])
            if not past_vec or len(past_vec) != len(candidate_vec):
                continue
            dot = sum(a * b for a, b in zip(candidate_vec, past_vec))
            norm_a = sum(a * a for a in candidate_vec) ** 0.5
            norm_b = sum(b * b for b in past_vec) ** 0.5
            if norm_a and norm_b and (dot / (norm_a * norm_b)) > ceiling:
                return True
        return False