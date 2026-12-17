from src.config import load_config
from src.state.event_store import EventStore
from src.youtube.publisher import build_youtube_credentials
from googleapiclient.discovery import build


def main() -> None:
    config = load_config()
    store = EventStore()
    creds = build_youtube_credentials()
    youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)

    cur = store.conn.cursor()
    cur.execute(
        "SELECT job_id, video_id, category FROM jobs WHERE status = 'PUBLISHED' AND video_id IS NOT NULL"
    )
    published = cur.fetchall()
    if not published:
        print("[ANALYTICS] No published videos yet to sync.")
        return

    video_ids = [r["video_id"] for r in published]
    for i in range(0, len(video_ids), 50):
        batch = video_ids[i : i + 50]
        resp = youtube.videos().list(part="statistics", id=",".join(batch)).execute()
        store.append_and_push_event("QUOTA_CONSUMED", payload={"shared_units": 1})
        for item in resp.get("items", []):
            vid = item["id"]
            stats = item.get("statistics", {})
            print(f"[COHORT] {vid}: views={stats.get('viewCount', 0)}, likes={stats.get('likeCount', 0)}")

    min_samples = int(config["scoring"]["min_cohort_samples"])
    bounds = config["scoring"]["category_weight_bounds"]
    print(
        f"[ANALYTICS] Synced {len(published)} videos. "
        f"Weight updates apply when N >= {min_samples}, clamped to [{bounds['min']}, {bounds['max']}]."
    )


if __name__ == "__main__":
    main()
