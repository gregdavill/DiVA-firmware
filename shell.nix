# `nix-shell`: the flake's dev shell (needs flakes enabled: experimental-features = nix-command flakes).
(builtins.getFlake (toString ./.)).devShells.${builtins.currentSystem}.default
