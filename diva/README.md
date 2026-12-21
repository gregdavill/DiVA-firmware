# DiVA gateware

The DiVA gateware/firmware built using Amaranth and amaranth-soc.

## Environment

The flake at the repository root pins Amaranth, amaranth-soc, systemrdl-compiler,
usb-protocol, Yosys, nextpnr-ecp5, Trellis and dfu-util. LUNA is the submodule
`diva/vendor/luna` (github.com/gregdavill/luna, branch `amaranth-wiring`).

```sh
git submodule update --init diva/vendor/luna
nix develop
python -m diva                  # build/diva/top.bit and top.dfu
python -m diva --program        # and flash it (the bootloader must be running)
python -m pytest diva/test
```

## Talking to it

The board enumerates as `1209:5af1` with a DFU runtime interface and a Wishbone bridge
on EP0, so `wishbone-tool` works, as does:

```sh
python -m diva.sw.wb                       # the system registers
python -m diva.sw.wb write 0xf0000010 0xc  # LED blue (manual)
python -m diva.sw.wb reboot --bootloader   # or: dfu-util -e
```

Staying in the bootloader after `dfu-util -e` or `reboot --bootloader` needs the latest
DiVA-bootloader, which stays when the flash Write Enable Latch is set. The older foboot
based bootloader was configured to only stay when the top button was held.
