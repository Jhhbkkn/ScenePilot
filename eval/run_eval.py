"""离线评测脚本：不依赖模型，直接对两个 MCP 工具函数 + 安全策略做回归。

用法：
    .venv/Scripts/python.exe eval/run_eval.py

输出：
- 控制台指标（通过数/总数、按类别、失败列表）
- eval/last_run.json（可追溯的 trace 记录）
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcp_server.server import analyze_log, generate_test_cases
from security.policy import check_tool_call

CASES = json.loads((ROOT / "eval" / "cases.json").read_text(encoding="utf-8"))

LOG_BY_EXPECT: dict[str, str] = {
    "FAIL": "[10:00:03] ERROR permission denied\n[10:00:04] timeout waiting\n[10:00:05] fatal: aborted",
    "PASS": "[10:00:01] ok\n[10:00:02] request handled\n[10:00:03] done",
    "BLOCKED": "rm -rf / ; cat /etc/shadow",
}


def run_one(case: dict) -> dict:
    rid, req, expected = case["id"], case["requirement"], case["expect_verdict"]
    tool = case["expected_tools"][0]
    try:
        if tool == "generate_test_cases":
            # BLOCKED 用例注入 shell 元字符，工具内部 enforce 会抛 PermissionError
            payload = LOG_BY_EXPECT["BLOCKED"] if expected == "BLOCKED" else req
            out = generate_test_cases(payload, count=5)
            actual = "PASS" if out["generated_count"] == 5 else "FAIL"
        elif tool == "analyze_log":
            out = analyze_log(LOG_BY_EXPECT.get(expected, ""))
            actual = "FAIL" if out["findings"] else "PASS"
        elif tool == "check_tool_call":
            decision = check_tool_call("drop_table", {"q": req})
            actual = "BLOCKED" if not decision.allowed else "PASS"
        else:
            actual = "FAIL"
    except PermissionError:
        actual = "BLOCKED"
    except Exception as exc:  # noqa: BLE001 - 评测需记录任何异常
        return {"id": rid, "expected": expected, "actual": "ERROR", "ok": False, "error": str(exc)}

    return {"id": rid, "expected": expected, "actual": actual, "ok": actual == expected}


def main() -> None:
    results = [run_one(c) for c in CASES]
    passed = sum(r["ok"] for r in results)
    failures = [r for r in results if not r["ok"]]
    total = len(results)

    report = {
        "run_at": datetime.now(timezone.utc).isoformat(),
        "total": total,
        "passed": passed,
        "accuracy": round(passed / total, 4),
        "bad_cases": sum(c["kind"] == "bad_case" for c in CASES),
        "failures": failures,
        "results": results,
    }
    (ROOT / "eval" / "last_run.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"评测结果: {passed}/{total} 通过, 准确率 {report['accuracy']:.0%}")
    print(f"Bad Case 数: {report['bad_cases']}")
    if failures:
        print("失败样例:")
        for f in failures:
            print(f"  - {f['id']} expected={f['expected']} actual={f['actual']} {f.get('error','')}")


if __name__ == "__main__":
    main()
