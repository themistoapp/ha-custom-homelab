"""The morning summary blueprint, run by Home Assistant itself with real statistics."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import async_import_statistics
from homeassistant.core import SupportsResponse
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.yaml import load_yaml
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed, async_mock_service

BLUEPRINT = Path(__file__).parent.parent / "blueprints/automation/homelab/morning_summary.yaml"
EV, TUB, ECO = "sensor.ev_energy", "sensor.tub_energy", "sensor.eco_charged"


@pytest.fixture
async def morning(hass, freezer, tmp_path):
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-30T06:59:00+00:00")

    async def run(kwh=None, forecast=True, kuma=("up", "up"), backup=None, finished="2026-12-30T01:12:00+00:00", ignored=(), tub="heat", soc="85", costs=("1.20", "0.35")):
        kwh = {EV: 24.04, TUB: 3.21, ECO: 1900, **(kwh or {})}
        for entity, total in kwh.items():
            unit = "Wh" if entity == ECO else "kWh"
            hass.states.async_set(entity, 100, {"unit_of_measurement": unit, "device_class": "energy", "state_class": "total_increasing"})
            if total is None:
                continue
            # A lot at 10pm and at 6am, which mustn't count, and the total spread over the night.
            start, rows, at = datetime(2026, 12, 29, 21, tzinfo=dt_util.UTC), [], 1000.0
            for hour in range(11):
                rows.append({"start": start + timedelta(hours=hour), "sum": at, "state": at})
                at += 500 if hour in (0, 8) else total / 7
            meta = {"source": "recorder", "statistic_id": entity, "name": None, "unit_of_measurement": unit, "unit_class": "energy", "has_sum": True, "mean_type": StatisticMeanType.NONE}
            async_import_statistics(hass, meta, rows)
        await get_instance(hass).async_block_till_done()
        entry = MockConfigEntry(domain="uptime_kuma", title="uptime_kuma")
        entry.add_to_hass(hass)
        for i, state in enumerate(kuma):
            device = dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, identifiers={("uptime_kuma", str(i))}, name=["Jellyfin", "UniFi DNS"][i])
            for kind, value in (("status", state), ("url", "http://down")):
                e = er.async_get(hass).async_get_or_create("sensor", "uptime_kuma", f"{i}_{kind}", suggested_object_id=f"kuma_{i}_{kind}", config_entry=entry, device_id=device.id)
                hass.states.async_set(e.entity_id, value)
        hass.states.async_set("weather.home", "cloudy")
        hass.states.async_set("climate.tub", tub, {"current_temperature": 38.5} if tub != "unavailable" else {})
        hass.states.async_set("sensor.soc", soc)
        for i, cost in enumerate(costs):
            hass.states.async_set(f"sensor.cost{i}", cost)
        hass.states.async_set("sensor.nas_last_backup", finished, {"result": "ok", "message": "backup finished", "running": False, "seconds": 720, "added_gb": 1.23, "awake_seconds": 780, **(backup or {})})
        days = [{"datetime": f"2026-12-{d}T12:00:00+00:00", "temperature": t, "condition": c} for d, t, c in ((29, 1.0, "snowy"), (30, 9.4, "partlycloudy"), (31, 5.0, "sunny"))]
        async_mock_service(hass, "weather", "get_forecasts", response={"weather.home": {"forecast": days if forecast else []}}, supports_response=SupportsResponse.ONLY)
        assert await async_setup_component(hass, "recorder", {})
        sent = async_mock_service(hass, "notify", "test")
        folder = Path(hass.config.path("blueprints/automation/homelab"))
        folder.mkdir(parents=True, exist_ok=True)
        text = BLUEPRINT.read_text()
        phone = "  - domain: mobile_app\n    type: notify\n    device_id: !input phone\n    title:"
        assert phone in text
        # No phone here: the same message goes to a stand-in.
        text = text.replace(phone, "  - action: notify.test\n    data:\n      title:").replace('    message: "{{ message[0]', '      message: "{{ message[0]').replace("    data:\n      tag:", "      data:\n        tag:").replace("      url:", "        url:").replace("      clickAction:", "        clickAction:")
        (folder / "morning_summary.yaml").write_text(text)
        inputs = {
            "phone": "x", "person": "Sam", "weather": "weather.home", "ev_energy": EV, "tub_energy": TUB, "tub": "climate.tub", "battery_energy": ECO, "battery_level": "sensor.soc",
            "costs": [f"sensor.cost{i}" for i in range(len(costs))], "backup": "sensor.nas_last_backup", "ignored": list(ignored), "dashboard": "/lovelace/morning",
        }  # fmt: skip
        try:
            assert await async_setup_component(hass, "automation", {"automation": {"alias": "Morning", "use_blueprint": {"path": "homelab/morning_summary.yaml", "input": inputs}}})
            await hass.async_block_till_done()
            freezer.move_to("2026-12-30T07:00:01+00:00")
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done(wait_background_tasks=True)
        finally:
            (folder / "morning_summary.yaml").unlink()
        await hass.services.async_call("automation", "turn_off", {"entity_id": "automation.morning"}, blocking=True)
        assert len(sent) == 1 and sent[0].data["title"] == "Good morning Sam"
        assert sent[0].data["data"] == {"tag": "homelab-morning", "url": "/lovelace/morning", "clickAction": "/lovelace/morning"}
        return sent[0].data["message"].split("\n")

    return run


async def test_everything_well(morning):
    assert await morning() == [
        "The forecast for today is 9°C with partly cloudy conditions.",
        "Last night your EV charged 24.0 kWh.",
        "The hot tub used 3.2 kWh and it is at 38.5°C.",
        "Your EcoFlow charged 1.9 kWh and is at 85%.",
        "Your NAS woke for 13 mins and backed up 1.2GB of additional files.",
        "Energy used so far today: £1.55.",
        "All services are running.",
    ]


async def test_quiet_night(morning):
    assert await morning(kwh={EV: 0.02, TUB: 0.1, ECO: 0}, backup={"awake_seconds": None, "added_gb": 0.02}, kuma=("up", "down"), ignored=["sensor.kuma_1_status"]) == [
        "The forecast for today is 9°C with partly cloudy conditions.",
        "The hot tub didn't heat and it is at 38.5°C.",
        "Your EcoFlow didn't charge and is at 85%.",
        "Your NAS backed up under 0.1GB of additional files in 12 mins.",
        "Energy used so far today: £1.55.",
        "All services are running.",
    ]


async def test_things_wrong(morning):
    assert await morning(kwh={EV: None, TUB: None, ECO: None}, forecast=False, tub="unavailable", soc="unavailable", costs=("1.20", "unavailable"), backup={"result": "failed", "message": "failed while waking the NAS."}, kuma=("down", "down")) == [
        "Today's forecast is unavailable.",
        "The hot tub is unavailable.",
        "Your EcoFlow is unavailable.",
        "The NAS had an error: the backup failed while waking the NAS.",
        "Energy used so far today: £1.20 (one meter is missing).",
        "Some services are down: Jellyfin, UniFi DNS.",
    ]


@pytest.mark.parametrize(
    ("backup", "finished", "line"),
    [
        ({"running": True}, "2026-12-29T01:12:00+00:00", "The NAS backup is still running."),
        ({}, "2026-12-29T01:12:00+00:00", "The NAS backup didn't run last night."),
        ({}, "unavailable", "The NAS backup status is unavailable."),
        ({"result": "warning", "message": "finished with a warning: Some files could not be read."}, "2026-12-30T01:12:00+00:00", "Your NAS woke for 13 mins and backed up 1.2GB of additional files. The backup finished with a warning: Some files could not be read."),
    ],
)
async def test_backup_states(morning, backup, finished, line):
    assert (await morning(backup=backup, finished=finished))[4] == line


def test_blueprint_reads():
    assert load_yaml(str(BLUEPRINT))["blueprint"]["domain"] == "automation"
