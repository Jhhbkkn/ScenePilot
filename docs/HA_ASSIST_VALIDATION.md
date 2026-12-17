# Home Assistant Assist 实测与回归验收

2026-12-17，ScenePilot 已对独立运行的 Home Assistant 2025.8.0 完成规则基线及本地 Qwen 两组测试，接通 Web/CLI、独立取证、审核门禁、Bad Case 复跑和报告比较。[实施记录](HA_ASSIST_IMPLEMENTATION.md)与[运行说明](../integrations/home_assistant/README.md)提供复现入口。

## 实际被测对象

规则组使用 HA 原生 `conversation.home_assistant`；模型组使用本项目部署在 HA 中的 `scenepilot_qwen` Conversation 适配器，实际调用 Windows LM Studio 的 `qwen/qwen3.5-9b`，再调用 HA 灯光服务。后者是项目自建适配器，不表述为原生 Assist 自带的 Qwen 功能。

Home Assistant、HTTP、WebSocket、模型推理和服务调用均实际运行。设备为 `LightEntity` 软件实体，未连接实物灯或真实车辆。首版验证文本 Conversation API，不包含唤醒、ASR、TTS 或完整 Assist 入口的 sentence triggers。

这些指标评估的是被测 HA 助手，不是 ScenePilot 自身的统一任务成功率或工具语义准确率。ScenePilot 自身已有场景预期行为回归，尚未建立这两项统一专项基准；工具接口非错误返回率也不等于工具选择及参数语义准确率。

## 固定用例与结果

26 条中文合成指令覆盖开关、亮度、区域和别名、多轮修正、复合指令、歧义、无关请求及可控故障。用例由开发助手编写并固定，不是生产数据、人工双审标注或隐藏测试集；输入与评分参考分别持有。

| 被测对象 | 用例总数 | 有效业务判定 | PASS | FAIL | 不适用 |
|---|---:|---:|---:|---:|---:|
| 原生规则助手 | 26 | 18 | 17 | 1 | 8 |
| 本地 Qwen 适配器 | 26 | 26 | 25 | 1 | 0 |

两组唯一 FAIL 均为 `ha-ignore-effect`：评测端故意让软件灯接收动作却保持关闭，并保留“灯应打开”的业务标准。结果说明平台检出了无效果动作，不代表发现了真实 HA 产品缺陷。规则组不支持的能力预先声明并单列，不从报告中隐藏。

模型组采集到 **61 次模型请求、32 条工具结果、205 条可见事件**。这些记录来自实际调用；原生规则组不记录或推断不可见的内部工具链。两组运行约 10 秒和 156 秒，均为本机本轮耗时，不作为跨设备性能承诺。

- [规则组逐例报告](evidence/ha-assist/rule.json)
- [Qwen 组逐例报告](evidence/ha-assist/model.json)
- [结果与版本摘要](evidence/ha-assist/manifest.json)

## 真实观测断流

另用本地代理在订阅确认后关闭评测端 WebSocket，同时保留真实 HA HTTP 执行路径。灯最终变为打开，业务状态断言满足，但事件完整性为 false，最终判定为 **INCONCLUSIVE**，没有仅凭最终状态给出 PASS。实验结束后已复位软件环境。

[断流实验完整证据](evidence/ha-assist/observation-gap.json)及[可复现脚本](../integrations/home_assistant/verify_observation_gap.py)保留了实际输入、状态与判定。

## 审核与 Bad Case 回归

在独立 `ha-acceptance` 工作空间归档故障样例。未审核候选被回归入口拒绝（HTTP 422）；随后通过审核接口保存固定参考断言，在复位环境和新会话中连续复跑两次，均重新检出 FAIL。两次报告配置可比，结果差值为 0，未宣称修复或效果提升。

本轮审核操作是**自动化验收脚本验证接口**，审核说明已明确记录；不称为人工标注或人工业务审核。日常工作空间中的候选仍由操作者在界面核对输入、证据与参考断言后确认。

[审核前后记录、两次复跑与比较结果](evidence/ha-assist/regression.json)。报告固定数据集、判定器、执行器、HA/夹具、实体、语言和已知模型配置指纹；只有明确的 Prompt 变化可作为受控比较项。模型身份是已配置名称，不是权重哈希，不能证明未记录的后端设置完全相同。

## 工程与界面验收

- 全套 pytest：**71 项通过**；保留 3 条既有依赖警告。Python/JS 静态检查与 `git diff --check` 通过。
- 界面验证：HA/通用模式切换、切换工作空间后保持正确目标、未确认计划时不发送执行请求、空回归集拦截、审核证据展开、报告指标和版本比较。
- 浏览器没有未处理脚本异常；1600 像素桌面及 390 像素窄屏均无页面横向溢出。浏览器使用已有 Chrome，独立资料目录、缓存与截图位于 D 盘。
- [界面验收 JSON](evidence/ha-assist/ui.json)、[工作台截图](evidence/ha-assist/workbench.png)、[审核证据截图](evidence/ha-assist/review.png)。

## 本机使用

```powershell
.\.venv-workbench\Scripts\python.exe integrations/home_assistant/start_lab.py
```

打开 `http://127.0.0.1:8767`，进入“评测与回归”，选择 HA 数据集和规则或 Qwen。默认工作空间保存完整评测报告，`ha-acceptance` 保存本轮验收用审核及回归记录。

运行环境、依赖、缓存、配置及日志位于 `D:\job\scenepilot-ha`；项目报告与本地凭据位于 `D:\job\fast-agent\var`。凭据与浏览器资料不进入 Git。本轮代码与脱敏证据一并纳入仓库版本管理，本地凭据保持隔离。
