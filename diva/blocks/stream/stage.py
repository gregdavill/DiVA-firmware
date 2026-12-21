"""A zero-latency stage on a `lib.stream`.

`StreamStage` passes the handshake straight through (`o.valid = i.valid`, `i.ready = o.ready`)
and leaves the payload mapping to a subclass's `compute(m, i, o)`, where `i` and `o` are the two
payloads. A stage adds no register of its own to the stream path, so pipelining is decided where
stages are connected: put a `StreamBuffer` between two stages (see `pipeline.Pipeline`) and each
becomes a pipeline stage.

A stage may still keep internal state (a running count, a CRC, ...). Advance it under
`self.i.valid & self.i.ready`, i.e. only on accepted beats, so it stays correct when the sink
stalls or the source idles with junk on the payload.
"""

from amaranth import *
from amaranth.lib import stream, wiring
from amaranth.lib.wiring import In, Out

__all__ = ["StreamStage"]


class StreamStage(wiring.Component):
    """Stream ``i`` of ``i_shape`` -> stream ``o`` of ``o_shape`` with no latency.

    Subclasses implement :meth:`compute`.
    """
    latency = 0  # no register on the stream path; summed by ``Pipeline``

    def __init__(self, i_shape, o_shape):
        super().__init__({
            "i": In(stream.Signature(i_shape)),
            "o": Out(stream.Signature(o_shape)),
        })

    def elaborate(self, platform):
        m = Module()
        m.d.comb += [
            self.o.valid.eq(self.i.valid),
            self.i.ready.eq(self.o.ready),
        ]
        self.compute(m, self.i.payload, self.o.payload)
        return m

    def compute(self, m, i, o):
        """Drive payload ``o`` from payload ``i``; ``self.i.valid & self.i.ready`` marks an
        accepted beat for any internal state."""
        raise NotImplementedError
