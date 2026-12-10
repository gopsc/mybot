"""Byte length under the action output collector's compact UTF-8 JSON encoder."""
from __future__ import annotations

from functools import lru_cache
import math
import re

from .security import dumps

_escape = re.compile(r'["\\\x00-\x1f\ud800-\udfff]')


def _string_size(text):
    if _escape.search(text):
        return None
    return 2 + (len(text) if text.isascii() else len(text.encode("utf-8")))


# Device names and field names recur across receipts. Bound both the number of
# entries and the length of each key; large receipts are charged on each use.
_short_string_size = lru_cache(maxsize=512)(_string_size)


def _atom(value):
    kind = type(value)
    if kind is str:
        return _short_string_size(value) if len(value) <= 64 else _string_size(value)
    if kind is float:
        return len(repr(value)) if math.isfinite(value) else None
    if kind is int:
        # Leave large integers to the encoder, including its digit-limit error.
        return len(str(value)) if value.bit_length() <= 64 else None
    if value is None or value is True:
        return 4
    if value is False:
        return 5
    return None


def _flat_size(value):
    if type(value) is dict:
        total = 2 + max(0, len(value) - 1)
        for key, item in value.items():
            if type(key) is not str:
                return None
            k, v = _atom(key), _atom(item)
            if k is None or v is None:
                return None
            total += k + 1 + v
        return total
    if type(value) is list:
        total = 2 + max(0, len(value) - 1)
        for item in value:
            size = _atom(item)
            if size is None:
                return None
            total += size
        return total
    return _atom(value)


try:
    from ._native_fastpaths import flat_size as _accelerated_size
except ImportError:
    _accelerated_size = _flat_size


def compact_json_size(value):
    size = _accelerated_size(value)
    if size is None:
        # Serialize the complete input to preserve error ordering and encoder
        # behavior for subclasses, circular references, escapes and odd keys.
        return len(dumps(value).encode("utf-8"))
    return size
