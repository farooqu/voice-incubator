"""Auto names: what voice hears, taken from Home Assistant.

With auto names on (the Names page; ``settings.json`` ``auto_names``), voice
hears what Assist would act on, as Home Assistant names it:

* every entity exposed to Assist that a library command acts on, by its name
  and aliases -- named as adding it on the Names page would name it: "Office
  Lamp" in the Office is "Lamp" there and "Office Lamp" in the whole house,
  its aliases in its area (and from elsewhere with its area said); one in no
  area by its name and aliases in the whole house. A whole house name two
  devices have is heard for neither (``Auto.dropped``);
* every area and floor, by its name and aliases;
* the library's commands for them: each version (in this satellite's area,
  a device by name, an area or floor named) that at least one of them can
  carry out (its kind, and the command's ``supports``). Unlocking and
  opening covers (garage doors, gates) only with ``auto_unlock_open`` on.

Nothing of it is saved: it is worked out from Home Assistant's catalog again
whenever that changes. The names saved on the Names page are kept, not heard,
until auto names are turned off. A command of auto's that is changed (turned
off in an area, given its own examples, ...) is saved as one that follows the
library, as one added by hand is, and is then the home's own; one deleted is
saved turned off, or auto would add it again.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import capabilities, languages, music
from .hass import Catalog, Entity

SETTING = "auto_names"
"""settings.json: names, areas, floors and commands from Home Assistant."""
OPEN_SETTING = "auto_unlock_open"
"""settings.json: with auto names, the commands that unlock and open too."""

FAMILIES: dict[str, tuple[str, ...]] = {
    "lights/turn_on": ("light",),
    "lights/turn_off": ("light",),
    "lights/any_lights_on": ("light",),
    "lights/set_brightness": ("light",),
    "lights/light_color": ("light",),
    "lights/brighter": ("light",),
    "lights/dimmer": ("light",),
    "lights/light_temperature": ("light",),
    "home/open_covers": ("cover",),
    "home/close_covers": ("cover",),
    "home/cover_position": ("cover",),
    "home/are_covers_open": ("cover",),
    "home/lock": ("lock",),
    "home/unlock": ("lock",),
    "home/lock_all": ("lock",),
    "home/is_locked": ("lock",),
    "home/all_locked": ("lock",),
    "climate/set_temperature": ("climate",),
    "climate/thermostat": ("climate",),
    "climate/heat_up": ("climate",),
    "climate/heat_down": ("climate",),
    "climate/thermostat_mode": ("climate",),
    "climate/set_thermostat_mode": ("climate",),
    "climate/thermostat_fan": ("climate",),
    "climate/set_thermostat_fan": ("climate",),
    **{
        f"music/{family}": ("media_player",)
        for family in (
            "play_music", "add_to_queue", "play_similar", "pause_music", "resume_music", "stop_music", "next_track",
            "previous_track", "volume_up", "volume_down", "set_volume", "mute_music", "unmute_music", "shuffle_on",
            "shuffle_off", "repeat_one", "repeat_all", "repeat_off", "move_music", "whats_playing",
        )
    },
    "scenes/scene": ("scene",),
    "scenes/script": ("script",),
    "sensors/sensor_value": ("sensor",),
    "sensors/binary_sensor_state": ("binary_sensor",),
}
"""The library's families auto names add (``file/family``), each with the
kinds of entity its versions without a device slot act on (a version with
one: the kinds the slot takes)."""

UNLOCK_OPEN = ("home/unlock", "home/open_covers")
"""Families added only with ``auto_unlock_open``: anyone a satellite hears
could let someone in."""

DOMAINS = frozenset(
    {"light", "switch", "fan", "input_boolean", "climate", "cover", "lock", "media_player", "scene", "script", "sensor",
     "binary_sensor"}
)
"""The kinds of entity auto names hear: those the families act on."""


@dataclass(frozen=True)
class Auto:
    """What auto names hear: names in the store's form (store.NAME_KINDS),
    in the app's language, and the library's commands to add."""

    names: dict[str, dict[str, Any]] = field(default_factory=lambda: {"entities": {}, "areas": {}, "floors": {}})
    commands: dict[str, str] = field(default_factory=dict)
    """Library command id -> its reference (``file/id``), in the library's order."""
    dropped: dict[str, list[str]] = field(default_factory=dict)
    """Whole house names two or more devices have, by device: heard for none."""
    known: bool = False
    """Whether Home Assistant said what is exposed to Assist."""


def enabled(settings: dict[str, Any]) -> bool:
    return bool(settings.get(SETTING))


def without_area(name: str, area: str | None) -> str:
    """A name without its area in front: "Office Lamp" in the Office is
    "Lamp" (the Names page's suggestion does the same)."""
    said = str(name or "").strip()
    if area and said.lower().startswith(f"{area.lower()} "):
        return said[len(area) + 1 :].strip()
    return said


def _key(name: str) -> str:
    return " ".join(str(name).lower().split())


def _unique(names: list[str], *besides: str) -> list[str]:
    """``names`` once each, without blanks or one of ``besides``."""
    seen = {_key(b) for b in besides}
    out = []
    for name in names:
        if name and _key(name) not in seen:
            seen.add(_key(name))
            out.append(name)
    return out


def derive(catalog: Catalog | None, settings: dict[str, Any]) -> Auto:
    """What auto names hear, from Home Assistant's ``catalog`` (nothing until
    it says what is exposed)."""
    if catalog is None or catalog.exposed is None:
        return Auto()
    areas = {
        area_id: {"name": area.name, "aliases": _unique(area.aliases, area.name)}
        for area_id, area in sorted(catalog.areas.items())
    }
    floors = {
        floor_id: {"name": floor.name, "aliases": _unique(floor.aliases, floor.name)}
        for floor_id, floor in sorted(catalog.floors.items())
    }
    entities: dict[str, dict[str, Any]] = {}
    exposed = [catalog.entities[i] for i in sorted(catalog.exposed) if i in catalog.entities]
    for entity in exposed:
        if entity.domain not in DOMAINS:
            continue
        area = catalog.areas.get(entity.area_id or "")
        if area is not None:
            bare = without_area(entity.name, area.name) or entity.name
            here = _unique([bare, *(without_area(a, area.name) for a in entity.aliases)])
            entities[entity.entity_id] = {"name": here[0], "aliases": here[1:], "house": [f"{area.name} {bare}"]}
        else:
            entities[entity.entity_id] = {"house": _unique([entity.name, *entity.aliases])}
    # A whole house name two devices have: heard for neither.
    owners: dict[str, list[str]] = {}
    for entity_id, entry in entities.items():
        for name in entry["house"]:
            owners.setdefault(_key(name), []).append(entity_id)
    dropped: dict[str, list[str]] = {}
    for entity_id, entry in entities.items():
        shared = [n for n in entry["house"] if len(owners[_key(n)]) > 1]
        if shared:
            dropped[entity_id] = shared
            entry["house"] = [n for n in entry["house"] if n not in shared]
    for entity_id in [e for e, entry in entities.items() if not entry.get("name") and not entry["house"]]:
        del entities[entity_id]  # no name left, and in no area: nothing reaches it
    devices = [catalog.entities[i] for i in entities]
    return Auto(
        names={"entities": entities, "areas": areas, "floors": floors},
        commands=_commands(devices, catalog, bool(settings.get(OPEN_SETTING))),
        dropped=dropped,
        known=True,
    )


def _commands(devices: list[Entity], catalog: Catalog, unlock_open: bool) -> dict[str, str]:
    from .library import _library  # pylint: disable=import-outside-toplevel

    out: dict[str, str] = {}
    for entry in _library(languages.current().code):
        family = f"{entry['file']}/{entry['family']}"
        if family not in FAMILIES or entry.get("error") or (family in UNLOCK_OPEN and not unlock_open):
            continue
        spec = entry["spec"]
        slot = (spec.get("names") or {}).get("entity")
        if isinstance(slot, dict) and slot.get("domains"):
            kinds = set(slot["domains"])
            candidates = [d for d in devices if d.domain in kinds]
        else:
            kinds = set(FAMILIES[family])
            # Where the satellite is, or an area or floor named: in an area.
            placed = entry["variant"] in ("here", "place")
            candidates = [d for d in devices if d.domain in kinds and (d.area_id in catalog.areas or not placed)]
        if any(_can(family, spec, d) for d in candidates):
            out[str(entry["id"])] = f"{entry['file']}/{entry['id']}"
    return out


def _can(family: str, spec: dict[str, Any], entity: Entity) -> bool:
    """Whether the command could act on ``entity``: what it needs it to do
    (its ``supports``), and Music Assistant for finding music. Unknown (no
    state): Home Assistant decides, so yes."""
    if family == "home/is_locked" and entity.domain == "binary_sensor":
        return (entity.attributes or {}).get("device_class") == "lock"
    operation = spec.get("music")
    if operation and operation not in music.CONTROLS and entity.platform != "music_assistant":
        return False
    if operation == "volume_set" and capabilities.can(entity, "volume_set") is False:
        return False
    needs = spec.get("supports") or ()
    needs = [needs] if isinstance(needs, str) else list(needs)  # a mapping's keys: the capabilities
    return all(capabilities.can(entity, str(need)) is not False for need in needs)


def to_add(saved: dict[str, Any], auto: Auto | None, here: str, default: str) -> dict[str, dict[str, Any]]:
    """Auto's commands that the home doesn't have: none of its commands has
    the id, or follows the same library command. Each as saved when it
    follows the library (``{from: ...}``), in the app's language."""
    if auto is None or not auto.commands:
        return {}
    from .library import REFERENCE, entry, follows  # pylint: disable=import-outside-toplevel
    from .store import command_language  # pylint: disable=import-outside-toplevel

    followed = set()
    for spec in saved.values():
        if follows(spec) and command_language(spec, default) == here:
            found = entry(str(spec[REFERENCE]))
            if found is not None:
                followed.add(f"{found['file']}/{found['id']}")
    language = {"language": here} if here != default else {}
    return {
        command_id: {REFERENCE: ref, **language}
        for command_id, ref in auto.commands.items()
        if command_id not in saved and ref not in followed
    }
