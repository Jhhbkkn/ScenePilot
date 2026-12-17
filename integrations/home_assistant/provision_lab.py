"""Initialize only a fresh test instance. Credentials stay in ignored local var/."""
import argparse
import asyncio
import json
import secrets
from pathlib import Path

import aiohttp
import httpx


async def provision(url, output):
    if output.exists():
        raise SystemExit("本地凭据文件已存在，拒绝覆盖")
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=30) as client:
        status = await client.get("/api/onboarding")
        status.raise_for_status()
        if any(s["step"] == "user" and s["done"] for s in status.json()):
            raise SystemExit("目标已创建用户，拒绝接管现有实例；请手动提供测试凭据")
        password = secrets.token_urlsafe(24)
        value = await client.post("/api/onboarding/users", json={"client_id": url + "/", "name": "ScenePilot Lab",
            "username": "scenepilot_lab", "password": password, "language": "zh-Hans"})
        value.raise_for_status()
        response = await client.post("/auth/token", data={"grant_type": "authorization_code",
            "code": value.json()["auth_code"], "client_id": url + "/"})
        response.raise_for_status()
        access_token = response.json()["access_token"]
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps({"url": url, "access_token": access_token,
            "refresh_token": response.json()["refresh_token"], "username": "scenepilot_lab", "password": password,
            "provisioning": "pending_long_lived_token"}, indent=2), encoding="utf-8")
        client.headers["Authorization"] = "Bearer " + access_token
        for step in ("core_config", "analytics"):
            result = await client.post("/api/onboarding/" + step, json={})
            if result.status_code not in (200, 201, 403):
                result.raise_for_status()
        async with aiohttp.ClientSession(trust_env=False) as session:
            async with session.ws_connect(url.replace("http", "ws", 1) + "/api/websocket") as ws:
                await ws.receive_json()
                await ws.send_json({"type": "auth", "access_token": access_token})
                if (await ws.receive_json())["type"] != "auth_ok":
                    raise ValueError("认证失败")
                await ws.send_json({"id": 1, "type": "auth/long_lived_access_token", "client_name": "ScenePilot isolated lab", "lifespan": 365})
                token_result = await ws.receive_json()
                if not token_result.get("success"):
                    raise ValueError("测试令牌创建失败")
                token = token_result["result"]
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(json.dumps({"url": url, "token": token, "username": "scenepilot_lab", "password": password}, indent=2), encoding="utf-8")
                # Registry aliases/areas are fixture setup, not expected test outcomes.
                index = 2
                await ws.send_json({"id": index, "type": "config/area_registry/list"})
                area_result = await ws.receive_json()
                index += 1
                if not area_result.get("success"):
                    raise ValueError("读取测试区域失败")
                areas = {a["name"]: a["area_id"] for a in area_result["result"]}
                for suffix, area, alias in (("study", "书房", "书桌灯"), ("bedroom", "卧室", "卧室主灯")):
                    area_id = areas.get(area)
                    if not area_id:
                        await ws.send_json({"id": index, "type": "config/area_registry/create", "name": area})
                        result = await ws.receive_json()
                        index += 1
                        if not result.get("success"):
                            raise ValueError("测试区域创建失败")
                        area_id = result["result"]["area_id"]
                    await ws.send_json({"id": index, "type": "config/entity_registry/update", "entity_id": "light.scenepilot_" + suffix,
                        "area_id": area_id, "aliases": [alias]})
                    result = await ws.receive_json()
                    index += 1
                    if not result.get("success"):
                        raise ValueError("测试实体注册失败")
    print("Provisioned isolated lab; credentials saved locally:", output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8123")
    parser.add_argument("--output", type=Path, default=Path("var/ha-target.local.json"))
    args = parser.parse_args()
    asyncio.run(provision(args.url.rstrip("/"), args.output))
