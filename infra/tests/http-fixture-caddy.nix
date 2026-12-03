{ pkgs }:
# Keep the fixture on the upstream Caddy release while using the x/net fix
# for CVE-2026-78661. The patch also pins the required Go module updates.
pkgs.caddy.overrideAttrs (previous: {
  src = pkgs.applyPatches {
    name = "http-fixture-caddy-source";
    inherit (previous) src;
    patches = [ ./http-fixture-caddy.patch ];
  };
  vendorHash = "sha256-U58YMg1/XqZ21QUFUtcpyo+u7XoAZf0dK2NNfFW6YHc=";
})
