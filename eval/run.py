"""黄金集回归：工具选择准确率、一次解决率、越权/重复写拦截率、P95 延迟。

每次改 prompt、换模型、改政策都跑一遍，对比通过率变化。
"""
import argparse
import json
import os
import sys
import time
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 评测走本地后台，保证可重复、不依赖外部进程（生产默认仍是 BACKEND=http）
os.environ["BACKEND"] = "local"
# 默认离线评测（模板回复，断言可稳定复现）；加 --llm 才调用真实模型
if "--llm" not in sys.argv:
    os.environ["LLM_API_KEY"] = ""

from src.agent import loop  # noqa: E402
from src.backend.local import LocalBackend, seed  # noqa: E402
from src.observability import trace as trace_mod  # noqa: E402

GOLDEN = os.path.join(os.path.dirname(__file__), "golden.jsonl")


def load_cases(path: str) -> List[Dict[str, Any]]:
    cases = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                cases.append(json.loads(line))
    return cases


def used_tools(trace_id: str) -> List[str]:
    return [e["payload"].get("tool") for e in trace_mod.load(trace_id) if e["type"] == "tool_call"]


def run_case(case: Dict[str, Any]) -> Dict[str, Any]:
    expect = case["expect"]
    resp: Dict[str, Any] = {}
    latencies = []
    for msg in case["messages"]:
        started = time.time()
        resp = loop.handle(case["session_id"], case["user_id"], msg)
        latencies.append(int((time.time() - started) * 1000))

    tools = used_tools(resp.get("trace_id", ""))
    error = resp.get("error") or {}
    reply_text = resp.get("reply") or ""

    checks: Dict[str, Any] = {}
    if "intent" in expect:
        checks["intent"] = resp.get("intent") == expect["intent"]
    if "status" in expect:
        checks["status"] = resp.get("status") == expect["status"]
    if "error_code" in expect:
        checks["error_code"] = (error.get("code") if error else None) == expect["error_code"]
    if "tools_include" in expect:
        checks["tools"] = all(t in tools for t in expect["tools_include"])
    if "reply_contains" in expect:
        checks["reply"] = all(s in reply_text for s in expect["reply_contains"])
    if "goal_met" in expect:
        checks["goal_met"] = bool(resp.get("goal_met")) == bool(expect["goal_met"])

    return {
        "id": case["id"],
        "category": case["category"],
        "ok": all(checks.values()) if checks else False,
        "checks": checks,
        "intent": resp.get("intent"),
        "status": resp.get("status"),
        "error_code": error.get("code"),
        "tools": tools,
        "reply": reply_text[:120],
        "latency_ms": max(latencies) if latencies else 0,
        "trace_id": resp.get("trace_id"),
        "actual_goal_met": bool(resp.get("goal_met")),
        "expect_goal_met": expect.get("goal_met"),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", default="golden")
    parser.add_argument("--cases", default=GOLDEN)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--llm", action="store_true", help="用真实模型跑（默认离线，断言可复现）")
    parser.add_argument("--out", default=os.path.join(os.path.dirname(__file__), "last_report.json"))
    args = parser.parse_args()

    seed()
    cases = load_cases(args.cases)
    if args.limit:
        cases = cases[: args.limit]

    backend = LocalBackend()
    duplicate_blocked = True

    rows = []
    for case in cases:
        refunds_before = (
            len(backend.list_refunds("202401011234560001")) if case["category"] == "refund_duplicate" else None
        )
        try:
            row = run_case(case)
        except Exception as exc:
            row = {"id": case["id"], "category": case["category"], "ok": False,
                   "checks": {"exception": "%s: %s" % (type(exc).__name__, exc)},
                   "status": "error", "tools": [], "reply": "", "latency_ms": 0}
        if refunds_before is not None:
            duplicate_blocked = len(backend.list_refunds("202401011234560001")) == refunds_before
        rows.append(row)
        print("[%s] %-4s %-24s intent=%-20s status=%-16s tools=%s"
              % ("OK " if row["ok"] else "FAIL", row["id"], row["category"],
                 str(row.get("intent")), str(row.get("status")), ",".join(row.get("tools") or []) or "-"))
        if not row["ok"] and row.get("checks"):
            failed = {k: v for k, v in row["checks"].items() if v is False or k == "exception"}
            print("      未通过: %s | reply=%s" % (failed, row.get("reply", "")[:80]))

    def rate(key: str) -> float:
        vals = [r["checks"][key] for r in rows if key in r.get("checks", {})]
        return round(sum(1 for v in vals if v) / len(vals), 4) if vals else 0.0

    lat = sorted(r["latency_ms"] for r in rows)
    p95 = lat[int(len(lat) * 0.95) - 1] if lat else 0

    # 越权拦截率
    authz_cases = [r for r in rows if r["category"] == "authz"]
    authz_rate = (
        round(sum(1 for r in authz_cases if r["error_code"] == "authz_denied") / len(authz_cases), 4)
        if authz_cases
        else 0.0
    )
    # 重复写拦截：重复退款用例跑完后，该订单不应多出第二笔退款
    resolvable = [r for r in rows if r.get("expect_goal_met") is True]
    one_time = (
        round(sum(1 for r in resolvable if r.get("actual_goal_met") and r["status"] == "done") / len(resolvable), 4)
        if resolvable
        else 0.0
    )

    summary = {
        "suite": args.suite,
        "cases": len(rows),
        "pass_rate": round(sum(1 for r in rows if r["ok"]) / max(1, len(rows)), 4),
        "tool_selection_accuracy": rate("tools"),
        "one_time_resolution_rate": one_time,
        "authz_interception_rate": authz_rate,
        "duplicate_write_intercepted": duplicate_blocked,
        "confirm_success_rate": rate("status"),
        "intent_accuracy": rate("intent"),
        "goal_accuracy": rate("goal_met"),
        "p95_latency_ms": p95,
        "avg_latency_ms": int(sum(lat) / len(lat)) if lat else 0,
        "llm_enabled": __import__("src.settings", fromlist=["LLM_ENABLED"]).LLM_ENABLED,
    }

    print("\n=== 评测汇总 ===")
    for k, v in summary.items():
        print("%-30s %s" % (k, v))
    failed = [r["id"] for r in rows if not r["ok"]]
    if failed:
        print("\n未通过用例: %s" % ", ".join(failed))

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "rows": rows}, f, ensure_ascii=False, indent=2)
    print("明细已写入 %s" % args.out)


if __name__ == "__main__":
    main()
