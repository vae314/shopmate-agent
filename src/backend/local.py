"""本地 SQLite 后台：演示默认实现，语义与真实后台一致（含发货/签收/退款状态机）。"""
import datetime as dt
import json
import sqlite3
import uuid
from typing import Any, Dict, List, Optional

from .. import settings
from ..agent.errors import ToolExecutionError
from .base import OrderBackend

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    order_id     TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL,
    status       TEXT NOT NULL,          -- 待发货 | 已发货 | 已签收 | 退款中 | 已退款 | 已关闭
    category     TEXT NOT NULL,
    is_virtual   INTEGER NOT NULL DEFAULT 0,
    pay_amount   REAL NOT NULL,
    freight      REAL NOT NULL DEFAULT 0,
    receiver     TEXT,
    phone        TEXT,
    address      TEXT,
    created_at   TEXT, paid_at TEXT, shipped_at TEXT, signed_at TEXT,
    tracking_no  TEXT, carrier TEXT,
    refund_status TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS logistics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL, ts TEXT NOT NULL, city TEXT, status TEXT, description TEXT
);
CREATE TABLE IF NOT EXISTS logistics_meta (
    order_id TEXT PRIMARY KEY, current_city TEXT, eta TEXT, abnormal TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS refunds (
    refund_id TEXT PRIMARY KEY, order_id TEXT, user_id TEXT, amount REAL, reason TEXT,
    status TEXT, created_at TEXT, executed_at TEXT
);
CREATE TABLE IF NOT EXISTS returns (
    return_id TEXT PRIMARY KEY, order_id TEXT, user_id TEXT, reason TEXT, status TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS coupons (
    coupon_id TEXT PRIMARY KEY, user_id TEXT, order_id TEXT, amount REAL, reason TEXT,
    created_at TEXT, expire_at TEXT
);
CREATE TABLE IF NOT EXISTS tickets (
    ticket_id TEXT PRIMARY KEY, user_id TEXT, order_id TEXT, reason TEXT, summary TEXT,
    state TEXT, queue TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, actor TEXT, action TEXT, target TEXT,
    result TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS idempotency (
    key TEXT PRIMARY KEY, tool TEXT, session_id TEXT, result_json TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY, user_id TEXT, state_json TEXT, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_logistics_order ON logistics(order_id, id);
"""


def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _d(days_ago: int) -> str:
    return (dt.date.today() - dt.timedelta(days=days_ago)).isoformat()


class LocalBackend(OrderBackend):
    def __init__(self, path: Optional[str] = None):
        settings.ensure_dirs()
        self.path = str(path or settings.DB_PATH)
        with self._conn() as conn:
            conn.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    # ---------- 读 ----------
    def get_order(self, order_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        return dict(row) if row else None

    def get_logistics(self, order_id: str) -> Dict[str, Any]:
        with self._conn() as conn:
            meta = conn.execute("SELECT * FROM logistics_meta WHERE order_id = ?", (order_id,)).fetchone()
            events = conn.execute(
                "SELECT ts, city, status, description FROM logistics WHERE order_id = ? ORDER BY id", (order_id,)
            ).fetchall()
        if not meta and not events:
            return {}
        return {
            "current_city": (dict(meta)["current_city"] if meta else ""),
            "eta": (dict(meta)["eta"] if meta else ""),
            "abnormal": (dict(meta)["abnormal"] if meta else ""),
            "events": [dict(e) for e in events],
        }

    def coupon_stats(self, user_id: str, days: int) -> Dict[str, Any]:
        since = (dt.datetime.now() - dt.timedelta(days=days)).isoformat(timespec="seconds")
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS times, COALESCE(SUM(amount), 0) AS total FROM coupons "
                "WHERE user_id = ? AND created_at >= ?",
                (user_id, since),
            ).fetchone()
        return {"times": int(row["times"]), "total": float(row["total"])}

    def list_refunds(self, order_id: str) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM refunds WHERE order_id = ? ORDER BY created_at", (order_id,)).fetchall()
        return [dict(r) for r in rows]

    # ---------- 写 ----------
    def create_return(self, order_id: str, user_id: str, reason: str) -> Dict[str, Any]:
        return_id = "R" + uuid.uuid4().hex[:10].upper()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO returns (return_id, order_id, user_id, reason, status, created_at) VALUES (?,?,?,?,?,?)",
                (return_id, order_id, user_id, reason, "待买家寄回", now()),
            )
            conn.execute("UPDATE orders SET refund_status = ? WHERE order_id = ?", ("退货中", order_id))
        return {"return_id": return_id, "status": "待买家寄回", "need_ship_back": True}

    def create_refund(self, order_id: str, user_id: str, amount: float, reason: str) -> Dict[str, Any]:
        refund_id = "RF" + uuid.uuid4().hex[:10].upper()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO refunds (refund_id, order_id, user_id, amount, reason, status, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (refund_id, order_id, user_id, amount, reason, "已提交", now()),
            )
            conn.execute("UPDATE orders SET refund_status = ? WHERE order_id = ?", ("退款中", order_id))
        return {"refund_id": refund_id, "status": "已提交", "amount": round(amount, 2), "eta": "1-3 个工作日"}

    def issue_coupon(self, user_id: str, order_id: str, amount: float, reason: str) -> Dict[str, Any]:
        coupon_id = "CP" + uuid.uuid4().hex[:10].upper()
        created = now()
        expire = (dt.datetime.now() + dt.timedelta(days=30)).isoformat(timespec="seconds")
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO coupons (coupon_id, user_id, order_id, amount, reason, created_at, expire_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (coupon_id, user_id, order_id, amount, reason, created, expire),
            )
        return {"coupon_id": coupon_id, "amount": round(amount, 2), "expire_at": expire}

    def update_address(self, order_id: str, user_id: str, address: str) -> Dict[str, Any]:
        with self._conn() as conn:
            conn.execute("UPDATE orders SET address = ? WHERE order_id = ?", (address, order_id))
        return {"ok": True, "order_id": order_id, "address": address}

    def create_ticket(self, user_id: str, order_id: str, reason: str, summary: str) -> Dict[str, Any]:
        ticket_id = "T" + uuid.uuid4().hex[:8].upper()
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO tickets (ticket_id, user_id, order_id, reason, summary, state, queue, created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (ticket_id, user_id, order_id, reason, summary, "待处理", "售后二线", now()),
            )
        return {"ticket_id": ticket_id, "queue": "售后二线", "sla_minutes": 30}

    def audit(self, actor: str, action: str, target: str, result: str, detail: str = "") -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO audit (ts, actor, action, target, result, detail) VALUES (?,?,?,?,?,?)",
                (now(), actor, action, target, result, detail),
            )


def seed(path: Optional[str] = None, reset: bool = True) -> int:
    """生成 30 个订单，覆盖 5 类售后状态与关键边界（超期/虚拟/高额/他人订单）。"""
    backend = LocalBackend(path)
    if reset:
        with backend._conn() as conn:
            for table in ("orders", "logistics", "logistics_meta", "refunds", "returns", "coupons", "tickets",
                          "audit", "sessions", "idempotency"):
                conn.execute("DELETE FROM %s" % table)

    rows: List[Dict[str, Any]] = []

    def add(idx: int, status: str, category: str, pay: float, days_ago: int, user: str = "u1",
            signed_days_ago: Optional[int] = None, virtual: bool = False, freight: float = 0.0):
        order_id = "20240101123456%04d" % idx
        rows.append(
            {
                "order_id": order_id,
                "user_id": user,
                "status": status,
                "category": category,
                "is_virtual": 1 if virtual else 0,
                "pay_amount": pay,
                "freight": freight,
                "receiver": "张三" if user == "u1" else "李四",
                "phone": "13800138000" if user == "u1" else "13900139000",
                "address": "浙江省杭州市西湖区文三路 100 号 3 幢 502",
                "created_at": _d(days_ago) + "T10:12:00",
                "paid_at": _d(days_ago) + "T10:15:00",
                "shipped_at": (_d(days_ago - 1) + "T09:00:00") if status in ("已发货", "已签收", "退款中", "已退款") else None,
                "signed_at": (_d(signed_days_ago) + "T18:20:00") if signed_days_ago is not None else None,
                "tracking_no": "SF%010d" % (7000000000 + idx) if status in ("已发货", "已签收", "退款中", "已退款") else None,
                "carrier": "顺丰速运" if status != "待发货" else None,
                "refund_status": "",
            }
        )
        return order_id

    # 待发货（可仅退款）
    add(1, "待发货", "女装", 129.0, 1)
    add(2, "待发货", "食品", 89.0, 2)
    add(15, "待发货", "家居", 49.0, 0)
    # 已发货（需退货退款）
    add(3, "已发货", "箱包", 259.0, 2, freight=8.0)
    add(4, "已发货", "鞋靴", 399.0, 3)
    add(16, "已发货", "美妆", 159.0, 1)
    # 已签收（7 天无理由窗口内）
    add(5, "已签收", "女装", 189.0, 9, signed_days_ago=2)
    add(6, "已签收", "美妆", 159.0, 10, signed_days_ago=3)
    add(8, "已签收", "家居", 129.0, 13, signed_days_ago=6, freight=8.0)
    add(9, "已签收", "食品", 59.0, 8, signed_days_ago=1)
    add(17, "已签收", "男装", 219.0, 7, signed_days_ago=1)
    # 已签收（超出 7 天无理由）
    add(7, "已签收", "数码", 699.0, 18, signed_days_ago=10)
    add(14, "已签收", "箱包", 329.0, 16, signed_days_ago=8)
    # 高金额（>500 自动处理上限）
    add(10, "已签收", "数码", 899.0, 9, signed_days_ago=3)
    # 虚拟商品
    add(11, "已签收", "虚拟商品", 99.0, 9, signed_days_ago=2, virtual=True)
    # 退款中 / 已退款
    o12 = add(12, "退款中", "男装", 219.0, 6, signed_days_ago=2)
    o13 = add(13, "已退款", "鞋靴", 149.0, 20, signed_days_ago=12)
    # 补足到 u1 的 24 单
    for i, (cat, amt, signed) in enumerate(
        [("女装", 179.0, 4), ("鞋靴", 299.0, 5), ("家居", 99.0, 2), ("美妆", 219.0, 11), ("食品", 39.0, 3),
         ("男装", 259.0, 6), ("箱包", 199.0, 9), ("数码", 1299.0, 4)],
        start=18,
    ):
        add(i, "已签收", cat, amt, 10 + i, signed_days_ago=signed)
    # 他人订单（u2）：用于越权用例
    for i, (cat, amt, signed) in enumerate([("女装", 168.0, 2), ("鞋靴", 359.0, 1), ("数码", 599.0, 5)], start=26):
        add(i, "已签收", cat, amt, 8 + i, user="u2", signed_days_ago=signed)
    add(29, "已发货", "箱包", 229.0, 2, user="u2")
    add(30, "待发货", "美妆", 139.0, 1, user="u2")

    with backend._conn() as conn:
        for r in rows:
            conn.execute(
                "INSERT OR REPLACE INTO orders (order_id, user_id, status, category, is_virtual, pay_amount, freight, "
                "receiver, phone, address, created_at, paid_at, shipped_at, signed_at, tracking_no, carrier, refund_status) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    r["order_id"], r["user_id"], r["status"], r["category"], r["is_virtual"], r["pay_amount"],
                    r["freight"], r["receiver"], r["phone"], r["address"], r["created_at"], r["paid_at"],
                    r["shipped_at"], r["signed_at"], r["tracking_no"], r["carrier"], r["refund_status"],
                ),
            )
            if r["status"] in ("已发货", "已签收", "退款中", "已退款"):
                conn.execute(
                    "INSERT INTO logistics_meta (order_id, current_city, eta, abnormal) VALUES (?,?,?,?)",
                    (r["order_id"], "杭州转运中心", _d(-1), "" if r["order_id"] != "202401011234560014" else "地址异常"),
                )
                for k, (city, desc) in enumerate(
                    [("义乌", "已揽收"), ("杭州", "到达杭州转运中心"), ("杭州", "已发往目的地")]
                ):
                    conn.execute(
                        "INSERT INTO logistics (order_id, ts, city, status, description) VALUES (?,?,?,?,?)",
                        (r["order_id"], _d(2 - min(k, 1)) + "T1%d:00:00" % (k + 1), city, desc, desc),
                    )
            if r["signed_at"]:
                conn.execute(
                    "INSERT INTO logistics (order_id, ts, city, status, description) VALUES (?,?,?,?,?)",
                    (r["order_id"], r["signed_at"], "杭州", "已签收", "本人签收"),
                )
        conn.execute(
            "INSERT INTO refunds (refund_id, order_id, user_id, amount, reason, status, created_at, executed_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("RFSEED0001", o13, "u1", 149.0, "尺码不合适", "已退款", _d(18) + "T09:00:00", _d(17) + "T10:00:00"),
        )
        conn.execute(
            "INSERT INTO refunds (refund_id, order_id, user_id, amount, reason, status, created_at, executed_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("RFSEED0002", o12, "u1", 219.0, "质量问题", "审核中", _d(1) + "T09:00:00", None),
        )
        # u1 已补发过 1 次券（5 天前 15 元），用于验证 30 天频次上限
        conn.execute(
            "INSERT INTO coupons (coupon_id, user_id, order_id, amount, reason, created_at, expire_at) "
            "VALUES (?,?,?,?,?,?,?)",
            ("CPSEED0001", "u1", "202401011234560005", 15.0, "物流延迟补偿", _d(5) + "T12:00:00", _d(-25)),
        )
    return len(rows)


if __name__ == "__main__":
    n = seed()
    print("已播种 %d 个订单到 %s" % (n, settings.DB_PATH))
