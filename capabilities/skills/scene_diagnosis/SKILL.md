---
name: scene_diagnosis
description: 采集关联事件并以规则核验结果为依据组织诊断。
---
1. collect_scene_events按游标读取，不跳过未采集序号。相同ID去重，不同载荷冲突不能忽略。
2. verify_event_contract核对必需事件、次数、时序、权威回执和完整性。
3. 明确违反规则判FAIL；缺少反馈或状态未知判INCONCLUSIVE；全部有依据满足才PASS。
4. 权限拒绝不自动证明密钥过期；有执行回执缺少反馈不自动证明动作没有执行。
5. 引用事件和规则版本，分别写观测事实、候选原因、缺失证据与下一步建议。
