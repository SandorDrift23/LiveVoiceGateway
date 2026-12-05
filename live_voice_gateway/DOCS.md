# Live Voice Gateway

This add-on connects custom Live Voice firmware to OpenAI `gpt-live-1`. Audio
travels directly between the voice device, this add-on, and OpenAI. Smart-home
requests use Home Assistant's official MCP Server integration.

## Before starting

1. Enable the **Model Context Protocol Server** integration in Home Assistant.
   Enable **Control Home Assistant** and expose the entities that the voice
   assistant should be allowed to control.
2. Enter an OpenAI API key with API billing enabled.
3. Install the companion firmware from
   [LiveVoiceFirmware](https://github.com/SandorDrift23/LiveVoiceFirmware).
4. Point the firmware's `va_url` at
   `ws://<home-assistant-ip>:8080/`.

The stock Home Assistant Voice PE firmware does not implement this gateway's
audio protocol.

## Configuration

The configuration page is grouped into **Instructions**, **Basic settings**,
**Backend and web search**, **Home Assistant and device**, and **Music
Assistant**. Home Assistant shows each group as its own section, which can be
opened and closed. Voice options show their intended language and regional
influence. A web search uses the longer timeout, then the normal conversation
timeout starts again when the search finishes.

Instruction fields are still single-line. Use **Configuration → ⋮ → Edit in
YAML** when editing long text. An update from the older flat configuration
keeps the saved values and files them into these sections the first time the
add-on starts.

The custom MCP URL, access token, tool allow-list, and GPT-Live URL have no
default. Leave them empty when the add-on runs inside Home Assistant. If a
field is not on the page, enable **Show unused optional configuration
options**.

**Assist tools only** is the recommended MCP default. It selects
`/api/mcp/assist` and limits control to entities exposed to Assist. **All
configured APIs** selects `/api/mcp` and requires the corresponding MCP Server
configuration and administrator authorization.

When the add-on runs inside Home Assistant, leave **Custom Home Assistant MCP
URL** and **Home Assistant access token** empty. The add-on derives the
Supervisor endpoint from the dropdown and uses its Supervisor token. Only fill
those overrides when running the Python gateway on another computer.

Music Assistant is a separate MCP server. Enable the FastMCP Server plugin,
create a token in its connect wizard, and turn on playback control for that
token. Leave destructive confirmation off, because this gateway cannot answer
a confirmation prompt. Enable **Music Assistant control** and paste the token.
**Default media player** is optional; set a player name such as `Living Room`
when requests that name no player should use one. Leave **Radio mix** off.
A request such as Jazz FM then plays that station, and a similar-tracks mix
stays disabled. **Only favorite radio stations** is on by default. "Play
Jazz FM" or "Jazz FM on the kitchen speaker" then plays only a station that is
saved as a favorite in Music Assistant. A stream, or a station from Apple Music
or another provider, is never played as radio, and "Play radio" alone asks which
favorite station you want. Turn the switch off to allow any station. Leave **Music Assistant MCP**
URL** empty to use `http://127.0.0.1:8095/mcp/v1`.

Changing the voice takes effect when a new GPT-Live conversation starts.

## Timers and alarms

Say, for example, "Set a timer for 5 minutes" or "Set an alarm for 17:32". The gateway
counts down and rings on the speaker that set it. Each device has its own
timers and alarms, keyed by its network address. A named timer ("pizza timer,
10 minutes"), several at once, "how much time is left", and "cancel the timer"
or "alarm off" work the same way.

- **Alarm clock:** An alarm rings once, at the next time the clock shows that
  time: today if it is still ahead, otherwise tomorrow. It uses the
  **Timezone** option. The assistant says which day it set. There are no
  repeating alarms.
- **Ring duration:** **Ring duration** sets, in seconds, how long a finished
  timer or alarm rings at most (default 30). It then stops by itself.
- **Stop:** A wake word, the stop word, or the device button silences a ringing
  timer or alarm at once. "Stop timer", "timer off", or "alarm off" after the
  wake word also works, and the same words cancel one that has not rung yet.
- **Sound:** `live_voice_gateway/sounds/timer.wav`, a 16-bit PCM WAV file of any
  rate, mono or stereo. It is looped with a one-second pause. To change it,
  replace the file and rebuild the add-on. If the file cannot be read, a plain
  beep is used.
- **Conversation:** A timer that ends while you are talking waits for the
  conversation to finish, for at most 20 seconds, and then rings.
- **Limits:** Timers and alarms are kept in memory, so a gateway or add-on
  restart forgets them. A device that is offline when one ends hears it when
  it reconnects, but only inside the ring duration. The longest timer is 24
  hours.

Turn **Timers and alarms** off to remove these functions from the assistant.
They are not Home Assistant timer entities and do not appear in Home
Assistant. If the gateway cannot find the configured timezone, alarms use the
computer's local time and the log says so.

## Status sensor

With **Publish status sensor** on (default), the add-on writes
`sensor.live_voice_gateway_status` to Home Assistant. The state is one of:

| State | Meaning |
| --- | --- |
| `ready` | Running, no conversation open. |
| `active` | A GPT-Live conversation is open. |
| `credit_exhausted` | The OpenAI account has no credit left. |
| `auth_error` | OpenAI rejected the API key. |
| `rate_limited` | OpenAI refused the connection because of a rate limit. |
| `error` | Another error from OpenAI. |

The attributes `last_error_code`, `last_error_message`, and `last_error_at`
keep the most recent error. An error state stays until OpenAI answers
successfully again. On a Voice PE, a `credit_exhausted` error also starts a
five-second pink animation on the LED ring. The firmware needs the matching
`credit` phase, which is in the Voice PE firmware in `boards/voice-pe.yaml`. When the credit is used up, the add-on also creates a
persistent notification, which disappears after the next successful answer.

OpenAI offers no API to read the remaining credit with a normal key, so the
amount cannot be shown. The sensor is written through the Home Assistant REST
API and has no unique id: it does not appear under Devices, and it is empty
after a Home Assistant restart until the add-on's next state change.

## Network

The add-on listens on TCP port `8080` using Home Assistant host networking.
Make sure that port is not used by another add-on or service.

## Privacy and cost

Microphone audio and instructions are sent to OpenAI. Home Assistant access
tokens remain in the add-on and are not sent to OpenAI. Transcript logging is
enabled by default and can be disabled under advanced settings.

OpenAI API usage is billed by OpenAI. Web search may create an additional
Responses API call.

## Hardware status

The Home Assistant Voice PE path is the currently tested target. ReSpeaker
XVF3800 support is experimental: its firmware has not yet been built or tested
on that hardware.
