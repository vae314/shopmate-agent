"""ShopMate 配置。"""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _path(key: str, default: str) -> Path:
    p = Path(os.getenv(key, default))
    return p if p.is_absolute() else BASE_DIR / p


def _int(key: str, default: int) -> int:
    try:
        return int(os.getenv(key, default))
    except (TypeError, ValueError):
        return default


def _float(key: str, default: float) -> float:
    try:
        return float(os.getenv(key, default))
    except (TypeError, ValueError):
        return default


DATA_DIR = _path("DATA_DIR", "data")
DB_PATH = _path("DB_PATH", "data/shop.db")
TRACE_DIR = _path("TRACE_DIR", "data/traces")
POLICY_YAML = _path("POLICY_YAML", "config/shop.yaml")

BACKEND = os.getenv("BACKEND", "http").strip().lower()
ORDER_API_BASE = os.getenv("ORDER_API_BASE", "http://127.0.0.1:8080").rstrip("/")
ORDER_API_TOKEN = os.getenv("ORDER_API_TOKEN", "")
TOOL_TIMEOUT = _float("TOOL_TIMEOUT", 8.0)
TOOL_RETRY = _int("TOOL_RETRY", 1)

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()
LLM_MODEL_PLANNER = os.getenv("LLM_MODEL_PLANNER", "deepseek-chat")
LLM_MODEL_EXECUTOR = os.getenv("LLM_MODEL_EXECUTOR", "deepseek-chat")
LLM_TIMEOUT = _int("LLM_TIMEOUT", 45)
LLM_ENABLED = bool(LLM_API_KEY)

MAX_STEPS = _int("MAX_STEPS", 8)
MAX_TOOL_CALLS = _int("MAX_TOOL_CALLS", 6)
MAX_TOKENS = _int("MAX_TOKENS", 24000)
HITL_ENABLED = os.getenv("HITL_ENABLED", "true").lower() in ("1", "true", "yes")
CONFIRM_TTL_SECONDS = _int("CONFIRM_TTL_SECONDS", 900)
IDEMPOTENCY_TTL_HOURS = _int("IDEMPOTENCY_TTL_HOURS", 72)


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    TRACE_DIR.mkdir(parents=True, exist_ok=True)
