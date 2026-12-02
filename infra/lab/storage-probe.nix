{ pkgs }:
let
  kernel = pkgs.linux;
  modules = pkgs.makeModulesClosure {
    kernel = pkgs.lib.getOutput "modules" kernel;
    firmware = kernel;
    rootModules = [ "virtio_pci" "virtio_blk" ];
    allowMissing = false;
  };
  init = pkgs.writeScript "homelab-storage-probe-init" (
    builtins.replaceStrings
      [ "@busybox@" "@kmod@" "@modules@" ]
      [ "${pkgs.busybox}" "${pkgs.kmod}" "${modules}" ]
      (builtins.readFile ./storage-probe-init.sh)
  );
  initrd = pkgs.makeInitrdNG {
    name = "homelab-storage-probe-initrd";
    # Script references alone are not followed by make-initrd-ng. Include the
    # programs and ordered module closure explicitly, at their store paths.
    contents = [
      { source = init; target = "/init"; }
      { source = "${pkgs.busybox}/bin"; target = "/bin"; }
      { source = "${pkgs.kmod}/bin/insmod"; }
      { source = modules; }
    ];
  };
  # Exactly 4 KiB, intentionally public and nonsecret. QEMU opens this read-only
  # as a positive DAC control without changing the candidate volume's ancestors.
  control = pkgs.writeText "homelab-storage-probe-dac-control.raw" (
    pkgs.lib.concatStrings (pkgs.lib.replicate 64
      "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef")
  );
in
pkgs.runCommand "homelab-storage-probe" {
  # The preparer may build exactly these four small derivations and this final
  # symlink bundle. Every other input must already exist or be substituted.
  passthru.probeBuilds = map (package: package.drvPath) [ modules init initrd control ];
} ''
  mkdir "$out"
  ln -s ${kernel}/bzImage "$out/kernel"
  ln -s ${initrd}/initrd "$out/initrd"
  ln -s ${control} "$out/dac-control.raw"
''
