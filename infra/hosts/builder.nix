{ config, lib, pkgs, homelabEnrollment, homelabInventory, homelabInstaller, ... }:
{
  imports = [ ../modules/installed-boot.nix ../modules/installed-access.nix ../modules/homelab-backup-builder.nix ];

  users.groups.build = { };
  users.groups.deploy = { };
  users.groups.homelab-releases = { };
  users.users.build = {
    isNormalUser = true;
    group = "build";
    extraGroups = [ "homelab-releases" ];
    home = "/var/lib/homelab/build";
    homeMode = "0700";
    createHome = true;
    hashedPassword = "!";
  };
  users.users.deploy = {
    isNormalUser = true;
    group = "deploy";
    extraGroups = [ "homelab-releases" ];
    home = "/var/lib/homelab/deploy";
    homeMode = "0700";
    createHome = true;
    hashedPassword = "!";
  };
  systemd.tmpfiles.rules = [
    "d /var/lib/homelab 0755 root root -"
    "d /var/lib/homelab/releases 0750 build homelab-releases -"
  ];

  # operator uses sudo -u build or sudo -u deploy for explicit role changes.
  # build has no SSH authorization, sudo rule, private deploy key or Nix trust.
  nix.settings = {
    trusted-users = lib.mkForce [ "root" ];
    allowed-users = lib.mkForce [ "root" "operator" "build" "deploy" ];
    max-jobs = 1;
    cores = 4;
    sandbox-fallback = false;
    extra-sandbox-paths = [ "/dev/kvm" ];
    system-features = lib.mkForce [ "kvm" "nixos-test" "benchmark" "big-parallel" ];
    builders = lib.mkForce "";
  };
  nix.distributedBuilds = false;
  nix.buildMachines = [ ];
  boot.kernelModules = [ "kvm-amd" ];
  # Nix workers deliberately have only the nixbld group. Expose KVM through
  # that primary group instead of relying on supplementary groups they drop.
  services.udev.extraRules = ''
    KERNEL=="kvm", GROUP="nixbld", MODE="0660"
  '';

  sops = {
    defaultSopsFile = ../targets/lab/enrollment/builder.sops.json;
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
    secrets.deployment_ssh_private_key = {
      owner = "deploy";
      group = "deploy";
      mode = "0600";
    };
  };
  systemd.services.sops-install-secrets = {
    requires = [ "homelab-enrolled-identity.service" ];
    after = [ "homelab-enrolled-identity.service" ];
  };
  environment.etc."homelab/app-known-hosts".text =
    "${homelabInventory.guests.app.hostname},${homelabInventory.guests.app.ipv4} ${homelabEnrollment.ssh.app_host}\n";
  environment.etc."homelab/deployment-key-path".text =
    config.sops.secrets.deployment_ssh_private_key.path + "\n";
  environment.systemPackages = with pkgs; [
    bash git jq just nix openssh python3 qemu_kvm util-linux homelabInstaller
  ];
}
