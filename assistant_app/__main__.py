from __future__ import annotations

import argparse
import asyncio
import json
import os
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
        if args.command == "ha-eval":
            from assistant_app.ha_assist.evaluation import start_evaluation as start_ha_evaluation
            report, job = start_ha_evaluation(store, settings, "default", {
                "mode": args.mode, "suite": args.suite, "approve": args.approve, "case_ids": args.case_ids})
            await job
            report = store.get("evaluation", report["id"], "default")
            path = settings.data_dir / "reports" / (report["id"] + ".json")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({k: report.get(k) for k in ("id", "status", "target", "total", "completed", "verdict_counts", "accuracy", "error")}, ensure_ascii=False, indent=2))
            print(f"报告：{path}")
            return 0 if report["status"] == "completed" else 1
        if args.command == "scene-eval":
            from assistant_app.scene.evaluation import start_scene_evaluation
            report, job = start_scene_evaluation(store, settings, "default", {"mode": args.mode, "case_ids": args.case_ids})
            await job
            report = store.get("evaluation", report["id"], "default")
            path = settings.data_dir / "reports" / (report["id"] + ".json")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({k:v for k,v in report.items() if k != "results"}, ensure_ascii=False, indent=2))
            print(f"报告：{path}")
            return 0 if report["status"] == "completed" and report["passed"] == report["total"] else 1
        if args.command == "scene-demo":
            from assistant_app.scene.client import SceneClient
            from assistant_app.scene.contracts import SceneRequest
            env = await asyncio.to_thread(SceneClient(settings, "default", "operator").create_environment, args.condition)
            manager = TaskManager(store, settings)
            try:
                request = TaskRequest(goal=args.goal, mode=args.mode, transport=args.transport, options={"create_record": args.record},
                         scene=SceneRequest(scenario=args.scenario, environment_id=env["environment_id"],
                         target="vehicle-demo-01" if args.scenario == "welcome" else "station-demo-01",
                         fixture_ids=["registered_user_nearby", "duplicate_user_nearby"] if args.duplicate else ["registered_user_nearby"]))
                task = manager.create("default", request)
                task = await wait_task(manager, task.id, "default", settings.task_timeout + 10)
                if args.approve and task.status == "waiting_approval":
                    manager.confirm(task.id, "default", task.approval_hash)
                    task = await wait_task(manager, task.id, "default", settings.task_timeout + 10)
                if args.approve_issue and task.status == "waiting_approval" and task.scene["pending_approval"] == "issue":
                    manager.confirm(task.id, "default", task.approval_hash)
                    task = await wait_task(manager, task.id, "default", settings.task_timeout + 10)
                path = settings.data_dir / "reports" / (task.id + ".json")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(task.model_dump(), ensure_ascii=False, indent=2), encoding="utf-8")
                print(json.dumps({"id": task.id, "status": task.status, "result": task.result, "error": task.error,
                     "verdict": (task.scene.get("assessment") or {}).get("verdict"), "approval_hash": task.approval_hash,
                     "tools": [o["tool"] for o in task.outputs], "subtasks": [{"role":s["role"],"steps":s["steps"],"status":s["status"]} for s in task.subtasks],
                     "evidence": str(path)}, ensure_ascii=False, indent=2))
                return 0 if task.status in ("completed", "waiting_approval", "waiting_input") else 1
            finally:
                await manager.close()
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
    parser = argparse.ArgumentParser(description="ScenePilot · 智能交互任务执行与诊断系统")
    parser.add_argument("--data", type=Path, help="数据目录；默认 var/")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    retrieval = sub.add_parser("retrieval-eval", help="真实本地 embedding 的中文检索固定集测量")
    retrieval.add_argument("--base-url", default="http://127.0.0.1:1234/v1")
    retrieval.add_argument("--model", default="text-embedding-nomic-embed-text-v1.5")
    retrieval.add_argument("--output", type=Path, default=ROOT/"var"/"retrieval-zh.json")
    simulator = sub.add_parser("simulator")
    simulator.add_argument("--host", default="127.0.0.1")
    simulator.add_argument("--port", type=int, default=8766)
    scene = sub.add_parser("scene-demo")
    scene.add_argument("--goal", default="按迎宾规则核对配置，执行本次场景并查询回执，采集证据，核验反馈次数与时序，输出证据报告。")
    scene.add_argument("--mode", choices=("offline", "model"), default="offline")
    scene.add_argument("--transport", choices=("mcp", "direct"), default="mcp")
    scene.add_argument("--scenario", choices=("welcome", "industrial"), default="welcome")
    from assistant_app.scene.contracts import EnvironmentInput
    scene.add_argument("--condition", choices=EnvironmentInput.model_json_schema()["properties"]["condition"]["enum"], default="normal")
    scene.add_argument("--duplicate", action="store_true")
    scene.add_argument("--approve", action="store_true", help="批准本次隔离仿真的执行计划")
    scene.add_argument("--record", action="store_true")
    scene.add_argument("--approve-issue", action="store_true", help="另行批准本次问题单写入")
    scene_eval = sub.add_parser("scene-eval")
    scene_eval.add_argument("--mode", choices=("offline", "model"), default="offline")
    scene_eval.add_argument("--case", dest="case_ids", action="append", default=[])
    ha_eval = sub.add_parser("ha-eval", help="对独立Home Assistant Conversation Agent进行真实软件集成评测")
    ha_eval.add_argument("--mode", choices=("rule", "model"), default="rule")
    ha_eval.add_argument("--suite", choices=("ha_assist", "ha_assist_bad_cases"), default="ha_assist")
    ha_eval.add_argument("--case", dest="case_ids", action="append", default=[])
    ha_eval.add_argument("--approve", action="store_true", help="确认本次测试实体的执行与复位计划")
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
    if args.command == "retrieval-eval":
        from assistant_app.retrieval_evaluation import run_benchmark, markdown_report
        report = run_benchmark(args.base_url,args.model)
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        dataset_link = os.path.relpath(ROOT/"eval"/"retrieval_zh"/"README.md",args.output.parent).replace("\\","/")
        args.output.with_suffix(".md").write_text(markdown_report(report,args.output.name,dataset_link),encoding="utf-8")
        print(json.dumps({k:v["summary"] for k,v in report["methods"].items()},ensure_ascii=False,indent=2))
        print(f"报告：{args.output}")
    elif args.command == "simulator":
        import uvicorn
        from assistant_app.scene.simulator import create_app
        from assistant_app.api import InstanceLock
        lock = InstanceLock(settings.data_dir / "simulator.lock")
        try:
            uvicorn.run(create_app(settings.data_dir, settings.simulator_token, settings.simulator_admin_token), host=args.host, port=args.port, workers=1)
        finally:
            lock.close()
    elif args.command == "serve":
        import uvicorn
        from assistant_app.api import create_app
        uvicorn.run(create_app(settings), host=args.host, port=args.port, workers=1)
    else:
        raise SystemExit(asyncio.run(run(args, settings)))


if __name__ == "__main__":
    main()
