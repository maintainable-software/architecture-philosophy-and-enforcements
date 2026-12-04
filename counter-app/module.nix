{ config, lib, pkgs, ... }:
let
  cfg = config.services.homelab-counter;
  service = command: {
    description = "Homelab counter ${command}";
    wantedBy = [ "multi-user.target" ];
    environment = {
      COUNTER_DATABASE = "/var/lib/homelab-counter/counter.sqlite3";
      COUNTER_HOST = cfg.host;
      COUNTER_PORT = toString cfg.port;
    };
    serviceConfig = {
      ExecStart = "${cfg.package}/bin/counter ${command}";
      User = "homelab-counter";
      Group = "homelab-counter";
      StateDirectory = "homelab-counter";
      StateDirectoryMode = "0700";
      Restart = "on-failure";
      PrivateTmp = true;
      ProtectSystem = "strict";
      ProtectHome = true;
      NoNewPrivileges = true;
    };
  };
in
{
  options.services.homelab-counter = {
    enable = lib.mkEnableOption "the homelab counter web server and worker";
    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.callPackage ./package.nix { schema = 2; };
      defaultText = lib.literalExpression "pkgs.callPackage ./package.nix { schema = 2; }";
      description = "Counter release used by both services.";
    };
    host = lib.mkOption {
      type = lib.types.str;
      default = "127.0.0.1";
      description = "Address on which the HTTP server listens.";
    };
    port = lib.mkOption {
      type = lib.types.port;
      default = 8080;
      description = "Port on which the HTTP server listens.";
    };
  };

  config = lib.mkIf cfg.enable {
    users.groups.homelab-counter = { };
    users.users.homelab-counter = {
      isSystemUser = true;
      group = "homelab-counter";
    };
    systemd.services.counter-web = service "serve";
    systemd.services.counter-worker = service "worker";
  };
}
