"""An I2C controller: a transfer at a time, of a START, a byte with its acknowledge bit, and a STOP,
each if asked for.

The bus is open drain: a line is driven low (`*_oe`) or let go. A quarter of the clock's period is
`divider` cycles (8 or more): SDA changes a quarter after SCL falls, and is read a quarter after it
rises. A START or a STOP takes half a period on each side.

`data` and `ack` are a shift register: sent from the top, all ones to receive. `ack` drives the
ninth bit low, to acknowledge a byte received. Both come back as they were on the bus. After a
transfer with no STOP, SCL is held low for the next.

A transfer with `clear` does none of that. It frees SDA from a target that was left in the middle
of a byte and holds it low: SCL is clocked until SDA is up, 9 times at most, and then there is a
START and a STOP. No more clocks than that: a target left in a write would take them as data, and
the STOP as the order to store it.

A target may hold SCL low, up to `TIMEOUT` cycles: then the transfer is given up, both lines are
let go and `timeout` is set, until the next one.
"""

from amaranth import *
from amaranth.lib import data, stream, wiring
from amaranth.lib.cdc import FFSynchronizer
from amaranth.lib.wiring import In, Out

__all__ = ["I2CController", "Transfer"]

Transfer = data.StructLayout({"data": 8, "ack": 1, "byte": 1, "start": 1, "stop": 1,
                              "clear": 1})


class I2CController(wiring.Component):
    """`transfer`: the next one, taken when the last has ended. `data`, `acked`, `timeout`: how
    that went. `scl`, `sda`: the lines, synchronised."""

    TIMEOUT = 1 << 17       # 2.2 ms at 60 MHz

    transfer: In(stream.Signature(Transfer))
    divider:  In(16)
    data:     Out(8)
    acked:    Out(1)
    timeout:  Out(1)
    scl:      Out(1, init=1)
    sda:      Out(1, init=1)
    scl_oe:   Out(1)
    sda_oe:   Out(1)
    scl_i:    In(1, init=1)
    sda_i:    In(1, init=1)

    def elaborate(self, platform):
        m = Module()
        m.submodules.sync = FFSynchronizer(Cat(self.scl_i, self.sda_i), Cat(self.scl, self.sda),
                                           init=0b11)
        now = Signal(Transfer)
        shift = Signal(9)
        bits = Signal(range(9))
        m.d.comb += [self.data.eq(shift[1:]), self.acked.eq(~shift[0])]

        # Time stands still while SCL has been let go but is not up.
        waiting = ~self.scl_oe & ~self.scl
        ticks = Signal(16)
        quarter = Signal(1)
        held = Signal(range(self.TIMEOUT))
        m.d.sync += held.eq(Mux(waiting, held + 1, 0))
        tick = ~waiting & (ticks == 0)
        with m.If(tick):
            m.d.sync += [ticks.eq(self.divider - 1), quarter.eq(quarter + 1)]
        with m.Elif(~waiting):
            m.d.sync += ticks.eq(ticks - 1)

        def step(name, scl, sda, quarters, then):
            """A state: the lines (None: as they are) for some quarters, then what `then` does,
            which is to say where to go."""
            with m.State(name):
                if scl is not None:
                    m.d.sync += self.scl_oe.eq(~Value.cast(scl))
                if sda is not None:
                    m.d.sync += self.sda_oe.eq(~Value.cast(sda))
                with m.If(tick & (quarter == quarters - 1)):
                    m.d.sync += quarter.eq(0)
                    then()
                with m.If(waiting & (held == self.TIMEOUT - 1)):
                    m.d.sync += [self.scl_oe.eq(0), self.sda_oe.eq(0), self.timeout.eq(1)]
                    m.next = "IDLE"

        def to(state):
            def then():
                m.next = state
            return then

        def finish():
            m.next = "HOLD"
            with m.If(now.stop):
                m.next = "STOP-LOW"

        def after_start():
            finish()
            with m.If(now.byte):
                m.next = "BIT-LOW"

        def sample():
            m.d.sync += shift.eq(Cat(self.sda, shift))
            m.next = "BIT-HIGH"

        def cleared():
            m.d.sync += bits.eq(bits + 1)
            m.next = "CLEAR-LOW"
            with m.If(self.sda):
                m.d.sync += [now.byte.eq(0), now.stop.eq(1)]
                m.next = "START"
            with m.Elif(bits == 8):
                m.next = "IDLE"

        def next_bit():
            m.d.sync += bits.eq(bits + 1)
            m.next = "BIT-LOW"
            with m.If(bits == 8):
                finish()

        with m.FSM():
            with m.State("IDLE"):
                m.d.comb += self.transfer.ready.eq(1)
                p = self.transfer.payload
                with m.If(self.transfer.valid):
                    m.d.sync += [now.eq(p), shift.eq(Cat(~p.ack, p.data)), bits.eq(0),
                                 self.timeout.eq(0), ticks.eq(self.divider - 1), quarter.eq(0)]
                    with m.If(p.clear):
                        m.next = "CLEAR-LOW"
                    with m.Elif(p.start):
                        m.next = "START-RELEASE"
                    with m.Elif(p.byte):
                        m.next = "BIT-LOW"
                    with m.Elif(p.stop):
                        m.next = "STOP-LOW"
            #    state            SCL   SDA        quarters
            step("START-RELEASE", None, 1,         1, to("START-HIGH"))
            step("START-HIGH",    1,    1,         2, to("START"))
            step("START",         1,    0,         2, after_start)
            step("BIT-LOW",       0,    None,      1, to("BIT-SETUP"))
            step("BIT-SETUP",     0,    shift[-1], 1, to("BIT-SAMPLE"))
            step("BIT-SAMPLE",    1,    None,      1, sample)
            step("BIT-HIGH",      1,    None,      1, next_bit)
            step("STOP-LOW",      0,    None,      1, to("STOP-SETUP"))
            step("STOP-SETUP",    0,    0,         1, to("STOP-HIGH"))
            step("STOP-HIGH",     1,    0,         2, to("STOP"))
            step("STOP",          1,    1,         2, to("IDLE"))
            step("CLEAR-LOW",     0,    1,         2, to("CLEAR-HIGH"))
            step("CLEAR-HIGH",    1,    1,         2, cleared)
            step("HOLD",          0,    None,      1, to("IDLE"))
        return m
