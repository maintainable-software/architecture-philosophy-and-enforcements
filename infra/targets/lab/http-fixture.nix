{ inventory }:
{
  inherit (inventory.guests.app) hostname ipv4;
  tls = {
    certificate = "/var/lib/homelab/http-fixture/server.crt";
    key = "/var/lib/homelab/http-fixture/server.key";
    protocols = "tls1.2 tls1.3";
  };
  secret = "/var/lib/homelab/http-fixture/synthetic-secret";
}
