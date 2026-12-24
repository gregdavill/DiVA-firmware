"""An interrupt controller implementing `smclic` extension, "Core-Local Interrupt Controller
(CLIC) RISC-V Privileged Architecture Extensions" v0.10. This is the portion outside the hart: each
interrupt's `clicintip`, `clicintie`, `clicintattr` and `clicintctl`, and the choice of the highest
ranked. 

The specification's parameters here:

    MNLBITS         0    one interrupt level, 255: an interrupt may not not preempt another's handler
    CLICINTCTLBITS  3    all of them priority: 8
    NVBITS          0    no hardware vectoring
    CLICPRIVMODES   1    machine mode only
    NUM_TRIGGER     0    no `clicinttrig`

`trig` can be set for every interrupt. The numbers are from `diva/rdl/blocks/clic.rdl`.
"""

from amaranth import *
from amaranth.lib import data, wiring
from amaranth.lib.wiring import In, Out

__all__ = ["Clic", "HART_SIGNATURE"]

PRIORITY_BITS = 3
ID_BITS = 5
LEVEL = 255

CTL_ATTR, IP_IE = 0x1000, 0x1400        # `miselect`

# From the hart: `claim` as `mnxti` takes the interrupt shown; `write` a bit each for `mireg`
# and `mireg2`.
HART_SIGNATURE = wiring.Signature({
    "valid":      Out(1),
    "id":         Out(ID_BITS),
    "level":      Out(8),
    "claim":      In(1),
    "select":     In(13),
    "write":      In(2),
    "write_data": In(32),
    "read_data":  Out(data.ArrayLayout(32, 2)),
})


class Clic(wiring.Component):
    """`interrupts`: name → number. `irq`: their inputs, in `sync`."""
    def __init__(self, interrupts):
        self.interrupts = dict(sorted(interrupts.items(), key=lambda i: i[1]))
        if any(not 0 <= n < 1 << ID_BITS for n in self.interrupts.values()):
            raise ValueError(f"an interrupt's number has at most {ID_BITS} bits")
        super().__init__({
            "irq":  In(data.StructLayout({name: 1 for name in self.interrupts})),
            "hart": Out(HART_SIGNATURE),
        })

    def elaborate(self, platform):
        m = Module()
        hart = self.hart

        # The highest ranked so far, from the lowest number up: the later of two equals wins.
        valid, best, best_id = C(0), C(0, PRIORITY_BITS), C(0, ID_BITS)
        for name, n in self.interrupts.items():
            irq = getattr(self.irq, name)
            ie, edge, negative = (Signal(name=f"{name}_{s}") for s in ("ie", "edge", "negative"))
            priority = Signal(PRIORITY_BITS, name=f"{name}_priority")
            seen, was = Signal(name=f"{name}_seen"), Signal(name=f"{name}_was")
            ip = Signal(name=f"{name}_ip")
            m.d.comb += ip.eq(Mux(edge, seen, irq ^ negative))

            # An edge wins over a clear at the same time.
            m.d.sync += was.eq(irq)
            with m.If((irq != was) & (irq ^ negative)):
                m.d.sync += seen.eq(1)
            with m.Elif(hart.claim & (hart.id == n)):
                m.d.sync += seen.eq(0)
            with m.Elif(hart.write[0] & (hart.select == IP_IE + n // 32)):
                m.d.sync += seen.eq(hart.write_data[n % 32])

            with m.If(hart.select == IP_IE + n // 32):
                m.d.comb += [hart.read_data[0][n % 32].eq(ip), hart.read_data[1][n % 32].eq(ie)]
                with m.If(hart.write[1]):
                    m.d.sync += ie.eq(hart.write_data[n % 32])
            with m.If(hart.select == CTL_ATTR + n // 4):
                byte = hart.write_data.word_select(n % 4, 8)
                m.d.comb += [
                    hart.read_data[0].word_select(n % 4, 8).eq(
                        Cat(C(-1, 8 - PRIORITY_BITS), priority)),
                    hart.read_data[1].word_select(n % 4, 8).eq(
                        Cat(C(0, 1), edge, negative, C(0, 3), C(3, 2))),        # machine mode
                ]
                with m.If(hart.write[0]):
                    m.d.sync += priority.eq(byte[-PRIORITY_BITS:])
                with m.If(hart.write[1]):
                    m.d.sync += [edge.eq(byte[1]), negative.eq(byte[2])]

            here = ip & ie & (~valid | (priority >= best))
            valid, best, best_id = (valid | (ip & ie), Mux(here, priority, best),
                                    Mux(here, C(n, ID_BITS), best_id))
        m.d.comb += [hart.valid.eq(valid), hart.id.eq(best_id), hart.level.eq(LEVEL)]
        return m
