import json
import os
import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from datetime import datetime
from pathlib import Path
from typing import Any, List, Optional, Tuple, Type
from zoneinfo import ZoneInfo

from google import genai
from openai import OpenAI
from pydantic import BaseModel
from tenacity import retry, stop_after_attempt, wait_exponential

from src.llm.prompts import ShortScript

ROTATION_STATE_PATH = Path("state/llm_rotation.json")

DEFAULT_GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
]

DEFAULT_OPENROUTER_MODELS = [
    "google/gemma-4-31b-it:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "z-ai/glm-5.3:free",
    "google/gemma-4-26b-a4b-it:free",
    "liquid/lfm-3-1.7b:free",
]


def _extract_json_block(raw_text: str) -> str:
    text = raw_text.strip()
    match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL)
    return match.group(1) if match else text


def _get_gemini_pool() -> List[str]:
    env_pool = os.getenv("GEMINI_ROUND_ROBIN_MODELS", "").strip()
    if env_pool:
        models = [m.strip() for m in env_pool.split(",") if m.strip()]
        if models:
            return models
    return DEFAULT_GEMINI_MODELS


def _load_rotation_index(pool_size: int) -> int:
    if ROTATION_STATE_PATH.exists():
        try:
            data = json.loads(ROTATION_STATE_PATH.read_text(encoding="utf-8"))
            idx = int(data.get("next_index", 0))
            return idx % pool_size
        except Exception:
            pass
    # Deterministic fallback when state file isn't present yet
    now = datetime.now(ZoneInfo("Asia/Kolkata"))
    slot_raw = os.getenv("MANUAL_SLOT_INDEX", "").strip()
    slot_idx = int(slot_raw) if slot_raw.isdigit() else 1
    return (now.timetuple().tm_yday + slot_idx) % pool_size


def _save_rotation_index(next_idx: int, last_model: str) -> None:
    try:
        ROTATION_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        ROTATION_STATE_PATH.write_text(
            json.dumps(
                {
                    "next_index": next_idx,
                    "last_model": last_model,
                    "updated_at": datetime.now(ZoneInfo("UTC")).isoformat(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception as exc:
        print(f"[WARN] Could not save LLM rotation state: {exc}", flush=True)


def _get_rotated_gemini_models() -> Tuple[List[str], int]:
    pool = _get_gemini_pool()
    start = _load_rotation_index(len(pool))
    return pool[start:] + pool[:start], start


def _call_gemini_sync(prompt: str, model: str) -> str:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise ValueError("GEMINI_API_KEY is not set.")
    client = genai.Client(api_key=api_key)
    resp = client.models.generate_content(model=model, contents=prompt)
    if not resp.text:
        raise RuntimeError("Gemini returned an empty response.")
    return resp.text


@retry(stop=stop_after_attempt(2), wait=wait_exponential(multiplier=1, min=2, max=8), reraise=True)
def _call_gemini(prompt: str, model: str) -> str:
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(_call_gemini_sync, prompt, model)
        try:
            return future.result(timeout=30)
        except FuturesTimeoutError:
            raise TimeoutError(f"Gemini model {model} timed out after 30s")


@retry(stop=stop_after_attempt(2), wait=wait_exponential(multiplier=1, min=2, max=8), reraise=True)
def _call_openrouter(prompt: str, model: str) -> str:
    api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        raise ValueError("OPENROUTER_API_KEY is not set.")
    client = OpenAI(api_key=api_key, base_url="https://openrouter.ai/api/v1")
    kwargs = {
        "model": model,
        "messages": [
            {"role": "system", "content": "Return only valid JSON matching the requested schema."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.6,
        "timeout": 30,
    }
    if model != "openrouter/free":
        kwargs["extra_body"] = {
            "models": [m for m in DEFAULT_OPENROUTER_MODELS if m != model][:3]
        }
    resp = client.chat.completions.create(**kwargs)
    content = resp.choices[0].message.content
    if not content:
        raise RuntimeError("OpenRouter returned an empty response.")
    return content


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
    Routes structured script generation through:
      1. Gemini round-robin pool
      2. OpenRouter fallback (uses openrouter/free by default, or server-side :free fallback list)
      3. Groq fallback (if GROQ_API_KEY is set)
    Accepts an optional Pydantic schema_cls (defaults to ShortScript).
    Returns (validated_object, provider_used, model_used).
    """
    target_schema = schema_cls or ShortScript

    rotated_gemini, start_idx = _get_rotated_gemini_models()
    attempts: List[Tuple[str, str]] = [("gemini", m) for m in rotated_gemini]

    openrouter_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if openrouter_key:
        openrouter_model = os.getenv("OPENROUTER_MODEL", "openrouter/free").strip()
        attempts.append(("openrouter", openrouter_model))

    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    if groq_key:
        fallback_model = os.getenv("FALLBACK_LLM_MODEL", "llama-3.3-70b-versatile").strip()
        attempts.append(("groq", fallback_model))

    errors: List[str] = []
    for offset, (provider, model) in enumerate(attempts):
        print(f"[LLM] Trying {provider}/{model}...", flush=True)
        try:
            if provider == "gemini":
                raw = _call_gemini(prompt, model)
            elif provider == "openrouter":
                raw = _call_openrouter(prompt, model)
            else:
                raw = _call_groq(prompt, model)

            parsed = json.loads(_extract_json_block(raw))
            validated = target_schema.model_validate(parsed)

            # Advance round-robin pointer for the next run
            pool_size = len(rotated_gemini)
            next_idx = (start_idx + (offset if provider == "gemini" else 0) + 1) % pool_size
            _save_rotation_index(next_idx, f"{provider}/{model}")

            return validated, provider, model
        except Exception as exc:
            errors.append(f"{provider}/{model}: {exc}")
            print(f"[WARN] LLM attempt failed ({provider}/{model}): {exc}", flush=True)

    raise RuntimeError(f"All LLM providers failed: {' | '.join(errors)}")
