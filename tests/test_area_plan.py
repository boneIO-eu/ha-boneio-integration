"""The reconcile rule, one pass of it, the answers to its requests, and a run of passes against simulated sides."""

from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import count

import pytest
from homeassistant.helpers.normalized_name_base_registry import normalize_name

from custom_components.boneio.areas import (
    AreaState,
    DeviceView,
    Link,
    MoveHa,
    Plan,
    RenameArea,
    RenameHa,
    SetArea,
    Step,
    Views,
    WriteDevice,
    plan,
    settle,
    step,
)

# --- the rule ---

ROWS = [
    # (base, ha, ctl, agree, can_send, result)
    (None, "a", "b", False, True, Step.ADOPT),
    (("a", "b"), "a", "b", False, True, Step.NONE),
    (("a", "b"), "c", "d", True, True, Step.ADOPT),
    (("a", "b"), "a", "d", False, True, Step.WRITE_HA),
    (("a", "b"), "c", "b", False, True, Step.SEND),
    (("a", "b"), "c", "d", False, True, Step.SEND),
    (("a", "b"), "c", "b", False, False, Step.ADOPT),
]


@pytest.mark.parametrize(("base", "ha", "ctl", "agree", "can_send", "result"), ROWS)
def test_step_for_a_device(
    base: tuple[str, str] | None, ha: str, ctl: str, agree: bool, can_send: bool, result: Step
) -> None:
    def area(value: str) -> str | None:
        return {"a": "h1", "b": "c1", "c": None, "d": None}[value]

    device_base = None if base is None else (area(base[0]), area(base[1]))
    # Changing a value to None is a change too.
    assert step(device_base, area(ha), area(ctl), agree=agree, can_send=can_send) is result


@pytest.mark.parametrize(("base", "ha", "ctl", "agree", "can_send", "result"), ROWS)
def test_step_for_a_name(
    base: tuple[str, str] | None, ha: str, ctl: str, agree: bool, can_send: bool, result: Step
) -> None:
    def name(value: str) -> str:
        return {"a": "Salon", "b": "Salon", "c": "Living room", "d": "Lounge"}[value]

    name_base = None if base is None else (name(base[0]), name(base[1]))
    assert step(name_base, name(ha), name(ctl), agree=agree, can_send=can_send) is result


# --- one pass ---

HA = {"h1": "Salon", "h2": "Kitchen"}
CTL = {"c1": "Salon", "c2": "Kitchen"}


def dev(
    id: str,
    ha: str | None,
    ctl: str | None,
    *,
    child: bool = True,
    input: bool = False,
    new: bool = False,
) -> DeviceView:
    return DeviceView(id=id, ha=ha, ctl=ctl, child=child, input=input, new=new)


def views(
    *devices: DeviceView,
    ha: dict[str, str] | None = None,
    ctl: dict[str, str] | None = None,
    sync: bool = True,
) -> Views:
    return Views(sync=sync, ha_areas=HA if ha is None else ha, ctl_areas=CTL if ctl is None else ctl, devices=devices)


def settled(*devices: DeviceView, ha: dict[str, str] | None = None, ctl: dict[str, str] | None = None) -> AreaState:
    """The state after a first pass over ``devices`` and the areas."""
    state = AreaState({}, {})
    assert plan(state, views(*devices, ha=ha, ctl=ctl)) == Plan((), None)
    return state


def test_no_state_only_adopts() -> None:
    state = AreaState({}, {})
    result = plan(state, views(dev("out1", "h2", "c1"), dev("out2", None, None)))
    assert result == Plan((), None)
    assert state.devices == {"out1": ("h2", "c1"), "out2": (None, None)}
    assert state.areas == {"c1": Link("h1", "Salon", "Salon"), "c2": Link("h2", "Kitchen", "Kitchen")}


def test_new_device_takes_the_controllers_area() -> None:
    state = AreaState({}, {})
    result = plan(state, views(dev("out1", None, "c1", new=True), dev("out2", "h2", "c2", new=True)))
    assert result == Plan((WriteDevice("out1", "h1", None),), None)
    assert state.devices == {"out1": (None, "c1"), "out2": ("h2", "c2")}


def test_new_device_without_a_controller_area_keeps_its_area() -> None:
    state = AreaState({}, {})
    assert plan(state, views(dev("out1", "h1", None, new=True))) == Plan((), None)
    assert state.devices == {"out1": ("h1", None)}


def test_write_creates_an_area_home_assistant_lacks() -> None:
    ctl = {**CTL, "c3": "Garage"}
    state = settled(dev("out1", "h1", "c1"), ctl=ctl)
    result = plan(state, views(dev("out1", "h1", "c3"), ctl=ctl))
    assert result == Plan((WriteDevice("out1", None, "Garage"),), None)
    assert state.devices == {"out1": ("h1", "c1")}


def test_write_clears_the_area() -> None:
    state = settled(dev("out1", "h1", "c1"))
    assert plan(state, views(dev("out1", "h1", None))) == Plan((WriteDevice("out1", None, None),), None)


def test_device_in_an_area_not_announced_is_skipped() -> None:
    state = settled(dev("out1", "h1", "c1"))
    assert plan(state, views(dev("out1", "h1", "c9"), dev("out2", None, "c9", new=True))) == Plan((), None)
    assert state.devices == {"out1": ("h1", "c1")}


def test_cleared_area_of_an_input_is_adopted() -> None:
    state = settled(dev("in1", "h1", "c1", input=True))
    assert plan(state, views(dev("in1", None, "c1", input=True))) == Plan((), None)
    assert state.devices == {"in1": (None, "c1")}


def test_input_moved_to_another_area_is_sent() -> None:
    state = settled(dev("in1", "h1", "c1", input=True))
    result = plan(state, views(dev("in1", "h2", "c1", input=True)))
    assert result == Plan((), SetArea("in1", "Kitchen", "h2"))


def test_change_in_home_assistant_of_a_device_that_is_not_a_child_is_adopted() -> None:
    state = settled(dev("mod1", "h1", "c1", child=False))
    assert plan(state, views(dev("mod1", "h2", "c1", child=False))) == Plan((), None)
    assert state.devices == {"mod1": ("h2", "c1")}


def test_without_sync_nothing_is_sent_but_the_controller_is_followed() -> None:
    state = settled(dev("out1", "h1", "c1"), dev("out2", "h1", "c1"))
    ha = {"h1": "Living room", "h2": "Kitchen"}
    result = plan(state, views(dev("out1", "h2", "c1"), dev("out2", "h1", "c2"), ha=ha, sync=False))
    assert result == Plan((WriteDevice("out2", "h2", None),), None)
    assert state.areas["c1"] == Link("h1", "Living room", "Salon")
    assert state.devices["out1"] == ("h2", "c1")
    # A rename on the controller is not followed either.
    assert plan(state, views(dev("out1", "h2", "c1"), ctl={**CTL, "c1": "Lounge"}, ha=ha, sync=False)) == Plan((), None)
    assert state.areas["c1"] == Link("h1", "Living room", "Lounge")


def test_areas_link_by_name_whatever_the_case() -> None:
    state = settled(ha={"h1": "living ROOM"}, ctl={"c1": "Living room"})
    assert state.areas == {"c1": Link("h1", "living ROOM", "Living room")}


def test_link_goes_with_its_home_assistant_area() -> None:
    state = settled(dev("out1", "h1", "c1"))
    result = plan(state, views(dev("out1", None, "c1"), ha={"h2": "Kitchen"}))
    assert "c1" not in state.areas
    assert result == Plan((), SetArea("out1", None, None))


def test_names_go_before_devices() -> None:
    state = settled(dev("out1", "h1", "c1"))
    result = plan(state, views(dev("out1", "h2", "c1"), ha={"h1": "Living room", "h2": "Kitchen"}))
    assert result == Plan((), RenameArea("c1", "Salon", "Living room"))
    # The device waits for the next pass.
    assert state.devices == {"out1": ("h1", "c1")}


def test_rename_on_the_controller_renames_in_home_assistant() -> None:
    state = settled(dev("out1", "h1", "c1"))
    assert plan(state, views(dev("out1", "h1", "c1"), ctl={**CTL, "c1": "Lounge"})) == Plan(
        (RenameHa("h1", "Lounge"),), None
    )
    assert state.areas["c1"] == Link("h1", "Salon", "Salon")


def test_name_taken_in_home_assistant_moves_the_link_and_the_devices() -> None:
    ha = {**HA, "h3": "Lounge"}
    state = settled(
        dev("out1", "h1", "c1"), dev("out2", "h2", "c1"), dev("out3", "h1", "c2"), dev("out4", "h2", "c1"), ha=ha
    )
    # out4 was moved in Home Assistant back to the old linked area: it moves with the others and sends nothing.
    devices = (dev("out1", "h1", "c1"), dev("out2", "h2", "c1"), dev("out3", "h1", "c2"), dev("out4", "h1", "c1"))
    result = plan(state, views(*devices, ha=ha, ctl={**CTL, "c1": "lounge"}))
    assert result == Plan((MoveHa("out1", "h3"), MoveHa("out4", "h3")), None)
    assert state.areas["c1"] == Link("h3", "Lounge", "lounge")


# --- the answers ---


def test_ok_keeps_what_was_sent_so_a_change_made_meanwhile_is_sent_next() -> None:
    state = settled(dev("out1", "h1", "c1"))
    result = plan(state, views(dev("out1", "h2", "c1")))
    assert result.request == SetArea("out1", "Kitchen", "h2")
    ha = {**HA, "h3": "Lounge"}
    settle(state, result.request, views(dev("out1", None, "c2"), ha=ha), None)
    assert state.devices == {"out1": ("h2", "c2")}
    assert plan(state, views(dev("out1", "h3", "c2"), ha=ha)).request == SetArea("out1", "Lounge", "h3")


@pytest.mark.parametrize("error", ["area_not_supported", ""])
def test_other_error_is_settled_as_ok_and_not_sent_again(error: str) -> None:
    state = settled(dev("out1", "h1", "c1"))
    after = views(dev("out1", "h2", "c1"), ha={"h1": "Living room", "h2": "Kitchen"})
    rename = plan(state, after).request
    assert rename == RenameArea("c1", "Salon", "Living room")
    settle(state, rename, after, error)
    assert state.areas["c1"] == Link("h1", "Living room", "Salon")
    set_area = plan(state, after).request
    assert set_area == SetArea("out1", "Kitchen", "h2")
    settle(state, set_area, after, error)
    assert state.devices == {"out1": ("h2", "c1")}
    assert plan(state, after) == Plan((), None)


def test_name_taken_drops_the_link_and_sends_the_child_devices_by_the_new_name() -> None:
    ha = {"h1": "Salon"}
    devices = (
        dev("out1", "h1", "c1"),
        dev("in1", "h1", "c1", input=True),
        dev("mod1", "h1", "c1", child=False),
        dev("out2", None, "c1"),
    )
    state = settled(*devices, ha=ha)
    renamed = views(*devices, ha={"h1": "Kitchen"})
    rename = plan(state, renamed).request
    assert rename == RenameArea("c1", "Salon", "Kitchen")
    settle(state, rename, renamed, "area_name_taken")
    assert "c1" not in state.areas
    assert state.devices["out1"] == (None, "c1")
    assert state.devices["mod1"] == ("h1", "c1")
    sent = []
    while (request := plan(state, renamed).request) is not None:
        assert isinstance(request, SetArea)
        sent.append(request)
        settle(state, request, renamed, None)
    assert sent == [SetArea("out1", "Kitchen", "h1"), SetArea("in1", "Kitchen", "h1")]


def test_state_round_trips_and_a_bad_record_is_empty() -> None:
    state = AreaState({"out1": ("h1", None)}, {"c1": Link("h1", "Salon", "salon")})
    assert AreaState.from_dict(state.as_dict()) == state
    for bad in (None, {}, {"devices": []}, {"devices": {"out1": ["h1"]}, "areas": {}}, {"devices": {}, "areas": 1}):
        assert AreaState.from_dict(bad) == AreaState({}, {})
    assert AreaState.from_dict({"devices": {"out1": ["h1", 2]}, "areas": {}}) == AreaState({}, {})


# --- a run of passes ---


@dataclass
class Ha:
    areas: dict[str, str]
    devices: dict[str, str | None]
    ids: count[int] = field(default_factory=count)

    def get_or_create(self, name: str) -> str:
        for area_id, area_name in self.areas.items():
            if normalize_name(area_name) == normalize_name(name):
                return area_id
        area_id = f"h_new{next(self.ids)}"
        self.areas[area_id] = name
        return area_id


@dataclass
class Ctl:
    areas: dict[str, str]
    devices: dict[str, str | None]
    inputs: set[str] = field(default_factory=set)
    sync: bool = True
    ids: count[int] = field(default_factory=count)

    def find(self, name: str) -> str | None:
        return next((i for i, n in self.areas.items() if normalize_name(n) == normalize_name(name)), None)

    def set_area(self, device: str, name: str | None) -> None:
        if name is None:
            self.devices[device] = None
            return
        if (area_id := self.find(name)) is None:
            area_id = f"c_new{next(self.ids)}"
            self.areas[area_id] = name
        self.devices[device] = area_id

    def rename_area(self, name: str, new: str) -> str | None:
        area_id = self.find(name)
        assert area_id is not None
        if (other := self.find(new)) is not None and other != area_id:
            return "area_name_taken"
        self.areas[area_id] = new
        return None


def views_of(ha: Ha, ctl: Ctl) -> Views:
    devices = tuple(
        DeviceView(id=d, ha=ha.devices.get(d), ctl=a, child=True, input=d in ctl.inputs, new=False)
        for d, a in ctl.devices.items()
    )
    return Views(sync=ctl.sync, ha_areas=dict(ha.areas), ctl_areas=dict(ctl.areas), devices=devices)


def run(state: AreaState, ha: Ha, ctl: Ctl, during: Callable[[], None] | None = None) -> int:
    """Run passes until one plans nothing; the number of requests. ``during`` runs once, while the first is out."""
    requests = 0
    while (result := plan(state, views_of(ha, ctl))) != Plan((), None):
        for write in result.writes:
            match write:
                case WriteDevice(device, area, create):
                    ha.devices[device] = ha.get_or_create(create) if create is not None else area
                case RenameHa(area, name):
                    ha.areas[area] = name
                case MoveHa(device, area):
                    ha.devices[device] = area
        error = None
        match result.request:
            case None:
                continue
            case SetArea(device, name, _):
                ctl.set_area(device, name)
            case RenameArea(_, name, new):
                error = ctl.rename_area(name, new)
        if during is not None:
            during()
            during = None
        settle(state, result.request, views_of(ha, ctl), error)
        requests += 1
        assert requests < 50, "the passes do not converge"
    return requests


def ha_names(ha: Ha) -> dict[str, str | None]:
    return {d: None if a is None else ha.areas[a] for d, a in ha.devices.items()}


def ctl_names(ctl: Ctl) -> dict[str, str | None]:
    return {d: None if a is None else ctl.areas[a] for d, a in ctl.devices.items()}


def world() -> tuple[AreaState, Ha, Ctl]:
    """Two outputs in Salon and an input in Kitchen, agreed on both sides and remembered."""
    ha = Ha({"h1": "Salon", "h2": "Kitchen", "h3": "Bedroom"}, {"out1": "h1", "out2": "h1", "in1": "h2"})
    ctl = Ctl({"c1": "Salon", "c2": "Kitchen", "c3": "Bedroom"}, {"out1": "c1", "out2": "c1", "in1": "c2"}, {"in1"})
    state = AreaState({}, {})
    assert run(state, ha, ctl) == 0
    return state, ha, ctl


def test_run_area_changed_in_home_assistant() -> None:
    state, ha, ctl = world()
    ha.devices["out1"] = "h2"
    assert run(state, ha, ctl) == 1
    assert ctl_names(ctl)["out1"] == "Kitchen"


def test_run_area_changed_on_the_controller() -> None:
    state, ha, ctl = world()
    ctl.devices["out1"] = "c2"
    assert run(state, ha, ctl) == 0
    assert ha_names(ha)["out1"] == "Kitchen"


def test_run_area_changed_on_both_sides_home_assistant_wins() -> None:
    state, ha, ctl = world()
    ha.devices["out1"] = "h2"
    ctl.devices["out1"] = "c3"
    assert run(state, ha, ctl) == 1
    assert ha_names(ha)["out1"] == ctl_names(ctl)["out1"] == "Kitchen"


def test_run_area_changed_again_while_the_request_is_out() -> None:
    state, ha, ctl = world()
    ha.devices["out1"] = "h2"

    def to_bedroom() -> None:
        ha.devices["out1"] = "h3"

    assert run(state, ha, ctl, to_bedroom) == 2
    assert ctl_names(ctl)["out1"] == "Bedroom"


def test_run_area_renamed_in_home_assistant() -> None:
    state, ha, ctl = world()
    ha.areas["h1"] = "Living room"
    assert run(state, ha, ctl) == 1
    assert ctl.areas["c1"] == "Living room"


def test_run_area_renamed_on_the_controller() -> None:
    state, ha, ctl = world()
    ctl.areas["c1"] = "Living room"
    assert run(state, ha, ctl) == 0
    assert ha.areas["h1"] == "Living room"


def test_run_area_renamed_on_both_sides_home_assistant_wins() -> None:
    state, ha, ctl = world()
    ha.areas["h1"] = "Living room"
    ctl.areas["c1"] = "Lounge"
    assert run(state, ha, ctl) == 1
    assert ha.areas["h1"] == ctl.areas["c1"] == "Living room"


def test_run_home_assistant_area_removed() -> None:
    state, ha, ctl = world()
    ha.devices["out1"] = "h2"
    ctl.devices["out1"] = "c2"
    assert run(state, ha, ctl) == 0
    del ha.areas["h2"]
    ha.devices["out1"] = ha.devices["in1"] = None
    assert run(state, ha, ctl) == 1
    # The input keeps its area on the controller: clearing it there would remove its device.
    assert ctl_names(ctl) == {"out1": None, "out2": "Salon", "in1": "Kitchen"}
    assert ha_names(ha) == {"out1": None, "out2": "Salon", "in1": None}


def test_run_controller_back_without_areas() -> None:
    state, ha, ctl = world()
    ctl.areas.clear()
    ctl.devices = dict.fromkeys(ctl.devices)
    assert run(state, ha, ctl) == 0
    assert ha_names(ha) == {"out1": None, "out2": None, "in1": None}


def test_run_area_renamed_in_home_assistant_to_a_name_taken_on_the_controller() -> None:
    ha = Ha({"h1": "Salon"}, {"out1": "h1", "out2": "h1"})
    ctl = Ctl({"c1": "Salon", "c2": "Kitchen"}, {"out1": "c1", "out2": "c1", "out3": "c2"})
    state = AreaState({}, {})
    assert run(state, ha, ctl) == 0
    ha.areas["h1"] = "Kitchen"
    assert run(state, ha, ctl) == 3
    assert ctl_names(ctl) == {"out1": "Kitchen", "out2": "Kitchen", "out3": "Kitchen"}
    assert ctl.areas["c1"] == "Salon"


def test_run_two_controllers_share_an_area_renamed_on_the_first() -> None:
    ha = Ha({"h1": "Salon"}, {"a1": "h1", "b1": "h1"})
    first, second = Ctl({"c1": "Salon"}, {"a1": "c1"}), Ctl({"d1": "Salon"}, {"b1": "d1"})
    first_state, second_state = AreaState({}, {}), AreaState({}, {})
    assert run(first_state, ha, first) == run(second_state, ha, second) == 0
    first.areas["c1"] = "Living room"
    assert run(first_state, ha, first) == 0
    assert run(second_state, ha, second) == 1
    assert run(first_state, ha, first) == 0
    assert ha.areas["h1"] == first.areas["c1"] == second.areas["d1"] == "Living room"


def test_run_device_sent_into_an_area_renamed_in_the_same_pass_goes_by_the_new_name() -> None:
    ha = Ha({"h1": "Salon", "h2": "Kitchen"}, {"out1": "h1", "out3": "h2"})
    ctl = Ctl({"c1": "Salon", "c2": "Kitchen"}, {"out1": "c1", "out3": "c2"})
    state = AreaState({}, {})
    assert run(state, ha, ctl) == 0
    ctl.areas["c1"] = "Living"
    ha.devices["out3"] = "h1"
    first = plan(state, views_of(ha, ctl))
    assert first.writes == (RenameHa("h1", "Living"),)
    assert first.request == SetArea("out3", "Living", "h1")
    assert run(state, ha, ctl) == 1
    assert ctl_names(ctl) == {"out1": "Living", "out3": "Living"}
    assert "Salon" not in ctl.areas.values()
