"""Generate distinct PNGs for the manual evidence tests."""

import base64
import hashlib
import struct
import zlib


def proof(key):
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0))
    pixel = hashlib.sha256(str(key).encode()).digest()[:3]
    data += chunk(b"IDAT", zlib.compress((b"\0" + pixel * 16) * 16)) + chunk(b"IEND", b"")
    return dict(build="qa-4", role="tester", environment="Test5", evidence_png=base64.b64encode(data).decode())
