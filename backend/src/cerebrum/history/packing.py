"""Makes the versions of a note small: each is kept as what is different from
the one before."""

from __future__ import annotations

import struct
import zlib

_ENDS = struct.Struct(">II")
_LENGTH = struct.Struct(">I")
# zlib looks back 32 KiB. So a text is packed piece by piece, each with the part
# of the older text around the same place.
_PIECE = 16 * 1024
_AROUND = 8 * 1024


def pack(text: bytes) -> bytes:
    return zlib.compress(text)


def unpack(data: bytes) -> bytes:
    return zlib.decompress(data)


def pack_change(text: bytes, base: bytes) -> bytes:
    """`text` as its difference from `base`."""
    start = _same_start(text, base)
    most = min(len(text), len(base)) - start
    end = _same_end(text, base, most)
    packed = bytearray(_ENDS.pack(start, end))
    for place in range(start, len(text) - end, _PIECE):
        packer = zlib.compressobj(zdict=_near(base, place))
        piece = packer.compress(text[place : min(place + _PIECE, len(text) - end)])
        piece += packer.flush()
        packed += _LENGTH.pack(len(piece)) + piece
    return bytes(packed)


def unpack_change(data: bytes, base: bytes) -> bytes:
    start, end = _ENDS.unpack_from(data)
    text = bytearray(base[:start])
    at = _ENDS.size
    while at < len(data):
        (length,) = _LENGTH.unpack_from(data, at)
        at += _LENGTH.size
        unpacker = zlib.decompressobj(zdict=_near(base, len(text)))
        text += unpacker.decompress(data[at : at + length])
        at += length
    return bytes(text + base[len(base) - end :])


def _near(base: bytes, place: int) -> bytes:
    return base[max(0, place - _AROUND) : place + _PIECE + _AROUND]


def _same_start(one: bytes, two: bytes) -> int:
    """How many bytes both begin with."""
    low, high = 0, min(len(one), len(two))
    while low < high:
        middle = (low + high + 1) // 2
        if one[low:middle] == two[low:middle]:
            low = middle
        else:
            high = middle - 1
    return low


def _same_end(one: bytes, two: bytes, most: int) -> int:
    """How many bytes both end with, `most` at most."""
    low, high = 0, most
    while low < high:
        middle = (low + high + 1) // 2
        if (
            one[len(one) - middle : len(one) - low]
            == two[len(two) - middle : len(two) - low]
        ):
            low = middle
        else:
            high = middle - 1
    return low
