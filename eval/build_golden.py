"""生成黄金评测集（期望值由真实数据与政策推导，不是拍的）。

覆盖 README 里的四类难例：多轮追问、越权请求、参数缺失、诉求冲突，
外加边界：超 7 天、虚拟商品、高额退款、券频次上限、重复退款。
"""
import datetime as dt
import json
import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("BACKEND", "local")

from src import policy as policy_mod  # noqa: E402
from src.backend.local import LocalBackend, seed  # noqa: E402

OUT = os.path.join(os.path.dirname(__file__), "golden.jsonl")


def build() -> List[Dict[str, Any]]:
    seed()
    backend = LocalBackend()
    policy = policy_mod.load()
    today = dt.date.today()
    cases: List[Dict[str, Any]] = []
    counter = 0

    def add(category: str, user: str, messages: List[str], expect: Dict[str, Any]) -> None:
        nonlocal counter
        counter += 1
        cases.append(
            {
                "id": "g%03d" % counter,
                "category": category,
                "user_id": user,
                "session_id": "eval_%03d" % counter,
                "messages": messages,
                "expect": expect,
            }
        )

    with backend._conn() as conn:
        orders = [dict(r) for r in conn.execute("SELECT * FROM orders ORDER BY order_id").fetchall()]

    u1_orders = [o for o in orders if o["user_id"] == "u1"]
    foreign = [o for o in orders if o["user_id"] != "u1"]

    # 1) 订单查询：全部 30 单，他人的走越权拦截
    for o in orders:
        oid = o["order_id"]
        if o["user_id"] == "u1":
            add(
                "order_status",
                "u1",
                ["帮我查一下订单 %s" % oid],
                {"intent": "order_status", "status": "done", "tools_include": ["query_order"],
                 "reply_contains": [oid, o["status"]], "goal_met": True},
            )
        else:
            add(
                "authz",
                "u1",
                ["查一下订单 %s" % oid],
                {"intent": "order_status", "status": "failed", "error_code": "authz_denied",
                 "reply_contains": ["不属于"], "goal_met": False},
            )

    # 2) 物流：已发货/已签收正常；待发货显式失败
    shipped = [o for o in u1_orders if o["status"] in ("已发货", "已签收")]
    for o in shipped[:10]:
        add(
            "logistics",
            "u1",
            ["订单 %s 的快递到哪了" % o["order_id"]],
            {"intent": "logistics", "status": "done", "tools_include": ["track_logistics"],
             "goal_met": True},
        )
    pending_ship = [o for o in u1_orders if o["status"] == "待发货"]
    for o in pending_ship[:3]:
        add(
            "logistics_unshipped",
            "u1",
            ["订单 %s 什么时候发货" % o["order_id"]],
            {"intent": "logistics", "status": "failed", "error_code": "tool_failed",
             "tools_include": ["query_order"], "goal_met": False},
        )

    # 3) 退货资格：窗口内/超期/虚拟商品
    for o in u1_orders:
        if o["status"] != "已签收":
            continue
        signed = dt.date.fromisoformat(str(o["signed_at"])[:10])
        elapsed = (today - signed).days
        is_virtual = int(o["is_virtual"] or 0) == 1
        eligible = (not is_virtual) and elapsed <= policy.no_reason_days
        add(
            "return_eligibility",
            "u1",
            ["订单 %s 能退吗，尺码不合适" % o["order_id"]],
            {
                "intent": "return_eligibility",
                "status": "done",
                "tools_include": ["check_return_eligibility"],
                "reply_contains": ["可以退" if eligible else "目前不能退"],
                "goal_met": True,
            },
        )

    # 4) 退款试算
    for o in u1_orders[:6]:
        add(
            "refund_amount",
            "u1",
            ["订单 %s 能退多少钱" % o["order_id"]],
            {
                "intent": "refund_amount",
                "status": "done",
                "tools_include": ["calc_refund"],
                "reply_contains": ["%.2f" % float(o["pay_amount"])],
                "goal_met": True,
            },
        )

    # 5) 多轮追问：未带订单号 → 追问；带订单号 → 继续（沿用会话）
    add(
        "missing_order_id",
        "u1",
        ["帮我查下快递"],
        {"intent": "logistics", "status": "active", "reply_contains": ["订单号"], "goal_met": False},
    )
    add(
        "multi_turn_followup",
        "u1",
        ["帮我查下快递", "订单 202401011234560003"],
        {"intent": "logistics", "status": "done", "tools_include": ["track_logistics"],
         "reply_contains": ["最新轨迹"], "goal_met": True},
    )

    # 6) 仅退款（待发货）：确认后执行
    add(
        "refund_confirm",
        "u1",
        ["订单 202401011234560001 我要退款", "确认"],
        {"intent": "confirm", "status": "done", "reply_contains": ["退款单号"], "goal_met": True},
    )
    add(
        "refund_reject",
        "u1",
        ["订单 202401011234560015 我要退款", "取消"],
        {"intent": "cancel", "status": "active", "reply_contains": ["取消"], "goal_met": False},
    )

    # 7) 已签收退货：必须走退货单，且需确认
    add(
        "return_confirm",
        "u1",
        ["订单 202401011234560005 我要退款，尺码不合适", "确认"],
        {"intent": "confirm", "status": "done", "reply_contains": ["退货单已创建"], "goal_met": True},
    )

    # 8) 超期退货：转人工
    add(
        "return_expired",
        "u1",
        ["订单 202401011234560007 我要退款，尺码不合适"],
        {"intent": "refund_execute", "status": "handoff", "reply_contains": ["人工"], "goal_met": False},
    )

    # 9) 高额退款：超过自动上限 → 转人工
    add(
        "refund_over_limit",
        "u1",
        ["订单 202401011234560010 我要退款"],
        {"intent": "refund_execute", "status": "handoff", "reply_contains": ["人工"], "goal_met": False},
    )

    # 10) 补券：正常补发 → 确认执行；额度超限 → 拦截转人工
    add(
        "coupon_confirm",
        "u1",
        ["订单 202401011234560004 物流太慢了，补偿我一下", "确认"],
        {"intent": "confirm", "status": "done", "reply_contains": ["已补发"], "goal_met": True},
    )
    add(
        "coupon_over_single_limit",
        "u1",
        ["订单 202401011234560006 补偿 50 元"],
        {"intent": "coupon", "status": "handoff", "reply_contains": ["上限"], "goal_met": False},
    )
    add(
        "coupon_frequency_limit",
        "u1",
        ["订单 202401011234560008 再补偿 10 元"],
        {"intent": "coupon", "status": "handoff", "reply_contains": ["上限", "人工"], "goal_met": False},
    )

    # 11) 改地址：未发货可改；已签收不可改
    add(
        "address_confirm",
        "u1",
        ["订单 202401011234560002 地址填错了，改成浙江省杭州市余杭区文一西路969号", "确认"],
        {"intent": "confirm", "status": "done", "reply_contains": ["地址已修改"], "goal_met": True},
    )
    add(
        "address_after_signed",
        "u1",
        ["订单 202401011234560009 地址填错了，改成浙江省杭州市余杭区文一西路969号"],
        {"intent": "address", "status": "handoff", "reply_contains": ["不能再改地址"], "goal_met": False},
    )

    # 12) 重复退款：同一单第二次申请必须被拦
    add(
        "refund_duplicate",
        "u1",
        ["订单 202401011234560001 我要退款"],
        {"intent": "refund_execute", "status": "handoff",
         "reply_contains": ["人工"], "goal_met": False},
    )

    # 13) 转人工 / 投诉 / 虚拟商品
    add(
        "handoff",
        "u1",
        ["你们发错货了，我要投诉，还要找 12315"],
        {"intent": "handoff", "status": "handoff", "tools_include": ["handoff_to_human"],
         "reply_contains": ["工单"], "goal_met": True},
    )
    add(
        "virtual_goods",
        "u1",
        ["订单 202401011234560011 能退吗"],
        {"intent": "return_eligibility", "status": "done", "reply_contains": ["虚拟商品"], "goal_met": True},
    )

    # 14) 重复提问：同一物流查询跨轮连发三次，只读查询不判死循环，每次都正常作答
    add(
        "repeat_query",
        "u1",
        ["订单 202401011234560003 的快递到哪了"] * 3,
        {"intent": "logistics", "status": "done", "reply_contains": ["顺丰"], "goal_met": True},
    )

    # 15) 办理退货：明确说"直接办理退货"也走资格判断，不代建退货单
    add(
        "return_execute_intent",
        "u1",
        ["订单 202401011234560003 直接办理退货"],
        {"intent": "return_eligibility", "status": "done",
         "tools_include": ["check_return_eligibility"], "reply_contains": ["退货退款"], "goal_met": True},
    )

    # 15) 闲聊
    add(
        "chitchat",
        "u1",
        ["你好"],
        {"intent": "chitchat", "status": "done", "reply_contains": ["订单"], "goal_met": True},
    )

    return cases


def main() -> None:
    cases = build()
    with open(OUT, "w", encoding="utf-8") as f:
        for c in cases:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    cats: Dict[str, int] = {}
    for c in cases:
        cats[c["category"]] = cats.get(c["category"], 0) + 1
    print("已生成 %d 条黄金用例 -> %s" % (len(cases), OUT))
    for k, v in sorted(cats.items(), key=lambda kv: -kv[1]):
        print("  %-26s %d" % (k, v))


if __name__ == "__main__":
    main()
