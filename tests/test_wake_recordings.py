"""A speaker's takes of a wake phrase (voice_incubator/wake_recordings.py): kept
with their voice, and brought in from elsewhere on the command line."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiohttp
import numpy as np
import pytest

from voice_incubator.server import Options, VoiceIncubatorApp
from voice_incubator.speaker import Profiles
from voice_incubator.wake_recordings import WakeRecording, WakeTakes
from voice_incubator.web import start_web

ROOT = Path(__file__).resolve().parent.parent


def take(path: Path, seconds: float = 1.0) -> Path:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x01\x00" * int(16000 * seconds))
    return path


def test_takes_with_the_voice(tmp_path):
    speakers = {"Jenn": {"centroid": [1.0]}, "Mike": {"centroid": [0.0]}}
    takes = WakeTakes(tmp_path / "wake_recordings", speakers)
    first = takes.add("Jenn", "okay_nabu", "okay nabu", b"\x00\x00" * 16000, satellite="Kitchen")
    takes.add("Jenn", "okay_nabu", "okay nabu", b"\x00\x00" * 8000)
    last = takes.add("Mike", "okay_nabu", "Okay Nabu", b"\x00\x00" * 8000)
    assert takes.path(first).is_file() and first["seconds"] == 1.0 and first["satellite"] == "Kitchen"
    assert takes.phrases() == {
        "okay_nabu": {"phrase": "okay nabu", "speakers": {"Jenn": 2, "Mike": 1}, "latest": last["at"]}
    }
    assert [len(v) for v in takes.of("okay_nabu", ["Jenn"]).values()] == [2]
    assert takes.find("Jenn", "okay_nabu", first["id"]) == takes.path(first)
    assert takes.remove("Jenn", "okay_nabu", first["id"]) == 1 and not takes.path(first).exists()
    takes.forget(speakers["Mike"])
    assert not takes.of("okay_nabu", ["Mike"])


def test_review_speaker_mismatches(tmp_path):
    async def scenario():
        profiles = Profiles(tmp_path / "speakers.json", "aec")
        profiles.set("Sandy", np.array([[1., 0.]]), 30)
        profiles.set("Mike", np.array([[0., 1.]]), 30)
        app = VoiceIncubatorApp.__new__(VoiceIncubatorApp)
        app.options = Options(http_port=0)
        app.sessions = {}
        app.speakers = SimpleNamespace(profiles=profiles, embed_window=AsyncMock(side_effect=[
            np.array([0.1, -0.995]), np.array([0.6, 0.8]), np.array([1., 0.]),
        ]))
        app.wake_takes = WakeTakes(tmp_path / "wake_recordings", profiles.speakers)
        r = app.wake_recording = WakeRecording("mic", "Kitchen", "Sandy", "Okay Nabu", "okay_nabu", model="okay_nabu")
        clips = [bytes([n, 0]) * 16000 for n in range(1, 4)]
        for clip in clips:
            r.checking += 1
            await app._judge_take(r, clip, 0, 1)
        for _ in range(30):
            r.taken(False, 1, 4, why="Too long")
        assert r.kept == 1 and len(r.to_json()["takes"]) == 30
        runner = await start_web(app)
        try:
            async with aiohttp.ClientSession(f"http://127.0.0.1:{runner.addresses[0][1]}") as http:
                base = "/api/speakers/recording"
                stopped = await (await http.delete(base)).json()
                other, low = [t["review"] for t in stopped["recording"]["takes"] if "review" in t]
                preview = await (await http.get(f"{base}/{low}.wav")).read()
                assert preview.endswith(clips[0])
                confirm = base + "/confirm"
                assert (await http.post(confirm, json={"takes": [low, "stale"]})).status == 400
                original = list(app.wake_takes.directory.glob("*.wav"))
                with (
                    patch("voice_incubator.wake_recordings.MAX_TAKES", 2),
                    patch.object(profiles, "save", side_effect=OSError("disk full")),
                ):
                    with pytest.raises(OSError, match="disk full"):
                        app.confirm_wake_takes([low, other])
                assert r.kept == 1 and set(r.pending) == {low, other}
                assert app.wake_takes.of("okay_nabu")["Sandy"] == original
                assert list(app.wake_takes.directory.glob("*.wav")) == original
                saved = await (await http.post(confirm, json={"takes": [low]})).json()
                assert saved["recording"]["kept"] == 2
                assert (await http.post(confirm, json={"takes": [low]})).status == 400
                assert (await http.get(f"{base}/{low}.wav")).status == 404
                assert (await http.get(f"{base}/{other}.wav")).status == 200
                reloaded = Profiles(profiles.path, "aec")
                takes = WakeTakes(app.wake_takes.directory, reloaded.speakers)
                first, confirmed = takes.of("okay_nabu")["Sandy"]
                assert first.read_bytes().endswith(clips[2]) and confirmed.read_bytes() == preview
                info = takes.words("Sandy")["okay_nabu"]["takes"][1]
                assert info["score"] == 0.1 and info["heard"] is False and info["satellite"] == "Kitchen"
        finally:
            await runner.cleanup()

    asyncio.run(scenario())


def test_brought_in_on_the_command_line(tmp_path):
    profiles = tmp_path / "speakers.json"
    profiles.write_text(json.dumps({"model": "redimnet-b2", "channel": "aec", "speakers": {
        "Jenn": {"centroid": [1.0], "n_windows": 1, "speech_s": 1.0, "color": [0, 255, 64]},
    }}))
    files = [take(tmp_path / f"t{i}.wav") for i in range(3)]

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "voice_incubator.wake_recordings", "--profiles", str(profiles), *args],
                              cwd=ROOT, capture_output=True, text=True, check=False)

    added = run("add", "jenn", "Okay, Nabu!", *map(str, files), "--source", "office-multicap")
    assert added.returncode == 0, added.stderr
    assert "Jenn: 3 takes of 'Okay Nabu' added" in added.stdout
    saved = json.loads(profiles.read_text())["speakers"]["Jenn"]["wake"]["okay_nabu"]
    assert saved["phrase"] == "Okay Nabu" and {t["satellite"] for t in saved["takes"]} == {"office-multicap"}
    assert len(list((tmp_path / "wake_recordings").iterdir())) == 3
    assert "Okay Nabu" in run("list").stdout
    assert run("add", "Bob", "okay nabu", str(files[0])).returncode != 0
    assert "deleted 3" in run("forget", "Jenn", "okay nabu").stdout
    assert not any((tmp_path / "wake_recordings").iterdir())
