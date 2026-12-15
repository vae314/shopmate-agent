"""工具实现。业务硬约束在这里兜底：模型可以乱说，但这里不让它乱做。"""
import datetime as dt
from dataclasses import dataclass
from typing import Any, Dict, Optional

from .. import policy as policy_mod
from ..agent.errors import ParamError, PolicyViolation, ToolExecutionError
from ..backend.base import OrderBackend
from ..observability.trace import mask_address, mask_phone

QUALITY_KEYWORDS = ("质量", "破损", "坏", "少件", "漏发", "发错", "假货", "变形", "开线", "污渍", "过期")


@dataclass
class ToolContext:
    backend: OrderBackend
    user_id: str
    session_id: str
    order: Optional[Dict[str, Any]] = None
    message: str = ""

    @property
    def policy(self):
        return policy_mod.load()


def _require_order(order: Optional[Dict[str, Any]], order_id: str) -> Dict[str, Any]:
    if not order:
        raise ToolExecutionError(
            "订单不存在: %s" % order_id,
            user_message="没有查到订单号 %s，请确认是否为 16-20 位订单号（不是手机号或商品编号）。" % order_id,
        )
    return order


def _is_quality_issue(reason: str) -> bool:
    return any(k in (reason or "") for k in QUALITY_KEYWORDS)


def _eligibility(order: Dict[str, Any], reason: str) -> Dict[str, Any]:
    p = policy_mod.load()
    today = dt.date.today()
    status = order["status"]

    if order.get("refund_status") in ("退款中", "退货中") or status == "退款中":
        return {"eligible": False, "return_type": "", "reason": "该订单已有进行中的售后申请",
                "policy": "一单一售后", "deadline": "", "next_action": "转人工确认进度"}
    if status == "已退款":
        return {"eligible": False, "return_type": "", "reason": "该订单已退款完成",
                "policy": "已退款不可重复申请", "deadline": "", "next_action": "如需售后请转人工"}
    if int(order.get("is_virtual") or 0) == 1 and not p.virtual_refundable:
        return {"eligible": False, "return_type": "", "reason": "虚拟商品已交付，不支持无理由退货",
                "policy": "虚拟商品不支持无理由退货", "deadline": "", "next_action": "质量问题请转人工核验"}

    if status == "待发货":
        return {"eligible": True, "return_type": "仅退款", "reason": "订单未发货，可直接申请仅退款",
                "policy": "未发货仅退款", "deadline": "", "next_action": "可直接发起退款"}

    quality = _is_quality_issue(reason)
    signed_at = order.get("signed_at")
    if status == "已发货" or not signed_at:
        return {"eligible": True, "return_type": "退货退款", "reason": "订单在途中，可申请退货退款",
                "policy": "已发货需退货退款", "deadline": "",
                "next_action": "在订单详情页自助提交退货申请，需要人工代为提交请回复「人工」"}

    signed_date = dt.date.fromisoformat(str(signed_at)[:10])
    elapsed = (today - signed_date).days
    window = p.quality_issue_days if quality else p.no_reason_days
    deadline = (signed_date + dt.timedelta(days=window)).isoformat()
    if elapsed <= window:
        return {
            "eligible": True,
            "return_type": "退货退款",
            "reason": ("质量问题，适用 %d 天延长窗口" % p.quality_issue_days)
            if quality
            else ("签收 %d 天，在 %d 天无理由窗口内" % (elapsed, p.no_reason_days)),
            "policy": "质量问题 %d 天 / 无理由 %d 天" % (p.quality_issue_days, p.no_reason_days),
            "deadline": deadline,
            "next_action": "在订单详情页自助提交退货申请，需要人工代为提交请回复「人工」",
        }
    return {
        "eligible": False,
        "return_type": "",
        "reason": "签收已 %d 天，超出%s窗口（截止 %s）" % (elapsed, "质量问题" if quality else "无理由", deadline),
        "policy": "质量问题 %d 天 / 无理由 %d 天" % (p.quality_issue_days, p.no_reason_days),
        "deadline": deadline,
        "next_action": "转人工评估或联系品牌售后",
    }


def _check_return(order: Dict[str, Any], reason: str) -> Dict[str, Any]:
    if order["status"] == "待发货":
        raise PolicyViolation(
            "未发货订单不支持创建退货单",
            user_message="这单还没发货，不需要退货，可以直接申请仅退款。",
        )
    if order.get("refund_status") == "退货中":
        raise PolicyViolation(
            "该订单已有进行中的退货单",
            user_message="这单已经创建过退货单，无需重复申请，请在原退货单里寄回商品。",
        )
    check = _eligibility(order, reason)
    if not check["eligible"]:
        raise PolicyViolation(check["reason"], user_message="这单目前不符合退货条件：%s。" % check["reason"])
    return check


def _check_refund(ctx: ToolContext, order: Dict[str, Any], amount: float) -> None:
    p = policy_mod.load()
    pay = round(float(order["pay_amount"]), 2)
    if amount > pay:
        raise ParamError(
            "退款金额 %.2f 超过实付 %.2f" % (amount, pay),
            user_message="退款金额不能超过实付 %.2f 元。" % pay,
        )
    if order.get("refund_status") == "退款中":
        raise PolicyViolation(
            "该订单已有处理中的退款",
            user_message="这单的退款正在处理中，预计 1-3 个工作日到账，不用重复提交。",
        )
    if amount > p.max_auto_amount:
        raise PolicyViolation(
            "退款金额 %.2f 超过自动处理上限 %.2f" % (amount, p.max_auto_amount),
            user_message="金额超过 %.0f 元的退款需要人工审核，我已为你登记转人工。" % p.max_auto_amount,
        )
    if p.require_shipped_return and order["status"] in ("已发货", "已签收") and order.get("refund_status") != "退货中":
        raise PolicyViolation(
            "已发货/已签收订单需先创建退货单",
            user_message="这单已经发货，需要先把商品寄回（退货退款），我先帮你创建退货单？",
        )


def _check_coupon(ctx: ToolContext, amount: float) -> Dict[str, Any]:
    p = policy_mod.load()
    stats = ctx.backend.coupon_stats(ctx.user_id, 30)
    if amount > p.coupon_max_single:
        raise PolicyViolation(
            "券面额 %.2f 超过单次上限 %.2f" % (amount, p.coupon_max_single),
            user_message="单次补发上限是 %.0f 元，超出部分需要人工审批。" % p.coupon_max_single,
        )
    if stats["times"] >= p.coupon_max_times_30d:
        raise PolicyViolation(
            "30 天内已补发 %d 次，达到上限" % stats["times"],
            user_message="这个账号近 30 天已经补发过 %d 次优惠券，超出上限，我帮你转人工处理。"
            % stats["times"],
        )
    if stats["total"] + amount > p.coupon_max_total_30d:
        raise PolicyViolation(
            "30 天内补发总面额将超过 %.2f" % p.coupon_max_total_30d,
            user_message="近 30 天补发总额度已接近上限，这次需要人工审批。",
        )
    return stats


def _check_address(order: Dict[str, Any]) -> None:
    p = policy_mod.load()
    if order["status"] not in ("待发货", p.allow_update_before_status):
        raise PolicyViolation(
            "订单当前状态 %s 不允许修改地址" % order["status"],
            user_message="订单已经%s，不能再改地址了。可以拒收后重新下单，或联系快递改派（可能产生费用）。"
            % order["status"],
        )


def precheck(tool: str, ctx: ToolContext, args: Dict[str, Any]) -> None:
    """写操作的"预检"：在生成人工确认卡片之前就把政策跑一遍。

    为什么需要：如果先弹确认再校验，用户确认后才发现不能做，
    体验是灾难，而且会让人误以为"确认了就一定能退"。
    """
    order = ctx.order
    if not order:
        return
    if tool == "create_return":
        _check_return(order, args.get("reason") or "")
    elif tool == "submit_refund":
        _check_refund(ctx, order, round(float(args.get("amount") or 0), 2))
    elif tool == "issue_coupon":
        _check_coupon(ctx, round(float(args.get("amount") or 0), 2))
    elif tool == "update_address":
        _check_address(order)


def query_order(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    order = _require_order(ctx.order, args["order_id"])
    return {
        "order_id": order["order_id"],
        "status": order["status"],
        "category": order["category"],
        "pay_amount": round(float(order["pay_amount"]), 2),
        "freight": round(float(order.get("freight") or 0), 2),
        "receiver": order.get("receiver"),
        "phone": mask_phone(order.get("phone") or ""),
        "address": mask_address(order.get("address") or ""),
        "created_at": order.get("created_at"),
        "paid_at": order.get("paid_at"),
        "shipped_at": order.get("shipped_at"),
        "signed_at": order.get("signed_at"),
        "carrier": order.get("carrier"),
        "tracking_no": order.get("tracking_no"),
        "refund_status": order.get("refund_status") or "",
        "is_virtual": int(order.get("is_virtual") or 0),
        "pii_masked": True,
    }


def track_logistics(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    order = _require_order(ctx.order, args["order_id"])
    if order["status"] == "待发货":
        raise ToolExecutionError(
            "订单未发货，无物流轨迹",
            user_message="这单还没发货，暂时查不到物流。发货后物流信息会在 24 小时内更新。",
        )
    data = ctx.backend.get_logistics(order["order_id"])
    events = data.get("events") or []
    latest = events[-1] if events else {}
    return {
        "current_city": data.get("current_city", ""),
        "eta": data.get("eta", ""),
        "abnormal": data.get("abnormal", ""),
        "latest_event": latest.get("description", ""),
        "event_count": len(events),
    }


def check_return_eligibility(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    order = _require_order(ctx.order, args["order_id"])
    result = _eligibility(order, args.get("reason") or "")
    result["order_id"] = order["order_id"]
    return result


def calc_refund(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    order = _require_order(ctx.order, args["order_id"])
    p = policy_mod.load()
    reason = args.get("reason") or ""
    goods = round(float(order["pay_amount"]), 2)
    freight = round(float(order.get("freight") or 0), 2)

    requested = args.get("amount")
    if requested is None:
        requested_amount = goods
    else:
        requested_amount = round(float(requested), 2)
        if requested_amount > goods:
            raise ParamError(
                "退款金额 %.2f 超过实付金额 %.2f" % (requested_amount, goods),
                user_message="可退金额不会超过实付 %.2f 元，已按实付金额为你试算。" % goods,
            )
        if not p.allow_partial and requested_amount < goods:
            raise PolicyViolation(
                "本店不支持部分退款",
                user_message="本店暂不支持部分金额退款，只能按整单金额申请。",
            )

    freight_refund = freight if (_is_quality_issue(reason) and p.freight_refundable) else 0.0
    total = round(requested_amount + freight_refund, 2)
    need_human = total > p.max_auto_amount
    return {
        "refund_amount": total,
        "goods_amount": requested_amount,
        "freight_refund": round(freight_refund, 2),
        "breakdown": "商品 %.2f 元 + 运费 %.2f 元（运费%s）"
        % (requested_amount, freight_refund, "可退" if freight_refund else "不退"),
        "need_human": need_human,
        "note": "金额超过 %.0f 元自动处理上限，需人工审核后执行" % p.max_auto_amount if need_human else "可直接申请退款",
    }


def create_return(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    order = _require_order(ctx.order, args["order_id"])
    _check_return(order, args.get("reason") or "")
    res = ctx.backend.create_return(order["order_id"], ctx.user_id, args.get("reason") or "未填写")
    ctx.backend.audit(ctx.user_id, "create_return", order["order_id"], "success", args.get("reason") or "")
    res["ship_back_address"] = "浙江省杭州市余杭区仓前街道仓储中心 3 号门（售后组收）"
    return res


def submit_refund(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    order = _require_order(ctx.order, args["order_id"])
    amount = round(float(args["amount"]), 2)
    _check_refund(ctx, order, amount)
    res = ctx.backend.create_refund(order["order_id"], ctx.user_id, amount, args.get("reason") or "未填写")
    ctx.backend.audit(ctx.user_id, "submit_refund", order["order_id"], "success", "amount=%.2f" % amount)
    return res


def issue_coupon(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    order = _require_order(ctx.order, args["order_id"])
    amount = round(float(args["amount"]), 2)
    _check_coupon(ctx, amount)
    res = ctx.backend.issue_coupon(ctx.user_id, order["order_id"], amount, args.get("reason") or "未填写")
    ctx.backend.audit(ctx.user_id, "issue_coupon", order["order_id"], "success", "amount=%.2f" % amount)
    return res


def update_address(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    order = _require_order(ctx.order, args["order_id"])
    _check_address(order)
    res = ctx.backend.update_address(order["order_id"], ctx.user_id, args["address"])
    ctx.backend.audit(ctx.user_id, "update_address", order["order_id"], "success", args["address"][:20])
    return res


def handoff_to_human(ctx: ToolContext, args: Dict[str, Any]) -> Dict[str, Any]:
    res = ctx.backend.create_ticket(
        ctx.user_id, args.get("order_id") or "", args.get("reason") or "转人工", args.get("summary") or ""
    )
    ctx.backend.audit(ctx.user_id, "handoff_to_human", args.get("order_id") or "-", "success", args.get("reason") or "")
    return res


HANDLERS = {
    "query_order": query_order,
    "track_logistics": track_logistics,
    "check_return_eligibility": check_return_eligibility,
    "calc_refund": calc_refund,
    "create_return": create_return,
    "submit_refund": submit_refund,
    "issue_coupon": issue_coupon,
    "update_address": update_address,
    "handoff_to_human": handoff_to_human,
}
