"""Minimal RFC 6455 WebSocket transport (pure asyncio stdlib)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import struct
import time

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def compute_ws_accept(sec_websocket_key: str) -> str:
    digest = hashlib.sha1((sec_websocket_key + WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


class WSClient:
    """Async RFC 6455 text WebSocket connection."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer
        self.closed = False
        self.last_rx_ts = time.monotonic()
        self._lock = asyncio.Lock()

    @staticmethod
    def encode_frame(opcode: int, payload: bytes) -> bytes:
        header = bytearray()
        header.append(0x80 | (opcode & 0x0F))
        length = len(payload)
        if length < 126:
            header.append(length)
        elif length < 65536:
            header.append(126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(127)
            header.extend(struct.pack("!Q", length))
        return bytes(header) + payload

    def send_raw_nowait(self, frame: bytes, max_buffer: int = 4 * 1024 * 1024) -> bool:
        """Queue pre-encoded WS frame(s) without stalling the caller on slow consumers."""
        if self.closed or self.writer.is_closing():
            self.closed = True
            return False
        transport = self.writer.transport
        if transport is not None and transport.get_write_buffer_size() > max_buffer:
            self.closed = True
            try:
                self.writer.close()
            except (ConnectionError, OSError):
                pass
            return False
        try:
            self.writer.write(frame)
            return True
        except (ConnectionError, OSError):
            self.closed = True
            return False

    async def send_text(self, text: str) -> None:
        if self.closed:
            return
        frame = self.encode_frame(0x1, text.encode("utf-8"))
        async with self._lock:
            if self.closed:
                return
            try:
                self.writer.write(frame)
                await self.writer.drain()
            except (ConnectionError, OSError):
                self.closed = True

    async def send_ping(self, payload: bytes = b"slate") -> bool:
        if self.closed:
            return False
        frame = self.encode_frame(0x9, payload)
        async with self._lock:
            if self.closed:
                return False
            try:
                self.writer.write(frame)
                await self.writer.drain()
                return True
            except (ConnectionError, OSError):
                self.closed = True
                return False

    async def send_pong(self, payload: bytes) -> None:
        if self.closed:
            return
        frame = self.encode_frame(0xA, payload)
        async with self._lock:
            if self.closed:
                return
            try:
                self.writer.write(frame)
                await self.writer.drain()
            except (ConnectionError, OSError):
                self.closed = True

    async def recv_message(self) -> str | None:
        fragments: list[bytes] = []
        while True:
            try:
                head = await self.reader.readexactly(2)
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                self.closed = True
                return None
            b0, b1 = head[0], head[1]
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F
            try:
                if length == 126:
                    length = struct.unpack("!H", await self.reader.readexactly(2))[0]
                elif length == 127:
                    length = struct.unpack("!Q", await self.reader.readexactly(8))[0]
                if length > 4 * 1024 * 1024:
                    self.closed = True
                    return None
                mask_key = await self.reader.readexactly(4) if masked else b""
                payload = await self.reader.readexactly(length)
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                self.closed = True
                return None

            if masked:
                payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))

            if opcode == 0x8:
                self.closed = True
                return None
            self.last_rx_ts = time.monotonic()
            if opcode == 0x9:
                await self.send_pong(payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x0):
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8", errors="replace")

    async def close(self) -> None:
        self.closed = True
        try:
            self.writer.close()
            await self.writer.wait_closed()
        except (ConnectionError, OSError):
            pass
