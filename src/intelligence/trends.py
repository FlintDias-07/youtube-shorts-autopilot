import time
from dataclasses import dataclass, field
from typing import List
import feedparser
import requests

USER_AGENT = "youtube-shorts-autopilot/3.2 (open-source automation)"
GOOGLE_TRENDS_RSS = "https://trends.google.com/trending/rss?geo=IN"
DEFAULT_SUBREDDITS = ["technology", "science", "todayilearned", "worldnews"]


@dataclass
class TrendCandidate:
    title: str
    source: str
    summary: str = ""
    url: str = ""
    raw_velocity: float = 0.5  # Normalized later to [0.0, 1.0]
    published_ts: float = field(default_factory=time.time)


def fetch_google_trends_rss(geo: str = "IN", limit: int = 15) -> List[TrendCandidate]:
    url = f"https://trends.google.com/trending/rss?geo={geo}"
    candidates: List[TrendCandidate] = []
    try:
        resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=12)
        resp.raise_for_status()
        feed = feedparser.parse(resp.content)
        for entry in feed.entries[:limit]:
            traffic_raw = entry.get("ht_approx_traffic", "1000+")
            digits = "".join(ch for ch in str(traffic_raw) if ch.isdigit())
            approx_vol = float(digits) if digits else 1000.0
            # Soft log-like scaling into 0..1 band
            velocity = min(1.0, max(0.1, approx_vol / 100_000.0))

            published_ts = time.time()
            if getattr(entry, "published_parsed", None):
                published_ts = time.mktime(entry.published_parsed)

            candidates.append(
                TrendCandidate(
                    title=entry.get("title", "").strip(),
                    source="google_trends_rss",
                    summary=entry.get("summary", "").strip(),
                    url=entry.get("link", "").strip(),
                    raw_velocity=velocity,
                    published_ts=published_ts,
                )
            )
    except Exception as exc:
        print(f"[WARN] Google Trends RSS fetch failed: {exc}")
    return [c for c in candidates if c.title]


def fetch_reddit_hot(subreddits: List[str] | None = None, limit_per_sub: int = 6) -> List[TrendCandidate]:
    subs = subreddits or DEFAULT_SUBREDDITS
    candidates: List[TrendCandidate] = []
    for sub in subs:
        url = f"https://www.reddit.com/r/{sub}/hot.json?limit={limit_per_sub}"
        try:
            resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=12)
            resp.raise_for_status()
            children = resp.json().get("data", {}).get("children", [])
            for item in children:
                data = item.get("data", {})
                if data.get("stickied") or data.get("over_18"):
                    continue
                score = float(data.get("score", 0))
                comments = float(data.get("num_comments", 0))
                velocity = min(1.0, max(0.1, (score + comments * 2.0) / 10_000.0))
                selftext = (data.get("selftext") or "").strip()[:400]
                candidates.append(
                    TrendCandidate(
                        title=data.get("title", "").strip(),
                        source=f"reddit:r/{sub}",
                        summary=selftext,
                        url=f"https://www.reddit.com{data.get('permalink', '')}",
                        raw_velocity=velocity,
                        published_ts=float(data.get("created_utc", time.time())),
                    )
                )
        except Exception as exc:
            print(f"[WARN] Reddit r/{sub} fetch failed: {exc}")
    return [c for c in candidates if c.title]


def collect_all_trends(geo: str = "IN") -> List[TrendCandidate]:
    """Aggregates free public trend feeds without burning YouTube search quota."""
    return fetch_google_trends_rss(geo=geo) + fetch_reddit_hot()
