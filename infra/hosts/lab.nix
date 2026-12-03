{ lib, pkgs, homelabEnrollment, homelabInventory, homelabRevision, homelabWorkload, ... }:
let
  activation = pkgs.writeScriptBin "homelab-activate" (
    builtins.replaceStrings
      [ "@python@" "@nix-env@" "@systemctl@" "@enrollment@" ]
      [ "${pkgs.python3}/bin/python3" "${pkgs.nix}/bin/nix-env"
        "${pkgs.systemd}/bin/systemctl" homelabEnrollment.enrollment_id ]
      (builtins.readFile ../modules/activate-system.py)
  );
in
{
  imports = [
    ../modules/installed-boot.nix
    ../modules/installed-access.nix
    (if homelabWorkload == "http" then
      import ../tests/http-fixture.nix {
        target = import ../targets/lab/http-fixture.nix { inventory = homelabInventory; };
        revision = homelabRevision;
      }
    else if homelabWorkload == "state" then
      import ../tests/homelab-state.nix {
        revision = homelabRevision;
        requiredFormat = builtins.fromJSON (builtins.readFile ../tests/homelab-state-format);
      }
    else
      assert homelabWorkload == "headless";
      import ../tests/headless-fixture.nix { revision = homelabRevision; })
  ] ++ lib.optional (homelabWorkload == "state") ../modules/homelab-backup-app.nix;
  # Observable OS-only generation B; accepted generation A used 10.
  boot.kernel.sysctl."vm.swappiness" = 20;
  users.groups.deploy = { };
  users.users.deploy = {
    isNormalUser = true;
    group = "deploy";
    homeMode = "0700";
    createHome = true;
    hashedPassword = "!";
    openssh.authorizedKeys.keys = [ homelabEnrollment.ssh.deployment ];
  };
  services.openssh.settings = {
    AllowUsers = lib.mkForce [
      "operator@${homelabInventory.network.gateway}"
      "deploy@${homelabInventory.guests.builder.ipv4}"
    ];
    DisableForwarding = true;
  };
  # This is an administrative credential: trusted Nix import and activation
  # are separate from the builder's ordinary build/test account.
  nix.settings.trusted-users = lib.mkForce [ "root" "deploy" ];
  nix.settings.allowed-users = lib.mkForce [ "root" "operator" "deploy" ];
  security.sudo.extraRules = [
    {
      users = [ "deploy" ];
      runAs = "root";
      commands = [
        { command = "${activation}/bin/homelab-activate"; options = [ "NOPASSWD" ]; }
      ];
    }
  ];
  environment.systemPackages = [ activation ];
}
