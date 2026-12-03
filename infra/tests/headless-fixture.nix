{ revision }:
{ pkgs, ... }:
let
  service = "homelab-fixture-headless";
  release = pkgs.writeTextFile {
    name = "homelab-headless-fixture";
    destination = "/revision";
    text = assert revision != null && builtins.match "[0-9a-f]{40}" revision != null;
      revision + "\n";
  };
in
{
  system.build.headlessFixture = release;
  users.groups.${service} = { };
  users.users.${service} = {
    isSystemUser = true;
    group = service;
  };

  systemd.services.${service} = {
    description = "Publish the packaged homelab fixture revision for this boot";
    wantedBy = [ "multi-user.target" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      User = service;
      Group = service;
      RuntimeDirectory = service;
      RuntimeDirectoryMode = "0755";
      UMask = "0022";
      ProtectSystem = "strict";
      ProtectHome = true;
      NoNewPrivileges = true;
      PrivateNetwork = true;
    };
    path = [ pkgs.coreutils ];
    script = ''
      install -m 0444 ${release}/revision "$RUNTIME_DIRECTORY/revision"
      install -m 0444 /proc/sys/kernel/random/boot_id "$RUNTIME_DIRECTORY/boot-id"
    '';
  };
}
