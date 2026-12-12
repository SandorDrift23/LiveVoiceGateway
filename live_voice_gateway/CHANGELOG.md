# Changelog

## 0.2.12

- Fixed: if the Music Assistant or Home Assistant MCP session expired (HTTP
  404, for example after a Music Assistant restart), playing favorite radio or
  calling a tool failed until the add-on was restarted. The gateway now
  reconnects automatically and retries the call right away.
- No firmware update is needed.

## 0.2.11

- New: the add-on log shows the version when it starts.
- Changed: your words and the assistant's words are each written as one log
  line per two seconds at most. A line also ends when another event, such as a
  web search, is logged.
- Changed: after a successful device or shopping list action, the assistant
  gives only the new state, such as "the light is off" or "cucumber is on the
  shopping list", instead of a full sentence.
- No firmware update is needed.

## 0.2.10

- Fixed: the log line for your words was split at every word. A line now stays
  open until the assistant speaks, or for two seconds at most, so one line
  holds a whole sentence.
- Changed: the documentation and examples use generic English names, such as
  "Jazz FM" and "the kitchen speaker". Spoken German still works, for example
  "im Wohnzimmer" and "Radio Fip".
- No firmware update is needed.

## 0.2.9

- New: **Only favorite radio stations** under Music Assistant, on by default.
  "Play Jazz FM" or "Jazz FM on the kitchen speaker" plays only a station that
  is saved as a favorite in Music Assistant, with or without the word "Radio"
  in the name. A stream, or a station from Apple Music or another provider, is
  never played as radio. "Play radio" alone asks which favorite station you
  want. Turn the switch off to allow any station again.
- Fixed: a station was not found and an Apple Music track with a similar name
  played instead. A station that is not a favorite is now reported as such.
- Fixed: "on the kitchen speaker" played on the default player. The speaker
  name is passed on and matched loosely, so a part of the name or a small word
  such as "the" is enough.
- Note: a Home Assistant tool allow-list that you set yourself replaces the
  built-in list. If it names only the shopping list tools, lights and blinds
  stop working. Leave the field empty to use the built-in list, which includes
  the shopping list.

## 0.2.8

- New: shopping and to-do lists. Say "Add milk to the shopping list" or
  "Shopping list: bread". You can also ask what is on the list, or tick an item
  off. The list must be exposed to Assist in Home Assistant. If you set the
  tool allow-list yourself, include `todo__HassListAddItem`,
  `todo__HassListCompleteItem` and `todo__get_items`.
- Lights and covers respond faster. If Home Assistant does not find a name at
  first, the gateway tries again itself, for example "the light in the kitchen"
  is looked up as the light "light" in the area "kitchen".
- Dimming sets only the brightness. A light is no longer given a guessed color
  or color temperature.
- Log: your words are written as one line per reply, or every two seconds at
  most, instead of one line per fragment.
- No firmware update is needed.

## 0.2.7

- New: timers. Say "Set a timer for 5 minutes". The timer rings on the speaker
  that set it. Several timers and named timers work, and "how much time is
  left" and "cancel the timer" are understood.
- New: alarm clock. Say "Set an alarm for 17:32". It rings once, at the next time the
  clock shows that time, in your Timezone setting. There are no repeating
  alarms yet.
- A wake word, the stop word, or the device button stops a ringing timer or
  alarm. "Timer off" and "alarm off" work too.
- New settings under Basic settings: **Timers and alarms** (on or off) and
  **Ring duration** in seconds (default 30).
- The ring sound is `sounds/timer.wav`, looped with a short pause.
- Timers and alarms are kept in memory. A restart of the add-on forgets them.

## 0.2.6

- New: the sensor `sensor.live_voice_gateway_status` shows `ready`, `active`,
  or the reason OpenAI is not answering, such as `credit_exhausted`.
- When the OpenAI credit is used up, Home Assistant shows a notification, and
  the device gets a signal. On a Voice PE with the matching firmware, the LED
  ring turns pink for five seconds.

## 0.2.5

- Uses `gpt-live-1.1`.
- The default tool lists for Home Assistant and Music Assistant are short, so
  the backend model is faster and picks the right function. Enter `*` in the
  allow-list to allow every tool.

## 0.2.4

- Music Assistant: new **Radio mix** switch, off by default. A named station
  such as Jazz FM plays that station instead of a similar-tracks mix.

## 0.2.3

- New: optional Music Assistant playback over MCP.

## 0.2.2

- The configuration page is grouped into sections. Your saved values move into
  them the first time the add-on starts.
- The default assistant is the German voice assistant Nabu.

## 0.2.1

- New budget dropdown for the backend model.
- Better defaults and Home Assistant MCP setup.

## 0.1.0

- First release.
