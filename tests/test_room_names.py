"""The room list Sleep matches spoken rooms against: every room with a
music player, with its name from Settings -> Rooms (Domovoi 1.5.0's
``rooms`` table), read from the real core tables on the test DB."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from domovoi.sdk.facade import PluginDB

from domovoi_plugin_sleep.handlers.sleep import SleepHandler
from tests.conftest import requires_db

pytestmark = [pytest.mark.asyncio, requires_db]


async def test_known_rooms_carry_their_names(stub_sdk) -> None:
    async with PluginDB("sleep").session_scope() as s:
        await s.execute(text(
            "INSERT INTO public.mpd_rooms (room_id, control_port, http_port, container_name) "
            "VALUES ('rmname_a', 16651, 18051, 'test-mpd-rmname-a'), "
            "       ('rmname_b', 16652, 18052, 'test-mpd-rmname-b') "
            "ON CONFLICT (room_id) DO NOTHING"))
        await s.execute(text(
            "INSERT INTO public.rooms (room_id, name) VALUES ('rmname_a', 'Bedroom') "
            "ON CONFLICT (room_id) DO UPDATE SET name = EXCLUDED.name"))
    try:
        handler = SleepHandler(stub_sdk)
        async with PluginDB("sleep").session_scope() as s:
            rooms = dict(await handler._known_rooms(s))
            assert rooms["rmname_a"] == "Bedroom"
            assert rooms["rmname_b"] is None          # a player with no room row
            assert await handler._resolve_room(s, None, "the bedroom") == ("rmname_a", "")
    finally:
        async with PluginDB("sleep").session_scope() as s:
            await s.execute(text("DELETE FROM public.rooms WHERE room_id LIKE 'rmname_%'"))
            await s.execute(text("DELETE FROM public.mpd_rooms WHERE room_id LIKE 'rmname_%'"))
