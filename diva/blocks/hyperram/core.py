"""HyperRAM controller at 2:1, based on LiteHyperBus's `HyperRAMX2`.

The controller runs in `hr` and moves four DDR beats (two HyperRAM clocks) per cycle through a
PHY (`ECP5HyperBusPHY`), so with `hr` at 74.25 MHz the HyperRAM clock is 148.5 MHz.

DiVA hardware does not wire up the HyperRAM port to the correct DQS I/O logic, so 2 phase
shifted clocks are used for drive and capture.

Beats per `hr` cycle, in the order they are on the wire: ``dq_o[24:32]``, ``[16:24]``, ``[8:16]``,
``[0:8]`` (and RWDS ``rwds_o[3]`` .. ``[0]``); the same for ``dq_i``/``rwds_i``. A Wishbone word
goes out as its bytes 3, 2, 1, 0: the halfwords at HyperRAM address 2n and 2n+1.

Reads do not count latency. They take a word when RWDS was high on the first beat of the cycle,
combining the cycle's first two beats with the previous cycle's last two, so read data is right
only when the round trip puts a halfword boundary in the middle of a cycle. The PHY's PLL phase,
clock delay and divider slips are tuned for that at start-up (`diva/sw/hyperram.py`).

Writes use the device's default fixed latency (6, doubled): the data goes out a fixed number of
cycles after the command.

Register space: with `reg_space` set, accesses go to the device's ID and configuration
registers instead, the Wishbone word address being the register's (halfword) address: ID0 0x0,
ID1 0x1, CR0 0x800, CR1 0x801. A read returns the register in bits 15:0; a write writes bits
15:0 straight after the command, with no latency, as register writes are made.

Bursts: a Wishbone incrementing burst (CTI 010) streams a word per cycle under one chip select,
up to `MAX_BURST` words (the device's 4 µs chip select limit, with room for latency), after
which the chip select ends and the burst's next word simply starts another access. An initiator
that drops its strobe mid-burst ends the access there: the clock stops at once, so no stray
beat is written, and its next word starts another access. Unused write beats are masked.

Differences from `HyperRAMX2`: configuration register writes made from the bus rather than
from presets at start-up, bursts capped and ended cleanly as above, and a read that sees no RWDS within `READ_TIMEOUT` cycles is acknowledged (with
whatever was on the bus) and counted in `timeouts` rather than left for the initiator to time
out, since this sits behind a clock domain crossing that must not be abandoned mid-access.
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.wiring import In, Out
from amaranth_soc import wishbone

__all__ = ["HyperRAMCore", "PHYSignature"]


class PHYSignature(wiring.Signature):
    """Controller -> PHY, per `hr` cycle (see the module docstring for the beat order)."""
    def __init__(self):
        super().__init__({
            "cs_n":    Out(1),
            "clk_en":  Out(1),
            "dq_o":    Out(32),
            "dq_oe":   Out(1),
            "dq_i":    In(32),
            "rwds_o":  Out(4),
            "rwds_oe": Out(1),
            "rwds_i":  In(4),
        })


class HyperRAMCore(wiring.Component):
    """`bus`: Wishbone (32-bit words, byte selects) into the HyperRAM, in `sync` (rename it).

    `addr_width` is in words: 21 for an 8 MiB (64 Mbit) part.
    """
    READ_TIMEOUT = 20   # cycles in READ-ACK without RWDS before the read is given up
    WAIT = 10           # cycles between accesses (chip select high)
    MAX_BURST = 128     # words under one chip select (128 cycles + ~20 = 2 µs at 72 MHz)

    def __init__(self, *, addr_width=21, latency=6):
        self.addr_width = addr_width
        self.latency = latency
        super().__init__({
            "bus":      In(wishbone.Signature(addr_width=addr_width, data_width=32,
                                              granularity=8, features={"cti", "bte"})),
            "phy":      Out(PHYSignature()),
            "timeouts": Out(16),
            "reg_space": In(1),
        })

    def elaborate(self, platform):
        m = Module()
        bus, phy = self.bus, self.phy

        cs      = Signal()
        clk     = Signal()
        dq_oe   = Signal()
        rwds_oe = Signal()
        ca      = Signal(48)
        sr_in   = Signal(64)
        sr_out  = Signal(64)
        sr_rwds_out = Signal(8)
        timeout = Signal(range(self.READ_TIMEOUT + 2))
        wait    = Signal(range(max(self.WAIT, self.latency) + 1))
        beats   = Signal(range(self.MAX_BURST))
        more    = (bus.cti == 0b010) & (beats != self.MAX_BURST - 1)   # burst goes on

        m.d.comb += [
            phy.cs_n.eq(~cs),
            phy.clk_en.eq(clk),
            phy.dq_oe.eq(dq_oe),
            phy.rwds_oe.eq(rwds_oe),
        ]

        # Shift registers: 32 bits out per cycle, from the top. (The FSM's loads below come
        # later in this module, so they take precedence over the shift.)
        m.d.sync += [
            sr_out.eq(Cat(C(0, 32), sr_out[:32])),
            sr_in.eq(Cat(phy.dq_i, sr_in[:32])),
            sr_rwds_out.eq(Cat(C(0b1111, 4), sr_rwds_out[:4])),   # beats not loaded: masked
        ]
        word = Cat(phy.dq_i[16:], sr_in[:16])   # halfwords 2n+1, 2n
        m.d.comb += [
            # A register read's halfword is the first one.
            bus.dat_r.eq(Mux(self.reg_space, Cat(word[16:], word[:16]), word)),
            phy.dq_o.eq(sr_out[32:]),
            phy.rwds_o.eq(sr_rwds_out[4:]),
        ]

        # Command/address: linear burst, halfword address = word address * 2 (memory), or the
        # word address itself (registers).
        m.d.comb += [
            ca[47].eq(~bus.we),
            ca[46].eq(self.reg_space),
            ca[45].eq(1),
        ]
        with m.If(self.reg_space):
            m.d.comb += [
                ca[16:16 + self.addr_width - 3].eq(bus.adr[3:]),
                ca[0:3].eq(bus.adr[:3]),
            ]
        with m.Else():
            m.d.comb += [
                ca[16:16 + self.addr_width - 2].eq(bus.adr[2:]),
                ca[1:3].eq(bus.adr[:2]),
            ]

        with m.FSM():
            with m.State("IDLE"):
                with m.If(bus.cyc & bus.stb):
                    m.d.sync += cs.eq(1)
                    m.next = "CA-SEND"
            with m.State("CA-SEND"):
                m.d.sync += [
                    beats.eq(0),
                    clk.eq(1),
                    dq_oe.eq(1),
                    sr_out.eq(Cat(C(0, 16), ca)),
                ]
                m.next = "CA-WAIT"
                with m.If(self.reg_space & bus.we):
                    # Register write: the value follows the command with no latency.
                    m.d.sync += sr_out.eq(Cat(bus.dat_w[:16], ca))
                    m.next = "REG-WRITE"
            with m.State("REG-WRITE"):
                m.d.comb += bus.ack.eq(bus.cyc)
                m.next = "CLK-OFF"
            with m.State("CA-WAIT"):
                m.d.sync += timeout.eq(0)
                m.next = "LATENCY"
            with m.State("LATENCY"):
                m.d.sync += [dq_oe.eq(0), wait.eq(0)]
                m.next = "LATENCY-WAIT" if self.latency > 3 else "READ-WRITE-SETUP"
            with m.State("LATENCY-WAIT"):
                m.d.sync += wait.eq(wait + 1)
                with m.If(wait == self.latency - 4):
                    m.next = "READ-WRITE-SETUP"
            with m.State("READ-WRITE-SETUP"):
                m.d.sync += [dq_oe.eq(bus.we), rwds_oe.eq(bus.we)]
                m.next = "READ-WRITE"
            def write_word():
                # A word per cycle while the burst goes on. The word loaded here goes out next
                # cycle, so after the last one the clock runs one more cycle (CLK-OFF); with no
                # word to load, the clock stops now, so no stray beat is written.
                with m.If(bus.cyc & bus.stb):
                    m.d.sync += [
                        dq_oe.eq(1),
                        sr_out.eq(Cat(C(0, 32), bus.dat_w)),
                        sr_rwds_out.eq(Cat(C(0b1111, 4), ~bus.sel)),  # RWDS high masks a byte
                        beats.eq(beats + 1),
                    ]
                    m.d.comb += bus.ack.eq(1)
                    m.next = "WRITE"
                    with m.If(~more):
                        m.next = "CLK-OFF"
                with m.Else():
                    m.d.sync += clk.eq(0)
                    m.next = "CLEANUP"

            with m.State("READ-WRITE"):
                with m.If(bus.we):
                    write_word()   # the first word goes out at the latency the device expects
                with m.Elif(bus.cyc):
                    m.next = "READ-ACK"
                with m.Else():
                    m.d.sync += clk.eq(0)
                    m.next = "CLEANUP"
            with m.State("WRITE"):
                write_word()
            with m.State("READ-ACK"):
                m.d.sync += timeout.eq(timeout + 1)
                with m.If(~bus.cyc):
                    m.next = "CLK-OFF"
                with m.Elif(phy.rwds_i[3]):
                    with m.If(bus.stb):
                        m.d.comb += bus.ack.eq(1)
                        m.d.sync += [timeout.eq(0), beats.eq(beats + 1)]
                        with m.If(~more):
                            m.d.sync += clk.eq(0)
                            m.next = "CLEANUP"
                    with m.Else():
                        # The initiator paused: this word is not taken; it reads it again.
                        m.d.sync += clk.eq(0)
                        m.next = "CLEANUP"
                with m.Elif(timeout > self.READ_TIMEOUT):
                    m.d.comb += bus.ack.eq(1)
                    m.d.sync += self.timeouts.eq(self.timeouts + 1)
                    m.next = "CLK-OFF"
            with m.State("CLK-OFF"):
                m.d.sync += clk.eq(0)
                m.next = "CLEANUP"
            with m.State("CLEANUP"):
                m.d.sync += [cs.eq(0), rwds_oe.eq(0), dq_oe.eq(0), wait.eq(0)]
                m.next = "HOLD-WAIT"
            with m.State("HOLD-WAIT"):
                m.d.sync += [sr_out.eq(0), sr_rwds_out.eq(0)]
                m.next = "WAIT"
            with m.State("WAIT"):
                m.d.sync += wait.eq(wait + 1)
                with m.If(wait == self.WAIT - 1):
                    m.next = "IDLE"

        return m
