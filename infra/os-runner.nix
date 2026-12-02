{ pkgs, commandSource, commandRevision, target, descriptor }:
let
  source = target.outPath;
  revision = target.rev or null;
  enrollmentPath = "${source}/infra/targets/lab/enrollment";
  digest = path: builtins.hashString "sha256" (builtins.readFile path);
  artifacts = {
    system = "${target.nixosConfigurations.lab.config.system.build.toplevel}";
    installer = "${target.inputs.nixos-anywhere.packages.x86_64-linux.default}";
  } // pkgs.lib.optionalAttrs (descriptor != null) {
    guard = "${target.lib.mkGuardedDisko { inherit descriptor; }}";
    python = "${target.inputs.nixpkgs.legacyPackages.x86_64-linux.python3}/bin/python3";
  };
  contractValue = {
    schema_version = 1;
    target = "lab";
    inherit revision descriptor artifacts;
    swappiness = target.nixosConfigurations.lab.config.boot.kernel.sysctl."vm.swappiness";
    command_revision = commandRevision;
    command_source = "${commandSource}";
    command_nar_hash = commandSource.narHash;
    source = "${source}";
    lock_sha256 = digest "${source}/flake.lock";
    inventory_sha256 = digest "${source}/infra/lab/installers.json";
    public_sha256 = builtins.listToAttrs (map (name: {
      inherit name;
      value = digest "${enrollmentPath}/${name}";
    }) [ "identity.json" "builder.sops.json" "app.sops.json" ]);
    manifest = builtins.fromJSON (builtins.readFile "${enrollmentPath}/identity.json");
    inventory = builtins.fromJSON (builtins.readFile "${source}/infra/lab/installers.json");
  };
  contract = pkgs.writeText "homelab-os-contract.json" (builtins.toJSON contractValue);
in
assert builtins.isString revision && builtins.match "[0-9a-f]{40}" revision != null;
assert builtins.isString commandRevision && builtins.match "[0-9a-f]{40}" commandRevision != null;
assert builtins.isString commandSource.narHash;
(pkgs.writeShellScriptBin "homelab-os" ''
  export PATH=${pkgs.lib.makeBinPath [ pkgs.age pkgs.git pkgs.nix pkgs.openssh pkgs.python3 pkgs.util-linux pkgs.coreutils pkgs.systemd ]}:/run/wrappers/bin
  exec ${pkgs.python3}/bin/python3 -I -c 'import sys; sys.dont_write_bytecode = True; sys.path.insert(0, "${commandSource}/scripts"); from homelab_os import main; raise SystemExit(main("${contract}"))' "$@"
'') // { osContract = contractValue; }
