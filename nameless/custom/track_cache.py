from __future__ import annotations

import functools
import inspect
import logging
from typing import TYPE_CHECKING, Any

import cachetools

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

__all__ = ["track_info_cache"]

_CACHE_MAX_SIZE = 250
_CACHE_TTL = 3600

# parameters left out of the cache key: `self`, and the discord invocation context,
# which hashes by identity so including it would make every call a miss
_EXCLUDED_PARAMS = frozenset({"self", "ctx"})


def track_info_cache[**P, R](func: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Memoize an async function on its arguments, per function.

    Each decorated function owns a bounded ``TTLCache``, exposed as ``wrapper.cache``
    so a caller can clear or inspect it. Results are keyed on the bound arguments, so
    a positional and a keyword call of the same values share one entry.

    Two obligations on callers:

    - Do not mutate a returned value. Every caller of a key receives the same object,
      so an in-place edit corrupts the cached entry.
    - Arguments must be hashable. A call with an unhashable argument is run without
      memoization rather than rejected, so such a call still returns the right value;
      it simply is not cached.

    This wraps rather than using ``cachetools.cached``, which cannot memoize a
    coroutine function: it stores the coroutine object, and the second awaiter of a
    key raises ``RuntimeError: cannot reuse already awaited coroutine``.
    """
    cache: cachetools.TTLCache[Any, Any] = cachetools.TTLCache(maxsize=_CACHE_MAX_SIZE, ttl=_CACHE_TTL)
    signature = inspect.signature(func)

    @functools.wraps(func)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        key = _build_cache_key(signature, args, kwargs)

        if key is not None and key in cache:
            logging.debug("Cache hit for %s with key: %s", func.__name__, key)
            return cache[key]

        result = await func(*args, **kwargs)

        if key is not None:
            cache[key] = result
            logging.debug("Cached result for %s with key: %s", func.__name__, key)

        return result

    wrapper.cache = cache  # type: ignore[attr-defined]
    return wrapper


def _build_cache_key(
    signature: inspect.Signature,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> tuple[Any, ...] | None:
    """A hashable key for the call, or ``None`` when it cannot be memoized.

    Binding to the signature and applying defaults is what makes the two call forms
    agree: ``f("q")`` and ``f(query="q")`` bind to the same argument mapping. The old
    string form built its key from the raw argument tuple, so those two produced
    different keys and each occupied its own entry.
    """
    try:
        bound = signature.bind(*args, **kwargs)
    except TypeError:
        # the call does not match the signature, so let the function raise on its own
        return None

    bound.apply_defaults()

    key = tuple((name, value) for name, value in bound.arguments.items() if name not in _EXCLUDED_PARAMS)

    try:
        hash(key)
    except TypeError:
        return None

    return key
