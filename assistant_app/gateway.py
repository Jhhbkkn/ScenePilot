from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack

from assistant_app.config import ROOT
from assistant_app.tools import SCENE_INPUTS, TOOL_INPUTS, ToolService


class Gateway:
    def __init__(self, service: ToolService, settings, transport):
        self.service, self.settings, self.transport = service, settings, transport
        self.stack = AsyncExitStack()
        self.session = None

    async def __aenter__(self):
        try:
            return await self.connect()
        except BaseException:
            await self.stack.aclose()
            raise

    async def connect(self):
        if self.transport == "mcp":
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
            env = {**os.environ, "TASK_DESK_DATA": str(self.settings.data_dir),
                   "TASK_DESK_WORKSPACE": self.service.workspace, "TASK_DESK_TASK_ID": self.service.task_id,
                   "PYTHONIOENCODING": "utf-8"}
            env["SCENEPILOT_SIMULATOR_URL"] = self.settings.simulator_url
            env["SCENEPILOT_SIMULATOR_TOKEN"] = self.settings.simulator_token
            env.pop("SCENEPILOT_SIMULATOR_ADMIN_TOKEN", None)
            params = StdioServerParameters(command=sys.executable, args=["-m", "assistant_app.mcp_server"], cwd=str(ROOT), env=env)
            streams = await self.stack.enter_async_context(stdio_client(params))
            self.session = await self.stack.enter_async_context(ClientSession(*streams))
            async with asyncio.timeout(self.settings.tool_timeout):
                await self.session.initialize()
                tools = await self.session.list_tools()
            if not set(TOOL_INPUTS).issubset({t.name for t in tools.tools}):
                raise RuntimeError("MCP tool discovery incomplete")
        return self

    async def __aexit__(self, *exc):
        return await self.stack.__aexit__(*exc)

    async def call(self, tool, args):
        # Validate even before transport; the private server checks again.
        if tool not in TOOL_INPUTS or tool not in self.service.task()["config"]["tools"]:
            raise PermissionError(f"tool_not_allowed:{tool}")
        args = TOOL_INPUTS[tool].model_validate(args).model_dump()
        async with asyncio.timeout(self.settings.tool_timeout):
            if self.session:
                result = await self.session.call_tool(tool, args)
                if result.isError:
                    raise ValueError(" ".join(getattr(c, "text", "") for c in result.content))
                structured = getattr(result, "structuredContent", None)
                if structured:
                    return structured
                text = "".join(getattr(c, "text", "") for c in result.content)
                return json.loads(text)
            if tool in SCENE_INPUTS:
                return await asyncio.to_thread(self.service.call, tool, args)
            return self.service.call(tool, args)
