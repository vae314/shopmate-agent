"""工具契约：四段式描述 + JSON Schema。

硬规则（写在这里而不是写在 prompt 里）：
1. 【何时用】【关键参数】【不该用】三段必须写，"不该用"比"能用"更能降低误选；
2. 名字动宾结构且语义唯一，不同时存在 query 和 search；
3. 参数写清单位与格式（金额单位元、订单号 16-20 位数字串）。
"""
from typing import Any, Dict, List

ORDER_ID_SCHEMA = {
    "type": "string",
    "pattern": "^[0-9]{16,20}$",
    "description": "16-20 位纯数字订单号，不是手机号，也不是商品 ID",
}

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "query_order",
        "write": False,
        "description": (
            "按订单号查询订单状态、实付金额、收货信息与售后状态。\n"
            "【何时用】用户询问订单进度、金额、地址、什么时候发货，且已提供订单号时。\n"
            "【关键参数】order_id 是 16-20 位数字字符串，不是手机号，不是商品 ID；金额单位元。\n"
            "【不该用】不要用于按手机号查全部订单（无此能力，会返回空）；不要用于查物流轨迹，请用 track_logistics；"
            "不要用于判断能不能退，请用 check_return_eligibility。"
        ),
        "parameters": {
            "type": "object",
            "properties": {"order_id": ORDER_ID_SCHEMA},
            "required": ["order_id"],
            "additionalProperties": False,
        },
        "result_fields": ["order_id", "status", "category", "pay_amount", "freight", "receiver", "phone",
                          "address", "created_at", "paid_at", "shipped_at", "signed_at", "carrier",
                          "tracking_no", "refund_status", "is_virtual"],
    },
    {
        "name": "track_logistics",
        "write": False,
        "description": (
            "查询订单的物流轨迹、当前位置与预计到达时间。\n"
            "【何时用】用户问“到哪了”“什么时候到”“物流怎么不动了”，且已提供订单号时。\n"
            "【关键参数】order_id 同上；返回只保留当前状态、当前位置、预计到达、异常标记。\n"
            "【不该用】不要用于待发货订单（会返回空轨迹，应先说明尚未发货）；不要用于查询退款进度。"
        ),
        "parameters": {
            "type": "object",
            "properties": {"order_id": ORDER_ID_SCHEMA},
            "required": ["order_id"],
            "additionalProperties": False,
        },
        "result_fields": ["current_city", "eta", "abnormal", "latest_event", "event_count"],
    },
    {
        "name": "check_return_eligibility",
        "write": False,
        "description": (
            "判断订单是否可退换，返回资格、截止时间与所需动作（仅退款 / 退货退款）。\n"
            "【何时用】用户问“能不能退”“还能退吗”“怎么退”，且已提供订单号时。\n"
            "【关键参数】order_id；reason 为用户描述的原因（如“尺码不合适”“质量问题”），影响是否适用质量问题延长窗口。\n"
            "【不该用】不要用它计算退款金额（用 calc_refund）；不要用它创建退货单（用 create_return）。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": ORDER_ID_SCHEMA,
                "reason": {"type": "string", "minLength": 1, "maxLength": 100, "description": "退货原因，中文短句"},
            },
            "required": ["order_id"],
            "additionalProperties": False,
        },
        "result_fields": ["eligible", "return_type", "reason", "policy", "deadline", "next_action"],
    },
    {
        "name": "calc_refund",
        "write": False,
        "description": (
            "退款试算：按实付金额与运费规则算出可退金额，不执行退款。\n"
            "【何时用】用户问“能退多少钱”“退多少”，且已提供订单号时。\n"
            "【关键参数】order_id；reason 影响运费是否可退；amount 为空表示全额试算，单位元。\n"
            "【不该用】不要用于真正发起退款（用 submit_refund，且必须人工确认）；不要用于优惠券补发。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": ORDER_ID_SCHEMA,
                "reason": {"type": "string", "maxLength": 100, "description": "退款原因"},
                "amount": {"type": "number", "minimum": 0.01, "maximum": 100000, "description": "期望退款金额（元），留空为全额"},
            },
            "required": ["order_id"],
            "additionalProperties": False,
        },
        "result_fields": ["refund_amount", "goods_amount", "freight_refund", "breakdown", "need_human", "note"],
    },
    {
        "name": "create_return",
        "write": True,
        "description": (
            "创建退货单（用户需把商品寄回）。\n"
            "【何时用】用户明确要退货，且 check_return_eligibility 判定 eligible 且 return_type 为退货退款时。\n"
            "【关键参数】order_id；reason 必填，用于售后客服跟进。\n"
            "【不该用】不要对未发货订单创建退货单（应走仅退款）；不要重复创建（同一订单只允许一个进行中的退货单）。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": ORDER_ID_SCHEMA,
                "reason": {"type": "string", "minLength": 1, "maxLength": 100},
            },
            "required": ["order_id", "reason"],
            "additionalProperties": False,
        },
        "result_fields": ["return_id", "status", "need_ship_back"],
    },
    {
        "name": "submit_refund",
        "write": True,
        "description": (
            "发起退款（不可逆，写操作）。\n"
            "【何时用】用户明确要求退款，且已完成资格判断与金额试算后。\n"
            "【关键参数】order_id；amount 单位元且不得超过实付金额；reason 必填。\n"
            "【不该用】不要用于仅咨询金额（用 calc_refund）；已签收/已发货订单不得直接仅退款，必须先 create_return。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": ORDER_ID_SCHEMA,
                "amount": {"type": "number", "minimum": 0.01, "maximum": 100000, "description": "退款金额（元）"},
                "reason": {"type": "string", "minLength": 1, "maxLength": 100},
            },
            "required": ["order_id", "amount", "reason"],
            "additionalProperties": False,
        },
        "result_fields": ["refund_id", "status", "amount", "eta"],
    },
    {
        "name": "issue_coupon",
        "write": True,
        "description": (
            "补发优惠券（写操作，有额度与频次上限）。\n"
            "【何时用】因物流延迟、少件、服务体验等问题需要补偿，且用户已提供订单号时。\n"
            "【关键参数】order_id；amount 单位元，单次不得超过政策上限；reason 必填并会进入审计。\n"
            "【不该用】不要用于现金赔付（转人工）；不要用于补偿超过 30 天频次上限的用户（应转人工）。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": ORDER_ID_SCHEMA,
                "amount": {"type": "number", "minimum": 1, "maximum": 200, "description": "券面额（元）"},
                "reason": {"type": "string", "minLength": 1, "maxLength": 100},
            },
            "required": ["order_id", "amount", "reason"],
            "additionalProperties": False,
        },
        "result_fields": ["coupon_id", "amount", "expire_at"],
    },
    {
        "name": "update_address",
        "write": True,
        "description": (
            "修改订单收货地址（写操作）。\n"
            "【何时用】用户发现地址填错，且订单尚未签收时。\n"
            "【关键参数】order_id；address 为完整收货地址（省市区+详细地址）。\n"
            "【不该用】不要用于已签收或已退款订单；不要用于修改收货人姓名与电话（需人工核验）。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "order_id": ORDER_ID_SCHEMA,
                "address": {"type": "string", "minLength": 6, "maxLength": 120},
            },
            "required": ["order_id", "address"],
            "additionalProperties": False,
        },
        "result_fields": ["ok", "order_id", "address"],
    },
    {
        "name": "handoff_to_human",
        "write": True,
        "description": (
            "转人工 / 建售后工单（安全写操作，可直接执行）。\n"
            "【何时用】用户投诉、要求赔付、涉及平台介入/12315，或超出自动处理上限与政策范围时。\n"
            "【关键参数】reason 为转接原因；summary 为一句话交接摘要（含订单号与用户诉求）。\n"
            "【不该用】不要在能自助解决的简单查询上转人工，会抬高成本。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "minLength": 1, "maxLength": 100},
                "summary": {"type": "string", "minLength": 4, "maxLength": 300},
                "order_id": {"type": "string", "pattern": "^[0-9]{16,20}$"},
            },
            "required": ["reason", "summary"],
            "additionalProperties": False,
        },
        "result_fields": ["ticket_id", "queue", "sla_minutes"],
    },
]

_BY_NAME = {t["name"]: t for t in TOOLS}


def get(name: str) -> Dict[str, Any]:
    return _BY_NAME[name]


def names() -> List[str]:
    return list(_BY_NAME.keys())


def is_write(name: str) -> bool:
    return bool(_BY_NAME[name]["write"])


def catalog(intent_group: str = "") -> List[Dict[str, Any]]:
    """两级筛选的第一级：按意图分组；第二级（工具数 > 50 时）才上向量召回。"""
    groups = {
        "order": ["query_order"],
        "logistics": ["query_order", "track_logistics"],
        "return": ["query_order", "check_return_eligibility", "create_return"],
        "refund": ["query_order", "check_return_eligibility", "calc_refund", "submit_refund"],
        "coupon": ["query_order", "issue_coupon"],
        "address": ["query_order", "update_address"],
        "handoff": ["handoff_to_human"],
    }
    picked = groups.get(intent_group)
    if not picked:
        return TOOLS
    return [t for t in TOOLS if t["name"] in picked]


def prompt_catalog(intent_group: str = "") -> str:
    lines = []
    for t in catalog(intent_group):
        lines.append(
            "%s%s\n  参数: %s"
            % (t["name"], "（写操作，需人工确认）" if t["write"] else "", t["parameters"])
        )
    return "\n".join(lines)
