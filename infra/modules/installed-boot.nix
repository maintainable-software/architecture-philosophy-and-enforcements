{ lib, homelabRole, homelabInventory, homelabEnrollment, homelabRevision, ... }:
let
  layout = import ../lab/root-layout.nix { role = homelabRole; };
in
{
  system.stateVersion = "26.11";
  system.configurationRevision = homelabRevision;
  environment.etc."homelab-release.json".text = builtins.toJSON {
    schema_version = 1;
    target = "lab";
    role = homelabRole;
    enrollment_id = homelabEnrollment.enrollment_id;
    revision = homelabRevision;
    os_release = "os-a";
  } + "\n";

  networking.hostName = homelabRole;
  networking.domain = homelabInventory.network.dns_domain;
  networking.networkmanager.enable = false;
  networking.dhcpcd.enable = false;
  networking.useDHCP = false;
  networking.useNetworkd = true;
  systemd.network.networks."10-homelab" = {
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

  inherit (layout) fileSystems;
  swapDevices = [ ];
  boot.loader.systemd-boot.enable = true;
  boot.loader.efi.canTouchEfiVariables = true;
  boot.loader.efi.efiSysMountPoint = "/boot";
  boot.loader.timeout = 2;
  boot.initrd.availableKernelModules = [ "virtio_pci" "virtio_blk" "virtio_scsi" ];
  boot.kernelModules = [ "virtio_net" ];
  boot.kernelParams = [ "console=tty0" "console=ttyS0,115200n8" ];
  boot.swraid.enable = lib.mkForce false;

  nix.settings = {
    experimental-features = [ "nix-command" "flakes" ];
    require-sigs = true;
    sandbox = true;
  };
  # Both guests have independent stores and reach each other through the NAT
  # network; no host filesystem, hypervisor socket or shared checkout is used.
}
