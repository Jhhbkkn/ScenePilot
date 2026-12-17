# 架构与执行约束

当前场景扩展参见 [ScenePilot 场景架构](SCENE_ARCHITECTURE.md)。本文保留通用资料与分析底座说明；场景任务使用独立 HTTP 仿真服务与可恢复的多动作子任务。本地模型接入参见 [LM Studio](LM_STUDIO.md)。

```mermaid
flowchart TD
  UI[任务 / 数据 / 配置 / 评测页面] --> API[FastAPI]
  API --> R[任务运行时与检查点]
  C[Prompt + Skill + 工具白名单] --> R
  D[版本化资料与表格快照] --> R
  R --> FA[fast-agent 模型接入]
  FA --> G[主助手]
  G --> K[知识 Agent]
  G --> A[分析 Agent]
  G --> X[执行 Agent]
  R --> MCP[受控 MCP Client / 私有 stdio Server]
  MCP --> T[ToolService / 参数与资料权限检查]
  API --> T
  T --> DB[SQLite / 本地业务记录]
  R --> O[报告 / 图表 / 结构化 Trace]
  API --> E[隔离评测运行器]
  E --> R
  E --> S[确定性断言 / 独立模型评分]
  O --> B[候选 Bad Case]
  B --> H[人工审核与版本修订]
  H --> E
```

## 职责与边界

| 模块 | 责任 |
|---|---|
| `models.py` / `api.py` | Pydantic 共享协议，API 与单用户边界，SSE/事件查询 |
| `runtime.py` | 有界任务循环、专长 Agent 调用、状态与确认、检查点、取消/恢复、产物与 Trace |
| `planner.py` | fast-agent 模型会话和 JSON 动作协议；独立的离线固定流程 |
| `capabilities.py` | 只读可信配置，受控 Skill 内容加载，Prompt/Skill/专长角色组合版本 |
| `gateway.py` / `mcp_server.py` | MCP 初始化、工具发现、超时、调用与错误处理；服务端绑定 workspace/task |
| `tools.py` | 输入/输出协议、工具白名单、选定资料快照检查、受控计算和业务服务 |
| `store.py` | SQLite 原子事务，任务幂等创建、业务写入幂等与回执 |
| `assets.py` / `embeddings.py` | 解析、来源/版本、列概况、关键词或可配置混合检索 |
| `evaluation.py` / `judge.py` | 输入/参考隔离，临时目录复跑、断言评分、独立模型评分、版本比较 |

fast-agent 负责真实模型调用和 Agent 对象；应用根据已验证的 JSON 动作管理工具循环、审批与恢复。新运行时不依赖旧版 `agents/eval_agent.py` 的固定日志演示。实际工具连接使用 MCP SDK，而不是把全部 MCP 权限直接交给模型。

## 任务状态与确认

`queued → running → completed/failed`；可暂停到 `waiting_input`、`waiting_approval`，取消到 `cancelled`。服务关闭/重启把未完成运行标为 `interrupted`，恢复后继续已保存检查点。历史事件查询只读，不重新调用工具。

`prepare_record` 保存草稿，确认哈希覆盖 task_id、workspace、当前草稿；用户修改内容后清除旧确认。`approve` 只允许确认当前等待中的哈希。`submit_record` 在同一 SQLite 事务内检查确认、写入记录并保存回执；响应丢失后重试返回同一回执。这个原子性仅覆盖本地示例服务；未来外部 API 必须自己支持幂等键和状态核对，不能直接套用本地事务的保证。

MCP 子进程只收到服务端绑定的任务 ID 和 workspace。模型参数不能覆盖它们。每次调用重新检查运行状态、工具白名单、参数结构、资源是否在快照中。查询/分析只读本次选定快照。专长 Agent 的权限是专长配置与主任务权限的交集，不能通过委派扩大权限。

## 数据与评分隔离

任务保存原始资料版本、解析块、位置、hash 和配置内容快照；同名新文件不改变旧任务。检索结果带 asset_id/version/chunk_id/location/quote。表格筛选与聚合使用受控操作和 Decimal，报告缺失/非法数值，分组截断显式标记。

评测运行器只接收 `input`；`expected` 只交给后置评分。每条样例创建临时独立数据库和资料副本。Bad Case 的模型回答不会自动变为参考答案，必须人工标注。原任务已发生的用户确认可作为复跑输入事件，在隔离业务副本中执行。公开开发/保留子集通过样例字段固定，不宣称盲测。

版本比较固定数据集、模式、模型标识、工具代码、检索和判定器，允许 Prompt/Skill 配置变化；任何前置条件不同或运行未完成都不计算通过率差值。模型评分保留单独状态、0–4 分及理由，失败不能覆盖确定性断言。Token/费用未知时为 null。

## 兼容性与限制

锁定 fast-agent-mcp 0.2.25 + MCP 1.8.1。较新 MCP 的 `progress_callback` 与旧 fast-agent 客户端签名不兼容；当前组合通过未修改客户端的真实 stdio 协议测试，无需改 site-packages。此方案是兼容基线，不等于推荐长期停留旧依赖；升级需重新验证 SDK、模型动作协议、MCP 和安全边界。

Skill 是应用加载的受控 Markdown，没有直接启用上游原生 Skills/shell。引用不允许越出 capabilities 目录，上传文件和工具返回都不作为高优先级指令。对单用户工作空间、同源请求与可选 Token 做基本约束，不提供多租户 RBAC。任务状态与 Trace 是工程审计，不保存或展示模型隐藏推理。
