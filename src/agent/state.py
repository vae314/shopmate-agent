"""三层 State。

会话层：messages、短期上下文，随会话走；
任务层：intent、slots、已采信的工具结果、待确认动作、预算，落 SQLite；
业务层：店铺政策与用户身份，长期有效。
"""
import datetime as dt
import json
import sqlite3
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from .. import settings

STATUS = ("active", "done", "awaiting_confirm", "handoff", "failed")
PENDING_STATUS = ("pending", "approved", "rejected", "executed", "failed", "expired")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    state_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""


@dataclass
class PendingAction:
    action_id: str
    tool: str
    args: Dict[str, Any]
    preview: str
    created_at: str
    expires_at: str
    status: str = "pending"
    result: Optional[Dict[str, Any]] = None

    def expired(self) -> bool:
        try:
            return dt.datetime.now() > dt.datetime.fromisoformat(self.expires_at)
        except ValueError:
            return True

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Session:
    session_id: str
    user_id: str
    messages: List[Dict[str, str]] = field(default_factory=list)
    intent: str = ""
    goal: str = ""
    slots: Dict[str, Any] = field(default_factory=dict)
    tool_results: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    pending: List[PendingAction] = field(default_factory=list)
    status: str = "active"
    steps: int = 0
    tool_calls: int = 0
    tokens: int = 0
    signatures: List[str] = field(default_factory=list)
    trace_id: str = ""
    handoff_suggested: bool = False
    created_at: str = field(default_factory=lambda: dt.datetime.now().isoformat(timespec="seconds"))
    updated_at: str = field(default_factory=lambda: dt.datetime.now().isoformat(timespec="seconds"))

    def add_message(self, role: str, content: str) -> None:
        self.messages.append({"role": role, "content": content, "ts": dt.datetime.now().isoformat(timespec="seconds")})
        if len(self.messages) > 40:
            self.messages = self.messages[-40:]

    @property
    def pending_actions(self) -> List[PendingAction]:
        return [p for p in self.pending if p.status == "pending"]

    def as_dict(self) -> Dict[str, Any]:
        return {
            "session_id": self.session_id,
            "user_id": self.user_id,
            "messages": self.messages,
            "intent": self.intent,
            "goal": self.goal,
            "slots": self.slots,
            "tool_results": self.tool_results,
            "pending": [p.as_dict() for p in self.pending],
            "status": self.status,
            "steps": self.steps,
            "tool_calls": self.tool_calls,
            "tokens": self.tokens,
            "signatures": self.signatures,
            "trace_id": self.trace_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Session":
        s = cls(session_id=data["session_id"], user_id=data["user_id"])
        s.messages = data.get("messages") or []
        s.intent = data.get("intent", "")
        s.goal = data.get("goal", "")
        s.slots = data.get("slots") or {}
        s.tool_results = data.get("tool_results") or {}
        s.pending = [PendingAction(**p) for p in (data.get("pending") or [])]
        s.status = data.get("status", "active")
        s.steps = int(data.get("steps") or 0)
        s.tool_calls = int(data.get("tool_calls") or 0)
        s.tokens = int(data.get("tokens") or 0)
        s.signatures = data.get("signatures") or []
        s.trace_id = data.get("trace_id", "")
        s.created_at = data.get("created_at", s.created_at)
        s.updated_at = data.get("updated_at", s.updated_at)
        return s


def _conn() -> sqlite3.Connection:
    settings.ensure_dirs()
    conn = sqlite3.connect(str(settings.DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def load(session_id: str) -> Optional[Session]:
    with _conn() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    if not row:
        return None
    return Session.from_dict(json.loads(row["state_json"]))


def save(session: Session) -> None:
    session.updated_at = dt.datetime.now().isoformat(timespec="seconds")
    payload = json.dumps(session.as_dict(), ensure_ascii=False, default=str)
    with _conn() as conn:
        conn.execute(
            "INSERT INTO sessions (session_id, user_id, state_json, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(session_id) DO UPDATE SET state_json=excluded.state_json, updated_at=excluded.updated_at",
            (session.session_id, session.user_id, payload, session.updated_at),
        )


def get_or_create(session_id: str, user_id: str) -> Session:
    s = load(session_id)
    if s and s.user_id == user_id:
        return s
    s = Session(session_id=session_id, user_id=user_id)
    save(s)
    return s


def list_sessions(limit: int = 20) -> List[Dict[str, Any]]:
    with _conn() as conn:
        rows = conn.execute(
            "SELECT session_id, user_id, updated_at FROM sessions ORDER BY updated_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]
