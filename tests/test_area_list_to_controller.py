"""Home Assistant's areas, by name, go to a controller that takes them, for its panel to offer for import."""

from dataclasses import replace

from aioboneio import Disconnected, SnapshotLoaded
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar

from .conftest import SetupIntegration


def names(hass: HomeAssistant) -> list[str]:
    return [area.name for area in ar.async_get(hass).async_list_areas()]


async def test_the_list_goes_after_every_snapshot(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    ar.async_get(hass).async_create("Gabinet")
    _, fake = await setup_integration()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.area_lists[-1] == names(hass)
    assert "Gabinet" in fake.area_lists[-1]

    sent = len(fake.area_lists)
    fake.push(Disconnected(error=None, retrying=True))
    fake.push(SnapshotLoaded())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(fake.area_lists) == sent + 1


async def test_the_list_goes_again_when_an_area_changes(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    await hass.async_block_till_done(wait_background_tasks=True)
    registry = ar.async_get(hass)

    pokoj = registry.async_create("Pokój dziecka")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "Pokój dziecka" in fake.area_lists[-1]

    registry.async_update(pokoj.id, name="Pokój Ani")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "Pokój Ani" in fake.area_lists[-1] and "Pokój dziecka" not in fake.area_lists[-1]

    registry.async_delete(pokoj.id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.area_lists[-1] == names(hass)


async def test_no_list_with_areas_not_sent(hass: HomeAssistant, setup_integration: SetupIntegration) -> None:
    entry, fake = await setup_integration()
    hass.config_entries.async_update_entry(entry, options={"sync_areas": False})
    await hass.async_block_till_done(wait_background_tasks=True)
    sent = len(fake.area_lists)

    ar.async_get(hass).async_create("Gabinet")
    fake.push(SnapshotLoaded())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(fake.area_lists) == sent


async def test_no_list_to_a_controller_that_does_not_take_it(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    fake.hello = replace(fake.hello, accepts=())
    fake.area_lists.clear()

    ar.async_get(hass).async_create("Gabinet")
    fake.push(SnapshotLoaded())
    await hass.async_block_till_done(wait_background_tasks=True)
    assert fake.area_lists == []
    assert fake.calls == []


async def test_a_controller_not_connected_is_skipped_quietly(
    hass: HomeAssistant, setup_integration: SetupIntegration
) -> None:
    _, fake = await setup_integration()
    fake.push(Disconnected(error=None, retrying=True))
    sent = len(fake.area_lists)

    ar.async_get(hass).async_create("Gabinet")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(fake.area_lists) == sent
