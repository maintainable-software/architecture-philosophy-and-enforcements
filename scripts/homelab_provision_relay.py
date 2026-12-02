"""Bounded public handshake and two-file private stream; no transcript contains keys."""

import json
import os
import select
import time

from homelab_disk_state import identity, private, require
from homelab_install_transport import new_file


MAX_MESSAGE = 32768
MAX_KEY = 16384


class Channel:
    def __init__(self, incoming, outgoing, *, timeout=120):
        self.incoming = incoming
        self.outgoing = outgoing
        self.timeout = timeout
        self.buffer = bytearray()

    def read(self, length):
        deadline = time.monotonic() + self.timeout
        while len(self.buffer) < length:
            remaining = deadline - time.monotonic()
            require(remaining > 0, 'Provision relay exceeded its bounded deadline')
            ready, _, _ = select.select([self.incoming], [], [], min(1, remaining))
            if not ready:
                continue
            data = os.read(self.incoming.fileno(), min(MAX_MESSAGE, max(length - len(self.buffer), 1)))
            require(data, 'Provision relay closed before its acknowledgement')
            self.buffer.extend(data)
        result = bytes(self.buffer[:length])
        del self.buffer[:length]
        return result

    def receive(self):
        length = int.from_bytes(self.read(4), 'big')
        require(0 < length <= MAX_MESSAGE, 'Provision message exceeds its bound')
        value = json.loads(self.read(length))
        require(isinstance(value, dict), 'Expected a public provision message')
        return value

    def send(self, value):
        data = json.dumps(value, sort_keys=True).encode()
        require(0 < len(data) <= MAX_MESSAGE, 'Provision message exceeds its bound')
        self.write(len(data).to_bytes(4, 'big') + data)

    def write(self, data):
        pending = memoryview(data)
        deadline = time.monotonic() + self.timeout
        while pending:
            remaining = deadline - time.monotonic()
            require(remaining > 0, 'Provision relay send exceeded its bounded deadline')
            _, writable, _ = select.select([], [self.outgoing], [], min(1, remaining))
            if writable:
                pending = pending[os.write(self.outgoing.fileno(), pending[:4096]):]


def send_keys(channel, sources):
    require(set(sources) == {'host', 'age'}, 'Only app host and age custody may be relayed')
    for name in ('host', 'age'):
        source = sources[name]
        before = private(source)
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            require(identity(os.fstat(stream.fileno())) == before, 'Custody changed while opening')
            data = stream.read(MAX_KEY + 1)
            require(0 < len(data) <= MAX_KEY and identity(os.fstat(stream.fileno())) == before,
                    'Private installation input changed or exceeds its bound')
        channel.send(dict(file=name, length=len(data)))
        channel.write(data)


def receive_keys(channel, scratch):
    directory = scratch / 'incoming'
    directory.mkdir(mode=0o700)
    result = {}
    for name in ('host', 'age'):
        header = channel.receive()
        require(set(header) == {'file', 'length'} and header['file'] == name
                and type(header['length']) is int and 0 < header['length'] <= MAX_KEY,
                'Unexpected private relay file header')
        result[name] = directory / name
        new_file(result[name], channel.read(header['length']))
    return result
