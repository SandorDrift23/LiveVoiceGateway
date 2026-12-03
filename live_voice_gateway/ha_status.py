"""Publish the gateway state to Home Assistant.

A sensor shows whether the OpenAI side works. When the OpenAI credit is used
up, the sensor changes and one persistent notification is created, so the
reason is visible in Home Assistant and not only in the add-on log.

The state is written over the Home Assistant REST API with the supervisor
token the add-on already has. The sensor has no unique id, so it is not in
the entity registry, and it is written again after a Home Assistant restart
at the next state change of the gateway.
"""

import json
import logging
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

logger = logging.getLogger(__name__)

ENTITY_ID = "sensor.live_voice_gateway_status"
NOTIFICATION_ID = "live_voice_gateway_credit"
DEFAULT_API_URL = "http://supervisor/core/api"

READY = "ready"
ACTIVE = "active"
CREDIT_EXHAUSTED = "credit_exhausted"
AUTH_ERROR = "auth_error"
RATE_LIMITED = "rate_limited"
ERROR = "error"
ERROR_STATES = frozenset({CREDIT_EXHAUSTED, AUTH_ERROR, RATE_LIMITED, ERROR})

_ICONS = {
    READY: "mdi:microphone-outline",
    ACTIVE: "mdi:microphone-message",
    CREDIT_EXHAUSTED: "mdi:cash-remove",
    AUTH_ERROR: "mdi:key-alert",
    RATE_LIMITED: "mdi:speedometer",
    ERROR: "mdi:alert-circle",
}

_CREDIT_CODES = {"credit_balance_exhausted", "insufficient_quota", "billing_hard_limit_reached"}
_AUTH_CODES = {"invalid_api_key", "invalid_authentication", "incorrect_api_key"}
_RATE_CODES = {"rate_limit_exceeded", "rate_limit_error"}


@dataclass(frozen=True)
class LiveError:
    state: str
    code: str
    message: str


def classify_error(error) -> LiveError:
    """Map the ``error`` object of a Live ``error`` event to a sensor state."""
    if isinstance(error, dict):
        code = str(error.get("code") or "").strip()
        kind = str(error.get("type") or "").strip()
        message = str(error.get("message") or "").strip()
    else:
        code, kind, message = "", "", str(error or "").strip()
    lowered = f"{code} {kind} {message}".lower()
    if code in _CREDIT_CODES or "no credits remaining" in lowered or "exceeded your current quota" in lowered:
        state = CREDIT_EXHAUSTED
    elif code in _AUTH_CODES or kind == "authentication_error":
        state = AUTH_ERROR
    elif code in _RATE_CODES or kind == "rate_limit_error":
        state = RATE_LIMITED
    else:
        state = ERROR
    return LiveError(state=state, code=code or kind or "unknown", message=message)


def classify_status(status_code: int) -> LiveError | None:
    """Map a failed WebSocket handshake to a sensor state, if it names a cause."""
    if status_code in (401, 403):
        return LiveError(AUTH_ERROR, f"http_{status_code}", "OpenAI rejected the API key.")
    if status_code == 429:
        return LiveError(
            RATE_LIMITED,
            "http_429",
            "OpenAI refused the connection: rate limit or no credit left.",
        )
    return None


def api_url_from(mcp_url: str, explicit: str = "") -> str:
    """REST base URL: explicit value, else derived from a custom MCP URL."""
    if explicit.strip():
        return explicit.strip().rstrip("/")
    match = re.match(r"^(.*?/api)/mcp(?:/.*)?$", mcp_url.strip())
    if match:
        return match.group(1)
    return DEFAULT_API_URL


class StatusReporter:
    """Keeps the sensor and the credit notification in step with the gateway.

    Methods are safe to call from the event loop: the HTTP work runs on one
    worker thread, so updates arrive in order and never block audio.
    """

    def __init__(self, api_url: str, token: str, timeout: float = 5.0, enabled: bool = True):
        self.api_url = api_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self.enabled = bool(enabled and token)
        self.state = ""
        self.last_error: LiveError | None = None
        self.last_error_at = ""
        self._notified = False
        self._published: tuple | None = None
        self._failed_once = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ha-status")

    # -- state changes, called from the gateway -------------------------

    def start(self) -> None:
        self._change(READY)

    def session_opened(self) -> None:
        if self.state not in ERROR_STATES:
            self._change(ACTIVE)

    def session_closed(self) -> None:
        if self.state not in ERROR_STATES:
            self._change(READY)

    def working(self) -> None:
        """OpenAI answered with real audio or text, so an earlier error is over."""
        if self.state in ERROR_STATES:
            self._change(ACTIVE)

    def failed(self, error: LiveError) -> None:
        self.last_error = error
        self.last_error_at = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        self._change(error.state)

    # -- internals -------------------------------------------------------

    def _change(self, state: str) -> None:
        self.state = state
        if not self.enabled:
            return
        notify = state == CREDIT_EXHAUSTED and not self._notified
        dismiss = state not in ERROR_STATES and self._notified
        if notify:
            self._notified = True
        if dismiss:
            self._notified = False
        self._submit(state, notify, dismiss)

    def _submit(self, state: str, notify: bool, dismiss: bool) -> None:
        snapshot = (state, self.last_error, self.last_error_at)
        try:
            self._executor.submit(self._publish, snapshot, notify, dismiss)
        except RuntimeError:
            return

    def _publish(self, snapshot: tuple, notify: bool, dismiss: bool) -> None:
        state, error, error_at = snapshot
        if snapshot != self._published:
            body = {"state": state, "attributes": _attributes(state, error, error_at)}
            if self._post("/states/" + ENTITY_ID, body):
                self._published = snapshot
        if notify:
            self._post(
                "/services/persistent_notification/create",
                {
                    "notification_id": NOTIFICATION_ID,
                    "title": "Live Voice Gateway: OpenAI credit used up",
                    "message": (
                        "The voice assistant stopped working because the OpenAI "
                        "account has no credit left. Add credit at "
                        "https://platform.openai.com/settings/organization/billing/ "
                        "and the assistant will work again. "
                        "This notice disappears after the next successful answer."
                    ),
                },
            )
        if dismiss:
            self._post(
                "/services/persistent_notification/dismiss",
                {"notification_id": NOTIFICATION_ID},
            )

    def _post(self, path: str, body: dict) -> bool:
        request = urllib.request.Request(
            self.api_url + path,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                response.read(4096)
            self._failed_once = False
            return True
        except urllib.error.HTTPError as exc:
            self._log_failure(f"HTTP {exc.code} for {path}")
        except Exception as exc:
            self._log_failure(f"{exc} for {path}")
        return False

    def _log_failure(self, reason: str) -> None:
        # One warning per outage, so a stopped Home Assistant does not flood the log.
        if not self._failed_once:
            logger.warning("Could not publish status to Home Assistant: %s", reason)
        self._failed_once = True

    def close(self) -> None:
        self._executor.shutdown(wait=False)


def _attributes(state: str, error: LiveError | None, error_at: str) -> dict:
    attributes = {
        "friendly_name": "Live Voice Gateway status",
        "icon": _ICONS.get(state, "mdi:microphone-outline"),
        "device_class": "enum",
        "options": [READY, ACTIVE, *sorted(ERROR_STATES)],
    }
    if error is not None:
        attributes["last_error_code"] = error.code
        attributes["last_error_message"] = error.message
        attributes["last_error_at"] = error_at
    return attributes
