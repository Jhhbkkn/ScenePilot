from __future__ import annotations

from urllib.parse import urlsplit

import httpx

from assistant_app.models import digest


class SceneClient:
    def __init__(self, settings, workspace, task_id):
        self.base = settings.simulator_url.rstrip("/")
        parsed = urlsplit(self.base)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("invalid_trusted_simulator_url")
        self.headers = {"Authorization": "Bearer " + settings.simulator_token,
                        "X-Scene-Owner": digest({"workspace": workspace, "task_id": task_id})}
        self.admin_token = settings.simulator_admin_token
        self.timeout = min(settings.tool_timeout, 15)

    def request(self, method, path, *, body=None, params=None, command_id=None, admin=False):
        headers = {**self.headers}
        if command_id:
            headers["Idempotency-Key"] = command_id
        if admin:
            headers["Authorization"] = "Bearer " + self.admin_token
        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=False, trust_env=False) as client:
                response = client.request(method, self.base + path, headers=headers, json=body, params=params)
        except (httpx.TimeoutException, httpx.NetworkError):
            if command_id:
                return {"status": "unknown", "command_id": command_id, "run_id": None, "reconcile_required": True}
            raise ValueError("scene_service_unavailable_or_timeout") from None
        if response.status_code >= 500 and command_id:
            return {"status": "unknown", "command_id": command_id, "run_id": None, "reconcile_required": True}
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail", "scene_request_failed")
            except ValueError:
                detail = "scene_request_failed"
            if response.status_code == 403:
                raise PermissionError(str(detail))
            raise ValueError(f"scene_http_{response.status_code}:{detail}")
        return response.json()

    def create_environment(self, condition="normal"):
        return self.request("POST", "/admin/environments", body={"condition": condition}, admin=True)
