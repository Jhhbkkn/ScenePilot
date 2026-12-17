# ScenePilot 迎宾交互规则 welcome-v1

本资料为个人项目的自建合成规则，不来自企业内部协议。

登记用户靠近且允许交互时，同一次感知事件只执行一次迎宾播报。必需证据依次为 perception.detected、policy.allowed、action.completed、tts.finished。播报完成反馈应在触发后 1000 仿真毫秒内发生。重复感知应去重，不得重复执行。

收到 HTTP 200 不代表业务通过。动作回执 applied 表示动作已应用，仍需事件和反馈；pending/unknown 需查询实际状态，禁止盲目重新触发。明确拒绝或次数/时序违反规则为 FAIL；必要证据缺失为 INCONCLUSIVE。

本版只有合成感知事件，不包含语音识别或图像感知算法。事件的 occurred_ms 是仿真业务时钟；模型/HTTP 耗时是实际运行耗时，两者不能混同。

诊断报告引用规则版本、配置哈希、运行 ID、命令 ID、事件 ID。把观测事实、候选解释、待补证据分别列出。不从拒绝直接推断密钥过期。
