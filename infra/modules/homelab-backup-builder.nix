{ lib, pkgs, homelabEnrollment, homelabInventory, ... }:
let
  user = "homelab-backup";
  port = 2222;
  mountUnit = "srv-homelab\\x2dbackups.mount";
  builder = homelabInventory.guests.builder.ipv4;
  app = homelabInventory.guests.app.ipv4;
  workstation = homelabInventory.network.gateway;
  key = homelabEnrollment.ssh.backup_sftp;
  state = "/var/lib/homelab/backup";
  volume = pkgs.writeShellScriptBin "homelab-backup-volume" ''
    export PATH=${lib.makeBinPath [ pkgs.coreutils pkgs.util-linux pkgs.e2fsprogs pkgs.diffutils pkgs.systemd ]}
    exec ${pkgs.python3}/bin/python3 -I ${../../scripts/homelab_backup_volume.py} \
      --user ${user} --authorized-key ${lib.escapeShellArg key} -- "$@"
  '';
  control = "${volume}/bin/homelab-backup-volume";
  authorizedKeys = "${state}/authorized-keys";
  sshdConfig = pkgs.writeText "homelab-backup-sshd.conf" ''
    AddressFamily inet
    ListenAddress ${builder}
    Port ${toString port}
    PidFile none
    HostKey /etc/ssh/ssh_host_ed25519_key
    AllowUsers ${user}@${app} ${user}@${workstation}
    AuthenticationMethods publickey
    PubkeyAuthentication yes
    AuthorizedKeysFile none
    AuthorizedKeysCommand ${authorizedKeys} authorized-key
    AuthorizedKeysCommandUser root
    PasswordAuthentication no
    KbdInteractiveAuthentication no
    PermitEmptyPasswords no
    PermitRootLogin no
    PermitTTY no
    PermitUserRC no
    PermitUserEnvironment no
    DisableForwarding yes
    UsePAM yes
    PAMServiceName ${user}
    MaxSessions 1
    ChrootDirectory /srv/homelab-backups
    ForceCommand internal-sftp -d /repository -u 077
    Subsystem sftp internal-sftp
  '';
in
{
  assertions = [
    {
      assertion = builtins.match "ssh-ed25519 [A-Za-z0-9+/]{68}" key != null
        && !builtins.elem key [ homelabEnrollment.ssh.operator homelabEnrollment.ssh.deployment ];
      message = "The dedicated backup listener requires the distinct enrolled SFTP public key.";
    }
  ];

  users.groups.${user} = { };
  users.users.${user} = {
    isSystemUser = true;
    group = user;
    home = "/";
    createHome = false;
    shell = "${pkgs.shadow}/bin/nologin";
    hashedPassword = "!";
  };
  # Keep SFTP workers under the listener's cgroup so losing the mount stops
  # both new connections and sessions already holding the mounted chroot.
  security.pam.services.${user} = {
    startSession = false;
    unixAuth = false;
  };

  networking.firewall.allowedTCPPorts = [ port ];
  environment.systemPackages = [ volume ];
  systemd.tmpfiles.rules = [
    "d ${state} 0700 root root -"
    "d /srv/homelab-backups - - - -"
  ];

  # Runtime enrollment is deliberately separate from the system closure. The
  # boot unit can start an enrolled filesystem, and never formats a device.
  systemd.services.homelab-backup-volume = {
    description = "Start the enrolled homelab backup volume and SFTP listener";
    wantedBy = [ "multi-user.target" ];
    wants = [ "network-online.target" ];
    after = [ "network-online.target" "systemd-tmpfiles-setup.service" ];
    unitConfig.ConditionPathExists = [ "${state}/volume.json" "${state}/format-done" ];
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${control} start";
    };
  };

  systemd.services.homelab-backup-sftp = {
    description = "Serve the enrolled homelab backup volume over restricted SFTP";
    bindsTo = [ mountUnit ];
    wants = [ "network-online.target" ];
    requires = [ "homelab-enrolled-identity.service" ];
    after = [ mountUnit "network-online.target" "homelab-enrolled-identity.service" ];
    serviceConfig = {
      Type = "notify-reload";
      # OpenSSH rejects an AuthorizedKeysCommand under a group-writable Nix
      # store. Refresh the root-owned copy when the listener starts.
      ExecStartPre = [
        "${control} guard"
        "${pkgs.coreutils}/bin/install -o root -g root -m 0755 -- ${control} ${authorizedKeys}"
        "${pkgs.openssh}/bin/sshd -t -f ${sshdConfig}"
      ];
      ExecStart = "${pkgs.openssh}/bin/sshd -D -e -f ${sshdConfig}";
      KillMode = "control-group";
      UMask = "0077";
    };
  };
}
