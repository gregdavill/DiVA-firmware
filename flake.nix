{
  description = "DiVA Amaranth gateware: Boson thermal camera to HDMI";

  # Toolchain and Python environment for the Amaranth gateware in `diva/`. Taken from
  # ecpbreaker-examples (same nixpkgs pin in flake.lock). LUNA is not an input: it is the
  # git submodule `diva/vendor/luna` (gregdavill's fork), put on PYTHONPATH by the shell.
  # The LiteX gateware in `gateware/` keeps its own environment.

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        # amaranth 0.5.x requires pyvcd<0.5; nixpkgs moved to 0.5.0. Pin 0.4.1.
        pyvcdOverlay = final: prev: {
          pythonPackagesExtensions = prev.pythonPackagesExtensions ++ [
            (pyfinal: pyprev: {
              pyvcd = pyprev.pyvcd.overridePythonAttrs (old: rec {
                version = "0.4.1";
                src = final.fetchPypi {
                  pname = "pyvcd";
                  inherit version;
                  hash = "sha256-3GJ16Vp5SbgjYIarLm0Dr+3nNEEkPsUQnJ6okHfz1pY=";
                };
                build-system = with pyfinal; [ setuptools setuptools-scm ];
              });
            })
          ];
        };

        pkgs = import nixpkgs { inherit system; overlays = [ pyvcdOverlay ]; };

        python = pkgs.python313.withPackages (ps: with ps; [
          amaranth
          amaranth-boards
          amaranth-soc
          systemrdl-compiler
          typing-extensions
          usb-protocol
          libusb1           # LUNA's
          pyserial          # LUNA's
          pyusb             # host tools (diva/sw)
          freetype-py       # diva/fw/tools/make_font.py
          pytest
        ]);

        # wishbone-tool (litex-hub/wishbone-utils) serves GDB over the USB Wishbone bridge;
        # nixpkgs only lists it for Linux, but it builds on macOS too.
        wishbone-tool = pkgs.wishbone-tool.overrideAttrs (old: {
          meta = old.meta // { platforms = pkgs.lib.platforms.unix; };
        });
      in
      {
        devShells.default = pkgs.mkShell {
          # LLVM for the RV32IM firmware (clang --target=riscv32, ld.lld, llvm-objcopy); gdb
          # (multi-target, RISC-V included) and wishbone-tool to debug it over USB.
          packages = [ python wishbone-tool ] ++ (with pkgs; [
            yosys nextpnr trellis dfu-util git gnumake
            llvmPackages.clang-unwrapped llvmPackages.lld llvmPackages.llvm
            gdb
          ]);

          shellHook = ''
            root="$(git rev-parse --show-toplevel)"
            export PYTHONPATH="$root/diva/vendor/luna:$root"
            export DIVA_FONT_DIR="${pkgs.inter}/share/fonts"
            export DIVA_MONO_FONT_DIR="${pkgs.jetbrains-mono}/share/fonts"
            [ -f "$root/diva/vendor/luna/luna/__init__.py" ] ||
              echo "warning: diva/vendor/luna is empty: run \`git submodule update --init diva/vendor/luna\`"
          '';
        };
      });
}
