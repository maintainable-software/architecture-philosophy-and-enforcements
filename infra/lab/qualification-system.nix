{ nixpkgs, source ? null, revision ? null, hostname ? "qualification",
  ipv4 ? "10.0.2.15", image ? false, workload ? "http", includeHttp ? true,
  bootRecovery ? false, counterSchema ? null }:
let
  pkgs = import nixpkgs { system = "x86_64-linux"; };
  inherit (pkgs) lib;
  seed = "/var/lib/homelab/qualification";
  fixturePaths = "/var/lib/homelab/http-fixture";
  system = import (nixpkgs + "/nixos/lib/eval-config.nix") {
    inherit pkgs;
    system = "x86_64-linux";
    modules = [
      ({ pkgs, ... }: {
        system.stateVersion = "26.11";
        boot.loader.grub = {
          enable = true;
          devices = [ "/dev/vda" ];
          extraConfig = lib.optionalString bootRecovery ''
            serial --unit=0 --speed=115200
            terminal_output --append serial
          '';
        };
        boot.initrd.availableKernelModules = [ "virtio_pci" "virtio_blk" "ahci" "sr_mod" "iso9660" ];
        boot.kernelParams = [ "console=ttyS0" ];
        fileSystems."/" = {
          device = "/dev/disk/by-label/nixos";
          fsType = "ext4";
          noCheck = true;
        };

        networking = {
          hostName = pkgs.lib.removeSuffix ".test" hostname;
          domain = if source == null then null else "test";
          useDHCP = true;
          enableIPv6 = false;
          hosts = {
            "127.0.0.1" = [ "cache.nixos.org" ];
            "127.0.0.2" = [ "registry.npmjs.org" ];
            "127.0.0.3" = [ "proxy.golang.org" ];
            "127.0.0.4" = [ "sum.golang.org" ];
          };
        };
        users.users.check = { isNormalUser = true; hashedPassword = "!"; };
        services.openssh = {
          enable = true;
          openFirewall = true;
          generateHostKeys = false;
          authorizedKeysFiles = [ "${seed}/authorized_keys" ];
          hostKeys = [{ path = "${seed}/ssh_host_ed25519_key"; type = "ed25519"; }];
          settings = {
            PermitRootLogin = "prohibit-password";
            PasswordAuthentication = false;
            KbdInteractiveAuthentication = false;
            AllowUsers = [ "root" ];
            AllowTcpForwarding = "remote";
            GatewayPorts = "clientspecified";
            PermitListen = "127.0.0.1:443 127.0.0.2:443 127.0.0.3:443 127.0.0.4:443";
            X11Forwarding = false;
            AllowAgentForwarding = false;
          };
        };

        systemd.services.qualification-seed = {
          description = "Install the disposable guest's test identities";
          requiredBy = [ "sshd.service" ];
          before = [ "sshd.service" ];
          unitConfig.ConditionPathExists = "!${seed}/enrolled";
          serviceConfig.Type = "oneshot";
          path = [ pkgs.coreutils pkgs.util-linux ];
          script = ''
            install -d -m 0700 ${seed}
            medium=/run/qualification-seed
            install -d -m 0700 "$medium"
            for attempt in $(seq 1 20); do
              test ! -e /dev/disk/by-label/HOMELABRUN || break
              sleep 1
            done
            mount -t iso9660 -o ro,nosuid,nodev,noexec /dev/disk/by-label/HOMELABRUN "$medium"
            trap 'umount "$medium"' EXIT
            install -m 0600 "$medium/authorized_keys" "$medium/ssh_host_ed25519_key" ${seed}/
            ${lib.optionalString includeHttp ''
              install -d -m 0700 ${fixturePaths}
              install -m 0600 "$medium/server.crt" "$medium/server.key" "$medium/synthetic-secret" ${fixturePaths}/
            ''}
            touch ${seed}/enrolled
          '';
        };

        nix.settings = {
          experimental-features = [ "nix-command" "flakes" ];
          require-sigs = true;
          sandbox = true;
          max-jobs = 2;
        };
        documentation.enable = false;
        environment.systemPackages = with pkgs; [
          curl git gnutar iproute2 jq nodejs_24 openssl (python3.withPackages (ps: [
            ps.libvirt-python ps.markdown-it-py ps.pyyaml
          ])) util-linux
        ] ++ lib.optional bootRecovery pkgs.grub2;
      })
    ] ++ lib.optionals (source != null) [
      {
        environment.etc."homelab-qualification-revision".text = revision + "\n";
        system.configurationRevision = revision;
      }
    ] ++ lib.optionals (source != null && workload == "http") [
      ({ config, ... }: {
        environment.etc."homelab-qualification-runtime".text = builtins.toJSON
          (lib.genAttrs [ "http" "proxy" ] (role:
            builtins.head (lib.splitString " " config.systemd.services."homelab-fixture-${role}".serviceConfig.ExecStart)));
      })
      (import (source + "/infra/tests/http-fixture.nix") {
        inherit revision;
        target = {
          inherit hostname ipv4;
          tls = {
            certificate = "${fixturePaths}/server.crt";
            key = "${fixturePaths}/server.key";
            protocols = "tls1.2 tls1.3";
          };
          secret = "${fixturePaths}/synthetic-secret";
        };
      })
    ] ++ lib.optionals (source != null && workload == "headless") [
      (import (source + "/infra/tests/headless-fixture.nix") { inherit revision; })
    ] ++ lib.optionals (source != null && workload == "counter") [
      (source + "/counter-app/module.nix")
      {
        assertions = [{
          assertion = builtins.elem counterSchema [ 1 2 ];
          message = "A counter rehearsal requires schema 1 or 2.";
        }];
        services.homelab-counter = {
          enable = true;
          package = pkgs.callPackage (source + "/counter-app/package.nix") { schema = counterSchema; };
        };
        # A reboot during backup must keep both v1 writers stopped. The
        # partial-activation rehearsal also holds the worker through the v2 boot.
        systemd.services = let
          v1Fence = lib.optional (counterSchema == 1) "!/var/lib/homelab/counter-cutover/v1-fenced";
        in {
          counter-web.unitConfig.ConditionPathExists = v1Fence;
          counter-worker.unitConfig.ConditionPathExists =
            v1Fence ++ [ "!/var/lib/homelab/counter-cutover/worker-held" ];
        };
      }
    ];
  };
in
if image then
  import (nixpkgs + "/nixos/lib/make-disk-image.nix") {
    inherit pkgs;
    inherit (pkgs) lib;
    inherit (system) config;
    name = "homelab-qualification-system";
    format = "qcow2";
    diskSize = 16384;
    copyChannel = false;
    # Preseed the trusted source and common runtime closure for offline builds.
    additionalPaths = [
      (builtins.storePath (toString nixpkgs))
    ] ++ lib.optionals includeHttp [
      pkgs.caddy
      pkgs.busybox
      (import ../tests/http-fixture-caddy.nix { inherit pkgs; })
    ];
  }
else assert builtins.elem workload [ "http" "headless" "counter" ]; {
  system = system.config.system.build.toplevel;
  fixture = if workload == "counter" then system.config.services.homelab-counter.package
    else system.config.system.build.${if workload == "http" then "httpFixture" else "headlessFixture"};
}
