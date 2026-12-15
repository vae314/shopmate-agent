"""单步执行：校验 → 鉴权 → 预算 → 幂等 → HITL → 执行 → 压缩回填。

顺序不能换：鉴权必须在执行前（越权跳板），幂等必须在执行前（重复退款），
压缩必须在回填前（大响应会淹掉早期约束）。
"""
import time
from typing import Any, Dict, List, Optional

from .. import policy as policy_mod, settings
from ..backend.base import OrderBackend
from ..middleware import authz, idempotency
from ..observability.trace import Trace
from ..tools import impl, registry
from ..tools.impl import ToolContext
from . import hitl
from .budget import Budget
from .errors import (
    AgentError,
    ParamError,
    PolicyViolation,
    ToolExecutionError,
    ToolTimeout,
)
from .guard import Guard
from .state import Session


class Outcome:
    def __init__(self) -> None:
        self.results: Dict[str, Dict[str, Any]] = {}
        self.error: Optional[AgentError] = None
        self.handoff: Optional[Dict[str, Any]] = None
        self.hitl_required: bool = False

    def as_dict(self) -> Dict[str, Any]:
        return {
            "results": self.results,
            "error": self.error.as_dict() if self.error else None,
            "handoff": self.handoff,
            "hitl_required": self.hitl_required,
        }


class Executor:
    def __init__(self, session: Session, backend: OrderBackend, trace: Trace, budget: Optional[Budget] = None):
        self.session = session
        self.backend = backend
        self.trace = trace
        self.budget = budget or Budget()
        # 只恢复写操作签名：老会话里可能混入只读签名，避免跨轮误判（见 guard.py）
        legacy = [s for s in session.signatures if registry.is_write(s.split(":", 1)[0])]
        self.guard = Guard(legacy)

    # ---------- 预览文案：确认前必须让人看懂要发生什么 ----------
    def _preview(self, tool: str, args: Dict[str, Any]) -> str:
        oid = args.get("order_id", "")
        if tool == "submit_refund":
            return "将发起退款 %.2f 元（订单 %s，原因：%s）。退款不可撤销，回复「确认」执行，" "回复「取消」放弃。" % (
                float(args.get("amount") or 0),
                oid,
                args.get("reason") or "未填写",
            )
        if tool == "create_return":
            return "将创建退货单（订单 %s，原因：%s），创建后需要把商品寄回。回复「确认」执行，" "回复「取消」放弃。" % (
                oid,
                args.get("reason") or "未填写",
            )
        if tool == "issue_coupon":
            return "将补发 %.2f 元优惠券（订单 %s，原因：%s）。回复「确认」执行，回复「取消」放弃。" % (
                float(args.get("amount") or 0),
                oid,
                args.get("reason") or "未填写",
            )
        if tool == "update_address":
            return "将把订单 %s 的收货地址改为：%s。回复「确认」执行，回复「取消」放弃。" % (
                oid,
                args.get("address") or "",
            )
        return "将执行写操作 %s（订单 %s）。回复「确认」执行。" % (tool, oid)

    # ---------- 单步 ----------
    def call(self, tool: str, args: Dict[str, Any], execute_write: bool = False) -> Dict[str, Any]:
        if tool not in impl.HANDLERS:
            raise ToolExecutionError("未注册的工具 %s" % tool)

        args = registry.validate_args(tool, args)
        order = authz.authorize(self.backend, self.session.user_id, tool, args)
        ctx = ToolContext(
            backend=self.backend,
            user_id=self.session.user_id,
            session_id=self.session.session_id,
            order=order,
            message="",
        )

        signature = registry.fingerprint(tool, args)
        write = registry.is_write(tool)
        self.budget.check_step(self.session.steps)
        self.budget.check_tool_call(self.session.tool_calls)
        self.guard.check(signature, write)

        self.session.steps += 1
        self.session.tool_calls += 1
        self.budget.check_tokens(self.session.tokens)

        if write and hitl.requires_confirm(tool) and not execute_write:
            # 先跑政策预检：不能确认之后才发现做不了
            impl.precheck(tool, ctx, args)
            action = hitl.create(self.session, tool, args, self._preview(tool, args))
            self.guard.record(signature, write)
            self.session.signatures = self.guard.as_list()
            self.trace.add("hitl_pending", action_id=action.action_id, tool=tool, args=args, preview=action.preview)
            return {"_pending_action": action.as_dict(), "_preview": action.preview}

        idem_key = idempotency.make_key(self.session.user_id, tool, args) if write else ""
        if idem_key:
            cached = idempotency.lookup(idem_key)
            if cached is not None:
                self.trace.add("idempotent_replay", tool=tool, args=args)
                replay = dict(cached)
                replay["_idempotent_replay"] = True
                return replay

        attempts = settings.TOOL_RETRY + 1
        started = time.time()
        for attempt in range(1, attempts + 1):
            try:
                data = impl.HANDLERS[tool](ctx, args)
                last_error = None
                break
            except AgentError as exc:
                last_error = exc
                self.trace.tool_call(tool, args, False, int((time.time() - started) * 1000), str(exc))
                self.guard.record(signature, write)
                self.session.signatures = self.guard.as_list()
                raise
            except Exception as exc:  # 底层异常：不吞，包成显式失败
                last_error = exc
                if attempt < attempts:
                    time.sleep(0.1 * attempt)
                    continue
                wrapped = ToolExecutionError(
                    "%s 执行异常: %s" % (tool, exc),
                    user_message="这一步查询失败了，我没法确认结果，请稍后重试或转人工。",
                    detail={"tool": tool},
                )
                self.trace.tool_call(tool, args, False, int((time.time() - started) * 1000), str(exc))
                raise wrapped

        compressed = registry.compress(tool, data)
        if idem_key:
            idempotency.save(idem_key, tool, self.session.session_id, compressed)
        self.guard.record(signature, write)
        self.session.signatures = self.guard.as_list()
        self.trace.tool_call(tool, args, True, int((time.time() - started) * 1000), preview=compressed)
        return compressed

    # ---------- 兜底转人工 ----------
    def safe_handoff(self, reason: str, summary: str, order_id: str = "") -> Dict[str, Any]:
        args: Dict[str, Any] = {"reason": reason[:100] or "超出自助处理范围", "summary": summary[:300]}
        if order_id:
            args["order_id"] = order_id
        try:
            return self.call("handoff_to_human", args)
        except AgentError:
            return {}

    # ---------- 意图级执行序列 ----------
    def run(self, intent: str, slots: Dict[str, Any]) -> Outcome:
        out = Outcome()
        oid = slots.get("order_id")
        reason = slots.get("reason") or ""
        message = slots.get("_message") or ""

        if intent == "chitchat":
            return out

        try:
            if intent == "handoff":
                out.results["handoff_to_human"] = self.call(
                    "handoff_to_human",
                    {
                        "reason": slots.get("handoff_reason") or "用户要求人工",
                        "summary": "用户诉求：%s；订单：%s" % (message[:120], oid or "未提供"),
                        **({"order_id": oid} if oid else {}),
                    },
                )
                return out

            if not oid:
                raise ParamError("缺少订单号", user_message="请把订单号（16-20 位数字）发给我。")

            out.results["query_order"] = self.call("query_order", {"order_id": oid})
            if intent == "order_status":
                return out

            if intent == "logistics":
                out.results["track_logistics"] = self.call("track_logistics", {"order_id": oid})
                return out

            if intent == "address":
                address = slots.get("address")
                if not address:
                    raise ParamError("缺少新地址", user_message="请把新的完整收货地址发我（省市区+详细地址）。")
                res = self.call("update_address", {"order_id": oid, "address": address})
                out.results["update_address"] = res
                out.hitl_required = "_pending_action" in res
                return out

            if intent == "coupon":
                p = policy_mod.load()
                amount = float(slots.get("amount") or min(10.0, p.coupon_max_single))
                res = self.call(
                    "issue_coupon",
                    {"order_id": oid, "amount": amount, "reason": reason or "物流/服务补偿"},
                )
                out.results["issue_coupon"] = res
                out.hitl_required = "_pending_action" in res
                return out

            elig_args: Dict[str, Any] = {"order_id": oid}
            if reason:
                elig_args["reason"] = reason
            elig = self.call("check_return_eligibility", elig_args)
            out.results["check_return_eligibility"] = elig
            if intent == "return_eligibility":
                return out

            calc_args: Dict[str, Any] = {"order_id": oid}
            if reason:
                calc_args["reason"] = reason
            if slots.get("amount") is not None:
                calc_args["amount"] = slots["amount"]
            calc = self.call("calc_refund", calc_args)
            out.results["calc_refund"] = calc
            if intent == "refund_amount":
                return out

            # refund_execute
            if not elig.get("eligible"):
                out.error = PolicyViolation(str(elig.get("reason") or "不符合退货条件"), user_message=str(elig.get("reason") or ""))
                out.handoff = self.safe_handoff(
                    "退款资格不通过",
                    "订单 %s 申请退款被政策拦截：%s" % (oid, elig.get("reason")),
                    oid,
                )
                return out

            if calc.get("need_human"):
                out.error = PolicyViolation(
                    "退款金额超过自动处理上限",
                    user_message="金额超过自动处理上限的退款需要人工审核，我已为你登记转人工。",
                )
                out.handoff = self.safe_handoff(
                    "超自动退款上限",
                    "订单 %s 申请退款 %.2f 元，超过自动上限 %.2f" % (oid, calc.get("refund_amount", 0), policy_mod.load().max_auto_amount),
                    oid,
                )
                return out

            if elig.get("return_type") == "仅退款":
                res = self.call(
                    "submit_refund",
                    {"order_id": oid, "amount": float(calc.get("refund_amount") or 0), "reason": reason or "用户申请退款"},
                )
                out.results["submit_refund"] = res
            else:
                res = self.call("create_return", {"order_id": oid, "reason": reason or "用户申请退款"})
                out.results["create_return"] = res
            out.hitl_required = "_pending_action" in res
            return out

        except ParamError as exc:
            out.error = exc
            return out
        except PolicyViolation as exc:
            out.error = exc
            if intent in ("refund_execute", "refund_amount", "coupon", "address"):
                out.handoff = self.safe_handoff(
                    "策略拦截",
                    "订单 %s 的 %s 请求被拦截：%s" % (oid or "-", intent, str(exc)),
                    oid or "",
                )
            return out
        except AgentError as exc:
            out.error = exc
            return out

    # ---------- 确认后执行 ----------
    def execute_pending(self, action) -> Dict[str, Any]:
        return self.call(action.tool, action.args, execute_write=True)
