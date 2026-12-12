import asyncio
import base64
import json
import os
import time
import unittest
from unittest.mock import patch

from live_voice_gateway.config import (
    Settings,
    _api_name,
    _mcp_url,
    _voice,
    backend_prompt,
    build_instructions,
)
from live_voice_gateway.ha_status import (
    AUTH_ERROR,
    CREDIT_EXHAUSTED,
    ERROR,
    RATE_LIMITED,
    StatusReporter,
    api_url_from,
    classify_error,
    classify_status,
)
from live_voice_gateway.mcp_debug import (
    HomeAssistantClient,
    HomeAssistantIntentClient,
    MusicAssistantClient,
    RadioMixDisabled,
    ToolRouter,
    _closest_player,
    _match_station,
    _player_index,
    _result_text,
    _tool_names,
)
from live_voice_gateway.live_session import LIVE_MODEL, LiveEffect, LiveSession
from live_voice_gateway.protocol import flush_message, loads_hello, phase_message
from live_voice_gateway.resample import resample_pcm16
from live_voice_gateway.server import (
    PARK_SECONDS,
    LiveLink,
    _parked,
    _report_effect,
    conversation_is_idle,
    counts_as_activity,
    enqueue_uplink,
    pcm_frames,
    take_parked,
)


def _pcm(count: int, value: int = 1000) -> bytes:
    return (value.to_bytes(2, "little", signed=True)) * count


class ResampleTests(unittest.TestCase):
    def test_sixteen_khz_becomes_twenty_four_khz(self):
        output = resample_pcm16(_pcm(160), 16000, 24000)
        self.assertEqual(len(output), 240 * 2)

    def test_equal_rate_is_unchanged(self):
        pcm = _pcm(4)
        self.assertEqual(resample_pcm16(pcm, 24000, 24000), pcm)


class AudioPathTests(unittest.TestCase):
    def test_speaker_audio_is_split_into_short_frames(self):
        frames = pcm_frames(b"\x00" * 4000, 1920)
        self.assertEqual([len(frame) for frame in frames], [1920, 1920, 160])

    def test_uplink_keeps_the_newest_audio_when_full(self):
        queue = asyncio.Queue(maxsize=2)
        enqueue_uplink(queue, {"audio": "a"})
        enqueue_uplink(queue, {"audio": "b"})
        enqueue_uplink(queue, {"audio": "c"})
        self.assertEqual(queue.get_nowait()["audio"], "b")
        self.assertEqual(queue.get_nowait()["audio"], "c")


class ProtocolTests(unittest.TestCase):
    def test_hello_requires_full_duplex(self):
        with self.assertRaises(ValueError):
            loads_hello({
                "type": "hello",
                "protocol": 1,
                "device": "voice_pe",
                "input_rate": 16000,
                "output_rate": 24000,
                "duplex": False,
            })

    def test_phase_and_flush_are_explicit(self):
        self.assertEqual(phase_message("speaking")["phase"], "speaking")
        self.assertEqual(flush_message()["type"], "flush")


class LiveSessionTests(unittest.TestCase):
    def setUp(self):
        self.session = LiveSession(voice="marin", instructions="Be brief.")

    def test_start_is_gpt_live_without_tools(self):
        event = self.session.start_event()
        self.assertEqual(event["type"], "session.start")
        self.assertEqual(event["session"]["model"], LIVE_MODEL)
        self.assertNotIn("delegation", event["session"])
        self.assertNotIn("tools", event["session"])

    def test_web_search_is_delegated_to_responses(self):
        session = LiveSession(
            voice="marin",
            instructions="Be brief.",
            web_search_model="gpt-5.4-mini",
        )
        delegation = session.start_event()["session"]["delegation"]
        self.assertEqual(delegation["type"], "responses")
        self.assertEqual(delegation["responses"]["tools"], [{"type": "web_search"}])

    def test_home_tools_are_client_functions_beside_web_search(self):
        session = LiveSession(
            voice="marin",
            instructions="Be brief.",
            web_search_model="gpt-5.4-mini",
            function_tools=[
                {
                    "type": "function",
                    "name": "intent__HassTurnOn",
                    "description": "Turn on",
                    "parameters": {"type": "object"},
                }
            ],
        )
        tools = session.start_event()["session"]["delegation"]["responses"]["tools"]
        self.assertEqual(tools[0], {"type": "web_search"})
        self.assertEqual(tools[1]["name"], "intent__HassTurnOn")

    def test_disabled_web_search_leaves_only_home_functions(self):
        session = LiveSession(
            voice="marin",
            instructions="Be brief.",
            web_search_model="gpt-5.4-nano",
            include_web_search=False,
            backend_instructions="Call one Home Assistant function.",
            function_tools=[{"type": "function", "name": "intent__HassTurnOn"}],
        )
        backend = session.start_event()["session"]["delegation"]["responses"]
        self.assertEqual(backend["model"], "gpt-5.4-nano")
        self.assertEqual(backend["tools"], [{"type": "function", "name": "intent__HassTurnOn"}])
        self.assertIn("Home Assistant", backend["instructions"])
        self.assertNotIn("web_search", str(backend["tools"]))

    def test_web_search_uses_a_separate_idle_window(self):
        started = self.session.handle_server_event({
            "type": "response.event",
            "event": {"type": "response.web_search_call.in_progress"},
        })
        self.assertEqual(self.session.web_searches, 1)
        self.assertFalse(started.activity)
        self.session.handle_server_event({
            "type": "response.event",
            "event": {"type": "response.web_search_call.searching"},
        })
        self.assertEqual(self.session.web_searches, 1)
        finished = self.session.handle_server_event({
            "type": "response.event",
            "event": {"type": "response.web_search_call.completed"},
        })
        self.assertEqual(self.session.web_searches, 0)
        self.assertTrue(finished.activity)

    def test_unfinished_web_search_resets_when_the_backend_finishes(self):
        self.session.handle_server_event({
            "type": "response.event",
            "event": {"type": "response.web_search_call.in_progress"},
        })
        done = self.session.handle_server_event({
            "type": "response.event",
            "event": {"type": "response.completed"},
        })
        self.assertEqual(self.session.web_searches, 0)
        self.assertTrue(done.activity)

    def test_function_result_continues_after_the_backend_finishes(self):
        effect = self.session.handle_server_event({
            "type": "response.event",
            "event": {
                "type": "response.output_item.done",
                "item": {
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "intent__HassTurnOn",
                    "arguments": '{"name":"Arbeitsplatz"}',
                },
            },
        })
        self.assertEqual(effect.tool_calls[0].name, "intent__HassTurnOn")
        early = self.session.result_events("call_1", "Arbeitsplatz is on")
        self.assertEqual(early[0]["item"]["type"], "function_call_output")
        self.assertEqual(len(early), 1)
        done = self.session.handle_server_event({
            "type": "response.event",
            "event": {"type": "response.completed"},
        })
        self.assertEqual(done.outbound[0]["type"], "response.create")

    def test_spoken_stop_does_not_end_the_session(self):
        effect = self.session.handle_server_event({
            "type": "session.input_transcript.delta",
            "delta": ", stopp",
        })
        self.assertFalse(effect.end_session)
        weather = self.session.handle_server_event({
            "type": "session.input_transcript.delta",
            "delta": " Wetter morgen",
        })
        self.assertFalse(weather.end_session)

    def test_microphone_stays_open_during_playback(self):
        self.session.handle_server_event({
            "type": "session.output_audio.delta",
            "delta": base64.b64encode(_pcm(10)).decode("ascii"),
        })
        self.assertTrue(self.session.playing)
        appended = self.session.append_audio(_pcm(8))
        self.assertIsNotNone(appended)
        self.assertEqual(appended["type"], "session.input_audio.append")

    def test_user_speech_flushes_playback_and_keeps_the_next_reply(self):
        self.session.handle_server_event({
            "type": "session.output_audio.delta",
            "delta": base64.b64encode(_pcm(10)).decode("ascii"),
        })
        effect = self.session.handle_server_event({
            "type": "session.input_transcript.delta",
            "delta": "wait",
        })
        self.assertTrue(effect.flush)
        self.assertEqual(effect.phase, "listening")
        self.assertFalse(self.session.playing)
        nxt = self.session.handle_server_event({
            "type": "session.output_audio.delta",
            "delta": base64.b64encode(_pcm(10)).decode("ascii"),
        })
        self.assertTrue(nxt.audio)
        self.assertFalse(self.session.playing)
        again = self.session.handle_server_event({
            "type": "session.input_transcript.delta",
            "delta": "today",
        })
        self.assertFalse(again.flush)

    def test_device_interrupt_drops_audio_until_the_user_speaks(self):
        self.session.handle_server_event({
            "type": "session.output_audio.delta",
            "delta": base64.b64encode(_pcm(10)).decode("ascii"),
        })
        effect = self.session.interrupt()
        self.assertTrue(effect.flush)
        dropped = self.session.handle_server_event({
            "type": "session.output_audio.delta",
            "delta": base64.b64encode(_pcm(4)).decode("ascii"),
        })
        self.assertEqual(dropped.audio, b"")
        self.session.handle_server_event({
            "type": "session.input_transcript.delta",
            "delta": "lights",
        })
        resumed = self.session.handle_server_event({
            "type": "session.output_audio.delta",
            "delta": base64.b64encode(_pcm(4)).decode("ascii"),
        })
        self.assertTrue(resumed.audio)


class UserLogTests(unittest.TestCase):
    """User words are logged as one line per reply, or every two seconds."""

    def setUp(self):
        self.session = LiveSession(voice="juni", instructions="Be brief.")
        self.clock = [0.0]
        patcher = patch(
            "live_voice_gateway.live_session.time.monotonic",
            side_effect=lambda: self.clock[0],
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _fragment(self, text):
        return self.session.handle_server_event({
            "type": "session.input_transcript.delta",
            "delta": text,
        })

    def test_fragments_form_one_line_until_the_reply_starts(self):
        for text in ("Hello", ". The", " weather today"):
            self.assertEqual(self._fragment(text).user_log, "")
        reply = self.session.handle_server_event({
            "type": "session.output_transcript.delta",
            "delta": "Okay",
        })
        self.assertEqual(reply.assistant_log, "")
        self.assertEqual(reply.user_log, "user: Hello. The weather today")
        self.assertEqual(self.session.take_assistant_log(), "assistant: Okay")

    def test_a_long_turn_is_split_after_two_seconds(self):
        self._fragment("first part")
        self.clock[0] = 1.5
        self.assertEqual(self._fragment(" and more").user_log, "")
        self.clock[0] = 2.2
        split = self._fragment(" new")
        self.assertEqual(split.user_log, "user: first part and more")
        self.assertEqual(self.session.take_user_log(), "user: new")

    def test_pending_line_waits_for_its_time_window(self):
        self._fragment("Light")
        self.clock[0] = 1.0
        self.assertEqual(self.session.take_user_log(self.clock[0]), "")
        self.clock[0] = 2.1
        self.assertEqual(self.session.take_user_log(self.clock[0]), "user: Light")
        self.assertEqual(self.session.take_user_log(), "")

    def test_audio_while_the_user_speaks_does_not_split_the_line(self):
        audio = {
            "type": "session.output_audio.delta",
            "delta": base64.b64encode(_pcm(10)).decode("ascii"),
        }
        self._fragment("Turn")
        self.clock[0] = 0.2
        self.assertEqual(self.session.handle_server_event(audio).user_log, "")
        self.clock[0] = 0.4
        self.assertEqual(self._fragment(" on").user_log, "")
        self.clock[0] = 0.6
        self.assertEqual(self.session.handle_server_event(audio).user_log, "")
        self.assertEqual(self.session.take_user_log(), "user: Turn on")

    def _speech(self, text):
        return self.session.handle_server_event({
            "type": "session.output_transcript.delta",
            "delta": text,
        })

    def test_assistant_words_form_one_line_for_two_seconds(self):
        self._speech("Moment,")
        self.clock[0] = 1.0
        self.assertEqual(self._speech(" let me check").assistant_log, "")
        self.clock[0] = 2.2
        split = self._speech(" tomorrow")
        self.assertEqual(split.assistant_log, "assistant: Moment, let me check")
        self.assertEqual(self.session.take_assistant_log(), "assistant: tomorrow")

    def test_other_log_line_closes_the_assistant_line_first(self):
        self._speech("Let me check")
        effect = self.session.handle_server_event({
            "type": "response.event",
            "event": {"type": "response.created"},
        })
        self.assertEqual(effect.log, "backend: response.created")
        self.assertEqual(effect.assistant_log, "assistant: Let me check")

    def test_user_speech_closes_the_assistant_line(self):
        self._speech("Let me check")
        effect = self._fragment("Hello")
        self.assertEqual(effect.assistant_log, "assistant: Let me check")

    def test_interruption_closes_the_previous_line_and_is_labelled(self):
        self.session.handle_server_event({
            "type": "session.output_audio.delta",
            "delta": base64.b64encode(_pcm(10)).decode("ascii"),
        })
        interrupted = self._fragment("Stop")
        self.assertTrue(interrupted.flush)
        self.assertEqual(interrupted.user_log, "")
        self.assertEqual(self.session.take_user_log(), "user interrupted: Stop")


class McpDebugTests(unittest.TestCase):
    def test_allowlist_limits_the_functions_sent_to_live(self):
        client = HomeAssistantClient("http://ha/api/mcp", "token", 5, ("intent__HassTurnOn",))
        client._tools = [
            {"name": "intent__HassTurnOn", "description": "On", "inputSchema": {"type": "object"}},
            {"name": "intent__HassTurnOff", "description": "Off"},
        ]
        names = [tool["name"] for tool in client.function_tools()]
        self.assertEqual(names, ["intent__HassTurnOn"])

    def test_tool_result_text_comes_from_content(self):
        body = (
            '{"jsonrpc":"2.0","id":3,"result":{"content":'
            '[{"type":"text","text":"Arbeitsplatz is on"}]}}'
        )
        self.assertEqual(_result_text(body), "Arbeitsplatz is on")

    def test_tool_names_are_read_from_a_json_event(self):
        body = (
            'data: {"jsonrpc":"2.0","id":2,"result":{"tools":'
            '[{"name":"HassTurnOn"},{"name":"HassTurnOff"}]}}'
        )
        self.assertEqual(_tool_names(body), ["HassTurnOn", "HassTurnOff"])

    def test_default_player_is_used_only_when_the_request_names_none(self):
        client = MusicAssistantClient(
            "http://ma/mcp/v1", "token", 5, default_player="Living Room"
        )
        client._resolved_default = "id-living-room"
        client._players = {"living room": "id-living-room", "kitchen": "id-kitchen"}
        client._tools = [
            {
                "name": "playback_play",
                "inputSchema": {
                    "type": "object",
                    "properties": {"player_id": {"type": "string"}, "query": {"type": "string"}},
                },
            },
            {
                "name": "library_search",
                "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}},
            },
        ]
        self.assertEqual(
            client._prepare_payload("playback_play", {"query": "jazz"})["player_id"],
            "id-living-room",
        )
        self.assertEqual(
            client._prepare_payload("playback_play", {"player_id": "Kitchen"})["player_id"],
            "id-kitchen",
        )
        self.assertEqual(
            client._prepare_payload("playback_play", {"player_id": "Balcony"})["player_id"],
            "Balcony",
        )
        self.assertNotIn("player_id", client._prepare_payload("library_search", {"query": "jazz"}))

    def test_nested_music_call_receives_the_default_player(self):
        client = MusicAssistantClient("http://ma/mcp/v1", "token", 5, default_player="Living Room")
        client._resolved_default = "id-living-room"
        client._tools = [
            {"name": "call_tool", "inputSchema": {"type": "object", "properties": {"name": {}, "arguments": {}}}}
        ]
        payload = client._prepare_payload(
            "call_tool", {"name": "playback_play", "arguments": {"query": "jazz"}}
        )
        self.assertEqual(payload["arguments"]["player_id"], "id-living-room")

    def test_radio_mix_stays_off_for_a_station_and_a_track(self):
        client = MusicAssistantClient("http://ma/mcp/v1", "token", 5)
        station = client._prepare_payload(
            "playback_play_media",
            {"queue_id": "speaker", "uri": "library://radio/3", "radio": True},
        )
        self.assertFalse(station["radio"])
        self.assertEqual(station["uri"], "library://radio/3")
        track = client._prepare_payload(
            "playback_play_media",
            {"queue_id": "speaker", "uri": "library://track/9", "radio_mode": True},
        )
        self.assertFalse(track["radio_mode"])
        self.assertEqual(track["uri"], "library://track/9")
        untouched = client._prepare_payload(
            "playback_play", {"player_id": "speaker", "query": "jazz"}
        )
        self.assertEqual(untouched["query"], "jazz")
        self.assertNotIn("radio", untouched)

    def test_enabled_radio_mix_still_plays_a_station_as_itself(self):
        client = MusicAssistantClient(
            "http://ma/mcp/v1", "token", 5, allow_radio_mix=True
        )
        station = client._prepare_payload(
            "playback_play_media",
            {"queue_id": "speaker", "uri": "library://radio/1", "radio": True},
        )
        self.assertFalse(station["radio"])
        mix = client._prepare_payload(
            "playback_play_media",
            {"queue_id": "speaker", "uri": "library://track/9", "radio": True},
        )
        self.assertTrue(mix["radio"])

    def test_disabled_radio_mix_rejects_a_mix_playlist(self):
        client = MusicAssistantClient("http://ma/mcp/v1", "token", 5)
        with self.assertRaises(RadioMixDisabled):
            client._prepare_payload(
                "playback_play_media",
                {"uri": "radio_playlist://playlist/library://track/9"},
            )

        def blocked(self, name, arguments):
            raise RadioMixDisabled()

        with patch.object(HomeAssistantClient, "_call_locked", blocked):
            status, output = client._call_locked("playback_play_media", "{}")
        self.assertEqual(status, 200)
        self.assertIn("Radio mix is disabled", output)

    def test_player_list_maps_names_to_ids(self):
        found = _player_index(
            '[{"name":"Living Room","player_id":"id-living-room"},'
            '{"name":"Album","id":"album-1"}]'
        )
        self.assertEqual(found["living room"], "id-living-room")
        self.assertNotIn("album", found)

    def test_router_keeps_each_tool_on_its_client(self):
        home = HomeAssistantClient("http://ha/api/mcp", "token", 5)
        music = MusicAssistantClient("http://ma/mcp/v1", "token", 5)
        home._tools = [{"name": "HassTurnOn", "inputSchema": {"type": "object"}}]
        music._tools = [{"name": "HassTurnOn", "inputSchema": {"type": "object"}}]
        router = ToolRouter([home, music])
        names = [tool["name"] for tool in router.function_tools()]
        self.assertEqual(names, ["HassTurnOn", "music_assistant__HassTurnOn"])
        music.called = None

        def record(name, arguments):
            music.called = (name, arguments)
            return "ok"

        music.call_tool = record
        self.assertEqual(router.call_tool("music_assistant__HassTurnOn", "{}"), "ok")
        self.assertEqual(music.called, ("HassTurnOn", "{}"))


class FavoriteRadioTests(unittest.TestCase):
    FAVORITES = json.dumps([
        {"uri": "library://radio/1", "name": "Jazz FM", "media_type": "radio"},
        {"uri": "library://radio/2", "name": "Radio Jazz FM", "media_type": "radio"},
        {"uri": "library://radio/3", "name": "Rock FM", "media_type": "radio"},
    ])

    def _client(self, favorites_only=True):
        client = MusicAssistantClient(
            "http://ma/mcp/v1",
            "token",
            5,
            default_player="Living Room",
            favorites_only=favorites_only,
        )
        client._tools = [
            {
                "name": "playback_play_media",
                "inputSchema": {
                    "type": "object",
                    "properties": {"queue_id": {}, "uri": {}, "radio": {}},
                },
            },
            {
                "name": "metadata_recommendation_items",
                "inputSchema": {
                    "type": "object",
                    "properties": {"provider": {}, "item_id": {}},
                },
            },
            {"name": "players_list_players", "inputSchema": {"type": "object"}},
        ]
        client._resolved_default = "id-living-room"
        client._players = {"living room": "id-living-room", "kitchen speaker": "id-kitchen"}
        client._players_at = time.monotonic()
        client.sent = []

        def send(name, payload):
            client.sent.append((name, payload))
            if name == "metadata_recommendation_items":
                return 200, self.FAVORITES
            return 200, "The tool finished without a message."

        client._send_locked = send
        return client

    def _plays(self, client):
        return [call for call in client.sent if call[0] == "playback_play_media"]

    def test_favorite_station_plays_on_the_named_player(self):
        client = self._client()
        output = client.call_tool(
            "play_favorite_radio", json.dumps({"name": "Radio Jazz FM", "player": "Kitchen Speaker"})
        )
        self.assertEqual(output, "Playing Jazz FM.")
        _, payload = self._plays(client)[0]
        self.assertEqual(payload["uri"], "library://radio/1")
        self.assertEqual(payload["queue_id"], "id-kitchen")
        self.assertFalse(payload["radio"])

    def test_default_player_is_used_when_none_is_named(self):
        client = self._client()
        client.call_tool("play_favorite_radio", json.dumps({"name": "rock fm", "player": ""}))
        self.assertEqual(self._plays(client)[0][1]["queue_id"], "id-living-room")

    def test_empty_name_lists_the_favorites_and_plays_nothing(self):
        client = self._client()
        output = client.call_tool("play_favorite_radio", json.dumps({"name": "", "player": ""}))
        self.assertIn("Favorite stations: Jazz FM, Radio Jazz FM, Rock FM", output)
        self.assertEqual(self._plays(client), [])

    def test_station_that_is_not_a_favorite_is_not_played(self):
        client = self._client()
        output = client.call_tool(
            "play_favorite_radio", json.dumps({"name": "Radio Paradise", "player": ""})
        )
        self.assertIn("not a favorite", output)
        self.assertEqual(self._plays(client), [])

    def test_streams_and_provider_stations_are_blocked(self):
        client = self._client()
        for uri in (
            "apple_music://radio/xyz",
            "favorite_radio://radio/jazz",
            "https://example.com/live.mp3",
            "tunein://radio/s123",
            "library://radio/99",
        ):
            output = client.call_tool(
                "playback_play_media", json.dumps({"queue_id": "", "uri": uri, "radio": False})
            )
            self.assertIn("Only favorite radio stations", output, uri)
        self.assertEqual(self._plays(client), [])

    def test_tracks_and_favorite_uris_still_play(self):
        client = self._client()
        client.call_tool(
            "playback_play_media",
            json.dumps({"queue_id": "", "uri": "apple_music://track/1", "radio": False}),
        )
        client.call_tool(
            "playback_play_media",
            json.dumps({"queue_id": "", "uri": "library://radio/3", "radio": False}),
        )
        self.assertEqual(len(self._plays(client)), 2)

    def test_the_switch_off_keeps_every_station_and_the_browse_tools(self):
        client = self._client(favorites_only=False)
        names = [tool["name"] for tool in client.function_tools()]
        self.assertIn("metadata_recommendation_items", names)
        self.assertNotIn("play_favorite_radio", names)
        client.call_tool(
            "playback_play_media",
            json.dumps({"queue_id": "", "uri": "tunein://radio/s123", "radio": False}),
        )
        self.assertEqual(len(self._plays(client)), 1)

    def test_switch_on_hides_browsing_and_offers_the_favorite_tool(self):
        names = [tool["name"] for tool in self._client().function_tools()]
        self.assertIn("play_favorite_radio", names)
        self.assertNotIn("metadata_recommendation_items", names)
        self.assertIn("playback_play_media", names)

    def test_station_and_player_names_match_loosely(self):
        stations = [("Jazz FM", "u1"), ("Rock FM", "u2"), ("RockPURE", "u3")]
        self.assertEqual(_match_station("Radio Jazz FM", stations), ("Jazz FM", "u1"))
        self.assertEqual(_match_station("rock f m", stations), ("Rock FM", "u2"))
        self.assertEqual(_match_station("rock pure", stations), ("RockPURE", "u3"))
        self.assertIsNone(_match_station("Classical", stations))
        players = {"living room": "w", "kitchen speaker": "g"}
        self.assertEqual(_closest_player("in the living room", players), "w")
        self.assertEqual(_closest_player("im Living Room", players), "w")
        self.assertEqual(_closest_player("Kitchen Speaker", players), "g")
        self.assertIsNone(_closest_player("Balcony", players))

    def test_default_setting_and_prompts_follow_the_switch(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test"}, clear=True):
            settings = Settings.from_env()
        self.assertTrue(settings.only_favorite_radio)
        on = backend_prompt(Settings(openai_api_key="test", enable_music_assistant=True))
        self.assertIn("play_favorite_radio", on)
        self.assertIn("Only stations saved as favorites", on)
        off = backend_prompt(
            Settings(
                openai_api_key="test",
                enable_music_assistant=True,
                only_favorite_radio=False,
            )
        )
        self.assertIn("metadata_recommendation_items", off)
        self.assertNotIn("play_favorite_radio", off)
        with patch.dict(
            os.environ, {"OPENAI_API_KEY": "test", "ONLY_FAVORITE_RADIO": "false"}, clear=True
        ):
            self.assertFalse(Settings.from_env().only_favorite_radio)

    def test_expired_session_reconnects_and_retries_favorite_radio(self):
        client = MusicAssistantClient(
            "http://ma/mcp/v1",
            "token",
            5,
            default_player="Living Room",
            favorites_only=True,
        )
        tools_body = json.dumps({
            "jsonrpc": "2.0",
            "id": 2,
            "result": {
                "tools": [
                    {
                        "name": "playback_play_media",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"queue_id": {}, "uri": {}, "radio": {}},
                        },
                    },
                    {
                        "name": "metadata_recommendation_items",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"provider": {}, "item_id": {}},
                        },
                    },
                ]
            },
        })
        client._session_id = "stale-session"
        client._tools = json.loads(tools_body)["result"]["tools"]
        client._resolved_default = "id-living-room"
        client._players = {"living room": "id-living-room"}
        client._players_at = time.monotonic()
        client._favorites = [("Jazz FM", "library://radio/1")]
        client._favorites_at = time.monotonic()

        seen = []

        def fake_post(url, token, body, timeout, session_id):
            req = json.loads(body)
            method = req.get("method")
            seen.append((method, session_id))
            if method == "initialize":
                return 200, {"mcp-session-id": "fresh-session"}, "{}"
            if method == "notifications/initialized":
                return 200, {}, ""
            if method == "tools/list":
                return 200, {}, tools_body
            if method == "tools/call":
                if session_id == "stale-session":
                    return 404, {}, "Session not found"
                return 200, {}, json.dumps({
                    "jsonrpc": "2.0",
                    "id": req["id"],
                    "result": {"content": [{"type": "text", "text": "ok"}]},
                })
            return 500, {}, ""

        with patch("live_voice_gateway.mcp_debug._post", side_effect=fake_post):
            output = client.call_tool(
                "play_favorite_radio", json.dumps({"name": "Jazz FM", "player": ""})
            )
        self.assertEqual(output, "Playing Jazz FM.")
        self.assertEqual(client._session_id, "fresh-session")
        self.assertIn(("tools/call", "stale-session"), seen)
        self.assertIn(("initialize", ""), seen)
        self.assertIn(("tools/call", "fresh-session"), seen)

    def test_failed_favorite_radio_clears_broken_session(self):
        client = self._client()
        client._session_id = "bad-session"

        def fail(name, payload):
            if name == "metadata_recommendation_items":
                return 200, self.FAVORITES
            return 500, "Music Assistant error: HTTP 500"

        client._send_locked = fail
        output = client.call_tool(
            "play_favorite_radio", json.dumps({"name": "Jazz FM", "player": ""})
        )
        self.assertEqual(output, "Music Assistant error: HTTP 500")
        self.assertEqual(client._session_id, "")
        self.assertEqual(client._tools, [])


class IntentClientTests(unittest.TestCase):
    def _client(self, results):
        client = HomeAssistantIntentClient("http://ha/api/mcp", "token", 5)
        client._tools = [{"name": "intent__HassTurnOn"}, {"name": "light__HassLightSet"}]
        client.sent = []

        def send(name, payload):
            client.sent.append((name, payload))
            return 200, results.pop(0)

        client._send_locked = send
        return client

    def test_room_is_moved_out_of_the_name_and_guesses_are_dropped(self):
        client = HomeAssistantIntentClient("http://ha/api/mcp", "token", 5)
        payload = client._prepare_payload(
            "intent__HassTurnOn",
            {"name": "the light in the kitchen", "area": "", "floor": "",
             "domain": ["light"], "device_class": ["switch"]},
        )
        self.assertEqual(payload, {"name": "light", "area": "kitchen", "domain": ["light"]})
        german = client._prepare_payload(
            "intent__HassTurnOn", {"name": "die Lampe im Flur", "area": ""}
        )
        self.assertEqual(german, {"name": "Lampe", "area": "Flur"})
        light = client._prepare_payload(
            "light__HassLightSet",
            {"name": "Light", "color": "white", "temperature": 2700, "brightness": 50},
        )
        self.assertEqual(light, {"name": "Light", "brightness": 50})
        cover = client._prepare_payload(
            "intent__HassTurnOn", {"name": "Window", "device_class": ["window"]}
        )
        self.assertEqual(cover["device_class"], ["window"])

    def test_wrong_domain_is_retried_without_another_model_round(self):
        miss = "Home Assistant error: Error calling tool: No entities matched"
        hit = (
            '{"response_type": "action_done", "data": {"success": '
            '[{"name": "Dining Table", "type": "entity"}], "failed": []}}'
        )
        client = self._client([miss, hit])
        status, output = client._call_locked(
            "intent__HassTurnOn", '{"name": "Dining Table", "domain": ["switch"]}'
        )
        self.assertEqual(output, "Done: Dining Table.")
        self.assertEqual(client.sent[1], ("intent__HassTurnOn", {"name": "Dining Table"}))

    def test_failed_entity_is_not_reported_as_success(self):
        mixed = (
            '{"response_type": "action_done", "data": {"success": '
            '[{"name": "Kitchen", "type": "area"}], "failed": '
            '[{"name": "Light", "type": "entity"}]}}'
        )
        hit = (
            '{"response_type": "action_done", "data": {"success": '
            '[{"name": "Light", "type": "entity"}], "failed": []}}'
        )
        client = self._client([mixed, hit])
        _, output = client._call_locked(
            "light__HassLightSet", '{"name": "Light", "area": "Kitchen", "brightness": 100}'
        )
        self.assertEqual(output, "Done: Light.")
        self.assertEqual(client.sent[1][0], "intent__HassTurnOn")

    def test_name_with_room_word_is_split_on_retry(self):
        miss = "Home Assistant error: No entities matched"
        miss_again = "Home Assistant error: No entities matched"
        hit = (
            '{"response_type": "action_done", "data": {"success": '
            '[{"name": "Blind", "type": "entity"}], "failed": []}}'
        )
        client = self._client([miss, miss_again, hit])
        _, output = client._call_locked(
            "intent__HassSetPosition", '{"name": "Blind Bedroom", "position": 50}'
        )
        self.assertEqual(output, "Done: Blind.")
        self.assertEqual(
            client.sent[1][1],
            {"name": "Blind", "area": "Bedroom", "position": 50},
        )

    def test_total_failure_tells_the_model_nothing_changed(self):
        miss = "Home Assistant error: No entities matched"
        client = self._client([miss] * 8)
        _, output = client._call_locked("intent__HassTurnOn", '{"name": "Unknown"}')
        self.assertTrue(output.startswith("Failed, nothing changed"))

    def test_default_allowlists_are_minimal_and_star_allows_all(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test"}, clear=True):
            settings = Settings.from_env()
        self.assertIn("intent__HassSetPosition", settings.mcp_tool_allowlist)
        self.assertNotIn("climate__HassClimateSetTemperature", settings.mcp_tool_allowlist)
        self.assertIn("todo__HassListAddItem", settings.mcp_tool_allowlist)
        self.assertIn("HassListAddItem", backend_prompt(settings))
        self.assertIn("answer with the new state", backend_prompt(settings))
        self.assertIn("players_list_players", settings.ma_tool_allowlist)
        self.assertNotIn("config_set_provider_value", settings.ma_tool_allowlist)
        with patch.dict(
            os.environ,
            {"OPENAI_API_KEY": "test", "MCP_TOOL_ALLOWLIST": "*", "MA_TOOL_ALLOWLIST": "a,b"},
            clear=True,
        ):
            settings = Settings.from_env()
        self.assertEqual(settings.mcp_tool_allowlist, ())
        self.assertEqual(settings.ma_tool_allowlist, ("a", "b"))


class InstructionTests(unittest.TestCase):
    def test_home_assistant_addon_uses_supervisor_token(self):
        with patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": "test",
                "HA_ACCESS_TOKEN": "",
                "HA_MCP_URL": "",
                "LANGUAGE": "",
                "ASSISTANT_NAME": "",
                "OPENAI_VOICE": "",
                "SUPERVISOR_TOKEN": "supervisor-test-token",
                "TIMEZONE": "",
            },
            clear=True,
        ):
            settings = Settings.from_env()
        self.assertEqual(settings.ha_access_token, "supervisor-test-token")
        self.assertEqual(settings.ha_mcp_url, "http://supervisor/core/api/mcp/assist")
        self.assertEqual(settings.web_search_idle_seconds, 45.0)
        self.assertEqual(settings.language, "de")
        self.assertEqual(settings.assistant_name, "Nabu")
        self.assertEqual(settings.voice, "juni")
        self.assertEqual(settings.timezone, "Europe/Berlin")
        self.assertIn("Speak in German.", settings.instructions)

    def test_addon_voice_label_becomes_openai_voice_name(self):
        self.assertEqual(_voice("vesper - English (British, masculine)"), "vesper")
        self.assertEqual(_voice(""), "marin")
        self.assertEqual(
            _api_name("gpt-5-nano - minimum budget", "gpt-5.4-nano"),
            "gpt-5-nano",
        )

    def test_home_assistant_mcp_api_selects_supervisor_path(self):
        self.assertEqual(
            _mcp_url("assist"), "http://supervisor/core/api/mcp/assist"
        )
        self.assertEqual(_mcp_url("all"), "http://supervisor/core/api/mcp")

    def test_home_location_is_one_entry(self):
        settings = Settings(
            openai_api_key="test",
            home_location="Berlin, example street 1, 52.52, 13.40",
            language="German",
            speaking_speed="slow",
        )
        text = build_instructions(settings)
        self.assertIn("Berlin, example street 1, 52.52, 13.40", text)
        self.assertIn("Never use it as a Home Assistant area", text)
        self.assertIn("Speak in German.", text)
        self.assertIn("relaxed pace", text)
        self.assertIn("Never claim a light", text)
        connected = build_instructions(settings, home_tools=True)
        self.assertIn("tool result confirms", connected)
        self.assertIn("only the new state", connected)
        self.assertNotIn("Do not say that", build_instructions(settings))
        self.assertNotIn("not connected", connected)
        self.assertIn(settings.web_search_instructions, text)

    def test_disabled_tools_omit_their_instructions(self):
        settings = Settings(
            openai_api_key="test",
            enable_web_search=False,
            enable_home_assistant=False,
            home_location="",
        )
        text = build_instructions(settings)
        self.assertNotIn("web search", text.lower())
        self.assertNotIn("smart-home", text.lower())
        self.assertNotIn("home location", text.lower())

    def test_backend_names_a_room_only_when_the_user_does(self):
        text = backend_prompt(Settings(openai_api_key="test"))
        self.assertIn("Do not call GetLiveContext", text)
        self.assertIn("Set area only when the user names a room", text)
        self.assertIn("Never set area or the device name from the home city", text)
        self.assertIn("the lamp by the sofa", text)

    def test_music_assistant_uses_localhost_and_its_own_token(self):
        with patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": "test",
                "HA_ACCESS_TOKEN": "",
                "SUPERVISOR_TOKEN": "supervisor-test-token",
                "ENABLE_MUSIC_ASSISTANT": "true",
                "MA_ACCESS_TOKEN": "music-token",
                "DEFAULT_MEDIA_PLAYER": "Living Room",
                "MA_MCP_URL": "http://127.0.0.1:8095/mcp/v1/",
            },
            clear=True,
        ):
            settings = Settings.from_env()
        self.assertEqual(settings.ma_mcp_url, "http://127.0.0.1:8095/mcp/v1")
        self.assertEqual(settings.ma_access_token, "music-token")
        self.assertEqual(settings.ha_access_token, "supervisor-test-token")
        self.assertEqual(settings.default_media_player, "Living Room")
        self.assertFalse(settings.enable_radio_mix)
        prompt = backend_prompt(settings)
        self.assertIn("default player (Living Room)", prompt)
        self.assertIn("favorite_radio", prompt)
        self.assertIn("Radio mix is disabled", prompt)
        self.assertIn("call one Music Assistant function", prompt)
        voice = build_instructions(settings, music_tools=True)
        self.assertIn("The default player is Living Room", voice)
        self.assertIn("Do not ask the user to say the word radio first", voice)
        mixed = backend_prompt(
            Settings(openai_api_key="test", enable_music_assistant=True, enable_radio_mix=True)
        )
        self.assertIn("similar songs", mixed)
        self.assertNotIn("Radio mix is disabled", mixed)

    def test_disabled_web_search_tells_the_backend_not_to_search(self):
        settings = Settings(openai_api_key="test", enable_web_search=False)
        text = backend_prompt(settings)
        self.assertIn("Web search is disabled", text)
        self.assertNotIn("Keep a web-search answer", text)


class IdleTests(unittest.TestCase):
    def _link(self, age, *, playing=False, tools=0, idle=12, searches=0, search_idle=45):
        link = type("Link", (), {})()
        link.opening = False
        link.tools_in_flight = tools
        link.last_activity = 100.0 - age
        link.settings = type(
            "Settings",
            (),
            {"idle_seconds": idle, "web_search_idle_seconds": search_idle},
        )()
        link.session = type(
            "Session", (), {"playing": playing, "web_searches": searches}
        )()
        return link

    def test_silence_closes_after_the_idle_window(self):
        self.assertFalse(conversation_is_idle(self._link(11), 100.0))
        self.assertTrue(conversation_is_idle(self._link(12), 100.0))

    def test_recent_playback_keeps_the_session(self):
        link = self._link(0.2, playing=True)
        self.assertFalse(conversation_is_idle(link, 100.0))
        self.assertTrue(link.session.playing)

    def test_finished_playback_starts_the_idle_clock(self):
        link = self._link(2, playing=True)
        self.assertFalse(conversation_is_idle(link, 100.0))
        self.assertFalse(link.session.playing)

    def test_a_running_tool_holds_the_session(self):
        self.assertFalse(conversation_is_idle(self._link(30, tools=1), 100.0))

    def test_web_search_uses_its_longer_timeout(self):
        during_search = self._link(8, idle=6, searches=1, search_idle=45)
        self.assertFalse(conversation_is_idle(during_search, 100.0))
        expired_search = self._link(45, idle=6, searches=1, search_idle=45)
        self.assertTrue(conversation_is_idle(expired_search, 100.0))

    def test_lingering_playback_does_not_hold_past_the_idle_window(self):
        link = self._link(12, playing=True)
        self.assertTrue(conversation_is_idle(link, 100.0))
        self.assertFalse(link.session.playing)

    def test_audio_frames_are_not_activity(self):
        self.assertFalse(counts_as_activity(LiveEffect(audio=b"\x00\x01")))
        self.assertTrue(counts_as_activity(LiveEffect(transcript=True)))
        self.assertTrue(counts_as_activity(LiveEffect(tool=True)))


class ParkedSessionTests(unittest.TestCase):
    def setUp(self):
        _parked.clear()

    def tearDown(self):
        _parked.clear()

    def test_reconnect_claims_the_same_session(self):
        link = LiveSession(voice="marin", instructions="Be brief.")
        parked = type("Link", (), {"session": link, "parked_at": 10.0})()
        _parked["192.0.2.52"] = parked
        claimed = take_parked("192.0.2.52", now=12.0)
        self.assertIs(claimed, parked)
        self.assertIsNone(claimed.parked_at)
        self.assertIsNone(take_parked("192.0.2.52", now=12.0))

    def test_claim_refuses_a_session_past_the_window(self):
        parked = type("Link", (), {"session": object(), "parked_at": 10.0})()
        _parked["192.0.2.52"] = parked
        self.assertIsNone(take_parked("192.0.2.52", now=10.0 + PARK_SECONDS + 0.1))
        self.assertIn("192.0.2.52", _parked)


class _InlineExecutor:
    """Runs submitted work at once, so a test can read the calls in order."""

    def submit(self, fn, *args):
        fn(*args)

    def shutdown(self, wait=False):
        return


class StatusTests(unittest.TestCase):
    CREDIT = {
        "type": "invalid_request_error",
        "code": "credit_balance_exhausted",
        "message": "You have no credits remaining.",
    }

    def reporter(self):
        status = StatusReporter("http://ha/api", "token")
        status._executor = _InlineExecutor()
        calls = []
        status._post = lambda path, body: calls.append((path, body)) or True
        return status, calls

    def test_exhausted_credit_is_classified(self):
        error = classify_error(self.CREDIT)
        self.assertEqual(error.state, CREDIT_EXHAUSTED)
        self.assertEqual(error.code, "credit_balance_exhausted")

    def test_other_errors_are_classified(self):
        self.assertEqual(classify_error({"code": "invalid_api_key"}).state, AUTH_ERROR)
        self.assertEqual(classify_error({"code": "rate_limit_exceeded"}).state, RATE_LIMITED)
        self.assertEqual(classify_error({"code": "boom"}).state, ERROR)
        self.assertEqual(classify_error("plain text").state, ERROR)

    def test_handshake_status_names_a_cause(self):
        self.assertEqual(classify_status(401).state, AUTH_ERROR)
        self.assertEqual(classify_status(429).state, RATE_LIMITED)
        self.assertIsNone(classify_status(500))

    def test_live_error_event_carries_the_error(self):
        session = LiveSession(voice="marin", instructions="x")
        effect = session.handle_server_event({"type": "error", "error": self.CREDIT})
        self.assertEqual(effect.error, self.CREDIT)
        self.assertIn("credit_balance_exhausted", effect.log)

    def test_rest_url_comes_from_a_custom_mcp_url(self):
        self.assertEqual(api_url_from(""), "http://supervisor/core/api")
        self.assertEqual(
            api_url_from("http://ha.local:8123/api/mcp/assist"), "http://ha.local:8123/api"
        )
        self.assertEqual(api_url_from("http://x/api/mcp", "http://y/api/"), "http://y/api")

    def test_exhausted_credit_sets_the_sensor_and_notifies_once(self):
        status, calls = self.reporter()
        status.start()
        status.session_opened()
        status.failed(classify_error(self.CREDIT))
        status.failed(classify_error(self.CREDIT))
        states = [body["state"] for path, body in calls if path.startswith("/states/")]
        self.assertEqual(states, ["ready", "active", "credit_exhausted"])
        created = [p for p, _ in calls if p.endswith("persistent_notification/create")]
        self.assertEqual(len(created), 1)
        sensor = [b for p, b in calls if p.startswith("/states/")][-1]
        self.assertEqual(sensor["attributes"]["last_error_code"], "credit_balance_exhausted")

    def test_error_stays_until_openai_answers_again(self):
        status, calls = self.reporter()
        status.start()
        status.failed(classify_error(self.CREDIT))
        status.session_closed()
        status.session_opened()
        self.assertEqual(status.state, CREDIT_EXHAUSTED)
        status.working()
        self.assertEqual(status.state, "active")
        dismissed = [p for p, _ in calls if p.endswith("persistent_notification/dismiss")]
        self.assertEqual(len(dismissed), 1)
        self.assertEqual(calls[-2][1]["attributes"]["last_error_code"], "credit_balance_exhausted")

    def test_other_errors_do_not_notify(self):
        status, calls = self.reporter()
        status.failed(classify_error({"code": "invalid_api_key"}))
        self.assertFalse([p for p, _ in calls if "persistent_notification" in p])

    def test_credit_is_a_known_phase(self):
        self.assertEqual(phase_message("credit"), {"type": "phase", "phase": "credit"})
        with self.assertRaises(ValueError):
            phase_message("unknown")

    def test_credit_phase_reaches_the_device_without_status_publishing(self):
        sent = []

        class Socket:
            async def send(self, text):
                sent.append(text)

        link = LiveLink(Socket(), {"output_rate": 24000}, Settings(openai_api_key="x"))
        link.device_up = True
        link.status = None
        effect = LiveEffect(error=self.CREDIT, log="live error")
        asyncio.run(_report_effect(link, effect))
        self.assertEqual(sent, ['{"type":"phase","phase":"credit"}'])

    def test_other_errors_do_not_show_the_credit_animation(self):
        sent = []

        class Socket:
            async def send(self, text):
                sent.append(text)

        link = LiveLink(Socket(), {"output_rate": 24000}, Settings(openai_api_key="x"))
        link.device_up = True
        link.status = None
        asyncio.run(_report_effect(link, LiveEffect(error={"code": "boom"})))
        self.assertEqual(sent, [])

    def test_disabled_reporter_does_nothing(self):
        status = StatusReporter("http://ha/api", "", enabled=True)
        self.assertFalse(status.enabled)
        status.start()
        status.failed(classify_error(self.CREDIT))
        self.assertEqual(status.state, CREDIT_EXHAUSTED)


if __name__ == "__main__":
    unittest.main()
