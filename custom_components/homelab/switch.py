"""Turns the NAS on and off."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import HomeLabError
from .coordinator import HomeLabEntry, NasCoordinator
from .entity import HomeLabEntity

PARALLEL_UPDATES = 1


async def async_setup_entry(hass: HomeAssistant, entry: HomeLabEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    if isinstance(entry.runtime_data, NasCoordinator):
        async_add_entities([PowerSwitch(entry.runtime_data, SwitchEntityDescription(key="power"))])


class PowerSwitch(HomeLabEntity, SwitchEntity):
    coordinator: NasCoordinator

    @property
    def is_on(self) -> bool:
        """While it starts or stops, what it is on its way to."""
        target = self.source_data.get("target")
        return self.source_data["on"] if target is None else target

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"changing": self.source_data.get("target") is not None}

    async def _turn(self, on: bool) -> None:
        try:
            await self.coordinator.client.power(on)
        except HomeLabError as err:
            raise HomeAssistantError(f"The NAS wasn't turned {'on' if on else 'off'}: {err}") from err
        finally:
            await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._turn(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._turn(False)
