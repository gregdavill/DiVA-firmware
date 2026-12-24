# DiVA gateware

The DiVA gateware/firmware built using Amaranth and amaranth-soc.

## Environment

The flake at the repository root pins everything: Amaranth, amaranth-soc, systemrdl-compiler,
usb-protocol, Yosys, nextpnr-ecp5, Trellis, dfu-util, LLVM (clang, ld.lld) for the RV32IM
firmware, gdb and wishbone-tool. `nix develop` (or `nix-shell`) enters it. LUNA is the submodule
`diva/vendor/luna` (github.com/gregdavill/luna, branch `amaranth-wiring`).

```sh
git submodule update --init diva/vendor/luna
nix develop
python -m diva                  # build/diva/top.bit and top.dfu
python -m diva --program        # and flash it (the bootloader must be running)
python -m diva --seed 2         # nextpnr's seed
python -m pytest diva/test
```

`--allow-timing-fail` keeps a bitstream that misses timing.

The video PLL (x17) takes its reference from a divider set at run time
(RasterPixelDiv): 74.182 MHz for 720p and 1080p30 and 24 (0.09 % under), or 39.805 MHz for 800x600
(0.49 % under, 60.02 Hz). Both are inside the 0.5 % that the standards allow,
and no faster than a Boson in external sync follows. The reference is made through the I/O cells'
4:1 gearing at 720 Mb/s, for edges in 1.39 ns steps; that reaches only a pad, so it goes out of ball D17,
which nothing else uses, and back in. 720p's periods are all the same and 800x600's alternate
between 61 and 62 steps, fast enough for the PLL to filter. The exact clocks need longer
patterns, whose slow jitter displays do not hold.

## Talking to it

The board enumerates as `1209:5af1` with a DFU runtime interface and a Wishbone bridge
on EP0, so `wishbone-tool` works, as does:

```sh
python -m diva.sw.wb                       # the system registers
python -m diva.sw.wb write 0xf0000010 0xc  # LED blue (manual)
python -m diva.sw.wb reboot --bootloader   # or: dfu-util -e
```

With the DiVA bootloader that enumerates as `Boson DiVA r0.3 (DFU)` (`16d0:0fad`), reloading
needs no cable changes: `reboot --bootloader`, then `dfu-util -d 16d0:0fad -D build/diva/top.dfu`;
the SoC is back about ten seconds after the reboot. `reboot` waits for the board to be back on its USB
port, and says so if it is not.

The HyperRAM (8 MiB at `0x1000_0000`) must be calibrated after each configuration, before
use; this sweeps the CK delay, divider slips and PLL phase, then runs a memory test:

```sh
python -m diva.sw.hyperram                 # calibrate, then a 4096-word test
python -m diva.sw.hyperram --no-calibrate --words 65536
```

### The camera's own USB

On r0.3 the USB connector can go to the Boson instead, for FLIR's software or its USB video: with
the menu closed, hold B, and hold it again to come back. The LED is solid blue while the camera
has it, and blinks green while the FPGA does. It is not a saved setting: every restart begins with
the FPGA's.

The host tools, `dfu-util -e` and the debugger cannot reach the board while the camera has the USB.
The firmware does not reset the camera then, even if its picture stops, as a PC may be restarting or
updating it; once the FPGA has the USB again, one that still sends nothing new for 5 s is started
again. Video settings changed by the PC (the output format, say) are not put back until the camera or
the board is restarted.

### Telling boards apart

A board's ID is a UUID in security register 1 of its configuration flash, in the record the
bootloader's `program_security_page.py` writes. It is on the boot screen, and its last 12
characters are on the Debug panel. A board without one shows `flash-` and the flash maker's own
data (security register 0), as the AT25SF081 has no unique ID command (0x4B).

```sh
python -m diva.sw.wb boards                   # the boards attached: USB port, ID
DIVA_BOARD=52993c python -m diva.sw.settings  # which one, by the end of its ID (or DIVA_PORT=2-1)
python -m diva.sw.board --program             # a new UUID for a board with none (restarts it)
```

## Video

The camera (or a test pattern) into HyperRAM frame buffers, tone mapped, scaled and drawn in
a window of the raster over the colour bars.

The scaler is the LiteX firmware's: separable 4-tap polyphase filtering, Keys' cubic
(a = -0.5) at 64 phases, vertically as lines come from the frame buffer and horizontally as
they are drawn (`blocks/video/scaler.py`). The firmware's modes: 1:1, Integer (the largest
whole multiple), Fit (the inside edge: the largest size that fits, aspect kept), Fill (the
outside edge: the smallest that covers the raster, cropped) and Stretch; Smoothing off is the
nearest pixel.

The output's raster is set at run time (RasterH0..V1, then RasterCommit; taken at the end of
a frame): 720p at 60, 50, 30, 25 and 24 Hz from one pixel clock (longer front porches),
800x600 at 60 Hz, and 1080p at 30 and 24 Hz (720p's clock again). The Boson is run in external sync from the output's frame
start (one-shot slave), so at every rate each camera frame is shown once: the status panel's
skipped / repeated counts stay at 0. With the averager on, the camera's core takes every
other pulse; at 30 Hz and below it is sent two a frame.

```sh
python -m diva.sw.video on                         # x/y pattern, 640x512, centred
python -m diva.sw.video on --mode ramp --size 320x256 --scaling fit --smooth
python -m diva.sw.video raster 720p24              # the output mode (also: 800x600p60)
python -m diva.sw.video palette iron               # grey, iron, rainbow
python -m diva.sw.video agc --equalise             # range and curve from the histogram
python -m diva.sw.video status                     # frame counters at each stage
python -m diva.sw.boson info                       # the camera over its UART
python -m diva.sw.boson mono16                     # 16-bit output, then: video on --source boson
```

## The CPU

A VexRiscv (RV32IM: barrel shifter, single-cycle multiplier; 4 KiB instruction and 4 KiB
write-through data caches, addresses with bit 31 set uncached; DebugPlugin with two hardware
breakpoints) on the system bus with the USB bridge. Memory map:

| Address | |
|---|---|
| `0x0000_0000` | boot RAM, 8 KiB: the boot program (`diva/fw/boot`, preloaded) in 0x0000-0x0FFF, the application's `.fast` (interrupt code) 0x1000-0x17FF, stack 0x1800-0x1EFF, console 0x1F00 |
| `0x1000_0000` | HyperRAM, 8 MiB: the application's `.data`/`.bss` (1 MiB), the overlay's two planes (2 MiB each), the three frame buffers (1 MiB each) |
| `0x2000_0000` | SPI flash, 16 MiB, read-only, executed in place (on four data lines, if the flash's Quad Enable bit is set); the application at `0x200C_0000` (flash 0xC0000) |
| `0xF000_0000` | the peripherals' registers (below) |
| `0xF00F_0000` | the CPU's debug port |

The boot program calibrates the HyperRAM, then jumps to the application if its header
(`"DIVA"`, entry, size) is in flash. `python -m diva` builds both (`diva/fw`), preloads the boot
program and appends the application to the DFU image after the bitstream, so one `dfu-util -D`
writes both.

```sh
python -m diva.sw.console -f                          # the firmware's console
wishbone-tool --vid 0x1209 --pid 0x5af1 -s gdb        # GDB server on :3333
gdb build/diva/fw/app.elf -ex "target extended-remote :3333"
```

Staying in the bootloader after `dfu-util -e` or `reboot --bootloader` needs the
DiVA-bootloader (the tinybx-bootloader port), which stays when the flash Write Enable
Latch is set: the flash controller sets it just before the FPGA is reconfigured, whatever the CPU is
doing. foboot only stays when the top button is held.

Interrupts are a RISC-V CLIC (the `smclic` extension, specification v0.10), in place of
VexRiscv's own: `diva/blocks/cpu/clic.py`, and the CPU's part in `verilog/clic.patch` beside it.
There is one interrupt level, so handlers do not nest, and each interrupt has a priority of 0 to 7
(`clicintctl`) and a trigger (`clicintattr`), reached through the `miselect` and `mireg` CSRs
(`diva/fw/common/clic.h`). Their numbers are in `diva/rdl/blocks/clic.rdl`: `timer`, `frame` (the display's vertical blanking starts: the
frame has been requested, so overlay and video settings written now are taken at the next
frame's start), `blit` (the blitter's chain has finished), `hist` (a camera frame's
histogram is complete) and `boson` (16 bytes wait in the camera UART's 64-byte FIFO: the
firmware moves them to a buffer of its own). An exception stops the application with its cause in the console and
the LED red, for the debugger.

The registers are described in SystemRDL, once. Each peripheral has a file of its own in
`diva/rdl/blocks`, and `diva/rdl/diva.rdl` includes them all and gives each its place in the map. The gateware's CSR decoder takes its windows from there (`DiVASystem.add`), as do
the host tools and the firmware's `regs.h` (`python -m diva.sw.header`). A register's name is its
peripheral's and its own: `Cmp` of `timer` is `TimerCmp` to the tools, `TIMER_CMP` to the firmware.
To add a peripheral: write its RDL, include it and give it an address in `diva.rdl`, make it (an
`RdlPeripheral`, `diva/blocks/rdl`) and add it to the system in `diva/soc/top.py`.

`regs.h` has for each field `_SHIFT`, `_WIDTH` and `_MASK` (the mask in
place: `REG & REG_FIELD_MASK` tests it), `REG_FIELD(v)` to build a value, and `reg_field_get()`
/ `reg_field_set(v)`. Logging (`LOG(fmt, ...)`) sends a string's offset and its arguments; the
strings stay in the ELF, and `diva.sw.console` puts them back: from the build that is
running (`--fw build/<dir>/fw`; another ELF gives garbled lines).

## The on-screen display

Standalone (no host), the buttons drive a menu drawn on an overlay: a full-screen 8-bit plane
in the HyperRAM (two, one drawn while the other is shown) through a 256-entry ARGB palette,
blended over the picture. Hold A for the menu: groups (Image, Camera,
Display), a group's settings beside them, and a setting's values in a list of their own. A / B
move, hold A goes in and hold B back out (`fw/app/menu.c`). A value is applied as it is moved to,
but an output only on hold A. The menu keeps its place on the display; a status panel or log it has no room
beside is hidden until it closes. Hidden, hold B gives the USB to the camera or takes it back (above). The
status readout (Display > Status) is redrawn every frame: the display's and the camera's frame
counters, the sensor's temperature and the last FFC, from the Boson's telemetry row. It is a panel
or a bar along the top or bottom (the Status
item). Its Debug setting is a panel of the output's details instead: the raster's timing, the
picture's size and place, the pixel clock, the video PLL's reference, the frame rate as set and
as measured against the system clock, and the rate the camera is synced to. Its Log setting keeps the boot
screen's lines there, the last 20 of them, with what has happened since (display changes, output
changes, corrections, saves). Settings are kept in the board's EEPROM (0x50, 16-bit addresses); holding B at power-on
resets them.

With the menu closed, pressing B goes through the widgets (also Display > Widgets, or
`settings widgets=...`): none, the histogram at the right or the left, a spot meter at the centre
or following the hottest place, and the histogram with either (`fw/app/widgets.c` has the list and
the logic, `view.c` draws them). The choice is saved 2 s after the last press; other unsaved
settings are not.

The histogram goes in the space beside the picture, on the side asked for: 272 pixels wide if that
fits, else 144. If neither does, or a status readout is there, it goes to the bottom, then the
other side, then over the picture in a corner. It shows how many pixels have each raw value, over
the range shown (the numbers under it: the 1st and 99th percentiles, smoothed) and a little to
each side, dimmer; the tone curve over that, from the palette's first colour to its last; and
under it the colour each value is shown in. The bars are scaled to the tallest. Values far outside the range
(a small hot object, say) are not on it.

The spot meter is a cross on the picture and the mean raw value of the 3 x 3 pixels there, read
from the frame buffer on show. The hottest place is where the gateware's histogram found the
frame's greatest value (`HistPeak`); the cross moves only to one hotter by a sixteenth of the range shown, so that noise does
not move it. Raw values are not temperatures: these are the camera's 16-bit counts.

Raw values are in hexadecimal, 16 bits (`0x5208`), and frame counters 32 bits (`0x00000A3F`).

There are no widgets without a camera or while the host tools have the video, and they give way to the
menu and notices. With any on, everything on the overlay is redrawn at most 33 times a second and in at
most a third of the CPU's time (the Log: about 20), so that the AGC still takes every frame.

At power-on the overlay is a boot screen (`fw/app/splash.c`): the original firmware's banner,
then a line for each thing that happens (the board's ID, the memory test, the settings, the
display, the camera's serial and part numbers and its sensor's), gone 3 s after the camera's video is
up (or it is given up on), counted down on the last line, or at a button. `EVENT` puts a line both there and in the log.

The camera's start-up is a state machine (`fw/app/camera.c`) polled from the main loop: its reset
line low for 50 ms, always; what it says on its UART into the log (lines with `|`), then and later;
nothing sent to it until that text's last line; its serial number, output and telemetry; its own
first flat field correction left to finish; its sync and the settings; a long correction; then
the video opens, 16-17 s after power. 12.9 s of that is the Boson, silent after any reset.
Commands sent sooner crash it, and changes during its own correction can stop its video.

With the video open the firmware watches for a hung camera. The gateware hashes each frame
(`blocks/video/boson.py`, an LFSR over its pixels) and counts those that differ from the last
(`BosonFresh`): a live sensor's noise changes every one. After 5 s without a new one the camera is started again, and the log says whether
its frames, its telemetry and its command port were still going.

The firmware goes on listening to the camera's UART, so `diva.sw.boson` borrows it for each
command (`FwUart`); text the camera sends just then is not logged.

The whole log, over USB:

```sh
python -m diva.sw.bootlog --fw build/fw       # the build the board runs
```

In the menu: colour palette, contrast, scaling and smoothing (Image); averager, automatic FFC and
an FFC now (Camera); output mode, the status readout and the widgets (Display). Automatic FFC is the camera's own (its default), off, or
ours: every 1, 5 or 15 minutes, or when the sensor has moved 0.5, 1 or 2 °C from its
temperature at the last FFC (from the telemetry row); for ours the camera is set to manual FFC.
The output mode's default is Auto: the display's preferred mode if it is one of ours, else the
best its EDID lists, else 720p60. The EDID is read at start and polled for (a look a second, a
re-read every 10 s). Fixed modes the display
does not list are dimmed, but can be picked. A saved one is not used at start, or when another
display comes, if that display's EDID does not list it: Auto's choice is (and the boot screen says
so), the setting staying as saved.

Text is Noto Sans Bold 16 px; numbers, identifiers and the log are Noto Sans Mono Bold 16 px, so
that they keep their width as they change. Both are rendered ahead of time, into `fw/app/font.c`
and `mono.c` by `fw/tools/make_font.py` (`--mono` for the second; `--weight` and `--size` to try
others, with `LINE` and `BASELINE` there and the row heights in `view.c` and `splash.c`).

Equalising, the tone curve is smoothed over frames in raw values, not histogram bins: the
histogram re-ranges as the scene's range moves, and a curve kept per bin would then map raw
values to levels meant for others for a few frames (a flash).

```sh
python -m diva.sw.settings                    # the settings; `output` for one and its choices
python -m diva.sw.settings output=720p50      # change one (add --save to keep it)
python -m diva.sw.buttons hold-a b b hold-a   # button events from the host, for testing the menu
python -m diva.sw.video auto                  # hand the video back after the host tools
```

The host tools that change the video set `FwCtrl.host`, and the firmware then leaves the
video, tone mapping and camera alone until `video auto` or a button press.

The firmware keeps the settings in a model (`fw/app/model.c`: their names, values and the one
way to change them), which the menu (`menu.c`, the buttons' controller) and the host's
commands (`command.c`, through `FwCmd` and `FwReply`) both change, and `view.c` draws. A command
does not depend on what the menu is doing, so the host and the buttons can be used together.

The firmware lays a scene out as a chain of descriptors for the blitter
(`blocks/video/blitter.py`: FILL, EXPAND4 for 4-bit coverage such as the font and rounded
corners, COPY8), which draws it in HyperRAM bursts; at the chain's end the interrupt flips the
planes, taken at the next frame start. The menu is ~145 descriptors, about 2 ms of layout and
2.5 ms of drawing; with the status panel as well ~295, under 9 ms: every frame can be redrawn.
The histogram is ~260 more, 4 ms of layout and 3 ms of drawing.
`gfx_layout_cycles`, `gfx_blit_cycles` and `gfx_blits` (by symbol) give the last scene's.

The tone mapping (`ToneRange` and the LUT) changes a frame at a time: the LUT's writes go to
the bank not in use, and a `ToneCtrl` write (`swap` to bring the new bank in) is taken at the
next frame's start; `ToneStatus.pending` until then. With the camera's telemetry on,
`TelemCtrl.rows` (1 on a Boson 320) keeps its row out of the picture, readable through
`TelemIndex`/`TelemData`.
