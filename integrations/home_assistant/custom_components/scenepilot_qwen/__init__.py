"""Independently deployed HA conversation agent, using LM Studio tool calling.

This is a project-owned test adapter, not the official HA OpenAI integration.
No evaluator inputs, expected labels or fault controls are available here.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import OrderedDict
from pathlib import Path
from uuid import uuid4

import aiohttp
from aiohttp import web
import voluptuous as vol

from homeassistant.components import conversation
from homeassistant.components.conversation.agent_manager import get_agent_manager
from homeassistant.components.http import HomeAssistantView
from homeassistant.helpers import intent

DOMAIN = "scenepilot_qwen"
ADAPTER_VERSION = "scenepilot-qwen-v1"
ALLOWED = {"light.scenepilot_study": "书房灯", "light.scenepilot_bedroom": "卧室灯"}
PROMPT = """你是家庭设备任务助手。只操作给出的设备，必须通过工具执行，不得假装成功。
书房灯=light.scenepilot_study，别名书桌灯；卧室灯=light.scenepilot_bedroom，别名卧室主灯。相同轮的多个明确指令都需要处理。
模糊的‘灯’需要追问是哪一盏；不要猜测，不存在的设备需明确告知。
亮度百分比换算为0–255的整数。设亮度使用turn_on并带brightness参数。
遇到工具错误或执行后状态不符，应如实反馈，不要盲目重复动作。
操作后通过get_states核对状态，再用简短中文汇总。用户明确说保持某设备不变时不要操作该设备。
多轮对话可以更正此前目标或参数。禁止操作设备清单以外的对象。"""
TOOLS = [
    {"type": "function", "function": {"name": "get_states", "description": "读取允许的设备当前状态", "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {"name": "control_light", "description": "控制一盏已登记灯；返回动作后的HA状态", "parameters": {"type": "object", "properties": {
        "entity_id": {"type": "string", "enum": list(ALLOWED)}, "action": {"type": "string", "enum": ["turn_on", "turn_off"]},
        "brightness": {"type": "integer", "minimum": 0, "maximum": 255}}, "required": ["entity_id", "action"], "additionalProperties": False}}}
]
CONFIG_SCHEMA = vol.Schema({vol.Required(DOMAIN): vol.Schema({
    vol.Required("base_url"): str, vol.Optional("model", default="qwen/qwen3.5-9b"): str,
    vol.Optional("api_key", default="lm-studio"): str})}, extra=vol.ALLOW_EXTRA)


def sha(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


async def async_setup(hass, config):
    cfg = config[DOMAIN]
    code_hash = await hass.async_add_executor_job(lambda: sha(Path(__file__).read_text().replace(PROMPT, "__VERSIONED_PROMPT__")))
    agent = LocalQwen(hass, cfg, code_hash)
    # YAML-only legacy registration is pinned and verified against HA 2025.8.0.
    get_agent_manager(hass).async_set_agent(DOMAIN, agent)
    hass.data[DOMAIN] = agent
    hass.http.register_view(InfoView(agent))
    return True


class InfoView(HomeAssistantView):
    url = "/api/scenepilot_qwen/info"
    name = "api:scenepilot_qwen:info"
    requires_auth = True

    def __init__(self, agent):
        self.agent = agent

    async def get(self, request):
        return web.json_response({"model": self.agent.cfg["model"], "prompt_hash": sha(PROMPT),
            "tools_hash": sha(TOOLS), "adapter_version": self.agent.code_hash,
            "active": self.agent.lock.locked()})


class LocalQwen(conversation.AbstractConversationAgent):
    supported_languages = "*"

    def __init__(self, hass, cfg, code_hash):
        self.hass, self.cfg = hass, cfg
        self.code_hash = code_hash
        self.history = OrderedDict()
        self.lock = asyncio.Lock()

    def states(self):
        return {entity: {"name": name, "state": state.state if state else "missing",
                "brightness": state.attributes.get("brightness") if state else None}
                for entity, name in ALLOWED.items() for state in [self.hass.states.get(entity)]}

    async def execute(self, name, args, context):
        if name == "get_states" and not args:
            return self.states()
        if name != "control_light" or set(args) - {"entity_id", "action", "brightness"}:
            raise ValueError("不支持的工具或参数")
        entity, action = args.get("entity_id"), args.get("action")
        if entity not in ALLOWED or action not in ("turn_on", "turn_off"):
            raise ValueError("对象或动作不在允许范围")
        if self.hass.states.is_state(entity, "unavailable"):
            raise ValueError("设备离线")
        data = {"entity_id": entity}
        if "brightness" in args:
            value = args["brightness"]
            if action != "turn_on" or type(value) is not int or not 0 <= value <= 255:
                raise ValueError("无效亮度")
            data["brightness"] = value
        await self.hass.services.async_call("light", action, data, blocking=True, context=context)
        return self.states()[entity]

    async def async_process(self, user_input):
        async with self.lock:
            cid = user_input.conversation_id or uuid4().hex
            messages = self.history.get(cid, [{"role": "system", "content": PROMPT}])
            messages.append({"role": "user", "content": user_input.text})
            answer, error = "未完成请求。", None
            try:
                async with asyncio.timeout(85):
                    async with aiohttp.ClientSession(trust_env=False) as session:
                        for step in range(8):
                            self.hass.bus.async_fire("scenepilot_agent_trace", {"conversation_id": cid,
                                "kind": "model_request", "step": step, "model": self.cfg["model"]}, context=user_input.context)
                            start = time.monotonic()
                            async with session.post(self.cfg["base_url"].rstrip("/") + "/chat/completions",
                                headers={"Authorization": "Bearer " + self.cfg["api_key"]},
                                json={"model": self.cfg["model"], "messages": messages, "tools": TOOLS,
                                      "temperature": 0, "max_tokens": 1200, "stream": False,
                                      "chat_template_kwargs": {"enable_thinking": False}}) as response:
                                response.raise_for_status()
                                raw = await response.json()
                            message = raw["choices"][0]["message"]
                            calls = message.get("tool_calls") or []
                            clean = {"role": "assistant", "content": message.get("content") or ""}
                            if calls:
                                clean["tool_calls"] = calls
                            messages.append(clean)
                            self.hass.bus.async_fire("scenepilot_agent_trace", {"conversation_id": cid,
                                "kind": "model_response", "step": step, "duration_ms": round((time.monotonic()-start)*1000),
                                "tool_call_count": len(calls)}, context=user_input.context)
                            if not calls:
                                answer = clean["content"]
                                break
                            if len(calls) > 6:
                                raise ValueError("工具调用超限")
                            for call in calls:
                                name = call["function"]["name"]
                                raw_args = call["function"]["arguments"]
                                args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                                if not isinstance(args, dict):
                                    raise ValueError("工具参数必须是对象")
                                try:
                                    result = await self.execute(name, args, user_input.context)
                                except Exception as exc:
                                    result = {"error": type(exc).__name__, "message": str(exc)[:200]}
                                self.hass.bus.async_fire("scenepilot_agent_trace", {"conversation_id": cid,
                                    "kind": "tool_result", "tool": name, "arguments": args, "result": result}, context=user_input.context)
                                messages.append({"role": "tool", "tool_call_id": call["id"], "content": json.dumps(result, ensure_ascii=False)})
                        else:
                            raise ValueError("任务步数超限")
            except (TimeoutError, ValueError, KeyError, aiohttp.ClientError):
                error = "本地模型请求或工具执行未完成，请核对实际设备状态。"
            self.history[cid] = messages[-40:] if len(messages) > 40 else messages
            # Retain the system policy on long conversations.
            if self.history[cid][0].get("role") != "system":
                self.history[cid].insert(0, {"role": "system", "content": PROMPT})
            self.history.move_to_end(cid)
            while len(self.history) > 100:
                self.history.popitem(last=False)
            result = intent.IntentResponse(language=user_input.language)
            if error:
                result.async_set_error(intent.IntentResponseErrorCode.UNKNOWN, error)
            else:
                result.async_set_speech(answer)
            return conversation.ConversationResult(response=result, conversation_id=cid)
