"""Exercise native replies with a Wyoming peer and an action-free mock HA."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.event import async_read_event, async_write_event
from wyoming.info import Attribution, Info, TtsProgram
from wyoming.tts import SynthesizeStopped

from voice_incubator import realtime, server
from voice_incubator.protocol import HEADER, Message


@pytest.mark.parametrize("mode", ["barge", "missing_ack", "stop", "legacy", "no_streaming_tts"])
def test_native_conversation_replies(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(server, "WakeVerifier", Mock())
    monkeypatch.setattr(realtime, "ACK_TIMEOUT", .06)

    class Vad:
        chunk_bytes = 640

        def __call__(self, pcm):
            return float(any(pcm))

    real_endpointer = realtime.Endpointer
    monkeypatch.setattr(realtime, "Endpointer", lambda settings, gain: real_endpointer(settings, lambda _: Vad(), gain))

    async def scenario():
        wyoming_connections = []
        got_text = []

        async def wyoming(reader, writer):
            wyoming_connections.append(writer)
            try:
                while event := await async_read_event(reader):
                    if event.type == "describe":
                        info = Info(tts=[TtsProgram("stream", Attribution("fake", ""), True, None, None, [],
                                                    mode != "no_streaming_tts")])
                        await async_write_event(info.event(), writer)
                    elif event.type == "synthesize-chunk":
                        got_text.append(event.data["text"])
                        for message in (AudioStart(16000, 2, 1), AudioChunk(16000, 2, 1, b"\x01\x00" * 320)):
                            await async_write_event(message.event(), writer)
                    elif event.type == "synthesize-stop":
                        for message in (AudioStop(), SynthesizeStopped()):
                            await async_write_event(message.event(), writer)
            finally:
                writer.close()

        async with await asyncio.start_server(wyoming, "127.0.0.1", 0) as tts:
            uri = "tcp://127.0.0.1:%s" % tts.sockets[0].getsockname()[1]
            app = server.VoiceIncubatorApp(server.Options(data_dir=tmp_path, realtime_tts=uri))
            app.agent.configure("conversation.test", 300)
            settings = server.EndOfSpeech(speech_seconds=.04, silence_seconds=.04, no_speech_seconds=.12)
            monkeypatch.setattr(app, "end_of_speech", lambda *_: settings)
            satellite = server.Satellite("test", "Test", settings={"sounds": False})
            monkeypatch.setattr(app, "satellite", lambda _: satellite)
            monkeypatch.setattr(app, "stt_entity", lambda _: "stt.fake")
            monkeypatch.setattr(app.voices, "stt_language", AsyncMock(return_value="en"))
            app._transcriber = AsyncMock(return_value=None)  # first turn is already decoded below
            async def say(_session, reply, *_args, **_kwargs):
                if isinstance(reply, server.Streamed):
                    await reply.text()
                return True

            app._say = AsyncMock(side_effect=say)
            app.hass.execute_script = AsyncMock(side_effect=AssertionError("must not execute a local command"))
            app.hass.unsubscribe = AsyncMock()
            asked = []
            handlers = []

            async def subscribe(message, handler):
                assert message["agent_id"] == "conversation.test"
                asked.append(message["text"])
                handlers.append(handler)
                text = "First sentence. More to come" if len(asked) == 1 else "Second reply."
                handler({"type": "delta", "delta": {"role": "assistant", "content": text}})
                if mode not in {"barge", "missing_ack", "stop"} or len(asked) == 2:
                    handler({"type": "result", "result": {"response": {"response_type": "query_answer",
                                                                      "speech": {"plain": {"speech": text}}}}})
                return len(asked), None

            app.hass.subscribe_result = subscribe
            uploaded = []

            async def stt(entity, source, language):
                assert (entity, language) == ("stt.fake", "en")
                uploaded.append(b"".join([chunk async for chunk in source]))
                return "turn on the lamp"

            app.hass.speech_to_text = stt
            command = server.Decision({"transcript": "why do birds sing"})
            app.engine = SimpleNamespace(compiled=None, recognize_call=lambda *_a, **_kw: (command, None))
            call = server.Call(0, "okay_nabu", finished=True)
            session = server.Session("test", "test", 0, satellite="test", call=call,
                                     hello={"protocol": 3, "aec": True, "listen": True, "reply_abort": mode != "legacy"})
            frames = asyncio.Queue()
            seen = []
            disconnected = Mock()

            def write(frame):
                kind, _ = HEADER.unpack_from(frame)
                payload = frame[HEADER.size:]
                seen.append((kind, payload))
                frames.put_nowait((kind, payload))

            session.writer = SimpleNamespace(write=write, drain=AsyncMock(), transport=SimpleNamespace(abort=disconnected),
                                             is_closing=lambda: disconnected.called)

            async def next_frame(expected):
                async with asyncio.timeout(2):
                    while True:
                        kind, payload = await frames.get()
                        if kind == expected:
                            return payload

            silence = bytes(640)
            first_speech = b"\x03\x00" * 320
            next_speech = b"\x04\x00" * 320
            await app._handle(session, Message.AUDIO_IN_AEC, silence)
            app._command_ended(session, call)
            response = call.responding
            try:
                if mode in {"legacy", "no_streaming_tts"}:
                    assert json.loads(await next_frame(Message.HANGUP))["listen"]
                    await response
                    app._say.assert_awaited_once()
                    assert not got_text and all(kind != Message.REPLY_BEGIN for kind, _ in seen)
                    return
                one = await next_frame(Message.REPLY_BEGIN)
                assert await next_frame(Message.REPLY_AUDIO) == one + b"\x01\x00" * 320
                assert got_text == ["First sentence."]  # played while HA generation remains open
                app.agent.configure("conversation.other", 300)  # affects future calls, not this one
                for pcm in (silence, first_speech, next_speech):
                    await app._handle(session, Message.AUDIO_IN_AEC, pcm)
                assert await next_frame(Message.REPLY_ABORT) == one
                handlers[0]({"type": "delta", "delta": {"content": "Stale answer."}})
                await app._handle(session, Message.REPLY_FLUSHED, (999).to_bytes(4, "big"))
                await app._handle(session, Message.REPLY_DRAINED, one)
                await app._handle(session, Message.AUDIO_IN_AEC, silence * 2)
                assert asked == ["why do birds sing"] and not uploaded
                if mode == "stop":
                    await app._handle(session, Message.CALL_END, b'{"reason":"cancelled"}')
                    await app._handle(session, Message.REPLY_FLUSHED, one)
                    with pytest.raises(asyncio.CancelledError):
                        await response
                    assert session.call is None
                    assert all(kind != Message.HANGUP for kind, _ in seen)
                    return
                if mode == "missing_ack":
                    await asyncio.wait_for(response, 2)
                    disconnected.assert_called_once()
                    assert len(asked) == 1 and not uploaded
                    return
                await app._handle(session, Message.REPLY_FLUSHED, one)
                two = await next_frame(Message.REPLY_BEGIN)
                assert one != two and session.call is call
                assert uploaded == [silence + first_speech + next_speech + silence * 2]
                assert asked == ["why do birds sing", "turn on the lamp"]
                assert all("Stale" not in text for text in got_text)
                assert await next_frame(Message.REPLY_END) == two
                await app._handle(session, Message.REPLY_DRAINED, one)
                await asyncio.sleep(0)
                assert not session.reply_drained.is_set()
                await app._handle(session, Message.REPLY_DRAINED, two)
                await asyncio.wait_for(response, 2)
                assert all(not json.loads(payload).get("listen") for kind, payload in seen if kind == Message.HANGUP)
                app.hass.execute_script.assert_not_called()
            finally:
                if not response.done():
                    response.cancel()
                    await asyncio.gather(response, return_exceptions=True)
                for writer in wyoming_connections:
                    writer.close()

    asyncio.run(scenario())
