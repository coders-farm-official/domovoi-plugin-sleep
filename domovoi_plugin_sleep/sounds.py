"""Sound synthesis + catalog.

Where the sounds come from: **nowhere**. ffmpeg's ``anoisesrc`` filter
makes the three plain noises (white / pink / brown), and ``synth.py``
builds everything with a character of its own (fan, ocean, rain,
thunderstorm, wind, crickets, campfire, stream) from noise, events and
tones. No downloads, no licensing, no accounts, works offline forever.

Files live in the plugin's own data folder (``<data_dir>/sounds``),
never in the music library: a room's player plays them through the
core's relay (``sdk.playback.relay_file``, SDK 1.21), so they don't show
up as music. Until 1.5.0 they lived in ``MUSIC_DIR/<sounds_subdir>``;
:func:`move_out_of_music` empties that folder once. They are
deliberately **finite** (``file_length_min``): a finite file is a
fail-safe sleep timer — even if every timer mechanism dies, the sound
ends on its own. Generation is compared against a params sidecar
(``.domovoi-sleep.json``) so only drifted files are re-rendered.

The catalog is the union of the built-in recipes and any audio file a
person adds (the Sleep page's upload) — an added ``rain on tent.mp3``
becomes the voice-addressable sound "rain on tent".
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from domovoi_plugin_sleep import synth

log = logging.getLogger(__name__)

# Version bump forces regeneration of every builtin (recipe changes).
RECIPE_VERSION = 2

SIDECAR_NAME = ".domovoi-sleep.json"

#: In the plugin's own data folder: the move out of the music library
#: (:func:`move_out_once`) has run, so it never runs again.
MOVE_DONE_NAME = ".moved-out-of-music.json"

# Extensions we accept as a person's own sounds.
_AUDIO_EXTS = {".mp3", ".ogg", ".opus", ".flac", ".wav", ".m4a"}

#: The largest sound a person may add (bytes).
MAX_UPLOAD_BYTES = 300 * 1024 * 1024

#: Where Storytime's passages live, inside the sounds folder.
STORIES_SUBDIR = "Stories"

_KEY_RE = re.compile(r"[^a-z0-9 ]+")


@dataclass(frozen=True)
class Sound:
    key: str            # normalized spoken name ("brown noise", "rain on tent")
    title: str          # display/MPD title ("Brown noise")
    filename: str       # file inside the sounds folder
    builtin: bool


# ─── builtin recipes ─────────────────────────────────────────────────────
#
# key → (title, filename stem, noise color, amplitude). The plain noises
# are ffmpeg's; everything with a character of its own is in synth.py.
# Amplitudes put each at -22 LUFS in mono, the level synth.LEVELS sets
# for the rest, so switching sounds never jumps the volume. The seeds
# are fixed so a file is the same every time it is rendered, and stereo
# takes two differently-seeded sources so the channels don't match.

_RECIPES: dict[str, tuple[str, str, str, float]] = {
    "white noise": ("White noise", "white-noise", "white", 0.096),
    "pink noise": ("Pink noise", "pink-noise", "pink", 0.43),
    "brown noise": ("Brown noise", "brown-noise", "brown", 0.47),
}


def recipe_graph(key: str, *, stereo: bool) -> str:
    """The lavfi filtergraph that renders builtin ``key``."""
    _title, _stem, color, amp = _RECIPES[key]
    src = f"anoisesrc=color={color}:amplitude={amp}"
    if not stereo:
        return f"{src}:seed=11"
    return f"{src}:seed=11[l];{src}:seed=12[r];[l][r]amerge=inputs=2"


# Spoken aliases → canonical builtin key.
ALIASES: dict[str, str] = {
    "static": "white noise",
    "soft fan": "fan",
    "fan noise": "fan",
    "the fan": "fan",
    "ocean waves": "ocean",
    "waves": "ocean",
    "the ocean": "ocean",
    "sea": "ocean",
    # natural pack (synth.py)
    "raining": "rain",
    "thunder": "thunderstorm",
    "storm": "thunderstorm",
    "rain storm": "thunderstorm",
    "fire": "campfire",
    "fireplace": "campfire",
    "crackling fire": "campfire",
    "cricket": "crickets",
    "night": "crickets",
    "creek": "stream",
    "river": "stream",
    "brook": "stream",
    "babbling brook": "stream",
}


def folder(sdk) -> Path:
    """The sounds folder: in the plugin's own data folder."""
    return Path(sdk.data_dir) / "sounds"


def sounds_dir(music_dir: str, subdir: str) -> Path | None:
    """The folder in the music library the sounds lived in before 1.5.0,
    or None when the setting isn't a single folder name inside it (blank,
    a path, ``..``): then there is nothing of Sleep's to move."""
    name = str(subdir or "").strip()
    if (not name or name in (".", "..") or "/" in name or "\\" in name
            or ":" in name or Path(name).is_absolute()):
        return None
    return Path(music_dir).expanduser() / name


async def player_url(sdk, room_id: str, path: Path) -> str:
    """What a room's player is handed to play ``path`` (a file in the
    sounds folder): a relay URL on the core, bound to that room."""
    return await sdk.playback.relay_file(room_id, path)


def file_of(sdk, uri: str | None) -> Path | None:
    """The file a room's playing entry stands for, when it is one of ours
    (a relay URL for a file in the sounds folder), else None."""
    target = sdk.playback.relay_target(uri) if uri else None
    if not target:
        return None
    path = Path(target)
    try:
        path.relative_to(Path(os.path.realpath(folder(sdk))))
    except ValueError:
        return None
    return path


def normalize_key(raw: str) -> str:
    """Lowercase, strip punctuation/underscores, collapse spaces —
    'Rain_On-Tent!' → 'rain on tent'."""
    cleaned = _KEY_RE.sub(" ", raw.lower().replace("_", " ").replace("-", " "))
    return " ".join(cleaned.split())


# ─── generation ──────────────────────────────────────────────────────────

def _wanted_params(cfg) -> dict:
    return {
        "recipe_version": RECIPE_VERSION,
        "natural_version": synth.NATURAL_VERSION,
        "file_length_min": int(cfg.file_length_min),
        "stereo": bool(cfg.stereo),
    }


def _read_sidecar(folder: Path) -> dict | None:
    path = folder / SIDECAR_NAME
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


async def _run_ffmpeg(*args: str, timeout: float = 600.0) -> None:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise
    if proc.returncode != 0:
        err = (stderr or b"").decode(errors="replace").strip()[:300]
        raise RuntimeError(f"ffmpeg failed: {err}")


async def _encode_ogg(
    input_args: list[str], out: Path, title: str, *, timeout: float = 600.0
) -> None:
    """Encode to ``<out>.tmp`` and atomically move into place so MPD
    never indexes a half-written file. The temp name ends in ``.tmp``,
    which ffmpeg can't infer a muxer from — ``-f ogg`` pins it."""
    tmp = out.with_suffix(".ogg.tmp")
    await _run_ffmpeg(
        *input_args,
        "-c:a", "libvorbis", "-q:a", "2",
        "-metadata", f"title={title}",
        "-metadata", "artist=Domovoi sleep sounds",
        "-f", "ogg",
        str(tmp),
        timeout=timeout,
    )
    tmp.replace(out)


async def generate_builtins(cfg, folder: Path) -> list[str]:
    """Render every builtin whose file is missing or whose params
    drifted from the sidecar. Returns the keys (re)generated. Raises
    only on total failure (missing ffmpeg surfaces via the system-tool
    probe as a degraded load before this ever runs)."""
    folder.mkdir(parents=True, exist_ok=True)

    wanted = _wanted_params(cfg)
    current = _read_sidecar(folder)
    drifted = current != wanted

    duration_sec = int(cfg.file_length_min) * 60
    channels = "2" if cfg.stereo else "1"
    generated: list[str] = []

    for key, (title, stem, _color, _amp) in _RECIPES.items():
        out = folder / f"{stem}.ogg"
        if out.exists() and not drifted:
            continue
        log.info("sleep: rendering %s (%d min)", title, cfg.file_length_min)
        await _encode_ogg(
            [
                "-f", "lavfi",
                "-i", recipe_graph(key, stereo=bool(cfg.stereo)),
                "-t", str(duration_sec),
                "-ac", channels,
                "-ar", "44100",
            ],
            out, title,
        )
        generated.append(key)

    # The natural pack: numpy renders a temp WAV (streamed, so an hour
    # of audio never lives in memory — but it does briefly live on disk,
    # ~300 MB per hour), ffmpeg encodes it, the WAV is deleted.
    for key, (title, stem, _seed) in synth.NATURAL_SOUNDS.items():
        out = folder / f"{stem}.ogg"
        if out.exists() and not drifted:
            continue
        log.info("sleep: rendering %s (%d min)", title, cfg.file_length_min)
        wav_tmp = folder / f"{stem}.wav.tmp"
        try:
            await asyncio.to_thread(
                synth.render_wav,
                key,
                wav_tmp,
                duration_sec=float(duration_sec),
                stereo=bool(cfg.stereo),
            )
            await _encode_ogg(["-i", str(wav_tmp)], out, title)
            generated.append(key)
        finally:
            wav_tmp.unlink(missing_ok=True)

    (folder / SIDECAR_NAME).write_text(
        json.dumps(wanted, indent=2), encoding="utf-8"
    )
    return generated


# ─── catalog ─────────────────────────────────────────────────────────────

def catalog(folder: Path) -> dict[str, Sound]:
    """key → Sound for everything playable right now: builtins whose
    file exists, plus a person's own audio files (named by their stem).
    Cheap — one directory scan."""
    out: dict[str, Sound] = {}

    builtin_entries = [
        (key, title, stem) for key, (title, stem, _c, _a) in _RECIPES.items()
    ] + [
        (key, title, stem) for key, (title, stem, _s) in synth.NATURAL_SOUNDS.items()
    ]
    builtin_files = {stem for _, _, stem in builtin_entries}
    for key, title, stem in builtin_entries:
        if (folder / f"{stem}.ogg").exists():
            out[key] = Sound(key=key, title=title, filename=f"{stem}.ogg", builtin=True)

    if folder.exists():
        for path in sorted(folder.iterdir()):
            if path.suffix.lower() not in _AUDIO_EXTS:
                continue
            if path.stem in builtin_files:
                continue
            key = normalize_key(path.stem)
            if not key or key in out:
                continue
            out[key] = Sound(
                key=key, title=path.stem, filename=path.name, builtin=False
            )
    return out


def resolve(folder: Path, spoken: str) -> Sound | None:
    """Resolve a spoken sound name against the catalog.

    The voice pattern anchors on a trailing "sounds/noise" word and
    strips it from the capture — so "play white noise" arrives here as
    "white" while the catalog key is "white noise". Try the normalized
    form, both suffixed forms, the de-suffixed form, then aliases.
    """
    cat = catalog(folder)
    key = normalize_key(spoken)

    candidates = [key, f"{key} noise", f"{key} sounds"]
    for suffix in (" noise", " sounds", " sound"):
        if key.endswith(suffix):
            candidates.append(key.removesuffix(suffix))
    for candidate in candidates:
        if candidate in cat:
            return cat[candidate]
        alias = ALIASES.get(candidate)
        if alias and alias in cat:
            return cat[alias]
    return None


def builtin_files() -> set[str]:
    """The file names the built-in sounds render to."""
    return ({f"{stem}.ogg" for _t, stem, _c, _a in _RECIPES.values()}
            | {f"{stem}.ogg" for _t, stem, _s in synth.NATURAL_SOUNDS.values()})


# ─── a person's own sounds ───────────────────────────────────────────────

def upload_name(raw: str) -> str | None:
    """A safe file name for an added sound, or None when it can't be
    one: the base name only, printable, an accepted audio extension,
    not a built-in's file and not hidden."""
    name = unicodedata.normalize("NFC", Path(str(raw or "").replace("\\", "/")).name)
    name = "".join(c for c in name if c.isprintable() and c not in '<>:"|?*').strip()
    stem, ext = os.path.splitext(name)
    if not stem.strip(" .") or name.startswith(".") or ext.lower() not in _AUDIO_EXTS:
        return None
    if len(name.encode("utf-8")) > 200 or name.lower() in builtin_files():
        return None
    if not normalize_key(stem):
        return None
    return name


def remove_own(folder: Path, key: str) -> bool:
    """Delete a person's own sound (never a built-in). False when there
    is no such sound."""
    sound = catalog(folder).get(key)
    if sound is None or sound.builtin:
        return False
    (folder / sound.filename).unlink(missing_ok=True)
    return True


# ─── moving out of the music library (1.5.0) ─────────────────────────────

def _is_old_sounds_folder(old: Path | None, new: Path, music_dir: str | None) -> bool:
    """Whether ``old`` is the folder Sleep itself used before 1.5.0: a real
    folder (not a link) directly inside the music library, still holding
    the sidecar Sleep wrote next to its renders. Anything else is left
    alone, so a music folder that only shares the name is never touched,
    and once the move is done (the sidecar goes last) it never runs again."""
    if old is None or old.is_symlink() or not old.is_dir():
        return False
    real = os.path.realpath(old)
    if real == os.path.realpath(new):
        return False
    if music_dir is not None:
        root = os.path.realpath(Path(music_dir).expanduser())
        if os.path.dirname(real) != root:
            return False
    sidecar = old / SIDECAR_NAME
    return sidecar.is_file() and not sidecar.is_symlink()


def move_out_of_music(old: Path | None, new: Path, music_dir: str | None = None) -> dict[str, int]:
    """Empty the music-library folder the sounds used to live in: the
    rendered built-ins and the sidecar are deleted (they are rendered
    again in ``new``), a person's own audio files and Storytime's
    passages move to ``new``. A file whose name is already taken in
    ``new`` stays where it is. The folder goes if it ends up empty.
    Runs only on Sleep's own old folder (:func:`_is_old_sounds_folder`),
    and the sidecar is deleted last, so it runs once.
    Returns ``{"removed", "moved", "left"}``."""
    out = {"removed": 0, "moved": 0, "left": 0}
    if not _is_old_sounds_folder(old, new, music_dir):
        return out
    new.mkdir(parents=True, exist_ok=True)
    builtins = builtin_files()
    real_old = os.path.realpath(old)
    for sub, dest in ((old, new), (old / STORIES_SUBDIR, new / STORIES_SUBDIR)):
        # No links anywhere: a linked (or junctioned) Stories folder is
        # somebody else's folder and is left alone.
        if sub.is_symlink() or not sub.is_dir():
            continue
        if os.path.realpath(sub) != os.path.join(real_old, *sub.relative_to(old).parts):
            continue
        for path in sorted(sub.iterdir()):
            if not path.is_file() or path.is_symlink() or path.name == SIDECAR_NAME:
                continue
            if sub == old and path.name in builtins:
                path.unlink(missing_ok=True)
                out["removed"] += 1
                continue
            if path.suffix.lower() not in _AUDIO_EXTS and not path.name.endswith(".tmp"):
                out["left"] += 1
                continue
            if path.name.endswith(".tmp"):
                path.unlink(missing_ok=True)
                continue
            target = dest / path.name
            if target.exists():
                out["left"] += 1
                continue
            dest.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(target))
            out["moved"] += 1
    # Last: the mark that this folder was Sleep's. A move cut short runs
    # again at the next start.
    (old / SIDECAR_NAME).unlink(missing_ok=True)
    out["removed"] += 1
    for sub in (old / STORIES_SUBDIR, old):
        if sub.is_symlink():
            continue
        try:
            sub.rmdir()                     # only when empty
        except OSError:
            pass
    return out


def move_out_once(old: Path | None, new: Path, music_dir: str | None,
                  done: Path) -> dict[str, int] | None:
    """The upgrade's move, at most once for this plugin: skipped when
    ``done`` (a file in the plugin's own data folder) says it already ran,
    or when ``new`` already holds a render of this version (the upgrade
    happened before this check existed). ``done`` is written once the move
    step has run, whatever it found, so nothing in the music library can
    start it again. Returns what the move did, or None when skipped."""
    if done.exists() or (new / SIDECAR_NAME).exists():
        if not done.exists():
            done.parent.mkdir(parents=True, exist_ok=True)
            done.write_text(json.dumps({"skipped": True}), encoding="utf-8")
        return None
    moved = move_out_of_music(old, new, music_dir)
    done.parent.mkdir(parents=True, exist_ok=True)
    done.write_text(json.dumps(moved), encoding="utf-8")
    return moved
