> [!WARNING]
> Voice Incubator is experimental and not supported.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/OHF-Voice/voice-incubator/main/voice_incubator/web/logo-dark.svg">
  <img src="https://raw.githubusercontent.com/OHF-Voice/voice-incubator/main/voice_incubator/web/logo.svg" alt="Voice Incubator" width="320">
</picture>

Voice satellites with commands you make yourself, recognized on your own Home
Assistant. A command says what to listen for, where, and what happens: speak a
response, run a script, activate a scene, or run an action. It hears and
speaks English.

![The Home page: the whole home's commands, grouped by what they're for](https://raw.githubusercontent.com/OHF-Voice/voice-incubator/main/images/home.png)

## Highlights

- **Commands you make yourself.** Start from the library -- lights, timers
  and alarms, music, weather, climate, covers and locks, lists, reminders,
  announcements and intercom -- or from scratch. A library command keeps
  following the library as it gets better, with your changes on top.
- **Heard on your own machine.** Commands are recognized in the audio
  itself, against the names of your areas and devices -- and the ones you
  give them on the Names page.

![An area's names: what its devices are called there, and in the whole house](https://raw.githubusercontent.com/OHF-Voice/voice-incubator/main/images/names.png)

- **Most of the work happens while you're still talking.** The wake word is
  checked again and the speaker recognized as you speak; when you stop, it
  acts and answers.

![A command's timeline: the wake word is checked, the speaker recognized and the words transcribed while you speak](https://raw.githubusercontent.com/OHF-Voice/voice-incubator/main/images/call.png)

- **Wake words, checked twice.** The satellite listens generously, and
  every wake word it hears is checked again against phrases that sound like
  it ("hey travis", "hey microsoft"). Okay Nabu, Hey Jarvis and Hey Mycroft
  are built in; upload your own, or train one in the app. Up to five per
  satellite.
- **Something sensible when nothing matches.** Skills answer exactly
  ("what's twelve times eight"), the commands you choose are found by what
  you meant ("kill the lights in the office", "give me ten minutes for the
  pasta"), questions go to your conversation agent, and otherwise it says the
  closest command and what was missing.

![When nothing matches: the audio, the transcript, skills, meaning, GLiNER, the conversation agent, then the closest command](https://raw.githubusercontent.com/OHF-Voice/voice-incubator/main/images/fallback.png)

- **It knows who's speaking.** Enroll voices on the People page, and "add
  call mom to my to-do list", "remind me" and "play my playlist" are the
  speaker's own. Their own conversation agent, and the voice its answers are
  said in, are picked there too.
- **By area.** A command is the whole home's or one area's, and the whole
  home's can be turned off where they don't belong ("That command isn't
  available in the Kitchen"). Do not disturb and night mode, area by area.
- **Conversations, not just commands.** A command can ask before it acts,
  and "it" is what you just named.
- **Timers and alarms** ring on the satellite that set them, and its LED
  ring shows each timer, who's speaking, and how it went.

![The satellite's ring: three timers, someone speaking, another satellite answering, and night mode](https://raw.githubusercontent.com/OHF-Voice/voice-incubator/main/images/ring.png)

- **Every session, step by step.** What was heard, what ran and what was
  said, with how long each step took. Replay a session, or type a sentence to
  see what it would do.

![A session: what was heard, what ran and what was said, step by step](https://raw.githubusercontent.com/OHF-Voice/voice-incubator/main/images/session.png)

- **Other satellites too.** Home Assistant's own voice assistants can use
  the app's speech-to-text, text-to-speech and conversation agent, through
  [Wyoming](#other-satellites-through-wyoming).

## Install

You need Home Assistant 2026.12 or later, on amd64 or aarch64, and a
[Home Assistant Voice Preview Edition](https://www.home-assistant.io/voice-pe/)
to flash -- or, through [Wyoming](#other-satellites-through-wyoming), any
satellite Home Assistant has.

1. **The app.**
   [![Add the repository to your Home Assistant.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FOHF-Voice%2Fapp-voice-incubator)
   Add `https://github.com/OHF-Voice/app-voice-incubator` to Home Assistant's app
   repositories, then install **Voice Incubator** and start it. The first time it
   starts, it downloads its speech models -- about 530 MB: Parakeet (speech),
   EmbeddingGemma 2 (meaning), GLiNER (the command fallback) and Piper's
   Kristin (its voice) -- into its own storage, and its page shows how far it
   got. Later starts and updates keep them.
2. **The integration.**
   [![Open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=OHF-Voice&repository=integration-voice-incubator&category=integration)
   In Home Assistant's [Marketplace](https://www.home-assistant.io/integrations/marketplace/)
   (**Settings** > **Marketplace** > **Add from link**), add
   `https://github.com/OHF-Voice/integration-voice-incubator` and install
   **Voice Incubator**. The app sets it up the next time it connects.
   It gives each satellite a device and its timers, and runs Assist's intents
   for the app.
3. **The satellites.** Flash a Home Assistant Voice Preview Edition from its
   [install page](https://ohf-voice.github.io/firmware-voice-incubator/voice-pe/)
   and give it your Wi-Fi. The app finds it on the network and connects to it.

Then open **Voice Incubator** in Home Assistant's sidebar to make commands, name
things, set up satellites and look at sessions. The
[guide](https://github.com/OHF-Voice/integration-voice-incubator/blob/main/GUIDE.md) has
everything it does, page by page.

With Home Assistant Cloud signed in, the app uses its speech-to-text and its
voice for every satellite, until you choose another -- or the app's own
models -- in Settings.

### Conversation on Voice Incubator satellites

Choose a **Conversation agent** in Settings or on the People page. Start
with a wake word: commands still run locally first. When a turn falls
through to the agent, a satellite that supports follow-ups listens again
after it confirms that a spoken reply has finished. Follow-up turns go to
the same agent. Say an end phrase such as “no thanks,” stop the reply, or
let the listening window expire to end the conversation.

For **same-call interruption**, configure a streaming Wyoming TTS server with
`--realtime-tts tcp://HOST:PORT` (or `VI_REALTIME_TTS`) and select a compatible
Home Assistant STT entity. Use a trusted network. Satellites that negotiate
echo-cancelled capture and reply-only abort automatically use this path for
agent replies. Speak over the reply to interrupt it and continue the same
conversation. Explicit Stop or mute still ends the call.

Without those capabilities, the microphone reopens only after playback, as
before. The built-in speech models and compatible HA STT/TTS entities still
work on that path. See [native satellite conversations](DESIGN.md#native-satellite-conversations)
for backend requirements and protocol details.

### Standalone

Without Home Assistant's app store, it runs as a container:
`ghcr.io/ohf-voice/voice-incubator` (amd64 and aarch64), given Home Assistant's
address and a long-lived access token.

```bash
docker run -d --name voice-incubator --network host \
  -e HASS_URL=http://homeassistant.local:8123 -e HASS_TOKEN=... \
  -v voice-incubator:/data ghcr.io/ohf-voice/voice-incubator
```

The web UI (8099) and Wyoming (10800) listen on every address the container
has, and neither asks who's there: anyone who can reach the web UI can run
actions in Home Assistant. Without the host network, publish what you want
reached, and where (`-p 127.0.0.1:8099:8099 -p 10800:10800`). Wyoming needs
nothing more -- add it to Home Assistant as a Wyoming Protocol integration --
but finding the satellites does: they're found by mDNS, which a container's
own network doesn't carry (`--host` reaches one without it, and **Satellites
by address** on the Settings page any number). More options go after the
image name.

### From source

See [Running from source](DESIGN.md#running-from-source) in the design notes.

### Optional Home Assistant names

On **Whole Home > Names**, manual naming remains the default. Open the
**Home Assistant names** panel to preview supported entities exposed to Assist,
then **Import once** to save editable manual names, or **Follow Home
Assistant** to keep names, aliases, areas and floors in sync. Sync is one-way:
nothing here changes Home Assistant. Incubator reads the exposure decisions HA
has recorded, including automatic exposure once HA records it. It does not
guess or write defaults for newly seen entities. While following, registry changes
follow automatically; exposure and state-only name changes are checked every
30 seconds while connected. Import and sync only add area names where at least
one supported device is exposed to Assist. Exposed devices without an area can
still be imported or followed, and manually added areas are kept.

Following uses all supported devices exposed to Assist, including devices Home
Assistant exposes automatically. A large set of names can make local recognition
slower or less reliable, especially on a lower-powered host. Review the read-only
preview and limit Assist exposure before following. **Import once** opens
a separate device picker using current Assist exposure. Use **Exclude** after
turning on Follow to skip a device in Incubator without changing its Assist exposure.

The preview flags shared names in the same room or across the whole home,
including clashes with existing manual entries. Sync does not choose a winner:
Incubator refuses commands that would be ambiguous. Fix the name or alias in
Home Assistant and let it sync, or take control of a followed device and give
it a distinct name in Incubator.

Synced devices retain local controls for implicit room commands, whole-home
names, room-qualified references and additional aliases. **Take control** saves
an independent manual entry, including its current area (or no area). It stops
following HA names, area changes and Assist exposure. **Exclude** removes a synced
device persistently. Under **Whole Home > Names**, **Resume following** brings an
excluded device back if sync is on and the device is exposed to Assist. It asks
before replacing that device's manual entry. Otherwise, manual entries take
precedence, and stopping sync removes only generated names. Rooms and devices
have independent ownership. A custom command that pins a name by ID pauses
if that name is no longer available and becomes active again when the name returns.

**Automatically add library commands for synced devices** is off by default.
When enabled with Follow, it adds shared by-name commands that apply to at
least one synced device: for example, opening a cover, setting its position
if supported, or checking whether a lock is locked. It does not add commands
that target a whole room or home without naming a device. It can enable voice
unlocking for synced locks; anyone a satellite hears can use that command
unless it is disabled there.

The added commands follow the library just as if you added them yourself.
Neither mode overwrites existing commands, turns disabled ones back on, or re-adds
commands whose deletion this version recorded. Turning off auto-add or stopping
Follow leaves the added commands in your command list. With **Import once**, you
can check **Also add library commands for the selected devices** to apply the
same rules to that selection, without enabling Follow or changing its settings.

This option lives in `voice_incubator/ha_names.py`, with hooks in the existing
catalog refresh, store compilation and Names UI. It needs no integration or
firmware changes. The published app image does not include local source changes;
a custom build must use this source revision.

## Other satellites, through Wyoming

Without the Voice Incubator firmware, a satellite can still use the app: it is
also a Wyoming service, for Home Assistant's own voice assistants. That's a
Voice PE with Home Assistant's firmware, another ESPHome satellite,
[Linux Voice Assistant](https://github.com/OHF-Voice/linux-voice-assistant),
your phone, or what's typed in Assist.

1. **Install the app and the integration** (steps 1 and 2 above).
2. **Add the Wyoming service.** Home Assistant finds it: **Settings >
   Devices & services**, Discovered. Standalone, add the **Wyoming Protocol**
   integration with the app's address and port 10800.
3. **Make a voice assistant** in **Settings > Voice assistants**, with Voice
   Labs as its speech-to-text, text-to-speech and conversation agent -- all
   three, or any of them -- and choose it for the satellite. Voice Labs
   hears with the app's speech-to-text, chosen in its Settings: Home
   Assistant Cloud's, when it is signed in (above).
4. **Name things** on the Names page, and put the satellite's device in an
   area in Home Assistant: its commands are that area's.

The same as on a Voice Incubator satellite:

- Your commands, skills, "When nothing matches" and conversation agent, in
  the satellite's area. A question asked back keeps the conversation going,
  and the satellite listens for the answer.
- Speech-to-text writes what it heard as the command it heard, with your
  names spelled as on the Names page: "Turn on the Nanoleaf.", where the
  speech model alone hears "Turn on the Neno leave". With Voice Incubator as the
  conversation agent too, the command is recognized in the audio.
- Text-to-speech is Piper, with every voice it has: each is downloaded the
  first time it is used.
- Every session is on the Sessions page.

Only with the Voice Incubator firmware:

- **The wake word, checked again.** Elsewhere it is the satellite's own.
- **Who's speaking.** Elsewhere "my" means the only person on the People
  page, when there's one.
- **Beeps.** Elsewhere a command that would beep says its brief response.
- **Timers, alarms, reminders, announcements and intercom.** Elsewhere a
  timer is Home Assistant's own, and rings on that satellite; the rest play
  only on Voice Incubator satellites.
- **Night mode, the ring and the app's sounds.**

## More

- [The guide](https://github.com/OHF-Voice/integration-voice-incubator/blob/main/GUIDE.md):
  everything the app does, page by page.
- [DESIGN.md](DESIGN.md): how it works, what was measured to get it there,
  and how to work on it.
- [CHANGELOG.md](CHANGELOG.md): what changed, version by version.
- [The app](https://github.com/OHF-Voice/app-voice-incubator): the Home
  Assistant app, built from a release of this source.
- [The firmware](https://github.com/OHF-Voice/firmware-voice-incubator), and its
  [install page](https://ohf-voice.github.io/firmware-voice-incubator/voice-pe/).
