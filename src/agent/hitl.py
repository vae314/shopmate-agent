"""写操作人工确认闸门。

规则：退款、改址、补发券、建退货单必须先落一个 pending action，
用户确认后才执行；确认项一次问完，不逐条打断。
"""
import datetime as dt
from typing import Any, Dict, List, Optional

from .. import settings
from ..observability.trace import new_id
from .errors import ConfirmationRequired
from .state import PendingAction, Session

HITL_TOOLS = ("submit_refund", "issue_coupon", "update_address", "create_return")
SAFE_WRITE = ("handoff_to_human",)


def requires_confirm(tool: str) -> bool:
    return settings.HITL_ENABLED and tool in HITL_TOOLS


def create(session: Session, tool: str, args: Dict[str, Any], preview: str) -> PendingAction:
    now = dt.datetime.now()
    action = PendingAction(
        action_id=new_id("a"),
        tool=tool,
        args=args,
        preview=preview,
        created_at=now.isoformat(timespec="seconds"),
        expires_at=(now + dt.timedelta(seconds=settings.CONFIRM_TTL_SECONDS)).isoformat(timespec="seconds"),
    )
    session.pending.append(action)
    return action


def pending_of(session: Session) -> List[PendingAction]:
    valid = []
    for p in session.pending:
        if p.status != "pending":
            continue
        if p.expired():
            p.status = "expired"
            continue
        valid.append(p)
    return valid


def find(session: Session, action_id: Optional[str] = None) -> Optional[PendingAction]:
    items = pending_of(session)
    if not items:
        return None
    if action_id:
        for p in items:
            if p.action_id == action_id:
                return p
        return None
    return items[0]


def mark(session: Session, action: PendingAction, status: str, result: Optional[Dict[str, Any]] = None) -> None:
    action.status = status
    if result is not None:
        action.result = result
    # 同一轮里批量收集的待确认项一起结案，避免用户逐条确认
    for p in session.pending:
        if p.status == "pending" and p is not action:
            p.status = status if status in ("rejected", "expired") else p.status


def raise_required(action: PendingAction) -> ConfirmationRequired:
    return ConfirmationRequired(
        "写操作需要人工确认: %s" % action.tool,
        user_message=action.preview,
        detail={"action_id": action.action_id, "tool": action.tool, "args": action.args},
    )
