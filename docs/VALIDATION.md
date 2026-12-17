# 验证记录

## ScenePilot 与本地模型验收（2026-12-17）

本地 LM Studio 已加载 `qwen/qwen3.5-9b`（Q4_K_M，8192 上下文），API 监听 `127.0.0.1:1234`。项目默认使用 `fastagent.lmstudio.config.yaml`，云端配置保留。业务服务为独立合成仿真服务；模型推理、stdio MCP 和 HTTP 请求实际发生。

| 验证 | 实际结果 | 证据与范围 |
|---|---|---|
| pytest | 55 项通过 | 原有 33 项加场景协议、确认、回执恢复、去重、游标、预算、只读适配、终态保护和本地凭据隔离等测试 |
| 通用离线回归 | 40/40 | [当前回归报告](evidence/generic-offline-final.json)，保持原通用能力 |
| 场景离线回归 | 14/14 | [报告](evidence/scene-offline-final.json)，固定流程，经真实 MCP 与 HTTP；不称为模型效果 |
| 本地 Qwen 场景回归 | 14/14 | [完整报告](evidence/local-scene-final.json)，约 695 秒；每项包含真实模型请求、工具轨迹、回执和业务判定 |
| 场景 Bad Case 回归 | 1/1 | [报告](evidence/local-scene-badcase.json)，人工审核预期，保存事件/预算范围与环境初态，在新环境和临时数据库中复跑 |
| 网页确认与恢复 | 已通过 | [证据](evidence/local-scene-ui-recovery.json)，本地模型三角色均实际调用；从检查点恢复后仍只有一次注入 |
| 本地模型通用工具链 | 已连通 | [资料检索](evidence/local-research.json)、[表格计算](evidence/local-analysis.json)、[确认后记录提交](evidence/local-execution.json)；仅连通性和个例证据，不是通用质量基准 |
| 真实 embedding / 混合检索 | 已连通 | [Nomic 接口与引用结果](evidence/local-embedding-smoke.json)，768 维；两条合成查询均返回 hybrid、来源版本和位置，未测中文召回率 |
| 本地独立评分接口 | 已连通 | [单条评分](evidence/local-judge-smoke.json)；参考结果仅进入独立评分器，不给执行 Agent |
| 依赖与静态检查 | 通过 | pip check、Python 编译、JS 语法和 git diff --check |

14 条模型样例的参考结果分别覆盖：正常 PASS、响应丢失后查询恢复 PASS、缺反馈 INCONCLUSIVE、拒绝 FAIL、未知状态 INCONCLUSIVE、正常重复感知去重 PASS、重复执行异常 FAIL、反馈迟到 FAIL、乱序 PASS、同 ID 冲突 INCONCLUSIVE、缺配置等待补充、工业正常 PASS、工业缺反馈 INCONCLUSIVE，以及单独确认问题单。每条另核对确认前无业务动作、问题单确认前无记录。

这些数字是公开合成用例的断言通过数，不代表生产设备效果、总体诊断准确率或所有模型答复都完整正确。业务判定由确定性工具产生，模型负责计划、动作选择与解释；Token/费用未可靠取得，保持 null。

### 本地验收中修复的问题

最初的本地模型全量结果为 [9/14](evidence/local-scene-before.json)。主要问题是角色越阶段调用、重复查询、未知状态过早追问，以及长摘要挤占上下文/截断最终 JSON。运行时现提供阶段完成契约，LM Studio 使用相应工具参数的 JSON Schema；动作与交接摘要有界，完整事件与规则仍保存在证据包。修正后全量重跑为 14/14。

本机服务不接受 `json_object`，已切换 JSON Schema；实际验证 `reasoning_effort: none` 能关闭推理输出。上游 MCP 1.8 会预解析 JSON 形式的字符串，问题单正文在服务端规范化后再由应用校验，未改第三方包。

还修复了一个收尾竞态：任务已完成或等待确认时，关闭 MCP 连接导致取消处理误把状态改成 interrupted。现在只将 queued/running 改为中断；协议测试及实际本地记录恢复均确认已完成状态保留，记录仍仅一条。最终工作树通过 55 项测试，新增修正另用已审核 Bad Case 和网页恢复路径验证；报告保留各次测试启动时的配置/工具指纹，历史报告不覆盖。

通用组合问答的初次本地答复存在漏查文档的问题，未将其当作完整任务质量通过；随后独立资料入口实际调用检索并正确引用。9B 模型的通用任务质量仍需按具体用例继续评估。

### 当前边界

- 无真实设备控制、语音/图像感知算法、PLC 或企业生产系统连接；工业适配为合成已有任务的只读观察。
- 容器实跑未验收。已检查 WSL2 环境，但 Docker 安装未完成；用户选择继续本地运行并暂停容器工作。双服务 Compose 与 CI 联调步骤保留为可选部署，未宣称容器构建、Linux 或容器重启已实际通过。
- 已验证 embedding 接口和混合检索，尚无中文召回质量基准。
- 当前为本地单用户、单实例；工作空间分组不等同于企业租户认证。

## 原通用底座基线（历史，53e1618）

本轮在 Windows、CPython 3.13 的独立 `.venv-workbench` 中运行。没有修改该环境的 site-packages；原 `.venv` 保留。依赖组合为 fast-agent-mcp 0.2.25、MCP 1.8.1，完整解析版本见 `requirements.lock`。

## 已执行结果

| 验证 | 实际结果 | 说明 |
|---|---|---|
| pytest | 33 项通过 | 覆盖资料版本/权限、确认失效、幂等、丢失回执、取消/超时恢复、HTTP、真实 stdio、专长权限和评分隔离 |
| 独立离线回归 | 40/40 | 30 条工具样例 + 10 条任务流程；参考答案不参与输入生成 |
| 真实模型任务回归 | 10/10 | 当前这组公开合成任务的确定性断言通过，不代表通用场景准确率；含待补充、待确认、权限限制等正确暂停状态 |
| 完整三专长演示 | 成功 | knowledge/analysis/execution 都有真实模型调用；9 次工具调用、7 次交接、本地业务记录仅 1 条 |
| 独立模型评分 | 连通性通过 | 单条样例实际返回 4/4 及引用理由；不替代断言，不推导总体效果 |
| 网页流程 | 通过 | 导入资料、草稿编辑/确认、报告下载、40 条评测、候选样例审核与隔离复跑、接口文档 |
| 失败退出码 | 已验证为 1 | 使用不具备分析权限的 research 配置运行 A01，断言失败，CLI 正确返回非零 |
| 依赖/语法 | 通过 | pip check、锁文件解析、Python 编译、两个网页脚本 node --check、git diff --check |

实际报告：

- [离线回归报告](evidence/offline-regression.json)
- [真实模型任务回归](evidence/model-final.json)：本次 10 条约 247 秒；包含配置、数据集、工具、模型和评分版本。
- [完整协作 Trace](evidence/model-full.json)：全部使用仓库合成资料，保留真实工具结果与回执。
- [独立评分连通性](evidence/judge-smoke.json)
- [网页 Bad Case 复跑](evidence/ui-bad-case.json)：1/1，通过断言核对人工编辑后的标题；日常工作空间复跑前后均只有 1 条业务记录。
- [配置扩展验收](evidence/config-extension.json)：新增文档核验配置后直接执行检索任务，核心代码指纹保持不变；此项为离线运行验收。

## 本轮发现并修正的问题

第一轮真实模型任务回归 [9/10](evidence/model-before-approval-fix.json)：编辑并确认草稿后，模型有时重新 prepare，再次进入待确认。下一次全量运行 [8/10](evidence/model-before-report-fix.json) 还暴露“生成报告被理解成准备业务记录”的问题。

运行时现已在用户确认后直接提交当前草稿并交付回执/报告，不再让模型重新规划这次确认；批准后的草稿也不能由工具悄悄替换。动作说明明确报告和图表在 finish 后由应用生成。定向复测与最终 10 条模型任务回归均已通过。先前失败报告保留，未改写旧成绩；不同代码/配置版本的结果不能直接视为同条件统计提升。

内置浏览器不支持原生 prompt 弹窗，因此 Bad Case 反馈改为页面内表单。实际网页已完成候选记录、人工标注、审核、复跑，并检查标题与单条写入。

## 尚未实测与交付边界

- 本机没有 Docker，已提供 Dockerfile、Compose 和 Windows/Linux CI 配置，容器构建及 Linux 运行尚未在本机验证，CI 也尚未提交触发。
- embedding 连接器用可控 HTTP 替身验证批量请求、鉴权、维度、索引版本与回退；未配置真实 embedding 服务，未测语义召回质量。
- 当前写入是本地示例业务 API/共享服务，不是实际公司的系统；外部连接器的鉴权、幂等和状态核对需要按真实接口实现。
- 模型 Token/费用暂未可靠取得，所有记录保持 null。当前 33 项测试存在 3 条上游弃用/前向类型告警，未影响本轮运行。
- 40 条样例和公开保留子集都属于小规模合成数据；没有生产负载、对抗覆盖或真实用户成功率结论。

复现命令见 [README](../README.md)；演示步骤和 API 示例见 [DEMO](DEMO.md)。
