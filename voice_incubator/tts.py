"""Speech output: Piper for conversation responses, the call's sounds otherwise."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import OrderedDict
from collections.abc import AsyncIterable, AsyncIterator, Callable
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO

import numpy as np
import onnxruntime as ort
import soundfile as sf
import soxr
from piper import PiperConfig, PiperVoice, SynthesisConfig
from sentence_stream import async_stream_to_sentences, stream_to_sentences

from adapt_ctc.runtime import release_memory, session_options

from .instruments import RING, Instruments, key_of
from .piper_voices import synthesis
from .protocol import SAMPLE_RATE

_LOGGER = logging.getLogger(__name__)


def _to_device_pcm(samples: np.ndarray, rate: int, out_rate: int = SAMPLE_RATE) -> bytes:
    """Mono 16-bit PCM at ``out_rate`` (the satellite's: SAMPLE_RATE, or the
    OUTPUT_RATE it was told). Turned down rather than clipped where
    resampling overshoots: Piper's sentences peak at full scale, and their
    top octave, kept at 48 kHz, overshoots by up to a fifth."""
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    samples = samples.astype(np.float32, copy=False)
    if rate != out_rate:
        samples = soxr.resample(samples, rate, out_rate)
        peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
        if peak > 1.0:
            samples = samples / peak
    clipped = np.clip(samples, -1.0, 1.0)
    return (clipped * 32767.0).astype("<i2").tobytes()


def pcm_at(pcm: bytes, rate: int, out_rate: int) -> bytes:
    """16-bit mono PCM made at ``rate`` (the app's sounds: SAMPLE_RATE), at
    the satellite's ``out_rate``."""
    if rate == out_rate or not pcm:
        return pcm
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    return _to_device_pcm(samples, rate, out_rate)


def streamed_wav(audio: bytes) -> bytes:
    """A WAV written as it was made -- a header saying it has no samples,
    then the samples, as Home Assistant passes on Wyoming's and Home
    Assistant Cloud's TTS -- with the lengths of what came; soundfile takes
    the header at its word and reads nothing. Anything else as it is."""
    if audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
        return audio
    position = 12
    while position + 8 <= len(audio):
        chunk, size = audio[position : position + 4], int.from_bytes(audio[position + 4 : position + 8], "little")
        if chunk == b"data":
            start = position + 8
            if size or len(audio) == start:
                return audio
            return (b"RIFF" + (len(audio) - 8).to_bytes(4, "little") + audio[8 : position + 4]
                    + (len(audio) - start).to_bytes(4, "little") + audio[start:])
        position += 8 + size + (size & 1)  # chunks are padded to an even size
    return audio


def audio_to_pcm(source: Path | BinaryIO | bytes, out_rate: int = SAMPLE_RATE) -> bytes:
    """An audio file (a path, a file object, or what was downloaded) as
    16-bit mono PCM at ``out_rate``, resampled once, straight from its own
    rate."""
    if isinstance(source, bytes):
        source = BytesIO(streamed_wav(source))
    samples, rate = sf.read(source, dtype="float32", always_2d=False)
    return _to_device_pcm(samples, rate, out_rate)


EMOJI = re.compile(
    "[ \t]*[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0E\uFE0F\u200D\u20E3\U000E0020-\U000E007F]+"
)
"""Emoji -- pictographs, symbols, flags, and what joins and colors them --
with the space before them."""


_LIST_ITEM = re.compile(r"\s*(?:[-+\u2022]|\d+[.)])\s")
_ENDS_SENTENCE = re.compile(r"[.!?:;]\s*$")
_SPACE_BEFORE_STOP = re.compile(r"\s+([.,!?;:])(?=\s|$)")


def lines_of(sentence: str) -> list[str]:
    """A sentence of ``stream_to_sentences``, its lines as they are said:
    a list's items apart (a line after one that ends a sentence, or one
    starting with a bullet or a number), but a line wrapped in a template
    (Home Assistant's, indented, "is \n 3 degrees\n and \n cloudy\n .")
    joined back up, as Piper's own server does, without the space before
    its stop."""
    pieces: list[str] = []
    joined = False
    for line in sentence.splitlines():
        line = " ".join(line.split())
        if not line:
            joined = False
            continue
        if joined and pieces and not _ENDS_SENTENCE.search(pieces[-1]) and not _LIST_ITEM.match(line):
            pieces[-1] += " " + line
        else:
            pieces.append(line)
        joined = True
    return [_SPACE_BEFORE_STOP.sub(r"\1", piece) for piece in pieces]


def sentences_of(text: str) -> list[str]:
    """What of ``text`` is said, in the pieces it is synthesized and played
    in, one after another: its sentences, without markdown (a conversation
    agent's **bold** and bullets, which Piper reads as "asterisk") or emoji
    (a shopping list's "🍎 Apples", which a voice may read as "red apple"),
    a list's items apart (``lines_of``)."""
    text = EMOJI.sub("", text)
    return [line for sentence in stream_to_sentences(text) for line in lines_of(sentence)]


async def stream_sentences(chunks: AsyncIterable[str]) -> AsyncIterator[str]:
    """``sentences_of`` for text that comes in pieces (an LLM agent's answer
    as it is made): each sentence as soon as it is whole."""
    async for sentence in async_stream_to_sentences(chunks):
        for line in lines_of(EMOJI.sub("", sentence)):
            yield line


_ON_THE_HOUR = re.compile(r"\b(\d{1,2}):00(?=\s*[ap]\.?m\b)", re.IGNORECASE)
_OH = re.compile(r"\b(\d{1,2}):0([1-9])\b")


def said_as(text: str, espeak_voice: str) -> str:
    """``text`` as an English voice should read it: espeak-ng reads "5:00 PM"
    as "five zero zero P M" and "5:07" as "five zero seven"; said "five P M"
    and "five oh seven". Other languages' as they are."""
    if not espeak_voice.lower().startswith("en"):
        return text
    return _OH.sub(r"\1 oh \2", _ON_THE_HOUR.sub(r"\1", text))


def load_voice(path: Path) -> PiperVoice:
    """``PiperVoice.load``, with a session that gives back what it used
    (adapt_ctc.runtime): 87 MB after speaking rather than 146."""
    config = json.loads(Path(f"{path}.json").read_text(encoding="utf-8"))
    session = ort.InferenceSession(str(path), session_options(), providers=["CPUExecutionProvider"])
    return PiperVoice(session=session, config=PiperConfig.from_dict(config))


ALARM_PAUSE = 0.5
"""Silence between repeats of the timer alarm, as the stock VPE firmware has."""
RING_EVERY = 3.25
"""A ring's start to the next's, as the stock firmware's timer sound (2.7 s)
and ALARM_PAUSE are: the instrument's ring (instruments.RING) is shorter."""
OTHER_VOICES = 2
"""Voices kept loaded besides the one replies are said in: areas' own
(voice_incubator/areas.py), the least lately used let go first."""

KEPT_SOUNDS = 16
"""Instruments and pitches whose sounds (instruments.SOUNDS) are kept played,
the least lately used let go first."""


class Speech:
    def __init__(
        self, voice_path: Path, models_dir: Path | None = None, alarm_path: Path | None = None,
        instrument: Callable[[], str | None] | None = None,
        pitch: Callable[[], str | None] | None = None,
        synthesis: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.voice_path = Path(voice_path)
        """Piper's voice (its .onnx, the .onnx.json beside it)."""
        self._synthesis = synthesis or dict
        """How it speaks (piper_voices.synthesis's settings), asked each time it does."""
        self.alarm_path = Path(alarm_path) if alarm_path is not None else None
        self.instruments = Instruments(models_dir)
        """What the call's sounds may be played on (its SoundFont's, in
        models_dir/soundfonts/ unless the system has it)."""
        self._instrument = instrument or (lambda: None)
        """The instrument chosen (None: instruments.INSTRUMENT), asked each time a sound plays."""
        self._pitch = pitch or (lambda: None)
        """The pitch chosen, a note (None: the instrument's own), asked likewise."""
        self._voice: PiperVoice | None = None
        self._others: OrderedDict[Path, PiperVoice] = OrderedDict()
        self._sounds: OrderedDict[tuple[str, int], dict[str, bytes]] = OrderedDict()
        """The sounds played, by instrument and key: KEPT_SOUNDS of them."""
        self._playing: dict[tuple[str, int], asyncio.Future] = {}
        self.alarm = b""
        """One repeat of the stock firmware's timer sound, pause included:
        the ring without the SoundFont (``ring``)."""

    async def start(self) -> None:
        await self.use(self.voice_path)
        if self.alarm_path is not None:
            sound = await asyncio.to_thread(audio_to_pcm, self.alarm_path)
            self.alarm = sound + bytes(int(ALARM_PAUSE * SAMPLE_RATE) * 2)
        await asyncio.to_thread(self.instruments.load)
        _LOGGER.info("Speech ready (%s)", self.voice_path.name)

    async def use(self, voice_path: Path) -> None:
        """Speak with this voice from now on."""
        self._voice = await asyncio.to_thread(load_voice, Path(voice_path))
        self.voice_path = Path(voice_path)
        self._others.pop(self.voice_path, None)

    async def other(self, voice_path: Path) -> PiperVoice:
        """Another voice to speak with now and then (an area's own), loaded
        once and kept while it is among the last OTHER_VOICES used."""
        path = Path(voice_path)
        if path == self.voice_path and self._voice is not None:
            return self._voice
        if path in self._others:
            self._others.move_to_end(path)
            return self._others[path]
        voice = await asyncio.to_thread(load_voice, path)
        self._others[path] = voice
        while len(self._others) > OTHER_VOICES:
            self._others.popitem(last=False)
        return voice

    @property
    def defaults(self) -> dict[str, Any]:
        """The voice's own inference settings, and its speakers by id."""
        assert self._voice is not None
        config = self._voice.config
        speakers = sorted(config.speaker_id_map or {}, key=lambda name: config.speaker_id_map[name])
        return {"length_scale": config.length_scale, "noise_scale": config.noise_scale,
                "noise_w_scale": config.noise_w_scale, "volume": 1.0, "speakers": speakers}

    async def sound(self, name: str, instrument: str | None = None, pitch: str | None = None) -> bytes:
        """One of instruments.SOUNDS (``sounds``'); none without the SoundFont."""
        return (await self.sounds(instrument, pitch)).get(name, b"")

    async def ring(self, instrument: str | None = None, pitch: str | None = None) -> bytes:
        """One ring of a timer or an alarm, with the quiet after it, every
        RING_EVERY: instruments.RING on the instrument (``sounds``'), else
        the stock firmware's sound (``alarm``)."""
        sound = (await self.sounds(instrument, pitch)).get(RING, b"")
        if not sound:
            return self.alarm
        quiet = max(int(ALARM_PAUSE * SAMPLE_RATE), int(RING_EVERY * SAMPLE_RATE) - len(sound) // 2)
        return sound + bytes(quiet * 2)

    async def sounds(self, instrument: str | None = None, pitch: str | None = None) -> dict[str, bytes]:
        """instruments.SOUNDS and RING on ``instrument`` (else the one chosen, else
        instruments.INSTRUMENT), from ``pitch`` (a note; else the one chosen,
        else the instrument's own) -- played the first time they are wanted,
        and kept. An instrument the SoundFont hasn't: the default."""
        wanted = self.instruments.resolve(instrument or self._instrument()) or self.instruments.resolve(None)
        if wanted is None:
            return {}
        try:
            key = key_of(pitch or self._pitch())
        except ValueError:
            key = self.instruments.pitch(wanted)
        which = (wanted, key)
        if which in self._sounds:
            self._sounds.move_to_end(which)
            return self._sounds[which]
        playing = self._playing.get(which)
        if playing is None:
            playing = self._playing[which] = asyncio.ensure_future(asyncio.to_thread(self._play, *which))
            playing.add_done_callback(lambda _: self._playing.pop(which, None))
        try:
            made = await asyncio.shield(playing)
        except OSError as err:
            _LOGGER.warning("Can't play the sounds on %s (%s)", wanted, err)
            return {}
        self._sounds[which] = made
        while len(self._sounds) > KEPT_SOUNDS:
            self._sounds.popitem(last=False)
        return made

    def _play(self, instrument: str, key: int) -> dict[str, bytes]:
        made = {name: _to_device_pcm(x, SAMPLE_RATE) for name, x in self.instruments.render(instrument, key).items()}
        release_memory()  # a big instrument's samples (the grand piano's, about 90 MB)
        return made

    def synthesize(
        self, text: str, settings: dict[str, Any] | None = None, voice: PiperVoice | None = None,
        rate: int = SAMPLE_RATE,
    ) -> bytes:
        """``text`` (a sentence of ``sentences_of``) as device PCM at ``rate``
        (the satellite's), as the settings say (``settings``, else the
        Settings page's), in ``voice`` (``other``'s; else the one replies are
        said in)."""
        audio, made_at = self.synthesized(text, settings, voice)
        return _to_device_pcm(audio, made_at, rate) if len(audio) else b""

    def synthesized(
        self, text: str, settings: dict[str, Any] | None = None, voice: PiperVoice | None = None
    ) -> tuple[np.ndarray, int]:
        """``synthesize``'s, as Piper made it: samples (-1 to 1) at the
        voice's own rate, and that rate."""
        assert self._voice is not None
        voice = voice or self._voice
        chosen = self._synthesis() if settings is None else settings
        config = SynthesisConfig(**synthesis(chosen, voice.config.speaker_id_map or {}))
        chunks = list(voice.synthesize(said_as(text, voice.config.espeak_voice), syn_config=config))
        if not chunks:
            return np.zeros(0, dtype=np.float32), voice.config.sample_rate
        audio = np.concatenate(
            [np.frombuffer(c.audio_int16_bytes, dtype="<i2") for c in chunks]
        ).astype(np.float32) / 32768.0
        return audio, chunks[0].sample_rate

    async def say(self, text: str) -> bytes:
        """Speak ``text`` whole (its ``sentences_of``), or fall back to the
        acknowledgement sound."""
        pieces = sentences_of(text)
        if not pieces:
            _LOGGER.info("No conversation response; playing acknowledgement")
            return await self.sound("acknowledge")
        pcm = b"".join([await asyncio.to_thread(self.synthesize, piece) for piece in pieces])
        _LOGGER.info("Synthesized %r (%.2fs)", " ".join(pieces), len(pcm) / (SAMPLE_RATE * 2))
        return pcm

