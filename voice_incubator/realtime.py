"""Capture and synthesis for same-call native conversation replies."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlparse

from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.event import async_read_event, async_write_event
from wyoming.info import Describe, Info
from wyoming.tts import Synthesize, SynthesizeChunk, SynthesizeStart, SynthesizeStop, SynthesizeStopped, SynthesizeVoice

from .endpoint import EndOfSpeech, Endpointer
from .protocol import BYTE_RATE

PREROLL = int(0.6 * BYTE_RATE)
MAX_REPLY_TEXT = 16000
ACK_TIMEOUT = 2.0


class Capture:
    """Keep only pre-roll until speech starts, then at most one utterance."""

    def __init__(self, settings: EndOfSpeech, gain: float):
        self.settings = settings
        self.gain = gain
        self.endpointer = Endpointer(settings, gain=gain)
        self.pcm = bytearray()
        self.offset = 0
        self.onset = asyncio.Event()
        self.changed = asyncio.Event()
        self.ended = False

    def feed(self, pcm: bytes) -> None:
        if self.ended:
            return
        self.pcm.extend(pcm)
        self.endpointer.process(pcm)
        if not self.onset.is_set():
            if self.endpointer.speech_started:
                self.onset.set()
            elif self.endpointer.ended:
                self.endpointer = Endpointer(self.settings, gain=self.gain)
                self.pcm.clear()
                self.offset = 0
            elif len(self.pcm) > PREROLL:
                remove = len(self.pcm) - PREROLL
                del self.pcm[:remove]
                self.offset += remove
        self.ended = self.onset.is_set() and (
            self.endpointer.ended or len(self.pcm) >= self.settings.max_seconds * BYTE_RATE
        )
        self.changed.set()

    async def chunks(self) -> AsyncIterator[bytes]:
        offset = 0
        while True:
            self.changed.clear()
            if offset < len(self.pcm):
                chunk = bytes(self.pcm[offset:])
                offset = len(self.pcm)
                yield chunk
            if self.ended and offset == len(self.pcm):
                return
            if offset == len(self.pcm):
                await self.changed.wait()


@asynccontextmanager
async def _connect(uri: str):
    endpoint = urlparse(uri)
    if endpoint.scheme != "tcp" or endpoint.hostname is None or endpoint.port is None:
        raise ValueError("Expected a tcp://HOST:PORT Wyoming TTS endpoint")
    async with asyncio.timeout(1.0):
        reader, writer = await asyncio.open_connection(endpoint.hostname, endpoint.port)
    try:
        yield reader, writer
    finally:
        # Abandon buffered text on interruption; do not wait for a slow peer
        # to read it before opening the next turn.
        writer.transport.abort()


async def supports_tts(uri: str) -> bool:
    """Check the configured service at entry, before choosing a playback path."""
    async with asyncio.timeout(1.0), _connect(uri) as (reader, writer):
        await async_write_event(Describe().event(), writer)
        event = await async_read_event(reader)
        return event is not None and Info.is_type(event.type) and any(
            program.installed and program.supports_synthesize_streaming for program in Info.from_event(event).tts
        )


async def synthesize(uri: str, sentences: AsyncIterator[str], voice: str | None, language: str | None):
    """Standard Wyoming streaming input and PCM output on one cancellable socket."""
    selection = SynthesizeVoice(name=voice, language=language) if voice or language else None
    async with _connect(uri) as (reader, writer):
        async def send_text():
            await async_write_event(SynthesizeStart(voice=selection).event(), writer)
            text = ""
            async for sentence in sentences:
                piece = (" " if text else "") + sentence
                text += piece
                if len(text) > MAX_REPLY_TEXT:
                    raise ValueError("Realtime reply exceeded the text limit")
                await async_write_event(SynthesizeChunk(text=piece).event(), writer)
            await async_write_event(Synthesize(text=text, voice=selection).event(), writer)
            await async_write_event(SynthesizeStop().event(), writer)

        sending = asyncio.create_task(send_text())
        reading = None
        audio = None
        ended = False
        try:
            while True:
                reading = asyncio.create_task(async_read_event(reader))
                if not sending.done():
                    await asyncio.wait((sending, reading), return_when=asyncio.FIRST_COMPLETED)
                if sending.done():
                    sending.result()
                event = await reading
                if event is None:
                    raise ConnectionError("Wyoming TTS disconnected before end of reply")
                if AudioStart.is_type(event.type) and audio is None:
                    audio = AudioStart.from_event(event)
                elif AudioChunk.is_type(event.type) and audio is not None and not ended:
                    chunk = AudioChunk.from_event(event)
                    if (chunk.width, chunk.channels) != (2, 1) or (
                        chunk.rate, chunk.width, chunk.channels
                    ) != (audio.rate, audio.width, audio.channels) or not 8000 <= chunk.rate <= 48000 or len(chunk.audio) % 2:
                        raise ValueError("Expected fixed-rate mono PCM16 from Wyoming TTS")
                    if chunk.audio:
                        yield chunk.audio, chunk.rate
                elif AudioStop.is_type(event.type) and audio is not None:
                    ended = True
                elif SynthesizeStopped.is_type(event.type) and ended:
                    await sending
                    return
                elif event.type == "error":
                    raise ConnectionError("Wyoming TTS reported a synthesis error")
        finally:
            if reading is not None:
                reading.cancel()
            sending.cancel()
            await asyncio.gather(*(task for task in (sending, reading) if task is not None), return_exceptions=True)
