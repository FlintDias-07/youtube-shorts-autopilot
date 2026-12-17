import re
import time
from dataclasses import dataclass, field
from html import unescape
from typing import Dict, List
import feedparser
import requests

USER_AGENT = "youtube-shorts-autopilot/3.2 (open-source automation)"
GOOGLE_TRENDS_RSS = "https://trends.google.com/trending/rss?geo=IN"

CATEGORY_FEEDS: Dict[str, List[str]] = {
    "gaming": [
        "https://news.google.com/rss/search?q=video+games+OR+esports+OR+PlayStation+OR+Xbox+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
        "https://news.google.com/rss/search?q=Steam+OR+Nintendo+OR+GTA+OR+Valorant+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
    ],
    "technology": [
        "https://news.google.com/rss/search?q=artificial+intelligence+OR+smartphone+OR+tech+launch+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
        "https://news.google.com/rss/search?q=Apple+OR+Google+OR+Nvidia+OR+OpenAI+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
    ],
    "indian_movies": [
        "https://news.google.com/rss/search?q=Bollywood+OR+Indian+cinema+OR+box+office+OR+OTT+release+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
        "https://news.google.com/rss/search?q=South+Indian+movie+OR+trailer+release+India+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
    ],
    "sports": [
        "https://news.google.com/rss/search?q=cricket+OR+IPL+OR+Team+India+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
        "https://news.google.com/rss/search?q=football+OR+F1+OR+badminton+India+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
    ],
    "politics_reforms": [
        "https://news.google.com/rss/search?q=India+policy+OR+parliament+OR+government+reform+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
        "https://news.google.com/rss/search?q=RBI+OR+Supreme+Court+India+OR+budget+reform+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
    ],
}

_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _clean_text(raw: str, max_len: int = 450) -> str:
    """Strips HTML tags and collapses whitespace from RSS summaries."""
    if not raw:
        return ""
    text = unescape(_HTML_TAG_RE.sub(" ", raw))
    text = " ".join(text.split())
    return text[:max_len].strip()


@dataclass
class TrendCandidate:
    title: str
    source: str
    summary: str = ""
    url: str = ""
    raw_velocity: float = 0.5  # Normalized later to [0.0, 1.0]
    published_ts: float = field(default_factory=time.time)
    category: str = ""  # Optional hint when pulled from CATEGORY_FEEDS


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
            velocity = min(1.0, max(0.1, approx_vol / 100_000.0))

            published_ts = time.time()
            if getattr(entry, "published_parsed", None):
                published_ts = time.mktime(entry.published_parsed)

            candidates.append(
                TrendCandidate(
                    title=entry.get("title", "").strip(),
                    source="google_trends_rss",
                    summary=_clean_text(entry.get("summary", "")),
                    url=entry.get("link", "").strip(),
                    raw_velocity=velocity,
                    published_ts=published_ts,
                )
            )
    except Exception as exc:
        print(f"[WARN] Google Trends RSS fetch failed: {exc}")
    return [c for c in candidates if c.title]


def fetch_category_news_rss(
    category_feeds: Dict[str, List[str]] | None = None,
    limit_per_feed: int = 6,
) -> List[TrendCandidate]:
    """Fetches story-rich Google News RSS items grouped by category."""
    feeds_map = category_feeds or CATEGORY_FEEDS
    candidates: List[TrendCandidate] = []

    for category, urls in feeds_map.items():
        for url in urls:
            try:
                resp = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=12)
                resp.raise_for_status()
                feed = feedparser.parse(resp.content)
                for idx, entry in enumerate(feed.entries[:limit_per_feed]):
                    title = _clean_text(entry.get("title", ""), max_len=180)
                    summary = _clean_text(
                        entry.get("summary", "") or entry.get("description", ""),
                        max_len=450,
                    )
                    published_ts = time.time()
                    if getattr(entry, "published_parsed", None):
                        published_ts = time.mktime(entry.published_parsed)

                    # Higher rank in feed gets a slightly higher base velocity
                    velocity = max(0.25, 0.9 - idx * 0.08)

                    candidates.append(
                        TrendCandidate(
                            title=title,
                            source=f"rss:{category}",
                            summary=summary,
                            url=entry.get("link", "").strip(),
                            raw_velocity=velocity,
                            published_ts=published_ts,
                            category=category,
                        )
                    )
            except Exception as exc:
                print(f"[WARN] Category RSS ({category}) fetch failed for {url}: {exc}")

    return [c for c in candidates if c.title]


def collect_all_trends(geo: str = "IN") -> List[TrendCandidate]:
    """Aggregates category Google News RSS and Google Trends RSS without burning YouTube quota."""
    raw = fetch_category_news_rss() + fetch_google_trends_rss(geo=geo)
    # Deduplicate by lowercased title while preserving order
    seen = set()
    deduped: List[TrendCandidate] = []
    for item in raw:
        key = item.title.lower().strip()
        if key and key not in seen:
            seen.add(key)
            deduped.append(item)
    return deduped
