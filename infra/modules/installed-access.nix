{ lib, pkgs, homelabRole, homelabEnrollment, ... }:
let
  hostKey = homelabEnrollment.ssh."${homelabRole}_host";
  ageRecipient = homelabEnrollment.age.${homelabRole};
in
{
  # The bounded operator observer projects only public identity and mount facts.
  environment.systemPackages = [ pkgs.python3 pkgs.age ];
  assertions = [
    {
      assertion = homelabEnrollment.schema_version == 1 && homelabEnrollment.target == "lab"
        && lib.all (key: builtins.match "ssh-ed25519 [A-Za-z0-9+/]{68}" key != null)
          [ hostKey homelabEnrollment.ssh.operator homelabEnrollment.ssh.deployment ]
        && builtins.length (lib.unique [ hostKey homelabEnrollment.ssh.operator homelabEnrollment.ssh.deployment ]) == 3;
      message = "Installed homelab access requires the distinct public host, operator and deployment enrollment identities.";
    }
  ];
  users.mutableUsers = false;
  users.users.root.hashedPassword = "!";
  users.users.operator = {
    isNormalUser = true;
    extraGroups = [ "wheel" ];
    createHome = true;
    homeMode = "0700";
    hashedPassword = "!";
    openssh.authorizedKeys.keys = [ homelabEnrollment.ssh.operator ];
  };
  security.sudo.extraRules = [
    {
      users = [ "operator" ];
      runAs = "ALL:ALL";
      commands = [ { command = "ALL"; options = [ "NOPASSWD" ]; } ];
    }
  ];

  services.openssh = {
    enable = true;
    openFirewall = true;
    startWhenNeeded = false;
    authorizedKeysInHomedir = false;
    authorizedKeysFiles = lib.mkForce [ "/etc/ssh/authorized_keys.d/%u" ];
    generateHostKeys = false;
    hostKeys = lib.mkForce [
      { type = "ed25519"; path = "/etc/ssh/ssh_host_ed25519_key"; }
    ];
    settings = {
      AllowUsers = [ "operator" ] ++ lib.optional (homelabRole == "app") "deploy";
      AuthenticationMethods = "publickey";
      PubkeyAuthentication = true;
      PasswordAuthentication = false;
      KbdInteractiveAuthentication = false;
      PermitEmptyPasswords = false;
      PermitRootLogin = "no";
      AllowAgentForwarding = false;
      X11Forwarding = false;
    };
  };
  environment.etc."ssh/ssh_host_ed25519_key.pub".text = hostKey + "\n";

  # The installation transport must stage these private files with ownership
  # root:root and mode 0600. Neither a missing file nor a new enrollment can
  # silently generate a replacement identity at boot.
  systemd.services.homelab-enrolled-identity = {
    description = "Verify the staged permanent homelab host and age identities";
    wantedBy = [ "sysinit.target" ];
    requiredBy = [ "sshd.service" ];
    before = [ "sysinit.target" "sshd.service" "shutdown.target" ];
    after = [ "local-fs.target" ];
    conflicts = [ "shutdown.target" ];
    # sops installs secrets before sysinit.target. Its required identity gate
    # must also run in that phase, without the normal After=sysinit dependency.
    unitConfig.DefaultDependencies = false;
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      UMask = "0077";
    };
    script = ''
      set -euo pipefail
      for key in /etc/ssh/ssh_host_ed25519_key /var/lib/sops-nix/key.txt; do
        test -f "$key" && test ! -L "$key"
        test "$(${pkgs.coreutils}/bin/stat -c '%u:%g:%a' "$key")" = 0:0:600
      done
      host_public="$(${pkgs.openssh}/bin/ssh-keygen -y -P "" -f /etc/ssh/ssh_host_ed25519_key)"
      read -r host_type host_data _ <<< "$host_public"
      test "$host_type $host_data" = ${lib.escapeShellArg hostKey}
      age_public="$(${pkgs.age}/bin/age-keygen -y /var/lib/sops-nix/key.txt)"
      test "$age_public" = ${lib.escapeShellArg ageRecipient}
    '';
  };
}
