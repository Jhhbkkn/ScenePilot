"""Start the existing D-drive lab as detached, logged background services."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import httpx

ROOT = Path(__file__).resolve().parents[2]
LAB = Path(r"D:\job\scenepilot-ha")
LINUX = "/mnt/d/job/scenepilot-ha"
LINUX_REPO = "/mnt/d/job/fast-agent"


def healthy(url, codes=(200,)):
    try:
        return httpx.get(url, trust_env=False, timeout=3).status_code in codes
    except httpx.HTTPError:
        return False


def main():
    if os.name != "nt":
        raise SystemExit("Run this launcher using the Windows project Python")
    cfg = json.loads((ROOT / "var/ha-target.local.json").read_text(encoding="utf-8"))
    logs = LAB / "logs"
    logs.mkdir(exist_ok=True)
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    env_args = [f"{name}={value}" for name, value in {
        "UV_CACHE_DIR": LINUX + "/cache/uv", "UV_PYTHON_INSTALL_DIR": LINUX + "/python",
        "PIP_CACHE_DIR": LINUX + "/cache/pip", "XDG_CACHE_HOME": LINUX + "/cache",
        "TMPDIR": LINUX + "/tmp", "CARGO_HOME": LINUX + "/cache/cargo",
        "RUSTUP_HOME": LINUX + "/cache/rustup",
        "UV_INDEX_URL": "https://pypi.tuna.tsinghua.edu.cn/simple"}.items()]
    started = {}

    def spawn(name, command, env=None):
        with (logs / (name + ".stdout.log")).open("ab") as out, (logs / (name + ".stderr.log")).open("ab") as err:
            process = subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                       stdout=out, stderr=err, creationflags=flags)
        started[name] = process.pid

    if not healthy("http://127.0.0.1:1235/v1/models"):
        spawn("relay", ["wsl.exe", "-d", "Ubuntu-22.04", "--", "env", *env_args,
                        LINUX + "/venv/bin/python", LINUX_REPO + "/integrations/home_assistant/lm_studio_wsl_relay.py"])
    if not healthy(cfg["url"] + "/api/", (200, 401)):
        spawn("home-assistant", ["wsl.exe", "-d", "Ubuntu-22.04", "--", "env", *env_args,
                                LINUX + "/venv/bin/hass", "-c", LINUX + "/config", "--skip-pip"])
    if not healthy("http://127.0.0.1:8767/health"):
        env = {**os.environ, "HA_ASSIST_URL": cfg["url"], "HA_ASSIST_TOKEN": cfg["token"]}
        spawn("workbench", [sys.executable, "-m", "assistant_app", "--data", "var/ha-eval", "serve", "--port", "8767"], env)
    if started:
        (logs / "last-started-processes.json").write_text(json.dumps(started, indent=2), encoding="utf-8")
    for _ in range(45):
        if (healthy("http://127.0.0.1:8767/health") and healthy(cfg["url"] + "/api/", (200, 401))
                and healthy("http://127.0.0.1:1235/v1/models")):
            with httpx.Client(trust_env=False, headers={"Authorization": "Bearer " + cfg["token"]}, timeout=5) as client:
                response = client.get(cfg["url"] + "/api/config")
                response.raise_for_status()
                info = response.json()
                fixture = client.get(cfg["url"] + "/api/scenepilot_fixture/info")
                fixture.raise_for_status()
                if (info.get("state") == "RUNNING" and not info.get("recovery_mode")
                        and not info.get("safe_mode") and fixture.json().get("scope") == "software_only"):
                    print("ScenePilot: http://127.0.0.1:8767")
                    print("Home Assistant: " + cfg["url"])
                    print("Runtime and logs: " + str(LAB))
                    return
        time.sleep(0.5)
    raise SystemExit("Services not ready; inspect D-drive lab logs before retrying")


if __name__ == "__main__":
    main()
