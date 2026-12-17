"""Real HA experiment: cut the observer WebSocket, retain the HTTP action path."""
from __future__ import annotations

import argparse
import asyncio
import json

import aiohttp
from aiohttp import web

from assistant_app.api import InstanceLock
from assistant_app.config import ROOT
from assistant_app.ha_assist.client import HAClient
from assistant_app.ha_assist.evaluation import assess, load_cases, reset_environment, run_input, target_identity
from assistant_app.models import digest, now


async def verify():
    cfg = json.loads((ROOT / "var/ha-target.local.json").read_text(encoding="utf-8"))
    lease = InstanceLock(ROOT / "var/ha-leases" / (digest(cfg["url"]) + ".lock"))
    direct = HAClient(cfg["url"], cfg["token"])
    target_config = {"url": cfg["url"], "rule_agent": "conversation.home_assistant", "language": "zh-CN"}
    try:
        target = await target_identity(direct, target_config, "rule")
    except BaseException:
        lease.close()
        raise
    disconnected = False
    try:
        async with aiohttp.ClientSession(trust_env=False) as session:
            async def proxy(request):
                nonlocal disconnected
                if request.path == "/api/websocket":
                    downstream = web.WebSocketResponse()
                    await downstream.prepare(request)
                    async with session.ws_connect(cfg["url"].replace("http", "ws", 1) + request.path) as upstream:
                        async def toward_ha():
                            async for message in downstream:
                                if message.type == aiohttp.WSMsgType.TEXT:
                                    await upstream.send_str(message.data)

                        async def toward_observer():
                            nonlocal disconnected
                            async for message in upstream:
                                if message.type == aiohttp.WSMsgType.TEXT:
                                    await downstream.send_str(message.data)
                                    value = json.loads(message.data)
                                    if value.get("type") == "result" and value.get("id") == 3 and value.get("success"):
                                        disconnected = True
                                        await downstream.close()
                                        break

                        tasks = [asyncio.create_task(toward_ha()), asyncio.create_task(toward_observer())]
                        _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                        for task in pending:
                            task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                    return downstream
                headers = {k: v for k, v in request.headers.items() if k.lower() in ("authorization", "content-type")}
                async with session.request(request.method, cfg["url"] + request.path_qs,
                                           headers=headers, data=await request.read()) as response:
                    return web.Response(body=await response.read(), status=response.status,
                                        content_type=response.content_type)

            app = web.Application()
            app.router.add_route("*", "/{path:.*}", proxy)
            runner = web.AppRunner(app, access_log=None)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            try:
                port = site._server.sockets[0].getsockname()[1]
                observed_client = HAClient(f"http://127.0.0.1:{port}", cfg["token"])
                case = load_cases(None, None, "ha_assist")[0]
                actual = await run_input(observed_client, case["input"], target)
                result = assess(case["expected"], actual)
                assert disconnected and actual["entities"]["scenepilot_study"]["state"] == "on"
                assert result["verdict"] == "INCONCLUSIVE" and actual["observation"]["complete"] is False
                evidence = {"created_at": now(), "kind": "real_HA_observer_connection_fault",
                    "fault": "proxy closed observer WebSocket after subscription acknowledgements; HTTP action path retained",
                    "target": target, "input": case["input"], "expected": case["expected"],
                    "result": result, "actual": actual}
                text = json.dumps(evidence, ensure_ascii=False, indent=2) + "\n"
                assert cfg["token"] not in text and cfg["password"] not in text
                output = ROOT / "docs/evidence/ha-assist/observation-gap.json"
                output.write_text(text, encoding="utf-8")
                print("Real HA observer gap: action state ON; verdict INCONCLUSIVE; evidence:", output)
            finally:
                await runner.cleanup()
    finally:
        try:
            await reset_environment(direct)
        finally:
            lease.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--approve", action="store_true", help="确认专用软件实体的执行、断流实验和复位")
    args = parser.parse_args()
    if not args.approve:
        parser.error("请先确认本次专用软件测试计划（--approve）")
    asyncio.run(verify())
