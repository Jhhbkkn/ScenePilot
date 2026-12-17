from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from assistant_app.scene.contracts import SceneRequest


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def uid(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TaskRequest(StrictModel):
    goal: str = Field(min_length=1, max_length=12000)
    asset_ids: list[str] = Field(default_factory=list, max_length=30)
    agent: str = "general"
    mode: Literal["offline", "model"] = "offline"
    transport: Literal["mcp", "direct"] = "mcp"
    options: dict[str, Any] = Field(default_factory=dict)
    scene: SceneRequest | None = None


class Step(StrictModel):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    specialist: Literal["knowledge", "analysis", "execution"] = "knowledge"


class Plan(StrictModel):
    steps: list[Step] = Field(default_factory=list, max_length=12)
    question: str | None = None


class Task(StrictModel):
    id: str = Field(default_factory=lambda: uid("task"))
    workspace: str
    request: TaskRequest
    status: Literal["queued", "running", "waiting_input", "waiting_approval", "completed", "failed", "cancelled", "interrupted"] = "queued"
    created_at: str = Field(default_factory=now)
    updated_at: str = Field(default_factory=now)
    config: dict[str, Any] = Field(default_factory=dict)
    snapshots: dict[str, Any] = Field(default_factory=dict)
    plan: Plan | None = None
    cursor: int = 0
    outputs: list[dict[str, Any]] = Field(default_factory=list)
    artifact_ids: list[str] = Field(default_factory=list)
    draft: dict[str, str] | None = None
    approval_hash: str | None = None
    approved_hash: str | None = None
    result: str = ""
    error: str | None = None
    model_usage: dict[str, Any] | None = None
    revision: int = 0
    scene: dict[str, Any] | None = None
    subtasks: list[dict[str, Any]] = Field(default_factory=list)


class Approval(StrictModel):
    approval_hash: str = Field(min_length=64, max_length=64)


class Draft(StrictModel):
    title: str = Field(min_length=1, max_length=160)
    body: str = Field(min_length=1, max_length=12000)


class Supplement(StrictModel):
    answer: str = Field(min_length=1, max_length=12000)
    options: dict[str, Any] = Field(default_factory=dict)


class BadCaseInput(StrictModel):
    task_id: str
    note: str = Field(min_length=1, max_length=4000)


class ReviewInput(StrictModel):
    expected: dict[str, Any]
    note: str = Field(min_length=1, max_length=4000)


class HABadCaseInput(StrictModel):
    report_id: str = Field(min_length=1, max_length=100)
    case_id: str = Field(min_length=1, max_length=100)
    note: str = Field(min_length=1, max_length=4000)
