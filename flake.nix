{
  description = "Pinned workstation and builder tools for the NixOS homelab";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";

    disko = {
      url = "github:nix-community/disko";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    sops-nix = {
      url = "github:Mic92/sops-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    nixos-anywhere = {
      url = "github:nix-community/nixos-anywhere";
      inputs.nixpkgs.follows = "nixpkgs";
      inputs.disko.follows = "disko";
    };
  };

  outputs = { nixpkgs, nixos-anywhere, ... }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
    in
    {
      packages.${system}.storage-probe = import ./infra/lab/storage-probe.nix { inherit pkgs; };

      devShells.${system}.default = pkgs.mkShellNoCC {
        name = "nixos-homelab";

        packages = [
          pkgs.age
          pkgs.bashInteractive
          pkgs.coreutils
          pkgs.git
          pkgs.iproute2
          pkgs.jq
          pkgs.just
          pkgs.libvirt
          pkgs.nix
          (pkgs.nixos-rebuild-ng.override { withShellFiles = false; })
          pkgs.openssh
          pkgs.python3
          pkgs.qemu_kvm
          pkgs.sops
          pkgs.util-linux
          nixos-anywhere.packages.${system}.default
        ];
      };
    };
}
