# ScenePilot 对 Home Assistant Assist 的测试与回归

用户已确认规则基线与本地 Qwen 均纳入首版，按六阶段实施。规划页：[完整计划](https://chatgpt.com/space/page_a8f8411838288191b25bf22ecd777604)。本文记录本地实施与验证，完成状态以真实证据为准。

## 存储要求

本轮下载、缓存、Linux Python、HA 依赖、运行配置和数据都放在 `D:\job\scenepilot-ha`，WSL 对应 `/mnt/d/job/scenepilot-ha`。项目代码和评测报告放 `D:\job\fast-agent`。WSL 默认磁盘中的本轮任务文件须校验迁出，不迁移用户整个 Ubuntu 发行版。

## 六阶段

| 阶段 | 交付 | 当前状态 |
|---|---|---|
| 1. 环境与能力探测 | 独立 HA 2025.8.0、中文、软件灯光、别名与区域 | 完成：D 盘部署、正常运行模式与中文实体配置已核验 |
| 2. 单例链路 | 受控连接器与 Conversation API 执行器 | 完成：规则与 Qwen 实际单例、Web/CLI 均已连通 |
| 3. 证据判定 | 状态/事件/对话、三态判断、环境错误、取消/超时隔离 | 完成：真实动作、故障检出与真实断流取证；超时/取消另有专项测试 |
| 4. 中文用例集 | 26 条固定合成指令，规则/模型能力范围分组 | 完成：规则 18 项适用、模型 26 项适用，逐例报告已保存 |
| 5. 回归工作台 | Web/CLI、版本比较、人工审核 Bad Case 和复跑 | 完成：审核门禁、双次故障复现与报告对比通过；审核为自动验收记录 |
| 6. 本地 Qwen | HA 自定义 Conversation Agent → 本机 LM Studio → HA 灯光工具 | 完成：真实 Qwen 请求、HA 工具执行和审计事件已验证 |

## 关键边界

```mermaid
flowchart LR
    U[ScenePilot Web / CLI] --> E[评测执行器]
    E --> C[HA Conversation API]
    C --> R[原生规则 Agent]
    C --> Q[独立 HA Qwen 适配器]
    Q <--> L[本机 LM Studio]
    R --> H[HA 服务与软件灯光实体]
    Q --> H
    H --> O[独立状态读取与事件订阅]
    O --> S[确定性判定]
    F[仅评测端持有的参考断言] --> S
    S --> P[报告与版本对比]
    P --> B[Bad Case 人工审核]
    B --> E
```

测试对象为独立运行的真实 HA 软件系统。`scenepilot_fixture` 是软件 LightEntity，动作经 HA 服务执行，不把直接写状态当成功；`scenepilot_qwen` 是本项目自建的外部对话适配器，不能表述为原生 Assist 的内置大模型能力。两个对象与规则基线分别出报告。

原生规则路径只核验外部可见证据，自建 Qwen 路径额外采集模型与工具审计事件。评分标签与故障控制不进入被测模型上下文。未知请求结果不自动重发；清理失败或请求不确定会中止后续用例并标记环境隔离。

## 操作说明与数据

- [部署及操作说明](../integrations/home_assistant/README.md)
- [用例集说明](../eval/ha_assist/README.md)
- [连接器](../assistant_app/ha_assist/client.py)
- [评测与回归实现](../assistant_app/ha_assist/evaluation.py)
- [边界测试](../tests/test_ha_assist.py)

## 验证记录

完整证据与边界见 [HA 实测验收记录](HA_ASSIST_VALIDATION.md)。全套 71 项 pytest 通过，规则与本地 Qwen 均完成实际 HA 批量测试；另完成真实观测断流和 Bad Case 双次复跑。故意注入的动作无效果被识别为 FAIL，事件缺失被识别为 INCONCLUSIVE。审核流程由自动化验收验证，不称为人工标注。
