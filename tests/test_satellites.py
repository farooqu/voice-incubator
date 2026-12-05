"""Between satellites: an announcement, and the intercom -- two fake
satellites, the app between them."""

from __future__ import annotations

import asyncio
import json

import aiohttp
import numpy as np

from voice_incubator import tones
from voice_incubator.discover import Device
from voice_incubator.server import Options, VoiceIncubatorApp
from voice_incubator.tts import pcm_at

from . import fake_hass
from .fake_satellite import FakeSatellite, read_call, serve
from .test_app import CALLS, _library_commands, free_port, pytestmark, wait_for  # noqa: F401 - skipped without the models

KITCHEN, BEDROOM = "aabbccddeeff", "112233445566"

COMMANDS = """\
names:
  areas:
    kitchen: {name: Kitchen}
    bedroom: {name: Bedroom}
commands:
  announce:
    description: announce something on the other satellites
    require: [[announce]]
    names:
      area: {count: 1}
    combinations: [[message], [area, message]]
    wildcard: {slot: message, after: [announce], to_end: true}
    announce: "{{ slots.message }}"
  intercom:
    description: talk with another room
    require: [[connect]]
    optional: [[to], [the]]
    names:
      area: {count: 1}
    intercom: connect
  repeat:
    description: say that again
    examples: [say that again]
    repeat: last
"""


def _mac(key: str) -> str:
    return ":".join(key[i : i + 2] for i in range(0, 12, 2))


def test_announcements_and_the_intercom(tmp_path):
    asyncio.run(_scenario(tmp_path))


async def _scenario(tmp_path) -> None:
    hass, hass_server = await fake_hass.serve()
    hass_port = hass_server.sockets[0].getsockname()[1]
    hum = bytes(range(256)) * 8
    # The kitchen's firmware plays at 48 kHz (protocol 3); the bedroom's, 16.
    kitchen = FakeSatellite(name="kitchen", mac=_mac(KITCHEN), speed=8.0, room_audio=hum, hello_extra={
        "intercom": True, "protocol": 3, "output_sample_rates": [16000, 48000],
    })
    bedroom = FakeSatellite(name="bedroom", mac=_mac(BEDROOM), speed=8.0, hello_extra={"intercom": True})
    servers = [await serve(kitchen), await serve(bedroom)]
    hass.device_areas[f"device-{KITCHEN}"] = "kitchen"
    hass.device_areas[f"device-{BEDROOM}"] = "bedroom"
    (tmp_path / "commands.yaml").write_text(COMMANDS)
    app = VoiceIncubatorApp(Options(
        host="127.0.0.1", port=servers[0].sockets[0].getsockname()[1], hass_url=f"http://127.0.0.1:{hass_port}",
        hass_token=fake_hass.TOKEN, data_dir=tmp_path, http_port=free_port(), speaker_profiles=tmp_path / "speakers.json",
        threads=4,
    ))
    await app.start()
    runner = asyncio.ensure_future(app.run_forever())
    try:
        app._start_session(Device(BEDROOM, "127.0.0.1", servers[1].sockets[0].getsockname()[1], "test"))
        await asyncio.wait_for(asyncio.gather(kitchen.ready.wait(), bedroom.ready.wait()), 30)
        await wait_for(lambda: app.satellite(BEDROOM).area_id == "bedroom" and app.satellite(KITCHEN).area_id == "kitchen")
        # Told before anything else; the bedroom, never.
        assert kitchen.configs == [{"output_sample_rate": 48000, "models_before": 0}] and not bedroom.configs
        assert (app.sessions[KITCHEN].output_rate, app.sessions[BEDROOM].output_rate) == (48000, 16000)

        # "Announce dinner is ready": the chime and it, on the other one only.
        record = await app.try_text("announce dinner is ready", KITCHEN, run_actions=True)
        action = next(s for s in record.stages if s["stage"] == "action")
        assert action["outcome"] == "done" and action["sequence"] == [{"announce": "dinner is ready", "satellites": [BEDROOM]}]
        await wait_for(lambda: {"type": "announcement", "data": {"active": False}} in bedroom.events)
        assert {"type": "announcement", "data": {"active": True}} in bedroom.events
        assert bytes(bedroom.heard).startswith(tones.CHIME) and len(bedroom.heard) > len(tones.CHIME) + 16000
        assert not kitchen.heard
        said = app.calls.recent[-1]
        assert (said.kind, said.outcome, said.summary) == ("announcement", "announced", "dinner is ready")
        # "Say that again": there, what it said last; here, nothing yet.
        assert app.last_said(BEDROOM) == "dinner is ready" and app.last_said(KITCHEN) is None
        record = await app.try_text("say that again", BEDROOM, run_actions=True)
        action = next(s for s in record.stages if s["stage"] == "action")
        assert (action["outcome"], action["speech"]) == ("done", "dinner is ready")
        record = await app.try_text("say that again", KITCHEN, run_actions=True)
        action = next(s for s in record.stages if s["stage"] == "action")
        assert (action["outcome"], action["speech"]) == ("nothing_said", "I haven't said anything yet.")
        # Nowhere else to say it.
        record = await app.try_text("announce dinner is ready in the kitchen", KITCHEN, run_actions=True)
        action = next(s for s in record.stages if s["stage"] == "action")
        assert (action["outcome"], action["speech"]) == ("no_satellites", "There's no other satellite in the Kitchen.")

        # Do not disturb in the bedroom: nothing from the kitchen gets there,
        # said; from the bedroom, its announcement still goes out.
        hass.do_not_disturb.update(kitchen=False, bedroom=True)
        record = await app.try_text("announce dinner is ready", KITCHEN, run_actions=True)
        action = next(s for s in record.stages if s["stage"] == "action")
        assert (action["outcome"], action["speech"]) == ("do_not_disturb", "Do not disturb is on in the Bedroom.")
        record = await app.try_text("connect to the bedroom", KITCHEN, run_actions=True)
        assert next(s for s in record.stages if s["stage"] == "action")["outcome"] == "do_not_disturb"
        record = await app.try_text("announce breakfast is ready", BEDROOM)
        action = next(s for s in record.stages if s["stage"] == "action")
        assert action["outcome"] == "done" and action["sequence"] == [{"announce": "breakfast is ready", "satellites": [KITCHEN]}]
        hass.do_not_disturb["bedroom"] = False

        # Old firmware: no intercom.
        app.sessions[BEDROOM].hello["intercom"] = False
        record = await app.try_text("connect to the bedroom", KITCHEN, run_actions=True)
        assert next(s for s in record.stages if s["stage"] == "action")["outcome"] == "needs_firmware"
        app.sessions[BEDROOM].hello["intercom"] = True
        record = await app.try_text("connect to the kitchen", KITCHEN, run_actions=True)
        assert next(s for s in record.stages if s["stage"] == "action")["outcome"] == "here"

        # "Connect to the bedroom": the tone on both, then each streams to the other.
        bedroom.heard.clear()
        record = await app.try_text("connect to the bedroom", KITCHEN, run_actions=True)
        action = next(s for s in record.stages if s["stage"] == "action")
        assert (action["outcome"], action["speech"]) == ("done", "Connecting to the Bedroom.")
        await wait_for(lambda: kitchen.intercom[-1:] == [True] and bedroom.intercom[-1:] == [True])
        await wait_for(lambda: len(bedroom.heard) > len(tones.CONNECTED) + 8 * len(hum))
        assert bytes(bedroom.heard).startswith(tones.CONNECTED)
        relayed = np.frombuffer(bytes(bedroom.heard)[len(tones.CONNECTED):], dtype="<i2")
        assert np.abs(relayed).max() > 1000  # the kitchen, heard in the bedroom (filtered: Duplex)
        # And the other way, at the kitchen's 48 kHz: the tone resampled, the
        # bedroom's microphone streamed through one resampler.
        connected = pcm_at(tones.CONNECTED, 16000, 48000)
        await wait_for(lambda: len(kitchen.heard) > len(connected) + 3 * 4096)
        assert bytes(kitchen.heard).startswith(connected)
        assert app.intercom_problem(KITCHEN, BEDROOM) == "busy"
        # Busy meanwhile: an announcement waits for it.
        assert app.sessions[KITCHEN].intercom is app.sessions[BEDROOM].intercom

        # The button on either ends it on both: back to themselves, a tone.
        await bedroom.device_event("intercom_end")
        await wait_for(lambda: kitchen.monitoring[-1:] == [False] and bedroom.monitoring[-1:] == [False])
        assert app.sessions[KITCHEN].intercom is None and app.sessions[BEDROOM].intercom is None
        ended = next(r for r in reversed(app.calls.recent) if r.kind == "intercom")
        assert ended.outcome == "intercom ended" and "the button on" in ended.summary
        await wait_for(lambda: bytes(kitchen.heard).endswith(pcm_at(tones.ENDED, 16000, 48000)))

        # One "okay nabu" heard by both: the one that heard it better answers,
        # the other ends its call ("answered_elsewhere"). The bedroom's is
        # farther: quieter, in more noise, on its echo-cancelled capture --
        # still the wake word, which is verified on that capture too.
        said = read_call(CALLS / "call-15788.wav")
        near = np.frombuffer(said, dtype="<i2").astype(np.float64)
        far = near * 0.3 + np.random.default_rng(2).normal(0, 200, near.size)
        far = np.clip(far, -32768, 32767).astype("<i2").tobytes()
        ended = await asyncio.gather(kitchen.call(said, aec_pcm=said), bedroom.call(said, aec_pcm=far))
        assert ended[0] != "answered_elsewhere" and ended[1] == "answered_elsewhere", ended
        elsewhere = next(r for r in reversed(app.calls.recent) if r.outcome == "answered elsewhere")
        assert elsewhere.summary == "answered by kitchen"
        heard = next(s for s in elsewhere.stages if s["stage"] == "answered_elsewhere")["heard"]
        clarity = {h["satellite"]: h["clarity"] for h in heard}
        assert clarity[KITCHEN] > clarity[BEDROOM]
        # Only the one that answered heard someone: the intercom's choice.
        assert app.sessions[KITCHEN].heard_at is not None and app.sessions[BEDROOM].heard_at is None
        assert app.others(BEDROOM, ["kitchen"])[0]["heard"] is not None
    finally:
        runner.cancel()
        await app.stop()
        for server in servers:
            server.close()
        hass_server.close()


def test_an_areas_satellites_share_its_timers(tmp_path):
    asyncio.run(_shared_timers(tmp_path))


async def _shared_timers(tmp_path) -> None:
    """Two satellites in the Kitchen share its timer list: each shows its
    timers alike, each rings when one finishes, and "stop" on either stops
    both."""
    hass, hass_server = await fake_hass.serve()
    hass_port = hass_server.sockets[0].getsockname()[1]
    counter = FakeSatellite(name="counter", mac=_mac(KITCHEN), speed=8.0)
    table = FakeSatellite(name="table", mac=_mac(BEDROOM), speed=8.0)
    servers = [await serve(counter), await serve(table)]
    for key in (KITCHEN, BEDROOM):
        hass.device_areas[f"device-{key}"] = "kitchen"
    (tmp_path / "commands.yaml").write_text(COMMANDS)
    app = VoiceIncubatorApp(Options(
        host="127.0.0.1", port=servers[0].sockets[0].getsockname()[1], hass_url=f"http://127.0.0.1:{hass_port}",
        hass_token=fake_hass.TOKEN, data_dir=tmp_path, http_port=free_port(), speaker_profiles=tmp_path / "speakers.json",
        threads=4,
    ))
    await app.start()
    runner = asyncio.ensure_future(app.run_forever())
    timer_list = "timer_list.kitchen_timers"

    def shown(satellite) -> list[dict]:
        return [e["data"] for e in satellite.events if e["type"] == "timer_progress"]

    try:
        app._start_session(Device(BEDROOM, "127.0.0.1", servers[1].sockets[0].getsockname()[1], "test"))
        await asyncio.wait_for(asyncio.gather(counter.ready.wait(), table.ready.wait()), 30)
        await wait_for(lambda: app.satellite(KITCHEN).timer_list == app.satellite(BEDROOM).timer_list == timer_list)
        assert app.integration.sharing(timer_list) == sorted([KITCHEN, BEDROOM])

        # Set from one: both show it, in the same color; a second, in the next.
        for seconds in (300, 600):
            await hass._call_service({"domain": "timer_list", "service": "create_timer",
                                      "target": {"entity_id": timer_list}, "service_data": {"duration": seconds}})
        await wait_for(lambda: all(shown(s) and shown(s)[-1].get("count") == 2 for s in (counter, table)))
        for satellite in (counter, table):
            assert (shown(satellite)[-1]["color0"], shown(satellite)[-1]["color1"]) == (-1, 0xFFFF00)

        # Finished: both ring; "stop" on one stops both.
        soonest = min(hass.timers[timer_list], key=lambda t: hass.timers[timer_list][t]["created_duration"])
        await hass.finish_timer(timer_list, soonest)
        sessions = [app.sessions[KITCHEN], app.sessions[BEDROOM]]
        await wait_for(lambda: all(s.ringing is not None and not s.ringing.done() and "stop" in sat.models
                                   for s, sat in zip(sessions, (counter, table))))
        assert await table.detect("Stop") == "timer_stopped"
        await wait_for(lambda: all(s.ringing.done() for s in sessions))
        stopped = [next(st for st in r.stages if st["stage"] == "timer_stopped")["by"] for r in app.calls.recent if r.kind == "timer"]
        assert sorted(stopped[-2:]) == ["elsewhere", "stop"]
        await wait_for(lambda: any(e["type"] == "timer_stopped" for e in counter.events))
    finally:
        runner.cancel()
        await app.stop()
        for server in servers:
            server.close()
        hass_server.close()


def test_an_areas_satellites_share_its_alarms(tmp_path):
    asyncio.run(_shared_alarms(tmp_path))


async def _shared_alarms(tmp_path) -> None:
    """An alarm set on one satellite in the Kitchen is the Kitchen's: the
    other lists it, both ring when it starts, and "stop" on either stops
    both. One marked with a satellite (set before alarms were the area's)
    is that satellite's area's."""
    from datetime import datetime, timedelta  # pylint: disable=import-outside-toplevel
    from zoneinfo import ZoneInfo  # pylint: disable=import-outside-toplevel

    hass, hass_server = await fake_hass.serve()
    rest, rest_port = await fake_hass.serve_rest(hass)
    hass_port = hass_server.sockets[0].getsockname()[1]
    counter = FakeSatellite(name="counter", mac=_mac(KITCHEN), speed=8.0)
    table = FakeSatellite(name="table", mac=_mac(BEDROOM), speed=8.0)
    servers = [await serve(counter), await serve(table)]
    for key in (KITCHEN, BEDROOM):
        hass.device_areas[f"device-{key}"] = "kitchen"
    (tmp_path / "commands.yaml").write_text(_library_commands(("timers", "set_alarm"), ("timers", "alarm_status")))
    app = VoiceIncubatorApp(Options(
        host="127.0.0.1", port=servers[0].sockets[0].getsockname()[1], hass_url=f"http://127.0.0.1:{rest_port}",
        hass_websocket_url=f"ws://127.0.0.1:{hass_port}/api/websocket", hass_token=fake_hass.TOKEN, data_dir=tmp_path,
        http_port=free_port(), speaker_profiles=tmp_path / "speakers.json", threads=4,
    ))
    await app.start()
    runner = asyncio.ensure_future(app.run_forever())
    calendar = "calendar.voice_incubator"

    async def said(text: str, key: str) -> str:
        record = await app.try_text(text, key, run_actions=True)
        return next(s for s in record.stages if s["stage"] == "speech")["text"]

    try:
        app._start_session(Device(BEDROOM, "127.0.0.1", servers[1].sockets[0].getsockname()[1], "test"))
        await asyncio.wait_for(asyncio.gather(counter.ready.wait(), table.ready.wait()), 30)
        await wait_for(lambda: app.alarms.ready and app.satellite(KITCHEN).area_id == app.satellite(BEDROOM).area_id == "kitchen")

        # Set on the counter: the Kitchen's, said on the table too.
        assert await said("set an alarm for 7 am tomorrow", KITCHEN) == "Set an alarm for 7 AM tomorrow."
        [event] = hass.calendar_events[calendar]
        assert "[voice_incubator:alarm:kitchen]" in event["description"]
        await wait_for(lambda: len(app.alarms.upcoming("alarm", "kitchen")) == 1)
        assert await said("what alarms do i have", BEDROOM) == "You have an alarm at 7 AM tomorrow."

        # One marked with the counter rings both; "stop" on one stops both.
        soon = datetime.now(ZoneInfo("Europe/Berlin")) + timedelta(seconds=1)
        await hass.add_calendar_event(
            calendar, summary="Alarm", start=soon.isoformat(), end=(soon + timedelta(minutes=5)).isoformat(),
            description=f"Set by voice on Counter. [voice_incubator:alarm:{KITCHEN}]",
        )
        sessions = [app.sessions[KITCHEN], app.sessions[BEDROOM]]
        await wait_for(lambda: all(s.ringing is not None and not s.ringing.done() and "stop" in sat.models
                                   for s, sat in zip(sessions, (counter, table))))
        assert await table.detect("Stop") == "timer_stopped"
        await wait_for(lambda: all(s.ringing.done() for s in sessions))
        stopped = [next(st for st in r.stages if st["stage"] == "timer_stopped")["by"] for r in app.calls.recent if r.kind == "timer"]
        assert sorted(stopped[-2:]) == ["elsewhere", "stop"]
    finally:
        runner.cancel()
        await app.stop()
        await rest.cleanup()
        for server in servers:
            server.close()
        hass_server.close()


def test_a_satellite_disabled_in_home_assistant_is_left_alone(tmp_path):
    asyncio.run(_disabled(tmp_path))


async def _disabled(tmp_path) -> None:
    """Its Voice Incubator device disabled in Home Assistant, a satellite is let
    go, for another app to take -- the other one stays; enabled again from
    its page, it is taken back."""
    hass, hass_server = await fake_hass.serve()
    hass_port = hass_server.sockets[0].getsockname()[1]
    kitchen = FakeSatellite(name="kitchen", mac=_mac(KITCHEN), speed=8.0)
    bedroom = FakeSatellite(name="bedroom", mac=_mac(BEDROOM), speed=8.0)
    servers = [await serve(kitchen), await serve(bedroom)]
    http_port = free_port()
    app = VoiceIncubatorApp(Options(
        host="127.0.0.1", port=servers[0].sockets[0].getsockname()[1], hass_url=f"http://127.0.0.1:{hass_port}",
        hass_token=fake_hass.TOKEN, data_dir=tmp_path, http_port=http_port, speaker_profiles=tmp_path / "speakers.json",
        threads=4,
    ))
    await app.start()
    runner = asyncio.ensure_future(app.run_forever())
    try:
        found = Device(BEDROOM, "127.0.0.1", servers[1].sockets[0].getsockname()[1], "test")
        app._found[BEDROOM] = found  # as discovery finds it
        app._start_session(found)
        await asyncio.wait_for(asyncio.gather(kitchen.ready.wait(), bedroom.ready.wait()), 30)
        await wait_for(lambda: BEDROOM in hass.satellites)

        hass.set_disabled(f"device-{BEDROOM}", True)
        await hass.registry_changed("device_registry_updated", {"action": "update", "device_id": f"device-{BEDROOM}"})
        await wait_for(lambda: BEDROOM not in app.sessions and bedroom._writer is None)
        assert app.sessions[KITCHEN].writer is not None
        async with aiohttp.ClientSession(f"http://127.0.0.1:{http_port}") as http:
            listed = {s["key"]: s for s in (await (await http.get("/api/satellites")).json())["satellites"]}
            assert listed[BEDROOM]["disabled"] and not listed[BEDROOM]["connected"]
            assert not listed[KITCHEN]["disabled"] and listed[KITCHEN]["connected"]

            assert (await http.put(f"/api/satellites/{BEDROOM}", json={"enabled": True})).status == 200
        assert f"device-{BEDROOM}" not in hass.disabled_devices
        await wait_for(lambda: BEDROOM in app.sessions and app.sessions[BEDROOM].writer is not None)
        assert BEDROOM not in app.hass.catalog.disabled_satellites
    finally:
        runner.cancel()
        await app.stop()
        for server in servers:
            server.close()
        hass_server.close()


def test_only_a_satellite_it_serves_gets_a_device(tmp_path):
    asyncio.run(_served(tmp_path))


async def _served(tmp_path) -> None:
    """Pinned to one satellite (--host), the app registers that one -- which
    makes its device -- and only looks up another it remembers: that one's
    device, removed in Home Assistant, stays removed. The one it serves is
    registered again; once it's gone, it too stays removed."""
    hass, hass_server = await fake_hass.serve()
    hass_port = hass_server.sockets[0].getsockname()[1]
    kitchen = FakeSatellite(name="kitchen", mac=_mac(KITCHEN), speed=8.0)
    server = await serve(kitchen)
    (tmp_path / "satellites.json").write_text(json.dumps({
        KITCHEN: {"name": "kitchen"}, BEDROOM: {"name": "bedroom", "device_id": "bedroom"},
    }))
    hass.satellites[BEDROOM] = {"id": BEDROOM, "device_id": f"device-{BEDROOM}", "name": "bedroom"}
    hass.device_areas[f"device-{BEDROOM}"] = "bedroom"
    app = VoiceIncubatorApp(Options(
        host="127.0.0.1", port=server.sockets[0].getsockname()[1], hass_url=f"http://127.0.0.1:{hass_port}",
        hass_token=fake_hass.TOKEN, data_dir=tmp_path, http_port=free_port(), speaker_profiles=tmp_path / "speakers.json",
        threads=4,
    ))
    await app.start()
    runner = asyncio.ensure_future(app.run_forever())
    try:
        await asyncio.wait_for(kitchen.ready.wait(), 30)
        await wait_for(lambda: KITCHEN in app.integration.links and BEDROOM in app.integration.links)
        assert all(synced == [KITCHEN] for synced in hass.synced)
        assert app.integration.links[BEDROOM].device_id == f"device-{BEDROOM}"
        assert app.integration.links[BEDROOM].timer_list == "timer_list.bedroom_timers"

        await hass.remove_satellite(BEDROOM)
        await wait_for(lambda: BEDROOM not in app.integration.links)
        assert BEDROOM not in hass.satellites

        await hass.remove_satellite(KITCHEN)
        await wait_for(lambda: KITCHEN in hass.satellites)

        runner.cancel()
        await wait_for(lambda: KITCHEN not in app.integration._wanted)
        await hass.remove_satellite(KITCHEN)
        await wait_for(lambda: KITCHEN not in app.integration.links)
        assert KITCHEN not in hass.satellites
    finally:
        runner.cancel()
        await app.stop()
        server.close()
        hass_server.close()


def test_a_satellite_out_of_mdns_keeps_its_session(tmp_path, monkeypatch):
    asyncio.run(_out_of_mdns(tmp_path, monkeypatch))


async def _out_of_mdns(tmp_path, monkeypatch) -> None:
    """Its mDNS record expiring (missed refreshes on weak Wi-Fi) is not the
    satellite going away: the session stays, and stays when the record comes
    back at the same address. Disconnected meanwhile, it reconnects to that
    address by itself (issue #18)."""
    from voice_incubator import server as server_module

    class Discovery:
        def __init__(self) -> None:
            self.events: asyncio.Queue = asyncio.Queue()

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

    monkeypatch.setattr(server_module, "Discovery", Discovery)
    _hass, hass_server = await fake_hass.serve()
    hass_port = hass_server.sockets[0].getsockname()[1]
    kitchen = FakeSatellite(name="kitchen", mac=_mac(KITCHEN), speed=8.0)
    server = await serve(kitchen)
    found = Device(KITCHEN, "127.0.0.1", server.sockets[0].getsockname()[1], "test")
    app = VoiceIncubatorApp(Options(
        hass_url=f"http://127.0.0.1:{hass_port}", hass_token=fake_hass.TOKEN, data_dir=tmp_path,
        http_port=free_port(), speaker_profiles=tmp_path / "speakers.json", threads=4, reconnect_seconds=0.1,
    ))
    await app.start()
    runner = asyncio.ensure_future(app.run_forever())
    try:
        await wait_for(lambda: app._discovery is not None)
        app._discovery.events.put_nowait(("added", found))
        await asyncio.wait_for(kitchen.ready.wait(), 30)
        session, writer = app.sessions[KITCHEN], kitchen._writer

        app._discovery.events.put_nowait(("removed", found))
        await asyncio.sleep(0.5)
        assert app.sessions[KITCHEN] is session and kitchen._writer is writer
        app._discovery.events.put_nowait(("added", found))
        await asyncio.sleep(0.5)
        assert app.sessions[KITCHEN] is session and kitchen._writer is writer

        # Out of mDNS and disconnected: back on its own, at the last address.
        app._discovery.events.put_nowait(("removed", found))
        kitchen.ready.clear()
        writer.close()
        await wait_for(lambda: kitchen._writer is not None and kitchen._writer is not writer)
        await asyncio.wait_for(kitchen.ready.wait(), 30)
    finally:
        runner.cancel()
        await app.stop()
        server.close()
        hass_server.close()


def test_a_satellite_is_dialled_at_its_last_address_after_a_restart(tmp_path, monkeypatch):
    asyncio.run(_restarted(tmp_path, monkeypatch))


async def _restarted(tmp_path, monkeypatch) -> None:
    """After the app restarts, a satellite answering no mDNS queries is dialled
    at the address it had (issue #21) -- unless it's disabled in Home
    Assistant (until it's enabled), or another satellite answers there now:
    that address is forgotten."""
    from voice_incubator import server as server_module

    class Discovery:  # nothing answers mDNS
        def __init__(self) -> None:
            self.events: asyncio.Queue = asyncio.Queue()

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

    monkeypatch.setattr(server_module, "Discovery", Discovery)
    hass, hass_server = await fake_hass.serve()
    hass_port = hass_server.sockets[0].getsockname()[1]
    kitchen = FakeSatellite(name="kitchen", mac=_mac(KITCHEN), speed=8.0)
    bedroom = FakeSatellite(name="bedroom", mac=_mac(BEDROOM), speed=8.0)
    servers = [await serve(kitchen), await serve(bedroom)]
    ports = [server.sockets[0].getsockname()[1] for server in servers]
    stored = tmp_path / "satellites.json"
    running: list = []

    async def start() -> VoiceIncubatorApp:
        app = VoiceIncubatorApp(Options(
            hass_url=f"http://127.0.0.1:{hass_port}", hass_token=fake_hass.TOKEN, data_dir=tmp_path,
            http_port=free_port(), speaker_profiles=tmp_path / "speakers.json", threads=4, reconnect_seconds=0.1,
        ))
        await app.start()
        running[:] = [app, asyncio.ensure_future(app.run_forever())]
        await wait_for(lambda: app._discovery is not None)
        return app

    async def stop() -> None:
        app, runner = running
        runner.cancel()
        await app.stop()
        running.clear()

    try:
        # Found by mDNS: its address is kept.
        app = await start()
        app._discovery.events.put_nowait(("added", Device(KITCHEN, "127.0.0.1", ports[0], "test")))
        await asyncio.wait_for(kitchen.ready.wait(), 30)
        await wait_for(lambda: json.loads(stored.read_text())[KITCHEN].get("port") == ports[0])
        assert json.loads(stored.read_text())[KITCHEN]["host"] == "127.0.0.1"
        await wait_for(lambda: KITCHEN in hass.satellites)  # its device, to disable below
        await stop()

        # Restarted, nothing answering mDNS: dialled there all the same.
        kitchen.ready.clear()
        app = await start()
        await asyncio.wait_for(kitchen.ready.wait(), 30)
        assert app.sessions[KITCHEN].remembered
        await stop()

        # Disabled in Home Assistant: left alone, until it's enabled.
        hass.set_disabled(f"device-{KITCHEN}", True)
        kitchen.ready.clear()
        app = await start()
        await asyncio.sleep(1.0)
        assert KITCHEN not in app._sessions and not kitchen.ready.is_set()
        hass.set_disabled(f"device-{KITCHEN}", False)
        await hass.registry_changed("device_registry_updated", {"action": "update", "device_id": f"device-{KITCHEN}"})
        await asyncio.wait_for(kitchen.ready.wait(), 30)
        await stop()

        # Another satellite at that address now (a DHCP lease moved): the
        # session ends and the address is forgotten.
        entries = json.loads(stored.read_text())
        entries[KITCHEN]["port"] = ports[1]
        stored.write_text(json.dumps(entries))
        app = await start()
        await wait_for(lambda: "port" not in json.loads(stored.read_text())[KITCHEN])
        await wait_for(lambda: KITCHEN not in app._sessions)
        assert KITCHEN not in app._found and BEDROOM not in app.sessions and KITCHEN not in app.sessions
        await stop()
    finally:
        if running:
            await stop()
        for server in servers:
            server.close()
        hass_server.close()


def test_a_satellite_by_address_is_followed_where_its_name_points(tmp_path, monkeypatch):
    asyncio.run(_by_address(tmp_path, monkeypatch))


async def _by_address(tmp_path, monkeypatch) -> None:
    """A satellite listed on the Settings page by name, nothing answering mDNS
    (#24): asked which it is, then served -- the VPE, taking one client,
    doesn't refuse the session for the question -- and, its lease moved and
    another satellite answering at its old address, followed to where its
    name points now."""
    from voice_incubator import server as server_module

    class Discovery:  # nothing answers mDNS
        def __init__(self) -> None:
            self.events: asyncio.Queue = asyncio.Queue()

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

    names = {"kitchen.test": "127.0.0.2"}

    async def resolve(address):
        return [names[address.host]] if address.host in names else []

    monkeypatch.setattr(server_module, "Discovery", Discovery)
    monkeypatch.setattr(server_module, "_resolve", resolve)
    _hass, hass_server = await fake_hass.serve()
    hass_port = hass_server.sockets[0].getsockname()[1]
    kitchen = FakeSatellite(name="kitchen", mac=_mac(KITCHEN), speed=8.0, one_client=True, notices_close=0.05)
    bedroom = FakeSatellite(name="bedroom", mac=_mac(BEDROOM), speed=8.0, one_client=True, notices_close=0.05)
    port, http_port = free_port(), free_port()
    servers = [await serve(kitchen, "127.0.0.2", port)]
    listed = [{"address": f"kitchen.test:{port}", "mac": KITCHEN}]
    (tmp_path / "settings.json").write_text(json.dumps({"satellite_addresses": [f"kitchen.test:{port}"]}))
    app = VoiceIncubatorApp(Options(
        hass_url=f"http://127.0.0.1:{hass_port}", hass_token=fake_hass.TOKEN, data_dir=tmp_path,
        http_port=http_port, speaker_profiles=tmp_path / "speakers.json", threads=4, reconnect_seconds=0.1,
    ))
    await app.start()
    runner = asyncio.ensure_future(app.run_forever())
    try:
        await asyncio.wait_for(kitchen.ready.wait(), 30)
        assert kitchen.refused == 0
        assert app.sessions[KITCHEN].host == "127.0.0.2"
        assert app.store.settings["satellite_addresses"] == listed

        # Its lease moved: the bedroom has its old address.
        servers[0].close()
        servers += [await serve(bedroom, "127.0.0.2", port), await serve(kitchen, "127.0.0.3", port)]
        names["kitchen.test"] = "127.0.0.3"
        kitchen.ready.clear()
        kitchen._writer.close()
        await asyncio.wait_for(kitchen.ready.wait(), 30)
        assert app.sessions[KITCHEN].host == "127.0.0.3"
        assert BEDROOM not in app._sessions and app.store.settings["satellite_addresses"] == listed

        # As the page saves it, one per line; nothing but a list or lines.
        async with aiohttp.ClientSession(f"http://127.0.0.1:{http_port}") as http:
            for wrong in (5, {"kitchen.test": 1}, "not an address"):
                assert (await http.put("/api/settings", json={"satellite_addresses": wrong})).status == 400
            saved = await http.put("/api/settings", json={"satellite_addresses": f"kitchen.test:{port}\n"})
            assert (await saved.json())["satellite_addresses"] == listed
    finally:
        runner.cancel()
        await app.stop()
        for server in servers:
            server.close()
        hass_server.close()
