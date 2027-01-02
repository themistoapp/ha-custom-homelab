"""What the NAS and its backup did, as it happens."""

from __future__ import annotations

from homeassistant.components.event import EventEntity, EventEntityDescription
from homeassistant.core import CoreState, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import HomeLabEntry, NasCoordinator
from .entity import HomeLabEntity

PARALLEL_UPDATES = 0
EVENTS = [
    EventEntityDescription(key="backup", event_types=["started", "ok", "warning", "failed"]),
    EventEntityDescription(key="power", event_types=["turned_on", "turned_off", "wake_failed"]),
]


async def async_setup_entry(hass: HomeAssistant, entry: HomeLabEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    if isinstance(entry.runtime_data, NasCoordinator):
        async_add_entities(NasEvent(entry.runtime_data, d) for d in EVENTS)


class NasEvent(HomeLabEntity, EventEntity):
    coordinator: NasCoordinator

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._give()

    @callback
    def _give(self) -> None:
        # Automations only start listening once Home Assistant has started. The next read gives them.
        if self.hass.state is not CoreState.running:
            return
        for event in self.coordinator.new_events(self.entity_description.key):
            if event.get("type") in self.event_types:
                # Home Assistant stamps it with the time now, so "at" says when it really happened.
                self._trigger_event(event["type"], {k: event[k] for k in ("at", "message", "seconds", "added", "by") if event.get(k) is not None})
                self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.coordinator.last_update_success:
            self._give()
        super()._handle_coordinator_update()
