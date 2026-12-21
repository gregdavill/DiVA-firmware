"""A one-deep pipeline register on a `lib.stream`.

`StreamBuffer` registers `valid` and `payload` once, accepting a beat whenever it holds none
or the held one is leaving (`i.ready = ~o.valid | o.ready`). A chain of them is a plain
free-running pipeline while the sink keeps `ready` high, and stalls beat-for-beat when it
does not. Only the forward path is registered: `ready` passes through combinationally, so
every buffer in a chain shares one ready net.

`StreamStage`s placed between buffers become pipeline stages (see `pipeline.Pipeline`), which
is how `blocks/display/tmds.py` builds the TMDS encoder.
"""

from amaranth import *
from amaranth.lib import stream, wiring
from amaranth.lib.wiring import In, Out

__all__ = ["StreamBuffer"]


class StreamBuffer(wiring.Component):
    """One pipeline register on a stream of ``payload_shape``.

    ``payload`` is registered on every cycle the buffer accepts, so junk on ``i.payload`` while
    ``i.valid`` is low is harmless: ``o.valid`` qualifies it. Latency is one cycle.
    """
    latency = 1  # cycles from an accepted beat on ``i`` to it on ``o``; summed by ``Pipeline``

    def __init__(self, payload_shape):
        super().__init__({
            "i": In(stream.Signature(payload_shape)),
            "o": Out(stream.Signature(payload_shape)),
        })

    def elaborate(self, platform):
        m = Module()
        m.d.comb += self.i.ready.eq(~self.o.valid | self.o.ready)
        with m.If(self.i.ready):
            m.d.sync += [
                self.o.valid.eq(self.i.valid),
                self.o.payload.eq(self.i.payload),
            ]
        return m
