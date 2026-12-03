{ nixpkgs, revision, workload }:
let
  app = import (nixpkgs + "/nixos/lib/eval-config.nix") {
    system = "x86_64-linux";
    specialArgs = {
      homelabRole = "app";
      homelabEnrollment = builtins.fromJSON (builtins.readFile ../targets/lab/enrollment/identity.json);
      homelabInventory = builtins.fromJSON (builtins.readFile ./installers.json);
      homelabRevision = revision;
      homelabWorkload = workload;
    };
    modules = [
      ../hosts/lab.nix
      ({ config, ... }: {
        environment.etc."homelab-workload.json".text = builtins.toJSON {
          inherit revision workload;
          fixture = toString (fixtureOutput config);
        };
      })
    ];
  };
  fixtureOutput = config:
    if workload == "http" then config.system.build.httpFixture
    else config.system.build.headlessFixture;
in
{
  system = app.config.system.build.toplevel;
  fixture = fixtureOutput app.config;
}
