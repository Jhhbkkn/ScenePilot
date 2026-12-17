from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class Settings:
    data_dir: Path
    concurrency: int = 2
    queue_limit: int = 30
    task_timeout: float = 300
    tool_timeout: float = 20
    token: str = ""
    config_dir: Path = ROOT / "capabilities"
    simulator_url: str = "http://127.0.0.1:8766"
    simulator_token: str = "scenepilot-local-development"
    simulator_admin_token: str = "scenepilot-admin-development"

    def __post_init__(self):
        self.data_dir = Path(self.data_dir).resolve()
        if self.concurrency < 1 or self.queue_limit < 1 or self.task_timeout <= 0 or self.tool_timeout <= 0:
            raise ValueError("并发、队列和超时必须为正数")

    @property
    def db(self):
        return self.data_dir / "workspace.sqlite3"

    @classmethod
    def from_env(cls):
        return cls(data_dir=Path(os.getenv("TASK_DESK_DATA", str(ROOT / "var"))).resolve(),
                   concurrency=int(os.getenv("TASK_DESK_CONCURRENCY", "2")),
                   task_timeout=float(os.getenv("TASK_DESK_TASK_TIMEOUT", "300")),
                   simulator_url=os.getenv("SCENEPILOT_SIMULATOR_URL", "http://127.0.0.1:8766"),
                   simulator_token=os.getenv("SCENEPILOT_SIMULATOR_TOKEN", "scenepilot-local-development"),
                   simulator_admin_token=os.getenv("SCENEPILOT_SIMULATOR_ADMIN_TOKEN", "scenepilot-admin-development"),
                   token=os.getenv("TASK_DESK_TOKEN", ""))
