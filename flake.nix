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
      installer = nixpkgs.lib.nixosSystem {
        inherit system;
        # Keep enrollment resolution lazy: the shell, diagnostics, probe, and
        # firmware do not need even the public target files to be present.
        specialArgs.installerAuthorizedKeys =
          let
            enrollment = builtins.fromJSON (
              builtins.readFile ./infra/targets/lab/enrollment/identity.json
            );
          in
          assert enrollment.schema_version == 1 && enrollment.target == "lab";
          [ enrollment.ssh.operator enrollment.ssh.deployment ];
        modules = [ ./infra/lab/installer.nix ];
      };
    in
    {
      nixosConfigurations.lab-installer = installer;

      packages.${system} = {
        storage-probe = import ./infra/lab/storage-probe.nix { inherit pkgs; };
        lab-installer = installer.config.system.build.isoImage;
        # Use the matching split flash pair under FV/. A domain owns a mutable
        # copy of OVMF_VARS.fd in native operator state; CODE stays read-only.
        lab-firmware = pkgs.OVMF.fd;
      };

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
          (pkgs.python3.withPackages (ps: [ ps.libvirt-python ]))
          pkgs.qemu_kvm
          pkgs.sops
          pkgs.util-linux
          nixos-anywhere.packages.${system}.default
        ];
      };
    };
}
