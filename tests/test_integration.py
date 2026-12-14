"""Integration setup and how its linked devices appear in the app."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import aiohttp

from voice_incubator.hass import HassError
from voice_incubator.integration import NOT_INSTALLED, Integration, SatelliteLink
from voice_incubator.server import Options, Session, VoiceIncubatorApp
from voice_incubator.wake import WakeVerifier
from voice_incubator.web import start_web

from . import fake_hass


class Hass:
    """Home Assistant with ``installed`` integrations, ``configured`` ones
    already set up."""

    def __init__(self, installed: tuple[str, ...], configured: tuple[str, ...] = ()) -> None:
        self.installed, self.configured = installed, list(configured)
        self.integration_domain = "voice_incubator"
        self.flows: list[str] = []

    async def config_entries(self, domain: str) -> list[dict]:
        return [{"state": "loaded"}] if domain in self.configured else []

    async def start_config_flow(self, domain: str) -> dict:
        if domain not in self.installed:
            raise HassError("Invalid handler specified")
        self.flows.append(domain)
        self.configured.append(domain)
        return {"type": "create_entry"}


def _ensure(hass: Hass) -> Integration:
    integration = Integration.__new__(Integration)
    integration.hass, integration.status = hass, "connecting"
    asyncio.run(integration.ensure())
    return integration


def test_the_integration_as_it_is_now():
    hass = Hass(("voice_incubator",))
    assert _ensure(hass).status == "ready" and hass.flows == ["voice_incubator"]
    assert hass.integration_domain == "voice_incubator"
    # Set up already: nothing more.
    hass.flows.clear()
    assert _ensure(hass).status == "ready" and hass.flows == []


def test_the_integration_from_before_the_rename():
    # Set up then, and not updated: talked to as it is.
    hass = Hass(("voice_labs",), configured=("voice_labs",))
    assert _ensure(hass).status == "ready" and hass.flows == []
    assert hass.integration_domain == "voice_labs"
    # Installed, not set up: set up.
    hass = Hass(("voice_labs",))
    assert _ensure(hass).status == "ready" and hass.flows == ["voice_labs"]
    assert hass.integration_domain == "voice_labs"
    # Updated, the old one's entry still there: the new one is set up and used.
    hass = Hass(("voice_incubator", "voice_labs"), configured=("voice_labs",))
    assert _ensure(hass).status == "ready" and hass.flows == ["voice_incubator"]
    assert hass.integration_domain == "voice_incubator"


def test_no_integration():
    assert _ensure(Hass(())).status == NOT_INSTALLED


def test_an_entry_not_loaded_is_said_plainly():
    class NotLoaded(Hass):
        async def config_entries(self, domain: str) -> list[dict]:
            return [{"state": "not_loaded"}]

    status = _ensure(NotLoaded(("voice_incubator",))).status
    assert status == "The Voice Incubator integration is not loaded in Home Assistant."


def test_linked_satellites_use_home_assistant_for_name_and_area(tmp_path, monkeypatch):
    monkeypatch.setattr(WakeVerifier, "build", lambda *_: SimpleNamespace(wake_words={}, resolve=lambda _: None))

    async def scenario():
        hass, hass_server = await fake_hass.serve()
        hass_port = hass_server.sockets[0].getsockname()[1]
        app = VoiceIncubatorApp(Options(data_dir=tmp_path, http_port=0, speaker_id=False,
                                       hass_url=f"http://127.0.0.1:{hass_port}", hass_token=fake_hass.TOKEN))
        app.store.satellites.update(linked={"name": "factory-name"}, local={"name": "Local speaker"})
        hass.satellites["linked"] = {"id": "linked", "device_id": "ha-device", "name": "factory-name"}
        hass.device_areas["ha-device"] = "kitchen"
        hass.device_names_by_user["ha-device"] = "Speaker"
        app.integration.links["linked"] = SatelliteLink("linked", device_id="ha-device", name="Before rename")
        app.sessions["linked"] = Session("linked", "test", 0, writer=object(), satellite="linked")

        runner = await start_web(app)
        try:
            await app.hass.start()
            assert await app.hass.wait_connected(5)
            port = runner.addresses[0][1]
            async with aiohttp.ClientSession(f"http://127.0.0.1:{port}", raise_for_status=True) as http:
                async def names(path):
                    async with http.get(f"/api/{path}") as response:
                        return {s["key"]: (s["name"], s["area_name"]) for s in (await response.json())["satellites"]}

                assert await names("satellites") == {"linked": ("Speaker", "Kitchen"), "local": ("Local speaker", None)}
                assert await names("speakers") == {"linked": ("Speaker", "Kitchen")}
                invalid = {"name": "Desk", "area": "bedroom", "tts": "builtin", "icon": "invalid"}
                async with http.put("/api/satellites/linked", json=invalid, raise_for_status=False) as response:
                    assert response.status == 400
                assert hass.device_names_by_user["ha-device"] == "Speaker"
                assert hass.device_areas["ha-device"] == "kitchen"
                assert app.store.satellites["linked"] == {"name": "factory-name"}
                async with http.put("/api/satellites/linked", json={"name": " Bedside ", "area": "bedroom"}):
                    assert hass.device_names_by_user["ha-device"] == "Bedside"
                    assert hass.device_areas["ha-device"] == "bedroom"
                assert (await names("speakers"))["linked"] == ("Bedside", "Bedroom")
                async with http.put("/api/satellites/linked", json={"name": ""}):
                    assert hass.device_names_by_user["ha-device"] is None
                assert (await names("satellites"))["linked"] == ("factory-name", "Bedroom")
        finally:
            await runner.cleanup()
            await app.hass.stop()
            hass_server.close()
            await hass_server.wait_closed()

    asyncio.run(scenario())
