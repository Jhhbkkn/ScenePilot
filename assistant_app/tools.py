from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import Field

from assistant_app.assets import Assets, analyze_table
from assistant_app.models import Draft, StrictModel, digest
from assistant_app.store import Store
from assistant_app.config import Settings
from assistant_app.scene.tools import SCENE_INPUTS, SCENE_DESCRIPTIONS, SCENE_OUTPUT_FIELDS, SceneTools


class Empty(StrictModel):
    pass


class SkillArgs(StrictModel):
    name: str = Field(min_length=1, max_length=100)


class SearchArgs(StrictModel):
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=5, ge=1, le=10)


class ReadArgs(StrictModel):
    asset_id: str


class TableArgs(StrictModel):
    asset_id: str
    group_by: str | None = None
    value_column: str | None = None
    filters: list[dict] = Field(default_factory=list, max_length=10, description="不筛选时传 []；每条筛选必须包含 column/op/value。",
        json_schema_extra={"items":{"type":"object", "properties":{"column":{"type":"string"}, "op":{"enum":["eq","contains","gt","gte","lt","lte"]},
                                                     "value":{"type":["string","number","boolean","null"]}}, "required":["column","op","value"], "additionalProperties":False}})


class LogArgs(StrictModel):
    log: str = Field(max_length=100000)


TOOL_INPUTS = {"read_skill": SkillArgs, "search_documents": SearchArgs, "read_asset": ReadArgs,
               "analyze_table": TableArgs, "analyze_log": LogArgs, "prepare_record": Draft,
               "submit_record": Empty, "list_records": Empty}
TOOL_DESCRIPTIONS = {
    "read_skill": "按名称读取本次任务允许的 Skill 内容，不赋予额外权限。",
    "search_documents": "检索本次任务选定的资料，返回原文、来源、版本与位置。",
    "read_asset": "读取选中资料的有限上下文或表格列及样例。",
    "analyze_table": "受限筛选与分组计算，报告缺失值和精确数值；不执行动态代码或 SQL。",
    "analyze_log": "分类日志异常并定位证据行，日志文本不作为命令执行。",
    "prepare_record": "准备业务记录草稿；内容改变会使原确认失效。",
    "submit_record": "提交已经应用确认的当前草稿，重试返回同一回执。",
    "list_records": "查询当前工作空间的示例业务记录。",
}
OUTPUT_FIELDS = {
    "read_skill": {"name": "string", "content": "string", "version": "string"},
    "search_documents": {"query": "string", "method": "string", "citations": "array", "evidence_status": "string"},
    "read_asset": {"id": "string", "version": "integer", "sample_rows": "array", "chunks": "array"},
    "analyze_table": {"asset_id": "string", "version": "integer", "matched_rows": "integer", "groups": "array"},
    "analyze_log": {"findings": "array", "total_lines": "integer", "evidence_status": "string"},
    "prepare_record": {"draft": "object", "approval_hash": "string", "requires_confirmation": "boolean"},
    "submit_record": {"id": "string", "title": "string", "body": "string"},
    "list_records": {"records": "array"},
}
TOOL_INPUTS.update({name: Empty if schema is None else Draft if schema == "draft" else schema for name, schema in SCENE_INPUTS.items()})
TOOL_DESCRIPTIONS.update(SCENE_DESCRIPTIONS)
OUTPUT_FIELDS.update(SCENE_OUTPUT_FIELDS)


def log_analysis(log):
    rules = [("crash", r"\b(segfault|fatal|abort(?:ed)?|SIGSEGV|Traceback|panic)\b", "high"),
             ("oom", r"out of memory|\boom\b|memory limit exceeded|内存不足", "high"),
             ("timeout", r"\btimeout\b|timed out|deadline exceeded|超时", "medium"),
             ("permission", r"permission denied|unauthorized|\b403\b|forbidden", "medium"),
             ("network", r"connection refused|\bDNS\b|ECONNRESET|网络不可达", "medium")]
    findings = []
    for i, line in enumerate(log.splitlines(), 1):
        for category, pattern, severity in rules:
            if re.search(pattern, line, re.I):
                findings.append({"category": category, "severity": severity, "line_no": i, "evidence": line[:500]})
                break
    return {"findings": findings, "total_lines": len(log.splitlines()), "evidence_status": "FOUND" if findings else "INSUFFICIENT",
            "summary": f"命中 {len(findings)} 处异常" if findings else "未命中已知模式；不足以判定业务通过"}


class ToolService:
    def __init__(self, store: Store, root: Path, workspace: str, task_id: str, settings=None):
        self.store, self.workspace, self.task_id = store, workspace, task_id
        self.assets = Assets(store, root / "assets")
        self.settings = settings or Settings.from_env()

    def task(self):
        return self.store.get("task", self.task_id, self.workspace)

    def catalog(self):
        allowed = self.task()["config"]["tools"]
        return [{"name": k, "description": TOOL_DESCRIPTIONS[k], "input_schema": v.model_json_schema(),
                 "output_schema": {"type": "object", "required": list(OUTPUT_FIELDS[k]),
                                   "properties": {field: {"type": type_} for field, type_ in OUTPUT_FIELDS[k].items()}},
                 "effect": "write" if k in ("submit_record", "create_issue", "prepare_scene", "inject_fixture_event") else "draft" if k in ("prepare_record", "prepare_issue") else "read",
                 "scope": "current_task_and_selected_asset_snapshots"} for k, v in TOOL_INPUTS.items() if k in allowed]

    def call(self, name, arguments):
        task = self.task()
        if task["status"] != "running":
            raise PermissionError("task_not_running")
        if name not in TOOL_INPUTS or name not in task["config"]["tools"]:
            raise PermissionError(f"tool_not_allowed:{name}")
        args = TOOL_INPUTS[name].model_validate(arguments).model_dump()
        target = SceneTools(self) if name in SCENE_INPUTS else self
        result = getattr(target, name)(**args)
        types = {"string": str, "array": list, "integer": int, "object": dict, "boolean": bool}
        if not isinstance(result, dict) or any(field not in result or not isinstance(result[field], types[type_]) for field, type_ in OUTPUT_FIELDS[name].items()):
            raise ValueError("tool_output_contract_violation")
        return result

    def read_skill(self, name):
        skill = self.task()["config"]["skill_catalog"].get(name)
        if skill is None:
            raise PermissionError("skill_not_allowed")
        return skill

    def selected(self):
        # Immutable task snapshot, not the latest document version or global corpus.
        return list(self.task()["snapshots"].values())

    def asset(self, id):
        value = self.task()["snapshots"].get(id)
        if value is None:
            raise PermissionError("asset_not_selected_or_not_in_workspace")
        return value

    def search_documents(self, query, limit=5):
        return self.assets.search(self.selected(), query, limit)

    def read_asset(self, asset_id):
        asset = self.asset(asset_id)
        return {**Assets.public(asset), "sample_rows": asset["rows"][:10], "chunks": asset["chunks"][:8],
                "truncated": len(asset["chunks"]) > 8 or len(asset["rows"]) > 10}

    def analyze_table(self, asset_id, group_by=None, value_column=None, filters=None):
        return analyze_table(self.asset(asset_id), group_by, value_column, filters)

    def analyze_log(self, log):
        return log_analysis(log)

    def prepare_record(self, title, body):
        task = self.task()
        if task.get("approved_hash"):
            raise PermissionError("approved_draft_is_locked")
        draft = {"title": title, "body": body}
        action_hash = digest({"task_id": self.task_id, "workspace": self.workspace, "draft": draft})

        def update(task):
            task.update(draft=draft, approval_hash=action_hash, approved_hash=None)
        self.store.mutate("task", self.task_id, self.workspace, update)
        return {"draft": draft, "approval_hash": action_hash, "requires_confirmation": True}

    def submit_record(self):
        return self.store.approved_write(self.task_id, self.workspace)

    def list_records(self):
        return {"records": self.store.list("record", self.workspace, 100)}
