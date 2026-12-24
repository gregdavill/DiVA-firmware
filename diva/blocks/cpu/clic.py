"""The port between the hart and its Core-Local Interrupt Controller (CLIC)."""

from amaranth.lib import data, wiring
from amaranth.lib.wiring import In, Out

__all__ = ["HART_SIGNATURE"]

ID_BITS = 5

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
