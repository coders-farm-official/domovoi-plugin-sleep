# Changelog

Each version's notes, newest first. Every version is tagged `vX.Y.Z` and released with its zip and SHA256SUMS.

## 1.5.7

- A security contact (SECURITY.md) and the icon's licence notices
  (THIRD_PARTY_NOTICES.md: Lucide ISC, Feather MIT); the README gains
  Licence and Security sections.
- Ready for Domovoi 1.6.0's tighter media cookie: the browser
  player's two streams (`/sounds/{key}/stream` and
  `/stories/{story_id}/segments/{n}/stream`) and the core read they
  make with the caller's credential (`/v1/plugins/sleep/sounds/files`)
  are marked as loaded by URL, so sounds and stories keep playing in
  the browser once the cookie opens only marked routes. Every other
  route is unchanged. Older Domovoi versions load the plugin as
  before.

## 1.5.6

- Number settings now have limits on Domovoi 1.5.1 and later, which
  refuses a save outside them, so no interval or timeout can be set to
  0 and keep a worker busy without a pause. Sound file length 1-720 minutes, default sleep timer 0-720 minutes
  (0 still plays to the end of the file), fade-out 0-600 seconds, and
  the timer and story writer intervals 1-60 seconds.
  Older Domovoi versions load the plugin as before.

## 1.5.5

- Sleep sounds and stories now find a room by the name it has in
  Settings → Rooms. "Play brown noise in the bedroom" used to answer "I
  don't know a room called bedroom" when the room was named Bedroom but
  its id was something else. Rooms are compared the way the house's own
  room commands compare them: any case, with or without "the", and "bed
  room" is the same as "bedroom". Room ids still work. If two rooms have
  the same name, Sleep asks you to say it from the room you mean, rather
  than guessing.
- Replies say the room's name ("in the Kids' Room"), not its id.

## 1.5.4

- Bedtime stories ask the house's answer model with the house's own
  settings: how long it stays loaded, and its context window. Before, a
  story set the model to unload 10 minutes later and could reload it with a
  much larger window, so voice requests after a story could wait while the
  model loaded again. On Domovoi versions that don't share those settings
  with plugins, the model keeps the window it is already loaded with.

## 1.5.3

- "Stop" (or "stop the music") during a bedtime story now ends the story.
  Before, the story started playing again as soon as its next passage was
  ready, so it took several stops to end it. Pausing and resuming a story
  works as before, and a story whose next passage is still being written
  carries on as soon as it's ready.

## 1.5.2

- security fixes: the house tells at most six stories at once (one per room, two in browsers) and says so when it's full, by voice too; a story starts only in a room the house has; "surprise me" thinks of one set of ideas at a time
- the browser player's audio (sounds, your recordings, stories) needs the household token, which the Sleep page adds; the sound list no longer shows where the files are kept on the server
- the one-time move out of the music library only touches the folder Sleep made itself, and runs once
- with Storytime switched off, no new story starts and "surprise me" doesn't ask the model; finished stories are still deleted on time
- after a restart, the stories that were going follow the same limits and room check, and one still waiting for its first part after 15 minutes is dropped
- a room name with spaces around it counts as that room
- a story replaced before it started leaves no history entry
- the open sound list names only the built-in sounds; your recordings are listed for paired devices
- the move out of the music library never follows a link, and Sleep records in its own folder that it ran, so it never runs again

## 1.5.1

- Any spoken request for a story now starts a bedtime story in the room: "tell me a story", "tell me a short story" (about 3 minutes), "tell me a long story" (about 20), "read us a story about a fox", "story time". Before, only a size, a length or "bedtime" did, and the rest got a quick answer instead
- in chat, on a phone, or anywhere with no room to play it in, a plain "tell me a story" still gets a written story; "tell everyone a story" is still one said in every room

## 1.5.0

- every sound has its own character: ocean waves that break, a stream that bubbles, rain you can hear land, gusting wind, a fan with a hum, crickets with their own rhythm, and all at the same loudness
- the sounds, stories and your own recordings live in Sleep's own folder, not your music library; add recordings from the Sleep page
- needs Domovoi with plugin SDK 1.21

## 1.4.1

- master now carries Storytime 1.3.1 + 1.4.0 (they were only on the storytime branch); tests isolate HOME like core

## 1.4.0

- Storytime history, a room that says its story failed, and stories that end when they end

## 1.3.1

- the first bedtime story reaches the room

## 1.2.6

- status text reads in the light theme

## Earlier versions

See the git history.
