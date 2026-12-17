from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from assistant_app.assets import Assets
from assistant_app.config import ROOT, Settings
from assistant_app.models import TaskRequest
from assistant_app.runtime import TaskManager
from assistant_app.store import Store


async def run(args, settings):
    from assistant_app.api import InstanceLock
    from assistant_app.evaluation import start_evaluation, wait_task
    lock = InstanceLock(settings.data_dir / "api.lock")
    store = Store(settings.db)
    try:
        if args.command == "eval":
            report, job = start_evaluation(store, settings, "default", {"mode": args.mode, "suite": "baseline", "agent": args.agent,
                                                                     "split": args.split, "llm_judge": args.llm_judge, "case_ids": args.case_ids})
            await job
            report = store.get("evaluation", report["id"], "default")
            path = settings.data_dir / "reports" / f"{report['id']}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({k: v for k, v in report.items() if k != "results"}, ensure_ascii=False, indent=2))
            print(f"报告：{path}")
            return 0 if report["status"] == "completed" and report.get("accuracy") == 1 else 1
        assets = Assets(store, settings.data_dir / "assets")
        paths = list((ROOT / "demo").glob("*")) if args.command == "demo" else [Path(p) for p in args.file]
        imported = [assets.import_file("default", p.name, p.read_bytes()) for p in paths if p.is_file()]
        options = {"query": args.query or args.goal, "group_by": args.group_by, "value_column": args.value_column}
        if args.record:
            options["create_record"] = True
        manager = TaskManager(store, settings)
        try:
            task = manager.create("default", TaskRequest(goal=args.goal, asset_ids=[a["id"] for a in imported if a["status"] == "ready"],
                                  mode=args.mode, transport=args.transport, agent=args.agent, options=options))
            task = await wait_task(manager, task.id, "default", settings.task_timeout + 10)
            if task.status == "waiting_approval" and args.approve:
                manager.confirm(task.id, "default", task.approval_hash)
                task = await wait_task(manager, task.id, "default", settings.task_timeout + 10)
            print(json.dumps({"id": task.id, "status": task.status, "result": task.result, "error": task.error,
                              "approval_hash": task.approval_hash, "tools": [o["tool"] for o in task.outputs]}, ensure_ascii=False, indent=2))
            for id in task.artifact_ids:
                artifact = store.get("artifact", id, "default")
                path = settings.data_dir / "reports" / task.id / artifact["name"]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(artifact["content"], encoding="utf-8")
                print(f"产物：{path}")
            return 0 if task.status in ("completed", "waiting_approval", "waiting_input") else 1
        finally:
            await manager.close()
    finally:
        lock.close()


def main():
    parser = argparse.ArgumentParser(description="Task Desk · fast-agent 通用任务助手")
    parser.add_argument("--data", type=Path, help="数据目录；默认 var/")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    for name in ("run", "demo"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--goal", default="查询接口 403 处理办法，分析问题记录并生成报告")
        cmd.add_argument("--file", action="append", default=[])
        cmd.add_argument("--mode", choices=("offline", "model"), default="offline")
        cmd.add_argument("--transport", choices=("mcp", "direct"), default="mcp")
        cmd.add_argument("--agent", default="general")
        cmd.add_argument("--query", default="接口 403")
        cmd.add_argument("--group-by", default="category")
        cmd.add_argument("--value-column", default="duration")
        cmd.add_argument("--record", action="store_true")
        cmd.add_argument("--approve", action="store_true", help="明确批准本次演示生成的草稿")
    evaluation = sub.add_parser("eval")
    evaluation.add_argument("--mode", choices=("tools", "offline", "model"), default="tools")
    evaluation.add_argument("--agent", default="general")
    evaluation.add_argument("--split", choices=("all", "development", "heldout"), default="all")
    evaluation.add_argument("--llm-judge", action="store_true", help="额外调用模型独立评分，与断言结果分别记录")
    evaluation.add_argument("--case", dest="case_ids", action="append", default=[], help="只重跑指定样例 ID，可重复指定")
    args = parser.parse_args()
    settings = Settings.from_env()
    if args.data:
        settings.data_dir = args.data.resolve()
    if args.command == "serve":
        import uvicorn
        from assistant_app.api import create_app
        uvicorn.run(create_app(settings), host=args.host, port=args.port, workers=1)
    else:
        raise SystemExit(asyncio.run(run(args, settings)))


if __name__ == "__main__":
    main()
