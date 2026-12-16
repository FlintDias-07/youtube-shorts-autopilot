import os
from pathlib import Path
from typing import Any, Dict
import yaml
from dotenv import load_dotenv

load_dotenv()

CONFIG_PATH = Path("config.yaml")
PAUSE_SENTINEL_FILE = Path("PAUSE")


def load_config(path: Path = CONFIG_PATH) -> Dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Missing configuration file: {path}")
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def is_pipeline_paused() -> tuple[bool, str]:
    """Checks both the environment variable kill-switch and root PAUSE file."""
    env_flag = os.getenv("PIPELINE_PAUSED", "false").strip().lower()
    if env_flag in ("1", "true", "yes", "on"):
        return True, "PIPELINE_PAUSED environment variable is enabled"
    if PAUSE_SENTINEL_FILE.exists():
        return True, "PAUSE sentinel file exists in repository root"
    return False, "ACTIVE"