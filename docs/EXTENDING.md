# 业务 Agent 与检索配置

## 用 Prompt 和 Skill 扩展

现有检索、表格分析或本地记录工具足够时，新增 YAML、Prompt、Skill 即可装配一个业务助手。复制 `capabilities/agents/research.yaml` 为 `document_reviewer.yaml`，修改 id、name、description、prompt、skills、tools。例如：

```yaml
id: document_reviewer
name: 文档核验助手
description: 从用户选定资料中核对结论并标注冲突
prompt: prompts/document_reviewer.md
skills: [document_research]
tools: [read_skill, search_documents, read_asset]
max_steps: 8
allowed_asset_kinds: [document]
output_contract: 给出结论、引用原文、版本和位置；冲突列出双方依据，证据不足时明确说明。
evaluation_categories: [documents]
```

添加对应 Prompt 文件，刷新页面后选择新助手。Skill 位于 `capabilities/skills/<name>/SKILL.md`，带 `name/description` frontmatter，正文描述适用任务、输入、步骤、输出与失败处理。模型按需通过 `read_skill` 读取。配置是开发者维护的可信代码资产，不支持网页上传执行型 Skill。

`tools` 只能选已注册名称，`allowed_asset_kinds` 限定资料类型，实际资料 ID 由用户创建任务时选择并固定。`output_contract` 进入模型上下文；`evaluation_categories` 是供维护者查找配套评测的描述元数据，不会自动生成评分样例。新增独立样例仍需编写并审核参考断言。

主助手固定接入 research/analyst/executor 三个专长配置，可通过 delegate 指定 knowledge/analysis/execution，实际子 Agent 独立调用模型决定动作。简单任务也可直接调用工具。每次交接和动作均记录事件，专长不能嵌套委派；步数和时限由运行时代码控制。

新的企业系统查询、发单、报销或通知等动作需要编写连接器：在工具注册表定义 Pydantic 参数、输出协议和读写属性，通过 ToolService 实现授权，并在 MCP Server 暴露同名工具。鉴权留在服务端，URL 来自可信配置。外部写入要有明确草稿目标、确认、幂等键、超时后状态核对和隔离测试；仅改 Prompt 无法生成这些保障。当前未接入真实公司系统。

## 可配置混合检索

默认 `TASK_DESK_RETRIEVAL=lexical`，无 embedding 调用。开启前配置：

```powershell
$env:TASK_DESK_RETRIEVAL='hybrid'
$env:TASK_DESK_EMBEDDING_BASE_URL='http://127.0.0.1:1234/v1'
$env:TASK_DESK_EMBEDDING_MODEL='your-embedding-model'
$env:TASK_DESK_EMBEDDING_KEY='your-key'
.venv-workbench/Scripts/python.exe -m assistant_app serve
```

配置后重新导入文件：解析时按批请求 `/embeddings`，向量与模型/端点指纹保存在不可变资产版本中。相同内容但 embedding 模型变化会形成新索引版本。查询混合关键词得分和余弦相似度；只使用本任务快照中的向量。单个索引最多 400 个块、请求 15 秒超时，不跟随重定向。

连接器会校验响应数量、顺序、维度与有限数值；索引失败不销毁可用解析内容，查询会明确回退到关键词。更换模型不会静默使用旧向量。当前使用可控 HTTP 替身验证请求/响应和回退；尚未实测真实 embedding 服务的召回质量。要评估质量，应建立独立查询及人工相关性标签，分别比较 lexical/hybrid。

## 评测标注

`eval/assistant_cases.json` 中 `input` 只包含实际目标、前置资料、参数和用户操作事件；`expected` 包含 `checks`。不要把参考答案传给工具、Prompt 或检索库。断言支持路径 `analyses.0.groups.0.sum` 和 `eq/contains/gte/exists`，参考字段对应实际结构化运行结果。

Bad Case 在任务页面记录后进入 candidate，人工核对断言并审核为 approved，再运行 bad_cases 数据集。修改标注会保存历史和 revision。界面支持单独启用 LLM 评分，CLI 使用 `eval --llm-judge`，模型可通过 `TASK_DESK_JUDGE_MODEL` 指定；其输入有参考答案，所以必须在执行结束后独立评分，不加入运行时工具目录。
