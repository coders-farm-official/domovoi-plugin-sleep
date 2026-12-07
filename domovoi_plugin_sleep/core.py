"""Core-process entry point: ``register(ctx)``.

Wires, in order:

* config (``SLEEP_*`` FieldSpecs) — everything below reads it;
* the ``sleep`` now-playing source + matcher (explicit calls the
  manifest's declared capabilities are contract-checked against);
* the SleepHandler at band 275 (play / stop / list by voice);
* the timer poll worker (timer enforcement + session reconciliation);
* the story writer poll worker (Storytime: stories.py);
* the ``sleep_generator`` startup hook — moves anything still in the
  music library's old sounds folder out (once, on the upgrade to 1.5.0),
  then renders any missing/drifted sound files into the plugin's data
  folder. First run takes a few minutes (11 sounds x file_length); the
  handler answers honestly ("not generated yet") until it lands. Fully
  offline, so no ``requires_online``;
* the core HTTP router (``/v1/plugins/sleep/...``) — play/stop are
  daily-use ``device_endpoint`` actions (the household token any paired
  browser, phone or satellite sends, or an admin Bearer — the same tier
  radio's play takes); regeneration is admin-gated. The session read
  (``/state``) is device tier too: it says which rooms have somebody
  asleep and until when.

Import discipline: nothing heavy — ffmpeg runs as a subprocess inside
the hook/endpoint bodies.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from domovoi import sdk as domovoi_sdk
from domovoi.sdk import PluginSDK, device_endpoint

from domovoi_plugin_sleep import SCHEMA, sessions, sounds, stories
from domovoi_plugin_sleep.handlers.sleep import SleepHandler
from domovoi_plugin_sleep.settings import SLEEP_FIELDSPECS, SleepSettings
from domovoi_plugin_sleep.workers.story_writer import StoryWriter
from domovoi_plugin_sleep.workers.timer import SleepTimer

log = logging.getLogger(__name__)

# Domovoi 1.6.0 (SDK 1.27): the web side's two stream routes are loaded BY
# URL and ask GET /sounds/files with the caller's own credential (the
# media cookie, for an <audio>), so that hop is marked too: the cookie
# opens only marked routes. An older core loads the plugin as before.
# (A plain alias first: an older core's install check reads
# ``by_url = device_endpoint`` but not a conditional expression.)
by_url = device_endpoint
if getattr(domovoi_sdk, "DEVICE_ENDPOINT_BY_URL", False):
    by_url = device_endpoint(by_url=True)


def register(ctx: Any) -> None:
    sdk: PluginSDK = ctx.sdk

    # ── Config first — everything below reads sdk.config. ──────────────
    ctx.add_config(SleepSettings, SLEEP_FIELDSPECS)

    # ── Now-playing plane: source + file-prefix matcher. ────────────────
    sdk.now_playing.register_source(sessions.NOW_PLAYING_SOURCE)
    sdk.now_playing.register_matcher(
        sessions.NOW_PLAYING_SOURCE, _make_matcher(sdk)
    )

    # ── Voice plane. ────────────────────────────────────────────────────
    ctx.add_handler(SleepHandler(sdk))

    # ── Background work. ────────────────────────────────────────────────
    ctx.add_worker(SleepTimer(sdk))
    ctx.add_worker(StoryWriter(sdk))

    async def _generate() -> None:
        """Render missing/drifted sounds, then the MPD rescan fan-out.
        Under stubs (test cores) nothing touches disk or ffmpeg.
        ``regen_running`` is set here too — not just in /regenerate — so
        the dashboard's "rendering…" card and its poll cover the first
        boot, when this render is the whole page's story."""
        if sdk.core_config.use_stubs:
            return
        sdk.state["regen_running"] = True
        try:
            await _move_out_of_music(sdk)
            generated = await sounds.generate_builtins(
                sdk.config, sounds.folder(sdk)
            )
        finally:
            sdk.state["regen_running"] = False
        if generated:
            log.info("sleep: generated %d sound(s): %s",
                     len(generated), ", ".join(generated))

    ctx.add_startup_hook(
        _generate, name="sleep_generator", after="core.db_ready",
    )

    # ── HTTP (core-side endpoints). ─────────────────────────────────────
    ctx.add_router(_build_core_router(sdk))

    log.info("sleep plugin registered (band 275, timer worker + generator hook)")


async def _move_out_of_music(sdk: PluginSDK) -> None:
    """The upgrade to 1.5.0: the sounds leave the music library. The
    room players are told to rescan so the old files leave their
    databases too."""
    music_dir = sdk.core_config.music_dir
    old = sounds.sounds_dir(music_dir, sdk.config.sounds_subdir)
    moved = await asyncio.to_thread(
        sounds.move_out_once, old, sounds.folder(sdk), music_dir,
        Path(sdk.data_dir) / sounds.MOVE_DONE_NAME,
    )
    if moved is None:
        return                      # done before, never again
    if moved["removed"] or moved["moved"]:
        log.info("sleep: moved out of the music library: %d deleted (rendered "
                 "again here), %d moved, %d left", moved["removed"],
                 moved["moved"], moved["left"])
        sdk.state["moved_out"] = moved
        await sdk.playback.update_library_all_rooms()
    elif moved["left"]:
        sdk.state["moved_out"] = moved


# ─── Now-playing matcher ──────────────────────────────────────────────────


def _make_matcher(sdk: PluginSDK):
    async def match_now_playing(
        session: Any,
        *,
        mpd_file: str | None = None,
        title: str | None = None,
        **_: Any,
    ) -> dict[str, Any] | None:
        """Attribute a room's playing file to a sleep sound: a relay URL
        for a file in the sounds folder; enrich from the active session
        row when one matches. NOTE: this session has the CORE
        search_path, so the plugin table is schema-qualified."""
        path = sounds.file_of(sdk, mpd_file)
        if path is None:
            return None
        row = (
            await session.execute(
                text(
                    f"SELECT room_id, sound_key, title FROM "
                    f"{SCHEMA}.sleep_sessions "
                    "WHERE mpd_uri = :uri AND active LIMIT 1"
                ),
                {"uri": mpd_file},
            )
        ).first()
        return {
            "kind": "sleep",
            "sound": row[1] if row else None,
            "title": (row[2] if row else None) or title or path.stem,
        }

    return match_now_playing


# ─── The plugin's core router (/v1/plugins/sleep/...) ────────────────────
#
# play/stop opt OUT of the admin gate — they are the same daily-use
# actions the voice paths perform (listed on the install preview).
# Regeneration mutates files on disk -> stays admin-gated.
# NOTE: /state, not /status — core owns GET /v1/plugins/{slug}/status.


class PlayBody(BaseModel):
    room_id: str = Field(..., min_length=1)
    sound: str = Field(..., min_length=1)
    minutes: int | None = Field(default=None, ge=0, le=1440)


class StopBody(BaseModel):
    room_id: str = Field(..., min_length=1)
    fade: bool = False


class StoryBody(BaseModel):
    # None: a story the browser plays itself (the server's voice).
    room_id: str | None = Field(default=None, min_length=1, max_length=120)
    size: str | None = None
    minutes: int | None = Field(default=None, ge=1, le=180)
    premise: str = Field(default="", max_length=500)
    tone: str = "cozy"
    audience: str = "kids"
    bed_sound: str | None = None


class RemoveBody(BaseModel):
    key: str = Field(..., min_length=1, max_length=200)


class IdeasBody(BaseModel):
    tone: str = "cozy"
    audience: str = "kids"
    hint: str = Field(default="", max_length=200)


def _build_core_router(sdk: PluginSDK) -> APIRouter:
    router = APIRouter()

    @router.get("/sounds")
    async def list_sounds():
        """The built-in sounds and the page's settings. A household's own
        recordings, the file names and the folder are in ``/sounds/files``,
        a household read."""
        folder = sounds.folder(sdk)
        cat = sounds.catalog(folder)
        return {
            "sounds": [
                {
                    "key": s.key,
                    "title": s.title,
                    "builtin": s.builtin,
                }
                for s in cat.values() if s.builtin
            ],
            "generating": sdk.state.get("regen_running", False),
            # What the upgrade to 1.5.0 did with the old folder in the
            # music library (None when there was nothing to do).
            "moved_out": sdk.state.get("moved_out"),
            "max_upload_bytes": sounds.MAX_UPLOAD_BYTES,
            # The page's two settings, so the dashboard's overview needs no
            # session read to show them (``/state`` is device tier).
            "defaults": {
                "default_timer_min": int(sdk.config.default_timer_min),
                "file_length_min": int(sdk.config.file_length_min),
            },
        }

    @router.get("/sounds/files")
    @by_url                 # where the household's files live on this server
    async def sound_files():
        """The sounds folder and each sound's file, for the web process's
        browser stream and upload routes (same host, separate process: it
        can read the files but doesn't know the plugin's data folder). It
        calls this with the caller's own credential."""
        folder = sounds.folder(sdk)
        return {
            "dir": str(folder),
            "sounds": [
                {"key": s.key, "title": s.title, "builtin": s.builtin,
                 "filename": s.filename}
                for s in sounds.catalog(folder).values()
            ],
        }

    @router.post("/sounds/remove")
    @device_endpoint        # a household's own sound, added from the page
    async def remove_sound(body: RemoveBody):
        """Delete a sound a person added (never a built-in). A room
        playing it keeps going to the end of its relay; the next play
        finds it gone."""
        if not sounds.remove_own(sounds.folder(sdk), body.key):
            raise HTTPException(status_code=404, detail=f"no added sound {body.key!r}")
        return {"ok": True, "key": body.key}

    @router.get("/state")
    @device_endpoint        # who is asleep in which room, and until when
    async def sleep_state():
        """Every active sleep session (room, sound, started_at, stop_at)
        plus the defaults. Device tier: a session list is presence — it
        says which rooms have somebody asleep right now — and that is a
        paired device's read (REV-14)."""
        return {
            "sessions": [_session_payload(s) for s in await sessions.active_sessions(sdk)],
            "default_timer_min": int(sdk.config.default_timer_min),
            "file_length_min": int(sdk.config.file_length_min),
        }

    @router.post("/play")
    @device_endpoint        # daily household action: the household token
    async def play(body: PlayBody):
        sound = sounds.resolve(sounds.folder(sdk), body.sound)
        if sound is None:
            raise HTTPException(status_code=404, detail=f"unknown sound {body.sound!r}")
        resp = await sessions.start(
            sdk, room_id=body.room_id, sound=sound, timer_min=body.minutes,
        )
        if resp.music_action != "start":
            raise HTTPException(status_code=502, detail=resp.text)
        # No voice turn carries this to the room: tell its satellite.
        await sessions.deliver(sdk, resp, body.room_id)
        return {"ok": True, "room_id": body.room_id, "sound": sound.key}

    @router.post("/stop")
    @device_endpoint
    async def stop(body: StopBody):
        """Stop the sleep sound this plugin started. A room with no
        sleep session is a 404 and its playback is left alone — the
        voice path checks the same thing before it speaks."""
        if await sessions.active_session(sdk, body.room_id) is None:
            raise HTTPException(
                status_code=404,
                detail=f"no sleep sound is playing in {body.room_id}",
            )
        resp = await sessions.stop(sdk, body.room_id, fade=body.fade)
        await sessions.deliver(sdk, resp, body.room_id)
        return {"ok": True, "room_id": body.room_id}

    # ── Storytime ──────────────────────────────────────────────────────
    # Starting and stopping a story are household actions like play and
    # stop (device tier). The writer worker does the slow part.

    @router.post("/stories")
    @device_endpoint
    async def story_start(body: StoryBody):
        minutes = body.minutes or stories.size_minutes(body.size)
        try:
            story = await stories.start(
                sdk, room_id=body.room_id, minutes=minutes,
                premise=body.premise, tone=body.tone, audience=body.audience,
                bed_sound=body.bed_sound,
            )
        except stories.StoryError as e:
            raise HTTPException(status_code=409, detail=str(e))
        return {"ok": True, "story": _session_payload(story)}

    @router.post("/stories/ideas")
    @device_endpoint
    async def story_ideas(body: IdeasBody):
        try:
            found = await stories.ideas(
                sdk, tone=body.tone, audience=body.audience, hint=body.hint,
            )
        except stories.StoryError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except Exception as e:  # noqa: BLE001 - the model is down or slow
            log.warning("sleep: story ideas failed: %s", e)
            raise HTTPException(status_code=502, detail="the story model didn't answer")
        return {"ideas": found}

    @router.post("/stories/{story_id}/stop")
    @device_endpoint
    async def story_stop(story_id: int):
        story = await stories.stop(sdk, story_id)
        if story is None:
            raise HTTPException(status_code=404, detail="no such story")
        return {"ok": True, "story": _session_payload(story)}

    @router.post("/regenerate")
    async def regenerate():
        """Re-render every builtin from scratch (admin; runs in the
        background — rendering is minutes, not milliseconds)."""
        if sdk.state.get("regen_running"):
            return {"ok": True, "already_running": True}

        async def _run() -> None:
            sdk.state["regen_running"] = True
            try:
                folder = sounds.folder(sdk)
                sidecar = folder / sounds.SIDECAR_NAME
                if sidecar.exists():
                    sidecar.unlink()
                await sounds.generate_builtins(sdk.config, folder)
            except Exception:  # noqa: BLE001 — background isolation
                log.exception("sleep: regeneration failed")
            finally:
                sdk.state["regen_running"] = False

        asyncio.create_task(_run())
        return {"ok": True, "started": True}

    return router


def _session_payload(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        if k == "mpd_uri":
            continue                 # a relay URL: the room's player's own

        out[k] = v.isoformat() if hasattr(v, "isoformat") else v
    return out
