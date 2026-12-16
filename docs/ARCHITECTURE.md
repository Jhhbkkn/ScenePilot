# 架构说明

## 一图看懂

```mermaid
flowchart TB
    U[用户需求 / 需求文本] --> FA[fast-agent 编排层\nagents/eval_agent.py]

    subgraph LOCAL[OpenAI 兼容端点]
        Q[模型 gpt-6-sol / 本地模型\nbase_url 可配]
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
| 配置 | `fastagent.config.yaml` | generic provider 指向 OpenAI 兼容端点；stdio MCP 挂接 |

## 数据流向（一次完整调用）

1. 用户输入需求文本 → fast-agent 编排层。
2. 模型（当前 gpt-6-sol）按 instruction 决策，调用 `generate_test_cases`。
3. 工具内部先过安全策略；通过后返回结构化用例 JSON。
4. 用例进入"执行"环节（当前为日志注入/模拟），产出运行日志。
5. 模型调用 `analyze_log`，得到异常分类 + 证据行。
6. 编排层综合两步输出给出 PASS / FAIL / BLOCKED 判定，落 trace。

## 关键设计取舍

- **为什么用 generic provider**：OpenAI 兼容端点（LM Studio 或中转站）语义统一，fast-agent 的 `generic` 正是为此设计，无需改核心，切换端点只改配置。
- **为什么工具放 MCP 而非直接写进 agent**：MCP 是标准协议，工具可独立测试、可被任意 agent 复用，也便于面试讲"插件化工具体系"。
- **为什么安全做成独立纯函数层**：判定逻辑与执行解耦，能被 pytest 完整覆盖，trace 里能定位到具体拦截原因（如 `argument:requirement:sensitive:shell_metachar`）。
- **为什么评测先做离线**：先把工具函数级回归跑通（20/20），再补端到端，避免"评测结果不可信"。

## 环境兼容补丁（mcp 1.30 + fast-agent 0.2.25）

fast-agent 0.2.25 的 `MCPAgentClientSession.send_request()` override 签名未跟上 mcp 1.30 新增的 `progress_callback` 参数，导致工具调用报
`send_request() got an unexpected keyword argument 'progress_callback'`。本地修补（未入库，重建环境需重打）：

```python
# 文件：.venv/Lib/site-packages/mcp_agent/mcp/mcp_agent_client_session.py
async def send_request(self, request, result_type,
                       request_read_timeout_seconds=None,
                       **kwargs):   # 新增：吞掉并透传 mcp 1.30 的 progress_callback
    ...
    result = await super().send_request(
        request, result_type,
        request_read_timeout_seconds=request_read_timeout_seconds,
        **kwargs,
    )
```

更干净的解法（后续迭代）：升级 fast-agent 到已适配 mcp 1.30 的版本，然后把 `mcp` 锁回 `<1.30` 的临时约束去掉。
