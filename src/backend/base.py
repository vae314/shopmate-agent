"""店铺后台适配层。

业务代码只依赖这个接口；接真实后台时写一个新的 Adapter 即可，Agent 层一行不改。
"""
from typing import Any, Dict, List, Optional


class OrderBackend:
    def get_order(self, order_id: str) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def get_logistics(self, order_id: str) -> Dict[str, Any]:
        raise NotImplementedError

    def coupon_stats(self, user_id: str, days: int) -> Dict[str, Any]:
        raise NotImplementedError

    def create_return(self, order_id: str, user_id: str, reason: str) -> Dict[str, Any]:
        raise NotImplementedError

    def create_refund(self, order_id: str, user_id: str, amount: float, reason: str) -> Dict[str, Any]:
        raise NotImplementedError

    def issue_coupon(self, user_id: str, order_id: str, amount: float, reason: str) -> Dict[str, Any]:
        raise NotImplementedError

    def update_address(self, order_id: str, user_id: str, address: str) -> Dict[str, Any]:
        raise NotImplementedError

    def create_ticket(self, user_id: str, order_id: str, reason: str, summary: str) -> Dict[str, Any]:
        raise NotImplementedError

    def audit(self, actor: str, action: str, target: str, result: str, detail: str = "") -> None:
        raise NotImplementedError

    def list_refunds(self, order_id: str) -> List[Dict[str, Any]]:
        raise NotImplementedError
