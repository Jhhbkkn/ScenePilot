# 端到端 Trace 样例（真实运行结果，2026-12-16）

> 本文件记录一次真实的端到端流水线运行，供面试讲解"生成 → 执行 → 归因 → 判定"链路与失败节点。
> 运行命令：`python agents/eval_agent.py --requirement "支持方言唤醒与多轮对话"`
> 模型：gpt-6-sol（enjoyapi.top 中转站 OpenAI 兼容端点），via fast-agent generic provider

## 输入

- 需求："支持方言唤醒与多轮对话"
- 运行日志（合成样例）：

```
[10:00:01] wake word detected, mode=方言
[10:00:02] ASR result: 打开座椅加热
[10:00:03] ERROR permission denied on device control
[10:00:04] timeout waiting for TTS engine response
[10:00:05] fatal: aborted session
```

## 链路节点

| 步骤 | 工具/动作 | 输出摘要 | 可追溯证据 |
|---|---|---|---|
| 1. 需求解析 | 模型决策调用 `generate_test_cases` | tool_call arguments: `{"count":5,"domain":"端侧智能","requirement":"..."}` | TOOL CALL 日志 |
| 2. 用例生成 | MCP tool `generate_test_cases` | 4 条用例 TC-001~004，覆盖方言唤醒/TTS/多轮/噪声 | TOOL RESULT JSON |
| 3. 日志归因 | MCP tool `analyze_log` | 3 处异常：permission(line 5) / timeout(line 6) / crash(line 7) | findings JSON + 行号 |
| 4. 结果判定 | 模型综合 | **FAIL** + 用例对照表 + 失败节点 | 最终 assistant 回复 |

## 失败节点讲解（面试话术）

- **判定**：FAIL。方言唤醒有成功证据（10:00:01/02），但会话在首轮后中止，多轮对话无法完成。
- **三个异常及其证据行**：
  - 10:00:03 `permission denied` — 设备控制权限被拒（工具 analyze_log 归类 permission/medium）
  - 10:00:04 `timeout` — TTS 引擎响应超时（归类 timeout/medium）
  - 10:00:05 `fatal: aborted` — 会话中止（归类 crash/high）
- **诚实的边界**：模型明确指出"日志能确定这三个异常及顺序，但不足以断定权限错误或 TTS 超时哪一个导致会话中止"——这是刻意保留的不确定性，避免编造因果。

## 关键观察

- 模型自主完成了两次工具调用的编排，未人工干预。
- 工具输入输出都是结构化 JSON，可被单测和回归脚本直接验证（见 `tests/`）。
- 安全策略层在工具内部执行，越权/注入输入会被拦截并记录原因（见 `eval/cases.json` 的 BLOCKED 用例）。
