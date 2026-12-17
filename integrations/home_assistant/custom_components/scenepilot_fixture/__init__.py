"""Software-only test entities; no physical device connection."""
import hashlib
from pathlib import Path

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.helpers import area_registry, entity_registry


async def async_setup(hass, config):
    code_hash = await hass.async_add_executor_job(lambda: hashlib.sha256(
        Path(__file__).read_bytes() + Path(__file__).with_name("light.py").read_bytes()).hexdigest())

    class FixtureInfo(HomeAssistantView):
        url = "/api/scenepilot_fixture/info"
        name = "api:scenepilot_fixture:info"
        requires_auth = True

        async def get(self, request):
            entities = []
            registry = entity_registry.async_get(hass)
            areas = area_registry.async_get(hass)
            for eid in ("light.scenepilot_study", "light.scenepilot_bedroom"):
                entry = registry.async_get(eid)
                area = areas.async_get_area(entry.area_id) if entry and entry.area_id else None
                state = hass.states.get(eid)
                entities.append({"entity_id": eid, "name": state.name if state else None,
                    "aliases": sorted(entry.aliases) if entry else [], "area": area.name if area else None})
            return web.json_response({"fixture_hash": code_hash, "entities": entities,
                "scope": "software_only", "fault_controls": ["ignore_command", "device_offline"]})

    hass.http.register_view(FixtureInfo())
    return True
