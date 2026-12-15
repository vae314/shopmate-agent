"""幂等：以 user_id + tool + 参数哈希为键，重复请求返回首次结果。

为什么必须有：模型完全可能对着同一单连续发起两次退款，
而退款是不可逆的。幂等键是最后一道闸。
"""
import datetime as dt
import hashlib
import json
import sqlite3
from typing import Any, Dict, Optional

from .. import settings

_SCHEMA = """
CREATE TABLE IF NOT EXISTS idempotency (
    key TEXT PRIMARY KEY,
    tool TEXT,
    session_id TEXT,
    result_json TEXT,
    created_at TEXT
)
"""


def _conn() -> sqlite3.Connection:
    settings.ensure_dirs()
    conn = sqlite3.connect(str(settings.DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def make_key(user_id: str, tool: str, args: Dict[str, Any]) -> str:
    payload = json.dumps({"u": user_id, "t": tool, "a": args}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def lookup(key: str) -> Optional[Dict[str, Any]]:
    with _conn() as conn:
        row = conn.execute("SELECT * FROM idempotency WHERE key = ?", (key,)).fetchone()
    if not row:
        return None
    created = dt.datetime.fromisoformat(row["created_at"])
    if dt.datetime.now() - created > dt.timedelta(hours=settings.IDEMPOTENCY_TTL_HOURS):
        return None
    return json.loads(row["result_json"])


def save(key: str, tool: str, session_id: str, result: Dict[str, Any]) -> None:
    with _conn() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO idempotency (key, tool, session_id, result_json, created_at) "
            "VALUES (?,?,?,?,?)",
            (key, tool, session_id, json.dumps(result, ensure_ascii=False, default=str),
             dt.datetime.now().isoformat(timespec="seconds")),
        )
