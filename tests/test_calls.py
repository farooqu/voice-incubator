"""The Sessions list (voice_incubator/calls.py)."""

from __future__ import annotations

import json

from voice_incubator.calls import CallLog


def test_clearing_sessions(tmp_path):
    log = CallLog(tmp_path, {"keep_audio": True, "max_saved_calls": 100})
    kitchen, office = {"id": "kitchen-vpe"}, {"id": "office-vpe"}
    for satellite in (kitchen, office, kitchen):
        log.finish(log.begin("call", satellite), "done", "turned on the lights", {"call": b"\0\0" * 160})
    going = log.begin("call", kitchen)  # still being said
    # Saved long ago: no longer among the recent, but on disk.
    old = tmp_path / "20200101-000000-0001-office"
    old.mkdir()
    (old / "trace.json").write_text(json.dumps({"satellite": office}))

    # A satellite's: only its own, saved ones too.
    assert log.clear("office-vpe") == 2
    assert not old.exists()
    assert [c["satellite"]["id"] for c in log.list()] == ["kitchen-vpe"] * 3

    # Everyone's, but not the one still going: it finishes, and is saved.
    assert log.clear() == 2
    assert [c["id"] for c in log.list()] == [going.id]
    assert [p.name for p in tmp_path.iterdir()] == []
    log.finish(going, "done", "", {"call": b"\0\0" * 160})
    assert (tmp_path / going.id / "trace.json").is_file()


class _Unseekable:
    """A response body: written to, never sought."""

    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, chunk: bytes) -> int:
        self.data += chunk
        return len(chunk)

    def flush(self) -> None:
        pass


def _wake_call(log, satellite, outcome, stages=()):
    record = log.begin("call", satellite)
    record.stage("call_start", wake_word="okay_nabu", name="Okay Nabu", probability=0.42, max_probability=0.5, cutoff=0.4)
    for stage in stages:
        record.stage(stage["stage"], **{k: v for k, v in stage.items() if k != "stage"})
    record.marks["detection"] = 1.5
    log.finish(record, outcome, "", {"call": b"\1\0" * 160, "call-aec": b"\2\0" * 160, "command": b""})
    return record


def test_labeling_sessions(tmp_path):
    import pytest

    log = CallLog(tmp_path, {"keep_audio": True, "max_saved_calls": 2})
    kitchen, office = {"id": "kitchen-vpe"}, {"id": "office-vpe"}
    rejected = _wake_call(log, kitchen, "wake rejected", [{"stage": "wake_kaldi", "accepted": False, "rejected_by": "last"}])
    accepted = _wake_call(log, office, "not recognized", [
        {"stage": "wake_kaldi", "accepted": False, "rejected_by": "last"},
        {"stage": "wake_ratio", "score": 1.2, "overturned": True, "rival": "okay naba"},
    ])
    log.label(rejected.id, True)
    log.label(accepted.id, False)

    # Saved with the trace, and read back.
    assert json.loads((tmp_path / rejected.id / "trace.json").read_text())["has_wake_word"] is True
    again = CallLog(tmp_path, log.settings)
    assert {c["id"]: c["has_wake_word"] for c in again.list(show="labeled")} == {accepted.id: False, rejected.id: True}
    assert [c["id"] for c in again.list(show="rejected")] == [rejected.id]
    assert [c["id"] for c in again.list("office-vpe", "labeled")] == [accepted.id]

    # Kept beyond the limit, and not counted: the two newest unlabeled stay.
    newer = [_wake_call(log, kitchen, "done") for _ in range(3)]
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([rejected.id, accepted.id, newer[1].id, newer[2].id])

    # Cleared: all but the labeled (the pruned one was still listed).
    assert log.clear() == 3
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([rejected.id, accepted.id])

    # A label taken off: no longer kept for it.
    log.label(rejected.id, None)
    assert [c["id"] for c in log.list(show="labeled")] == [accepted.id]
    assert log.clear() == 1

    # Only a kept session.
    unkept = CallLog(tmp_path / "unkept", {"keep_audio": False})
    record = _wake_call(unkept, kitchen, "done")
    with pytest.raises(ValueError):
        unkept.label(record.id, True)


def test_downloading_sessions(tmp_path):
    import io
    import zipfile

    log = CallLog(tmp_path, {"keep_audio": True, "max_saved_calls": 100})
    kitchen = {"id": "kitchen-vpe", "name": "Kitchen VPE", "area_name": "Kitchen"}
    first = _wake_call(log, kitchen, "wake rejected", [
        {"stage": "wake_kaldi", "accepted": False, "rejected_by": "prefix", "capture": "aec"},
        {"stage": "wake_kaldi", "accepted": False, "rejected_by": "last", "capture": "aec",  # the retry
         "offset": 0.2, "wake_start": 0.5, "split": 1.25},
        {"stage": "wake_ratio", "score": 1.8, "overturned": False, "rival": "okay nalu"},
    ])
    second = _wake_call(log, kitchen, "done")
    log.label(first.id, True)

    out = _Unseekable()
    assert log.write_zip(out, log.saved(show="all"), "sessions") == 2
    archive = zipfile.ZipFile(io.BytesIO(bytes(out.data)))
    names = set(archive.namelist())
    # No command audio was made: none listed.
    assert names == {
        f"sessions/{first.id}/call.wav", f"sessions/{first.id}/call-aec.wav", f"sessions/{first.id}/trace.json",
        f"sessions/{second.id}/call.wav", f"sessions/{second.id}/call-aec.wav", f"sessions/{second.id}/trace.json",
        "sessions/metadata.jsonl",
    }
    assert archive.read(f"sessions/{first.id}/call.wav") == (tmp_path / first.id / "call.wav").read_bytes()
    lines = [json.loads(line) for line in archive.read("sessions/metadata.jsonl").decode().splitlines()]
    assert [line["id"] for line in lines] == [first.id, second.id]
    meta = lines[0]
    assert meta["file_name"] == f"{first.id}/call.wav"
    assert meta["audio"] == {"call": f"{first.id}/call.wav", "call-aec": f"{first.id}/call-aec.wav"}
    assert meta["has_wake_word"] is True and lines[1]["has_wake_word"] is None
    # The same keys on every line, null where a stage didn't run.
    assert lines[0].keys() == lines[1].keys()
    assert (lines[1]["kaldi_accepted"], lines[1]["ratio_score"], lines[1]["refused_by"]) == (None, None, None)
    assert (meta["satellite"], meta["satellite_name"], meta["area"]) == ("kitchen-vpe", "Kitchen VPE", "Kitchen")
    assert (meta["wake_word"], meta["probability"], meta["detection"]) == ("okay_nabu", 0.42, 1.5)
    assert (meta["kaldi_accepted"], meta["kaldi_rejected_by"]) == (False, "last")
    assert (meta["wake_start"], meta["wake_end"]) == (0.7, 1.45)
    assert (meta["ratio_score"], meta["ratio_overturned"], meta["ratio_rival"]) == (1.8, False, "okay nalu")
    trace = json.loads(archive.read(f"sessions/{first.id}/trace.json"))
    assert trace["has_wake_word"] is True and trace["stages"][0]["stage"] == "call_start"

    # Which: the labeled, recent or not.
    assert [r.id for r in log.saved(show="labeled")] == [first.id]
    assert [r.id for r in CallLog(tmp_path, log.settings).saved(show="rejected")] == [first.id]


def test_unlabeled_sessions(tmp_path):
    log = CallLog(tmp_path, {"keep_audio": True, "max_saved_calls": 100})
    kitchen = {"id": "kitchen-vpe"}
    labeled = _wake_call(log, kitchen, "wake rejected")
    rejected = _wake_call(log, kitchen, "wake rejected")
    done = _wake_call(log, kitchen, "done")
    log.label(labeled.id, False)
    # Not to label: typed, a follow-up (no wake word), or audio not kept.
    typed = log.begin("try", kitchen)
    log.finish(typed, "done", "", {"command": b"\1\0" * 160})
    follow_up = log.begin("call", kitchen)
    follow_up.stage("follow_up", question="Which timer?")
    log.finish(follow_up, "done", "", {"call": b"\1\0" * 160})
    unkept = CallLog(tmp_path / "unkept", {"keep_audio": False})
    _wake_call(unkept, kitchen, "wake rejected")

    assert [c["id"] for c in log.list(show="unlabeled")] == [done.id, rejected.id]
    assert [r.id for r in CallLog(tmp_path, log.settings).saved(show="unlabeled")] == [rejected.id, done.id]
    assert unkept.list(show="unlabeled") == []
    # Labeled: no longer among them.
    log.label(done.id, True)
    assert [c["id"] for c in log.list(show="unlabeled")] == [rejected.id]


def test_session_speaker(tmp_path):
    """Who said it: in the list, and in a download's metadata."""
    import io
    import zipfile

    log = CallLog(tmp_path, {"keep_audio": True, "max_saved_calls": 100})
    kitchen = {"id": "kitchen-vpe"}
    by_voice = _wake_call(log, kitchen, "done", [
        {"stage": "speaker", "name": "Mike", "score": 0.71, "best": "Mike", "margin": None, "seconds": 0.1}])
    by_wake_word = _wake_call(log, kitchen, "done", [{"stage": "speaker", "name": "Jenn", "by": "wake_word"}])
    unknown = _wake_call(log, kitchen, "done", [
        {"stage": "speaker", "name": None, "score": 0.2, "best": "Mike", "margin": None, "seconds": 0.1}])
    nobody = _wake_call(log, kitchen, "wake rejected")  # rejected before anyone was identified

    assert {c["id"]: c.get("speaker") for c in log.list()} == {
        by_voice.id: {"name": "Mike", "score": 0.71},
        by_wake_word.id: {"name": "Jenn", "by": "wake_word"},
        unknown.id: {"name": None, "score": 0.2},
        nobody.id: None,
    }
    out = _Unseekable()
    log.write_zip(out, log.saved(), "sessions")
    archive = zipfile.ZipFile(io.BytesIO(bytes(out.data)))
    lines = [json.loads(line) for line in archive.read("sessions/metadata.jsonl").decode().splitlines()]
    assert [line["speaker"] for line in lines] == ["Mike", "Jenn", None, None]
