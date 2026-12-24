#!/bin/sh
# Makes VexRiscv_Clic.v (and .yaml) here: LiteX's "standard+debug" VexRiscv with clic.patch. Needs
# nix, for sbt, and the network, for the sources and sbt's packages (into the directory given).
#   ./generate.sh <an empty directory to work in>
set -eu
here=$(cd "$(dirname "$0")" && pwd)
work=$(mkdir -p "$1" && cd "$1" && pwd)
fetch() { curl -fsSL "https://codeload.github.com/$1/tar.gz/$2" | tar xz -C "$3" --strip-components "$4" ; }
cd "$work"
mkdir core && fetch litex-hub/pythondata-cpu-vexriscv 642ecfe core 3
mkdir -p core/ext/VexRiscv && fetch SpinalHDL/VexRiscv b6118e5c core/ext/VexRiscv 1
cd core
patch -p1 < "$here/clic.patch"
export SBT_OPTS="-Dsbt.global.base=$work/sbt -Dsbt.ivy.home=$work/ivy -Dsbt.boot.directory=$work/boot"
export COURSIER_CACHE="$work/coursier"
nix shell nixpkgs#jdk17 nixpkgs#sbt -c sbt -java-home "$(nix eval --raw nixpkgs#jdk17.home)" \
    "runMain vexriscv.GenCoreDefault -d --hardwareBreakpointCount 2 --clic --outputFile VexRiscv_Clic"
cp VexRiscv_Clic.v VexRiscv_Clic.yaml "$here"
