"""Reads each source over HTTP. Only the NAS is ever told to do anything: turn on or off."""

from __future__ import annotations

import asyncio
from ipaddress import ip_address
from typing import Any
from urllib.parse import quote

from aiohttp import ClientError, ClientSession, ClientTimeout
from yarl import URL

TIMEOUT = ClientTimeout(total=10)
PNG = b"\x89PNG"


class HomeLabError(Exception):
    """The source didn't answer, or not with what was expected."""


class HomeLabAuthError(HomeLabError):
    """The source refused the key or token."""


class HomeLabNotFound(HomeLabError):
    """There is nothing at that address."""


# Endings of names that only mean something at home.
HOME_NAMES = (".local", ".lan", ".lab", ".home", ".internal", ".home.arpa", ".localdomain")


def _at_home(address: str) -> bool:
    """Whether an address without http:// or https:// is on a home network or VPN, rather than the internet."""
    try:
        host = URL(f"http://{address}").host or ""
    except ValueError:
        return True
    try:
        return not ip_address(host).is_global
    except ValueError:
        return "." not in host or host.endswith(HOME_NAMES)


def base_url(address: str) -> str:
    """A bare address is plain http at home, such as 192.168.0.10:8080, and https on the internet, as keys are sent to it."""
    address = address.strip().rstrip("/")
    if address.startswith(("http://", "https://")):
        return address
    return f"{'http' if _at_home(address) else 'https'}://{address}"


async def get_json(session: ClientSession, url: str, headers: dict[str, str] | None = None) -> dict[str, Any]:
    try:
        async with session.get(url, headers=headers, timeout=TIMEOUT) as res:
            if res.status in (401, 403):
                raise HomeLabAuthError(f"{res.status} from {url}")
            if res.status == 404:
                raise HomeLabNotFound(f"404 from {url}")
            if res.status >= 400:
                raise HomeLabError(f"{res.status} from {url}")
            data = await res.json(content_type=None)
    except (ClientError, asyncio.TimeoutError, UnicodeDecodeError, ValueError) as err:
        raise HomeLabError(f"No usable answer from {url}: {type(err).__name__}") from err
    if not isinstance(data, dict):
        raise HomeLabError(f"Unexpected answer from {url}")
    return data


class AdsbClient:
    """readsb's JSON files, as ultrafeeder and tar1090 serve them."""

    def __init__(self, session: ClientSession, address: str) -> None:
        self._session = session
        self._base = base_url(address)
        self._dir: str | None = None

    async def aircraft(self) -> dict[str, Any]:
        if self._dir is None:
            try:
                data = await self._aircraft("/data")
                self._dir = "/data"
            except HomeLabNotFound:
                # tar1090 on its own often sits in a folder.
                data = await self._aircraft("/tar1090/data")
                self._dir = "/tar1090/data"
            return data
        return await self._aircraft(self._dir)

    async def _aircraft(self, folder: str) -> dict[str, Any]:
        data = await get_json(self._session, f"{self._base}{folder}/aircraft.json")
        if not isinstance(data.get("aircraft"), list):
            raise HomeLabError("That address doesn't list aircraft")
        return data

    async def stats(self) -> dict[str, Any]:
        """Extra figures; some receivers don't publish them."""
        try:
            return await get_json(self._session, f"{self._base}{self._dir or '/data'}/stats.json")
        except HomeLabError:
            return {}


def feeder_url(address: str) -> str:
    """The feeder's own page is always on port 8754, so the port can be left out."""
    url = base_url(address)
    return url if ":" in url.split("://", 1)[1] or url.startswith("https://") else f"{url}:8754"


class Fr24Client:
    """The status page of Flightradar24's feeder."""

    def __init__(self, session: ClientSession, address: str) -> None:
        self._session = session
        self._base = feeder_url(address)

    async def status(self) -> dict[str, Any]:
        data = await get_json(self._session, f"{self._base}/monitor.json")
        if "feed_status" not in data:
            raise HomeLabError("That address isn't an FR24 feeder")
        return data


class WeatherClient:
    """The station's weather_* functions, on a Supabase REST API."""

    def __init__(self, session: ClientSession, address: str, key: str | None) -> None:
        self._session = session
        base = base_url(address)
        self._base = base if "/rpc" in base else f"{base}/rest/v1/rpc"
        self._headers = {"apikey": key} if key else {}

    async def current(self) -> dict[str, Any]:
        data = await get_json(self._session, f"{self._base}/weather_current", self._headers)
        if "temperature_c" not in data or "time" not in data:
            raise HomeLabError("That address doesn't give a weather reading")
        return data

    async def daily(self) -> list[dict[str, Any]]:
        data = await get_json(self._session, f"{self._base}/weather_daily?days=2", self._headers)
        return [d for d in data.get("days") or [] if isinstance(d, dict)]


class TailwindClient:
    """Tailwind's public board count or, with its diagnostics token, the server and every board."""

    def __init__(self, session: ClientSession, address: str, token: str | None) -> None:
        self._session = session
        self._base = base_url(address)
        self._token = token

    async def status(self) -> dict[str, Any]:
        if not self._token:
            data = await get_json(self._session, f"{self._base}/healthz")
            if not isinstance(data.get("boards"), dict):
                raise HomeLabError("That address isn't Tailwind")
            return {"online": data["boards"].get("online"), "total": data["boards"].get("total"), "built": data.get("builtAt"), "boards": {}}
        data = await get_json(self._session, f"{self._base}/api/diagnostics", {"Authorization": f"Bearer {self._token}"})
        if not isinstance(data.get("boards"), list):
            raise HomeLabError("That address isn't Tailwind")
        boards = {b["slug"]: b for b in data["boards"] if isinstance(b, dict) and b.get("slug")}
        return {
            "online": sum(1 for b in boards.values() if b.get("online")), "total": len(boards), "built": data.get("builtAt"),
            "version": data.get("version"), "started": data.get("startedAt"), "boards": boards,
        }  # fmt: skip

    async def picture(self, slug: str) -> bytes | None:
        """The board's panel as a PNG, or None: an older Tailwind has none, or won't give it to this token."""
        url = f"{self._base}/api/v3/{quote(slug, safe='')}/preview"
        try:
            async with self._session.get(url, headers={"Authorization": f"Bearer {self._token}"}, timeout=TIMEOUT) as res:
                data = await res.read() if res.status == 200 else b""
        except (ClientError, asyncio.TimeoutError):
            return None
        return data if data.startswith(PNG) else None


class NasClient:
    """nas-agent, on the server that backs up to the NAS."""

    def __init__(self, session: ClientSession, address: str, token: str | None) -> None:
        self._session = session
        self._base = base_url(address)
        self._headers = {"Authorization": f"Bearer {token or ''}"}

    async def status(self) -> dict[str, Any]:
        data = await get_json(self._session, f"{self._base}/status", self._headers)
        if "nas" not in data or "on" not in data:
            raise HomeLabError("That address isn't nas-agent")
        return data

    async def power(self, on: bool) -> None:
        """Asks for it to be turned on or off. An error says why it was refused, such as a backup running."""
        try:
            async with self._session.post(f"{self._base}/power", json={"on": on}, headers=self._headers, timeout=TIMEOUT) as res:
                if res.status < 400:
                    return
                answer = await res.json(content_type=None)
        except (ClientError, asyncio.TimeoutError, UnicodeDecodeError, ValueError) as err:
            raise HomeLabError("The server didn't answer") from err
        raise HomeLabError(str(answer.get("error") if isinstance(answer, dict) else res.status))
