"""Linux loopback HTTP -> Windows stdio bridge; no firewall or LAN listener."""
import asyncio
from pathlib import Path

from aiohttp import web


async def main():
    root = Path(__file__).resolve().parents[2]
    executable = root / ".venv-workbench" / "Scripts" / "python.exe"
    process = await asyncio.create_subprocess_exec("wslpath", "-w", str(Path(__file__).with_name("lm_studio_stdio.py")), stdout=asyncio.subprocess.PIPE)
    script, _ = await process.communicate()
    script = script.decode().strip()
    gate = asyncio.Semaphore(2)

    async def forward(request):
        if request.path not in ("/v1/models", "/v1/chat/completions"):
            raise web.HTTPNotFound()
        body = await request.text()
        import json
        async with gate:
            child = await asyncio.create_subprocess_exec(str(executable), script,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                async with asyncio.timeout(100):
                    output, _ = await child.communicate(json.dumps({"method": request.method, "path": request.path, "body": body}).encode())
                if child.returncode:
                    return web.json_response({"error": "local_model_bridge_failed"}, status=502)
                value = json.loads(output)
                return web.Response(text=value["body"], status=value["status"], content_type="application/json")
            except (TimeoutError, ValueError):
                if child.returncode is None:
                    child.kill()
                    await child.wait()
                return web.json_response({"error": "local_model_bridge_timeout"}, status=504)
            except asyncio.CancelledError:
                if child.returncode is None:
                    child.kill()
                    await child.wait()
                raise

    app = web.Application(client_max_size=1024 * 1024)
    app.router.add_route("*", "/{tail:.*}", forward)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 1235).start()
    print("WSL loopback LM Studio relay on 127.0.0.1:1235", flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
