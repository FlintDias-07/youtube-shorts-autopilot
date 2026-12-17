import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from fastembed import TextEmbedding

from src.intelligence.trends import TrendCandidate
from src.state.event_store import EventStore

EMBEDDING_MODEL_NAME = "BAAI/bge-small-en-v1.5"
EMBEDDING_MODEL_TAG = "BAAI/bge-small-en-v1.5@v1"

_EMBEDDER: Optional[TextEmbedding] = None


def get_embedder() -> TextEmbedding:
    global _EMBEDDER
    if _EMBEDDER is None:
        _EMBEDDER = TextEmbedding(model_name=EMBEDDING_MODEL_NAME)
    return _EMBEDDER


def embed_text(text: str) -> List[float]:
    vec = next(get_embedder().embed([text]))
    return [float(x) for x in vec]


@dataclass
class SelectedTopic:
    candidate: TrendCandidate
    category_name: str
    category_type: str
    score: float
    is_exploration: bool
    embedding: List[float]
    embedding_model_tag: str


def _get_last_category(store: EventStore) -> Optional[str]:
    cur = store.conn.cursor()
    cur.execute(
        """
        SELECT category FROM jobs
        WHERE category IS NOT NULL AND category != ''
        ORDER BY updated_at DESC LIMIT 1
        """
    )
    row = cur.fetchone()
    return row["category"] if row else None


def choose_category(
    config: Dict[str, Any],
    store: EventStore,
    slot_index: int,
) -> Tuple[Dict[str, Any], bool]:
    """
    Applies hard category rotation (no back-to-back repeat) and epsilon-greedy
    exploration (slot 5 / 20% daily slots pick the least-recently-used category).
    """
    categories: List[Dict[str, Any]] = config["scoring"]["categories"]
    last_cat = _get_last_category(store)

    pool = [c for c in categories if c["name"] != last_cat] or categories
    is_exploration = slot_index == config["project"]["daily_slots"]

    if is_exploration:
        cur = store.conn.cursor()
        counts = {}
        for c in pool:
            cur.execute("SELECT COUNT(*) as cnt FROM jobs WHERE category = ?", (c["name"],))
            counts[c["name"]] = cur.fetchone()["cnt"]
        chosen = min(pool, key=lambda c: counts[c["name"]])
        return chosen, True

    chosen = max(pool, key=lambda c: float(c.get("weight", 0.33)))
    return chosen, False


def score_and_select_topic(
    candidates: List[TrendCandidate],
    config: Dict[str, Any],
    store: EventStore,
    slot_index: int,
) -> Optional[SelectedTopic]:
    """
    Scores candidates using:
      Score = w_v * V + w_r * R + w_n * N + w_f * F
    Rejects any topic exceeding the category-aware cosine similarity ceiling
    against vectors tagged with the exact same pinned embedding model.
    """
    if not candidates:
        return None

    weights = config["scoring"]["weights"]
    dedup_cfg = config["deduplication"]
    model_tag = dedup_cfg.get("embedding_model_tag", EMBEDDING_MODEL_TAG)
    lookback = int(dedup_cfg.get("lookback_days_similarity", 7))

    cat_cfg, is_exploration = choose_category(config, store, slot_index)
    cat_name = cat_cfg["name"]
    cat_type = cat_cfg["type"]
    keywords = [k.lower() for k in cat_cfg.get("keywords", [])]
    now = time.time()

    scored: List[Tuple[float, TrendCandidate]] = []
    for cand in candidates:
        # Context quality gate: skip bare names or thin headlines with no story context
        if len((cand.summary or "").strip()) < 80:
            continue

        text_lower = f"{cand.title} {cand.summary}".lower()
        hits = sum(1 for kw in keywords if kw in text_lower)
        relevance = min(1.0, 0.25 + 0.25 * hits)
        niche_fit = 0.85 if hits > 0 else 0.40
        age_hours = max(0.0, (now - cand.published_ts) / 3600.0)
        freshness = max(0.05, 1.0 - (age_hours / 48.0))
        velocity = min(1.0, max(0.05, cand.raw_velocity))

        total = (
            weights["velocity"] * velocity
            + weights["relevance"] * relevance
            + weights["niche_fit"] * niche_fit
            + weights["freshness"] * freshness
        )
        scored.append((total, cand))

    scored.sort(key=lambda x: x[0], reverse=True)

    for score_val, cand in scored[:12]:
        vec = embed_text(f"{cand.title}. {cand.summary[:200]}")
        if store.is_topic_too_similar(cat_type, vec, model_tag=model_tag, days=lookback):
            continue
        return SelectedTopic(
            candidate=cand,
            category_name=cat_name,
            category_type=cat_type,
            score=round(score_val, 4),
            is_exploration=is_exploration,
            embedding=vec,
            embedding_model_tag=model_tag,
        )

    return None
