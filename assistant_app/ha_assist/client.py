from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import aiohttp
import httpx


class HAClient:
    """Fixed server, no implicit write retries; credentials never enter reports."""

    def __init__(self, url, token, timeout=90):
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or parts.path not in ("", "/"):
            raise ValueError("HA_ASSIST_URL 必须是无凭据的服务根地址")
        if not token:
            raise ValueError("请配置 HA_ASSIST_TOKEN")
        self.url, self.token, self.timeout = url.rstrip("/"), token, timeout

    async def request(self, method, path, body=None):
        async with httpx.AsyncClient(trust_env=False, timeout=self.timeout) as client:
            response = await client.request(method, self.url + path,
                                            headers={"Authorization": "Bearer " + self.token}, json=body)
            response.raise_for_status()
            return response.json()

    async def config(self):
        value = await self.request("GET", "/api/config")
        return {k: value.get(k) for k in ("version", "language", "state", "recovery_mode", "safe_mode")}

    async def states(self, entities):
        result = {}
        for entity in entities:
            state = await self.request("GET", "/api/states/" + entity)
            result[entity] = {k: state.get(k) for k in ("state", "attributes", "context", "last_updated")}
        return result

    async def action(self, domain, service, data):
        return await self.request("POST", f"/api/services/{domain}/{service}", data)

    async def converse(self, text, agent, conversation_id, language):
        body = {"text": text, "agent_id": agent, "language": language}
        if conversation_id:
            body["conversation_id"] = conversation_id
        return await self.request("POST", "/api/conversation/process", body)

    @asynccontextmanager
    async def observe(self, entities):
        evidence = {"events": [], "complete": True, "error": None}
        # Subscribe before sending the conversation; receipt confirms subscription.
        async with aiohttp.ClientSession(trust_env=False) as session:
            async with session.ws_connect(self.url.replace("http", "ws", 1) + "/api/websocket", heartbeat=15, timeout=aiohttp.ClientWSTimeout(ws_receive=120)) as ws:
                async with asyncio.timeout(15):
                    hello = await ws.receive_json()
                    if hello.get("type") != "auth_required":
                        raise ValueError("HA WebSocket 握手失败")
                    await ws.send_json({"type": "auth", "access_token": self.token})
                    if (await ws.receive_json()).get("type") != "auth_ok":
                        raise ValueError("HA WebSocket 鉴权失败")
                    for index, event_type in enumerate(("state_changed", "scenepilot_device_action", "scenepilot_agent_trace"), 1):
                        await ws.send_json({"id": index, "type": "subscribe_events", "event_type": event_type})
                        reply = await ws.receive_json()
                        if reply.get("id") != index or not reply.get("success"):
                            raise ValueError("HA 事件订阅失败")

                async def collect():
                    try:
                        async for message in ws:
                            if message.type != aiohttp.WSMsgType.TEXT:
                                evidence.update(complete=False, error="事件连接中断")
                                break
                            event = json.loads(message.data).get("event")
                            if event and (event["event_type"] != "state_changed" or event.get("data", {}).get("entity_id") in entities):
                                if len(evidence["events"]) >= 2000:
                                    evidence.update(complete=False, error="事件数量超过采集上限")
                                    break
                                evidence["events"].append(event)
                        else:
                            evidence.update(complete=False, error="事件连接关闭")
                    except (OSError, ValueError, aiohttp.ClientError):
                        evidence.update(complete=False, error="事件采集失败")

                task = asyncio.create_task(collect())
                try:
                    yield evidence
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
