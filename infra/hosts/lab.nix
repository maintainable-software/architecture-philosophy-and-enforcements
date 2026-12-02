{ lib, pkgs, homelabEnrollment, ... }:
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
  imports = [ ../modules/installed-boot.nix ../modules/installed-access.nix ];
  # Observable OS-only generation A; the later B changes this actual setting.
  boot.kernel.sysctl."vm.swappiness" = 10;
  users.groups.deploy = { };
  users.users.deploy = {
    isNormalUser = true;
    group = "deploy";
    homeMode = "0700";
    createHome = true;
    hashedPassword = "!";
    openssh.authorizedKeys.keys = [ homelabEnrollment.ssh.deployment ];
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
