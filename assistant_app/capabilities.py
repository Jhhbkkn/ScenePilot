from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import Field

from assistant_app.models import StrictModel, digest


class AgentConfig(StrictModel):
    id: str
    name: str
    description: str
    prompt: str
    skills: list[str]
    tools: list[str]
    max_steps: int = Field(default=12, ge=1, le=40)
    allowed_asset_kinds: list[Literal["document", "table"]] = Field(default_factory=lambda: ["document", "table"])
    output_contract: str = "提供证据、计算口径、已完成与未完成事项；写入结果包含实际回执。"
    evaluation_categories: list[str] = Field(default_factory=list)


class Registry:
    """Read-only trusted configuration. Skills grant no execution capabilities."""

    def __init__(self, root: Path):
        self.root = root.resolve()

    def agents(self):
        return [self.snapshot(p.stem) for p in sorted((self.root / "agents").glob("*.yaml"))]

    def runtime_snapshot(self, id):
        config = self.snapshot(id)
        prefix = "scene_" if id.startswith("scene_") else ""
        config["specialists"] = {role: self.snapshot(prefix + name) for role, name in
                                 {"knowledge": "research", "analysis": "analyst", "execution": "executor"}.items()}
        config["version"] = digest({"base": config["version"], "specialists": {k: v["version"] for k, v in config["specialists"].items()}})
        return config

    def snapshot(self, id):
        if not id.replace("_", "").replace("-", "").isalnum():
            raise KeyError("unknown agent")
        path = self.root / "agents" / f"{id}.yaml"
        if not path.is_file():
            raise KeyError("unknown agent")
        config = AgentConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8"))).model_dump()
        from assistant_app.tools import TOOL_INPUTS
        if any(name not in TOOL_INPUTS for name in config["tools"]):
            raise ValueError("agent configuration contains an unregistered tool")
        prompt = self._read(config["prompt"])
        skills = {}
        for name in config["skills"]:
            raw = self._read(f"skills/{name}/SKILL.md")
            if not raw.startswith("---\n"):
                raise ValueError("skill manifest missing")
            _, manifest, body = raw.split("---", 2)
            meta = yaml.safe_load(manifest)
            if meta["name"] != name:
                raise ValueError("skill name mismatch")
            skills[name] = {"name": name, "description": meta["description"], "content": body.strip(), "version": digest(raw)}
        return {**config, "prompt_content": prompt, "skill_catalog": skills, "version": digest({"config": config, "prompt": prompt, "skills": skills})}

    def _read(self, name):
        path = (self.root / name).resolve()
        if not path.is_relative_to(self.root) or path.suffix not in (".md", ".yaml"):
            raise PermissionError("configuration path outside capability directory")
        return path.read_text(encoding="utf-8")
