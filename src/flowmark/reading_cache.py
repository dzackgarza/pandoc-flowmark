"""What the rules and passes keep of the texts that they have read.

The rules and passes of one run ask for the same readings of one text many times, and a
worker of `flowmark-server` lints a text again when only its context has changed. So a
reading is kept. A worker stays alive, and the reading of a text takes hundreds of times
the memory of the text, so what is kept is limited by the length of the texts and not
only by their number.
"""

from __future__ import annotations

import functools
import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import cast

TEXTS_KEPT = 8
CHARACTERS_KEPT = 400_000
"""The texts that each reading keeps, and their length together. The newest text is always kept."""

type _Key = tuple[object, ...]

_forgetters: list[Callable[[], None]] = []


def _length(key: _Key) -> int:
    return sum(len(part) for part in key if isinstance(part, str))


def kept_reading[**P, R](read: Callable[P, R]) -> Callable[P, R]:
    """Keep the last results of `read`, a function of a text, within the limits above."""
    kept: OrderedDict[_Key, R] = OrderedDict()
    lock = threading.Lock()

    def trim(always_kept: int) -> None:
        characters = sum(map(_length, kept))
        while len(kept) > always_kept and (len(kept) > TEXTS_KEPT or characters > CHARACTERS_KEPT):
            key, _ = kept.popitem(last=False)
            characters -= _length(key)

    @functools.wraps(read)
    def reading(*args: P.args, **kwargs: P.kwargs) -> R:
        if kwargs:
            raise TypeError(f"{read.__name__} takes positional arguments")
        with lock:
            if args in kept:
                kept.move_to_end(args)
                return kept[args]
        result = read(*args, **kwargs)
        with lock:
            kept[args] = result
            trim(1)
        return result

    def forget() -> None:
        with lock:
            trim(0)

    _forgetters.append(forget)
    return cast(Callable[P, R], reading)


def forget_large_readings() -> None:
    """Forget the newest readings too where their text alone is over the limit."""
    for forget in _forgetters:
        forget()


__all__ = ("forget_large_readings", "kept_reading")
