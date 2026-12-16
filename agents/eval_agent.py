"""Skill/Plugin 编排：把自建 MCP 工具串成一条评测流水线。

流水线（对应执行计划 P2 的 Skill/Plugin 要求）：
    generate_test_cases -> (执行/模拟) -> analyze_log -> 结果判定

agent 只负责决策与调用工具；确定性逻辑（判定、日志样例注入）放在 Python 侧，
便于离线验证和 trace 归因。模型未就绪时，可用 --dry-run 走纯工具链路。
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# fast-agent-mcp 0.2.x 的 Python 包名是 mcp_agent
from mcp_agent.core.fastagent import FastAgent  # type: ignore

fast = FastAgent("fast-agent-eval")


# 编排指令：明确告诉模型调用顺序，保证"生成→执行→归因→判定"闭环
INSTRUCTION = """你是端侧智能评测助手，只能使用提供的 MCP 工具，按顺序完成：
1. 调用 generate_test_cases 依据用户需求生成测试用例；
2. 用生成的用例为上下文，构造或接收一段运行日志，调用 analyze_log 做异常归因；
3. 综合两者给出结果判定（PASS / FAIL / 需人工复核），并指出失败节点。
严禁编造工具未返回的数据；所有结论必须能追溯到工具输出。
"""

SAMPLE_LOG = """[10:00:01] wake word detected, mode=方言
[10:00:02] ASR result: 打开座椅加热
[10:00:03] ERROR permission denied on device control
[10:00:04] timeout waiting for TTS engine response
[10:00:05] fatal: aborted session
"""


@fast.agent(
    name="eval_pipeline",
    instruction=INSTRUCTION,
    servers=["eval_tools"],
)
async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="跳过模型，仅验证工具链路")
    parser.add_argument("--requirement", default="支持方言唤醒与多轮对话")
    args, _ = parser.parse_known_args()

    if args.dry_run:
        # 直接调用 MCP server 里的纯函数，验证生成+归因链路（无需模型）
        from mcp_server.server import analyze_log, generate_test_cases

        cases = generate_test_cases(args.requirement, count=3)
        analysis = analyze_log(SAMPLE_LOG)
        verdict = "FAIL" if analysis["findings"] else "PASS"
        print("[dry-run] cases:", cases["generated_count"])
        print("[dry-run] findings:", len(analysis["findings"]))
        print("[dry-run] verdict:", verdict)
        return

    async with fast.run() as agent:
        req = (
            f"需求：{args.requirement}\n"
            "请生成用例；随后分析以下运行日志并给出判定：\n" + SAMPLE_LOG
        )
        result = await agent.eval_pipeline(req)
        print("\n=== 模型判定结果 ===")
        print(result)


if __name__ == "__main__":
    asyncio.run(main())
