from typing import List
from pydantic import BaseModel, Field
from src.state.series_registry import DEFAULT_VOICE_POOL, SeriesState


class StoryBeat(BaseModel):
    speaker: str = Field(description="narrator | protagonist | antagonist | supporting")
    text: str = Field(description="Spoken dialogue or narration line (4-14 words, punchy)")
    scene_action: str = Field(
        description="Concrete visual action, expression, camera angle, and lighting (no abstract words)"
    )


class EpisodeScript(BaseModel):
    episode_title: str
    hook_banner: str = Field(description="Persistent top hook title under 9 words")
    beats: List[StoryBeat] = Field(description="6 to 8 fast-paced beats totaling 25-40 seconds")
    cliffhanger_summary: str = Field(description="1-2 sentence handoff for the next episode")
    description: str
    tags: List[str]


class NewSeriesPitch(BaseModel):
    series_title: str
    genre: str
    premise: str
    characters: List[dict] = Field(
        description="3 characters with keys: role, name, appearance (hair, clothes, age)"
    )


def build_new_series_prompt(trend_hint: str = "") -> str:
    return f"""You are a showrunner creating a viral 5-part vertical YouTube Shorts drama series.
Trend inspiration (optional): {trend_hint or "betrayal, secret identity, or high-stakes family/workplace drama"}.

Return ONLY valid JSON matching NewSeriesPitch:
- series_title: catchy binge-worthy hook (under 9 words)
- genre: e.g. "drama", "mystery", "revenge", "thriller"
- premise: 2-sentence conflict that demands 5 cliffhanger episodes
- characters: EXACTLY 3 characters with keys "role" ("protagonist", "antagonist", "supporting"),
  "name", and "appearance" (very specific age, hair color/style, outfit color so AI images stay consistent).
"""


def build_episode_prompt(state: SeriesState) -> str:
    char_lines = "\n".join(
        f"- {c['role'].upper()} ({c['name']}): {c['appearance']}"
        for c in state.characters
    )
    prev = (
        f"Previous episode ended on: {state.last_cliffhanger}"
        if state.last_cliffhanger
        else "This is Episode 1. Start IN THE MIDDLE of the confrontation—zero slow intro."
    )
    is_finale = state.episode_number == state.max_episodes
    ending_rule = (
        "This is the FINAL episode—deliver a satisfying twist/resolution."
        if is_finale
        else "End on a sharp emotional cliffhanger that makes viewers click Episode "
        + str(state.episode_number + 1)
        + "."
    )

    return f"""Write Episode {state.episode_number} of {state.max_episodes} for the vertical Shorts drama:
Series Title: {state.series_title}
Genre: {state.genre}
Premise: {state.premise}
{prev}

Fixed Characters:
{char_lines}

Rules:
1. Return ONLY valid JSON matching EpisodeScript.
2. Write 6 to 8 short, snappy beats (alternate between narrator bridges and character dialogue).
3. Each beat's "text" must be 4–14 words—conversational, emotional, zero filler.
4. Each beat's "scene_action" must describe the exact camera shot (close-up, over-the-shoulder, wide shot), facial expression, and lighting.
5. {ending_rule}
"""


def resolve_voice(state: SeriesState, speaker: str) -> str:
    role = speaker.strip().lower()
    for c in state.characters:
        if c.get("role", "").lower() == role and c.get("voice_id"):
            return c["voice_id"]
    return DEFAULT_VOICE_POOL.get(role, DEFAULT_VOICE_POOL["narrator"])
