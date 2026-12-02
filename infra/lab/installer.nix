{ lib, modulesPath, pkgs, installerAuthorizedKeys, ... }:
let
  identityCommand = pkgs.writeScriptBin "homelab-installer-identity" (
    builtins.replaceStrings
      [ "@python@" "@ip@" "@systemctl@" ]
      [ "${pkgs.python3}/bin/python3" "${pkgs.iproute2}/bin/ip" "${pkgs.systemd}/bin/systemctl" ]
      (builtins.readFile ./installer-identity.py)
  );
in
{
  imports = [ (modulesPath + "/installer/cd-dvd/installation-cd-minimal.nix") ];

  assertions = [
    {
      assertion = builtins.length installerAuthorizedKeys == 2
        && builtins.length (lib.unique installerAuthorizedKeys) == 2
        && lib.all (key: builtins.match "ssh-ed25519 [A-Za-z0-9+/]{68}" key != null)
          installerAuthorizedKeys;
      message = "The lab installer requires the two distinct enrolled Ed25519 public keys.";
    }
  ];

  system.stateVersion = "26.11";
  networking.hostName = "homelab-installer";
  image.baseName = lib.mkForce "homelab-installer-x86_64-linux";
  isoImage.volumeID = "HOMELAB_INSTALLER";
  isoImage.makeEfiBootable = true;
  isoImage.forceTextMode = true;

  # The ISO uses upstream GRUB for removable-media EFI boot. Installed hosts
  # will use systemd-boot with the same OVMF firmware. Boot the normal entry
  # unattended, without copytoram, installation, or any persistent disk mount.
  boot.loader.timeout = lib.mkForce 1;
  boot.kernelParams = [ "console=tty0" "console=ttyS0,115200n8" ];
  boot.initrd.availableKernelModules = [ "virtio_pci" "virtio_blk" "virtio_scsi" ];
  boot.kernelModules = [ "virtio_net" ];
  boot.swraid.enable = lib.mkForce false;

  # Match the device class, not a role, interface name, IP, or MAC. MAC-based
  # DHCP identities allow the later libvirt reservations to survive cold boots.
  networking.networkmanager.enable = lib.mkForce false;
  networking.dhcpcd.enable = lib.mkForce false;
  networking.useDHCP = false;
  networking.useNetworkd = true;
  systemd.network.networks."10-homelab-installer" = {
    matchConfig.Driver = "virtio_net";
    networkConfig = {
      DHCP = "ipv4";
      IPv6AcceptRA = false;
      LinkLocalAddressing = "no";
    };
    dhcpV4Config = {
      ClientIdentifier = "mac";
      SendHostname = false;
      UseHostname = false;
    };
  };

  services.openssh = {
    enable = true;
    startWhenNeeded = false;
    openFirewall = true;
    authorizedKeysInHomedir = false;
    authorizedKeysFiles = lib.mkForce [ "/etc/ssh/authorized_keys.d/%u" ];
    # Upstream sshd-keygen creates this at boot on the ISO's tmpfs root. No
    # enrolled installed-host key or private input belongs in the media.
    generateHostKeys = true;
    hostKeys = lib.mkForce [
      { type = "ed25519"; path = "/etc/ssh/ssh_host_ed25519_key"; }
    ];
    settings = {
      AllowUsers = [ "root" ];
      AuthenticationMethods = "publickey";
      PubkeyAuthentication = true;
      PasswordAuthentication = false;
      KbdInteractiveAuthentication = false;
      PermitEmptyPasswords = false;
      PermitRootLogin = "prohibit-password";
    };
  };
  users.users.root.openssh.authorizedKeys = {
    keys = lib.mkForce installerAuthorizedKeys;
    keyFiles = lib.mkForce [ ];
  };

  # Preserve the upstream local nixos autologin and passwordless sudo. Only a
  # trusted libvirt console may supply the response used to enroll SSH trust.
  environment.systemPackages = [ identityCommand ];
  services.getty.helpLine = lib.mkForce ''
    Lab installer: SSH accepts only the enrolled operator and deployment keys.
    From the trusted local serial console, run:
      sudo -n homelab-installer-identity CHALLENGE
    CHALLENGE is a fresh 64-character lowercase hex value from the operator.
  '';
}
