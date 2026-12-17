"""Independent synthetic business service. No model and no real device control."""
from __future__ import annotations

import hmac
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from assistant_app.config import ROOT
from assistant_app.models import digest, now, uid
from assistant_app.scene.contracts import EnvironmentInput, InjectInput, PrepareInput, ReadyInput, scene_spec
from assistant_app.store import Conflict, Store


class Simulation:
    def __init__(self, path):
        self.store = Store(path)
        with self.store.connection(True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS sim_commands (owner TEXT, command_id TEXT, fingerprint TEXT, data TEXT, PRIMARY KEY(owner,command_id))")
            if not db.execute("SELECT 1 FROM objects WHERE kind='environment' AND id='default'").fetchone():
                self.store._put(db, "environment", {"id": "default", "workspace": "admin", "condition": "normal", "ready": True, "version": 1})

    def environment(self, id):
        return self.store.get("environment", id, "admin")

    def create_environment(self, condition):
        env = {"id": uid("env"), "workspace": "admin", "condition": condition,
               "ready": condition != "missing_config", "version": 1, "created_at": now()}
        self.store.put("environment", env)
        return {"environment_id": env["id"], "created_at": env["created_at"]}

    def config(self, environment_id, scenario, target):
        env = self.environment(environment_id)
        spec = scene_spec(scenario)
        value = {"environment_id": environment_id, "scenario": scenario, "target": target, "version": env["version"],
                 "ready": env["ready"], "missing": [] if env["ready"] else ["登记用户与交互状态配置尚未完成"],
                 "spec": spec, "time_basis": "simulated_business_clock_ms", "data_origin": "synthetic_simulator"}
        return {**value, "config_hash": digest(value)}

    def run(self, id, owner):
        return self.store.get("scene_run", id, owner)

    def receipt(self, command_id, owner):
        with self.store.connection() as db:
            row = db.execute("SELECT data FROM sim_commands WHERE owner=? AND command_id=?", (owner, command_id)).fetchone()
        return json.loads(row[0]) if row else {"command_id": command_id, "status": "unknown", "run_id": None}

    @staticmethod
    def event(run, kind, command_id, ms, source, **payload):
        run["events"].append({"event_id": uid("evt"), "scenario_run_id": run["id"], "command_id": command_id,
                              "source": source, "sequence": len(run["events"]) + 1, "occurred_ms": ms,
                              "received_at": now(), "kind": kind, "payload": payload})

    def enact(self, run, command_id, condition):
        spec = scene_spec(run["scenario"])
        n = run["effect_count"]
        start = len(run["events"]) * 10
        self.event(run, spec["required_events"][0], command_id, start, "perception" if run["scenario"] == "welcome" else "job-service",
                   source_event_key="approach-001" if run["scenario"] == "welcome" else "job-001")
        if condition == "permission_denied":
            self.event(run, "action.rejected", command_id, start + 2, "policy", reason="permission_denied")
            return "rejected"
        if n and condition != "duplicate_execution":
            self.event(run, "event.deduplicated", command_id, start + 2, "policy", original_effect_count=n)
            return "applied"
        self.event(run, spec["required_events"][1], command_id, start + 2, "policy")
        self.event(run, "action.accepted", command_id, start + 5, "actuator")
        if condition == "state_unknown":
            return "pending"
        self.event(run, spec["required_events"][2], command_id, start + 10, "actuator")
        run["effect_count"] += 1
        if condition != "feedback_missing":
            self.event(run, spec["feedback_event"], command_id, start + (1500 if condition == "late_feedback" else 15), "feedback",
                       result="completed")
        return "applied"

    def command(self, owner, action, body, run_id=None):
        command_id, fingerprint = body["command_id"], digest({"action": action, "run_id": run_id, "body": body})
        with self.store.connection(True) as db:
            old = db.execute("SELECT fingerprint,data FROM sim_commands WHERE owner=? AND command_id=?", (owner, command_id)).fetchone()
            if old:
                if old[0] != fingerprint:
                    raise Conflict("idempotency_key_parameter_conflict")
                return json.loads(old[1]), False
            if action == "prepare":
                config = self.config(body["environment_id"], body["scenario"], body["target"])
                if config["config_hash"] != body["config_hash"]:
                    raise Conflict("scene_configuration_changed_new_plan_required")
                if not config["ready"]:
                    raise Conflict("scene_configuration_incomplete")
                env = self.environment(body["environment_id"])
                run = {"id": "run_" + digest({"owner": owner, "command": command_id})[:24], "workspace": owner,
                       "scenario": body["scenario"], "target": body["target"], "environment_id": body["environment_id"],
                       "config_hash": body["config_hash"], "created_at": now(), "events": [], "effect_count": 0, "operations": {}}
                status = "applied"
                if body["scenario"] == "industrial":
                    observed_id = "cmd_observed_" + digest(run["id"])[:20]
                    observed_status = self.enact(run, observed_id, env["condition"])
                    observed = {"command_id": observed_id, "run_id": run["id"], "status": observed_status,
                                "effect_count": run["effect_count"], "read_only_observation": True, "created_at": now()}
                    db.execute("INSERT INTO sim_commands VALUES(?,?,?,?)", (owner, observed_id, digest({"observation": run["id"]}), json.dumps(observed)))
                    run["observed_command_id"] = observed_id
                    run["operations"][observed_id] = observed_status
            else:
                row = db.execute("SELECT data FROM objects WHERE kind='scene_run' AND id=? AND workspace=?", (run_id, owner)).fetchone()
                if not row:
                    raise KeyError("scene_run not found")
                run = json.loads(row[0])
                if run["scenario"] != "welcome":
                    raise PermissionError("industrial_adapter_is_read_only")
                env = self.environment(run["environment_id"])
                config = self.config(run["environment_id"], run["scenario"], run["target"])
                if run["config_hash"] != config["config_hash"]:
                    raise Conflict("scene_configuration_changed_new_plan_required")
                status = self.enact(run, command_id, env["condition"])
            receipt = {"command_id": command_id, "run_id": run["id"], "status": status,
                       "effect_count": run["effect_count"], "created_at": now()}
            if action == "prepare":
                receipt["observed_command_id"] = run.get("observed_command_id")
            run["operations"][command_id] = status
            self.store._put(db, "scene_run", run)
            db.execute("INSERT INTO sim_commands VALUES(?,?,?,?)", (owner, command_id, fingerprint, json.dumps(receipt)))
            lose_response = action == "inject" and env["condition"] == "response_lost"
        # Deliberately drop only the first response AFTER the business transaction commits.
        return receipt, lose_response

    def events(self, id, owner, after, limit):
        run = self.run(id, owner)
        events = [e for e in run["events"] if e["sequence"] > after]
        events = events[:limit]
        env = self.environment(run["environment_id"])
        if env["condition"] == "reordered_events":
            events = list(reversed(events))
        if env["condition"] == "event_conflict" and events:
            events.append({**events[0], "payload": {"conflicting": True}})
        through = max((e["sequence"] for e in events), default=after)
        watermark = len(run["events"])
        return {"run_id": id, "events": events, "through": through, "watermark": watermark,
                "stream_complete": through >= watermark and bool(run["events"]) and "pending" not in run["operations"].values(),
                "time_basis": "simulated_business_clock_ms"}


def create_app(data_dir=None, token=None, admin_token=None):
    data_dir = Path(data_dir or os.getenv("SCENEPILOT_SIMULATOR_DATA", str(ROOT / "var" / "simulator")))
    token = token or os.getenv("SCENEPILOT_SIMULATOR_TOKEN", "scenepilot-local-development")
    admin_token = admin_token or os.getenv("SCENEPILOT_SIMULATOR_ADMIN_TOKEN", "scenepilot-admin-development")

    @asynccontextmanager
    async def lifespan(app):
        app.state.simulation = Simulation(data_dir / "simulator.sqlite3")
        yield
    app = FastAPI(title="ScenePilot Synthetic Scene Service", lifespan=lifespan)

    @app.middleware("http")
    async def authorization(request, call_next):
        if request.url.path == "/health":
            return await call_next(request)
        expected = admin_token if request.url.path.startswith("/admin/") else token
        if not hmac.compare_digest(request.headers.get("authorization", ""), "Bearer " + expected):
            return JSONResponse({"detail": "invalid_service_token"}, status_code=401)
        if not request.url.path.startswith("/admin/"):
            owner = request.headers.get("x-scene-owner", "")
            if not __import__("re").fullmatch(r"[a-f0-9]{64}", owner):
                return JSONResponse({"detail": "invalid_owner_scope"}, status_code=403)
            request.state.owner = owner
        return await call_next(request)

    @app.exception_handler(KeyError)
    async def missing(request, exc):
        return JSONResponse({"detail": "resource_not_found_in_scope"}, status_code=404)

    @app.exception_handler(Conflict)
    async def conflict(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(PermissionError)
    async def denied(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.get("/health")
    async def health():
        return {"status": "ok", "service": "synthetic-scene-service", "real_device_control": False}

    @app.post("/admin/environments", status_code=201)
    async def environment(body: EnvironmentInput, request: Request):
        return request.app.state.simulation.create_environment(body.condition)

    @app.put("/admin/environments/{id}/readiness")
    async def readiness(id: str, body: ReadyInput, request: Request):
        def update(value):
            value.update(ready=body.ready, version=value["version"] + 1)
        value = request.app.state.simulation.store.mutate("environment", id, "admin", update)
        return {"environment_id": id, "ready": value["ready"], "version": value["version"]}

    @app.get("/scene/config")
    async def config(request: Request, environment_id: str = "default", scenario: str = "welcome", target: str = "vehicle-demo-01"):
        if scenario not in ("welcome", "industrial"):
            raise HTTPException(422, "unknown_scenario")
        return request.app.state.simulation.config(environment_id, scenario, target)

    @app.post("/scene/runs", status_code=201)
    async def prepare(body: PrepareInput, request: Request, idempotency_key: str = Header()):
        if idempotency_key != body.command_id:
            raise HTTPException(422, "idempotency_key_mismatch")
        receipt, _ = request.app.state.simulation.command(request.state.owner, "prepare", body.model_dump())
        run = request.app.state.simulation.run(receipt["run_id"], request.state.owner)
        return {**receipt, "observed_command_id": run.get("observed_command_id")}

    @app.post("/scene/runs/{id}/events")
    async def inject(id: str, body: InjectInput, request: Request, idempotency_key: str = Header()):
        if idempotency_key != body.command_id:
            raise HTTPException(422, "idempotency_key_mismatch")
        receipt, lose = request.app.state.simulation.command(request.state.owner, "inject", body.model_dump(), id)
        if lose:
            return JSONResponse({"detail": "response_unavailable"}, status_code=503)
        return receipt

    @app.get("/scene/operations/{id}")
    async def receipt(id: str, request: Request):
        return request.app.state.simulation.receipt(id, request.state.owner)

    @app.get("/scene/runs/{id}/events")
    async def events(id: str, request: Request, after: int = 0, limit: int = 100):
        return request.app.state.simulation.events(id, request.state.owner, max(after, 0), min(max(limit, 1), 100))

    return app


app = create_app()
