# ScenePilot｜智能交互任务执行与诊断系统

基于 [fast-agent](https://github.com/evalstate/fast-agent) 的个人二开项目。用户上传资料、提出目标，助手检索依据、分析表格，通过受控 MCP 工具生成报告和待确认的业务记录。知识检索、数据分析、任务执行三个 Agent 可以独立选择，也可以由主助手调用。

重点扩展是任务运行底座、资料与版本管理、Prompt/Skill 装配、确认与恢复、Trace、独立评测和 Bad Case 回流。上游提供模型接入能力；本项目通过 MCP SDK 连接私有 stdio 工具服务。原有两工具评测演示保留为历史示例，业务入口已经迁移到 `assistant_app`。


当前业务主线为迎宾交互仿真：规范 Agent 核对规则，执行与恢复 Agent 按一次确认的范围操作，诊断 Agent 核验回执和事件。另有工业工位只读适配。任务状态与 PASS/FAIL/INCONCLUSIVE 分别展示，仿真规则不代表企业内部协议。

```powershell
# 两个终端分别启动
.\.venv-workbench\Scripts\python.exe -X utf8 -m assistant_app --data var/simulator simulator
.\.venv-workbench\Scripts\python.exe -X utf8 -m assistant_app --data var/workbench serve
# 实际本地模型 + MCP + HTTP，批准本次隔离计划
.\.venv-workbench\Scripts\python.exe -X utf8 -m assistant_app --data var/scene-demo scene-demo --mode model --approve
```

[开发计划](docs/DEVELOPMENT_PLAN.md) · [场景架构](docs/SCENE_ARCHITECTURE.md) · [LM Studio 配置与验证](docs/LM_STUDIO.md)

## 外部助手测试与回归

ScenePilot 已接入独立运行的 Home Assistant，对原生规则助手和项目自建的本地 Qwen Conversation 适配器执行中文任务测试。通过真实 HTTP/WebSocket 采集软件灯光实体的状态与事件，支持故障注入、证据不足判定、Bad Case 审核、隔离复跑与报告比较。

已部署的本机实验环境可通过下列命令启动，运行环境与日志统一位于 D 盘：

```powershell
.\.venv-workbench\Scripts\python.exe integrations/home_assistant/start_lab.py
```

打开 `http://127.0.0.1:8767` 的“评测与回归”。[运行说明](integrations/home_assistant/README.md) · [完整实测与边界](docs/HA_ASSIST_VALIDATION.md)。测试设备为软件实体，断流与故障均明确标注；审核验收记录不称为人工标注。

## 本地运行

使用 Python 3.13，在 PowerShell 执行：

```powershell
python -m venv .venv-workbench
.venv-workbench/Scripts/python.exe -m pip install -r requirements.lock
.venv-workbench/Scripts/python.exe -m assistant_app serve
```

打开 <http://127.0.0.1:8765>，点击“导入演示资料”，选择示例任务即可体验。接口文档在 <http://127.0.0.1:8765/docs>。默认离线固定流程无需模型密钥；模型规划默认连接本机 LM Studio 的 Qwen，读取 `fastagent.lmstudio.config.yaml`；原云端配置保留。场景任务还需单独启动仿真服务，详见 [本地模型接入](docs/LM_STUDIO.md)。

密钥使用被 Git 忽略的 `fastagent.secrets.yaml`：

```yaml
generic:
  api_key: "YOUR_KEY"
```

也可设置 `GENERIC_API_KEY`，并修改配置中的 `generic.base_url`、`default_model`。`TASK_DESK_MODEL` 可覆盖模型名；`TASK_DESK_MODEL_CONFIG` 指定配置文件。旧版本不展开 YAML 内的 `${ENV_VAR}`，不要把环境变量占位符当成实际密钥。

## 已实现的闭环

| 入口 | 能力 |
|---|---|
| 任务工作台 | 任务历史、状态、补充信息、草稿编辑与确认、取消、失败恢复、报告/图表下载、Trace |
| 资料与数据 | MD/TXT、文本 PDF、CSV/JSON；解析预览、去重、版本、原始文件、列类型与缺失值概况 |
| 业务助手 | 主助手 + 三个专长 Agent；角色 Prompt、按需读取的 SKILL.md、工具白名单、输出约定、资料范围 |
| 评测与回归 | 独立输入与参考断言、隔离前置数据、分类结果、版本比较、人工审核 Bad Case、可选独立模型评分 |
| 工具与可靠性 | 17 个受控 MCP 工具（8 个通用 + 9 个场景）；本地业务 API；草稿哈希确认、原子幂等写入、检查点、重启后中断恢复 |

模型模式由 fast-agent 分别创建主助手与专长 Agent，选择结构化动作，再交给应用执行工具。离线模式是确定性演示，不具有自然语言规划能力，也不代表模型协作效果。

默认关键词检索包含中文二元切词与来源引用。可显式配置 OpenAI 兼容 embedding 接口启用混合检索；索引/调用失败会记录关键词回退。[中文检索实测](docs/RETRIEVAL_EVALUATION.md)已覆盖26份自建语料、72条中文查询：关键词 / 当前Nomic纯向量 / 当前混合的 Recall@5 为95.31% / 56.25% / 94.53%。因此保留关键词默认；这些数字不代表生产检索质量。

```powershell
.\.venv-workbench\Scripts\python.exe -X utf8 -m assistant_app retrieval-eval --output var/retrieval-zh.json
```

## 命令行演示与验证

```powershell
# 真实 stdio MCP；本地示例记录的确认后写入
.venv-workbench/Scripts/python.exe -X utf8 -m assistant_app --data var/demo demo --record --approve

# 40 条独立工具/任务样例，不调用模型
.venv-workbench/Scripts/python.exe -X utf8 -m assistant_app --data var/regression eval

# 真实模型任务（筛掉工具单测样例；会调用模型）
.venv-workbench/Scripts/python.exe -X utf8 -m assistant_app --data var/model-eval eval --mode model

.venv-workbench/Scripts/python.exe -m pytest -q
```

运行产物位于指定数据目录的 `reports/`。回归断言失败退出码为 1。`eval/run_eval.py` 已改为新评测入口，旧 `eval/cases.json` 只作历史材料，不再根据预期标签生成输入。

`eval --split development/heldout` 可分别运行 30/10 条公开子集；保留子集不是隐藏测试。`--llm-judge` 额外调用无工具的评分 Agent，评分和确定性断言分别展示，模型评分不能把断言失败改成通过。真实模型用量暂未由适配层可靠获取，保留 `null`。

## 部署与边界

```powershell
Copy-Item .env.example .env
docker compose up --build -d
```

本轮以本地运行交付，容器不属于开发验收项。上述 Compose 是可选部署配置，使用命名卷且只绑定本机；secrets 文件不进入镜像。容器 CI 仅手动触发，未将未实跑内容记为通过。日常运行请使用前文的本地双服务命令。

服务按单实例、单用户设计，SQLite WAL + 单 worker，默认两条并发任务、最多 30 条排队/执行任务；fast-agent 0.2.x 模型会话在进程内串行。任务超时默认 300 秒，可用 `TASK_DESK_TASK_TIMEOUT` 调整。同一数据目录不能同时启动 CLI 和 API 实例。

`TASK_DESK_TOKEN` 启用 Bearer Token。`X-Workspace` 是同一用户的数据分组，不是多租户认证或企业权限系统。首版只处理用户选中的资料快照和已注册工具，不提供 shell、浏览器、任意代码/SQL 或任意 URL 调用。外部公司 API 需要明确接口和凭据后另写连接器；当前业务写入落在本地示例服务。

默认单文件 2 MiB、表格 20,000 行、PDF 200 页；扫描 PDF 需另做 OCR。业务日志中的分号或命令文本仅作为数据分析，权限依赖工具白名单、结构校验和资源检查。提示词约束或正则扫描不能保证彻底消除提示注入。

## 代码与说明

- [架构与执行约束](docs/ARCHITECTURE.md)
- [三分钟演示与 API 用法](docs/DEMO.md)
- [配置、检索与业务 Agent 扩展](docs/EXTENDING.md)
- [验证记录与证据](docs/VALIDATION.md)
- [面试问答与简历表述](docs/面试问答.md)

`assistant_app/` 是产品和运行时，`capabilities/` 是 Prompt/Skill/业务配置，`demo/` 是合成资料，`eval/assistant_cases.json` 是独立回归集，`tests/` 覆盖协议、权限、确认、故障恢复和评分隔离。运行数据、密钥和日志均不入库。
