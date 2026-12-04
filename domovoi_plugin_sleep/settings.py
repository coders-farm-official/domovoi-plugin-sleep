"""Sleep-sounds plugin settings — env prefix ``SLEEP_``.

Values persist to ``~/.domovoi/plugins/sleep.env`` via the core config
bridge; OS env vars shadow the file (documented core-wide caveat).

Generation-shape fields (file length, stereo) are ``restart`` tier: the
``sleep_generator`` startup hook compares them against the sidecar the
last generation wrote and regenerates only what drifted.
"""

from __future__ import annotations

import dataclasses

from pydantic_settings import BaseSettings, SettingsConfigDict

from domovoi.sdk import FieldSpec


def _range(lo: float | None = None, hi: float | None = None) -> dict:
    """``min=`` / ``max=`` for a number setting, on a core whose FieldSpec
    takes them (SDK 1.24: the core refuses a save outside the range). An
    older core's FieldSpec has neither, and gets nothing."""
    names = {f.name for f in dataclasses.fields(FieldSpec)}
    return {k: v for k, v in (("min", lo), ("max", hi)) if v is not None and k in names}


class SleepSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SLEEP_", env_file_encoding="utf-8", extra="ignore"
    )

    # ── Sounds ──────────────────────────────────────────────────────────
    # Where in the music library the sounds lived before 1.5.0: emptied
    # once on the upgrade (sounds.move_out_of_music). The sounds now live
    # in the plugin's own data folder and play through the core's relay.
    sounds_subdir: str = "Ambient sounds"
    # Length of each generated file, minutes. Also the hard ceiling on a
    # session: MPD simply reaches the end of the file and stops, so a
    # crashed timer can never leave noise running until morning.
    file_length_min: int = 60
    # Stereo doubles the disk footprint; satellites are mono speakers.
    stereo: bool = False

    # ── Timers ──────────────────────────────────────────────────────────
    # Default sleep timer when none is spoken. 0 = play to file end.
    default_timer_min: int = 45
    # Fade length before a timed stop. 0 = hard stop.
    fade_out_sec: float = 20.0
    # Timer-enforcement tick. Also bounds fade granularity.
    timer_interval_sec: float = 5.0
    timer_enabled: bool = True

    # ── Storytime ───────────────────────────────────────────────────────
    # The writer worker: writes stories a passage at a time with the
    # house's Q&A model, staying a few minutes ahead of the listener.
    story_enabled: bool = True
    story_interval_sec: float = 5.0


SLEEP_FIELDSPECS: list[FieldSpec] = [
    FieldSpec(
        name="sounds_subdir", label="Old sounds folder",
        help="The folder in your music library the sounds lived in before "
             "Sleep 1.5.0. Sleep empties it once on the upgrade: your own "
             "recordings and stories move into Sleep's own folder, its "
             "renders are made again there. Add new sounds from the Sleep page.",
        group="Sounds", kind="text", tier="restart",
    ),
    FieldSpec(
        name="file_length_min", **_range(1, 720), label="Sound length (minutes)",
        help="How long each generated sound plays before stopping on its "
             "own. Longer files use more disk (roughly 30 MB per hour per "
             "sound). Regenerated on next core restart.",
        group="Sounds", kind="int", tier="restart",
    ),
    FieldSpec(
        name="stereo", label="Stereo",
        help="Generate stereo files (double the disk). Satellite speakers "
             "are mono — leave off unless a stereo player uses them.",
        group="Sounds", kind="bool", tier="restart",
    ),
    FieldSpec(
        name="default_timer_min", **_range(0, 720), label="Default sleep timer (minutes)",
        help="Used when no duration is spoken ('play brown noise'). "
             "0 plays to the end of the file.",
        group="Timers", kind="int",
    ),
    FieldSpec(
        name="fade_out_sec", **_range(0, 600), label="Fade-out (seconds)",
        help="Gentle volume ramp before a timed stop. 0 stops abruptly.",
        group="Timers", kind="float",
    ),
    FieldSpec(
        name="timer_enabled", label="Timer worker",
        help="Enforces sleep timers and cleans up finished sessions.",
        group="Timers", kind="bool", tier="restart",
    ),
    FieldSpec(
        name="timer_interval_sec", **_range(1, 60), label="Timer tick (seconds)",
        help="How often timers are checked.",
        group="Timers", kind="float",
    ),
    FieldSpec(
        name="story_enabled", label="Storytime",
        help="AI bedtime stories that run as long as you ask, written by "
             "the house's Q&A model and read in the room's voice. Needs "
             "the AI features on.",
        group="Storytime", kind="bool", tier="restart",
    ),
    FieldSpec(
        name="story_interval_sec", **_range(1, 60), label="Story writer tick (seconds)",
        help="How often the writer checks whether a story needs its next "
             "passage.",
        group="Storytime", kind="float",
    ),
]
