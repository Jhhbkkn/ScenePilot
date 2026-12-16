# fast-agent 二开：MCP 原生评测 Agent

> 个人二开 / 扩展项目（基于 [fast-agent](https://fast-agent.ai)），非原创框架。
> 目标：把"端侧评测经历"抽象成可演示、可追问的 **MCP 原生 Agent 工程 + 评测 + 安全** 证据。
> 全部数据为公开/合成场景，**不含任何公司或内部数据**。

架构图与关键取舍见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 能力一览

- 模型接入：OpenAI 兼容端点（当前用中转站 `gpt-6-sol`，也支持 LM Studio 等本地端点），经 fast-agent `generic` provider 接入。
- 自建 MCP Server（FastMCP / stdio）：
  - `generate_test_cases` → 实际工具名 `generate_test_cases`：需求文本 → 结构化用例 JSON。
  - `analyze_log`：日志文本 → 异常分类 + 证据行号。
- Skill/Plugin 编排：`agents/eval_agent.py` 串联"生成 → 执行 → 日志归因 → 结果判定"。
- 安全层：工具 allowlist + 敏感命令/路径拦截 + Prompt Injection 载体扫描。
- 评测：20 条合成用例（含 5 条 Bad Case）+ 离线回归脚本 + trace 记录。
- 端到端 trace 样例：[eval/e2e_trace.template.md](eval/e2e_trace.template.md)。

## 目录结构

```
fast-agent/
├── fastagent.config.yaml     # 配置：generic provider + stdio MCP（0.2.x 文件名）
├── fastagent.secrets.yaml    # API Key（.gitignore 排除，不入库）
├── agents/eval_agent.py      # 编排层（Skill）
├── mcp_server/server.py      # 自建 MCP Server（2 tools）
├── security/policy.py        # 安全策略
├── eval/
│   ├── cases.json            # 20 条合成评测集
│   ├── run_eval.py           # 离线评测脚本
│   ├── last_run.json         # 最近运行结果（生成，.gitignore 排除）
│   └── e2e_trace.template.md # 端到端 trace 样例
├── tests/                    # pytest 单元测试
├── docs/ARCHITECTURE.md      # 架构图与取舍
├── docs/面试问答.md          # 10 个面试问答
└── requirements.txt
```

## 快速开始

### 0. 前置
- Python 3.12+（本机 3.13 已验证）
- 一个 OpenAI 兼容端点与模型（本机当前用中转站 `gpt-6-sol`）

### 1. 安装依赖
```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
```

### 2. 配置模型
在 `fastagent.config.yaml` 配 `generic` provider 的 `base_url`，在 `fastagent.secrets.yaml` 放 `generic.api_key`。模型用 `generic.<model-id>`。

### 3. 离线验证（无需模型）
```bash
.venv/Scripts/python.exe -m pytest -q                    # 单元测试
.venv/Scripts/python.exe eval/run_eval.py                # 20 条评测
.venv/Scripts/python.exe agents/eval_agent.py --dry-run  # 纯工具链路
```

### 4. 端到端（需模型端点可用）
```bash
.venv/Scripts/python.exe agents/eval_agent.py --requirement "支持方言唤醒与多轮对话"
```

## 版本兼容踩坑（面试可讲）

| 坑 | 现象 | 解法 |
|---|---|---|
| 配置文件名 | 写成 `fast-agent.yaml` 不生效，generic 落到默认 ollama | 0.2.x 用 `fastagent.config.yaml` / `fastagent.secrets.yaml`（无横线） |
| mcp 2.x | `ModuleNotFoundError: mcp.server.fastmcp` | 锁 `mcp>=1.8,<2` |
| mcp 1.30 + fast-agent 0.2.25 | `send_request() got unexpected keyword 'progress_callback'` | 已打本地补丁（见"已知限制"） |
| Python 3.13 + anthropic | `TypeError: Cannot instantiate typing.Union` | 用 generic provider 走 OpenAI 路径，避开 anthropic 转换器 |
| 包名 | `import fast_agent` 失败 | 0.2.x 包名是 `mcp_agent`；另需手动装 `Deprecated` |

## 安全说明

- 仓库不含密钥、不含公司数据；合成样例全部来自公开场景抽象。
- `fastagent.secrets.yaml` 与 `.env` 已在 `.gitignore` 中排除。
- 安全策略位于 `security/policy.py`，可独立测试，拒绝原因可写入 trace。

## 已知限制

- **`progress_callback` 补丁未入库**：修补的是 site-packages 里的 `mcp_agent/mcp/mcp_agent_client_session.py`（override 的 `send_request` 加 `**kwargs` 透传给 mcp 1.30）。重建环境后需重新打，或升级 fast-agent 到已修复版本。补丁细节见 `docs/ARCHITECTURE.md`。
- 端到端 trace 目前是单次运行的文本留档；结构化自动 trace 落盘是后续迭代项。

## 项目状态

- [x] MCP Server 2 个工具 + JSON Schema
- [x] Skill 编排链路（端到端跑通，gpt-6-sol）
- [x] 安全策略（allowlist / 敏感拦截）
- [x] 20 条合成评测集 + 离线脚本（20/20）
- [x] 架构图 + 单元测试（13/13）
- [x] 端到端 trace 样例
- [ ] 3 分钟 demo 录屏（需本地录屏）
