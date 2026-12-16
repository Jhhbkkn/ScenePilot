# fast-agent 二开：MCP 原生评测 Agent

> 个人二开 / 扩展项目（基于 [fast-agent](https://fast-agent.ai)），非原创框架。
> 目标：把"斑马端侧评测经历"抽象成可演示、可追问的 **MCP 原生 Agent 工程 + 评测 + 安全** 证据。
> 全部数据为公开/合成场景，**不含任何公司或讯飞内部数据**。

> 架构图与关键取舍见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 能力一览

- 本地推理：LM Studio + Qwen 3.5 量化版（OpenAI 兼容端点），通过 fast-agent `generic` provider 接入。
- 自建 MCP Server（FastMCP / stdio）：
  - `generate_test_cases` → `generate_test_cases`：需求文本 → 结构化用例 JSON。
  - `analyze_log`：日志文本 → 异常分类 + 证据行。
- Skill/Plugin 编排：`agents/eval_agent.py` 串联"生成 → 执行 → 日志归因 → 结果判定"。
- 安全层：工具 allowlist + 敏感命令/路径拦截 + Prompt Injection 载体扫描。
- 评测：20 条合成用例（含 5 条 Bad Case）+ 离线回归脚本 + trace 记录。

## 目录结构

```
fast-agent/
├── fast-agent.yaml          # 配置：LM Studio + stdio MCP
├── agents/eval_agent.py     # 编排层（Skill）
├── mcp_server/server.py     # 自建 MCP Server（2 tools）
├── security/policy.py       # 安全策略（allowlist/拦截）
├── eval/
│   ├── cases.json           # 20 条合成评测集
│   ├── run_eval.py          # 离线评测脚本
│   └── last_run.json        # 最近一次运行结果（生成）
├── tests/                   # pytest 单元测试
├── docs/ARCHITECTURE.md     # 架构图与取舍说明
└── requirements.txt
```

## 快速开始

### 0. 前置

- Python 3.12+（本机 3.13 已验证）
- LM Studio 已下载 Qwen 3.5 量化版，并开启本地服务（默认 `http://localhost:1234/v1`）

### 1. 安装依赖

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
```

### 2. 配置模型

先查 LM Studio 暴露的模型 id：

```bash
curl http://localhost:1234/v1/models
```

把返回的 `data[0].id` 填进 `fast-agent.yaml` 的 `default_model`，替换 `<MODEL_ID>`：

```yaml
default_model: "generic.qwen3.5-xxx"   # 形如 generic.<模型id>
```

### 3. 离线验证（无需模型，先跑通工具与安全层）

```bash
# 单元测试
.venv/Scripts/python.exe -m pytest -q

# 20 条评测
.venv/Scripts/python.exe eval/run_eval.py

# Skill 纯工具链路（dry-run）
.venv/Scripts/python.exe agents/eval_agent.py --dry-run
```

### 4. 端到端（模型就绪后）

```bash
# 交互式
.venv/Scripts/python.exe -m fast_agent agents/eval_agent.py

# 或按 fast-agent CLI 方式
uv run agents/eval_agent.py
```

## 安全说明

- 仓库不含密钥、不含公司数据；合成样例全部来自公开场景抽象。
- `fast-agent.secrets.yaml` 与 `.env` 已在 `.gitignore` 中排除。
- 安全策略位于 `security/policy.py`，可独立测试，拒绝原因写入 trace。

## 项目状态

- [x] MCP Server 2 个工具 + JSON Schema
- [x] Skill 编排链路
- [x] 安全策略（allowlist / 敏感拦截）
- [x] 20 条合成评测集 + 离线脚本
- [x] 架构图 + 单元测试
- [ ] 本地 Qwen 3.5 端到端跑通（等待模型下载完成）
- [ ] trace 归因截图 / 3 分钟 demo 录屏
