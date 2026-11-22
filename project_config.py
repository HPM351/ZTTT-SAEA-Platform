"""Local configuration shared by the web service and its workers."""
import json
import os
from pathlib import Path

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parent
ENV_FILE = PROJECT_ROOT / ".env"
load_dotenv(ENV_FILE, override=False, interpolate=False)


def read_llm_config(config_path=None):
    """Keep the endpoint, model and credential from the same configuration source."""
    config_path = config_path or os.getenv("HPM_LLM_CONFIG")
    if not config_path and os.getenv("LLM_API_KEY"):
        return {
            "api_key": os.environ["LLM_API_KEY"],
            "base_url": os.getenv("LLM_BASE_URL") or "https://api.openai.com/v1",
            "model": os.getenv("LLM_MODEL") or "gpt-4o-mini",
        }
    path = Path(config_path).expanduser() if config_path else Path.home() / ".hpm_llm.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if isinstance(config, dict) and config.get("api_key") and config.get("base_url"):
        return config
    return None
