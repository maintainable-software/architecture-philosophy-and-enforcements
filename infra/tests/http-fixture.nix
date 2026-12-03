{ target, revision }:
{ lib, pkgs, ... }:
let
  upstream = "127.0.0.1:8080";
  httpsPort = 443;
  httpUser = "homelab-fixture-http";
  proxyUser = "homelab-fixture-proxy";
  caddy = import ./http-fixture-caddy.nix { inherit pkgs; };
  release = pkgs.writeTextFile {
    name = "homelab-http-fixture";
    destination = "/index.html";
    text = assert revision != null && builtins.match "[0-9a-f]{40}" revision != null;
      revision + "\n";
  };
  proxyConfig = pkgs.writeText "homelab-fixture.Caddyfile" ''
    {
      admin off
      persist_config off
      auto_https off
      servers {
        protocols h1 h2
      }
    }

    https://${target.hostname}:${toString httpsPort} {
      bind ${target.ipv4}
      tls {$CREDENTIALS_DIRECTORY}/tls-cert {$CREDENTIALS_DIRECTORY}/tls-key {
        protocols ${target.tls.protocols}
      }
      reverse_proxy ${upstream}
    }
  '';
  serviceIdentity = name: {
    User = name;
    Group = name;
    RuntimeDirectory = name;
    RuntimeDirectoryMode = "0700";
    WorkingDirectory = "/run/${name}";
    UMask = "0077";
    ProtectSystem = "strict";
    ProtectHome = true;
    NoNewPrivileges = true;
  };
in
{
  system.build.httpFixture = release;
  users.groups = lib.genAttrs [ httpUser proxyUser ] (_: { });
  users.users = lib.genAttrs [ httpUser proxyUser ] (name: {
    isSystemUser = true;
    group = name;
  });
  networking.firewall.allowedTCPPorts = [ httpsPort ];

  systemd.services.${httpUser} = {
    description = "Serve the packaged homelab fixture revision on loopback";
    wantedBy = [ "multi-user.target" ];
    serviceConfig = serviceIdentity httpUser // {
      LoadCredential = "synthetic-secret:${target.secret}";
      ExecStart = "${pkgs.busybox}/bin/httpd -f -p ${upstream} -h ${release}";
    };
  };
  systemd.services.${proxyUser} = {
    description = "Serve the homelab fixture over HTTPS";
    wantedBy = [ "multi-user.target" ];
    wants = [ "network-online.target" ];
    requires = [ "${httpUser}.service" ];
    after = [ "network-online.target" "${httpUser}.service" ];
    environment.XDG_DATA_HOME = "/run/${proxyUser}";
    serviceConfig = serviceIdentity proxyUser // {
      LoadCredential = [ "tls-cert:${target.tls.certificate}" "tls-key:${target.tls.key}" ];
      AmbientCapabilities = [ "CAP_NET_BIND_SERVICE" ];
      CapabilityBoundingSet = [ "CAP_NET_BIND_SERVICE" ];
      ExecStart = "${caddy}/bin/caddy run --config ${proxyConfig} --adapter caddyfile";
    };
  };
}
