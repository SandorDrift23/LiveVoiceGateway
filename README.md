# Live Voice Gateway

Live Voice Gateway is a small, full-duplex bridge between custom ESPHome voice
firmware, OpenAI `gpt-live-1`, and Home Assistant. It runs either as a Home
Assistant add-on on a Raspberry Pi or as a regular Python process.

The microphone remains active while the assistant speaks. When the user
interrupts, the gateway flushes queued speaker audio and lets GPT-Live respond
to the latest request. Home Assistant device control uses the official MCP
Server integration; current-information questions can use OpenAI web search.

This repository contains the complete gateway implementation and does not use
Pipecat or the older OpenAI Realtime API. It needs the companion
[LiveVoiceFirmware](https://github.com/SandorDrift23/LiveVoiceFirmware) on the
voice device.

> [!NOTE]
> This project was developed with substantial generative-AI assistance
> ("KI"), using Cursor and AI models for implementation, review, and
> documentation. The maintainer directed the work and validates it on the
> target hardware. AI assistance does not replace hardware testing.

## Hardware status

- **Home Assistant Voice PE:** current development and tested target.
- **ReSpeaker XVF3800:** tested on ReSpeaker hardware and working well.

Voice PE acoustic echo cancellation is not yet verified. Test at low volume,
preferably through the 3.5 mm output, before relying on barge-in with the
internal speaker.

## Install as a Home Assistant add-on

1. In Home Assistant, enable the **Model Context Protocol Server** integration.
2. Open **Settings → Add-ons → Add-on store → ⋮ → Repositories**.
3. Add `https://github.com/SandorDrift23/LiveVoiceGateway`.
4. Install **Live Voice Gateway** and enter your OpenAI API key.
5. Install the companion firmware and set its gateway URL to
   `ws://<home-assistant-ip>:8080/`.

The configuration page is grouped into **Instructions**, **Basic settings**,
**Backend and web search**, **Home Assistant and device**, and **Music
Assistant**. Each group is its own section. Instruction fields remain
single-line; use **Configuration → ⋮ → Edit in YAML** for long text.

Leave the custom MCP URL and access token empty when running as a Home
Assistant add-on. It automatically uses the Supervisor token. The default
**Assist tools only** selection connects to
`http://supervisor/core/api/mcp/assist`; **All configured APIs** uses
`http://supervisor/core/api/mcp`. The MCP Server integration must be enabled,
with Home Assistant control and the intended entities exposed.

Music playback uses the Music Assistant FastMCP Server plugin, not the Home
Assistant MCP endpoint. Enable **Music Assistant control**, set the token from
the plugin's connect wizard, and optionally set **Default media player** to a
player name. **Radio mix** stays off, so a named station such as Jazz FM
plays that station. **Only favorite radio stations** is on by default, so radio
plays only stations saved as favorites in Music Assistant. An empty URL uses `http://127.0.0.1:8095/mcp/v1`. In the plugin,
enable playback control for that token and leave destructive confirmation off.

See the add-on [documentation](live_voice_gateway/DOCS.md) for configuration
details.

Timers and alarm clocks run inside the gateway, not in Home Assistant. See
**Timers and alarms** in the add-on [documentation](live_voice_gateway/DOCS.md).

## Run as a Python process

Python 3.11 or newer is required.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
copy .env.example .env
python -m live_voice_gateway
```

Edit `.env` before starting. When the gateway runs outside Home Assistant,
`HA_MCP_URL` must be reachable from that computer and `HA_ACCESS_TOKEN` must be
a Home Assistant long-lived access token. Never commit `.env`.

The device WebSocket listens on `ws://0.0.0.0:8080/` by default.

## How it works

```text
Voice PE / ReSpeaker ── PCM16 WebSocket ── Live Voice Gateway
                                                   ├── OpenAI GPT-Live
                                                   ├── OpenAI web search
                                                   └── Home Assistant MCP
```

The gateway sends and receives little-endian mono PCM16. It resamples the
device's advertised input and output rates to the 24 kHz GPT-Live stream.
Text control frames carry wake, interrupt, playback flush, and conversation
phase messages.

Example device hello:

```json
{"type":"hello","protocol":1,"device":"voice_pe","input_rate":16000,"output_rate":24000,"duplex":true,"aec_verified":false}
```

`duplex` must be true. `aec_verified` reports hardware validation status; it
does not disable the full-duplex path.

## Development

Run the tests with:

```powershell
python -m unittest discover -s tests
```

The gateway intentionally has only two runtime Python dependencies:
`websockets` and `python-dotenv`.

## Releasing a new version

Home Assistant offers an add-on update only when `version` in
`live_voice_gateway/config.yaml` changes. It shows
`live_voice_gateway/CHANGELOG.md` in the update dialog and on the add-on's
**Changelog** tab. Do these steps for every release:

1. Raise the version in all four places, so they stay equal:
   `live_voice_gateway/config.yaml`, `pyproject.toml`,
   `live_voice_gateway/__init__.py` (`__version__`, which the startup log and
   the MCP `clientInfo` use).
2. Add a section at the top of `live_voice_gateway/CHANGELOG.md`, headed by the
   new version number exactly as in `config.yaml`, for example `## 0.2.8`.
   Write for users: what is new, what changed in behavior, and any setting or
   firmware they need to update. Keep each entry short. Do not list internal
   refactoring.
3. Run the tests, commit, and merge to `main`. The Home Assistant add-on store
   reads `main`.

Changes to the matching device firmware belong in the
[LiveVoiceFirmware](https://github.com/SandorDrift23/LiveVoiceFirmware)
repository. Mention a needed firmware update in the gateway changelog entry.
