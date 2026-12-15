"""ShopMate HTTP 入口。"""
import os
import traceback
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .. import policy as policy_mod, settings
from ..agent import loop, state
from ..agent.errors import AgentError
from ..backend import get_backend
from ..observability import trace as trace_mod
from ..tools import schemas

app = FastAPI(title="ShopMate · 电商售后智能客服", version="1.0.0")


class ChatRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    user_id: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1)


class ConfirmRequest(BaseModel):
    session_id: str
    user_id: str
    decision: str = Field(..., description="approve | reject")
    comment: str = ""


@app.get("/healthz")
def healthz() -> Dict[str, Any]:
    backend = get_backend()
    return {
        "ok": True,
        "backend": settings.BACKEND,
        "order_api_base": settings.ORDER_API_BASE,
        "llm_enabled": settings.LLM_ENABLED,
        "hitl_enabled": settings.HITL_ENABLED,
        "policy": policy_mod.load().as_dict(),
        "tools": schemas.names(),
        "budget": {
            "max_steps": settings.MAX_STEPS,
            "max_tool_calls": settings.MAX_TOOL_CALLS,
            "max_tokens": settings.MAX_TOKENS,
        },
        "backend_probe": bool(backend.get_order("202401011234560001")),
    }


@app.get("/tools")
def tools() -> List[Dict[str, Any]]:
    return [
        {
            "name": t["name"],
            "write": t["write"],
            "description": t["description"],
            "parameters": t["parameters"],
        }
        for t in schemas.TOOLS
    ]


@app.post("/chat")
def chat(req: ChatRequest) -> Dict[str, Any]:
    try:
        return loop.handle(req.session_id, req.user_id, req.message)
    except AgentError as exc:
        raise HTTPException(status_code=exc.http_status, detail=exc.as_dict())
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail={"code": "internal_error", "message": str(exc)})


@app.post("/confirm")
def confirm(req: ConfirmRequest) -> Dict[str, Any]:
    if req.decision not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail="decision 只能是 approve 或 reject")
    message = "确认" if req.decision == "approve" else "取消"
    return loop.handle(req.session_id, req.user_id, message)


@app.get("/sessions/{session_id}")
def session_detail(session_id: str) -> Dict[str, Any]:
    s = state.load(session_id)
    if not s:
        raise HTTPException(status_code=404, detail="会话不存在")
    return s.as_dict()


@app.get("/sessions")
def sessions(limit: int = 20) -> List[Dict[str, Any]]:
    return state.list_sessions(limit)


@app.get("/traces/{trace_id}")
def trace_detail(trace_id: str) -> Dict[str, Any]:
    events = trace_mod.load(trace_id)
    if not events:
        raise HTTPException(status_code=404, detail="trace 不存在")
    return {"trace_id": trace_id, "events": events}


@app.get("/traces/{trace_id}/replay")
def trace_replay(trace_id: str) -> Dict[str, Any]:
    events = trace_mod.load(trace_id)
    if not events:
        raise HTTPException(status_code=404, detail="trace 不存在")
    steps = []
    for e in events:
        if e["type"] == "tool_call":
            p = e["payload"]
            steps.append(
                {
                    "tool": p.get("tool"),
                    "ok": p.get("ok"),
                    "latency_ms": p.get("latency_ms"),
                    "args": p.get("args"),
                    "preview": p.get("preview"),
                    "error": p.get("error"),
                }
            )
    return {
        "trace_id": trace_id,
        "session_id": events[0].get("session_id"),
        "tool_calls": steps,
        "final": next((e["payload"] for e in reversed(events) if e["type"] == "final_reply"), None),
    }


@app.get("/audit")
def audit(limit: int = 50) -> List[Dict[str, Any]]:
    from ..backend.local import LocalBackend

    backend = LocalBackend()
    with backend._conn() as conn:
        rows = conn.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


@app.get("/")
def index() -> FileResponse:
    path = settings.BASE_DIR / "web" / "index.html"
    if not path.exists():
        raise HTTPException(status_code=404, detail="前端文件缺失")
    return FileResponse(str(path), media_type="text/html")


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8100")))


if __name__ == "__main__":
    main()
