"""A chain of stream components.

`Pipeline` connects components that each expose an `i` and an `o` `lib.stream` port, in order,
and presents the first `i` and the last `o` as its own. The members are whatever is passed in:
`StreamStage`s do the work, `StreamBuffer`s are the pipeline registers, and a `Pipeline` nests
inside another. `latency` is the sum of the members' (`StreamBuffer` 1, `StreamStage` 0, a
member without the attribute 0), so the chain's cycle count follows from where the buffers are.

`BufferValid()(stage)` is the common case of one pipeline stage: the stage with a `StreamBuffer`
on its output.
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out

from .buffer import StreamBuffer

__all__ = ["Pipeline", "BufferValid"]


class Pipeline(wiring.Component):
    """``stages`` is a list (members named ``stage0``, ``stage1``, ...) or a dict of name ->
    component, connected in order. ``i`` takes the first member's input stream signature and
    ``o`` the last member's output; ``latency`` is the members' summed ``latency``."""

    def __init__(self, stages):
        if isinstance(stages, dict):
            named = list(stages.items())
        else:
            named = [(f"stage{k}", stage) for k, stage in enumerate(stages)]
        if not named:
            raise ValueError("Pipeline needs at least one stage")
        self.stages = dict(named)
        self.latency = sum(getattr(stage, "latency", 0) for _, stage in named)
        first, last = named[0][1], named[-1][1]
        super().__init__({
            "i": In(first.i.signature.flip()),
            "o": Out(last.o.signature),
        })

    def elaborate(self, platform):
        m = Module()
        upstream = wiring.flipped(self.i)
        for name, stage in self.stages.items():
            m.submodules[name] = stage
            wiring.connect(m, upstream, stage.i)
            upstream = stage.o
        wiring.connect(m, upstream, wiring.flipped(self.o))
        return m


class BufferValid:
    """``BufferValid()(stage)``: the stream component ``stage`` followed by a ``StreamBuffer``
    sized from its output signature, as a two-member ``Pipeline`` (``stage`` / ``out_reg``)."""

    def __call__(self, stage):
        return Pipeline({
            "stage":   stage,
            "out_reg": StreamBuffer(_payload_shape(stage.o)),
        })


def _payload_shape(interface):
    return interface.signature.members["payload"].shape
