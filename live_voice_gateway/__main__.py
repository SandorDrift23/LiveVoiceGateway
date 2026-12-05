"""Run the full-duplex gpt-live-1 gateway."""

import asyncio
import logging
import sys

from live_voice_gateway.config import Settings
from live_voice_gateway.ha_status import StatusReporter
from live_voice_gateway.mcp_debug import (
    HomeAssistantIntentClient,
    MusicAssistantClient,
    ToolRouter,
)
from live_voice_gateway.server import serve
from live_voice_gateway.timers import TimerManager


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        settings = Settings.from_env()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
    clients = []
    if settings.enable_home_assistant:
        if settings.ha_access_token:
            home = HomeAssistantIntentClient(
                settings.ha_mcp_url,
                settings.ha_access_token,
                settings.tool_timeout_seconds,
                settings.mcp_tool_allowlist,
            )
            home.connect()
            clients.append(home)
        else:
            logging.getLogger(__name__).warning(
                "Home Assistant is enabled but HA_ACCESS_TOKEN is empty"
            )
    if settings.enable_music_assistant:
        if settings.ma_access_token:
            music = MusicAssistantClient(
                settings.ma_mcp_url,
                settings.ma_access_token,
                settings.tool_timeout_seconds,
                settings.ma_tool_allowlist,
                settings.default_media_player,
                allow_radio_mix=settings.enable_radio_mix,
                favorites_only=settings.only_favorite_radio,
            )
            music.connect()
            clients.append(music)
        else:
            logging.getLogger(__name__).warning(
                "Music Assistant is enabled but MA_ACCESS_TOKEN is empty"
            )
    status = None
    if settings.publish_status and settings.ha_access_token:
        status = StatusReporter(settings.ha_api_url, settings.ha_access_token)
    timers = (
        TimerManager(settings.timer_ring_seconds, timezone=settings.timezone)
        if settings.enable_timers
        else None
    )
    try:
        asyncio.run(
            serve(settings, ToolRouter(clients) if clients else None, status, timers)
        )
    except KeyboardInterrupt:
        return
    finally:
        if status is not None:
            status.close()


if __name__ == "__main__":
    main()
