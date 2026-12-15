"""What happened on each call, for the web UI's call log and debugging.

Every call leaves a record: each stage the pipeline ran, with its timing and
result -- wake word verification (Kaldi, the retry, the second opinion), where
the command was cut, the speaker, the recognition (every command that matched
or was rejected, and why), the command chosen and the scope that decided what
happens, the action sequence and variables, and what was said. The last
records are kept in memory.

With debugging on (globally, or in a debug session on one satellite) the
record is also written to disk with the call's audio: the pre-roll from before
"okay nabu" through to the end of the command, on both captures, plus the cut
command. A debug session also chooses whether commands really run or are only
shown (dry run).

A kept session can be labeled: whether its wake word was really said
(``has_wake_word``), to sort the false wakes from the real ones and the wrong
rejections from the right ones. A labeled session is kept until it is deleted
-- beyond ``max_saved_calls`` and through Clear -- and sessions download as a
zip (``write_zip``): each one's audio and trace, and ``metadata.jsonl``, a line
for each.
"""

from __future__ import annotations

import json
import logging
import shutil
import time
import wave
import zipfile
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any

from .protocol import BYTES_PER_SAMPLE, SAMPLE_RATE

_LOGGER = logging.getLogger(__name__)

RECENT = 100

SHOWS = ("all", "rejected", "unlabeled", "labeled")
"""Which sessions: every one, those whose wake word was rejected, those that
could be labeled and aren't yet, or those labeled (whether the wake word was
said)."""


@dataclass
class DebugSession:
    satellite: str
    started: float = field(default_factory=time.time)
    dry_run: bool = True
    calls: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "satellite": self.satellite,
            "started": self.started,
            "dry_run": self.dry_run,
            "calls": self.calls,
        }


@dataclass
class CallRecord:
    id: str
    kind: str
    """``call`` from a satellite, ``try`` (typed), or ``replay``."""

    satellite: dict[str, Any]
    started: float = field(default_factory=time.time)
    stages: list[dict[str, Any]] = field(default_factory=list)
    outcome: str = "in progress"
    summary: str = ""
    audio: dict[str, str] = field(default_factory=dict)
    """Saved audio: name -> file name in the record's directory."""

    marks: dict[str, float] = field(default_factory=dict)
    """Moments in the call audio, in seconds: detection, wake word, cut..."""

    links: dict[str, str] = field(default_factory=dict)
    """Other records this one goes with, by what they were to it: through
    Wyoming, ``heard`` (the speech-to-text that heard what this one, the
    conversation agent, was given) and ``handled`` (that conversation
    agent's, on the speech-to-text's)."""

    kept: bool = False
    has_wake_word: bool | None = None
    """Labeled: whether the wake word was really said (None: not labeled)."""

    labeled_at: float | None = None
    """When the label last changed, even for a session recorded long ago."""

    debug_session: bool = False
    dry_run: bool = False
    finished: float | None = None

    def stage(self, stage: str, /, **data: Any) -> dict[str, Any]:
        entry = {"stage": stage, "at": round(time.time() - self.started, 3), **data}
        self.stages.append(entry)
        return entry

    def to_json(self, full: bool = True) -> dict[str, Any]:
        out = {
            "id": self.id,
            "kind": self.kind,
            "satellite": self.satellite,
            "started": self.started,
            "finished": self.finished,
            "outcome": self.outcome,
            "summary": self.summary,
            "audio": self.audio,
            "kept": self.kept,
            "has_wake_word": self.has_wake_word,
            "debug_session": self.debug_session,
            "dry_run": self.dry_run,
            "links": self.links,
        }
        if self.has_wake_word is not None:
            out["labeled_at"] = self.labeled_at or self.started
        if full or self.has_wake_word is not None:
            out["marks"] = self.marks
        if full:
            out["stages"] = self.stages
        else:
            out.update(self._glance())
        return out

    def _glance(self) -> dict[str, Any]:
        """For the list: the wake word and what it came in with, who spoke
        (``speaker``: their name, None when their voice wasn't known; ``by``,
        how they were known when not by their voice), what was heard, the
        command it ran, and what was said."""
        out: dict[str, Any] = {}
        for stage in self.stages:
            kind = stage.get("stage")
            if kind == "call_start":
                out["wake"] = {
                    k: stage[k]
                    for k in ("wake_word", "name", "phrase", "probability", "max_probability", "cutoff")
                    if k in stage
                }
            elif kind == "follow_up":
                out["follow_up"] = True  # an answer: no wake word
            elif kind == "speaker":
                out["speaker"] = {
                    "name": stage.get("name"),
                    **{k: stage[k] for k in ("by", "score") if stage.get(k) is not None},
                }
            elif kind == "transcribe" and self.kind == "wyoming":
                out["step"] = "stt"  # Home Assistant's speech-to-text
            elif kind == "typed" and self.kind == "wyoming":
                out["step"] = "agent"  # Home Assistant's conversation agent
                if stage.get("text"):
                    out["heard"] = stage["text"]
            elif kind == "typed" and stage.get("text"):
                out["heard"] = stage["text"]
            elif kind == "recognition":
                heard = stage.get("recognition") or {}
                # An STT entity that always runs heard it, needed or not --
                # its words before the home's sentence they were heard as.
                streamed = (stage.get("stt") or {}).get("text")
                said = None if streamed and stage.get("text_source") == "sentence" else heard.get("tdt_transcript")
                out["heard"] = said or streamed or heard.get("transcript") or out.get("heard")
                if stage.get("command"):
                    out["command"] = stage["command"]
                    if stage.get("title"):
                        out["command_title"] = stage["title"]  # a sentence trigger's automation
            elif kind == "speech" and stage.get("text"):
                out["said"] = stage["text"]
        return out

    @property
    def labelable(self) -> bool:
        """A kept call that came in with a wake word: one to label."""
        return self.kind == "call" and self.kept and any(
            s.get("stage") == "call_start" and s.get("wake_word") for s in self.stages
        )

    def shown(self, show: str) -> bool:
        """Among ``show`` (SHOWS)."""
        if show == "rejected":
            return self.outcome == "wake rejected"
        if show == "unlabeled":
            return self.has_wake_word is None and self.labelable
        if show == "labeled":
            return self.has_wake_word is not None
        return True

    def metadata(self, folder: str) -> dict[str, Any]:
        """Its line in a download's ``metadata.jsonl``: the label, the wake
        word and how each stage judged it, what was heard, and its audio
        (paths in the zip; ``file_name``: the call, with the wake word)."""
        glance = self._glance()
        wake = glance.get("wake") or {}
        satellite = self.satellite or {}
        out: dict[str, Any] = {
            "id": self.id,
            "file_name": f"{folder}/{self.audio['call']}" if "call" in self.audio else None,
            "has_wake_word": self.has_wake_word,
            "kind": self.kind,
            "started": datetime.fromtimestamp(self.started, timezone.utc).isoformat(timespec="milliseconds"),
            "satellite": satellite.get("id"),
            "satellite_name": satellite.get("name"),
            "area": satellite.get("area_name"),
            "outcome": self.outcome,
            "summary": self.summary,
            "follow_up": bool(glance.get("follow_up")),
            "wake_word": wake.get("wake_word"),
            "wake_word_name": wake.get("name"),
            "probability": wake.get("probability"),
            "max_probability": wake.get("max_probability"),
            "cutoff": wake.get("cutoff"),
            "detection": self.marks.get("detection"),
        }
        # Every line has every key: null where a stage didn't run.
        out.update(dict.fromkeys((
            "kaldi_accepted", "kaldi_rejected_by", "kaldi_capture", "wake_start", "wake_end",
            "ratio_score", "ratio_overturned", "ratio_rival", "refused_by",
        )))
        # The last decode: the retry's, when there was one.
        kaldi = next((s for s in reversed(self.stages) if s.get("stage") == "wake_kaldi"), None)
        if kaldi is not None:
            # Where Kaldi found the wake word, in the call's seconds: marked
            # when it was answered, and in its decode when not.
            offset = kaldi.get("offset") or 0.0
            found = {
                key: round(offset + kaldi[at], 3) if isinstance(kaldi.get(at), (int, float)) else None
                for key, at in (("wake_start", "wake_start"), ("wake_end", "split"))
            }
            out.update(
                kaldi_accepted=kaldi.get("accepted"),
                kaldi_rejected_by=kaldi.get("rejected_by"),
                kaldi_capture=kaldi.get("capture"),
                wake_start=self.marks.get("kaldi_wake_start", found["wake_start"]),
                wake_end=self.marks.get("kaldi_split", found["wake_end"]),
            )
        ratio = next((s for s in self.stages if s.get("stage") == "wake_ratio"), None)
        if ratio is not None:
            out.update(
                ratio_score=ratio.get("score"),
                ratio_overturned=ratio.get("overturned"),
                ratio_rival=ratio.get("rival"),
            )
        refused = next((s for s in self.stages if s.get("stage") == "wake_refused_elsewhere"), None)
        if refused is not None:
            out["refused_by"] = refused.get("name") or refused.get("by")
        out.update(
            speaker=(glance.get("speaker") or {}).get("name"),
            heard=glance.get("heard"),
            command=glance.get("command"),
            said=glance.get("said"),
            audio={name: f"{folder}/{file}" for name, file in self.audio.items()},
        )
        return out

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "CallRecord":
        record = cls(data["id"], data.get("kind", "call"), data.get("satellite") or {})
        for key in (
            "started", "stages", "outcome", "summary", "audio", "marks", "links", "kept",
            "has_wake_word", "labeled_at", "debug_session", "dry_run", "finished",
        ):
            if key in data:
                setattr(record, key, data[key])
        return record


class CallLog:
    def __init__(self, calls_dir: Path, settings: dict[str, Any]) -> None:
        self.calls_dir = Path(calls_dir)
        self.settings = settings
        """The store's settings: ``keep_audio`` and ``max_saved_calls``."""

        self.recent: deque[CallRecord] = deque(maxlen=RECENT)
        self.labeled: dict[str, dict[str, Any]] = {}
        """The labeled sessions, recent or not: id -> as the list shows it."""

        self.sessions: dict[str, DebugSession] = {}
        self._counter = 0
        self._load_saved()

    def _load_saved(self) -> None:
        if not self.calls_dir.is_dir():
            return
        records = []
        for path in sorted(self.calls_dir.glob("*/trace.json")):
            try:
                records.append(CallRecord.from_json(json.loads(path.read_text("utf-8"))))
            except (OSError, ValueError, KeyError) as err:
                _LOGGER.warning("Unreadable call record %s: %s", path, err)
        records.sort(key=lambda r: r.started)
        for record in records[-RECENT:]:
            self.recent.append(record)
        self.labeled = {r.id: r.to_json(full=False) for r in records if r.has_wake_word is not None}

    # -------------------------------------------------------------- records

    def begin(self, kind: str, satellite: dict[str, Any]) -> CallRecord:
        self._counter += 1
        stamp = time.strftime("%Y%m%d-%H%M%S")
        key = str(satellite.get("id") or "app")[-6:]
        record = CallRecord(f"{stamp}-{self._counter:04d}-{key}", kind, satellite)
        session = self.sessions.get(str(satellite.get("id")))
        if session is not None and kind == "call":
            record.debug_session = True
            record.dry_run = session.dry_run
            session.calls.append(record.id)
        self.recent.append(record)
        return record

    def keeps_audio(self, record: CallRecord) -> bool:
        return bool(self.settings.get("keep_audio")) or record.debug_session

    def finish(
        self,
        record: CallRecord,
        outcome: str,
        summary: str = "",
        audio: dict[str, bytes] | None = None,
    ) -> None:
        record.outcome = outcome
        record.summary = summary
        record.finished = time.time()
        if not (audio and self.keeps_audio(record)):
            return
        directory = self.calls_dir / record.id
        try:
            directory.mkdir(parents=True, exist_ok=True)
            for name, pcm in audio.items():
                if not pcm:
                    continue
                file_name = f"{name}.wav"
                with wave.open(str(directory / file_name), "wb") as wav:
                    wav.setnchannels(1)
                    wav.setsampwidth(BYTES_PER_SAMPLE)
                    wav.setframerate(SAMPLE_RATE)
                    wav.writeframes(pcm)
                record.audio[name] = file_name
            record.kept = True
            self._write_trace(record)
        except OSError as err:
            _LOGGER.error("Could not save call %s: %s", record.id, err)
        self._prune()

    def _write_trace(self, record: CallRecord) -> None:
        (self.calls_dir / record.id / "trace.json").write_text(
            json.dumps(record.to_json(), indent=1, default=str), "utf-8"
        )

    def update(self, record: CallRecord) -> None:
        """A record changed after it finished (a transcript that came later):
        saved again, when kept."""
        if not record.kept or not (self.calls_dir / record.id).is_dir():
            return
        try:
            self._write_trace(record)
        except OSError as err:
            _LOGGER.error("Could not save call %s: %s", record.id, err)
        if record.id in self.labeled:
            self.labeled[record.id] = record.to_json(full=False)

    def label(self, call_id: str, has_wake_word: bool | None) -> CallRecord:
        """Whether a kept session's wake word was really said (None: no
        label). A labeled one is kept until it is deleted."""
        record = self.get(call_id)
        if record is None:
            raise FileNotFoundError("No such session")
        if not record.kept or not (self.calls_dir / call_id).is_dir():
            raise ValueError("Only a kept session can be labeled")
        if record.has_wake_word != has_wake_word:
            record.labeled_at = time.time() if has_wake_word is not None else None
        record.has_wake_word = has_wake_word
        self._write_trace(record)
        if has_wake_word is None:
            self.labeled.pop(call_id, None)
        else:
            self.labeled[call_id] = record.to_json(full=False)
        return record

    def _prune(self) -> None:
        limit = int(self.settings.get("max_saved_calls") or 0)
        if limit <= 0 or not self.calls_dir.is_dir():
            return
        # The labeled are kept, and not counted.
        saved = sorted(p for p in self.calls_dir.iterdir() if p.is_dir() and p.name not in self.labeled)
        for path in saved[: max(0, len(saved) - limit)]:
            shutil.rmtree(path, ignore_errors=True)
            for record in self.recent:
                if record.id == path.name:
                    record.kept = False
                    record.audio = {}

    def get(self, call_id: str) -> CallRecord | None:
        for record in self.recent:
            if record.id == call_id:
                return record
        path = self.calls_dir / call_id / "trace.json"
        if path.is_file():
            return CallRecord.from_json(json.loads(path.read_text("utf-8")))
        return None

    def audio_path(self, call_id: str, name: str) -> Path | None:
        record = self.get(call_id)
        if record is None or name not in record.audio:
            return None
        path = self.calls_dir / call_id / record.audio[name]
        return path if path.is_file() else None

    def delete(self, call_id: str) -> None:
        shutil.rmtree(self.calls_dir / call_id, ignore_errors=True)
        self.recent = deque((r for r in self.recent if r.id != call_id), maxlen=RECENT)
        self.labeled.pop(call_id, None)

    def clear(self, satellite: str | None = None) -> int:
        """Every session (or ``satellite``'s) forgotten, its audio deleted:
        how many. One still going is kept, and the labeled."""
        def mine(record: CallRecord) -> bool:
            return satellite is None or str(record.satellite.get("id")) == satellite

        going = {r.id for r in self.recent if r.finished is None} | set(self.labeled)
        cleared = {r.id for r in self.recent if mine(r) and r.id not in going}
        if self.calls_dir.is_dir():
            for path in self.calls_dir.iterdir():
                if not path.is_dir() or path.name in going:
                    continue
                if satellite is not None and path.name not in cleared:
                    # Saved, but no longer among the recent: whose it was.
                    try:
                        trace = json.loads((path / "trace.json").read_text("utf-8"))
                    except (OSError, ValueError):
                        continue
                    if str((trace.get("satellite") or {}).get("id")) != satellite:
                        continue
                shutil.rmtree(path, ignore_errors=True)
                cleared.add(path.name)
        self.recent = deque((r for r in self.recent if r.id not in cleared), maxlen=RECENT)
        return len(cleared)

    def list(self, satellite: str | None = None, show: str = "all") -> list[dict[str, Any]]:
        """The recent sessions, newest first: ``show`` (SHOWS) which. The
        labeled are every one, recent or not."""
        def mine(glance: dict[str, Any]) -> bool:
            return satellite is None or str((glance.get("satellite") or {}).get("id")) == satellite

        if show == "labeled":
            glances = [g for g in self.labeled.values() if mine(g)]
            return sorted(glances, key=lambda g: g.get("started") or 0, reverse=True)
        records = (r for r in reversed(self.recent) if r.shown(show))
        return [g for g in (r.to_json(full=False) for r in records) if mine(g)]

    # ------------------------------------------------------------- download

    def saved(self, satellite: str | None = None, show: str = "all") -> list[CallRecord]:
        """The kept sessions (``show``, SHOWS: which), recent or not, oldest
        first."""
        if not self.calls_dir.is_dir():
            return []
        recent = {r.id: r for r in self.recent}
        out = []
        for path in sorted(p for p in self.calls_dir.iterdir() if p.is_dir()):
            if show == "labeled" and path.name not in self.labeled:
                continue
            record = recent.get(path.name)
            if record is None:
                try:
                    record = CallRecord.from_json(json.loads((path / "trace.json").read_text("utf-8")))
                except (OSError, ValueError, KeyError):
                    continue
            if satellite is not None and str(record.satellite.get("id")) != satellite:
                continue
            if not record.shown(show):
                continue
            out.append(record)
        return out

    def write_zip(self, out: IO[bytes], records: Iterable[CallRecord], folder: str) -> int:
        """``records`` as a zip, written to ``out`` as it is made (it need
        not seek): under ``folder``, each one's folder -- its audio and
        ``trace.json`` -- and ``metadata.jsonl``, a line for each. How many
        went in."""
        lines = []
        with zipfile.ZipFile(out, "w") as archive:
            for record in records:
                directory = self.calls_dir / record.id
                name = f"{folder}/{record.id}"
                audio = {}
                for key, file_name in record.audio.items():
                    path = directory / file_name
                    if path.is_file():
                        # Audio barely compresses: stored, not deflated.
                        archive.write(path, f"{name}/{file_name}", zipfile.ZIP_STORED)
                        audio[key] = file_name
                trace = record.to_json()
                trace["audio"] = audio
                archive.writestr(
                    f"{name}/trace.json",
                    json.dumps(trace, indent=1, default=str),
                    zipfile.ZIP_DEFLATED,
                )
                kept = CallRecord.from_json(trace)
                lines.append(json.dumps(kept.metadata(record.id), default=str))
            archive.writestr(
                f"{folder}/metadata.jsonl",
                "".join(f"{line}\n" for line in lines),
                zipfile.ZIP_DEFLATED,
            )
        return len(lines)

    # ------------------------------------------------------- debug sessions

    def start_session(self, satellite: str, dry_run: bool = True) -> DebugSession:
        session = self.sessions.get(satellite)
        if session is None:
            session = self.sessions[satellite] = DebugSession(satellite, dry_run=dry_run)
        session.dry_run = dry_run
        return session

    def stop_session(self, satellite: str) -> None:
        self.sessions.pop(satellite, None)
