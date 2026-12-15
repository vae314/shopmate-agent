"""HTTP 后台适配器：接 mock 服务或真实店铺后台。

只做三件事：发请求、超时、把 HTTP 错误翻译成工具层错误。
业务规则不在这里，避免换后台时把政策逻辑一起搬走。
"""
import time
from typing import Any, Dict, List, Optional

import requests

from .. import settings
from ..agent.errors import ToolExecutionError, ToolTimeout
from .base import OrderBackend


class HttpBackend(OrderBackend):
    def __init__(self, base_url: str = "", token: str = ""):
        self.base_url = (base_url or settings.ORDER_API_BASE).rstrip("/")
        self.token = token or settings.ORDER_API_TOKEN

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        headers = {"Authorization": "Bearer " + self.token} if self.token else {}
        url = self.base_url + path
        last_error: Optional[Exception] = None
        for attempt in range(settings.TOOL_RETRY + 1):
            try:
                resp = requests.request(
                    method, url, headers=headers, timeout=settings.TOOL_TIMEOUT, **kwargs
                )
                if resp.status_code == 404:
                    return None
                if resp.status_code >= 500:
                    raise ToolExecutionError("后台返回 %s" % resp.status_code)
                if resp.status_code >= 400:
                    raise ToolExecutionError("后台拒绝请求 %s: %s" % (resp.status_code, resp.text[:200]))
                return resp.json()
            except requests.Timeout as exc:
                last_error = exc
                if attempt < settings.TOOL_RETRY:
                    time.sleep(0.2 * (attempt + 1))
            except requests.RequestException as exc:
                last_error = exc
                if attempt < settings.TOOL_RETRY:
                    time.sleep(0.2 * (attempt + 1))
        if isinstance(last_error, requests.Timeout):
            raise ToolTimeout(
                "后台请求超时: %s" % path,
                user_message="后台响应超时，结果不确定，我先不给你结论，请稍后重试。",
            )
        raise ToolExecutionError(
            "后台请求失败: %s" % last_error,
            user_message="后台服务暂时不可用，请稍后再试。",
        )

    def get_order(self, order_id: str) -> Optional[Dict[str, Any]]:
        return self._request("GET", "/orders/%s" % order_id)

    def get_logistics(self, order_id: str) -> Dict[str, Any]:
        return self._request("GET", "/orders/%s/logistics" % order_id) or {}

    def coupon_stats(self, user_id: str, days: int) -> Dict[str, Any]:
        return self._request("GET", "/coupons/stats", params={"user_id": user_id, "days": days}) or {"times": 0, "total": 0.0}

    def list_refunds(self, order_id: str) -> List[Dict[str, Any]]:
        return self._request("GET", "/orders/%s/refunds" % order_id) or []

    def create_return(self, order_id: str, user_id: str, reason: str) -> Dict[str, Any]:
        return self._request("POST", "/returns", json={"order_id": order_id, "user_id": user_id, "reason": reason})

    def create_refund(self, order_id: str, user_id: str, amount: float, reason: str) -> Dict[str, Any]:
        return self._request(
            "POST", "/refunds", json={"order_id": order_id, "user_id": user_id, "amount": amount, "reason": reason}
        )

    def issue_coupon(self, user_id: str, order_id: str, amount: float, reason: str) -> Dict[str, Any]:
        return self._request(
            "POST", "/coupons", json={"user_id": user_id, "order_id": order_id, "amount": amount, "reason": reason}
        )

    def update_address(self, order_id: str, user_id: str, address: str) -> Dict[str, Any]:
        return self._request(
            "POST", "/address", json={"order_id": order_id, "user_id": user_id, "address": address}
        )

    def create_ticket(self, user_id: str, order_id: str, reason: str, summary: str) -> Dict[str, Any]:
        return self._request(
            "POST", "/tickets", json={"user_id": user_id, "order_id": order_id, "reason": reason, "summary": summary}
        )

    def audit(self, actor: str, action: str, target: str, result: str, detail: str = "") -> None:
        try:
            self._request(
                "POST",
                "/audit",
                json={"actor": actor, "action": action, "target": target, "result": result, "detail": detail},
            )
        except Exception:
            # 审计写失败不能阻断业务，但要在 trace 里留痕（由调用方记录）
            pass
