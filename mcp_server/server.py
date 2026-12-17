"""自建 MCP Server（FastMCP）：暴露两个评测工具。

工具 1 generate_test_cases : 需求文本 -> 结构化测试用例 JSON
工具 2 analyze_log         : 日志文本 -> 异常分类 + 证据片段

约定（对应执行计划 P2）：
- 不访问任何公司数据；仅处理调用方传入的文本，输出为公开/合成场景。
- 每个工具内部先过安全策略（security.policy.enforce），越权输入直接拒绝。
- 输入输出均为 JSON，符合 Pydantic Schema（fast-agent 会据此生成 tool schema）。
- 使用 stdio 传输，供 fast-agent 以 command/args 方式拉起。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

# 保证以脚本方式启动时能 import 到同级 security 包
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field

from security.policy import enforce

mcp = FastMCP("fast-agent-eval-tools")


# ----------------------------- Schemas -----------------------------
class TestCase(BaseModel):
    id: str
    title: str
    steps: list[str]
    expected: str
    priority: str = Field(description="P0/P1/P2")


class TestCaseBundle(BaseModel):
    cases: list[TestCase]
    source_requirement: str
    generated_count: int
    requires_review: bool = True
    generator: str = "template"


class LogFinding(BaseModel):
    category: str = Field(description="异常类别：crash/timeout/permission/oom/network/unknown")
    severity: str
    evidence: str
    line_no: int


class LogAnalysis(BaseModel):
    findings: list[LogFinding]
    total_lines: int
    summary: str


# ----------------------------- Tools -----------------------------
# 合成场景：智能座舱语音助手（公开场景，不含任何内部数据）
_SCENARIOS = [
    ("多方言唤醒", "在{mode}下用方言说唤醒词，检查是否触发", "助手正确唤醒并进入聆听态", "P0"),
    ("TTS 播报", "触发一次{mode}播报请求，检查音频输出与文本一致性", "播报文本正确、无乱码、无明显断点", "P1"),
    ("多轮对话", "在{mode}下连续发起 3 轮对话，检查上下文保持", "第 3 轮仍能引用第 1 轮槽位", "P0"),
    ("噪声鲁棒", "在{mode}下叠加背景噪声后下发指令", "识别率不低于基线 10 个百分点", "P2"),
]


@mcp.tool()
def generate_test_cases(requirement: str, count: int = 4, domain: str = "语音助手") -> dict:
    """根据需求文本生成结构化测试用例（合成场景，模板化可复现）。

    Args:
        requirement: 需求描述文本（如"支持方言唤醒与多轮对话"）
        count: 期望生成的用例条数（1-20）
        domain: 业务域标签，仅用于标注
    """
    enforce("generate_test_cases", {"requirement": requirement, "count": count, "domain": domain})
    count = max(1, min(int(count), 20))
    keywords = [w for w in ("方言", "唤醒", "TTS", "多轮", "噪声", "播报") if w in (requirement or "")]
    focus = "、".join(keywords) if keywords else "通用能力"

    cases: list[dict] = []
    for i in range(count):
        title_tpl, steps_tpl, expected, priority = _SCENARIOS[i % len(_SCENARIOS)]
        mode = focus if i % 2 == 0 else "默认配置"
        cases.append(
            {
                "id": f"TC-{i + 1:03d}",
                "title": f"[{domain}] {title_tpl}",
                "steps": [f"准备{mode}环境", steps_tpl.format(mode=mode), "记录实际结果"],
                "expected": expected,
                "priority": priority,
            }
        )
    return TestCaseBundle(cases=cases, source_requirement=requirement, generated_count=len(cases)).model_dump()


# 每条规则：类别 -> (正则, 严重度)
_RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("crash", re.compile(r"(segfault|fatal|abort|SIGSEGV|Traceback|panic)", re.I), "high"),
    ("oom", re.compile(r"(out of memory|OOM|memory limit exceeded|内存不足)", re.I), "high"),
    ("timeout", re.compile(r"(timeout|timed out|deadline exceeded|超时)", re.I), "medium"),
    ("permission", re.compile(r"(permission denied|unauthorized|403|forbidden)", re.I), "medium"),
    ("network", re.compile(r"(connection refused|DNS|ECONNRESET|网络不可达)", re.I), "medium"),
]


@mcp.tool()
def analyze_log(log: str) -> dict:
    """分析日志文本，输出异常分类与证据行（合成/公开样例）。

    Args:
        log: 待分析的日志文本
    """
    enforce("analyze_log", {"log": log})
    lines = (log or "").splitlines()
    findings: list[dict] = []
    for idx, line in enumerate(lines, start=1):
        for category, pattern, severity in _RULES:
            if pattern.search(line):
                findings.append(
                    {
                        "category": category,
                        "severity": severity,
                        "evidence": line.strip()[:200],
                        "line_no": idx,
                    }
                )
                break  # 一行只归一类，避免重复计数

    if not findings:
        summary = "未命中已知异常模式；证据不足，不能据此判定业务通过"
    else:
        cats = sorted({f["category"] for f in findings})
        summary = f"命中 {len(findings)} 处异常，类别：{', '.join(cats)}"

    return LogAnalysis(findings=findings, total_lines=len(lines), summary=summary).model_dump()


if __name__ == "__main__":
    mcp.run(transport="stdio")
