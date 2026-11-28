"""Tests for the JSON files of the searches."""

from __future__ import annotations

import asyncio
from pathlib import Path

from flight_prices_engine.store import Store


async def test_saves_of_one_search_at_once_keep_the_last(tmp_path: Path) -> None:
    # Ryanair and Google can save the same search together: they used to share state.tmp.
    store = Store(tmp_path)
    await asyncio.gather(*(store.save_state("first", {"round": number}) for number in range(30)))
    assert await store.load_state("first") == {"round": 29}
    assert not list((tmp_path / "searches" / "first").glob("*.tmp"))
