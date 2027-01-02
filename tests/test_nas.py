"""The NAS source: its switch, events and times."""

import pytest
from homeassistant.core import CoreState
from homeassistant.exceptions import HomeAssistantError

from .test_sources import HOST, add, clock, later  # noqa: F401

STATUS = {
    "nas": True, "on": True, "target": None, "backup_running": False, "next_backup": "2026-12-25T01:00:00+00:00",
    "last_backup": {"result": "ok", "message": "backup finished", "finished": "2026-12-24T01:20:00+00:00", "seconds": 1200, "added": "1.2 GiB"},
    "events": [
        {"id": "1000", "at": "2026-12-24T01:00:00+00:00", "kind": "backup", "type": "started", "message": "backup started", "seconds": None},
        {"id": "1001", "at": "2026-12-24T01:01:00+00:00", "kind": "power", "type": "turned_on", "message": "NAS is on", "by": "backup"},
        {"id": "1002", "at": "2026-12-24T01:20:00+00:00", "kind": "backup", "type": "ok", "message": "backup finished", "seconds": 1200, "added": "1.2 GiB"},
    ],
}  # fmt: skip


def serve(mock, status=200, **changes):
    mock.clear_requests()
    mock.get(f"{HOST}/status", json={**STATUS, **changes}, status=status)


async def test_nas(hass, aioclient_mock, clock):  # noqa: F811
    serve(aioclient_mock)
    result = await add(hass, "nas", {"address": HOST, "key": "tok"})
    assert result["title"] == "NAS" and aioclient_mock.mock_calls[-1][3] == {"Authorization": "Bearer tok"}
    assert hass.states.get("switch.nas_power").state == "on"
    assert hass.states.get("sensor.nas_next_backup").state == "2026-12-25T01:00:00+00:00"
    last = hass.states.get("sensor.nas_last_backup")
    assert last.state == "2026-12-24T01:20:00+00:00" and last.attributes["result"] == "ok" and last.attributes["added"] == "1.2 GiB"
    assert hass.states.get("event.nas_backup").attributes["event_type"] == "ok"
    assert hass.states.get("event.nas_power_event").attributes["by"] == "backup"
    # The same list again gives nothing new, then two at once are both given, in order.
    heard = []
    hass.bus.async_listen("state_changed", lambda e: heard.append(e.data["new_state"].attributes.get("event_type")) if e.data["entity_id"] == "event.nas_backup" else None)
    await later(hass, clock, seconds=31)
    assert heard == []
    more = [{"id": "1003", "at": "x", "kind": "backup", "type": "started", "message": "m"}, {"id": "1004", "at": "x", "kind": "backup", "type": "failed", "message": "failed while backing up"}]
    serve(aioclient_mock, events=[*STATUS["events"], *more], next_backup=None, last_backup=None)
    await later(hass, clock, seconds=31)
    assert [h for i, h in enumerate(heard) if i == 0 or h != heard[i - 1]] == ["started", "failed"]
    assert hass.states.get("event.nas_backup").attributes["message"] == "failed while backing up"
    assert hass.states.get("sensor.nas_next_backup").state == "unknown" and hass.states.get("sensor.nas_last_backup").state == "unknown"
    # A reload doesn't repeat old ones, and gives what came meanwhile.
    heard.clear()
    entry = hass.config_entries.async_entries("homelab")[0]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert "started" not in heard and hass.states.get("event.nas_backup").attributes["event_type"] == "failed"
    serve(aioclient_mock, status=500)
    await later(hass, clock, seconds=31)
    assert hass.states.get("switch.nas_power").state == "unavailable"


async def test_events_wait_for_start(hass, aioclient_mock, clock):  # noqa: F811
    """What happened during a restart is given once automations can hear it."""
    serve(aioclient_mock)
    hass.set_state(CoreState.starting)
    await add(hass, "nas", {"address": HOST, "key": "tok"})
    assert hass.states.get("event.nas_backup").state == "unknown"
    hass.set_state(CoreState.running)
    await later(hass, clock, seconds=31)
    assert hass.states.get("event.nas_backup").attributes["event_type"] == "ok"


async def test_switch(hass, aioclient_mock, clock):  # noqa: F811
    serve(aioclient_mock)
    await add(hass, "nas", {"address": HOST, "key": "tok"})
    turn = lambda to: hass.services.async_call("switch", f"turn_{to}", {"entity_id": "switch.nas_power"}, blocking=True)  # noqa: E731
    serve(aioclient_mock, target=False)
    aioclient_mock.post(f"{HOST}/power", json={"message": "started"}, status=202)
    await turn("off")
    await later(hass, clock, seconds=31)
    assert [c[2] for c in aioclient_mock.mock_calls if c[0] == "POST"] == [{"on": False}]
    state = hass.states.get("switch.nas_power")
    assert state.state == "off" and state.attributes["changing"]
    serve(aioclient_mock)
    aioclient_mock.post(f"{HOST}/power", json={"error": "a backup is running: NAS left on"}, status=409)
    with pytest.raises(HomeAssistantError, match="a backup is running"):
        await turn("off")
    await later(hass, clock, seconds=31)
    assert hass.states.get("switch.nas_power").state == "on"


@pytest.mark.parametrize(("status", "errors"), [(401, {"key": "invalid_auth"}), (404, {"address": "cannot_connect"}), (500, {"address": "cannot_connect"})])
async def test_form_errors(hass, aioclient_mock, status, errors):
    serve(aioclient_mock, status=status)
    assert (await add(hass, "nas", {"address": HOST, "key": "tok"}))["errors"] == errors
