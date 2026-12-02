#!@busybox@/bin/sh
# Runs only in the disposable guest. It never partitions or formats a disk.
export PATH=@busybox@/bin:@kmod@/bin
set -eu
set -o pipefail
stage=init
finish() {
  code=$?
  trap - EXIT
  if [ "$code" -ne 0 ]; then
    printf 'HOMELAB_PROBE FAIL stage=%s\n' "$stage"
  fi
  sync
  poweroff -f
  while :; do sleep 60; done
}
trap finish EXIT
mkdir -p /proc /sys /dev /tmp
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
exec </dev/console >/dev/console 2>&1
phase= serial= marker=
for arg in $(cat /proc/cmdline); do
  case "$arg" in
    probe.phase=*) phase=${arg#*=} ;;
    probe.serial=*) serial=${arg#*=} ;;
    probe.marker=*) marker=${arg#*=} ;;
  esac
done
stage=arguments
case "$phase" in write|verify) ;; *) exit 1 ;; esac
case "$serial" in ''|*[!a-zA-Z0-9]*) exit 1 ;; esac
[ "${#serial}" -le 20 ]
case "$marker" in ''|*[!a-f0-9]*) exit 1 ;; esac
[ "${#marker}" -eq 32 ]
stage=modules
while IFS= read -r module; do
  @kmod@/bin/insmod "$module"
done < @modules@/insmod-list
stage=identity
attempt=0
while [ ! -e /sys/block/vda/serial ] && [ "$attempt" -lt 50 ]; do
  sleep 0.1
  attempt=$((attempt + 1))
done
set -- /sys/block/vd*
[ "$#" -eq 1 ] && [ "$1" = /sys/block/vda ]
disk=/dev/vda
[ -b "$disk" ]
[ "$(cat /sys/block/vda/serial)" = "$serial" ]
[ "$(cat /sys/block/vda/size)" = 524288 ]
boot_id=$(cat /proc/sys/kernel/random/boot_id)
printf 'HOMELAB_PROBE identity phase=%s serial=%s sectors=524288 boot_id=%s\n' "$phase" "$serial" "$boot_id"

# Expected content is generated in initramfs RAM in both phases. Only the write
# phase may open the block device for writing. The verify attachment is read-only.
dd if=/dev/zero bs=1048576 count=16 2>/dev/null | tr '\000' '\245' > /payload
payload_hash=$(sha256sum /payload | cut -d ' ' -f 1)
printf 'homelab-storage-probe:%s\n' "$marker" > /marker
dd if=/marker of=/expected-marker bs=4096 count=1 conv=sync 2>/dev/null
if [ "$phase" = write ]; then
  stage=blank
  zero_hash=$(dd if=/dev/zero bs=1048576 count=256 2>/dev/null | sha256sum | cut -d ' ' -f 1)
  disk_hash=$(dd if="$disk" bs=1048576 count=256 2>/dev/null | sha256sum | cut -d ' ' -f 1)
  [ "$disk_hash" = "$zero_hash" ]
  printf 'HOMELAB_PROBE blank serial=%s bytes=268435456\n' "$serial"
  stage=write
  dd if=/expected-marker of="$disk" bs=4096 count=1 conv=notrunc 2>/dev/null
  dd if=/payload of="$disk" bs=1048576 seek=1 count=16 conv=notrunc 2>/dev/null
  sync
  blockdev --flushbufs "$disk"
else
  stage=verify
  [ "$(cat /sys/block/vda/ro)" = 1 ]
fi
dd if="$disk" of=/observed-marker bs=4096 count=1 2>/dev/null
cmp /expected-marker /observed-marker
dd if="$disk" of=/observed-payload bs=1048576 skip=1 count=16 2>/dev/null
cmp /payload /observed-payload
printf 'HOMELAB_PROBE PASS phase=%s marker=%s sha256=%s boot_id=%s\n' "$phase" "$marker" "$payload_hash" "$boot_id"
