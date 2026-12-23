"""Scan PNG text metadata as text, never random compressed pixel bytes."""

import struct
import zlib

from app.aiqe.services.evidence_redactor import scan_bytes
from app.services.execution_evidence_store import EvidenceStoreError

SIGNATURE = b"\x89PNG\r\n\x1a\n"
LIMIT = 100 * 1024 * 1024


def _inflate(data, limit):
    try:
        decoder = zlib.decompressobj()
        decoded = decoder.decompress(data, limit + 1)
    except zlib.error as exc:
        raise EvidenceStoreError("invalid PNG compression") from exc
    if len(decoded) > limit or not decoder.eof or decoder.unused_data:
        raise EvidenceStoreError("PNG compressed payload exceeds limit or is invalid")
    return decoded


def scan_png(content: bytes, known_secrets=()) -> list[str]:
    known_secrets = tuple(str(value) for value in known_secrets if value)
    if not content.startswith(SIGNATURE):
        raise EvidenceStoreError("invalid PNG signature")
    hits = ["known_secret"] if any(str(value).encode() in content for value in known_secrets if value) else []
    position, width, height, depth, color, interlace = 8, 0, 0, 0, -1, 0
    image_data = []
    ended = False
    while position < len(content):
        if position + 12 > len(content):
            raise EvidenceStoreError("truncated PNG")
        length = struct.unpack(">I", content[position : position + 4])[0]
        kind = content[position + 4 : position + 8]
        end = position + 12 + length
        if end > len(content):
            raise EvidenceStoreError("truncated PNG chunk")
        data = content[position + 8 : end - 4]
        checksum = struct.unpack(">I", content[end - 4 : end])[0]
        if zlib.crc32(kind + data) & 0xFFFFFFFF != checksum:
            raise EvidenceStoreError("PNG checksum mismatch")
        if position == 8 and kind != b"IHDR":
            raise EvidenceStoreError("PNG header missing")
        if kind == b"IHDR":
            if length != 13 or width:
                raise EvidenceStoreError("invalid PNG header")
            width, height, depth, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", data)
            if (
                not width
                or not height
                or width * height * 8 > LIMIT
                or compression
                or filtering
                or interlace not in {0, 1}
            ):
                raise EvidenceStoreError("unsupported PNG dimensions or format")
        elif kind == b"IDAT":
            image_data.append(data)
        elif kind in {b"tEXt", b"zTXt", b"iTXt"}:
            _, separator, text = data.partition(b"\0")
            if not separator:
                raise EvidenceStoreError("invalid PNG metadata")
            if kind == b"zTXt":
                if not text or text[0] != 0:
                    raise EvidenceStoreError("invalid PNG metadata compression")
                text = _inflate(text[1:], 1024 * 1024)
            elif kind == b"iTXt":
                if len(text) < 2 or text[0] not in {0, 1} or text[1] != 0:
                    raise EvidenceStoreError("invalid PNG international metadata")
                compressed, text = text[0], text[2:]
                _, sep1, text = text.partition(b"\0")
                _, sep2, text = text.partition(b"\0")
                if not sep1 or not sep2:
                    raise EvidenceStoreError("invalid PNG international metadata")
                if compressed:
                    text = _inflate(text, 1024 * 1024)
            hits.extend(scan_bytes(text, known_secrets=known_secrets))
        elif kind == b"IEND":
            if length or end != len(content):
                raise EvidenceStoreError("invalid PNG end")
            ended = True
            break
        position = end
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color)
    if not ended or not image_data or channels is None or depth not in {1, 2, 4, 8, 16}:
        raise EvidenceStoreError("incomplete PNG")
    pixels = _inflate(b"".join(image_data), LIMIT)
    if not interlace and len(pixels) != (((width * channels * depth + 7) // 8) + 1) * height:
        raise EvidenceStoreError("invalid PNG pixels")
    return sorted(set(hits))
