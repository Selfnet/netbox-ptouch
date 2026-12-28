"""Simulated Brother P-touch: checks the data like the raster command reference describes it and returns the pages"""
import socket
import threading
from unittest import mock

from PIL import Image

PINS = {16: 128, 70: 560}


def parse(data, invalidate):
    """Returns [(parameters, image over all pins)], image x is the feed direction, y=0 is the first pin sent"""
    assert data[:invalidate] == bytes(invalidate), 'invalidate'
    assert data[invalidate:invalidate + 2] == b'\x1b@', 'initialize'
    pos, pages, params, lines = invalidate + 2, [], {}, []
    while pos < len(data):
        if data[pos:pos + 2] == b'\x1bi':
            command = chr(data[pos + 2])
            size = {'a': 1, 'z': 10, 'M': 1, 'K': 1, 'A': 1, 'd': 2}[command]
            params[command] = data[pos + 3:pos + 3 + size]
            pos += 3 + size
        elif data[pos:pos + 1] == b'M':
            params['compression'] = data[pos + 1]
            pos += 2
        elif data[pos:pos + 1] == b'Z':
            lines.append(None)
            pos += 1
        elif data[pos:pos + 1] == b'G':
            size = int.from_bytes(data[pos + 1:pos + 3], 'little')
            lines.append(unpack(data[pos + 3:pos + 3 + size]))
            pos += 3 + size
        elif data[pos] in (0x0c, 0x1a):
            params['last'] = data[pos] == 0x1a
            assert params['last'] == (pos == len(data) - 1), 'only the last page is fed'
            assert int.from_bytes(params['z'][4:8], 'little') == len(lines), 'number of raster lines'
            pages.append((params, to_image(lines)))
            params, lines, pos = {}, [], pos + 1
        else:
            raise AssertionError('unknown command %r at %d' % (data[pos:pos + 4], pos))
    assert not lines, 'print command is missing'
    return pages


def unpack(data):
    line, pos = b'', 0
    while pos < len(data):
        count = data[pos]
        assert count != 128
        if count < 128:
            line += data[pos + 1:pos + 2 + count]
            pos += 2 + count
        else:
            line += data[pos + 1:pos + 2] * (257 - count)
            pos += 2
    return line


def to_image(lines):
    size = {len(line) for line in lines if line}
    assert len(size) == 1, size
    pins = PINS[size.pop()]
    image = Image.new('1', (len(lines), pins))
    for x, line in enumerate(lines):
        for pin in range(pins if line else 0):
            if line[pin // 8] & 0x80 >> pin % 8:
                image.putpixel((x, pin), 1)
    return image


class FakePrinter:
    """Accepts one print job on a local TCP port"""

    def __enter__(self):
        self.data = b''
        self.server = socket.create_server(('127.0.0.1', 0))
        self.server.settimeout(5)
        self.port = self.server.getsockname()[1]
        self.thread = threading.Thread(target=self._receive)
        self.thread.start()
        return self

    def _receive(self):
        try:
            connection, _ = self.server.accept()
        except OSError:
            return
        with connection:
            while part := connection.recv(65536):
                self.data += part

    def __exit__(self, *args):
        self.thread.join(6)
        self.server.close()


def status(tape_width=12, errors=(0, 0)):
    """Status like in the raster command reference, as the printer returns it by SNMP"""
    data = bytearray(32)
    data[:3], data[8:10], data[10] = b'\x80\x20B', errors, tape_width
    value = b'\x04\x20' + bytes(data)
    return b'\x30\x4d\x02\x01\x00\x04\x06public\xa2\x40' + value  # shortened, without IDs


class FakeStatus:
    """Answers status requests on a local UDP port, the first ones may get lost"""

    def __init__(self, *args, lost=0, **kwargs):
        self.answer, self.lost, self.requests = status(*args, **kwargs), lost, []

    def __enter__(self):
        self.server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.server.bind(('127.0.0.1', 0))
        self.port = self.server.getsockname()[1]
        self.patch = mock.patch('netbox_ptouch.printer_status.SNMP_PORT', self.port)
        self.patch.start()
        self.thread = threading.Thread(target=self._answer, daemon=True)
        self.thread.start()
        return self

    def _answer(self):
        while True:
            request, address = self.server.recvfrom(4096)
            if not request:
                return
            self.requests.append(request)
            if len(self.requests) > self.lost:
                self.server.sendto(self.answer, address)

    def __exit__(self, *args):
        self.patch.stop()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as stop:
            stop.sendto(b'', ('127.0.0.1', self.port))
        self.thread.join(2)
        self.server.close()
