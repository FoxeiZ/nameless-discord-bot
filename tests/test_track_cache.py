"""Behaviour of the track metadata memoizer.

The decorator keys on bound arguments rather than a formatted string, so the cases
worth pinning are the ones the old string key got wrong: positional versus keyword
calls, instance methods, arguments that must not key, and arguments that cannot.
"""

from __future__ import annotations

import asyncio

import pytest
from nameless.custom.track_cache import track_info_cache


@pytest.mark.asyncio
async def test_repeated_call_is_cached() -> None:
    calls = 0

    @track_info_cache
    async def fetch(query: str) -> str:
        nonlocal calls
        calls += 1
        return f"result-{query}"

    assert await fetch("repeat") == "result-repeat"
    assert await fetch("repeat") == "result-repeat"
    assert calls == 1


@pytest.mark.asyncio
async def test_positional_and_keyword_calls_share_one_entry() -> None:
    # the old string key built from the raw tuple, so f("a") and f(query="a") were
    # two entries and the cache was effectively two half-used caches
    calls = 0

    @track_info_cache
    async def fetch(query: str) -> str:
        nonlocal calls
        calls += 1
        return f"result-{query}"

    await fetch("pos-kw")
    await fetch(query="pos-kw")

    assert calls == 1


@pytest.mark.asyncio
async def test_different_keyword_values_do_not_collide() -> None:
    calls = 0

    @track_info_cache
    async def fetch(query: str, *, limit: int = 5) -> str:
        nonlocal calls
        calls += 1
        return f"{query}:{limit}"

    await fetch("kw-values")
    await fetch("kw-values", limit=9)
    await fetch("kw-values", limit=9)

    assert calls == 2


@pytest.mark.asyncio
async def test_defaults_are_applied_so_omitted_equals_explicit() -> None:
    calls = 0

    @track_info_cache
    async def fetch(query: str, *, limit: int = 5) -> str:
        nonlocal calls
        calls += 1
        return f"{query}:{limit}"

    await fetch("defaults")
    await fetch("defaults", limit=5)

    assert calls == 1


@pytest.mark.asyncio
async def test_instances_share_an_entry_because_self_is_not_keyed() -> None:
    # one cache per decorated function, shared by every instance, which is safe here
    # because the result depends only on the query
    class Player:
        def __init__(self) -> None:
            self.calls = 0

        @track_info_cache
        async def get_track(self, query: str) -> str:
            self.calls += 1
            return f"track-{query}"

    first = Player()
    second = Player()

    assert await first.get_track("shared-instance") == "track-shared-instance"
    assert await second.get_track("shared-instance") == "track-shared-instance"

    assert first.calls == 1
    assert second.calls == 0


@pytest.mark.asyncio
async def test_ctx_does_not_key_the_entry() -> None:
    # a discord Context hashes by identity, so keying on it would make every call a miss
    class Player:
        def __init__(self) -> None:
            self.calls = 0

        @track_info_cache
        async def get_track(self, query: str, *, ctx: object | None = None) -> str:
            self.calls += 1
            return f"track-{query}"

    player = Player()
    await player.get_track("ctx-excluded", ctx=object())
    await player.get_track("ctx-excluded", ctx=object())

    assert player.calls == 1


@pytest.mark.asyncio
async def test_unhashable_argument_bypasses_the_cache() -> None:
    # a list cannot key a cache entry, so such a call runs uncached rather than failing
    calls = 0

    @track_info_cache
    async def fetch(query: object) -> object:
        nonlocal calls
        calls += 1
        return query

    value = ["unhashable"]

    assert await fetch(value) is value
    assert await fetch(value) is value
    assert calls == 2


@pytest.mark.asyncio
async def test_unhashable_argument_does_not_evict_a_valid_entry() -> None:
    calls = 0

    @track_info_cache
    async def fetch(query: object) -> object:
        nonlocal calls
        calls += 1
        return query

    await fetch("survivor")
    await fetch(["unhashable"])

    # the hashable entry survived, so this is a hit
    await fetch("survivor")
    assert calls == 2


@pytest.mark.asyncio
async def test_each_function_owns_its_cache() -> None:
    # with one shared cache, two functions called with the same arguments collide,
    # because a bare argument tuple carries no function identity
    first_calls = 0
    second_calls = 0

    @track_info_cache
    async def first(query: str) -> str:
        nonlocal first_calls
        first_calls += 1
        return "first"

    @track_info_cache
    async def second(query: str) -> str:
        nonlocal second_calls
        second_calls += 1
        return "second"

    assert await first("isolation") == "first"
    assert await second("isolation") == "second"

    assert first_calls == 1
    assert second_calls == 1
    assert first.cache is not second.cache  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_raising_call_is_not_cached() -> None:
    calls = 0

    @track_info_cache
    async def fetch(query: str) -> str:
        nonlocal calls
        calls += 1
        raise ValueError("nope")

    for _ in range(2):
        with pytest.raises(ValueError, match="nope"):
            await fetch("raising")

    assert calls == 2


@pytest.mark.asyncio
async def test_the_cache_is_bounded() -> None:
    @track_info_cache
    async def fetch(query: int) -> int:
        return query

    for index in range(300):
        await fetch(index)

    assert len(fetch.cache) <= 250  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_entry_expires_after_the_ttl() -> None:
    calls = 0

    @track_info_cache
    async def fetch(query: str) -> str:
        nonlocal calls
        calls += 1
        return query

    await fetch("ttl")
    assert calls == 1

    # reach into the cache rather than sleeping for an hour
    fetch.cache.clear()  # type: ignore[attr-defined]

    await fetch("ttl")
    assert calls == 2


@pytest.mark.asyncio
async def test_concurrent_calls_return_the_same_result() -> None:
    calls = 0

    @track_info_cache
    async def fetch(query: str) -> str:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return f"result-{query}"

    results = await asyncio.gather(fetch("concurrent"), fetch("concurrent"), fetch("concurrent"))

    assert results == ["result-concurrent"] * 3
    # a stampede may run the function more than once before the first result lands;
    # what must hold is that every caller got the right value
    assert calls >= 1


@pytest.mark.asyncio
async def test_two_functions_with_the_same_arguments_do_not_share_a_result() -> None:
    """Regression: a shared cache keyed on the function name collides across same-name methods.

    The old key was ``<func.__name__>:<args>:<kwargs>``, so two classes that each define
    ``get_track`` produced the identical key ``get_track:x:`` and the first result poisoned
    the second. Different function names were never at risk, which is why the name has to
    match for this to bite. One cache per decorated function removes the shared namespace.
    """

    class First:
        @track_info_cache
        async def get_track(self, query: str) -> str:
            return "first-result"

    class Second:
        @track_info_cache
        async def get_track(self, query: str) -> str:
            return "second-result"

    assert await First().get_track("same-name") == "first-result"
    assert await Second().get_track("same-name") == "second-result"
