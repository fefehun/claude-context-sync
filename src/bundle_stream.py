"""
bundle_stream.py - Read a session bundle without loading it into memory (0.8.3).

A bundle is one JSON object; for big sessions `session.messages` holds hundreds
of thousands of messages (GBs of text). `parse_bundle()` walks the JSON text
incrementally: every value except the messages array is decoded normally (they
are small), and each message is handed to a callback as soon as it has been
decoded, so only one message is in memory at a time.

Works with any formatting / key order json.dump can produce (indented or not);
it only relies on `json.JSONDecoder.raw_decode` for the individual values.
"""

import json
from typing import Callable, Dict, TextIO

CHUNK = 1 << 20  # 1 MB


class BundleFormatError(ValueError):
    pass


class _Reader:
    """A growing text buffer over a stream, with JSON value decoding."""

    _WS = " \t\n\r"

    def __init__(self, stream: TextIO):
        self.stream = stream
        self.buf = ""
        self.pos = 0
        self.eof = False
        self.decoder = json.JSONDecoder()

    def _fill(self) -> bool:
        if self.eof:
            return False
        chunk = self.stream.read(CHUNK)
        if not chunk:
            self.eof = True
            return False
        if self.pos > CHUNK:            # drop consumed text
            self.buf = self.buf[self.pos:]
            self.pos = 0
        self.buf += chunk
        return True

    def skip_ws(self) -> None:
        while True:
            while self.pos < len(self.buf) and self.buf[self.pos] in self._WS:
                self.pos += 1
            if self.pos < len(self.buf) or not self._fill():
                return

    def peek(self) -> str:
        self.skip_ws()
        if self.pos >= len(self.buf):
            raise BundleFormatError("Unexpected end of bundle")
        return self.buf[self.pos]

    def take(self, expected: str) -> None:
        c = self.peek()
        if c != expected:
            raise BundleFormatError(f"Expected '{expected}' at offset {self.pos}, found '{c}'")
        self.pos += 1

    def value(self):
        """Decode the next JSON value (reading more text until it is complete)."""
        self.skip_ws()
        while True:
            try:
                value, end = self.decoder.raw_decode(self.buf, self.pos)
            except json.JSONDecodeError:
                if self._fill():
                    continue
                raise
            # A number at the very end of the buffer may continue in the next chunk
            if end == len(self.buf) and not self.eof and isinstance(value, (int, float)) \
                    and not isinstance(value, bool):
                if self._fill():
                    continue
            self.pos = end
            return value


def _object_items(r: _Reader):
    """Iterate the keys of the JSON object at the cursor; the caller consumes each value."""
    r.take("{")
    if r.peek() == "}":
        r.pos += 1
        return
    while True:
        key = r.value()
        if not isinstance(key, str):
            raise BundleFormatError("Object key is not a string")
        r.take(":")
        yield key
        c = r.peek()
        r.pos += 1
        if c == "}":
            return
        if c != ",":
            raise BundleFormatError(f"Expected ',' or '}}', found '{c}'")


def _stream_array(r: _Reader, on_item: Callable[[object], None]) -> int:
    r.take("[")
    if r.peek() == "]":
        r.pos += 1
        return 0
    count = 0
    while True:
        on_item(r.value())
        count += 1
        c = r.peek()
        r.pos += 1
        if c == "]":
            return count
        if c != ",":
            raise BundleFormatError(f"Expected ',' or ']', found '{c}'")


def parse_bundle(stream: TextIO, on_message: Callable[[Dict], None],
                 on_session_key: Callable[[str, object], None] = None) -> Dict:
    """
    Parse a bundle from a text stream. Each element of session.messages is
    passed to on_message (in order) and NOT kept; all other values are returned:
    {"version": ..., "checksum": ..., "session": {...without "messages"...,
     "_message_count": N, "_has_messages": bool}}.
    on_session_key(key, value) is called for every other session key as soon
    as it has been read (e.g. to learn the sessionId before the messages).
    """
    r = _Reader(stream)
    top: Dict = {}
    for key in _object_items(r):
        if key == "session" and r.peek() == "{":
            session: Dict = {"_message_count": 0, "_has_messages": False}
            for skey in _object_items(r):
                if skey == "messages" and r.peek() == "[":
                    session["_message_count"] = _stream_array(r, on_message)
                    session["_has_messages"] = True
                else:
                    session[skey] = r.value()
                    if on_session_key:
                        on_session_key(skey, session[skey])
            top["session"] = session
        else:
            top[key] = r.value()
    return top
