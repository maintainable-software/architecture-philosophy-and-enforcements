{ role }:
assert builtins.elem role [ "builder" "app" ];
let
  labels = {
    esp = "homelab-${role}-esp";
    root = "homelab-${role}-root";
  };
  fileSystems = {
    "/" = {
      device = "/dev/disk/by-partlabel/${labels.root}";
      fsType = "ext4";
      options = [ "defaults" ];
    };
    "/boot" = {
      device = "/dev/disk/by-partlabel/${labels.esp}";
      fsType = "vfat";
      options = [ "umask=0077" ];
    };
  };
in
{
  inherit labels fileSystems;

  # The installed system uses only fileSystems. An allocation's serial belongs
  # to the one-time installation artifact, never to the installed closure.
  devices = device: {
    disk.root = {
      type = "disk";
      inherit device;
      content = {
        type = "gpt";
        partitions = {
          ESP = {
            label = labels.esp;
            priority = 1;
            size = "1G";
            type = "EF00";
            content = {
              type = "filesystem";
              format = fileSystems."/boot".fsType;
              mountpoint = "/boot";
              mountOptions = fileSystems."/boot".options;
            };
          };
          root = {
            label = labels.root;
            size = "100%";
            type = "8300";
            content = {
              type = "filesystem";
              format = fileSystems."/".fsType;
              mountpoint = "/";
              mountOptions = fileSystems."/".options;
            };
          };
        };
      };
    };
  };
}
