"""Stream types for the video pipeline. Every frame is W×H pixels in raster order with `first`
on pixel (0, 0) and `last` on (W−1, H−1)."""

from amaranth import *
from amaranth.lib import data, stream

__all__ = ["RawPixel", "raw_stream", "GreyPixel", "grey_stream"]


class RawPixel(data.Struct):
    """A camera pixel: the Boson's 16-bit value."""
    value: 16
    first: 1
    last:  1


def raw_stream():
    return stream.Signature(RawPixel)


class GreyPixel(data.Struct):
    """A tone-mapped pixel: an index into the palette."""
    value: 8
    first: 1
    last:  1


def grey_stream():
    return stream.Signature(GreyPixel)
