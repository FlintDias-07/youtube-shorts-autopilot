import re
from typing import List, Tuple
from src.llm.prompts import ShortScript

BANNED_CLICHES = (
    "did you know that",
    "hey guys welcome back",
    "in today's video we will",
    "before we start don't forget",
)


def _word_ngrams(text: str, n: int = 3) -> set[str]:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    if len(tokens) < n:
        return set()
    return {" ".join(tokens[i : i + n]) for i in range(len(tokens) - n + 1)}


def check_structural_variance(
    narration: str,
    recent_hooks: List[str],
) -> Tuple[bool, str]:
    lower = narration.strip().lower()
    for cliche in BANNED_CLICHES:
        if lower.startswith(cliche):
            return False, f"Rejected cliché opener: '{cliche}'"

    candidate_grams = _word_ngrams(narration[:140], n=3)
    for past in recent_hooks:
        past_grams = _word_ngrams(past[:140], n=3)
        if not candidate_grams or not past_grams:
            continue
        overlap = len(candidate_grams & past_grams) / max(1, len(candidate_grams))
        if overlap > 0.60:
            return False, f"Opening phrasing too similar to recent Short ({overlap:.0%} 3-gram overlap)"
    return True, "OK"


def check_source_grounding(
    script: ShortScript,
    source_summary: str,
    category_type: str,
) -> Tuple[bool, str]:
    """
    For news/trending Shorts, verifies that numbers appearing in narration also appear
    in the source summary (reduces hallucinated stats/dates).
    """
    if category_type not in ("news", "trending") or not source_summary.strip():
        return True, "OK"

    source_nums = set(re.findall(r"\b\d+(?:\.\d+)?\b", source_summary))
    narration_nums = set(re.findall(r"\b\d+(?:\.\d+)?\b", script.narration))
    ungrounded = {n for n in narration_nums if int(float(n)) > 10} - source_nums
    if ungrounded:
        return False, f"Ungrounded numbers in news script not found in source: {sorted(ungrounded)}"
    return True, "OK"


def run_policy_gate(
    script: ShortScript,
    source_summary: str,
    category_type: str,
    recent_hooks: List[str],
    broll_attributions: List[str],
) -> Tuple[bool, str]:
    """
    4-Layer Policy & Quality Gate:
    1. Structural/n-gram variance
    2. Source-grounded factuality
    3. Visual asset attribution presence
    4. Synthetic-media disclosure flag
    """
    ok, msg = check_structural_variance(script.narration, recent_hooks)
    if not ok:
        return False, f"Layer 1 (Variance): {msg}"

    ok, msg = check_source_grounding(script, source_summary, category_type)
    if not ok:
        return False, f"Layer 2 (Factuality): {msg}"

    if not broll_attributions:
        return False, "Layer 3 (Visuals): Missing B-roll asset attribution metadata"

    if not isinstance(script.contains_synthetic_media, bool):
        return False, "Layer 4 (Disclosure): Missing contains_synthetic_media flag"

    return True, "PASS"
