"""Environment configuration for the local gateway.

The same names are what a Home Assistant app options page should map into
the process environment. Tool flags are loaded now; web search and Home
Assistant calls use them when those features run.
"""

import os
from dataclasses import dataclass

import dotenv

from live_voice_gateway.ha_status import DEFAULT_API_URL, api_url_from

DEFAULT_EXPRESSION = "Warm, friendly, and natural."
DEFAULT_REPLY = (
    "Keep answers short and natural. Usually use one or two sentences. "
    "Do not use markdown, URLs, or entity IDs."
)
DEFAULT_SMART_HOME = (
    "Hand a device request to the backend as soon as it is clear. Forward the "
    "user's words without adding or removing a room, place, or device name. "
    "Do not ask which device they mean before the backend answers. If the "
    "result lists several matches, ask one short question."
)
DEFAULT_WEB_SEARCH = (
    "Ask the backend for current facts such as weather, news, opening hours, "
    "and prices. If you already know the answer, say it directly. Speak the "
    "backend's result. Do not pretend to look something up."
)
DEFAULT_BACKEND = (
    "For a device request, call the one control function that performs the "
    "action, in the same step. Do not call GetLiveContext or any lookup first, "
    "except for a relative change such as brighter or darker. "
    "Drop articles (for example the, a, der, die, das) and "
    "the verb. Do not translate the remaining name. Set area only when the "
    "user names a room, such as 'in the bedroom', and pass that room "
    "unchanged. Never set area or the device name from the home city, "
    "timezone, or weather location. If the user describes a kind of device at "
    "a spot, such as 'the lamp by the sofa', pass the spot as the device name and "
    "the kind as the domain. If several devices match, return that list and "
    "do not guess. Use web search only for current external facts such as "
    "weather, news, opening hours, and prices. Never use web search for a "
    "device request or for an answer you already know."
)
TIMER_VOICE_RULES = (
    "Hand a request to set, check, or cancel a timer or an alarm clock "
    "to the backend right away, in the user's words. Stop timer, timer off, "
    "alarm off, and cancel are cancel requests, in any language. Say a timer or "
    "alarm is set or cancelled only after the tool result confirms it, and "
    "say the time the result names."
)
TIMER_BACKEND_RULES = (
    "Timer and alarm rules. For any timer or alarm clock request call "
    "set_timer, set_alarm, cancel_timer, or timer_status in the same step, "
    "and never a Home Assistant function. A length such as 5 minutes is "
    "set_timer: give hours, minutes, and seconds, using only what the user "
    "said. A clock time such as 17:32 is set_alarm: give a 24-hour hour and "
    "minute. Use an afternoon or evening hour only when the user says so, "
    "otherwise use the hour as said. Give a name only if the user gave one. "
    "Stop timer, timer off, alarm off, and cancel are cancel_timer: pass kind "
    "timer or alarm when the user says timer or alarm, and a name only when "
    "the user names it. Return a short confirmation."
)
DEFAULT_BACKEND_MODEL = "gpt-5.4-nano"
# Always appended to the backend prompt, so an older saved add-on option cannot
# hide it. The gateway also repairs these mistakes in the tool arguments.
HOME_RULES = (
    "Device rules. Make one control call and do not ask the user first. "
    "On or off: HassTurnOn or HassTurnOff, never HassLightSet. Dimming to a "
    "percent: HassLightSet with brightness only. Never set color or "
    "temperature. For brighter or darker, call GetLiveContext once for that "
    "light, then HassLightSet with the current brightness plus or minus 20. "
    "A blind, shutter, or window: open is HassTurnOn, close is HassTurnOff, "
    "and a percent is HassSetPosition with position. Leave domain and "
    "device_class empty unless the user names the kind of device. A phrase "
    "such as 'the light in the kitchen' is name light and area kitchen. Never put "
    "the room in the name. If a call fails, retry once with other values "
    "before you report a problem. After a success, answer with the new state "
    "only, such as 'light off' or 'cucumber on the list'. "
    "Shopping or to-do list: for 'add milk to the shopping list' or "
    "'shopping list: bread' call HassListAddItem with item milk and name "
    "shopping list. To remove or tick off an item, call HassListCompleteItem. "
    "To read a list, call get_items. Never use a light or switch tool for a list."
)
# Used when the allow-list option is empty. A short tool list keeps the backend
# model fast and stops it from picking the wrong function. "*" allows all.
DEFAULT_HA_TOOLS = (
    "intent__HassTurnOn",
    "intent__HassTurnOff",
    "intent__HassSetPosition",
    "light__HassLightSet",
    "homeassistant__GetLiveContext",
    "todo__HassListAddItem",
    "todo__HassListCompleteItem",
    "todo__get_items",
)
DEFAULT_MA_TOOLS = (
    "players_list_players",
    "playback_play_media",
    "playback_pause",
    "playback_resume",
    "playback_stop",
    "playback_next_track",
    "playback_previous_track",
    "volume_volume_set",
    "volume_volume_up",
    "volume_volume_down",
    "metadata_recommendation_items",
    "library_list_library_radio",
    "library_search_tracks",
    "library_search_albums",
    "library_search_artists",
    "library_list_library_playlists",
)
DEFAULT_MCP_BASE_URL = "http://supervisor/core/api/mcp"
DEFAULT_MA_MCP_URL = "http://127.0.0.1:8095/mcp/v1"

_SPEEDS = {
    "slow": "Speak at a relaxed pace.",
    "normal": "Speak at a natural conversational pace.",
    "fast": "Speak a little faster than usual, while staying clear.",
}

_LANGUAGES = {
    "de": "German",
    "en": "English",
    "es": "Spanish",
    "fr": "French",
    "hi": "Hindi",
    "ja": "Japanese",
    "ko": "Korean",
    "nl": "Dutch",
    "pt": "Portuguese",
}


@dataclass(frozen=True)
class Settings:
    openai_api_key: str
    live_url: str = "wss://api.openai.com/v1/live/sessions"
    host: str = "0.0.0.0"
    port: int = 8080
    voice: str = "juni"
    instructions: str = ""
    idle_seconds: float = 12.0
    web_search_idle_seconds: float = 45.0
    reconnect_grace_seconds: float = 8.0
    assistant_name: str = "Nabu"
    language: str = "de"
    expression: str = DEFAULT_EXPRESSION
    speaking_speed: str = "normal"
    home_location: str = ""
    timezone: str = "Europe/Berlin"
    unit_system: str = "metric"
    reply_instructions: str = DEFAULT_REPLY
    smart_home_instructions: str = DEFAULT_SMART_HOME
    web_search_instructions: str = DEFAULT_WEB_SEARCH
    extra_instructions: str = ""
    enable_web_search: bool = True
    backend_model: str = DEFAULT_BACKEND_MODEL
    backend_instructions: str = DEFAULT_BACKEND
    web_search_max_sentences: int = 2
    enable_home_assistant: bool = True
    ha_mcp_url: str = f"{DEFAULT_MCP_BASE_URL}/assist"
    ha_access_token: str = ""
    mcp_tool_allowlist: tuple[str, ...] = ()
    tool_timeout_seconds: float = 20.0
    publish_status: bool = True
    ha_api_url: str = DEFAULT_API_URL
    enable_music_assistant: bool = False
    ma_mcp_url: str = DEFAULT_MA_MCP_URL
    ma_access_token: str = ""
    default_media_player: str = ""
    ma_tool_allowlist: tuple[str, ...] = ()
    enable_radio_mix: bool = False
    only_favorite_radio: bool = True
    log_transcripts: bool = True
    log_tool_calls: bool = True
    enable_timers: bool = True
    timer_ring_seconds: float = 30.0

    @classmethod
    def from_env(cls) -> "Settings":
        root = os.path.dirname(os.path.dirname(__file__))
        dotenv.load_dotenv(os.path.join(root, ".env"))
        dotenv.load_dotenv()
        api_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise ValueError("OPENAI_API_KEY is required")
        extra = _text("EXTRA_INSTRUCTIONS")
        legacy = _text("INSTRUCTIONS")
        settings = cls(
            openai_api_key=api_key,
            live_url=_text("LIVE_URL") or "wss://api.openai.com/v1/live/sessions",
            host=_text("WEBSOCKET_HOST") or "0.0.0.0",
            port=_int("WEBSOCKET_PORT", 8080, minimum=1, maximum=65535),
            voice=_api_name(_text("OPENAI_VOICE"), "juni"),
            idle_seconds=_float_alias(
                ("CONVERSATION_IDLE_TIMEOUT", "IDLE_SECONDS"),
                12.0,
                minimum=2.0,
                maximum=120.0,
            ),
            web_search_idle_seconds=_float(
                "WEB_SEARCH_IDLE_TIMEOUT", 45.0, minimum=2.0, maximum=180.0
            ),
            reconnect_grace_seconds=_float(
                "RECONNECT_GRACE_SECONDS", 8.0, minimum=1.0, maximum=60.0
            ),
            assistant_name=_text("ASSISTANT_NAME") or "Nabu",
            language=_text("LANGUAGE") or "de",
            expression=_text("EXPRESSION") or DEFAULT_EXPRESSION,
            speaking_speed=_text("SPEAKING_SPEED") or "normal",
            home_location=_text("HOME_LOCATION"),
            timezone=_text("TIMEZONE") or "Europe/Berlin",
            unit_system=_text("UNIT_SYSTEM") or "metric",
            reply_instructions=_text("REPLY_INSTRUCTIONS") or DEFAULT_REPLY,
            smart_home_instructions=_text("SMART_HOME_INSTRUCTIONS") or DEFAULT_SMART_HOME,
            web_search_instructions=_text("WEB_SEARCH_INSTRUCTIONS") or DEFAULT_WEB_SEARCH,
            extra_instructions=extra or legacy,
            enable_web_search=_bool("ENABLE_WEB_SEARCH", True),
            backend_model=_api_name(
                _text("BACKEND_MODEL") or _text("WEB_SEARCH_MODEL"),
                DEFAULT_BACKEND_MODEL,
            ),
            backend_instructions=_text("BACKEND_INSTRUCTIONS") or DEFAULT_BACKEND,
            web_search_max_sentences=_int(
                "WEB_SEARCH_MAX_SENTENCES", 2, minimum=1, maximum=5
            ),
            enable_home_assistant=_bool("ENABLE_HOME_ASSISTANT", True),
            ha_mcp_url=_url(_text("HA_MCP_URL") or _mcp_url(_text("HA_MCP_API"))),
            ha_access_token=(
                _text("HA_ACCESS_TOKEN") or _text("SUPERVISOR_TOKEN")
            ),
            mcp_tool_allowlist=_allowlist("MCP_TOOL_ALLOWLIST", DEFAULT_HA_TOOLS),
            tool_timeout_seconds=_float_alias(
                ("MCP_REQUEST_TIMEOUT", "TOOL_TIMEOUT_SECONDS"),
                20.0,
                minimum=1.0,
                maximum=120.0,
            ),
            publish_status=_bool("PUBLISH_STATUS", True),
            ha_api_url=api_url_from(_text("HA_MCP_URL"), _text("HA_API_URL")),
            enable_music_assistant=_bool("ENABLE_MUSIC_ASSISTANT", False),
            ma_mcp_url=_url(_text("MA_MCP_URL") or DEFAULT_MA_MCP_URL),
            ma_access_token=_text("MA_ACCESS_TOKEN"),
            default_media_player=_text("DEFAULT_MEDIA_PLAYER"),
            ma_tool_allowlist=_allowlist("MA_TOOL_ALLOWLIST", DEFAULT_MA_TOOLS),
            enable_radio_mix=_bool("ENABLE_RADIO_MIX", False),
            only_favorite_radio=_bool("ONLY_FAVORITE_RADIO", True),
            log_transcripts=_bool("LOG_TRANSCRIPTS", True),
            log_tool_calls=_bool("LOG_TOOL_CALLS", True),
            enable_timers=_bool("ENABLE_TIMERS", True),
            timer_ring_seconds=_float(
                "TIMER_RING_SECONDS", 30.0, minimum=1.0, maximum=600.0
            ),
        )
        return cls(**{**settings.__dict__, "instructions": build_instructions(settings)})


def build_instructions(
    settings: Settings,
    *,
    home_tools: bool = False,
    music_tools: bool = False,
    timer_tools: bool = False,
) -> str:
    """Join the preference fields into the single prompt gpt-live-1 accepts."""
    lines = [f"You are {settings.assistant_name}, a voice assistant."]
    if settings.language:
        language = _LANGUAGES.get(settings.language.lower(), settings.language)
        lines.append(f"Speak in {language}.")
    if settings.expression:
        lines.append(f"Expression: {settings.expression}")
    speed = settings.speaking_speed.strip().lower()
    lines.append(_SPEEDS.get(speed, f"Speaking pace: {settings.speaking_speed.strip()}"))
    if settings.home_location:
        lines.append(
            "The user's home location is: "
            f"{settings.home_location}. Use it only for local questions such as "
            "weather and nearby places. Never use it as a Home Assistant area, "
            "room, or device name. Do not repeat the full location unless the "
            "user asks."
        )
    if settings.timezone:
        lines.append(f"Timezone: {settings.timezone}.")
    if settings.unit_system:
        lines.append(f"Use {settings.unit_system} units.")
    if settings.reply_instructions:
        lines.append(settings.reply_instructions)
    if settings.enable_home_assistant and settings.smart_home_instructions:
        lines.append(settings.smart_home_instructions)
        if home_tools:
            lines.append(
                "Say a device changed only after the tool result confirms it. "
                "Then confirm only the new state in two to four words, in the "
                "user's language, such as 'the light is off' or 'cucumber is on "
                "the shopping list'. Do not say that you did it, and do not "
                "repeat the room or device name unless the user needs it."
            )
        else:
            lines.append(
                "Home Assistant tools are not connected. If asked to control a "
                "device, say that you cannot do that yet. Never claim a light, "
                "switch, or other device changed."
            )
    if settings.enable_music_assistant:
        player = settings.default_media_player
        if music_tools and player:
            lines.append(
                "Hand a music or playback request to the backend immediately. "
                f"The default player is {player}. Do not ask which player "
                "unless the result lists several matches. A station name is a "
                "playback request. Hand that name to the backend. Do not ask "
                "the user to say the word radio first."
            )
        elif music_tools:
            lines.append(
                "Hand a music or playback request to the backend immediately. "
                "No default player is configured. If the user names no player, "
                "ask which one. A station name is a playback request. Hand "
                "that name to the backend. Do not ask the user to say the "
                "word radio first."
            )
        else:
            lines.append(
                "Music Assistant is not connected. If asked to play music, say "
                "that you cannot do that yet."
            )
        if music_tools:
            lines.append(
                "When the user names a speaker or room for music, such as "
                "'on the kitchen speaker', include that name in the request you "
                "hand over."
            )
            if settings.only_favorite_radio:
                lines.append(
                    "Radio means a favorite station only. 'Play radio' with no "
                    "station name goes to the backend, which lists the favorites."
                )
    if timer_tools:
        lines.append(TIMER_VOICE_RULES)
    if settings.enable_web_search and settings.web_search_instructions:
        lines.append(settings.web_search_instructions)
    if settings.extra_instructions:
        lines.append(settings.extra_instructions)
    return "\n".join(lines)


def backend_prompt(settings: Settings) -> str:
    """Instructions for the delegated Responses model. Editable from config."""
    lines = []
    if settings.backend_instructions:
        lines.append(settings.backend_instructions)
    if settings.enable_home_assistant:
        lines.append(HOME_RULES)
    if settings.enable_timers:
        lines.append(TIMER_BACKEND_RULES)
    if settings.enable_web_search:
        lines.append(
            "Keep a web-search answer to "
            f"{settings.web_search_max_sentences} sentences."
        )
    else:
        lines.append(
            "Web search is disabled. Do not call it. Use Home Assistant "
            "functions for device requests."
        )
    if settings.enable_music_assistant:
        player = settings.default_media_player or "none"
        lines.append(
            "For pause, next, previous, stop, volume, or a track, album, "
            "artist, or playlist, call one Music Assistant function in the "
            "same step. Do not use a Home Assistant turn-on tool or web "
            "search. "
            f"Leave player fields empty to use the default player ({player}). "
            "If the user names a player or room, pass that name unchanged and "
            "do not substitute the default. Do not translate titles, artists, "
            "or playlists. Return a short confirmation without ids or JSON. "
            f"{_station_rules(settings)}"
        )
        if settings.enable_radio_mix:
            lines.append(
                "Set radio or radio_mode to true only when the user asks for "
                "similar songs or a mix from a track, album, or artist. For a "
                "radio station, always set radio and radio_mode to false."
            )
        else:
            lines.append(
                "Radio mix is disabled. Set radio and radio_mode to false on "
                "every playback call. Do not play a radio_playlist uri. If "
                "the user asks for similar songs or a mix, say that radio mix "
                "is turned off and play the named item itself."
            )
    return " ".join(lines)


def _station_rules(settings: Settings) -> str:
    if settings.only_favorite_radio:
        return (
            "Radio rule. Only stations saved as favorites in Music Assistant "
            "may be played, never a stream or a station from Apple Music or "
            "another provider. For a station name, with or without the word "
            "Radio, such as Jazz FM or Radio Jazz FM, call play_favorite_radio with "
            "name set to the station, and set player only when the user names "
            "one. For 'play radio' with no name, call play_favorite_radio "
            "with an empty name, then ask which of the listed stations. If it "
            "says the station is not a favorite, tell the user that and stop. "
            "Never search tracks or albums for a station, never build a uri "
            "yourself, and never call playback_play_media for a station."
        )
    return (
        "A named station such as Jazz FM or Rock FM is a radio station, "
        "not a song. Resolve it with metadata_recommendation_items using "
        "provider recommendations and item_id favorite_radio. Match the "
        "spoken name while ignoring spaces and case, then play that uri "
        "with playback_play_media. Never invent a spotify or apple music "
        "uri for a station."
    )


def _text(name: str) -> str:
    return os.environ.get(name, "").strip()


def _voice(value: str) -> str:
    """Accept a descriptive add-on label while sending only the API name."""
    return _api_name(value, "marin")


def _api_name(value: str, default: str) -> str:
    """Keep the API identifier from a dropdown label such as 'name - detail'."""
    return value.split(maxsplit=1)[0] if value else default


def _mcp_url(api: str) -> str:
    """Select the Supervisor MCP endpoint exposed by Home Assistant."""
    if api.strip().lower() == "all":
        return DEFAULT_MCP_BASE_URL
    return f"{DEFAULT_MCP_BASE_URL}/assist"


def _url(value: str) -> str:
    return value.strip().rstrip("/")


def _csv(name: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in os.environ.get(name, "").split(",") if part.strip())


def _allowlist(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """Empty means the built-in minimal list. A single * means every tool."""
    names = _csv(name)
    if not names:
        return default
    if "*" in names:
        return ()
    return names


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int, *, minimum: int, maximum: int) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def _float_alias(
    names: tuple[str, ...], default: float, *, minimum: float, maximum: float
) -> float:
    for name in names:
        raw = os.environ.get(name)
        if raw is not None and raw.strip():
            return _float(name, default, minimum=minimum, maximum=maximum)
    return default


def _float(name: str, default: float, *, minimum: float, maximum: float) -> float:
    try:
        value = float(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))
