"""七步调用链：路由 → 计划 → 校验 → 鉴权 → 执行 → 结果压缩 → 二次决策。

终止条件由外部事实决定（工具返回成功 + 校验通过 + 目标字段齐全），
不是模型说"我完成了"。
"""
from typing import Any, Dict, List, Optional

from .. import policy as policy_mod, settings
from ..backend import get_backend
from ..backend.base import OrderBackend
from ..observability.trace import Trace
from . import hitl, planner, reply, state
from .budget import Budget
from .errors import AgentError, AuthzError, BudgetExceeded, LoopDetected, ParamError
from .executor import Executor
from .state import Session

CONFIRM_WORDS = ("确认", "可以", "好的", "好", "同意", "没问题", "是的", "对", "执行", "全部确认", "退吧", "补吧", "改吧")
CANCEL_WORDS = ("取消", "不用", "算了", "先不", "别", "暂不", "不要", "不确认")


def _is_confirm(text: str) -> bool:
    t = text.strip()
    if any(w in t for w in CANCEL_WORDS):
        return False
    return any(w in t for w in CONFIRM_WORDS)


def _is_cancel(text: str) -> bool:
    return any(w in text.strip() for w in CANCEL_WORDS)


def _degrade(session: Session, backend: OrderBackend, reason: str) -> Dict[str, Any]:
    """预算/死循环降级：直接建工单，不再走 Agent 的预算检查。"""
    ticket = backend.create_ticket(
        session.user_id,
        str(session.slots.get("order_id") or ""),
        reason[:100],
        "会话 %s 自动降级转人工；已采信结果：%s" % (session.session_id, list(session.tool_results.keys())),
    )
    backend.audit(session.user_id, "auto_handoff", session.session_id, "success", reason)
    session.status = "handoff"
    return ticket


def _confirm_actions(session: Session, backend: OrderBackend, trace: Trace, approve: bool) -> Dict[str, Any]:
    actions = hitl.pending_of(session)
    if not actions:
        return {"reply": reply.confirm_reminder(), "results": {}, "error": None}

    texts: List[str] = []
    results: Dict[str, Dict[str, Any]] = {}
    error_obj = None

    for action in actions:
        if not approve:
            hitl.mark(session, action, "rejected")
            trace.add("hitl_rejected", action_id=action.action_id, tool=action.tool)
            texts.append("已取消该项操作（%s）。" % action.tool)
            continue

        hitl.mark(session, action, "approved")
        executor = Executor(session, backend, trace)
        try:
            data = executor.execute_pending(action)
            hitl.mark(session, action, "executed", data)
            results[action.tool] = data
            trace.add("hitl_executed", action_id=action.action_id, tool=action.tool, result=data)
            if action.tool == "submit_refund":
                texts.append(
                    "已提交退款 %.2f 元，退款单号 %s，预计 %s 到账。"
                    % (data.get("amount", 0), data.get("refund_id", ""), data.get("eta", "1-3 个工作日"))
                )
            elif action.tool == "create_return":
                texts.append(
                    "退货单已创建：%s，请把商品寄回 %s，仓库签收后 1-3 个工作日退款。"
                    % (data.get("return_id", ""), data.get("ship_back_address", "售后仓"))
                )
            elif action.tool == "issue_coupon":
                texts.append(
                    "已补发 %.2f 元优惠券，有效期至 %s（券号 %s）。"
                    % (data.get("amount", 0), data.get("expire_at", ""), data.get("coupon_id", ""))
                )
            elif action.tool == "update_address":
                texts.append("地址已修改为：%s。" % data.get("address", ""))
            else:
                texts.append("操作已完成：%s。" % action.tool)
        except AgentError as exc:
            hitl.mark(session, action, "failed", exc.as_dict())
            trace.add("hitl_failed", action_id=action.action_id, tool=action.tool, error=exc.message)
            text = exc.user_message
            if isinstance(exc, (BudgetExceeded, LoopDetected)):
                # 确认后仍被闸门拦住：必须真的建工单，不能只在文案里说"转人工"
                ticket = _degrade(session, backend, "%s 执行失败：%s" % (action.tool, exc.message))
                if ticket.get("ticket_id"):
                    text += "工单号 %s，预计 %s 分钟内联系你。" % (ticket["ticket_id"], ticket.get("sla_minutes", 30))
            texts.append(text)
            error_obj = exc

    if session.status != "handoff":
        session.status = "done" if approve else "active"
    return {"reply": "".join(texts), "results": results, "error": error_obj}


def handle(session_id: str, user_id: str, message: str, backend: Optional[OrderBackend] = None) -> Dict[str, Any]:
    backend = backend or get_backend()
    session = state.get_or_create(session_id, user_id)
    session.add_message("user", message)
    trace = Trace(session.session_id, session.trace_id or None)
    session.trace_id = trace.trace_id
    trace.add("user_message", text=message[:300], user_id=user_id)

    # 预算按轮重置：限的是"本轮自主循环次数"，不是整个会话一生的额度；
    # token 仍按会话累计，避免长会话无限烧钱。
    session.steps = 0
    session.tool_calls = 0

    # 第 0 步：有待确认动作时，先处理确认/取消，不重新规划
    pending_now = hitl.pending_of(session)
    if pending_now:
        if _is_confirm(message):
            res = _confirm_actions(session, backend, trace, approve=True)
            goal_met = bool(res.get("results")) and res.get("error") is None
            session.add_message("assistant", res["reply"])
            state.save(session)
            trace.add("final_reply", text=res["reply"], intent="confirm", status=session.status, goal_met=goal_met)
            return _response(
                session,
                "confirm",
                [],
                res["reply"],
                res.get("error"),
                trace,
                results=res.get("results") or {},
                goal_met=goal_met,
            )
        if _is_cancel(message):
            res = _confirm_actions(session, backend, trace, approve=False)
            session.add_message("assistant", res["reply"])
            state.save(session)
            trace.add("final_reply", text=res["reply"], intent="cancel")
            return _response(session, "cancel", [], res["reply"], None, trace)
        resp_text = reply.confirm_reminder()
        session.add_message("assistant", resp_text)
        state.save(session)
        return _response(session, session.intent or "confirm", [], resp_text, None, trace)

    budget = Budget()
    intent, reason = planner.route(message)
    slots = planner.extract_slots(message)
    slots["_message"] = message
    if intent in planner.NEED_ORDER and not slots.get("order_id"):
        # 允许沿用上一轮已确认的订单号（多轮追问，不逐条打断）
        last_order = session.slots.get("order_id")
        if last_order:
            slots["order_id"] = last_order

    # 上一轮因为缺订单号被追问过，这一轮只补了单号：沿用当时的意图
    awaiting = session.slots.pop("_awaiting", "")
    if awaiting and slots.get("order_id") and intent in ("order_status", "chitchat"):
        intent = awaiting
    # 同一订单的追问沿用上一轮已说明的退货原因，不反复盘问
    if slots.get("order_id") and slots["order_id"] == session.slots.get("order_id") and not slots.get("reason"):
        slots["reason"] = session.slots.get("reason") or ""
    session.intent = intent
    session.goal = "%s:%s" % (intent, slots.get("order_id") or "-")
    plan = planner.describe_plan(intent, slots)
    trace.add("route", intent=intent, reason=reason, slots=slots)
    trace.add("plan", steps=plan)

    # 第 1 步：缺少订单号就追问，绝不用手机号模糊查询
    if intent in planner.NEED_ORDER and not slots.get("order_id"):
        resp_text = (
            reply.CHITCHAT_REPLY
            if intent == "chitchat"
            else "请先提供订单号（16-20 位数字，在「我的订单」里可以看到），我再帮你处理。"
        )
        session.status = "active"
        session.slots["_awaiting"] = intent
        session.add_message("assistant", resp_text)
        state.save(session)
        trace.add("final_reply", text=resp_text, intent=intent, aborted="missing_order_id")
        return _response(session, intent, plan, resp_text, None, trace)

    session.slots.update({k: v for k, v in slots.items() if not k.startswith("_")})
    executor = Executor(session, backend, trace, budget)

    try:
        outcome = executor.run(intent, slots)
    except (BudgetExceeded, LoopDetected) as exc:
        ticket = _degrade(session, backend, str(exc))
        text = exc.user_message
        if ticket.get("ticket_id"):
            text += "工单号 %s，预计 %s 分钟内联系你。" % (ticket["ticket_id"], ticket.get("sla_minutes", 30))
        session.add_message("assistant", text)
        state.save(session)
        trace.add("degraded", reason=str(exc), ticket=ticket)
        return _response(session, intent, plan, text, exc, trace)
    except AgentError as exc:
        text = exc.user_message
        session.add_message("assistant", text)
        session.status = "failed"
        state.save(session)
        trace.add("failed", error=exc.message)
        return _response(session, intent, plan, text, exc, trace)

    # 第 6 步：结果压缩后并入会话状态，只留必要字段
    for tool, data in outcome.results.items():
        session.tool_results[tool] = data

    # 死循环/越预算：换策略而不是继续绕
    if isinstance(outcome.error, (LoopDetected, BudgetExceeded)):
        ticket = _degrade(session, backend, str(outcome.error))
        text = outcome.error.user_message
        if ticket.get("ticket_id"):
            text += "工单号 %s，预计 %s 分钟内联系你。" % (ticket["ticket_id"], ticket.get("sla_minutes", 30))
        session.add_message("assistant", text)
        state.save(session)
        trace.add("degraded", reason=str(outcome.error), ticket=ticket)
        return _response(session, intent, plan, text, outcome.error, trace)

    if outcome.handoff:
        session.tool_results["handoff_to_human"] = outcome.handoff

    # 第 7 步之前：自然语言成文。待确认动作必须用模板（确认卡片文案不能改）
    pending = session.pending_actions
    narrative_meta: Dict[str, Any] = {}
    text = ""
    if not pending:
        text, narrative_meta = reply.compose_llm(
            intent, outcome.results, outcome.error, outcome.handoff, message, session
        )
    if not text:
        text = reply.compose(intent, outcome.results, outcome.error, outcome.handoff)
    if narrative_meta:
        trace.add("narrative", **narrative_meta)
    session.slots["_narrative_source"] = narrative_meta.get("source", "template")
    session.add_message("assistant", text)

    if pending:
        session.status = "awaiting_confirm"
    elif outcome.handoff or intent == "handoff":
        session.status = "handoff"
    elif outcome.error is not None:
        session.status = "failed"
    else:
        session.status = "done"

    # 终止条件：目标字段齐全 + 工具成功 + 无待确认；否则显式标注未完成
    goal_met = _goal_met(intent, session, outcome)
    state.save(session)
    trace.add(
        "final_reply",
        text=text,
        intent=intent,
        status=session.status,
        goal_met=goal_met,
        citations=reply.citations(intent, outcome.results, str(slots.get("order_id") or "")),
    )
    return _response(
        session,
        intent,
        plan,
        text,
        outcome.error,
        trace,
        results=outcome.results,
        goal_met=goal_met,
    )


GOAL_FIELDS = {
    "order_status": ("query_order", ("order_id", "status", "pay_amount")),
    "logistics": ("track_logistics", ("current_city", "latest_event")),
    "return_eligibility": ("check_return_eligibility", ("eligible", "return_type")),
    "refund_amount": ("calc_refund", ("refund_amount",)),
    "refund_execute": ("submit_refund", ("refund_id",)),
    "coupon": ("issue_coupon", ("coupon_id",)),
    "address": ("update_address", ("ok",)),
    "handoff": ("handoff_to_human", ("ticket_id",)),
}


def _goal_met(intent: str, session: Session, outcome) -> bool:
    if intent == "chitchat":
        return True
    if session.pending_actions:
        return False  # 待确认即未完成
    spec = GOAL_FIELDS.get(intent)
    if not spec:
        return False
    if intent == "refund_execute" and "create_return" in outcome.results:
        return bool(outcome.results["create_return"].get("return_id"))
    tool, fields = spec
    data = outcome.results.get(tool) or (outcome.handoff if intent == "handoff" else {}) or {}
    if not data:
        return False
    return all(f in data for f in fields)


def _response(
    session: Session,
    intent: str,
    plan: List[Dict[str, Any]],
    text: str,
    error: Optional[AgentError],
    trace: Trace,
    results: Optional[Dict[str, Any]] = None,
    goal_met: bool = False,
) -> Dict[str, Any]:
    return {
        "session_id": session.session_id,
        "user_id": session.user_id,
        "trace_id": trace.trace_id,
        "reply": text,
        "narrative_source": session.slots.get("_narrative_source", "template"),
        "intent": intent,
        "status": session.status,
        "goal_met": goal_met,
        "plan": plan,
        "citations": reply.citations(intent, results or {}, str(session.slots.get("order_id") or "")),
        "pending_actions": [p.as_dict() for p in session.pending_actions],
        "tool_results": results or {},
        "error": error.as_dict() if error else None,
        "budget": {
            "steps": session.steps,
            "tool_calls": session.tool_calls,
            "max_steps": settings.MAX_STEPS,
            "max_tool_calls": settings.MAX_TOOL_CALLS,
        },
        "policy": {
            "no_reason_days": policy_mod.load().no_reason_days,
            "max_auto_refund": policy_mod.load().max_auto_amount,
            "coupon_max_single": policy_mod.load().coupon_max_single,
        },
    }
