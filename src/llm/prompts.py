from typing import Dict, List
from pydantic import BaseModel, Field

BLUEPRINT_GUIDES: Dict[str, str] = {
    "myth_vs_fact": (
        "Structure as a crisp Myth vs. Fact contrast: "
        "1) Open directly with the widespread misconception, "
        "2) Reveal what the evidence actually shows, "
        "3) End with a memorable 1-sentence takeaway."
    ),
    "data_breakdown": (
        "Structure as a sharp Data Breakdown: "
        "1) Lead with the single most surprising number from the source, "
        "2) Explain why that metric matters in plain language, "
        "3) Conclude with what to watch next."
    ),
    "sixty_second_timeline": (
        "Structure as a fast Timeline Progression: "
        "1) State the turning point, "
        "2) Move through 3 quick chronological beats, "
        "3) Close with the present-day impact."
    ),
    "contrarian_hook": (
        "Structure as a Contrarian Hook: "
        "1) Open with a calm counter-intuitive statement grounded in the source, "
        "2) Back it up with 2 concrete facts, "
        "3) Wrap with a thought-provoking question."
    ),
}


class ShortScript(BaseModel):
    title: str = Field(..., max_length=95)
    description: str = Field(..., max_length=1500)
    tags: List[str] = Field(..., min_length=3, max_length=12)
    hook: str
    narration: str = Field(..., description="Spoken script between 70 and 130 words (approx 28-52s)")
    broll_queries: List[str] = Field(..., min_length=3, max_length=6)
    source_claims: List[str] = Field(
        default_factory=list,
        description="Exact factual claims used in narration that trace back to the source summary",
    )
    contains_synthetic_media: bool = True


def pick_next_blueprint(blueprints: List[str], last_blueprint: str | None) -> str:
    pool = [b for b in blueprints if b != last_blueprint] or blueprints
    return pool[0]


def build_script_prompt(
    topic_title: str,
    topic_summary: str,
    source_url: str,
    category_type: str,
    blueprint: str,
) -> str:
    guide = BLUEPRINT_GUIDES.get(blueprint, BLUEPRINT_GUIDES["data_breakdown"])
    return f"""You are writing a concise, factual, original YouTube Short script.

Topic: {topic_title}
Category Type: {category_type}
Source Summary: {topic_summary or "No extra summary provided; stick to conservative, well-established facts only."}
Source URL: {source_url}

Mandatory Blueprint ({blueprint}):
{guide}

Rules:
- Keep narration strictly between 75 and 125 spoken words (~30 to 50 seconds).
- Avoid cliché openers like "Did you know" or "Hey guys".
- Do NOT invent statistics, dates, or quotes absent from the Source Summary.
- Return ONLY valid JSON matching these exact keys:
  {{
    "title": "Punchy title under 90 chars",
    "description": "2-sentence description including source link if available + #Shorts",
    "tags": ["tag1", "tag2", "tag3", "tag4"],
    "hook": "First sentence of the narration",
    "narration": "Full spoken script with natural punctuation",
    "broll_queries": ["specific vertical visual 1", "visual 2", "visual 3", "visual 4"],
    "source_claims": ["Claim 1 grounded in source", "Claim 2 grounded in source"],
    "contains_synthetic_media": true
  }}
"""
