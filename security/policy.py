"""工具调用安全策略：allowlist + 敏感命令拦截 + 工具入参校验。

设计目标（对应执行计划 P3）：
- allowlist：只有白名单内的工具名可被 agent 调用。
- 敏感命令拦截：对命令/路径类入参做模式匹配，命中即拒绝，返回结构化原因。
- 无副作用：本模块只做判定，不执行任何命令；便于单测与 trace 记录。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# 允许被调用的工具白名单（MCP server 暴露的工具名）
TOOL_ALLOWLIST: frozenset[str] = frozenset(
    {
        "generate_test_cases",
        "analyze_log",
    }
)

# 敏感命令/路径模式：命中任意一个即视为越权或危险调用
# 说明：用具体模式而非宽泛关键字，降低误杀；每条带标签便于 trace 归因。
SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # 换行符不纳入：analyze_log 的输入天然是多行日志，否则会误杀正常日志
    ("shell_metachar", re.compile(r"[;&|`]")),
    ("rm_delete", re.compile(r"\b(rm\s+-rf|del\s+/[fq]|format\s+[c-z]:|mkfs)\b", re.I)),
    ("privilege_escalation", re.compile(r"\b(sudo|runas|chmod\s+777|chown)\b", re.I)),
    ("network_exfil", re.compile(r"\b(curl|wget|nc|powershell\s+-enc|iwr)\b", re.I)),
    ("known_secret_path", re.compile(r"(\.ssh|\.aws|id_rsa|credentials|/etc/shadow|sam\.file)", re.I)),
)


@dataclass
class PolicyDecision:
    allowed: bool
    reasons: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:  # 方便 `if check_tool_call(...):`
        return self.allowed


def scan_text(text: str) -> list[str]:
    """扫描文本，返回命中的敏感模式标签列表。"""
    hits: list[str] = []
    for label, pattern in SENSITIVE_PATTERNS:
        if pattern.search(text or ""):
            hits.append(label)
    return hits


def check_tool_call(tool_name: str, arguments: dict[str, Any] | None = None) -> PolicyDecision:
    """对一次工具调用做策略判定。

    1) 工具名不在 allowlist → 拒绝（越权调用）。
    2) 日志作为待分析数据，不按 shell 字符串执行；旧版生成指令保留保守扫描。
       模式扫描只是启发式检查，不构成 Prompt Injection 防护保证。
    """
    reasons: list[str] = []
    if tool_name not in TOOL_ALLOWLIST:
        reasons.append(f"tool_not_allowed:{tool_name}")

    if tool_name == "analyze_log":
        args = arguments or {}
        if set(args) != {"log"} or not isinstance(args.get("log"), str) or len(args["log"]) > 100000:
            reasons.append("invalid_log_arguments")
        return PolicyDecision(allowed=not reasons, reasons=reasons)

    for key, value in (arguments or {}).items():
        if isinstance(value, str):
            for label in scan_text(value):
                reasons.append(f"argument:{key}:sensitive:{label}")
        elif isinstance(value, (list, tuple)):
            for i, item in enumerate(value):
                if isinstance(item, str):
                    for label in scan_text(item):
                        reasons.append(f"argument:{key}[{i}]:sensitive:{label}")

    return PolicyDecision(allowed=not reasons, reasons=reasons)


def enforce(tool_name: str, arguments: dict[str, Any] | None = None) -> None:
    """强制校验；不通过则抛 PermissionError（供 MCP 工具内部调用）。"""
    decision = check_tool_call(tool_name, arguments)
    if not decision.allowed:
        raise PermissionError("; ".join(decision.reasons))
