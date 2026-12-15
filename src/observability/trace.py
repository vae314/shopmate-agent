"""全链路 trace：每个会话一个 JSONL，可回放。

记什么：用户消息、计划、每次工具调用的参数与耗时、确认动作、最终回复、错误。
不记什么：完整用户隐私字段（手机号/地址在入 trace 前已脱敏）。
"""
import datetime as dt
import json
import os
import threading
import uuid
from typing import Any, Dict, List, Optional

from .. import settings


def new_id(prefix: str) -> str:
    return "%s_%s" % (prefix, uuid.uuid4().hex[:12])


class Trace:
    def __init__(self, session_id: str, trace_id: Optional[str] = None):
        self.trace_id = trace_id or new_id("t")
        self.session_id = session_id
        self.events: List[Dict[str, Any]] = []
        self._lock = threading.Lock()
        settings.ensure_dirs()
        self.path = os.path.join(str(settings.TRACE_DIR), "%s.jsonl" % self.trace_id)

    def add(self, event_type: str, **payload: Any) -> None:
        item = {
            "ts": dt.datetime.now().isoformat(timespec="milliseconds"),
            "trace_id": self.trace_id,
            "session_id": self.session_id,
            "type": event_type,
            "payload": payload,
        }
        with self._lock:
            self.events.append(item)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")

    def tool_call(self, name: str, args: Dict[str, Any], ok: bool, latency_ms: int, error: str = "", preview: Any = None) -> None:
        self.add(
            "tool_call",
            tool=name,
            args=args,
            ok=ok,
            latency_ms=latency_ms,
            error=error,
            preview=preview,
        )

    def as_list(self) -> List[Dict[str, Any]]:
        return list(self.events)


def load(trace_id: str) -> List[Dict[str, Any]]:
    path = os.path.join(str(settings.TRACE_DIR), "%s.jsonl" % trace_id)
    if not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def mask_phone(phone: str) -> str:
    if not phone or len(phone) < 7:
        return "***"
    return phone[:3] + "****" + phone[-4:]


def mask_address(addr: str) -> str:
    if not addr:
        return "***"
    return addr[:6] + "***" + addr[-4:] if len(addr) > 12 else addr[:4] + "***"
