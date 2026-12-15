"""Auto names: Home Assistant's names, areas, floors and the library's
commands for them, heard without being saved (voice_incubator/auto_names.py);
and the Names page's warning about names likely to be misheard
(voice_incubator/name_quality.py)."""

from __future__ import annotations

import json

import pytest
from adapt_ctc.config import ConfigError

from voice_incubator import auto_names
from voice_incubator.hass import Area, Catalog, Entity, Floor
from voice_incubator.name_quality import codes, warnings
from voice_incubator.store import Device, Store, compile_store, new_store

DIMMABLE = {"supported_color_modes": ["brightness"]}


def catalog(*entities: Entity, exposed: set[str] | None = None) -> Catalog:
    found = Catalog()
    found.floors["down"] = Floor("down", "Downstairs", ["Ground Floor"])
    found.areas["kitchen"] = Area("kitchen", "Kitchen", ["Cookhouse", "kitchen"], "down")
    found.areas["office"] = Area("office", "Office", [], "down")
    found.entities = {e.entity_id: e for e in entities}
    found.exposed = set(found.entities) if exposed is None else exposed
    return found


def home() -> Catalog:
    return catalog(
        Entity("light.kitchen_ceiling", "Kitchen Ceiling Light", ["Kitchen Big Light"], "kitchen", attributes=DIMMABLE),
        Entity("light.office_ceiling", "Office Ceiling Light", [], "office", attributes=DIMMABLE),
        Entity("lock.back_door", "Back Door", [], "kitchen", attributes={}),
        Entity("cover.blinds", "Office Blinds", [], "office", attributes={"supported_features": 3}),
        Entity("media_player.tv1", "Bedroom TV", [], None, attributes={"supported_features": 0}),
        Entity("media_player.tv2", "Bedroom TV", [], None, attributes={"supported_features": 0}),
        Entity("switch.kettle", "Kettle", ["Teapot"], None, attributes={}),
        Entity("weather.home", "Home", [], None, attributes={}),
    )


def test_names_are_home_assistants_as_the_names_page_suggests():
    auto = auto_names.derive(home(), {})
    entities = auto.names["entities"]
    # In its area without the area, its aliases too; in the whole house with it.
    assert entities["light.kitchen_ceiling"] == {"name": "Ceiling Light", "aliases": ["Big Light"], "house": ["Kitchen Ceiling Light"]}
    assert entities["lock.back_door"] == {"name": "Back Door", "aliases": [], "house": ["Kitchen Back Door"]}
    # In no area: its name and aliases in the whole house.
    assert entities["switch.kettle"] == {"house": ["Kettle", "Teapot"]}
    # Every area and floor, with its aliases (not its name again).
    assert auto.names["areas"]["kitchen"] == {"name": "Kitchen", "aliases": ["Cookhouse"]}
    assert auto.names["floors"]["down"] == {"name": "Downstairs", "aliases": ["Ground Floor"]}
    # Not a kind a command acts on.
    assert "weather.home" not in entities


def test_a_shared_whole_house_name_is_heard_for_neither():
    auto = auto_names.derive(home(), {})
    assert auto.dropped == {"media_player.tv1": ["Bedroom TV"], "media_player.tv2": ["Bedroom TV"]}
    # In no area and no name left: nothing reaches them.
    assert "media_player.tv1" not in auto.names["entities"]


def test_only_what_is_exposed_and_nothing_until_it_is_known():
    found = home()
    found.exposed = {"light.office_ceiling"}
    assert list(auto_names.derive(found, {}).names["entities"]) == ["light.office_ceiling"]
    found.exposed = None
    unknown = auto_names.derive(found, {})
    assert not unknown.known and not unknown.names["entities"] and not unknown.commands
    assert auto_names.derive(None, {}) == auto_names.Auto()


def test_commands_for_what_the_devices_can_do():
    commands = auto_names.derive(home(), {}).commands
    for command_id in ("turn_on_here", "turn_on_device", "turn_on_place", "set_brightness_device", "lock", "lock_all",
                       "close_covers_here", "close_covers_device", "is_locked"):
        assert command_id in commands, command_id
    assert commands["turn_on_device"] == "lights/turn_on_device"
    # No light changes color; no cover can be set to a position; no music player is exposed by a name.
    for command_id in ("light_color_device", "light_color_here", "cover_position_device", "pause_music_device", "what_time"):
        assert command_id not in commands, command_id


def test_unlocking_and_opening_only_when_turned_on():
    plain = auto_names.derive(home(), {}).commands
    assert "unlock" not in plain and not any(c.startswith("open_covers") for c in plain)
    both = auto_names.derive(home(), {auto_names.OPEN_SETTING: True}).commands
    assert "unlock" in both and "open_covers_device" in both


def test_finding_music_needs_music_assistant():
    player = {"supported_features": 4}
    found = catalog(Entity("media_player.speaker", "Kitchen Speaker", [], "kitchen", attributes=player))
    commands = auto_names.derive(found, {}).commands
    assert "pause_music_device" in commands and "set_volume_here" in commands
    assert "play_music_device" not in commands
    found.entities["media_player.speaker"].platform = "music_assistant"
    assert "play_music_device" in auto_names.derive(found, {}).commands


def test_heard_in_place_of_the_saved_names_with_the_commands():
    data = new_store("en")
    data["names"] = {"entities": {"light.office_ceiling": {"name": "Lampy"}}}
    data["commands"]["turn_on_device"] = {"from": "lights/turn_on_device", "off": ["kitchen"]}
    auto = auto_names.derive(home(), {})
    compiled = compile_store(data, (), auto)
    assert compiled.devices["light.office_ceiling"] == Device(here=("Ceiling Light",), house=("Office Ceiling Light",))
    assert compiled.data["names"]["areas"]["kitchen"] == {"name": "Kitchen", "aliases": ["Cookhouse"]}
    # The home's own goes first: one following the same library command is not added again.
    assert "turn_on_device" not in compiled.auto_commands
    assert compiled.commands["turn_on_device"].off == ("kitchen",)
    assert "turn_off_device" in compiled.auto_commands and "turn_off_device" in compiled.commands
    # Without auto: the saved names, and the saved commands alone.
    manual = compile_store(data)
    assert manual.devices["light.office_ceiling"].here == ("Lampy",)
    assert not manual.auto_commands and "turn_off_device" not in manual.commands


def test_in_another_language_than_the_files():
    from voice_incubator import languages

    data = {**new_store("en"), "language": "de"}
    auto = auto_names.derive(home(), {})
    added = auto_names.to_add(data["commands"], auto, languages.current().code, "de")
    assert added["turn_on_device"] == {"from": "lights/turn_on_device", "language": "en"}
    compiled = compile_store(data, (), auto)
    assert "turn_on_device" in compiled.commands
    assert compiled.devices["switch.kettle"].house == ("Kettle", "Teapot")


@pytest.fixture(name="store")
def fixture_store(tmp_path):
    (tmp_path / "commands.json").write_text(json.dumps(new_store("en")))
    store = Store(tmp_path)
    store.auto = auto_names.derive(home(), {})
    return store


def saved_commands(store: Store) -> dict:
    return json.loads(store.commands_path.read_text())["commands"]


def test_an_auto_command_changed_is_saved_the_rest_are_not(store):
    store.put_off("kitchen", ["turn_off_device"], True)
    commands = saved_commands(store)
    assert commands["turn_off_device"] == {"from": "lights/turn_off_device", "off": ["kitchen"]}
    assert "turn_on_device" not in commands
    assert store.load().commands["turn_off_device"].off == ("kitchen",)


def test_an_auto_command_deleted_is_turned_off(store):
    store.delete_command("turn_on_here")
    assert saved_commands(store)["turn_on_here"] == {"from": "lights/turn_on_here", "disabled": True}
    assert store.load().commands["turn_on_here"].disabled
    store.delete_command("turn_on_here")  # the home's own now: gone, and auto adds it again
    assert "turn_on_here" not in saved_commands(store)
    assert "turn_on_here" in store.load().auto_commands


def test_names_are_not_edited_with_auto_names_on(store):
    with pytest.raises(ConfigError, match="Home Assistant"):
        store.put_name("entities", "light.office_ceiling", {"name": "Lamp"})
    store.auto = None
    store.put_name("entities", "light.office_ceiling", {"name": "Lamp"})


# ------------------------------------------------------------ name quality


def devices(named: dict[str, tuple[tuple[str, ...], tuple[str, ...]]]) -> dict[str, Device]:
    return {entity_id: Device(here=here, house=house) for entity_id, (here, house) in named.items()}


AREA_NAMES = ["Hallway", "Kitchen", "Office", "Living Room", "Zigbee Den"]


def reasons(found: dict, entity_id: str) -> set[str]:
    return {f["why"] for f in found.get(entity_id, [])}


def test_codes():
    assert codes("Office Home Assistant Voice 0afaa1 Timer") == ["0afaa1"]
    assert codes("Voice Test 8MB") == ["8MB"]
    assert codes("2nd Floor Zone 2") == []


def test_poor_names():
    known = lambda word: word not in ("zigbee", "govee")  # noqa: E731
    found = warnings(
        devices({
            "switch.vpe": (("Home Assistant Voice 0afaa1 Timer ringing",), ()),
            "light.strip": (("Govee Strip",), ("Kitchen Govee Strip",)),
            "light.den": (("Lamp",), ("Zigbee Den Lamp",)),
            # Long, or close to another's: not flagged.
            "lock.front": (("Front Door Lock",), ("Hallway Front Door Lock",)),
            "binary_sensor.front": (("Front Door",), ("Hallway Front Door",)),
        }),
        AREA_NAMES, "en", known,
    )
    assert reasons(found, "switch.vpe") == {"code"}
    assert [f["text"] for f in found["light.strip"]] == [
        "“Govee Strip” has an unusual word: govee", "“Kitchen Govee Strip” has an unusual word: govee",
    ]
    # An area's words aren't checked: said already, naming the area.
    assert set(found) == {"switch.vpe", "light.strip"}
    # Without a dictionary: codes only.
    assert set(warnings(devices({"light.strip": (("Govee Strip",), ())}), AREA_NAMES, "en")) == set()
