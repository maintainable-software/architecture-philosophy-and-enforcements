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
    from typing import Any, cast

    machine.start()
    assert machine.qmp_client is not None
    reply = cast(dict[str, Any], machine.qmp_client.send("query-accelerators"))
    print("HOMELAB_QMP_ACCELERATOR " + json.dumps(reply, sort_keys=True))
    assert reply["return"]["enabled"] == "kvm", reply
    machine.wait_for_unit("multi-user.target")
    machine.succeed("test $(uname -m) = x86_64")
    machine.succeed("test $(cat /etc/homelab-nested-proof) = nested-guest-reached")
  '';
}).overrideTestDerivation (_: {
  preferLocalBuild = true;
  allowSubstitutes = false;
  requiredSystemFeatures = [ "kvm" "nixos-test" ];
})
