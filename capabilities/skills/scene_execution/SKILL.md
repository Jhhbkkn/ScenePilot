---
name: scene_execution
description: 按已确认计划执行隔离场景，并处理超时、回执和恢复。
---
1. 等待应用确认计划。prepare_scene准备会话，沿用持久化的命令ID。
2. 按批准的fixture_ids调用inject_fixture_event；每次用get_action_receipt核对。
3. unknown/pending先查状态，不重新注入；响应丢失后的查询不能造成重复效果。
4. 工业只读场景不注入，prepare后查询observed_job。
5. 完成执行子任务后交给诊断角色采集与核验；问题单另行确认。
