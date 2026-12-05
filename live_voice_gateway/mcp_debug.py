"""Local MCP clients for Home Assistant and Music Assistant.

The gateway calls these endpoints on the LAN. Private URLs and tokens are
never sent to OpenAI. Advertised tools are exposed as client-executed
functions on the Live session.
"""

import json
import logging
import re
import threading
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

_PLAYER_FIELDS = ("player_id", "player", "queue_id", "target_player")
_RADIO_FLAGS = ("radio", "radio_mode")
_RADIO_URI_KEYS = ("uri", "media", "media_id", "media_uri")
_STATION_SCHEMES = {"radiobrowser", "tunein", "siriusxm"}


class HomeAssistantClient:
    def __init__(
        self,
        url: str,
        token: str,
        timeout: float,
        allowlist: tuple[str, ...] = (),
        label: str = "Home Assistant",
    ):
        self.url = url
        self.token = token
        self.timeout = timeout
        self.label = label
        self.allowlist = {name.strip() for name in allowlist if name.strip()}
        self._session_id = ""
        self._tools: list[dict] = []
        self._lock = threading.Lock()
        self._rpc_id = 2

    def connect(self) -> bool:
        with self._lock:
            ready = self._connect_locked()
            if ready:
                self._after_connect_locked()
            return ready

    def function_tools(self) -> list[dict]:
        with self._lock:
            tools = list(self._tools)
        selected = []
        for tool in tools:
            name = str(tool.get("name") or "").strip()
            if not name or (self.allowlist and name not in self.allowlist):
                continue
            schema = tool.get("inputSchema") or {"type": "object", "properties": {}}
            description = str(tool.get("description") or tool.get("title") or name)
            selected.append(
                {
                    "type": "function",
                    "name": name,
                    "description": description,
                    "parameters": schema,
                }
            )
        return selected

    def call_tool(self, name: str, arguments: str) -> str:
        with self._lock:
            if self.allowlist and name not in self.allowlist:
                return f"Tool {name} is not allowed."
            if not self._tools:
                if not self._connect_locked():
                    return f"{self.label} is not connected."
                self._after_connect_locked()
            status, output = self._call_locked(name, arguments)
            if status != 200:
                self._session_id = ""
                self._tools = []
            return output

    def _connect_locked(self) -> bool:
        logger.info("%s MCP connect: %s", self.label, self.url)
        status, headers, body = _post(
            self.url, self.token, _initialize_body(), self.timeout, ""
        )
        logger.info("MCP initialize HTTP %s", status)
        if status != 200:
            _log_body("initialize", body)
            logger.warning("%s MCP is not usable", self.label)
            self._tools = []
            return False
        self._session_id = headers.get("mcp-session-id", "")
        if self._session_id:
            _post(
                self.url,
                self.token,
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                self.timeout,
                self._session_id,
            )
        status, _, body = _post(
            self.url, self.token, _tools_body(), self.timeout, self._session_id
        )
        logger.info("MCP tools/list HTTP %s", status)
        self._tools = _tool_defs(body)
        names = [str(tool.get("name") or "") for tool in self._tools]
        names = [name for name in names if name]
        if self.allowlist:
            names = [name for name in names if name in self.allowlist]
        if names:
            logger.info("%s MCP tools attached: %s", self.label, ", ".join(names))
            return True
        _log_body("tools/list", body)
        logger.warning("MCP tools/list returned no tool names")
        return False

    def _after_connect_locked(self) -> None:
        return

    def _call_locked(self, name: str, arguments: str) -> tuple[int, str]:
        payload = self._prepare_payload(name, _arguments_object(arguments))
        return self._send_locked(name, payload)

    def _send_locked(self, name: str, payload: dict) -> tuple[int, str]:
        self._rpc_id += 1
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": self._rpc_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": payload},
            }
        )
        status, _, response = _post(
            self.url, self.token, body, self.timeout, self._session_id
        )
        if status != 200:
            return status, f"{self.label} error: HTTP {status}"
        return status, _result_text(response, self.label)

    def _prepare_payload(self, name: str, payload: dict) -> dict:
        return payload

    def _schema_properties(self, name: str) -> dict:
        for tool in self._tools:
            if tool.get("name") != name:
                continue
            schema = tool.get("inputSchema") or {}
            props = schema.get("properties") or {}
            return props if isinstance(props, dict) else {}
        return {}


def _arguments_object(arguments: str) -> dict:
    try:
        payload = json.loads(arguments) if arguments else {}
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _initialize_body() -> str:
    return json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "live-voice-gateway", "version": "0.2.8"},
            },
        }
    )


def _tools_body() -> str:
    return json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})


def _post(
    url: str, token: str, body: str, timeout: float, session_id: str
) -> tuple[int, dict[str, str], str]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    request = urllib.request.Request(
        url, data=body.encode("utf-8"), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read(262144).decode("utf-8", "replace")
            return response.status, _header_map(response.headers), payload
    except urllib.error.HTTPError as exc:
        payload = exc.read(262144).decode("utf-8", "replace")
        return exc.code, _header_map(exc.headers), payload
    except Exception as exc:
        logger.warning("MCP request failed: %s", exc)
        return 0, {}, ""


def _header_map(headers) -> dict[str, str]:
    return {str(key).lower(): str(value) for key, value in headers.items()}


def _json_objects(body: str) -> list[dict]:
    found = []
    for line in body.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            line = line[5:].strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            found.append(payload)
    return found


def _tool_defs(body: str) -> list[dict]:
    tools: list[dict] = []
    for payload in _json_objects(body):
        for tool in (payload.get("result") or {}).get("tools") or []:
            if isinstance(tool, dict) and tool.get("name"):
                tools.append(tool)
    return tools


def _tool_names(body: str) -> list[str]:
    return [str(tool.get("name") or "") for tool in _tool_defs(body)]


def _result_text(body: str, label: str = "Home Assistant") -> str:
    payloads = _json_objects(body)
    if not payloads:
        compact = " ".join(body.split())
        return compact[:1000] or f"Empty {label} response"
    payload = payloads[-1]
    if payload.get("error"):
        error = payload["error"]
        message = error.get("message", error) if isinstance(error, dict) else error
        return f"{label} error: {message}"
    result = payload.get("result") or {}
    text = _content_text(result) or "The tool finished without a message."
    if result.get("isError"):
        return f"{label} error: {text}"
    if len(text) > 4000:
        text = text[:4000]
    return text


def _content_text(result: dict) -> str:
    parts = []
    for item in result.get("content") or []:
        if isinstance(item, dict) and item.get("text"):
            parts.append(str(item["text"]))
    return " ".join(parts).strip()


def _log_body(label: str, body: str) -> None:
    compact = " ".join(body.split())
    if len(compact) > 500:
        compact = compact[:500] + "..."
    logger.info("MCP %s response: %s", label, compact or "<empty>")


_DEVICE_TOOLS = {"HassTurnOn", "HassTurnOff", "HassSetPosition", "HassLightSet"}
_LOOKUP_TOOLS = {"GetLiveContext"}
_COVER_CLASSES = {
    "awning", "blind", "curtain", "damper", "door", "garage", "gate", "shade",
    "shutter", "window",
}
_ARTICLE = re.compile(r"^(?:der|die|das|den|dem|des|ein|eine|einen)\s+", re.IGNORECASE)
_IN_ROOM = re.compile(
    r"^(?P<name>.+?)\s+(?:in\s+der|in\s+dem|in\s+den|im)\s+(?P<area>.+)$",
    re.IGNORECASE,
)
_MAX_RETRIES = 4


class HomeAssistantIntentClient(HomeAssistantClient):
    """Home Assistant client that repairs common voice-model mistakes.

    A small backend model often puts the room in the device name, guesses a
    domain, or fills color fields nobody asked for. Home Assistant matches
    names exactly, so those calls fail. Fixing the arguments and retrying here
    takes milliseconds. Another model round would take seconds.
    """

    def _prepare_payload(self, name: str, payload: dict) -> dict:
        short = _short_name(name)
        if short not in _DEVICE_TOOLS and short not in _LOOKUP_TOOLS:
            return payload
        prepared = {key: value for key, value in payload.items() if not _blank(value)}
        spoken = str(prepared.get("name") or "").strip()
        if spoken:
            spoken = _ARTICLE.sub("", spoken).strip()
            area = str(prepared.get("area") or "").strip()
            match = _IN_ROOM.match(spoken)
            if match and (not area or area.casefold() == match["area"].strip().casefold()):
                spoken = match["name"].strip()
                prepared["area"] = match["area"].strip()
            prepared["name"] = spoken
        if short == "HassLightSet":
            prepared.pop("color", None)
            prepared.pop("temperature", None)
        if not _keeps_device_class(prepared):
            prepared.pop("device_class", None)
        return prepared

    def _call_locked(self, name: str, arguments: str) -> tuple[int, str]:
        payload = self._prepare_payload(name, _arguments_object(arguments))
        status, output = self._send_locked(name, payload)
        short = _short_name(name)
        if status != 200 or (short not in _DEVICE_TOOLS and short not in _LOOKUP_TOOLS):
            return status, output
        ok, names = _intent_outcome(output, self.label)
        tried = 0
        for retry_name, retry_payload in self._retries(name, payload):
            if ok or tried >= _MAX_RETRIES:
                break
            tried += 1
            logger.info("Home Assistant retry %s %s", retry_name, retry_payload)
            retry_status, retry_output = self._send_locked(retry_name, retry_payload)
            if retry_status != 200:
                return retry_status, retry_output
            ok, names = _intent_outcome(retry_output, self.label)
            output = retry_output
        if short in _LOOKUP_TOOLS:
            return status, output
        if ok:
            return status, f"Done: {', '.join(names)}." if names else "Done."
        return status, (
            f"Failed, nothing changed: {_short_failure(output)} "
            "Ask the user for the exact device name."
        )

    def _retries(self, name: str, payload: dict):
        """Looser versions of a failed call, cheapest and safest first."""
        short = _short_name(name)
        loose = dict(payload)
        loose.pop("domain", None)
        loose.pop("device_class", None)
        if loose != payload:
            yield name, loose
        spoken = str(loose.get("name") or "")
        words = spoken.split()
        if not loose.get("area") and len(words) > 1:
            # "Rolladen Kinderzimmer" can be name plus room, or room plus name.
            yield name, {**loose, "name": " ".join(words[:-1]), "area": words[-1]}
            yield name, {**loose, "name": words[-1], "area": " ".join(words[:-1])}
        if short == "HassLightSet" and loose.get("brightness") in (None, 100):
            turn_on = self._tool_named("HassTurnOn")
            if turn_on:
                base = {k: v for k, v in loose.items() if k in ("name", "area", "floor")}
                yield turn_on, base

    def _tool_named(self, short: str) -> str:
        for tool in self._tools:
            full = str(tool.get("name") or "")
            if _short_name(full) == short and (not self.allowlist or full in self.allowlist):
                return full
        return ""


def _short_name(name: str) -> str:
    return name.rsplit("__", 1)[-1]


def _blank(value) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _keeps_device_class(payload: dict) -> bool:
    classes = payload.get("device_class")
    if _blank(classes):
        return False
    values = classes if isinstance(classes, list) else [classes]
    return all(str(value).strip().casefold() in _COVER_CLASSES for value in values)


def _intent_outcome(output: str, label: str) -> tuple[bool, list[str]]:
    """Return whether the call worked and the names it changed."""
    if output.startswith(f"{label} error") or output.startswith("Error"):
        return False, []
    parsed = _decode_json(output)
    if not isinstance(parsed, dict):
        return True, []
    if parsed.get("response_type") == "error":
        return False, []
    data = parsed.get("data")
    if not isinstance(data, dict):
        return True, []
    failed = data.get("failed") or []
    success = [item for item in data.get("success") or [] if isinstance(item, dict)]
    entities = [str(item.get("name")) for item in success if item.get("type") == "entity"]
    names = entities or [str(item.get("name")) for item in success if item.get("name")]
    return bool(success) and not failed, names


def _short_failure(output: str) -> str:
    compact = " ".join(output.split())
    return compact[:200] if compact else "no matching device."


class RadioMixDisabled(Exception):
    """Raised when a call asks for a similar-tracks mix while that is off."""


class MusicAssistantClient(HomeAssistantClient):
    """Music Assistant MCP client that fills an optional default player."""

    def __init__(
        self,
        url: str,
        token: str,
        timeout: float,
        allowlist: tuple[str, ...] = (),
        default_player: str = "",
        allow_radio_mix: bool = False,
    ):
        super().__init__(url, token, timeout, allowlist, label="Music Assistant")
        self.default_player = default_player.strip()
        self.allow_radio_mix = allow_radio_mix
        self._players: dict[str, str] = {}
        self._resolved_default = self.default_player

    def _after_connect_locked(self) -> None:
        if self.default_player:
            self._load_players_locked()

    def _call_locked(self, name: str, arguments: str) -> tuple[int, str]:
        try:
            return super()._call_locked(name, arguments)
        except RadioMixDisabled:
            logger.info("Music Assistant radio mix blocked on %s", name)
            return 200, (
                "Radio mix is disabled. Play the station or item itself "
                "with radio set to false."
            )

    def _prepare_payload(self, name: str, payload: dict) -> dict:
        prepared = dict(payload)
        schema = self._schema_properties(name)
        if _targets_player(name, schema):
            return self._apply_radio_policy(name, self._fill_player(prepared, schema))
        if name != "call_tool":
            return self._apply_radio_policy(name, prepared)
        command = str(prepared.get("name") or prepared.get("command") or "")
        for key in ("arguments", "args"):
            inner = _object(prepared.get(key))
            if inner is None:
                continue
            if _targets_player(command, {}):
                inner = self._fill_player(inner, {})
            prepared[key] = self._apply_radio_policy(command, inner)
        return prepared

    def _apply_radio_policy(self, name: str, payload: dict) -> dict:
        if not _accepts_radio_flag(name):
            return payload
        adjusted = dict(payload)
        if not self.allow_radio_mix and _is_mix_uri(adjusted):
            raise RadioMixDisabled()
        if self.allow_radio_mix and not _is_station_target(adjusted):
            return adjusted
        changed = False
        for key in _RADIO_FLAGS:
            if adjusted.get(key) is True:
                adjusted[key] = False
                changed = True
        if changed:
            reason = "disabled" if not self.allow_radio_mix else "station"
            logger.info("Music Assistant radio mix cleared (%s) on %s", reason, name)
        return adjusted

    def _fill_player(self, payload: dict, schema: dict) -> dict:
        filled = dict(payload)
        provided = next(
            (key for key in _PLAYER_FIELDS if str(filled.get(key) or "").strip()),
            "",
        )
        if provided:
            filled[provided] = self._player_id(str(filled[provided]))
            return filled
        if not self._resolved_default:
            return filled
        targets = [key for key in _PLAYER_FIELDS if key in schema]
        filled[targets[0] if targets else "player_id"] = self._resolved_default
        logger.info("Music Assistant default player: %s", self._resolved_default)
        return filled

    def _player_id(self, spoken: str) -> str:
        return self._players.get(spoken.strip().casefold(), spoken.strip())

    def _load_players_locked(self) -> None:
        tool = _player_list_tool(self._tools, self.allowlist)
        if not tool:
            logger.info(
                "Music Assistant default player %s (no player list tool)",
                self.default_player,
            )
            return
        status, output = self._call_locked(tool, "{}")
        if status != 200:
            logger.warning("Music Assistant player list failed: %s", output)
            return
        self._players = _player_index(output)
        resolved = self._player_id(self.default_player)
        self._resolved_default = resolved
        if resolved == self.default_player and self.default_player.casefold() not in self._players:
            logger.warning(
                "Music Assistant has no player named %s; passing that text as the player",
                self.default_player,
            )
            return
        logger.info(
            "Music Assistant default player %s resolved to %s",
            self.default_player,
            resolved,
        )


class ToolRouter:
    """Send each model tool call to the MCP client that advertised it."""

    def __init__(self, clients: list[HomeAssistantClient]):
        self.clients = [client for client in clients if client is not None]
        self._routes: dict[str, tuple[HomeAssistantClient, str]] = {}
        self._counts: dict[str, int] = {}

    def function_tools(self) -> list[dict]:
        selected = []
        routes: dict[str, tuple[HomeAssistantClient, str]] = {}
        counts = {client.label: 0 for client in self.clients}
        used: set[str] = set()
        for client in self.clients:
            for tool in client.function_tools():
                original = str(tool.get("name") or "")
                exposed = original
                if exposed in used:
                    exposed = f"{_slug(client.label)}__{original}"
                    tool = {**tool, "name": exposed}
                used.add(exposed)
                routes[exposed] = (client, original)
                counts[client.label] = counts.get(client.label, 0) + 1
                selected.append(tool)
        self._routes = routes
        self._counts = counts
        return selected

    def count(self, label: str) -> int:
        return self._counts.get(label, 0)

    def call_tool(self, name: str, arguments: str) -> str:
        route = self._routes.get(name)
        if route is None:
            self.function_tools()
            route = self._routes.get(name)
        if route is None:
            return f"Tool {name} is not available."
        client, original = route
        return client.call_tool(original, arguments)


def _accepts_radio_flag(name: str) -> bool:
    lowered = name.lower()
    return "play_media" in lowered or "playback" in lowered


def _radio_uris(payload: dict) -> list[str]:
    found = []
    for key in _RADIO_URI_KEYS:
        value = payload.get(key)
        if isinstance(value, str):
            found.append(value)
        elif isinstance(value, list):
            found.extend(item for item in value if isinstance(item, str))
    return found


def _is_station_target(payload: dict) -> bool:
    if str(payload.get("media_type") or "").strip().casefold() == "radio":
        return True
    for value in _radio_uris(payload):
        text = value.strip().casefold()
        if "://radio/" in text or text.startswith("radio://"):
            return True
        scheme = text.split("://", 1)[0]
        if scheme in _STATION_SCHEMES:
            return True
    return False


def _is_mix_uri(payload: dict) -> bool:
    return any(
        value.strip().casefold().startswith("radio_playlist://") for value in _radio_uris(payload)
    )


def _targets_player(name: str, schema: dict) -> bool:
    if any(key in schema for key in _PLAYER_FIELDS):
        return True
    lowered = name.lower()
    if "list_player" in lowered or lowered in {"search_tools", "get_tool_schema", "call_tool"}:
        return False
    return any(part in lowered for part in ("playback", "queue", "volume", "player"))


def _player_list_tool(tools: list[dict], allowlist: set[str]) -> str:
    for tool in tools:
        name = str(tool.get("name") or "")
        lowered = name.lower()
        if allowlist and name not in allowlist:
            continue
        if lowered in {"players_list_players", "list_players"} or lowered.endswith("list_players"):
            return name
    return ""


def _player_index(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    parsed = _decode_json(text)
    if parsed is not None:
        _collect_players(parsed, found)
    return found


def _collect_players(value, found: dict[str, str]) -> None:
    if isinstance(value, dict):
        player_id = value.get("player_id")
        name = next(
            (
                str(value[key]).strip()
                for key in ("name", "display_name", "player_name")
                if isinstance(value.get(key), str) and str(value.get(key)).strip()
            ),
            "",
        )
        if isinstance(player_id, str) and player_id.strip() and name:
            found[name.casefold()] = player_id.strip()
            found[player_id.strip().casefold()] = player_id.strip()
        for child in value.values():
            _collect_players(child, found)
        return
    if isinstance(value, list):
        for child in value:
            _collect_players(child, found)


def _decode_json(text: str):
    stripped = text.strip()
    if not stripped or stripped[0] not in "[{":
        return None
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return None


def _object(value) -> dict | None:
    if isinstance(value, dict):
        return dict(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return None
    return dict(parsed) if isinstance(parsed, dict) else None


def _slug(label: str) -> str:
    return "_".join(label.lower().split())
