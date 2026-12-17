from __future__ import annotations

import asyncio
import os
import weakref
from pathlib import Path

import yaml

from assistant_app.config import ROOT
from assistant_app.models import digest

_locks = weakref.WeakKeyDictionary()


def model_gate():
    """fast-agent 0.2.x has shared library state; serialize all model sessions."""
    loop = asyncio.get_running_loop()
    return _locks.setdefault(loop, asyncio.Lock())


def model_config_path():
    return Path(os.getenv("TASK_DESK_MODEL_CONFIG", str(ROOT / "fastagent.lmstudio.config.yaml")))


def model_parameters():
    path = model_config_path()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return (data or {}).get("scenepilot", {})


def model_identity():
    path = model_config_path()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data = data or {}
    # Credentials never enter persisted configuration fingerprints or reports.
    endpoints = {name: value.get("base_url") for name, value in data.items() if isinstance(value, dict) and "base_url" in value}
    return {"model": os.getenv("TASK_DESK_MODEL", str(data.get("default_model", "not_configured"))),
            "endpoint_version": digest(endpoints), "protocol": "json-object-v1"}


def make_fast(name):
    from mcp_agent.core.fastagent import FastAgent
    fast = FastAgent(name, config_path=str(model_config_path()), parse_cli_args=False)
    if model_parameters().get("provider") == "lmstudio":
        # fast-agent merges ancestor secrets files. Never forward a cloud provider key to LM Studio.
        fast.app._config_or_path.generic.api_key = os.getenv("SCENEPILOT_LMSTUDIO_TOKEN", "lm-studio-local")
    logger = fast.app._config_or_path.logger
    logger.type = "none"
    logger.progress_display = logger.show_chat = logger.show_tools = False
    return fast


def tools_version():
    paths = [ROOT / "requirements.txt", *sorted((ROOT / "assistant_app").rglob("*.py"))]
    return digest({str(p.relative_to(ROOT)): digest(p.read_text(encoding="utf-8")) for p in paths})
