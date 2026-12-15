"""店铺后台模拟服务（FastAPI）。

用途：验证 HTTP 适配器、演示"Agent 与后台进程分离"的部署形态。
真实后台只需提供同样的端点与字段，Agent 侧不用改。
"""
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from src.backend.local import LocalBackend

app = FastAPI(title="Mock Shop Backend", version="1.0.0")
backend = LocalBackend()


class ReturnReq(BaseModel):
    order_id: str
    user_id: str
    reason: str = ""


class RefundReq(BaseModel):
    order_id: str
    user_id: str
    amount: float
    reason: str = ""


class CouponReq(BaseModel):
    user_id: str
    order_id: str
    amount: float
    reason: str = ""


class AddressReq(BaseModel):
    order_id: str
    user_id: str
    address: str


class TicketReq(BaseModel):
    user_id: str
    order_id: str = ""
    reason: str = ""
    summary: str = ""


class AuditReq(BaseModel):
    actor: str
    action: str
    target: str
    result: str
    detail: str = ""


@app.get("/healthz")
def healthz() -> Dict[str, Any]:
    with backend._conn() as conn:
        orders = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    return {
        "ok": True,
        "service": "mock-shop-backend",
        "orders": int(orders),
        "hint": "orders=0 说明还没播种，请运行 python -m mock.seed",
    }


@app.get("/orders/{order_id}")
def get_order(order_id: str) -> Dict[str, Any]:
    order = backend.get_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="order not found")
    return order


@app.get("/orders/{order_id}/logistics")
def get_logistics(order_id: str) -> Dict[str, Any]:
    return backend.get_logistics(order_id)


@app.get("/orders/{order_id}/refunds")
def list_refunds(order_id: str) -> List[Dict[str, Any]]:
    return backend.list_refunds(order_id)


@app.get("/coupons/stats")
def coupon_stats(user_id: str, days: int = 30) -> Dict[str, Any]:
    return backend.coupon_stats(user_id, days)


@app.post("/returns")
def create_return(req: ReturnReq) -> Dict[str, Any]:
    return backend.create_return(req.order_id, req.user_id, req.reason)


@app.post("/refunds")
def create_refund(req: RefundReq) -> Dict[str, Any]:
    return backend.create_refund(req.order_id, req.user_id, req.amount, req.reason)


@app.post("/coupons")
def issue_coupon(req: CouponReq) -> Dict[str, Any]:
    return backend.issue_coupon(req.user_id, req.order_id, req.amount, req.reason)


@app.post("/address")
def update_address(req: AddressReq) -> Dict[str, Any]:
    return backend.update_address(req.order_id, req.user_id, req.address)


@app.post("/tickets")
def create_ticket(req: TicketReq) -> Dict[str, Any]:
    return backend.create_ticket(req.user_id, req.order_id, req.reason, req.summary)


@app.post("/audit")
def audit(req: AuditReq) -> Dict[str, Any]:
    backend.audit(req.actor, req.action, req.target, req.result, req.detail)
    return {"ok": True}


def main() -> None:
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8080)


if __name__ == "__main__":
    main()
