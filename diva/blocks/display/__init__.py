"""DVI transmitter for the ECP5 (from ecpbreaker-examples `blocks/display`).

  * `timing`  -- `VideoTiming` (+ `VIDEO_720P60` / `VIDEO_480P60`), the `PixelLayout` pixel
                 stream and the clock-enabled raster `TimingGenerator`.
  * `tmds`    -- `TMDSEncoder`, by block RAM table, in the serialiser clock domain.
  * `gearbox` -- `Gearbox10to4`, 10-bit symbols -> ODDRX2F nibbles.
  * `pattern` -- `ColourBars` test pattern.
  * `core`    -- `DVICore`: timing + encoder + gearbox at 2.5x the pixel clock.
  * `ecp5`    -- `DDRX2Clocking` and `ECP5DVITransmitter` (ODDRX2F serialisers).
"""

from diva.blocks.display.timing import (
    VideoTiming, VIDEO_720P60, VIDEO_480P60, VIDEO_800X600P60, VIDEO_MODES, PixelLayout,
    RasterParams, RasterInfo, raster_params, TimingGenerator)
from diva.blocks.display.tmds import TMDSEncoder, TMDSReferenceEncoder, tmds_decode
from diva.blocks.display.gearbox import Gearbox10to4
from diva.blocks.display.pattern import ColourBars, BAR_COLOURS
from diva.blocks.display.core import DVICore, TMDS_CLOCK_WORD
from diva.blocks.display.ecp5 import (
    PLLStage, ecp5_pll_config, DDRX2Clocking, ECP5DVITransmitter)

__all__ = [
    "VideoTiming", "VIDEO_720P60", "VIDEO_480P60", "PixelLayout", "TimingGenerator",
    "TMDSEncoder", "TMDSReferenceEncoder", "tmds_decode",
    "Gearbox10to4", "ColourBars", "BAR_COLOURS", "DVICore", "TMDS_CLOCK_WORD",
    "PLLStage", "ecp5_pll_config", "DDRX2Clocking", "ECP5DVITransmitter",
]
