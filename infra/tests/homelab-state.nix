{ revision, requiredFormat }:
{ pkgs, ... }:
let
  service = "homelab-state";
  program = pkgs.writeShellScriptBin "homelab-state" ''
    exec ${pkgs.python3}/bin/python3 ${./homelab-state.py} ${revision} ${toString requiredFormat} "$@"
  '';
  release = pkgs.writeTextFile {
    name = "homelab-state-revision";
    destination = "/revision";
    text = revision + "\n";
  };
in
assert revision != null && builtins.match "[0-9a-f]{40}" revision != null;
assert builtins.elem requiredFormat [ 1 2 ];
{
  system.build.stateFixture = pkgs.symlinkJoin {
    name = "homelab-state-fixture";
    paths = [ program release ];
  };
  environment.systemPackages = [ program ];

  systemd.tmpfiles.rules = [
    "d /var/lib/homelab 0755 root root -"
    "d /run/homelab-state-control 0700 root root -"
  ];

  systemd.services.${service} = {
    description = "Publish the serving homelab state fixture revision and format for this boot";
    wantedBy = [ "multi-user.target" ];
    after = [ "systemd-tmpfiles-setup.service" ];
    unitConfig.ConditionPathExists = "/var/lib/homelab/state-fixture/ready";
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = "${program}/bin/homelab-state start";
      RuntimeDirectory = service;
      RuntimeDirectoryMode = "0700";
      UMask = "0077";
      ProtectSystem = "strict";
      ProtectHome = true;
      ProtectKernelTunables = true;
      NoNewPrivileges = true;
      PrivateNetwork = true;
      CapabilityBoundingSet = "";
      TimeoutStartSec = "10s";
    };
  };
}
