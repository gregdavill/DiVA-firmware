"""An 8N1 UART with FIFOs, for the Boson's control port (921600 baud).

`divider` is clock cycles per bit. RX samples each bit in its middle, timed from the start
bit's falling edge, and checks the stop bit (a byte with a bad stop bit is dropped, counted in
`framing`). Bytes arriving while the RX FIFO is full are counted in `overruns`; its 64 hold
0.7 ms at 921600 baud. `rx_level` is how many are waiting, to interrupt the CPU on.
"""

from amaranth import *
from amaranth.lib import wiring
from amaranth.lib.cdc import FFSynchronizer
from amaranth.lib.fifo import SyncFIFOBuffered
from amaranth.lib.wiring import In, Out

__all__ = ["UART"]


class UART(wiring.Component):
    def __init__(self, *, divider, tx_depth=64, rx_depth=64):
        self._div = divider
        self._tx_depth, self._rx_depth = tx_depth, rx_depth
        super().__init__({
            "tx":       Out(1, init=1),
            "rx":       In(1, init=1),
            "tx_data":  In(8),
            "tx_we":    In(1),
            "tx_full":  Out(1),
            "rx_data":  Out(8),
            "rx_valid": Out(1),
            "rx_pop":   In(1),
            "rx_level": Out(range(rx_depth + 1)),
            "overruns": Out(8),
            "framing":  Out(8),
        })

    def elaborate(self, platform):
        m = Module()
        div = self._div

        # --- TX
        m.submodules.tx_fifo = txf = SyncFIFOBuffered(width=8, depth=self._tx_depth)
        m.d.comb += [txf.w_en.eq(self.tx_we), txf.w_data.eq(self.tx_data),
                     self.tx_full.eq(~txf.w_rdy)]
        tx_sr = Signal(10, init=0x3FF)
        tx_bits = Signal(range(11))
        tx_cnt = Signal(range(div))
        m.d.comb += self.tx.eq(tx_sr[0])
        with m.If(tx_bits == 0):
            with m.If(txf.r_rdy):
                m.d.comb += txf.r_en.eq(1)
                m.d.sync += [tx_sr.eq(Cat(C(0, 1), txf.r_data, C(1, 1))), tx_bits.eq(10),
                             tx_cnt.eq(div - 1)]
        with m.Elif(tx_cnt == 0):
            m.d.sync += [tx_sr.eq(Cat(tx_sr[1:], C(1, 1))), tx_bits.eq(tx_bits - 1),
                         tx_cnt.eq(div - 1)]
        with m.Else():
            m.d.sync += tx_cnt.eq(tx_cnt - 1)

        # --- RX
        rx = Signal(init=1)
        m.submodules.rx_sync = FFSynchronizer(self.rx, rx, init=1)
        m.submodules.rx_fifo = rxf = SyncFIFOBuffered(width=8, depth=self._rx_depth)
        m.d.comb += [self.rx_data.eq(rxf.r_data), self.rx_valid.eq(rxf.r_rdy),
                     self.rx_level.eq(rxf.level),
                     rxf.r_en.eq(self.rx_pop)]
        rx_sr = Signal(8)
        rx_bits = Signal(range(10))
        rx_cnt = Signal(range(div + div // 2 + 1))
        with m.FSM():
            with m.State("IDLE"):
                with m.If(~rx):
                    m.d.sync += [rx_cnt.eq(div + div // 2 - 1), rx_bits.eq(0)]   # mid data bit 0
                    m.next = "BITS"
            with m.State("BITS"):
                with m.If(rx_cnt != 0):
                    m.d.sync += rx_cnt.eq(rx_cnt - 1)
                with m.Elif(rx_bits == 8):
                    # The stop bit.
                    with m.If(rx):
                        with m.If(rxf.w_rdy):
                            m.d.comb += [rxf.w_en.eq(1), rxf.w_data.eq(rx_sr)]
                        with m.Else():
                            m.d.sync += self.overruns.eq(self.overruns + 1)
                        m.next = "IDLE"
                    with m.Else():
                        m.d.sync += self.framing.eq(self.framing + 1)
                        m.next = "BREAK"
                with m.Else():
                    m.d.sync += [rx_sr.eq(Cat(rx_sr[1:], rx)), rx_bits.eq(rx_bits + 1),
                                 rx_cnt.eq(div - 1)]
            with m.State("BREAK"):          # wait for the line to go idle again
                with m.If(rx):
                    m.next = "IDLE"
        return m
