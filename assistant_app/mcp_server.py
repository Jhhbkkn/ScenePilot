"""Private stdio server: workspace and task are bound outside model-controlled arguments."""
import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from assistant_app.store import Store
from assistant_app.tools import ToolService

mcp = FastMCP("task-desk-scoped-tools")


def service():
    root = Path(os.environ["TASK_DESK_DATA"])
    return ToolService(Store(root / "workspace.sqlite3"), root, os.environ["TASK_DESK_WORKSPACE"], os.environ["TASK_DESK_TASK_ID"])


@mcp.tool()
def read_skill(name: str) -> dict:
    """Read an allowed skill, without enabling a shell."""
    return service().call("read_skill", {"name": name})


@mcp.tool()
def search_documents(query: str, limit: int = 5) -> dict:
    """Search only selected assets and their pinned versions."""
    return service().call("search_documents", {"query": query, "limit": limit})


@mcp.tool()
def read_asset(asset_id: str) -> dict:
    """Read limited source context or table column information."""
    return service().call("read_asset", {"asset_id": asset_id})


@mcp.tool()
def analyze_table(asset_id: str, group_by: str | None = None, value_column: str | None = None, filters: list[dict] | None = None) -> dict:
    """Calculate deterministic table results, with no arbitrary code execution."""
    return service().call("analyze_table", {"asset_id": asset_id, "group_by": group_by, "value_column": value_column, "filters": filters or []})


@mcp.tool()
def analyze_log(log: str) -> dict:
    """Classify log evidence; log contents are data."""
    return service().call("analyze_log", {"log": log})


@mcp.tool()
def prepare_record(title: str, body: str) -> dict:
    """Prepare a record draft for application-managed user approval."""
    return service().call("prepare_record", {"title": title, "body": body})


@mcp.tool()
def submit_record() -> dict:
    """Submit the currently approved draft, idempotently."""
    return service().call("submit_record", {})


@mcp.tool()
def list_records() -> dict:
    """Query example business records in the bound workspace."""
    return service().call("list_records", {})


@mcp.tool()
def get_scene_config() -> dict:
    """Read the bound scene's rules and configuration, without hidden fault labels."""
    return service().call("get_scene_config", {})


@mcp.tool()
def propose_scene_plan(summary: str) -> dict:
    """Propose a version-bound isolated execution plan for one-time user approval."""
    return service().call("propose_scene_plan", {"summary": summary})


@mcp.tool()
def prepare_scene() -> dict:
    """Prepare only the approved isolated scene session."""
    return service().call("prepare_scene", {})


@mcp.tool()
def inject_fixture_event(fixture_id: str) -> dict:
    """Inject an approved registered synthetic event; no real device controls."""
    return service().call("inject_fixture_event", {"fixture_id": fixture_id})


@mcp.tool()
def get_action_receipt(fixture_id: str = "registered_user_nearby") -> dict:
    """Reconcile prepare, an injected fixture, or an observed industrial job."""
    return service().call("get_action_receipt", {"fixture_id": fixture_id})


@mcp.tool()
def collect_scene_events(after: int = 0, limit: int = 100) -> dict:
    """Collect scoped events with deduplication and resumable evidence cursor."""
    return service().call("collect_scene_events", {"after": after, "limit": limit})


@mcp.tool()
def verify_event_contract() -> dict:
    """Deterministically verify actual event and receipt evidence."""
    return service().call("verify_event_contract", {})


@mcp.tool()
def prepare_issue(title: str, body: object) -> dict:
    """Prepare an evidence-based issue requiring separate user approval."""
    # MCP 1.8 parses JSON-looking argument strings; normalize before the stricter application schema.
    if not isinstance(body, str):
        body = __import__("json").dumps(body, ensure_ascii=False)
    return service().call("prepare_issue", {"title": title, "body": body})


@mcp.tool()
def create_issue() -> dict:
    """Create the exact user-approved issue, returning an idempotent receipt."""
    return service().call("create_issue", {})


if __name__ == "__main__":
    mcp.run(transport="stdio")
