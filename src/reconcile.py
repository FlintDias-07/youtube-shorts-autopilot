import sys
from src.config import load_config
from src.state.event_store import EventStore, pacific_today
from src.youtube.publisher import OAuthTokenInvalidError, build_youtube_credentials


def main() -> None:
    config = load_config()
    store = EventStore()
    today = pacific_today()

    # 1. Daily OAuth Refresh Token Health Check
    try:
        build_youtube_credentials()
        print("[OK] YouTube OAuth refresh token is valid.")
    except OAuthTokenInvalidError as exc:
        print(f"[ALERT] OAuth token invalid: {exc}")
        sys.exit(1)

    # 2. Check 3-Strike Circuit Breaker
    limit = int(config["resilience"]["circuit_breaker_consecutive_failures"])
    cur = store.conn.cursor()
    cur.execute(
        """
        SELECT status FROM jobs
        ORDER BY updated_at DESC LIMIT ?
        """,
        (limit,),
    )
    recent = [row["status"] for row in cur.fetchall()]
    if len(recent) == limit and all(s in ("NEEDS_REVIEW", "FAILED_ATTEMPT") for s in recent):
        if not store.is_circuit_breaker_tripped():
            store.append_and_push_event(
                "CIRCUIT_BREAKER_TRIPPED",
                payload={"reason": f"{limit} consecutive failures detected on {today}"},
            )
            print(f"[CIRCUIT_BREAKER] Tripped after {limit} consecutive failures.")
            sys.exit(1)

    # 3. Report Today's Slot Coverage
    expected_slots = int(config["project"]["daily_slots"])
    cur.execute(
        "SELECT job_id, status, video_id FROM jobs WHERE slot_date = ? ORDER BY slot_index",
        (today,),
    )
    rows = cur.fetchall()
    print(f"[RECONCILE] Date {today}: {len(rows)}/{expected_slots} slots recorded.")
    for row in rows:
        print(f"  - {row['job_id']}: {row['status']} (video_id={row['video_id']})")


if __name__ == "__main__":
    main()
