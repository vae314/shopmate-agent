"""回复编排。

两条路径：
1. 模板（默认/兜底）：所有数字直接取自工具返回值，零幻觉；
2. 大模型（配置了 key 时）：只做"把事实讲成人话"，输出前逐个数字比对 FACTS，
   出现任何事实外的数字就丢弃整段、回退模板。
"""
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from .. import llm, settings
from .state import Session

CHITCHAT_REPLY = (
    "你好，我是店铺售后助手。可以帮你：查订单状态、查物流、判断能不能退、试算退款金额、"
    "补发优惠券、修改收货地址。把 16-20 位订单号发我即可。"
)


def _money(v: Any) -> str:
    try:
        return "%.2f" % float(v)
    except (TypeError, ValueError):
        return "—"


def _order_line(q: Dict[str, Any]) -> str:
    parts = ["订单 %s 当前状态：%s" % (q.get("order_id"), q.get("status"))]
    parts.append("商品类目 %s，实付 %s 元" % (q.get("category", "-"), _money(q.get("pay_amount"))))
    if q.get("carrier"):
        parts.append("承运 %s（%s）" % (q.get("carrier"), q.get("tracking_no") or "-"))
    return "；".join(parts) + "。"


def _pii_line(q: Dict[str, Any]) -> str:
    return "收货人 %s（%s），地址 %s。" % (q.get("receiver") or "-", q.get("phone") or "-", q.get("address") or "-")


def compose(intent: str, results: Dict[str, Dict[str, Any]], error=None, handoff: Optional[Dict[str, Any]] = None) -> str:
    if intent == "chitchat":
        return CHITCHAT_REPLY

    q = results.get("query_order") or {}
    lines: List[str] = []

    if q:
        lines.append(_order_line(q))
        if intent == "order_status":
            lines.append(_pii_line(q))
            if q.get("refund_status"):
                lines.append("售后状态：%s。" % q["refund_status"])
            if q.get("signed_at"):
                lines.append("签收时间：%s。" % str(q["signed_at"])[:16].replace("T", " "))
            elif q.get("shipped_at"):
                lines.append("发货时间：%s。" % str(q["shipped_at"])[:16].replace("T", " "))

    if intent == "logistics":
        lg = results.get("track_logistics") or {}
        if lg:
            bits = ["最新轨迹：%s" % (lg.get("latest_event") or "暂无更新")]
            if lg.get("current_city"):
                bits.append("当前位置：%s" % lg["current_city"])
            if lg.get("eta"):
                bits.append("预计 %s 到达" % lg["eta"])
            lines.append("；".join(bits) + "。")
            if lg.get("abnormal"):
                lines.append("⚠️ 物流异常标记：%s，我已同步售后跟进。" % lg["abnormal"])

    if intent == "return_eligibility":
        el = results.get("check_return_eligibility") or {}
        if el:
            lines.append(
                "%s：%s。处理方式：%s。%s"
                % (
                    "可以退" if el.get("eligible") else "目前不能退",
                    el.get("reason") or "",
                    el.get("return_type") or "—",
                    ("请在 %s 前申请。" % el["deadline"]) if el.get("deadline") else "",
                )
            )
            if el.get("next_action"):
                lines.append("下一步：%s。" % el["next_action"])

    if intent == "refund_amount":
        calc = results.get("calc_refund") or {}
        if calc:
            lines.append("可退 %.2f 元（%s）。%s" % (calc.get("refund_amount", 0), calc.get("breakdown", ""), calc.get("note", "")))
            if calc.get("need_human"):
                lines.append("需要人工审核，我已为你登记。")

    if intent == "refund_execute":
        pending = results.get("submit_refund") or results.get("create_return") or {}
        if pending.get("_preview"):
            calc = results.get("calc_refund") or {}
            if calc:
                lines.append("按口径试算可退 %.2f 元（%s）。" % (calc.get("refund_amount", 0), calc.get("breakdown", "")))
            lines.append(pending["_preview"])
        elif pending.get("refund_id"):
            lines.append("退款已提交：单号 %s，金额 %.2f 元，%s。" % (pending["refund_id"], pending.get("amount", 0), pending.get("eta", "")))
        elif pending.get("return_id"):
            lines.append(
                "退货单已创建：%s，状态 %s。请把商品寄回：%s，仓库签收后 1-3 个工作日退款。"
                % (pending["return_id"], pending.get("status"), pending.get("ship_back_address", "售后仓"))
            )

    if intent == "coupon":
        cp = results.get("issue_coupon") or {}
        if cp.get("_preview"):
            lines.append(cp["_preview"])
        elif cp.get("coupon_id"):
            lines.append("已补发 %.2f 元优惠券，有效期至 %s（券号 %s）。" % (cp.get("amount", 0), cp.get("expire_at", ""), cp["coupon_id"]))

    if intent == "address":
        ad = results.get("update_address") or {}
        if ad.get("_preview"):
            lines.append(ad["_preview"])
        elif ad.get("ok"):
            lines.append("地址已修改为：%s。" % ad.get("address", ""))

    if intent == "handoff" or handoff:
        t = results.get("handoff_to_human") or handoff or {}
        if t.get("ticket_id"):
            lines.append(
                "已转人工：工单 %s，队列 %s，%s 分钟内会有同事联系你。"
                % (t["ticket_id"], t.get("queue", "售后"), t.get("sla_minutes", 30))
            )

    if error is not None:
        lines.append(error.user_message)

    if not lines:
        return CHITCHAT_REPLY
    return "".join(lines)


def citations(intent: str, results: Dict[str, Dict[str, Any]], order_id: str = "") -> List[str]:
    cites = []
    if order_id:
        cites.append("订单号 %s（店铺后台实时查询）" % order_id)
    tool_names = {
        "query_order": "订单查询",
        "track_logistics": "物流轨迹",
        "check_return_eligibility": "退货资格判定",
        "calc_refund": "退款试算",
        "create_return": "退货单",
        "submit_refund": "退款单",
        "issue_coupon": "优惠券",
        "update_address": "地址变更",
        "handoff_to_human": "人工工单",
    }
    for tool in results:
        if tool in tool_names:
            cites.append(tool_names[tool])
    return cites


def pending_reply(session: Session) -> str:
    items = session.pending_actions
    if not items:
        return ""
    if len(items) == 1:
        return items[0].preview + "（回复「确认」执行，回复「取消」放弃）"
    heads = "；".join("%s（%s）" % (p.preview, p.action_id) for p in items)
    return "待确认操作 %d 项：%s。回复「全部确认」执行，回复「取消」放弃。" % (len(items), heads)


def confirm_reminder() -> str:
    return "你有待确认的操作，回复「确认」执行，或回复「取消」放弃。"


# ---------------- 大模型成文（带数字接地校验） ----------------

NUM_RE = re.compile(r"\d+(?:\.\d+)?")

REPLY_SYSTEM = """你是电商店铺的售后客服，根据系统给出的 FACTS（工具真实返回）回复买家。

硬性要求：
1. 只能使用 FACTS 中出现的事实与数字，禁止新增任何数字（金额、天数、单号、时间都不允许）。
2. 不得承诺尚未执行的操作：只有 FACTS 里出现 pending_actions 或执行结果（refund_id / return_id / coupon_id / ok）时，才能说"已提交/已创建/已修改"。
3. 不得承诺赔付金额、不得解释 FACTS 之外的政策。
4. 用 1-3 句中文，语气礼貌，先给结论再给下一步；不要输出 JSON，不要加标题或分点。
"""


def _grounded(text: str, facts_text: str) -> bool:
    return all(n in facts_text for n in NUM_RE.findall(text))


def compose_llm(
    intent: str,
    results: Dict[str, Dict[str, Any]],
    error: Optional[Any],
    handoff: Optional[Dict[str, Any]],
    user_message: str,
    session: Session,
) -> Tuple[str, Dict[str, Any]]:
    """返回 (文本, 元数据)。文本为空表示应回退模板。"""
    if not settings.LLM_ENABLED:
        return "", {"source": "template", "reason": "llm_disabled"}

    facts = {
        "user_message": user_message,
        "intent": intent,
        "tool_results": results,
        "policy_error": (error.user_message if error is not None else ""),
        "handoff": handoff or {},
        "pending_actions": [p.as_dict() for p in session.pending_actions],
    }
    facts_text = json.dumps(facts, ensure_ascii=False)
    try:
        res = llm.chat(
            [{"role": "system", "content": REPLY_SYSTEM}, {"role": "user", "content": "FACTS:\n" + facts_text}],
            model=settings.LLM_MODEL_EXECUTOR,
            temperature=0.3,
            max_tokens=320,
        )
    except llm.LLMError as exc:
        return "", {"source": "template", "reason": "llm_error", "detail": str(exc)[:120]}

    session.tokens += res.total_tokens
    text = (res.text or "").strip()
    meta = {
        "source": "llm",
        "model": res.model,
        "tokens": res.total_tokens,
        "latency_ms": res.latency_ms,
    }
    if not text:
        return "", dict(meta, source="template", reason="empty")
    if not _grounded(text, facts_text):
        meta.update(source="template", reason="ungrounded_numbers", rejected=text[:120])
        return "", meta
    return text, meta
