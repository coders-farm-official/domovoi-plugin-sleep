# domovoi-plugin-sleep

A [Domovoi](https://github.com/coders-farm-official/domovoi) plugin for
per-room sleep sounds. Published by Coders Farm, MIT licensed.

> "play rain sounds in the bedroom for 45 minutes"

The sounds come from **nowhere**: they're synthesized locally. ffmpeg's
noise generator makes the three plain noises (white / pink / brown),
and a numpy renderer builds eight more from their own parts — a noise
bed, the events you notice, and steady tones — so each sounds like
itself:

* **ocean** — individual waves, never on a fixed beat, that build,
  brighten, crash into foam and fizz back out;
* **rain** — a soft patter, drops you can pick out, roof drips with
  their own rhythm, and a shower that comes and goes;
* **thunderstorm** — heavier rain and rolling thunder, sometimes
  distant, sometimes a close crack, kept gentle enough to sleep through;
* **wind** — real lulls and gusts, a whistle that rises with the gust,
  leaves at the peaks;
* **stream** — hundreds of tiny rising-pitch bubbles a second over a
  light wash;
* **soft fan** — airy noise, a soft blade flutter, a quiet motor hum and
  a slow oscillating sweep;
* **crickets** — a few crickets, each with its own steady rhythm, pitch
  and place, over a faint distant chorus;
* **campfire** — crackle in little bursts, pops and the odd hiss of sap.

Every sound plays at the same loudness, so switching sounds never jumps
the volume. No downloads, no accounts, no licensing, fully offline,
forever. Timers fade the sound
out gently, every file ends on its own as a fail-safe, and each room
runs independently through its own player.

## What you get

* **Voice** — "play white noise", "play ocean sounds in the bedroom for
  30 minutes", "play sleep sounds" (the default, brown noise), "stop
  the sounds", "what sounds can you play". Works from any satellite;
  defaults to the room you spoke in.
* **A Sleep tab** on the dashboard — every room as a card: what's
  playing, a live countdown, sound picker + timer presets, stop.
* **Sleep timers with fade-out** — the timer worker ramps the volume
  down (default 20 s) so the stop never startles anyone, then restores
  the level. Timers live in the database: a core restart mid-nap
  changes nothing.
* **Your own sounds** — add a recording from the Sleep page (**add a
  sound**: mp3, ogg, opus, flac, wav or m4a, up to 300 MB) and it becomes
  voice-addressable by its filename: `rain on tent.mp3` → *"play rain
  on tent sounds"*. Remove it there too.
* **Nothing lands in your music** — since 1.5.0 the sounds, stories and
  your added recordings live in the plugin's own folder
  (`~/.domovoi/plugins/data/sleep/sounds/`), and each room's player plays
  them through Domovoi's relay. They never show up on the Music page or
  in a search.

## Storytime

> "tell a huge bedtime story about a dragon who lost his blanket in the kids room"

An AI bedtime story that runs for as long as you ask. The house's own Q&A
model (Ollama, on the Domovoi server) writes it a passage at a time while
it plays, staying a few minutes ahead of the listener, and each passage
is read in **the room's own voice** (a browser gets the server's voice).
Near the end the story slows down, and it lands a sleepy ending on time.

* **Lengths** — S 3 min · M 10 · L 20 · XL 40 · Huge 90, or any number
  of minutes (1–180). By voice: "a small / medium / long / extra long /
  huge story", "a 25 minute bedtime story", "tell me a story about otters
  for 20 minutes". Any spoken request for a story is Storytime: "tell me a
  story" (medium), "tell me a short story" (small), "read us a story
  about a fox", "story time". In chat or on a phone, a plain "tell me
  a story" still gets a written story, since there is no room to play
  one in; name a room ("... in the kids room") to hear it there. "Stop the story" ends it, as does "stop the sounds".
* **The Sleep page** — a Storytime card: what it's about (or *surprise
  me* for three ideas to pick from), length, tone (cozy, silly,
  adventure, magical, calm), who's listening (kids, grown-ups), an
  optional sleep sound underneath, and the room — or this browser.
* **A sleep sound underneath** — mixed under the voice, and it keeps
  playing after the story ends until the default sleep timer runs out.
* **Needs** the household's AI features on. Nothing leaves the machine.
  Passages are written next to the sleep sounds (`sounds/Stories/` in the
  plugin's own folder) and their audio is deleted 12 hours after the
  story ends.
* **Story history** — the Sleep page lists the stories told in the last
  30 days, newest first, loading more as you scroll: the title, what it
  was about, the room (or "in a browser"), when, how long it ran and how
  it ended. Open one to read it; download one story, or the whole list
  (or one room's), as a Markdown (`.md`) file. A story's words and its
  entry are deleted 30 days after it ends.
* **If a room's story can't start** (the model or the room's player
  isn't answering), the room says so out loud, once.
* **How many at once** — one story per room (a new one replaces the
  old), two in browsers, and six in the whole house. Past that, the house
  says so and asks you to stop one first. A story starts only in a room
  the house has. After a restart the same limits apply to the stories that
  were going, and one still waiting for its first part after 15 minutes is
  dropped. A story replaced before it started leaves no history entry.

## Install

Dashboard → **Plugins** → install, then either:

* **GitHub URL** — `https://github.com/coders-farm-official/domovoi-plugin-sleep`
* **Zip upload** — build one with `domovoi plugin pack .` from this directory

Requirements: Domovoi with plugin SDK **1.21** or newer (Sleep 1.5.0
plays its own files through `playback.relay_file`; an older Domovoi
refuses the install and keeps running Sleep 1.4.x), `ffmpeg` on PATH (Domovoi installs already have it — the
radio plugin requires it too) and `numpy` (pinned to the exact version
in Domovoi's core `requirements.lock`, which the bundled radio plugin
pins too, so nothing new actually installs). **No network.**

First start renders the eleven sound files (a few minutes, one-time);
the voice handler and Sleep tab answer honestly until they're ready.
Files are re-rendered only when generation settings change. Rendering
briefly uses ~300 MB of temp disk per natural sound (a WAV that is
encoded to OGG and deleted).

Prefer AI-generated or recorded textures? Make them anywhere, download,
and add them from the Sleep page — they become voice-addressable by
filename. The
plugin itself ships only what it synthesizes, so its zero-network,
zero-licensing story stays intact.

## Settings (dashboard → Settings → Plugins → Sleep Sounds)

| Setting | Default | Notes |
|---|---|---|
| Old sounds folder | `Ambient sounds` | Where in the music library the sounds lived before 1.5.0. On the upgrade, Sleep empties it once: its own renders are deleted (rendered again in its own folder), your recordings and stories move over, anything else stays. Only a folder Sleep made itself is touched (it holds Sleep's own settings file), and only a single folder name directly in the music library counts. It runs once: Sleep records that in its own folder, and never follows a link. |
| Sound length | `60` min | Also the hard ceiling on any session — the file simply ends. ~30 MB per hour per sound. |
| Default sleep timer | `45` min | Used when no duration is spoken. 0 = play to file end. |
| Fade-out | `20` s | Volume ramp before a timed stop. |
| Stereo | off | Satellites are mono speakers; stereo doubles disk. |
| Storytime | on | The story writer worker. Stories need the household's AI features on too. |
| Story writer tick | `5` s | How often the writer checks whether a story needs its next passage. |

## How it behaves

* The fade dips the room player's software volume and **restores it
  right after the stop** — the satellite's hardware mixer stays the
  single volume control (core invariant), and the core's startup
  volume pin is the safety net if anything dies mid-fade.
* The timer worker's tick doubles as reconciliation: if the room moved
  on (someone played music, the file ended, the room was stopped some
  other way), the session row deactivates so the dashboard and voice
  status never lie.
* Stopping only ever stops **this plugin's** sound: asking a room with
  no sleep session to stop answers `404` and leaves whatever is playing
  there playing, the same answer the voice path gives ("No sleep sounds
  are playing in the kitchen").
* "Sounds" phrasings are fenced off by the trailing noun: "play ocean
  **sounds**" is this plugin at band 275; "play the beatles" still
  belongs to the music handler at 300; "play 97.5 fm" still belongs to
  radio at 280. A song literally titled "Ocean Sounds" is claimed by
  this plugin — say "play the song ocean sounds" to route it to music.
* Uninstall-purge removes the plugin's data, sounds and added
  recordings included (they live in its own folder).
* Who can do what: playing and stopping a sound, and READING the active
  sessions (the Sleep page's overview, the core's `/state`), take a
  paired device — the household token or an admin session. A session
  list says which rooms have somebody asleep and until when, so since
  1.2.4 it is no longer open to anything on the LAN. Regenerating the
  sounds takes an admin. Since 1.5.2 the browser player's audio (the
  sounds, your own recordings and stories) needs the household token as
  well; the page adds it. Only the names of the built-in sounds stay open;
  your own recordings are listed for paired devices only.
* A sound started from the Sleep page, and a stop from the page or the
  timer, reach the room's satellite (since 1.2.5, on a Domovoi core
  with plugin SDK 1.6 or later: `sdk.playback.dispatch`). On an older
  core the room's player is queued but the satellite is never told, so
  the room stays silent: play by voice there, or update the core.
* While an upgrade of this plugin waits for a restart, the page says so
  ("restart Domovoi to finish the upgrade") instead of calling the core
  unreachable (since 1.2.5; the upgrade FROM 1.2.4 still shows the old
  wording, because the old page is what runs until the restart).

## Development

```bash
# from a Domovoi dev checkout's parent directory
domovoi plugin dev ./domovoi-plugin-sleep     # register in place
python -m domovoi.main                         # restart core to load

pytest          # unit tier runs anywhere; DB tier needs the dev Postgres
domovoi plugin pack .                          # installable zip
```

The suite covers key normalization + catalog + spoken-name resolution,
generation drift against the params sidecar (ffmpeg mocked), a
real-ffmpeg recipe smoke render (it caught a filtergraph bug already),
the handler's anchoring matrix (including the phrasings it must NOT
claim), session lifecycle + fade/restore discipline + timer
enforcement + reconciliation, the web surface, and a full loader
round-trip against the radio, jellyfin, and romm corpora.

## Licence

MIT. See [LICENSE](LICENSE). The plugin icon (`web/static/icon.svg`) is
adapted from [Lucide](https://lucide.dev) (ISC; its moon comes from Feather,
MIT); both notices are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Security

Found a security problem? Please don't open a public issue. Report it
privately as described in [SECURITY.md](SECURITY.md).
