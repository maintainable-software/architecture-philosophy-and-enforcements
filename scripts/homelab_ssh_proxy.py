"""Relay only to the private UNIX listener owned by the authenticated SSH process."""

import os
import selectors
import socket
import stat
import struct
import sys


def relay(path, expected_pid):
    info = os.lstat(path)
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
        raise RuntimeError("Unexpected forwarding socket")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
        peer.connect(path)
        pid, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        after = os.lstat(path)
        if (pid, uid) != (expected_pid, os.geteuid()) or (after.st_dev, after.st_ino) != (info.st_dev, info.st_ino):
            raise RuntimeError("Forwarding socket no longer belongs to the authenticated session")
        with selectors.DefaultSelector() as selector:
            selector.register(0, selectors.EVENT_READ)
            selector.register(peer, selectors.EVENT_READ)
            while selector.get_map():
                for event, _ in selector.select():
                    if event.fileobj == 0:
                        data = os.read(0, 16384)
                        if data:
                            peer.sendall(data)
                        else:
                            peer.shutdown(socket.SHUT_WR)
                            selector.unregister(0)
                    else:
                        data = peer.recv(16384)
                        if not data:
                            return
                        while data:
                            data = data[os.write(1, data):]


if __name__ == "__main__":
    try:
        if len(sys.argv) != 3:
            raise RuntimeError("Expected the fixed socket and SSH process")
        relay(sys.argv[1], int(sys.argv[2]))
    except (OSError, ValueError, RuntimeError):
        print("Verified installer forwarding failed; no network fallback.", file=sys.stderr)
        sys.exit(1)
