"""Actual HA light actions with controlled, explicitly synthetic fault injection."""
from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.helpers.event import async_track_state_change_event


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    async_add_entities([FixtureLight("study", "书房灯"), FixtureLight("bedroom", "卧室灯")])


class FixtureLight(LightEntity):
    _attr_should_poll = False
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_color_mode = ColorMode.BRIGHTNESS

    def __init__(self, suffix, name):
        self.entity_id = "light.scenepilot_" + suffix
        self._attr_unique_id = "scenepilot_" + suffix
        self._attr_name = name
        self._attr_is_on = False
        self._attr_brightness = 128

    @property
    def available(self):
        return not self.hass.states.is_state("input_boolean.scenepilot_device_offline", "on")

    async def async_added_to_hass(self):
        async def updated(event):
            self.async_write_ha_state()
        self.async_on_remove(async_track_state_change_event(self.hass, ["input_boolean.scenepilot_device_offline"], updated))

    async def _apply(self, on, kwargs):
        ignored = self.hass.states.is_state("input_boolean.scenepilot_ignore_command", "on")
        self.hass.bus.async_fire("scenepilot_device_action", {"entity_id": self.entity_id,
            "action": "turn_on" if on else "turn_off", "parameters": kwargs, "ignored": ignored}, context=self._context)
        if not ignored:
            self._attr_is_on = on
            if "brightness" in kwargs:
                self._attr_brightness = int(kwargs["brightness"])
            self.async_write_ha_state()

    async def async_turn_on(self, **kwargs):
        await self._apply(True, kwargs)

    async def async_turn_off(self, **kwargs):
        await self._apply(False, kwargs)
