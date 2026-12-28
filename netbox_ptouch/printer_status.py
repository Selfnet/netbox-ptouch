"""
Status of a Brother P-touch in the network: which tape is inserted and what is wrong.

The printers do not answer status requests on the print port. They return the status of the raster command reference
as a value of 32 bytes by SNMP.
"""
import socket
from dataclasses import dataclass

SNMP_PORT = 161
TIMEOUT = 1
ATTEMPTS = 2  # UDP packets may get lost
# SNMPv1 get request, community public, OID 1.3.6.1.4.1.2435.3.3.9.1.6.1.0
OID = bytes.fromhex('2b06010401930303030901060100')
# start of every status: value of 32 bytes, head mark, size, Brother
STATUS_START = b'\x04\x20\x80\x20B'
ERRORS = {
    8: {0x01: 'no tape inserted', 0x04: 'cutter jam', 0x08: 'weak batteries', 0x40: 'wrong power adapter'},
    9: {0x01: 'wrong tape', 0x10: 'cover open', 0x20: 'overheated'},
}


@dataclass(frozen=True)
class Status:
    tape_width: int  # mm, like in TAPES, 0 without tape
    errors: tuple = ()


def _tlv(tag, value):
    return bytes((tag, len(value))) + value


def build_request():
    number = _tlv(2, b'\x01')
    zero = _tlv(2, b'\x00')
    variables = _tlv(0x30, _tlv(0x30, _tlv(6, OID) + _tlv(5, b'')))
    return _tlv(0x30, zero + _tlv(4, b'public') + _tlv(0xa0, number + zero + zero + variables))


def parse_status(answer):
    """None if the answer contains no status"""
    start = answer.find(STATUS_START) + 2
    data = answer[start:start + 32]
    if start < 2 or len(data) < 32:
        return None
    errors = tuple(text for byte, texts in ERRORS.items() for bit, text in texts.items() if data[byte] & bit)
    # tape of 3.5 mm is reported as 4
    return Status(3 if data[10] == 4 else data[10], errors)


def read_status(host):
    """None if the printer does not answer"""
    try:
        family, kind, _, _, address = socket.getaddrinfo(host, SNMP_PORT, type=socket.SOCK_DGRAM)[0]
        with socket.socket(family, kind) as connection:
            connection.settimeout(TIMEOUT)
            connection.connect(address)
            for _ in range(ATTEMPTS):
                connection.send(build_request())
                try:
                    return parse_status(connection.recv(4096))
                except TimeoutError:
                    continue
    except OSError:
        pass
    return None
