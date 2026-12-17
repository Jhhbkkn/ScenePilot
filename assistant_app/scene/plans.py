from assistant_app.models import digest


def build_plan(task, configuration, summary, fixture_ids=None, max_tool_steps=None):
    request = task["request"]["scene"]
    readonly = configuration["spec"]["read_only"]
    fixtures = [] if readonly else list(dict.fromkeys(fixture_ids if fixture_ids is not None else request["fixture_ids"]))
    if any(f not in configuration["spec"]["fixtures"] for f in fixtures):
        raise PermissionError("fixture_not_registered")
    return {"scenario": request["scenario"], "target": request["target"], "environment_id": request["environment_id"],
            "config_hash": configuration["config_hash"], "rule_version": configuration["spec"]["version"],
            "rule_hash": digest(configuration["spec"]), "fixture_ids": fixtures, "read_only": readonly,
            "summary": summary[:2000], "max_tool_steps": max_tool_steps or request["max_tool_steps"],
            "stages": [{"id": "rules", "role": "knowledge", "goal": "核对规则、配置与必需证据"},
                       {"id": "execution", "role": "execution", "goal": "准备会话并核对操作回执" if readonly else "准备会话、注入已批准事件并核对回执"},
                       {"id": "verification", "role": "analysis", "goal": "采集事件，核对次数、时序、回执和证据完整性"}],
            "scope": "isolated_synthetic_scene_run", "additional_approval": ["扩大操作范围", "跨会话配置修改", "保存问题单"]}


def plan_hash(task, plan):
    return digest({"task_id": task["id"], "workspace": task["workspace"], "plan": plan})
