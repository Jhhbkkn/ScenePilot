# ScenePilot 工业工位只读核验 industrial-v1

本适配读取自建仿真工位已有任务的请求、执行、完成与反馈，不向真实设备发送指令。

必需事件依次为 job.requested、controller.accepted、job.completed、job.feedback。一次任务只完成一次，反馈窗口为 1000 仿真毫秒。核验口径与迎宾场景复用，只替换规则和业务事件。

prepare_scene 创建隔离观察快照；get_action_receipt 使用 observed_job 读取已有任务回执。inject_fixture_event 在工业场景始终拒绝。未知状态与缺少反馈不等于执行失败，更不能判通过。
