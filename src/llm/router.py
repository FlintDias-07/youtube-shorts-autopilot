import json
import os
import re
from typing import Any, Optional, Tuple, Type
from google import genai
from openai import OpenAI
from pydantic import BaseModel
from tenacity import retry, stop_after_attempt, wait_exponential

from src.llm.prompts import ShortScript


def _extract_json_block(raw_text: str) -> str:
    text = raw_text.strip()
    match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL)
    return match.group(1) if match else text


@retry(stop=stop_after_attempt(2), wait=wait_exponential(multiplier=1, min=2, max=8), reraise=True)
def _call_gemini(prompt: str, model: str) -> str:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise ValueError("GEMINI_API_KEY is not set.")
    client = genai.Client(api_key=api_key)
    resp = client.models.generate_content(model=model, contents=prompt)
    if not resp.text:
        raise RuntimeError("Gemini returned an empty response.")
    return resp.text


@retry(stop=stop_after_attempt(2), wait=wait_exponential(multiplier=1, min=2, max=8), reraise=True)
def _call_groq(prompt: str, model: str) -> str:
    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        raise ValueError("GROQ_API_KEY is not set.")
    client = OpenAI(api_key=api_key, base_url="https://api.groq.com/openai/v1")
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": "Return only valid JSON matching the requested schema."},
            {"role": "user", "content": prompt},
        ],
        temperature=0.6,
        timeout=30,
    )
    content = resp.choices[0].message.content
    if not content:
        raise RuntimeError("Groq returned an empty response.")
    return content


def generate_script_with_failover(
    prompt: str,
    schema_cls: Optional[Type[BaseModel]] = None,
) -> Tuple[Any, str, str]:
    """
    Routes structured script generation to Primary LLM -> Fallback LLM.
    Accepts an optional Pydantic schema_cls (defaults to ShortScript) so both
    Trending News and AI Drama episodes can reuse the same failover router.
    Returns (validated_object, provider_used, model_used).
    """
    target_schema = schema_cls or ShortScript

    primary_provider = os.getenv("PRIMARY_LLM_PROVIDER", "gemini").strip().lower()
    primary_model = os.getenv("PRIMARY_LLM_MODEL", "gemini-3.5-flash-lite").strip()
    fallback_provider = os.getenv("FALLBACK_LLM_PROVIDER", "groq").strip().lower()
    fallback_model = os.getenv("FALLBACK_LLM_MODEL", "llama-3.3-70b-versatile").strip()

    attempts = [
        (primary_provider, primary_model),
        (fallback_provider, fallback_model),
    ]

    errors = []
    for provider, model in attempts:
        try:
            raw = _call_gemini(prompt, model) if provider == "gemini" else _call_groq(prompt, model)
            parsed = json.loads(_extract_json_block(raw))
            validated = target_schema.model_validate(parsed)
            return validated, provider, model
        except Exception as exc:
            errors.append(f"{provider}/{model}: {exc}")
            print(f"[WARN] LLM attempt failed ({provider}/{model}): {exc}")

    raise RuntimeError(f"All LLM providers failed: {' | '.join(errors)}")
