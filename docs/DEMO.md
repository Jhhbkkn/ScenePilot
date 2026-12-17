# 演示与 API

## ScenePilot 本地模型演示

按 [LM Studio 说明](LM_STUDIO.md) 启动本机 Qwen、独立仿真服务和工作台。网页默认显示当前模型 `qwen/qwen3.5-9b`。

1. 选择“迎宾交互仿真”，输入检查目标，可导入场景规则资料。
2. 提交后规范 Agent 核对配置，展示目标、规则版本、事件范围与预算。修改计划会撤销旧确认。
3. 点击“确认计划并自动执行”。执行 Agent 准备会话、触发合成事件、查询回执；诊断 Agent 采集和核验事件。
4. 展示任务状态、业务判定、角色交接、事件时间线与下载文件。明确说明事件毫秒为仿真业务时间。
5. 在“仿真环境与事件范围”切换响应丢失、反馈缺失等条件，观察实际工具路径变化。故障条件不会传给 Agent。
6. 选择“工业工位只读核验”，验证相同运行时可以检查已有任务，工具不下发设备控制。

四条命令行复现：

```powershell
.\.venv-workbench\Scripts\python.exe -X utf8 -m assistant_app --data var/demo-normal scene-demo --mode model --approve
.\.venv-workbench\Scripts\python.exe -X utf8 -m assistant_app --data var/demo-recovery scene-demo --mode model --approve --condition response_lost
.\.venv-workbench\Scripts\python.exe -X utf8 -m assistant_app --data var/demo-missing scene-demo --mode model --approve --condition feedback_missing
.\.venv-workbench\Scripts\python.exe -X utf8 -m assistant_app --data var/demo-industrial scene-demo --mode model --approve --scenario industrial --goal '只读核验工位已有任务的回执、执行和反馈，交付证据诊断报告'
```

问题单演示额外加 `--record`，会在生成草稿后再次暂停；`--approve-issue` 是另一次明确批准，仅用于自建演示。执行计划确认不能替代问题单确认。

场景接口包括 `/api/scenes`、`/api/scene-environments`、`/api/tasks/{id}/scene-plan`；复用原任务、确认、事件与产物接口。`/docs` 动态展示当前 OpenAPI。评测 suite 使用 `scene` 或 `scene_bad_cases`，本地模型类型为 `model`。

## 三分钟网页演示

1. 启动服务并打开 <http://127.0.0.1:8765>，点击“导入演示资料”。所有资料均为合成数据。
2. 点击“查找资料依据”，执行离线演示。在 Trace 的 `search_documents` 结果中查看原文、来源版本和位置，下载报告。
3. 点击“分析表格数据”。演示 CSV 共 6 行；permission 的 duration 合计 40，timeout 合计 30 且缺失 1 行，network 合计 10。展示 `analyze_table` 的 Decimal 计算、缺失值和图表。
4. 点击“生成处理草稿”。页面暂停在待确认；编辑标题并保存，再确认提交。Trace 显示当前草稿确认和真实提交回执；查看历史 Trace 不会产生新的记录。
5. 在“能力与业务助手”查看三个专长配置的 Prompt 和 Skill。切换模型规划后可用下面的目标验证真实协作。
6. 在“评测与回归”运行离线工具/流程评测，查看 40 条分项断言。任务详情可记录 Bad Case，随后人工审核参考断言，再运行已审核数据集。新建的候选样例不会自动纳入回归。

真实协作目标：

> 委派知识检索 Agent 查接口 403 的处理规范，委派数据分析 Agent 按 category 汇总 duration 并报告缺失值，再委派任务执行 Agent 生成有依据的处理草稿；等待我确认后提交，最后给出引用和回执。

实际已有完整三专长模型演示的 [结构化证据](evidence/model-full.json)。模型耗时和选择步骤有波动，默认超时 300 秒；需要时设置 `TASK_DESK_TASK_TIMEOUT`。失败可以从保存的状态恢复，不会把失败显示为成功。

## API 快速体验（PowerShell）

```powershell
$taskDeskUrl = 'http://127.0.0.1:8765'
$taskDeskHeaders = @{ 'X-Workspace' = 'demo-api' }
# 配置了 Token 时加入：$taskDeskHeaders.Authorization = 'Bearer YOUR_TOKEN'
$taskDeskAssets = Invoke-RestMethod -Method Post -Uri "$taskDeskUrl/api/demo" -Headers $taskDeskHeaders
$taskDeskBody = @{
  goal = '查询接口403处理办法，按category汇总duration并生成处理草稿'
  asset_ids = @($taskDeskAssets.id)
  mode = 'offline'
  transport = 'mcp'
  options = @{query='接口 403'; group_by='category'; value_column='duration'; create_record=$true}
} | ConvertTo-Json -Depth 10
$taskDeskTask = Invoke-RestMethod -Method Post -Uri "$taskDeskUrl/api/tasks" -Headers $taskDeskHeaders -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($taskDeskBody))
Invoke-RestMethod -Uri "$taskDeskUrl/api/tasks/$($taskDeskTask.id)" -Headers $taskDeskHeaders
```

状态到 `waiting_approval` 后获取最新草稿并确认：

```powershell
$taskDeskTask = Invoke-RestMethod -Uri "$taskDeskUrl/api/tasks/$($taskDeskTask.id)" -Headers $taskDeskHeaders
$taskDeskApproval = @{approval_hash=$taskDeskTask.approval_hash} | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "$taskDeskUrl/api/tasks/$($taskDeskTask.id)/approve" -Headers $taskDeskHeaders -ContentType 'application/json' -Body $taskDeskApproval
Invoke-RestMethod -Uri "$taskDeskUrl/api/business/records" -Headers $taskDeskHeaders
```

接口完整参数与响应见 `/docs`；上传使用 multipart 字段 `file`。任务创建可传 `Idempotency-Key` 请求头；同键不同请求返回 409。`/api/tasks/{id}/events` 只读，`/stream` 提供 SSE。`/draft` 修改草稿，`/input` 补充信息，`/resume` 恢复失败/中断任务，`/cancel` 取消。`/api/assets/{id}/source` 下载固定版本的原始资料，`/api/artifacts/{id}` 下载产物。

## 模型与工具演示的区别

离线演示固定调用顺序和参数，只验证工具、协议和状态机；Trace 中的 specialist 标签不代表实际模型委派。模型模式会分别调用 fast-agent 主助手和专长对象，Trace 具有 `specialist_started/decided/finished` 事件。不要把离线结果描述成模型推理准确率。

旧 `agents/eval_agent.py` 仍是固定合成日志的教学示例，生成用例是待人工审核的模板草稿，不能代表真实系统执行或生产数据。新的项目展示以网页和 `python -m assistant_app` 为准。
