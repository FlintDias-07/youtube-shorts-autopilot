import json
from typing import List, Optional
from pydantic import BaseModel, Field


class ShortScript(BaseModel):
    title: str = Field(description="Catchy YouTube Shorts title under 70 characters")
    hook: str = Field(description="Opening 3-second spoken hook under 12 words")
    narration: str = Field(
        description="Full spoken script (80-120 words, 30-45 seconds), conversational and punchy"
    )
    description: str = Field(description="Short 1-2 sentence YouTube description with relevant hashtags")
    tags: List[str] = Field(description="5-8 relevant lowercase tags")
    broll_queries: List[str] = Field(
        description="EXACTLY 7 concrete, filmable 2-3 word stock video queries"
    )
    contains_synthetic_media: bool = Field(default=True)


CATEGORY_ANGLES = {
    "gaming": (
        "Focus on why gamers care: unexpected updates, hidden details, "
        "record-breaking moments, or a bold hot take."
    ),
    "technology": (
        "Focus on the real-world impact for everyday users: what changed, "
        "why it matters right now, or a surprising downside."
    ),
    "indian_movies": (
        "Focus on audience buzz, box-office surprise, casting twist, "
        "or why people are loving/debating this release."
    ),
    "sports": (
        "Focus on the turning point, underdog moment, shocking stat, "
        "or rivalry drama—not just a dry scoreboard readout."
    ),
    "politics_reforms": (
        "Stay neutral and factual. Explain clearly in plain language "
        "how this rule, policy, or decision affects ordinary citizens."
    ),
}


def pick_next_blueprint(
    blueprints: List[str], last_blueprint: Optional[str] = None
) -> str:
    """Rotates cleanly through narrative blueprints so consecutive Shorts never feel identical."""
    if not blueprints:
        return "hook_fact_takeaway"
    if last_blueprint not in blueprints:
        return blueprints[0]
    next_idx = (blueprints.index(last_blueprint) + 1) % len(blueprints)
    return blueprints[next_idx]


def build_script_prompt(
    topic_title: str,
    topic_summary: str,
    source_url: str,
    category_type: str,
    blueprint: str,
) -> str:
    angle = CATEGORY_ANGLES.get(
        category_type,
        "Explain what happened and why people are talking about it in a warm, engaging way.",
    )
    schema_json = json.dumps(ShortScript.model_json_schema(), indent=2)

    return f"""You are a top YouTube Shorts storyteller. Turn the news story below into a 30–45 second script that feels human, interesting, and genuinely worth watching.

Category: {category_type}
Storytelling Angle: {angle}
Style Blueprint: {blueprint}
Source Title: {topic_title}
Source Summary: {topic_summary}
Source URL: {source_url}

STRICT RULES:
1. ZERO META-LANGUAGE: Never mention "Google Trends", "RSS feed", "search queries", "according to this article", or "this source". Tell the story directly to the viewer.
2. 3-SECOND HOOK: Start with a single punchy sentence under 12 words that states a surprising fact, contradiction, or clear payoff. No "Hey guys" or slow intros.
3. ONE CLEAR STORY: Do not read a dry headline list. Give 2–3 concrete facts in plain, conversational English with short active sentences (80–120 words total).
4. ENGAGING ENDING: End with a sharp takeaway or a brief debate/opinion question that encourages viewers to comment (e.g., "Would you agree with this move?").
5. LITERAL B-ROLL QUERIES: Output EXACTLY 7 items in `broll_queries`. Each MUST be 2–3 concrete, filmable physical nouns (e.g., "gaming controller neon", "cinema audience dark", "cricket stadium crowd", "smartphone screen hands"). Never use abstract words like "innovation", "controversy", or "growth".
6. FACTUALITY: Only use facts supported by the Source Summary above. Do not invent quotes or numbers.
7. OUTPUT FORMAT: Return ONLY valid JSON matching this schema (no markdown fences, no extra prose):
{schema_json}
"""
