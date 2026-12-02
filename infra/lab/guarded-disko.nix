{ pkgs, disko, enrollment, inventory, revision, descriptor }:
let
  inherit (pkgs) lib;
  fields = lib.sort builtins.lessThan [
    "schema_version" "target" "role" "enrollment_id" "allocation_id"
    "serial" "logical_bytes" "domain_uuid" "boot_id" "hostname" "mac"
    "ipv4" "ssh_host_key"
  ];
  uuid = value: builtins.isString value
    && builtins.match "[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}" value != null;
  role = descriptor.role;
  prefix = { builder = "hbr-"; app = "hap-"; }.${role};
  serial = prefix + builtins.substring 0 16 (builtins.replaceStrings [ "-" ] [ "" ] descriptor.allocation_id);
  bytes = { builder = 85899345920; app = 34359738368; }.${role};
  layout = import ./root-layout.nix { inherit role; };
  raw = disko.lib._cliDestroyFormatMount {
    disko.devices = layout.devices "/dev/disk/by-id/virtio-${serial}";
  } pkgs;
  publicDescriptor = pkgs.writeText "homelab-${role}-install-descriptor.json" (builtins.toJSON descriptor);
in
# Reject unknown fields before writing the descriptor into the store. Only
# public enrollment/installer/allocation facts are accepted by this interface.
assert builtins.isAttrs descriptor && builtins.attrNames descriptor == fields;
assert builtins.isInt descriptor.schema_version && descriptor.schema_version == 1 && descriptor.target == "lab";
assert builtins.elem role [ "builder" "app" ];
assert descriptor.enrollment_id == enrollment.enrollment_id && uuid descriptor.enrollment_id;
assert uuid descriptor.allocation_id && uuid descriptor.domain_uuid && uuid descriptor.boot_id;
assert descriptor.serial == serial && builtins.isInt descriptor.logical_bytes && descriptor.logical_bytes == bytes;
assert descriptor.hostname == "homelab-installer";
assert descriptor.ipv4 == inventory.guests.${role}.ipv4;
assert builtins.isString descriptor.mac
  && builtins.match "52:54:00:([0-9a-f]{2}:){2}[0-9a-f]{2}" descriptor.mac != null;
assert builtins.isString descriptor.ssh_host_key
  && builtins.match "ssh-ed25519 [A-Za-z0-9+/]{68}" descriptor.ssh_host_key != null;
assert !(builtins.elem descriptor.ssh_host_key [ enrollment.ssh.builder_host enrollment.ssh.app_host ]);
assert builtins.isString revision && builtins.match "[0-9a-f]{40}" revision != null;
pkgs.writeScript "homelab-${role}-guarded-disko" (
  builtins.replaceStrings
    [ "@python@" "@descriptor@" "@enrollment@" "@inventory@" "@revision@"
      "@raw-disko@" "@ip@" "@lsblk@" "@wipefs@" "@udevadm@" ]
    [ "${pkgs.python3}/bin/python3" "${publicDescriptor}"
      "${../targets/lab/enrollment/identity.json}" "${./installers.json}" revision
      "${raw}/bin/disko-destroy-format-mount" "${pkgs.iproute2}/bin/ip"
      "${pkgs.util-linux}/bin/lsblk" "${pkgs.util-linux}/bin/wipefs"
      "${pkgs.systemd}/bin/udevadm" ]
    (builtins.readFile ./install-guard.py)
)
