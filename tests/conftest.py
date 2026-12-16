"""Shared test fixtures."""

# Import the package under test before Home Assistant mounts its test config directory,
# which ships its own `custom_components` and would otherwise shadow this one.
import custom_components.boneio  # noqa: F401, I001

import asyncio
import json
import ssl
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aioboneio import (
    Area,
    AreasChanged,
    BoneIOError,
    Connected,
    ControllerReady,
    Device,
    DeviceUpdated,
    Disconnected,
    Entity,
    EntityAdded,
    EntityRemoved,
    EntityUpdated,
    Hello,
    Key,
    Message,
    NotConnected,
    PairingOffer,
    SnapshotLoaded,
    StateChanged,
)
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.boneio.const import DOMAIN

SNAPSHOT = Path(__file__).parent / "fixtures" / "snapshot.json"
KEY = {
    "id": "key1",
    "secret": "secret1",
    "created_at": "2026-12-01T00:00:00+00:00",
    "expires_at": "2027-12-01T00:00:00+00:00",
}

type SetupIntegration = Callable[..., Awaitable[tuple[MockConfigEntry, "FakeClient"]]]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Make Home Assistant load the integration under test in every test."""


class FakeClient:
    """Stands in for ``aioboneio.Client``: the same picture and listeners, driven by the test.

    The picture lives in dicts changed in place behind read-only views, as in ``Client``.
    """

    def __init__(self, snapshot: dict[str, Any], hello: Hello) -> None:
        self._areas: dict[str, Area] = {}
        self._devices: dict[str, Device] = {}
        self._entities: dict[str, Entity] = {}
        self.areas = MappingProxyType(self._areas)
        self.devices = MappingProxyType(self._devices)
        self.entities = MappingProxyType(self._entities)
        self.hello = hello
        self.connected = False
        self.ready = False
        self.commands: list[tuple[str, str, dict[str, Any]]] = []
        # Every area request, as (request, *arguments), also one that raised: ``call_error`` for ``set_area``,
        # ``rename_error`` for ``rename_area``.
        self.calls: list[tuple[Any, ...]] = []
        self.call_error: BoneIOError | None = None
        self.rename_error: BoneIOError | None = None
        # What the controller allows; names are off until a test turns them on. ``rename`` appends to ``calls`` as
        # ("rename", device, name) and raises ``name_error``.
        self.permissions = {
            "control": True,
            "alarm": True,
            "system": True,
            "areas": True,
            "area_names": True,
            "names": False,
        }
        self.name_error: BoneIOError | None = None
        # Every area list a controller that takes one was sent.
        self.area_lists: list[list[str]] = []
        # While set, an area request stays open until the test sets this event.
        self.hold: asyncio.Event | None = None
        self.start_error: BoneIOError | None = None
        self.stops = 0
        # What the integration constructed the client with.
        self.host = ""
        self.key: Key | None = None
        self.tls: Any = None
        self.port = 0
        self.on_new_key: Callable[[Key], Awaitable[None]] | None = None
        self._listeners: list[Callable[[Message], None]] = []
        self.load(snapshot)

    def load(self, snapshot: dict[str, Any]) -> None:
        """Replace the picture with the areas, devices and entities of a ``snapshot`` message."""
        _refill(self._areas, [Area.from_dict(item) for item in snapshot["areas"]])
        _refill(self._devices, [Device.from_dict(item) for item in snapshot["devices"]])
        _refill(self._entities, [Entity.from_dict(item) for item in snapshot["entities"]])

    def push(self, message: Message) -> None:
        """Change the picture as ``Client`` does for ``message``, then call the listeners."""
        match message:
            case Connected(hello=hello):
                self.connected, self.hello, self.ready = True, hello, hello.ready
            case Disconnected():
                self.connected = self.ready = False
            case SnapshotLoaded():
                # A snapshot only ever comes on an open connection.
                self.connected = True
            case ControllerReady():
                self.ready = True
            case StateChanged(entity=entity) | EntityAdded(entity=entity) | EntityUpdated(entity=entity):
                self._entities[entity.id] = entity
            case EntityRemoved(entity_id=entity_id):
                self._entities.pop(entity_id, None)
            case DeviceUpdated(device=device):
                self._devices[device.id] = device
            case AreasChanged(areas=areas):
                _refill(self._areas, list(areas))
        for listener in list(self._listeners):
            listener(message)

    def listen(self, listener: Callable[[Message], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    async def start(self) -> None:
        if self.start_error is not None:
            raise self.start_error
        self.connected, self.ready = True, self.hello.ready

    async def stop(self) -> None:
        self.stops += 1
        if self.connected:
            self.push(Disconnected(error=None, retrying=False))

    async def command(self, entity_id: str, command: str, args: dict[str, Any] | None = None) -> None:
        self.commands.append((entity_id, command, dict(args or {})))

    async def set_area(self, device_id: str, area_name: str | None) -> None:
        self.calls.append(("set_area", device_id, area_name))
        if self.hold is not None:
            await self.hold.wait()
        if self.call_error is not None:
            raise self.call_error

    async def rename(self, device_id: str, name: str) -> None:
        self.calls.append(("rename", device_id, name))
        if self.name_error is not None:
            raise self.name_error

    async def send_areas(self, names: list[str]) -> bool:
        if not self.connected:
            raise NotConnected()
        if "client_areas" not in self.hello.accepts:
            return False
        self.area_lists.append(list(names))
        return True

    async def rename_area(self, area_name: str, new_name: str) -> None:
        self.calls.append(("rename_area", area_name, new_name))
        if self.hold is not None:
            await self.hold.wait()
        if self.rename_error is not None:
            raise self.rename_error


def _refill[T: (Area, Device, Entity)](items: dict[str, T], new: list[T]) -> None:
    items.clear()
    items.update((item.id, item) for item in new)


def snapshot_for(serial: str) -> dict[str, Any]:
    """The fixture snapshot of a controller whose serial is ``serial``; every id holds the serial."""
    data: dict[str, Any] = json.loads(SNAPSHOT.read_text().replace("blk_test01", serial))
    return data


@pytest.fixture
def setup_integration(hass: HomeAssistant) -> Iterator[SetupIntegration]:
    """Set up an entry for a controller, its client replaced by a ``FakeClient`` kept across reloads."""
    fakes: dict[str, FakeClient] = {}

    def make_client(
        session: Any,
        host: str,
        key: Key,
        *,
        tls: Any,
        port: int = 8443,
        on_new_key: Callable[[Key], Awaitable[None]] | None = None,
    ) -> FakeClient:
        fake = fakes[host]
        fake.host, fake.key, fake.tls, fake.port, fake.on_new_key = host, key, tls, port, on_new_key
        return fake

    async def setup(
        snapshot: dict[str, Any] | None = None, *, serial: str = "blk_test01"
    ) -> tuple[MockConfigEntry, FakeClient]:
        host = f"{serial}.local"
        hello = Hello(
            version=1,
            min_version=1,
            serial=serial,
            name=serial,
            model="boneIO Black",
            device_type="32x10A",
            app_version="1.7.0",
            ready=True,
            accepts=("client_areas",),
        )
        fake = fakes[host] = FakeClient(snapshot_for(serial) if snapshot is None else snapshot, hello)
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id=serial,
            title=serial,
            data={"host": host, "port": 8443, "trust": "hostname", "ca": None, "key": KEY},
        )
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return entry, fake

    with patch("custom_components.boneio.Client", new=make_client):
        yield setup


HELLO = Hello(
    version=1,
    min_version=1,
    serial="blk_new01",
    name="Kitchen",
    model="boneIO Black",
    device_type="32x10A",
    app_version="1.7.0",
    ready=True,
)
DER = b"\x30\x03der"
# What a code form posts once the person ticked that the codes match.
CODES_OK = {"codes_match": True}
COMPARISON = "NX2C-GNYZ-NIHS-PP4F"
PAIRING_CODE = "HA-04106-1050r-3gg28a"


def offer(trust: str = "pinned") -> PairingOffer:
    pinned = trust == "pinned"
    return PairingOffer(
        trust,  # type: ignore[arg-type]
        DER if pinned else None,
        COMPARISON if pinned else None,
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
        "ctl.local",
        8443,
    )


class Mocks(SimpleNamespace):
    fetch: AsyncMock
    pair: AsyncMock
    client: MagicMock


@pytest.fixture
def mocks() -> Iterator[Mocks]:
    client = MagicMock()
    client.hello = HELLO
    client.start = AsyncMock()
    client.stop = AsyncMock()
    key = Key.from_dict(KEY)
    with (
        patch("custom_components.boneio.config_flow.fetch_pairing", AsyncMock(return_value=offer())) as fetch,
        patch("custom_components.boneio.config_flow.pair_with_code", AsyncMock(return_value=key)) as pair,
        patch("custom_components.boneio.config_flow.Client", return_value=client),
        patch("custom_components.boneio.async_setup_entry", return_value=True),
    ):
        yield Mocks(fetch=fetch, pair=pair, client=client)
