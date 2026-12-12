"""Wire protocol.

A datagram is one JSON object. On the transport it is carried as a
4-byte big-endian length prefix followed by the JSON bytes, so a
transport chunk may contain several frames or only part of one
(a result field can literally arrive split across chunks).

The game identity is (g=game_id, s=seq). Table numbers are *not*
identity: a channel switch keeps the table number but starts a new
game_id, and a reconnect keeps the same game_id on the same table.
"""

import json
import struct

MAGIC_LEN = 4


def move_dg(game_id, seq, color, point):
    return {"g": game_id, "s": seq, "t": "M", "c": color, "p": point}


def result_dg(game_id, seq, winner, reason):
    return {"g": game_id, "s": seq, "t": "R", "winner": winner, "reason": reason}


def encode_frame(payload):
    if isinstance(payload, dict):
        payload = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    elif isinstance(payload, str):
        payload = payload.encode("utf-8")
    return struct.pack(">I", len(payload)) + payload


def parse_dg(raw):
    return json.loads(raw.decode("utf-8"))


class Framer:
    """Reassembles length-prefixed frames from arbitrary byte chunks."""

    def __init__(self):
        self._buf = bytearray()

    def feed(self, chunk):
        self._buf.extend(chunk)
        out = []
        while True:
            if len(self._buf) < MAGIC_LEN:
                break
            (length,) = struct.unpack(">I", self._buf[:MAGIC_LEN])
            if len(self._buf) < MAGIC_LEN + length:
                break  # half frame: wait for the rest, never block others
            raw = bytes(self._buf[MAGIC_LEN : MAGIC_LEN + length])
            del self._buf[: MAGIC_LEN + length]
            out.append(raw)
        return out

    def partial(self):
        return len(self._buf)
