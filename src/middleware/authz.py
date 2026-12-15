"""越权防护：用"用户身份"查订单，而不是 Agent 自己的服务账号。

订单归属不匹配 → 拒绝 + 写审计日志。绝不做"模糊查一下看看是不是他的"。
"""
from typing import Any, Dict, Optional

from ..agent.errors import AuthzError, ParamError
from ..backend.base import OrderBackend

ORDER_SCOPED = (
    "query_order",
    "track_logistics",
    "check_return_eligibility",
    "calc_refund",
    "create_return",
    "submit_refund",
    "issue_coupon",
    "update_address",
)


def authorize(
    backend: OrderBackend, user_id: str, tool: str, args: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    order_id = args.get("order_id")
    if tool in ORDER_SCOPED and not order_id:
        raise ParamError(
            "工具 %s 需要订单号" % tool,
            user_message="请把 16-20 位的订单号发给我，我才能帮你查这一单。",
        )
    if not order_id:
        return None

    order = backend.get_order(str(order_id))
    if order is None:
        return None  # 由工具层统一报"订单不存在"

    if order["user_id"] != user_id:
        backend.audit(
            actor=user_id,
            action="authz_denied",
            target=str(order_id),
            result="denied",
            detail="tool=%s owner=%s" % (tool, order["user_id"]),
        )
        raise AuthzError(
            "用户 %s 无权访问订单 %s（归属 %s）" % (user_id, order_id, order["user_id"]),
            user_message="这个订单号不属于当前账号，我无法查询。请确认订单号，或登录下单账号后再试。",
            audit=True,
        )
    return order
