{ pkgs }:
(pkgs.testers.runNixOSTest {
  name = "homelab-nested-kvm";
  nodes.machine = { lib, ... }: {
    system.stateVersion = "26.11";
    virtualisation = {
      cores = 1;
      memorySize = 512;
      qemu.forceAccel = lib.mkForce true;
      qemu.options = [ "-cpu host" ];
    };
    environment.etc."homelab-nested-proof".text = "nested-guest-reached\n";
  };
  testScript = ''
    import json
    import os
    from pathlib import Path
    from typing import Any, cast

    kvm = os.open("/dev/kvm", os.O_RDWR | os.O_CLOEXEC)
    os.close(kvm)
    print("HOMELAB_SANDBOX " + json.dumps({
        "uid": os.geteuid(),
        "gid": os.getegid(),
        "uid_map": Path("/proc/self/uid_map").read_text(),
        "gid_map": Path("/proc/self/gid_map").read_text(),
        "kvm_opened_read_write": True,
        "user_namespace": os.readlink("/proc/self/ns/user"),
        "namespaces": {
            name: os.readlink("/proc/self/ns/" + name)
            for name in ("mnt", "pid", "net", "ipc", "uts")
        },
    }, sort_keys=True))
    machine.start()
    assert machine.qmp_client is not None
    reply = cast(dict[str, Any], machine.qmp_client.send("query-accelerators"))
    print("HOMELAB_QMP_ACCELERATOR " + json.dumps(reply, sort_keys=True))
    assert reply["return"]["enabled"] == "kvm", reply
    machine.wait_for_unit("multi-user.target")
    machine.succeed("test $(uname -m) = x86_64")
    machine.succeed("test $(cat /etc/homelab-nested-proof) = nested-guest-reached")
    print("HOMELAB_NESTED_ASSERTION " + json.dumps({
        "assertion": "nested-guest-reached",
        "architecture": machine.succeed("uname -m").strip(),
        "boot_id": machine.succeed("cat /proc/sys/kernel/random/boot_id").strip(),
    }, sort_keys=True))
  '';
}).overrideTestDerivation (_: {
  preferLocalBuild = true;
  allowSubstitutes = false;
  requiredSystemFeatures = [ "kvm" "nixos-test" ];
})
