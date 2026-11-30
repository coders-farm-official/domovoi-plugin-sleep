"""How many stories the house tells at once, and where.

A story keeps the house's model, voice and encoder busy for as long as it
runs, and its row outlives a restart. So a story starts only in a room the
house has, a room tells one story at a time, browsers get a couple, and
the whole house only so many; past that the person is told why, by voice
too. The page's "surprise me" asks the model one request at a time.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from domovoi.db.session import engine

from domovoi_plugin_sleep import core as core_mod
from domovoi_plugin_sleep import stories
from domovoi_plugin_sleep.handlers import sleep as handler_mod

from conftest import requires_db

ROOMS = [f"room{i}" for i in range(stories.MAX_LIVE_STORIES + 2)]


@pytest.fixture
def limits_env(live_sdk):
    sdk = live_sdk
    sdk.core_config = SimpleNamespace(
        music_dir=sdk.core_config.music_dir, use_stubs=True, ai_features=True,
        ollama_url="http://127.0.0.1:11434", ollama_model="llama3.2:3b",
    )
    sdk.playback.known_rooms = set(ROOMS)
    return sdk


async def _story_rows() -> int:
    async with engine.begin() as conn:
        return (await conn.execute(text("SELECT COUNT(*) FROM plugin_sleep.stories"))).scalar()


async def _live() -> int:
    async with engine.begin() as conn:
        return (await conn.execute(text(
            "SELECT COUNT(*) FROM plugin_sleep.stories "
            "WHERE status IN ('writing', 'playing')"
        ))).scalar()


@requires_db
@pytest.mark.asyncio
async def test_a_room_the_house_doesnt_have_is_refused_before_anything_is_written(limits_env):
    with pytest.raises(stories.StoryError, match="don't know a room called nowhere"):
        await stories.start(limits_env, room_id="nowhere", minutes=10)
    assert await _story_rows() == 0


@requires_db
@pytest.mark.asyncio
async def test_a_room_lookup_that_fails_is_refused(limits_env):
    async def broken(_room):
        raise RuntimeError("the database is away")

    limits_env.playback.ensure_room = broken
    with pytest.raises(stories.StoryError, match="couldn't check that room"):
        await stories.start(limits_env, room_id="room0", minutes=10)
    assert await _story_rows() == 0


@requires_db
@pytest.mark.asyncio
async def test_browsers_get_a_couple_of_stories(limits_env):
    for _ in range(stories.MAX_BROWSER_STORIES):
        await stories.start(limits_env, room_id=None, minutes=180)
    with pytest.raises(stories.StoryError) as e:
        await stories.start(limits_env, room_id=None, minutes=180)
    assert str(e.value) == stories.TOO_MANY_BROWSER_STORIES
    assert await _live() == stories.MAX_BROWSER_STORIES


@requires_db
@pytest.mark.asyncio
async def test_the_house_tells_only_so_many_stories_at_once(limits_env):
    for room in ROOMS[:stories.MAX_LIVE_STORIES]:
        await stories.start(limits_env, room_id=room, minutes=10)
    extra = ROOMS[stories.MAX_LIVE_STORIES]
    with pytest.raises(stories.StoryError) as e:
        await stories.start(limits_env, room_id=extra, minutes=10)
    assert str(e.value) == stories.TOO_MANY_STORIES
    with pytest.raises(stories.StoryError):
        await stories.start(limits_env, room_id=None, minutes=10)
    # A room that already has a story can still swap it for a new one.
    again = await stories.start(limits_env, room_id=ROOMS[0], minutes=20)
    assert again["minutes"] == 20
    assert await _live() == stories.MAX_LIVE_STORIES


@requires_db
@pytest.mark.asyncio
async def test_starts_at_the_same_moment_still_respect_the_limit(limits_env):
    results = await asyncio.gather(
        *(stories.start(limits_env, room_id=None, minutes=10) for _ in range(5)),
        return_exceptions=True,
    )
    refused = [r for r in results if isinstance(r, stories.StoryError)]
    assert len(refused) == 5 - stories.MAX_BROWSER_STORIES
    assert await _live() == stories.MAX_BROWSER_STORIES


@requires_db
@pytest.mark.asyncio
async def test_storytime_switched_off_starts_nothing(limits_env):
    limits_env.config.story_enabled = False
    with pytest.raises(stories.StoryError, match="switched off"):
        await stories.start(limits_env, room_id="room0", minutes=10)
    assert await _story_rows() == 0


@requires_db
@pytest.mark.asyncio
async def test_a_spoken_request_past_the_limit_gets_a_plain_answer(limits_env):
    """'Tell me a story' in a room still works; when the house is full the
    room hears why instead of nothing."""
    from domovoi.sdk import Context

    h = handler_mod.SleepHandler(limits_env)
    m = handler_mod._STORY_PLAIN_RE.match("tell me a story")
    ok = await h._story_plain_from_match(m, Context(room_id="room0"), None)
    assert "It'll start in a moment" in ok.text
    for room in ROOMS[1:stories.MAX_LIVE_STORIES]:
        await stories.start(limits_env, room_id=room, minutes=10)
    full = await h._story_plain_from_match(m, Context(room_id=ROOMS[-1]), None)
    assert full.text == stories.TOO_MANY_STORIES


# ─── no database ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_story_ideas_are_one_request_at_a_time(stub_sdk, monkeypatch):
    stub_sdk.core_config = SimpleNamespace(ai_features=True, use_stubs=True)
    release = asyncio.Event()
    calls = 0

    async def slow_generate(_sdk, prompt, *, max_tokens, temperature=0.8):
        nonlocal calls
        calls += 1
        await asyncio.wait_for(release.wait(), timeout=5)
        return "A sleepy otter floats home under the stars."

    monkeypatch.setattr(stories, "generate", slow_generate)
    first = asyncio.create_task(stories.ideas(stub_sdk))
    await asyncio.sleep(0)
    with pytest.raises(stories.StoryError, match="still thinking"):
        await stories.ideas(stub_sdk)
    release.set()
    assert await first
    assert calls == 1
    assert await stories.ideas(stub_sdk)          # free again once it answered


def test_a_room_name_has_a_length_limit(stub_sdk):
    app = FastAPI()
    app.include_router(core_mod._build_core_router(stub_sdk), prefix="/v1/plugins/sleep")
    resp = TestClient(app).post("/v1/plugins/sleep/stories",
                                json={"room_id": "r" * 121, "minutes": 10})
    assert resp.status_code == 422


# ─── stories already live when the writer starts ─────────────────────────


async def _insert(room, *, age_min=0, segments=0, status="writing") -> int:
    async with engine.begin() as conn:
        return (await conn.execute(text(
            "INSERT INTO plugin_sleep.stories (room_id, minutes, status, segments, created_at) "
            "VALUES (:room, 10, :status, :seg, NOW() - make_interval(mins => :age)) "
            "RETURNING id"
        ), {"room": room, "status": status, "seg": segments, "age": age_min})).scalar()


async def _status(story_id) -> str:
    async with engine.begin() as conn:
        return (await conn.execute(text(
            "SELECT status FROM plugin_sleep.stories WHERE id = :i"), {"i": story_id})).scalar()


@requires_db
@pytest.mark.asyncio
async def test_stories_live_before_the_writer_started_meet_the_same_rules(limits_env):
    """Rows written before this version (or before a restart) are not all
    worked through: a made-up room, a first passage nobody waited for, and
    anything past the limits are stopped; the newest are kept."""
    ghost = await _insert("nowhere")
    stale = await _insert("room0", age_min=60)
    rooms = [await _insert(r) for r in ROOMS[1:1 + stories.MAX_LIVE_STORIES]]
    browsers = [await _insert(None, status="playing", segments=1) for _ in range(3)]
    stopped = set(await stories.resume_check(limits_env))
    # Two browsers at most, six in all, the newest kept.
    assert stopped == {ghost, stale, browsers[0], rooms[0], rooms[1]}
    assert await _live() == stories.MAX_LIVE_STORIES
    assert await _status(rooms[-1]) == "writing"
    assert await _status(browsers[-1]) == "playing"


@requires_db
@pytest.mark.asyncio
async def test_the_writer_checks_what_it_resumes_once(limits_env, monkeypatch):
    calls = 0

    async def counted(sdk):
        nonlocal calls
        calls += 1
        return []

    monkeypatch.setattr(stories, "resume_check", counted)
    await stories.tick(limits_env)
    await stories.tick(limits_env)
    assert calls == 1


@requires_db
@pytest.mark.asyncio
async def test_a_padded_room_name_is_stored_as_the_room(limits_env):
    first = await stories.start(limits_env, room_id="  room0 ", minutes=10)
    assert first["room_id"] == "room0"
    await stories.start(limits_env, room_id="room0", minutes=20)
    assert await _live() == 1                       # the same room: replaced
    with pytest.raises(stories.StoryError):
        await stories.start(limits_env, room_id="   ", minutes=10)
    with pytest.raises(stories.StoryError, match="too long"):
        await stories.start(limits_env, room_id="r" * 121, minutes=10)


@requires_db
@pytest.mark.asyncio
async def test_replacing_a_story_before_it_starts_keeps_no_row(limits_env):
    for _ in range(5):
        await stories.start(limits_env, room_id="room0", minutes=10)
    assert await _story_rows() == 1


@requires_db
@pytest.mark.asyncio
async def test_finished_stories_are_tidied_with_storytime_off(limits_env):
    """The sleep timer tidies too, so audio and text go on time with the
    story writer switched off."""
    from domovoi_plugin_sleep.workers.timer import SleepTimer

    old = await _insert(None, status="done")
    async with engine.begin() as conn:
        await conn.execute(text(
            "UPDATE plugin_sleep.stories SET ended_at = NOW() - interval '31 days' "
            "WHERE id = :i"), {"i": old})
    limits_env.config.story_enabled = False
    await SleepTimer(limits_env).tick()
    assert await _story_rows() == 0


@pytest.mark.asyncio
async def test_surprise_me_with_storytime_off_asks_no_model(stub_sdk, monkeypatch):
    stub_sdk.core_config = SimpleNamespace(ai_features=True, use_stubs=True)
    stub_sdk.config.story_enabled = False

    async def no_model(*a, **kw):
        raise AssertionError("the model was asked")

    monkeypatch.setattr(stories, "generate", no_model)
    with pytest.raises(stories.StoryError, match="switched off"):
        await stories.ideas(stub_sdk)
