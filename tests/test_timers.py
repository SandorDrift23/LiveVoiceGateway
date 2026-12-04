import asyncio
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from live_voice_gateway.config import Settings, backend_prompt, build_instructions
from live_voice_gateway.live_session import LiveSession
from live_voice_gateway.server import DeviceConnection, LiveLink, _run_tool
from live_voice_gateway.timers import (
    SOUND_PATH,
    TimerManager,
    _clock_time,
    format_duration,
    load_sound,
    next_occurrence,
)

SOUND = ((1000).to_bytes(2, "little", signed=True) * 2400, 24000)  # 0.1 s


class FakePort:
    def __init__(self, rate=24000):
        self.output_rate = rate
        self.audio = []
        self.control = []
        self.busy_until = 0.0
        self.loop = None

    def conversation_active(self):
        return self.loop is not None and self.loop.time() < self.busy_until

    async def send_audio(self, pcm):
        self.audio.append(pcm)
        return True

    async def send_control(self, message):
        self.control.append(message)


def _manager(ring_seconds=0.4):
    return TimerManager(ring_seconds, sound=SOUND)


class ToolTests(unittest.TestCase):
    def test_durations_become_seconds(self):
        async def main():
            manager = _manager()
            text = manager.call_tool("a", "set_timer", '{"minutes": 5}')
            self.assertEqual(text, "Timer set for 5 minutes.")
            text = manager.call_tool(
                "a", "set_timer", '{"hours": 1, "minutes": 30, "seconds": 5, "name": "Pizza"}'
            )
            self.assertEqual(text, 'Timer "Pizza" set for 1 hour 30 minutes 5 seconds.')
            ends = sorted(timer.seconds for timer in manager._timers.values())
            self.assertEqual(ends, [300, 5405])
            for timer in list(manager._timers.values()):
                manager._drop(timer)

        asyncio.run(main())

    def test_missing_or_absurd_lengths_are_refused(self):
        async def main():
            manager = _manager()
            for arguments in ("{}", '{"minutes": 0}', '{"minutes": "viel"}', "not json"):
                text = manager.call_tool("a", "set_timer", arguments)
                self.assertNotIn("set for", text)
            self.assertIn("at most", manager.call_tool("a", "set_timer", '{"hours": 25}'))
            self.assertEqual(manager._timers, {})

        asyncio.run(main())

    def test_status_lists_only_this_device(self):
        async def main():
            manager = _manager()
            manager.call_tool("a", "set_timer", '{"minutes": 5, "name": "Pizza"}')
            manager.call_tool("b", "set_timer", '{"minutes": 9}')
            status = manager.call_tool("a", "timer_status", "{}")
            self.assertIn('"Pizza": 5 minutes left', status)
            self.assertNotIn("9 minutes", status)
            self.assertEqual(
                manager.call_tool("c", "timer_status", "{}"),
                "There is no timer or alarm on this device.",
            )
            for timer in list(manager._timers.values()):
                manager._drop(timer)

        asyncio.run(main())

    def test_cancel_by_name_and_all(self):
        async def main():
            manager = _manager()
            manager.call_tool("a", "set_timer", '{"minutes": 5, "name": "Pizza"}')
            manager.call_tool("a", "set_timer", '{"minutes": 7, "name": "Nudeln"}')
            ambiguous = manager.call_tool("a", "cancel_timer", "{}")
            self.assertIn("Ask which one", ambiguous)
            self.assertEqual(len(manager._timers), 2)
            self.assertEqual(
                manager.call_tool("a", "cancel_timer", '{"name": "pizza"}'),
                'Cancelled "Pizza".',
            )
            self.assertEqual(len(manager._timers), 1)
            self.assertEqual(
                manager.call_tool("a", "cancel_timer", '{"all": true}'), "Cancelled 1 item."
            )
            self.assertEqual(manager._timers, {})

        asyncio.run(main())

    def test_one_running_timer_is_cancelled_without_a_name(self):
        async def main():
            manager = _manager()
            manager.call_tool("a", "set_timer", '{"seconds": 30}')
            text = manager.call_tool("a", "cancel_timer", "{}")
            self.assertEqual(text, "Cancelled timer for 30 seconds.")
            await asyncio.sleep(0)
            self.assertEqual(manager._timers, {})

        asyncio.run(main())

    def test_tool_schemas_are_function_tools(self):
        tools = _manager().function_tools()
        self.assertEqual(
            [tool["name"] for tool in tools],
            ["set_timer", "set_alarm", "cancel_timer", "timer_status"],
        )
        for tool in tools:
            self.assertEqual(tool["type"], "function")
            self.assertEqual(tool["parameters"]["type"], "object")

    def test_duration_text(self):
        self.assertEqual(format_duration(1), "1 second")
        self.assertEqual(format_duration(3661), "1 hour 1 minute 1 second")
        self.assertEqual(format_duration(0), "0 seconds")


class RingTests(unittest.TestCase):
    def test_timer_rings_only_on_the_device_that_started_it(self):
        async def main():
            manager = _manager(ring_seconds=0.3)
            first, second = FakePort(), FakePort()
            manager.attach("a", first)
            manager.attach("b", second)
            manager._start("a", 0.05)
            await asyncio.sleep(0.2)
            self.assertTrue(first.audio)
            self.assertEqual(second.audio, [])
            self.assertTrue(all(len(frame) <= 1920 for frame in first.audio))
            self.assertTrue(any(any(frame) for frame in first.audio))
            await asyncio.sleep(0.5)

        asyncio.run(main())

    def test_ring_stops_after_the_configured_time(self):
        async def main():
            manager = _manager(ring_seconds=0.3)
            port = FakePort()
            manager.attach("a", port)
            manager._start("a", 0.02)
            await asyncio.sleep(0.15)
            self.assertIn("a", manager._rings)
            await asyncio.sleep(0.5)
            self.assertNotIn("a", manager._rings)
            self.assertEqual(manager._timers, {})
            count = len(port.audio)
            await asyncio.sleep(0.2)
            self.assertEqual(len(port.audio), count)
            # The stream is paced: 0.3 s of ringing is far less than 0.3 s of
            # audio sent at once without a limit.
            seconds = sum(len(frame) for frame in port.audio) / 2 / 24000
            self.assertLess(seconds, 0.8)

        asyncio.run(main())

    def test_silence_stops_the_ring_and_tells_the_device(self):
        async def main():
            manager = _manager(ring_seconds=5)
            port = FakePort()
            manager.attach("a", port)
            manager._start("a", 0.02)
            manager._start("a", 0.02)
            await asyncio.sleep(0.15)
            self.assertTrue(await manager.silence("a", phase="idle"))
            self.assertEqual(
                port.control,
                [{"type": "flush"}, {"type": "phase", "phase": "idle"}],
            )
            count = len(port.audio)
            await asyncio.sleep(0.2)
            self.assertEqual(len(port.audio), count)
            self.assertEqual(manager._timers, {})
            self.assertFalse(await manager.silence("a"))

        asyncio.run(main())

    def test_cancel_stops_a_ringing_timer(self):
        async def main():
            manager = _manager(ring_seconds=5)
            port = FakePort()
            manager.attach("a", port)
            manager._start("a", 0.02)
            await asyncio.sleep(0.15)
            self.assertTrue(manager.call_tool("a", "cancel_timer", "{}").startswith("Stopped"))
            await asyncio.sleep(0.1)
            self.assertNotIn("a", manager._rings)
            self.assertIn({"type": "flush"}, port.control)

        asyncio.run(main())

    def test_a_silenced_ring_does_not_cancel_another_running_timer(self):
        async def main():
            manager = _manager(ring_seconds=5)
            manager.attach("a", FakePort())
            manager._start("a", 0.02)
            manager._start("a", 60, "Nudeln")
            await asyncio.sleep(0.15)
            await manager.silence("a")
            text = manager.call_tool("a", "cancel_timer", "{}")
            self.assertEqual(text, "The ringing is already stopped.")
            self.assertEqual(len(manager._timers), 1)
            self.assertIn("cancelled", manager.call_tool("a", "cancel_timer", '{"name": "nudeln"}').lower())

        asyncio.run(main())

    def test_ring_waits_for_a_running_conversation(self):
        async def main():
            manager = _manager(ring_seconds=0.3)
            port = FakePort()
            port.loop = asyncio.get_running_loop()
            port.busy_until = port.loop.time() + 0.6
            manager.attach("a", port)
            manager._start("a", 0.02)
            await asyncio.sleep(0.4)
            self.assertEqual(port.audio, [])
            await asyncio.sleep(0.6)
            self.assertTrue(port.audio)
            await asyncio.sleep(0.4)

        asyncio.run(main())

    def test_ring_continues_when_the_device_reconnects(self):
        async def main():
            manager = _manager(ring_seconds=1.0)
            manager._start("a", 0.02)
            await asyncio.sleep(0.2)
            port = FakePort()
            manager.attach("a", port)
            await asyncio.sleep(0.4)
            self.assertTrue(port.audio)
            await manager.silence("a")

        asyncio.run(main())

    def test_second_timer_extends_the_one_ring(self):
        async def main():
            manager = _manager(ring_seconds=0.4)
            port = FakePort()
            manager.attach("a", port)
            manager._start("a", 0.02)
            manager._start("a", 0.3)
            await asyncio.sleep(0.5)
            # The first ring would have ended at ~0.45 s. The second timer
            # ended at 0.3 s and renewed the window.
            self.assertIn("a", manager._rings)
            await manager.silence("a")

        asyncio.run(main())


CET = timezone(timedelta(hours=1))


def _at(hour, minute, second=0):
    return datetime(2026, 12, 4, hour, minute, second, tzinfo=CET)


class AlarmTests(unittest.TestCase):
    def test_next_occurrence_is_today_or_tomorrow_never_now(self):
        self.assertEqual(next_occurrence(_at(17, 0), 17, 32), _at(17, 32))
        self.assertEqual(next_occurrence(_at(17, 40), 17, 32), _at(17, 32) + timedelta(days=1))
        self.assertEqual(next_occurrence(_at(17, 32), 17, 32), _at(17, 32) + timedelta(days=1))
        self.assertEqual(next_occurrence(_at(23, 59, 30), 0, 5), _at(0, 5) + timedelta(days=1))

    def test_clock_time_accepts_fields_and_text(self):
        self.assertEqual(_clock_time({"hour": 17, "minute": 32}), (17, 32))
        self.assertEqual(_clock_time({"hour": 7}), (7, 0))
        self.assertEqual(_clock_time({"hour": "6", "minute": "5"}), (6, 5))
        self.assertEqual(_clock_time({"time": "17:32"}), (17, 32))
        self.assertEqual(_clock_time({"time": "7.05"}), (7, 5))
        self.assertEqual(_clock_time({"time": "6 Uhr"}), (6, 0))
        for bad in ({}, {"hour": 24}, {"hour": 7, "minute": 60}, {"hour": -1}, {"hour": 7.5},
                    {"hour": "früh"}, {"time": "abends"}):
            self.assertIsNone(_clock_time(bad), bad)

    def test_alarm_says_today_or_tomorrow(self):
        async def main():
            now = [_at(15, 0)]
            manager = TimerManager(5, sound=SOUND, wall_clock=lambda: now[0])
            self.assertEqual(
                manager.call_tool("a", "set_alarm", '{"hour": 17, "minute": 32}'),
                "Alarm set for 17:32 today.",
            )
            self.assertEqual(
                manager.call_tool("a", "set_alarm", '{"time": "7:00", "name": "Schule"}'),
                'Alarm "Schule" set for 07:00 tomorrow.',
            )
            self.assertIn("Ask the user", manager.call_tool("a", "set_alarm", '{"hour": 25}'))
            self.assertEqual(len(manager._timers), 2)
            for timer in list(manager._timers.values()):
                manager._drop(timer)

        asyncio.run(main())

    def test_kind_separates_timers_from_alarms(self):
        async def main():
            manager = TimerManager(5, sound=SOUND, wall_clock=lambda: _at(15, 0))
            manager.call_tool("a", "set_timer", '{"minutes": 10}')
            manager.call_tool("a", "set_alarm", '{"hour": 17, "minute": 32}')
            self.assertIn("Ask which one", manager.call_tool("a", "cancel_timer", "{}"))
            status = manager.call_tool("a", "timer_status", '{"kind": "alarm"}')
            self.assertIn("alarm for 17:32", status)
            self.assertNotIn("timer for", status)
            self.assertEqual(
                manager.call_tool("a", "cancel_timer", '{"kind": "alarm"}'),
                "Cancelled alarm for 17:32.",
            )
            self.assertEqual([t.kind for t in manager._timers.values()], ["timer"])
            self.assertEqual(
                manager.call_tool("a", "cancel_timer", '{"kind": "alarm"}'),
                "There is no alarm on this device.",
            )
            manager.call_tool("a", "cancel_timer", "{}")
            await asyncio.sleep(0)
            self.assertEqual(manager._timers, {})

        asyncio.run(main())

    def test_alarm_rings_on_its_device_at_the_clock_time(self):
        async def main():
            manager = TimerManager(0.3, sound=SOUND)
            first, second = FakePort(), FakePort()
            manager.attach("a", first)
            manager.attach("b", second)
            manager._start_alarm("a", manager._wall_now() + timedelta(seconds=0.1))
            await asyncio.sleep(0.05)
            self.assertEqual(first.audio, [])
            await asyncio.sleep(0.25)
            self.assertTrue(first.audio)
            self.assertEqual(second.audio, [])
            await asyncio.sleep(0.5)
            self.assertEqual(manager._timers, {})
            self.assertEqual(manager._rings, {})

        asyncio.run(main())

    def test_alarm_follows_the_wall_clock_when_it_jumps(self):
        async def main():
            started = asyncio.get_running_loop().time()
            base = _at(6, 0)

            def wall():
                # An hour jumps by after 0.1 s, like a clock correction.
                elapsed = asyncio.get_running_loop().time() - started
                return base + timedelta(hours=1 if elapsed > 0.1 else 0)

            manager = TimerManager(0.3, sound=SOUND, wall_clock=wall)
            port = FakePort()
            manager.attach("a", port)
            with patch("live_voice_gateway.timers.ALARM_CHECK_SECONDS", 0.05):
                manager._start_alarm("a", base + timedelta(minutes=30))
                await asyncio.sleep(0.4)
            self.assertTrue(port.audio)
            await manager.silence("a")

        asyncio.run(main())

    def test_unknown_timezone_falls_back_to_local_time(self):
        with self.assertLogs("live_voice_gateway.timers", "WARNING"):
            manager = TimerManager(5, sound=SOUND, timezone="Mars/Olympus")
        self.assertIsNotNone(manager._wall_now().tzinfo)


class SoundTests(unittest.TestCase):
    def test_bundled_wav_loads_as_mono(self):
        pcm, rate = load_sound(SOUND_PATH)
        self.assertGreater(rate, 0)
        self.assertGreater(len(pcm), 1000)
        self.assertEqual(len(pcm) % 2, 0)

    def test_missing_file_falls_back_to_a_beep(self):
        with self.assertLogs("live_voice_gateway.timers", "WARNING"):
            pcm, rate = load_sound(os.path.join(os.path.dirname(SOUND_PATH), "missing.wav"))
        self.assertEqual(rate, 24000)
        self.assertGreater(len(pcm), 1000)

    def test_unit_is_resampled_to_the_device_rate_with_a_pause(self):
        manager = TimerManager(5, sound=SOUND)
        unit = manager._unit(48000)
        self.assertEqual(len(unit), (4800 + 48000) * 2)
        self.assertEqual(unit[-100:], b"\x00" * 100)


class ConfigTests(unittest.TestCase):
    def test_defaults_and_limits(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test"}, clear=True):
            settings = Settings.from_env()
        self.assertTrue(settings.enable_timers)
        self.assertEqual(settings.timer_ring_seconds, 30.0)
        with patch.dict(
            os.environ,
            {"OPENAI_API_KEY": "test", "TIMER_RING_SECONDS": "9999", "ENABLE_TIMERS": "false"},
            clear=True,
        ):
            settings = Settings.from_env()
        self.assertEqual(settings.timer_ring_seconds, 600.0)
        self.assertFalse(settings.enable_timers)

    def test_prompts_mention_timers_only_when_enabled(self):
        on = Settings(openai_api_key="test")
        off = Settings(openai_api_key="test", enable_timers=False)
        self.assertIn("set_timer", backend_prompt(on))
        self.assertIn("set_alarm", backend_prompt(on))
        self.assertNotIn("set_timer", backend_prompt(off))
        self.assertNotIn("set_alarm", backend_prompt(off))
        self.assertIn("timer", build_instructions(on, timer_tools=True).lower())
        self.assertNotIn("timer", build_instructions(on).lower())


class _Socket:
    remote_address = ("10.0.0.5", 5555)

    def __init__(self):
        self.sent = []

    async def send(self, data):
        self.sent.append(data)


class ServerTests(unittest.TestCase):
    def test_tool_call_starts_a_timer_for_the_asking_device(self):
        async def main():
            manager = _manager(ring_seconds=0.3)
            link = LiveLink(_Socket(), {"output_rate": 24000}, Settings(openai_api_key="x"))
            link.timers = manager
            link.device_key = "10.0.0.5"
            link.session = LiveSession(voice="marin", instructions="x")
            sent = []

            class Live:
                async def send(self, text):
                    sent.append(json.loads(text))

            link.live = Live()
            effect = link.session.handle_server_event({
                "type": "response.event",
                "event": {
                    "type": "response.output_item.done",
                    "item": {
                        "type": "function_call",
                        "call_id": "call_1",
                        "name": "set_timer",
                        "arguments": '{"minutes": 5}',
                    },
                },
            })
            await _run_tool(link, link.generation, effect.tool_calls[0])
            output = sent[0]["item"]["output"]
            self.assertEqual(output, "Timer set for 5 minutes.")
            self.assertEqual([t.device for t in manager._timers.values()], ["10.0.0.5"])
            for timer in list(manager._timers.values()):
                manager._drop(timer)

        asyncio.run(main())

    def test_stop_word_silences_the_ring_and_returns_the_device_to_idle(self):
        async def main():
            manager = _manager(ring_seconds=5)
            socket = _Socket()
            connection = DeviceConnection(
                socket, Settings(openai_api_key="x"), timers=manager
            )
            await connection._on_hello({
                "type": "hello",
                "protocol": 1,
                "device": "voice_pe",
                "input_rate": 16000,
                "output_rate": 24000,
                "duplex": True,
            })
            manager._start("10.0.0.5", 0.02)
            await asyncio.sleep(0.2)
            audio = [item for item in socket.sent if isinstance(item, bytes)]
            self.assertTrue(audio)
            await connection._on_interrupt()
            texts = [item for item in socket.sent if isinstance(item, str)]
            self.assertEqual(texts[-2:], ['{"type":"flush"}', '{"type":"phase","phase":"idle"}'])
            count = len(socket.sent)
            await asyncio.sleep(0.2)
            self.assertEqual(len(socket.sent), count)
            await connection._release()
            self.assertNotIn("10.0.0.5", manager._ports)

        asyncio.run(main())


if __name__ == "__main__":
    unittest.main()
