"""Gateway-side timers and alarm clocks that ring on the device that set them.

The backend model sets, checks, and cancels them through local function
tools. A timer or alarm belongs to one device, keyed by its address, so it
outlives the Live session and a short device reconnect. When it ends, the
gateway streams a looped sound to that device for a limited time. A wake
word, the stop word, or the button silences it.

A timer counts a length of time. An alarm waits for a clock time, once, at
its next occurrence in the configured timezone.

Both live in memory only. A gateway restart forgets them.
"""

import array
import asyncio
import json
import logging
import math
import os
import re
import time
import wave
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from typing import Callable, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from live_voice_gateway.protocol import flush_message, phase_message
from live_voice_gateway.resample import resample_pcm16

logger = logging.getLogger(__name__)

SOUND_PATH = os.path.join(os.path.dirname(__file__), "sounds", "timer.wav")
# Silence between two plays of the sound. It is streamed, so the speaker never
# runs dry between rings.
LOOP_PAUSE_SECONDS = 1.0
# 40 ms. At 24 kHz this is the same 1920-byte frame the speaker path uses. A
# larger frame can fill the ESP TCP window.
FRAME_SECONDS = 0.04
# How far ahead of real time the stream may run. The device buffers seconds of
# audio, but a long lead would make a silence command feel late.
LEAD_SECONDS = 0.3
# The reply and the ring share one speaker. Wait for a running conversation
# this long, then ring anyway.
CONVERSATION_WAIT_SECONDS = 20.0
CONVERSATION_POLL_SECONDS = 0.25
# After a wake word silenced a ring, an unnamed "cancel" request in the same
# moment means that ring, not another running timer.
SILENCED_GRACE_SECONDS = 20.0
# An alarm checks the wall clock at least this often, so a clock change or a
# daylight-saving switch cannot move it by an hour.
ALARM_CHECK_SECONDS = 30.0
MAX_TIMER_SECONDS = 24 * 3600
TOOL_NAMES = ("set_timer", "set_alarm", "cancel_timer", "timer_status")
KINDS = ("timer", "alarm")


class DevicePort(Protocol):
    """What a timer needs from a connected device."""

    @property
    def output_rate(self) -> int: ...

    def conversation_active(self) -> bool: ...

    async def send_audio(self, pcm: bytes) -> bool: ...

    async def send_control(self, message: dict) -> None: ...


@dataclass
class Timer:
    number: int
    device: str
    seconds: float
    name: str
    ends_at: float
    # Set for an alarm: the wall-clock moment it rings.
    at: datetime | None = None
    state: str = "running"
    task: asyncio.Task | None = None

    @property
    def kind(self) -> str:
        return "alarm" if self.at is not None else "timer"


@dataclass
class Ring:
    task: asyncio.Task | None = None
    started: bool = False
    deadline: float = 0.0


def load_sound(path: str = SOUND_PATH) -> tuple[bytes, int]:
    """Return mono PCM16 and its sample rate; fall back to a plain beep."""
    try:
        return _read_wav(path)
    except (OSError, EOFError, wave.Error, ValueError) as exc:
        logger.warning("Timer sound %s is not usable (%s); using a built-in beep", path, exc)
        return _fallback_beep(), 24000


def _read_wav(path: str) -> tuple[bytes, int]:
    with wave.open(path, "rb") as source:
        channels = source.getnchannels()
        width = source.getsampwidth()
        rate = source.getframerate()
        raw = source.readframes(source.getnframes())
    if width != 2:
        raise ValueError("only 16-bit PCM WAV files are supported")
    samples = array.array("h")
    samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
    if channels > 1:
        samples = array.array(
            "h",
            (
                sum(samples[index : index + channels]) // channels
                for index in range(0, len(samples) - channels + 1, channels)
            ),
        )
    if not samples:
        raise ValueError("the sound file is empty")
    return samples.tobytes(), rate


def _fallback_beep(rate: int = 24000) -> bytes:
    samples = array.array("h")
    for frequency in (880.0, 1175.0, 880.0):
        count = int(rate * 0.12)
        for index in range(count):
            fade = min(1.0, index / 120, (count - index) / 120)
            value = 0.4 * 32767 * fade * math.sin(2 * math.pi * frequency * index / rate)
            samples.append(int(value))
        samples.extend([0] * int(rate * 0.06))
    return samples.tobytes()


def load_zone(name: str) -> tzinfo | None:
    """The configured timezone, or None to use the computer's local time."""
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        logger.warning(
            "Timezone %s is unknown here; alarms use the computer's local time", name
        )
        return None


def format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    parts = []
    for value, unit in ((hours, "hour"), (minutes, "minute"), (secs, "second")):
        if value:
            parts.append(f"{value} {unit}" + ("" if value == 1 else "s"))
    return " ".join(parts) or "0 seconds"


def next_occurrence(now: datetime, hour: int, minute: int) -> datetime:
    """The next moment the wall clock shows hour:minute. Never the present."""
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def _number(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _duration(args: dict) -> int | None:
    """Seconds from hours, minutes, and seconds. None means unusable or absent."""
    total = 0.0
    found = False
    for key, factor in (("hours", 3600), ("minutes", 60), ("seconds", 1)):
        value = args.get(key)
        if value is None or value == "":
            continue
        number = _number(value)
        if number is None:
            return None
        found = True
        total += number * factor
    return int(round(total)) if found else None


_CLOCK = re.compile(r"^\s*(\d{1,2})(?:[:.hH]\s*(\d{1,2}))?\s*(?:Uhr)?\s*$")


def _clock_time(args: dict) -> tuple[int, int] | None:
    """Hour and minute from hour/minute fields or a "17:32" style time."""
    hour = args.get("hour")
    minute = args.get("minute")
    if hour is None or hour == "":
        match = _CLOCK.match(str(args.get("time") or ""))
        if match is None:
            return None
        hour, minute = match.group(1), match.group(2)
    hour_number = _number(hour)
    minute_number = 0.0 if minute is None or minute == "" else _number(minute)
    if hour_number is None or minute_number is None:
        return None
    if hour_number != int(hour_number) or minute_number != int(minute_number):
        return None
    if not (0 <= hour_number <= 23 and 0 <= minute_number <= 59):
        return None
    return int(hour_number), int(minute_number)


def _label(timer: Timer) -> str:
    if timer.name:
        return f'"{timer.name}"'
    if timer.at is not None:
        return f"alarm for {timer.at:%H:%M}"
    return f"timer for {format_duration(timer.seconds)}"


def _frame_bytes(rate: int) -> int:
    return max(2, int(rate * FRAME_SECONDS) * 2)


class TimerManager:
    """Counts down timers and alarms per device and rings the one that ended."""

    def __init__(
        self,
        ring_seconds: float = 30.0,
        *,
        sound: tuple[bytes, int] | None = None,
        timezone: str = "",
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], datetime] | None = None,
    ):
        self.ring_seconds = max(0.1, float(ring_seconds))
        self._sound, self._sound_rate = sound if sound is not None else load_sound()
        self._zone = load_zone(timezone)
        self._clock = clock
        self._wall_clock = wall_clock
        self._ports: dict[str, DevicePort] = {}
        self._timers: dict[int, Timer] = {}
        self._rings: dict[str, Ring] = {}
        self._silenced_at: dict[str, float] = {}
        self._units: dict[int, bytes] = {}
        self._background: set[asyncio.Task] = set()
        self._number = 0

    def _wall_now(self) -> datetime:
        if self._wall_clock is not None:
            return self._wall_clock()
        if self._zone is not None:
            return datetime.now(self._zone)
        return datetime.now().astimezone()

    # Device registry -----------------------------------------------------

    def attach(self, device: str, port: DevicePort) -> None:
        self._ports[device] = port

    def detach(self, device: str, port: DevicePort) -> None:
        if self._ports.get(device) is port:
            del self._ports[device]

    # Model tools ---------------------------------------------------------

    def handles(self, name: str) -> bool:
        return name in TOOL_NAMES

    def function_tools(self) -> list[dict]:
        kind = {
            "type": "string",
            "enum": list(KINDS),
            "description": (
                "timer when the user says Timer, alarm when the user says "
                "Wecker. Leave empty when the user says neither."
            ),
        }
        return [
            {
                "type": "function",
                "name": "set_timer",
                "description": (
                    "Start a countdown timer on the device the user is talking "
                    "to. Give the length as hours, minutes, and seconds, using "
                    "only the parts the user said. The timer rings on this "
                    "device when it ends. For a clock time such as 17:32 use "
                    "set_alarm instead."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "hours": {"type": "integer", "minimum": 0},
                        "minutes": {"type": "integer", "minimum": 0},
                        "seconds": {"type": "integer", "minimum": 0},
                        "name": {
                            "type": "string",
                            "description": "Only a name the user gave, such as Pizza.",
                        },
                    },
                },
            },
            {
                "type": "function",
                "name": "set_alarm",
                "description": (
                    "Set an alarm clock (Wecker) for a clock time on the "
                    "device the user is talking to. It rings once at the next "
                    "time the clock shows that time, today or tomorrow. Give "
                    "the time on a 24-hour clock. 'Wecker auf 17:32' is hour "
                    "17, minute 32."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "hour": {"type": "integer", "minimum": 0, "maximum": 23},
                        "minute": {"type": "integer", "minimum": 0, "maximum": 59},
                        "name": {
                            "type": "string",
                            "description": "Only a name the user gave.",
                        },
                    },
                    "required": ["hour"],
                },
            },
            {
                "type": "function",
                "name": "cancel_timer",
                "description": (
                    "Cancel a timer or an alarm on this device, or silence one "
                    "that is ringing. Use it for Timer stopp, Timer aus, Wecker "
                    "aus, or abbrechen. Pass a name only when the user names it."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "kind": kind,
                        "all": {
                            "type": "boolean",
                            "description": "True to cancel everything of that kind.",
                        },
                    },
                },
            },
            {
                "type": "function",
                "name": "timer_status",
                "description": (
                    "List the timers and alarms on this device with the time "
                    "left on each."
                ),
                "parameters": {"type": "object", "properties": {"kind": kind}},
            },
        ]

    def call_tool(self, device: str, name: str, arguments: str) -> str:
        try:
            args = json.loads(arguments) if arguments else {}
        except json.JSONDecodeError:
            return "The tool arguments were not valid JSON."
        if not isinstance(args, dict):
            args = {}
        if name == "set_timer":
            return self._set(device, args)
        if name == "set_alarm":
            return self._set_alarm(device, args)
        if name == "cancel_timer":
            return self._cancel(device, args)
        if name == "timer_status":
            return self._status(device, _kind(args))
        return f"Tool {name} is not available."

    # Timers and alarms ---------------------------------------------------

    def _set(self, device: str, args: dict) -> str:
        seconds = _duration(args)
        if seconds is None or seconds <= 0:
            return "Ask the user how long the timer should run, in hours, minutes, or seconds."
        if seconds > MAX_TIMER_SECONDS:
            return f"A timer can run for at most {format_duration(MAX_TIMER_SECONDS)}."
        name = str(args.get("name") or "").strip()
        self._start(device, seconds, name)
        label = f' "{name}"' if name else ""
        return f"Timer{label} set for {format_duration(seconds)}."

    def _set_alarm(self, device: str, args: dict) -> str:
        parsed = _clock_time(args)
        if parsed is None:
            return "Ask the user for the alarm time as an hour and minute on a 24-hour clock."
        now = self._wall_now()
        at = next_occurrence(now, *parsed)
        name = str(args.get("name") or "").strip()
        self._start_alarm(device, at, name)
        day = "today" if at.date() == now.date() else "tomorrow"
        label = f' "{name}"' if name else ""
        return f"Alarm{label} set for {at:%H:%M} {day}."

    def _register(self, timer: Timer) -> Timer:
        self._timers[timer.number] = timer
        timer.task = asyncio.get_running_loop().create_task(self._countdown(timer))
        return timer

    def _start(self, device: str, seconds: float, name: str = "") -> Timer:
        self._number += 1
        timer = self._register(
            Timer(
                number=self._number,
                device=device,
                seconds=seconds,
                name=name,
                ends_at=self._clock() + seconds,
            )
        )
        logger.info("Timer %s set on %s for %s", _label(timer), device, format_duration(seconds))
        return timer

    def _start_alarm(self, device: str, at: datetime, name: str = "") -> Timer:
        seconds = max(0.0, (at - self._wall_now()).total_seconds())
        self._number += 1
        timer = self._register(
            Timer(
                number=self._number,
                device=device,
                seconds=seconds,
                name=name,
                ends_at=self._clock() + seconds,
                at=at,
            )
        )
        logger.info("Alarm %s set on %s for %s", _label(timer), device, at.isoformat())
        return timer

    def _device_timers(self, device: str, kind: str = "") -> list[Timer]:
        found = [
            timer
            for timer in self._timers.values()
            if timer.device == device and (not kind or timer.kind == kind)
        ]
        return sorted(found, key=lambda timer: timer.ends_at)

    def _status(self, device: str, kind: str = "") -> str:
        timers = self._device_timers(device, kind)
        if not timers:
            return f"There is no {kind or 'timer or alarm'} on this device."
        now = self._clock()
        parts = []
        for timer in timers:
            if timer.state == "ringing":
                parts.append(f"{_label(timer)}: ringing")
            else:
                left = format_duration(max(0.0, timer.ends_at - now))
                parts.append(f"{_label(timer)}: {left} left")
        return "; ".join(parts) + "."

    def _cancel(self, device: str, args: dict) -> str:
        kind = _kind(args)
        timers = self._device_timers(device, kind)
        nothing = f"There is no {kind or 'timer or alarm'} on this device."
        if args.get("all") is True:
            if not timers:
                return nothing
            for timer in timers:
                self._drop(timer)
            return f"Cancelled {len(timers)} " + ("item" if len(timers) == 1 else "items") + "."
        name = str(args.get("name") or "").strip().casefold()
        if name:
            matches = [timer for timer in timers if name in timer.name.casefold()]
            if not matches:
                return f"Nothing is named {name}. " + (self._status(device, kind) if timers else "")
            if len(matches) > 1:
                return f"Several match: {self._status(device, kind)} Ask which one."
            self._drop(matches[0])
            return f"Cancelled {_label(matches[0])}."
        ringing = [timer for timer in timers if timer.state == "ringing"]
        if ringing:
            labels = ", ".join(_label(timer) for timer in ringing)
            for timer in ringing:
                self._drop(timer)
            return f"Stopped {labels}."
        silenced = self._silenced_at.get(device)
        if silenced is not None and self._clock() - silenced < SILENCED_GRACE_SECONDS:
            return "The ringing is already stopped."
        if not timers:
            return nothing
        if len(timers) > 1:
            return f"Several are set: {self._status(device, kind)} Ask which one to cancel."
        self._drop(timers[0])
        return f"Cancelled {_label(timers[0])}."

    def _drop(self, timer: Timer) -> None:
        """Remove a timer. The last ringing one of a device also stops the ring."""
        self._timers.pop(timer.number, None)
        if timer.task is not None and not timer.task.done():
            timer.task.cancel()
        timer.task = None
        was_ringing = timer.state == "ringing"
        timer.state = "cancelled"
        if not was_ringing:
            return
        if any(
            other.device == timer.device and other.state == "ringing"
            for other in self._timers.values()
        ):
            return
        ring = self._rings.get(timer.device)
        if ring is not None and ring.task is not None and not ring.task.done():
            ring.task.cancel()
            port = self._ports.get(timer.device)
            if port is not None:
                task = asyncio.get_running_loop().create_task(port.send_control(flush_message()))
                self._background.add(task)
                task.add_done_callback(self._background.discard)

    async def silence(self, device: str, phase: str = "") -> bool:
        """Stop a ringing sound on this device. True when one was ringing."""
        ring = self._rings.get(device)
        if ring is None or ring.task is None or ring.task.done():
            return False
        ring.task.cancel()
        await asyncio.gather(ring.task, return_exceptions=True)
        self._silenced_at[device] = self._clock()
        port = self._ports.get(device)
        if port is not None:
            await port.send_control(flush_message())
            if phase:
                await port.send_control(phase_message(phase))
        logger.info("Ring silenced on %s", device)
        return True

    async def _countdown(self, timer: Timer) -> None:
        if timer.at is None:
            await asyncio.sleep(max(0.0, timer.ends_at - self._clock()))
        else:
            while True:
                left = (timer.at - self._wall_now()).total_seconds()
                if left <= 0:
                    break
                await asyncio.sleep(min(left, ALARM_CHECK_SECONDS))
        timer.task = None
        timer.state = "ringing"
        logger.info("%s ended on %s", _label(timer).capitalize(), timer.device)
        ring = self._rings.get(timer.device)
        if ring is not None and ring.task is not None and not ring.task.done():
            if ring.started:
                ring.deadline = self._clock() + self.ring_seconds
            return
        device = timer.device
        ring = Ring()
        ring.task = asyncio.get_running_loop().create_task(self._ring(device, ring))
        # A callback, not a finally block: it also runs when the task is
        # cancelled before its first step.
        ring.task.add_done_callback(lambda _task: self._finish_ring(device, ring))
        self._rings[device] = ring

    # Ringing -------------------------------------------------------------

    def _unit(self, rate: int) -> bytes:
        unit = self._units.get(rate)
        if unit is None:
            sound = resample_pcm16(self._sound, self._sound_rate, rate)
            unit = sound + b"\x00\x00" * int(rate * LOOP_PAUSE_SECONDS)
            self._units[rate] = unit
        return unit

    async def _wait_for_quiet(self, device: str) -> None:
        give_up = self._clock() + CONVERSATION_WAIT_SECONDS
        while self._clock() < give_up:
            port = self._ports.get(device)
            if port is None or not port.conversation_active():
                return
            await asyncio.sleep(CONVERSATION_POLL_SECONDS)
        logger.info("Conversation is still open; ringing anyway")

    def _finish_ring(self, device: str, ring: Ring) -> None:
        """The ring is over, however it ended. Ringing timers are done with."""
        if self._rings.get(device) is ring:
            del self._rings[device]
        for timer in [
            timer
            for timer in self._timers.values()
            if timer.device == device and timer.state == "ringing"
        ]:
            del self._timers[timer.number]

    async def _ring(self, device: str, ring: Ring) -> None:
        await self._wait_for_quiet(device)
        ring.started = True
        ring.deadline = self._clock() + self.ring_seconds
        logger.info("Ringing on %s for up to %.0f seconds", device, self.ring_seconds)
        begin = self._clock()
        queued = 0.0
        offset = 0
        while self._clock() < ring.deadline:
            port = self._ports.get(device)
            if port is None or port.output_rate <= 0:
                # The device is away. Keep ringing when it comes back inside
                # the window.
                await asyncio.sleep(0.25)
                begin, queued = self._clock(), 0.0
                continue
            lead = queued - (self._clock() - begin)
            if lead > LEAD_SECONDS:
                await asyncio.sleep(lead - LEAD_SECONDS)
                continue
            unit = self._unit(port.output_rate)
            size = _frame_bytes(port.output_rate)
            frame = unit[offset : offset + size]
            offset += size
            if offset >= len(unit):
                offset = 0
            if not frame:
                continue
            if not await port.send_audio(frame):
                await asyncio.sleep(0.25)
                begin, queued = self._clock(), 0.0
                continue
            queued += len(frame) / 2 / port.output_rate
        logger.info("Ring on %s ended", device)


def _kind(args: dict) -> str:
    kind = str(args.get("kind") or "").strip().casefold()
    return kind if kind in KINDS else ""
