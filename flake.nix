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

  outputs = { self, nixpkgs, disko, sops-nix, nixos-anywhere, ... }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
      counterV1 = pkgs.callPackage ./counter-app/package.nix { schema = 1; };
      counterV2 = pkgs.callPackage ./counter-app/package.nix { schema = 2; };
      # Public inputs stay lazy so enrollment is unnecessary for the shell,
      # diagnostics, firmware, storage probe or standalone nested KVM check.
      enrollment = builtins.fromJSON (builtins.readFile ./infra/targets/lab/enrollment/identity.json);
      inventory = builtins.fromJSON (builtins.readFile ./infra/lab/installers.json);
      revision = self.rev or null;
      mkInstalledHost = role: workload: module: nixpkgs.lib.nixosSystem {
        inherit system;
        specialArgs = {
          homelabRole = role;
          homelabEnrollment = enrollment;
          homelabInventory = inventory;
          homelabRevision = revision;
          homelabWorkload = workload;
          homelabInstaller = nixos-anywhere.packages.${system}.default;
        };
        modules = [ module ] ++ nixpkgs.lib.optional (role == "builder" || workload == "state") sops-nix.nixosModules.sops;
      };
      builder = mkInstalledHost "builder" "http" ./infra/hosts/builder.nix;
      lab = mkInstalledHost "app" "http" ./infra/hosts/lab.nix;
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
      mkOSRunner = { target ? self, descriptor ? null }: import ./infra/os-runner.nix {
        inherit pkgs target descriptor;
        commandSource = self;
        commandRevision = revision;
      };
    in
    {
      nixosModules.counter = import ./counter-app/module.nix;

      nixosConfigurations = {
        inherit builder lab;
        lab-installer = installer;
        lab-recovery = mkInstalledHost "app" "state" ./infra/hosts/lab.nix;
      };

      # Build from a full clean Git revision. The only parameter is a public
      # descriptor from enrolled disk/domain intent and trusted-console facts.
      # The executable itself is the first --store-paths argument; the role's
      # system.build.toplevel is the second. It accepts no runtime arguments.
      lib.mkGuardedDisko = { descriptor }: import ./infra/lab/guarded-disko.nix {
        inherit pkgs disko enrollment inventory revision descriptor;
      };
      lib.mkOSRunner = mkOSRunner;

      checks.${system} = {
        nested-kvm = import ./infra/tests/nested-kvm.nix { inherit pkgs; };
        counter = pkgs.runCommand "homelab-counter-acceptance" {
          nativeBuildInputs = [ (pkgs.python3.withPackages (ps: [ ps.playwright ])) ];
        } ''
          set -o pipefail
          export HOME="$TMPDIR/home"
          mkdir -p "$HOME"
          python3 ${./counter-app/acceptance.py} \
            --v1 ${counterV1}/bin/counter --v2 ${counterV2}/bin/counter \
            --chromium ${pkgs.chromium}/bin/chromium | tee "$out"
        '';
      };

      packages.${system} = {
        counter = counterV2;
        counter-v1 = counterV1;
        counter-v2 = counterV2;
        storage-probe = import ./infra/lab/storage-probe.nix { inherit pkgs; };
        lab-installer = installer.config.system.build.isoImage;
        # Use the matching split flash pair under FV/. A domain owns a mutable
        # copy of OVMF_VARS.fd in native operator state; CODE stays read-only.
        lab-firmware = pkgs.OVMF.fd;
        builder-system = builder.config.system.build.toplevel;
        lab-system = lab.config.system.build.toplevel;
        http-fixture = lab.config.system.build.httpFixture;
        headless-fixture = (import ./infra/lab/release-system.nix {
          nixpkgs = nixpkgs.outPath;
          inherit revision;
          workload = "headless";
        }).fixture;
        homelab-os = mkOSRunner { };
      };

      devShells.${system}.default = pkgs.mkShellNoCC {
        name = "nixos-homelab";

        packages = [
          pkgs.age
          pkgs.bashInteractive
          pkgs.coreutils
          pkgs.git
          pkgs.gitleaks
          pkgs.iproute2
          pkgs.jq
          pkgs.just
          pkgs.libvirt
          pkgs.nix
          (pkgs.nixos-rebuild-ng.override { withShellFiles = false; })
          pkgs.openssh
          pkgs.openssl
          (pkgs.python3.withPackages (ps: [ ps.libvirt-python ]))
          pkgs.qemu_kvm
          pkgs.restic
          pkgs.sops
          pkgs.trivy
          pkgs.util-linux
          pkgs.xorriso
          nixos-anywhere.packages.${system}.default
        ];
      };
    };
}
