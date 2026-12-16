# 架构说明

## 一图看懂

```mermaid
flowchart TB
    U[用户需求 / 需求文本] --> FA[fast-agent 编排层\nagents/eval_agent.py]

    subgraph LOCAL[本地推理 LM Studio]
        Q[Qwen 3.5 量化版\nhttp://localhost:1234/v1]
    end

    subgraph TOOLS[自建 MCP Server (FastMCP, stdio)]
        T1[generate_test_cases\n需求→用例JSON]
        T2[analyze_log\n日志→异常分类+证据]
    end

    subgraph SEC[安全层 security/policy.py]
        AL[工具 allowlist]
        SI[敏感命令/路径拦截]
        PI[Prompt Injection 载体拦截]
    end

    FA -->|generic provider| Q
    FA -->|mcp.servers.eval_tools| T1 & T2
    T1 & T2 --> SEC
    SEC -->|放行/拒绝| T1 & T2

    T1 --> R[生成用例]
    R --> EX[执行/日志注入]
    EX --> T2
    T2 --> V[结果判定 PASS/FAIL/BLOCKED]
    V --> TR[trace + 评测报告]

    style Q fill:#e1f0ff,stroke:#3b82f6
    style SEC fill:#fff0f0,stroke:#ef4444
    style TR fill:#e8f8ee,stroke:#22c55e
```

## 分层职责

| 层 | 文件 | 职责 |
|---|---|---|
| 编排层 | `agents/eval_agent.py` | 用 `@fast.agent(servers=["eval_tools"])` 声明工具，编排"生成→执行→归因→判定"链路 |
| 工具层 | `mcp_server/server.py` | FastMCP stdio server，暴露 2 个 JSON Schema 工具 |
| 安全层 | `security/policy.py` | allowlist + 敏感模式扫描，纯函数判定，可单测 |
| 评测层 | `eval/` | 20 条合成用例 + 离线评测脚本 + trace 记录 |
| 配置 | `fast-agent.yaml` | generic provider 指向 LM Studio；stdio MCP 挂接 |

## 数据流向（一次完整调用）

1. 用户输入需求文本 → fast-agent 编排层。
2. 模型（Qwen 3.5）按 instruction 决策，调用 `generate_test_cases`。
3. 工具内部先过安全策略；通过后返回结构化用例 JSON。
4. 用例进入"执行"环节（当前为日志注入/模拟），产出运行日志。
5. 模型调用 `analyze_log`，得到异常分类 + 证据行。
6. 编排层综合两步输出给出 PASS / FAIL / BLOCKED 判定，落 trace。

## 关键设计取舍

- **为什么用 generic provider**：LM Studio 提供 OpenAI 兼容端点，fast-agent 的 `generic` 正是为此设计，无需改核心。
- **为什么工具放 MCP 而非直接写进 agent**：MCP 是标准协议，工具可独立测试、可被任意 agent 复用，也便于面试讲"插件化工具体系"。
- **为什么安全做成独立纯函数层**：判定逻辑与执行解耦，能被 pytest 完整覆盖，trace 里能定位到具体拦截原因（如 `argument:requirement:sensitive:shell_metachar`）。
- **为什么评测先做离线**：本地模型 tool calling 稳定性未知，先把工具函数级回归跑通，模型就绪后再补端到端，避免"评测结果不可信"。
