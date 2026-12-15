"""意图路由 + 槽位抽取。

默认走确定性规则（可回归、可解释）；配置了 LLM 时用强模型做一次意图分类，
但分类失败/超时一律回退规则，不让路由成为单点故障。
"""
import re
from typing import Any, Dict, List, Optional, Tuple

from .. import llm, settings
from ..tools import registry

ORDER_RE = re.compile(r"(?<!\d)(\d{16,20})(?!\d)")
AMOUNT_RE = re.compile(r"(\d+(?:\.\d{1,2})?)\s*(?:元|块|rmb|RMB)")

INTENT_KEYWORDS: List[Tuple[str, Tuple[str, ...]]] = [
    ("handoff", ("投诉", "赔付", "律师", "工商", "12315", "差评", "人工", "客服经理", "曝光")),
    ("refund_execute", ("我要退款", "申请退款", "直接退款", "帮我退款", "退款吧", "退钱", "把钱退")),
    ("refund_amount", ("退多少", "能退多少", "退我多少", "退款金额", "试算", "多少钱可退")),
    ("return_eligibility", ("退货", "能不能退", "能退吗", "可以退吗", "还能退", "怎么退", "退吗", "换货", "不想要了")),
    ("coupon", ("补偿", "补发", "优惠券", "券", "赔偿")),
    ("logistics", ("物流", "快递", "到哪", "什么时候到", "什么时候发货", "几天到", "没收到", "签收", "派送", "发货了", "发货")),
    ("address", ("改地址", "修改地址", "地址填错", "换个地址", "改收货地址", "地址写错")),
    ("order_status", ("订单", "买了什么", "实付", "付款", "收货信息", "查询我的")),
    ("chitchat", ("你好", "在吗", "谢谢", "hello", "hi", "早上好", "晚上好")),
]

INTENT_TOOLS = {
    "order_status": ["query_order"],
    "logistics": ["query_order", "track_logistics"],
    "return_eligibility": ["query_order", "check_return_eligibility"],
    "refund_amount": ["query_order", "calc_refund"],
    "refund_execute": ["query_order", "check_return_eligibility", "calc_refund"],
    "coupon": ["query_order", "issue_coupon"],
    "address": ["query_order", "update_address"],
    "handoff": ["handoff_to_human"],
    "chitchat": [],
}

NEED_ORDER = ("order_status", "logistics", "return_eligibility", "refund_amount", "refund_execute", "coupon", "address")

QUALITY_HINTS = ("质量", "破损", "坏", "少件", "漏发", "发错", "假货", "变形", "开线", "污渍", "过期")
REASON_HINTS = QUALITY_HINTS + ("尺码", "大小", "颜色", "不喜欢", "不合适", "不想要", "拍错", "多拍")


def extract_slots(message: str) -> Dict[str, Any]:
    slots: Dict[str, Any] = {}
    m = ORDER_RE.search(message)
    if m:
        slots["order_id"] = m.group(1)
    a = AMOUNT_RE.search(message)
    if a:
        slots["amount"] = float(a.group(1))
    for hint in REASON_HINTS:
        if hint in message:
            slots["reason"] = hint
            break
    addr = re.search(r"(?:改成|改到|地址是|地址改到)\s*([^\s，。]{6,120})", message)
    if addr:
        slots["address"] = addr.group(1)
    return slots


def rule_route(message: str) -> Tuple[str, str]:
    text = message.lower()
    for intent, keywords in INTENT_KEYWORDS:
        for kw in keywords:
            if kw.lower() in text:
                # "发货了" 在已发货咨询里更常见于物流
                return intent, "命中关键词「%s」" % kw
    return "chitchat", "未命中业务关键词"


ROUTER_PROMPT = """你是电商售后客服的意图路由器。把用户消息归类到下列之一，只输出 JSON：
{"intent": "<intent>", "reason": "<一句话>"}
可选 intent：order_status, logistics, return_eligibility, refund_amount, refund_execute, coupon, address, handoff, chitchat。
判断规则：
- 只是问"能不能退/怎么退"→ return_eligibility；明确说"我要退款/直接退钱"→ refund_execute
- 问"能退多少钱"→ refund_amount
- 提到投诉、赔付、平台介入 → handoff
"""


def llm_route(message: str) -> Optional[Tuple[str, str]]:
    if not settings.LLM_ENABLED:
        return None
    try:
        res = llm.chat(
            [{"role": "system", "content": ROUTER_PROMPT}, {"role": "user", "content": message}],
            model=settings.LLM_MODEL_PLANNER,
            json_mode=True,
            max_tokens=120,
        )
        data = llm.parse_json(res)
        intent = str(data.get("intent") or "").strip()
        if intent in INTENT_TOOLS:
            return intent, "LLM 分类：%s（%s）" % (intent, data.get("reason", ""))
    except Exception:
        return None
    return None


def route(message: str) -> Tuple[str, str]:
    """规则优先，LLM 只处理规则没命中的情况。

    这样高频售后意图的行为可回归、成本可控；长尾表达才交给模型。
    """
    intent, reason = rule_route(message)
    if intent != "chitchat":
        return intent, reason
    llm_result = llm_route(message)
    if llm_result and llm_result[0] != "chitchat":
        return llm_result
    return intent, reason


def plan_tools(intent: str, slots: Dict[str, Any]) -> List[str]:
    tools = list(INTENT_TOOLS.get(intent, []))
    if intent in ("refund_execute",) and slots.get("amount") is None:
        pass  # 金额在执行阶段由 calc_refund 得出
    return tools


def describe_plan(intent: str, slots: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        {
            "tool": t,
            "write": registry.is_write(t),
            "hitl": t in ("submit_refund", "issue_coupon", "update_address", "create_return"),
        }
        for t in plan_tools(intent, slots)
    ]
