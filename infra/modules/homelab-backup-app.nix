{ config, lib, pkgs, homelabEnrollment, homelabInventory, ... }:
let
  state = "/var/lib/homelab/backup";
  ready = "/var/lib/homelab/state-fixture/ready";
  fence = "/var/lib/homelab/state-fixture.fence";
  builder = homelabInventory.guests.builder;
  port = "2222";
  hostKeyAlias = "[${builder.hostname}]:${port}";
  knownHosts = pkgs.writeText "homelab-backup-known-hosts" ''
    ${hostKeyAlias} ${homelabEnrollment.ssh.builder_host}
  '';
  sshConfig = pkgs.writeText "homelab-backup-ssh.conf" ''
    Host homelab-backup
      HostName ${builder.ipv4}
      Port ${port}
      User homelab-backup
      HostKeyAlias ${hostKeyAlias}
      UserKnownHostsFile ${knownHosts}
      GlobalKnownHostsFile /dev/null
      StrictHostKeyChecking yes
      UpdateHostKeys no
      CheckHostIP no
      IdentityFile ${config.sops.secrets.backup_sftp_private_key.path}
      IdentitiesOnly yes
      BatchMode yes
      ClearAllForwardings yes
      ConnectTimeout 10
      ServerAliveInterval 10
      ServerAliveCountMax 2
  '';
  backup = pkgs.writeShellScriptBin "homelab-backup" ''
    export PATH=${lib.makeBinPath [ pkgs.restic pkgs.openssh ]}:/run/current-system/sw/bin
    export HOME=${state}
    exec ${pkgs.python3}/bin/python3 -I ${../../scripts/homelab_backup.py} snapshot \
      --state-dir ${state} --ssh-config ${sshConfig} \
      --password-file ${config.sops.secrets.restic_password.path} \
      --enrollment-id ${lib.escapeShellArg homelabEnrollment.enrollment_id} -- "$@"
  '';
in
{
  sops = {
    defaultSopsFile = ../targets/lab/enrollment/app.sops.json;
    defaultSopsFormat = "json";
    useSystemdActivation = true;
    age = {
      keyFile = "/var/lib/sops-nix/key.txt";
      generateKey = false;
      sshKeyPaths = lib.mkForce [ ];
      sshKeyFile = null;
      sshKeyCmd = null;
    };
    gnupg = { home = null; sshKeyPaths = lib.mkForce [ ]; };
    secrets = {
      backup_sftp_private_key.mode = "0600";
      restic_password.mode = "0600";
    };
  };
  systemd.services.sops-install-secrets = {
    requires = [ "homelab-enrolled-identity.service" ];
    after = [ "homelab-enrolled-identity.service" ];
  };

  environment.systemPackages = [ backup ];
  systemd.tmpfiles.rules = [ "d ${state} 0700 root root -" ];

  systemd.services.homelab-backup = {
    description = "Export and verify an ordinary scheduled homelab backup";
    wants = [ "network-online.target" ];
    requires = [ "sops-install-secrets.service" ];
    after = [ "network-online.target" "sops-install-secrets.service" ];
    unitConfig.ConditionPathExists = [ ready "!${fence}" ];
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${backup}/bin/homelab-backup scheduled";
      StandardOutput = "null";
      UMask = "0077";
    };
  };
  systemd.timers.homelab-backup = {
    description = "Schedule daily homelab backups with catch-up after downtime";
    wantedBy = [ "timers.target" ];
    unitConfig.ConditionPathExists = [ ready "!${fence}" ];
    timerConfig = {
      OnCalendar = "daily";
      Persistent = true;
      AccuracySec = "1s";
    };
  };
}
