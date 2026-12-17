"""Prepare a new isolated Linux HA config; does not replace an existing config."""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--lm-studio-url", required=True)
    args = parser.parse_args()
    target = args.config.resolve()
    if (target / "configuration.yaml").exists():
        raise SystemExit("已有 configuration.yaml，拒绝覆盖；请检查并手动合并")
    source = Path(__file__).resolve().parent
    target.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source / "configuration.yaml", target / "configuration.yaml")
    shutil.copytree(source / "custom_components", target / "custom_components", ignore=shutil.ignore_patterns("__pycache__"))
    # The local host URL is deployment config and never committed as a credential.
    import json
    (target / "secrets.yaml").write_text("lm_studio_url: " + json.dumps(args.lm_studio_url) + "\n", encoding="utf-8")
    print("Prepared isolated HA config:", target)


if __name__ == "__main__":
    main()
