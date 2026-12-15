"""店铺售后政策：硬约束写在这里，不交给模型裁量。

模型可以决定"调哪个工具、调几次"，但"能不能退、能退多少、补几次券"必须由代码判定。
"""
from dataclasses import dataclass
from typing import Any, Dict

import yaml

from . import settings


@dataclass
class Policy:
    shop_id: str
    shop_name: str
    no_reason_days: int
    quality_issue_days: int
    virtual_refundable: bool
    require_shipped_return: bool
    max_auto_amount: float
    allow_partial: bool
    freight_refundable: bool
    coupon_max_single: float
    coupon_max_times_30d: int
    coupon_max_total_30d: float
    allow_update_before_status: str
    handoff_triggers: Any
    handoff_queue: str
    handoff_sla_minutes: int

    def as_dict(self) -> Dict[str, Any]:
        return {
            "shop_id": self.shop_id,
            "shop_name": self.shop_name,
            "no_reason_days": self.no_reason_days,
            "quality_issue_days": self.quality_issue_days,
            "require_shipped_return": self.require_shipped_return,
            "max_auto_amount": self.max_auto_amount,
            "coupon_max_single": self.coupon_max_single,
            "coupon_max_times_30d": self.coupon_max_times_30d,
            "handoff_triggers": self.handoff_triggers,
        }


_POLICY: Policy = None  # type: ignore[assignment]


def load() -> Policy:
    global _POLICY
    if _POLICY is not None:
        return _POLICY
    with open(str(settings.POLICY_YAML), "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    rp = raw.get("return_policy") or {}
    rf = raw.get("refund") or {}
    cp = raw.get("coupon") or {}
    ad = raw.get("address") or {}
    ho = raw.get("handoff") or {}
    _POLICY = Policy(
        shop_id=raw.get("shop_id", "mock-shop-001"),
        shop_name=raw.get("shop_name", "演示店铺"),
        no_reason_days=int(rp.get("no_reason_days", 7)),
        quality_issue_days=int(rp.get("quality_issue_days", 15)),
        virtual_refundable=bool(rp.get("virtual_refundable", False)),
        require_shipped_return=bool(rp.get("require_shipped_return", True)),
        max_auto_amount=float(rf.get("max_auto_amount", 500)),
        allow_partial=bool(rf.get("allow_partial", True)),
        freight_refundable=bool(rf.get("freight_refundable", False)),
        coupon_max_single=float(cp.get("max_single_amount", 20)),
        coupon_max_times_30d=int(cp.get("max_times_30d", 2)),
        coupon_max_total_30d=float(cp.get("max_total_amount_30d", 40)),
        allow_update_before_status=ad.get("allow_update_before_status", "已发货"),
        handoff_triggers=ho.get("triggers") or [],
        handoff_queue=ho.get("queue", "售后二线"),
        handoff_sla_minutes=int(ho.get("sla_minutes", 30)),
    )
    return _POLICY


def reload_policy() -> Policy:
    global _POLICY
    _POLICY = None  # type: ignore[assignment]
    return load()
