"""Unit and end-to-end tests for Slate server, SLTE v1 protocol, and C++ simulator."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

import slate_server as ss  # noqa: E402


def pack_hello(
    w: int, h: int, max_p: int, name: str, shadow: bool = True, color: bool = False
) -> bytes:
    nb = name.encode("utf-8")
    flags = (1 if shadow else 0) | (2 if color else 0)
    return struct.pack("<4sBBHHHH", b"SLTE", 1, flags, w, h, max_p, len(nb)) + nb


def pack_pen(mtype: int, x: float, y: float, p: float, flags: int = 0, t_ms: int = 1) -> bytes:
    ux = int(round(max(0.0, min(1.0, x)) * 65535))
    uy = int(round(max(0.0, min(1.0, y)) * 65535))
    up = int(round(max(0.0, min(1.0, p)) * 65535))
    return struct.pack("<BHHHBQ", mtype, ux, uy, up, flags, t_ms)


async def ws_connect(host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection(host, port)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    req = (
        f"GET /ws HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        f"Upgrade: websocket\r\n"
        f"Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        f"Sec-WebSocket-Version: 13\r\n\r\n"
    ).encode("ascii")
    writer.write(req)
    await writer.drain()
    status = await reader.readline()
    assert b"101" in status, f"Unexpected WS status: {status!r}"
    while True:
        line = await reader.readline()
        if line in (b"\r\n", b"\n", b""):
            break
    return reader, writer


async def ws_recv_json(reader: asyncio.StreamReader, timeout: float = 2.0) -> dict:
    head = await asyncio.wait_for(reader.readexactly(2), timeout=timeout)
    length = head[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    payload = await asyncio.wait_for(reader.readexactly(length), timeout=timeout)
    return json.loads(payload.decode("utf-8"))


async def ws_send_json(writer: asyncio.StreamWriter, obj: dict) -> None:
    payload = json.dumps(obj).encode("utf-8")
    mask = os.urandom(4)
    header = bytearray([0x81])
    n = len(payload)
    if n < 126:
        header.append(0x80 | n)
    else:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", n))
    masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    writer.write(bytes(header) + mask + masked)
    await writer.drain()


class BoardStateTests(unittest.TestCase):
    def test_stroke_erase_undo_redo_and_pages(self) -> None:
        b = ss.BoardState()
        # Draw a horizontal stroke from (0.2, 0.5) to (0.8, 0.5)
        b.handle_pen(ss.MSG_PEN_DOWN, 0.2, 0.5, 0.7, 0, 10)
        b.handle_pen(ss.MSG_PEN_MOVE, 0.8, 0.5, 0.7, 0, 20)
        b.handle_pen(ss.MSG_PEN_UP, 0.8, 0.5, 0.0, 0, 30)
        self.assertEqual(len(b.page.strokes), 1)

        # Hover with stylus side button -> red laser event
        evs = b.handle_pen(ss.MSG_PEN_NEAR, 0.5, 0.5, 0.0, ss.FLAG_BUTTON, 40)
        self.assertEqual(len(evs), 1)
        self.assertTrue(evs[0]["laser"])
        self.assertFalse(evs[0]["eraser"])

        # Rubber end swipes across the stroke -> erases it
        evs = b.handle_pen(ss.MSG_PEN_DOWN, 0.5, 0.5, 0.5, ss.FLAG_ERASER, 50)
        self.assertTrue(any(e["type"] == "erase_strokes" for e in evs))
        b.handle_pen(ss.MSG_PEN_UP, 0.5, 0.5, 0.0, ss.FLAG_ERASER, 60)
        self.assertEqual(len(b.page.strokes), 0)

        # Undo restores the erased stroke; redo removes it again
        b.undo()
        self.assertEqual(len(b.page.strokes), 1)
        b.redo()
        self.assertEqual(len(b.page.strokes), 0)

        # Multi-page navigation
        b.page_new()
        self.assertEqual(len(b.pages), 2)
        self.assertEqual(b.current_index, 1)
        b.page_prev()
        self.assertEqual(b.current_index, 0)


class LiveServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.server = ss.SlateServer(
            tcp_host="127.0.0.1", tcp_port=0, http_host="127.0.0.1", http_port=0,
            persist=False, verbose=False,
        )
        await self.server.start()

    async def asyncTearDown(self) -> None:
        await self.server.stop()

    async def test_tcp_to_websocket_and_reconnect_replay(self) -> None:
        ws_r, ws_w = await ws_connect("127.0.0.1", self.server.http_port)
        try:
            snap = await ws_recv_json(ws_r)
            self.assertEqual(snap["type"], "snapshot")
            self.assertFalse(snap["device"]["connected"])

            # Connect fake Kindle over TCP and send HELLO + 1 stroke + laser hover
            dev_r, dev_w = await asyncio.open_connection("127.0.0.1", self.server.tcp_port)
            try:
                dev_w.write(pack_hello(1860, 2480, 4095, "Kindle Scribe Test"))
                dev_w.write(pack_pen(ss.MSG_PEN_DOWN, 0.1, 0.2, 0.8, 0, 100))
                dev_w.write(pack_pen(ss.MSG_PEN_MOVE, 0.3, 0.4, 0.9, 0, 110))
                dev_w.write(pack_pen(ss.MSG_PEN_UP, 0.3, 0.4, 0.0, 0, 120))
                dev_w.write(pack_pen(ss.MSG_PEN_NEAR, 0.5, 0.5, 0.0, ss.FLAG_BUTTON, 130))
                dev_w.write(struct.pack("<BHH", ss.MSG_SET_CANVAS, 2480, 1860))
                dev_w.write(struct.pack("<BBbB", ss.MSG_DEVICE_STATUS, 84, -52, ss.FLAG_CHARGING))
                await dev_w.drain()

                seen = []
                for _ in range(7):
                    seen.append(await ws_recv_json(ws_r))
                types = [m["type"] for m in seen]
                self.assertEqual(types, ["device", "stroke_start", "stroke_pt", "stroke_end", "hover", "device", "device"])
                self.assertEqual(seen[0]["device"]["name"], "Kindle Scribe Test")
                self.assertTrue(seen[4]["laser"])
                self.assertEqual((seen[5]["device"]["width"], seen[5]["device"]["height"]), (2480, 1860))
                self.assertEqual(seen[6]["device"]["battery"], 84)
                self.assertTrue(seen[6]["device"]["charging"])

                # Second browser tab connects later and receives full replay snapshot
                ws2_r, ws2_w = await ws_connect("127.0.0.1", self.server.http_port)
                try:
                    snap2 = await ws_recv_json(ws2_r)
                    self.assertEqual(snap2["type"], "snapshot")
                    self.assertTrue(snap2["device"]["connected"])
                    self.assertEqual(len(snap2["page"]["strokes"]), 1)

                    # Browser sends undo + tool + template commands -> synced to both viewers & echoed back to Kindle!
                    await ws_send_json(ws2_w, {"type": "undo"})
                    undo_ev = await ws_recv_json(ws_r)
                    self.assertEqual(undo_ev["type"], "page_state")
                    self.assertEqual(len(undo_ev["page"]["strokes"]), 0)

                    await ws_send_json(ws2_w, {"type": "set_tool", "tool": "marker", "color": 2, "width": 4.4})
                    tool_ev = await ws_recv_json(ws_r)
                    self.assertEqual(tool_ev["tool"]["tool"], "marker")

                    # Verify shadow Kindle TCP socket received the reverse SET_TOOL (4B) frame
                    echo = await asyncio.wait_for(dev_r.readexactly(4), timeout=2.0)
                    self.assertEqual(echo[0], ss.MSG_SET_TOOL)
                    self.assertEqual(echo[1], 3)  # marker tool_id=3
                    self.assertEqual(echo[2], 2)  # color 2
                finally:
                    ws2_w.close()
                    await ws2_w.wait_closed()
            finally:
                dev_w.close()
                await dev_w.wait_closed()
        finally:
            ws_w.close()
            await ws_w.wait_closed()

    async def test_native_landscape_resets_browser_rotation(self) -> None:
        ws_r, ws_w = await ws_connect("127.0.0.1", self.server.http_port)
        try:
            await ws_recv_json(ws_r)  # initial snapshot
            # Simulate a stale manual browser rotation from a previous session
            await ws_send_json(ws_w, {"type": "set_view", "view": {"rotation": 1}})
            rot_ev = await ws_recv_json(ws_r)
            self.assertEqual(rot_ev["view"]["rotation"], 1)

            dev_r, dev_w = await asyncio.open_connection("127.0.0.1", self.server.tcp_port)
            try:
                # Native standalone connect clears stale browser rotation
                dev_w.write(pack_hello(1860, 2376, 4095, "Kindle Scribe", shadow=False))
                await dev_w.drain()
                ev1 = await ws_recv_json(ws_r)
                ev2 = await ws_recv_json(ws_r)
                self.assertEqual(ev1["type"], "device")
                self.assertEqual(ev2["type"], "view")
                self.assertEqual(ev2["view"]["rotation"], 0)

                # User manually rotates in browser, then Kindle switches to landscape -> resets to 0
                await ws_send_json(ws_w, {"type": "set_view", "view": {"rotation": 1}})
                self.assertEqual((await ws_recv_json(ws_r))["view"]["rotation"], 1)

                dev_w.write(struct.pack("<BHH", ss.MSG_SET_CANVAS, 2480, 1756))
                await dev_w.drain()
                ev3 = await ws_recv_json(ws_r)
                ev4 = await ws_recv_json(ws_r)
                self.assertEqual(ev3["type"], "device")
                self.assertEqual((ev3["device"]["width"], ev3["device"]["height"]), (2480, 1756))
                self.assertEqual(ev4["type"], "view")
                self.assertEqual(ev4["view"]["rotation"], 0)
            finally:
                dev_w.close()
                await dev_w.wait_closed()
        finally:
            ws_w.close()
            await ws_w.wait_closed()

    async def test_per_page_aspect_legacy_sync_and_mixed_pdf(self) -> None:
        import re
        from slate.pdf_export import export_board_to_pdf

        # Simulate loading a legacy session (no "aspect" field): page 0 has strokes, page 1 is blank
        b = self.server.board
        b.load_from_storage(
            {
                "id": "legacy-lec",
                "title": "Legacy Portrait Lecture",
                "currentIndex": 0,
                "pages": [
                    {
                        "id": 1,
                        "strokes": [
                            {
                                "id": 1,
                                "tool": "pen",
                                "color": 0,
                                "width": 2.8,
                                "points": [[0.2, 0.2, 0.7], [0.6, 0.4, 0.7]],
                            }
                        ],
                    },
                    {"id": 2, "strokes": []},
                ],
            }
        )
        self.assertEqual(b.pages[0].aspect, 0.78)
        self.assertIsNone(b.pages[1].aspect)

        async def read_sync_page_footer(reader: asyncio.StreamReader) -> tuple[int, int, int]:
            head = await asyncio.wait_for(reader.readexactly(5), timeout=2.0)
            mtype, plen = struct.unpack("<BI", head)
            self.assertEqual(mtype, ss.MSG_SYNC_PAGE)
            payload = await asyncio.wait_for(reader.readexactly(plen), timeout=2.0)
            self.assertGreaterEqual(len(payload), 22)
            magic, flags, aspect_x1000, ack_pen_ms = struct.unpack("<BBHQ", payload[-12:])
            self.assertEqual((magic, flags), (0xA5, 0x03))
            pidx = struct.unpack("<H", payload[:2])[0]
            return pidx, aspect_x1000, ack_pen_ms

        # Connect Kindle in LANDSCAPE (2648x1882 -> aspect 1.407)
        dev_r, dev_w = await asyncio.open_connection("127.0.0.1", self.server.tcp_port)
        try:
            dev_w.write(pack_hello(2648, 1882, 4095, "Kindle Scribe Colorsoft", shadow=False))
            await dev_w.drain()

            # Page 0 is legacy portrait -> SYNC_PAGE sends aspect_x1000 == 780 (NOT stretched!)
            pidx, a1000, ack0 = await read_sync_page_footer(dev_r)
            self.assertEqual((pidx, a1000, ack0), (0, 780, 0))

            # Switch to blank page 1 -> SYNC_PAGE sends aspect_x1000 == 0 (auto/landscape)
            dev_w.write(struct.pack("<B", ss.MSG_CTRL_PAGE_NEXT))
            await dev_w.drain()
            pidx1, a1000_1, _ = await read_sync_page_footer(dev_r)
            self.assertEqual((pidx1, a1000_1), (1, 0))

            # Write a stroke on page 1 while in landscape -> locks page 1 aspect to ~1.407
            dev_w.write(pack_pen(ss.MSG_PEN_DOWN, 0.1, 0.5, 0.7, 0, 100))
            dev_w.write(pack_pen(ss.MSG_PEN_MOVE, 0.9, 0.5, 0.7, 0, 110))
            dev_w.write(pack_pen(ss.MSG_PEN_UP, 0.9, 0.5, 0.0, 0, 120))
            await dev_w.drain()
            # Give server loop a tick to process pen frames
            for _ in range(20):
                if b.pages[1].strokes:
                    break
                await asyncio.sleep(0.02)
            self.assertIsNotNone(b.pages[1].aspect)
            self.assertAlmostEqual(b.pages[1].aspect or 0.0, 2648 / 1882, places=3)

            # Verify subsequent SYNC_PAGE echoes causal ack_pen_ms == 120
            dev_w.write(struct.pack("<B", ss.MSG_CTRL_PAGE_PREV))
            await dev_w.drain()
            pidx_back, a_back, ack_after = await read_sync_page_footer(dev_r)
            self.assertEqual((pidx_back, a_back, ack_after), (0, 780, 120))
            dev_w.write(struct.pack("<B", ss.MSG_CTRL_PAGE_NEXT))
            await dev_w.drain()
            await read_sync_page_footer(dev_r)

            # Export PDF of mixed portrait (page 0) + landscape (page 1) deck
            pdf = export_board_to_pdf(b)
            boxes = re.findall(rb"/MediaBox \[0 0 ([0-9.]+) ([0-9.]+)\]", pdf)
            self.assertEqual(len(boxes), 2)
            w0, h0 = float(boxes[0][0]), float(boxes[0][1])
            w1, h1 = float(boxes[1][0]), float(boxes[1][1])
            self.assertLess(w0, h0)     # Page 0 is portrait
            self.assertGreater(w1, h1)  # Page 1 is landscape

            # Erasing the last stroke unlocks page aspect; Undo restores landscape aspect!
            b.handle_pen(ss.MSG_PEN_DOWN, 0.5, 0.5, 0.7, ss.FLAG_ERASER, 200)
            b.handle_pen(ss.MSG_PEN_UP, 0.5, 0.5, 0.0, ss.FLAG_ERASER, 210)
            self.assertEqual(len(b.pages[1].strokes), 0)
            self.assertIsNone(b.pages[1].aspect)
            b.undo()
            self.assertEqual(len(b.pages[1].strokes), 1)
            self.assertAlmostEqual(b.pages[1].aspect or 0.0, 2648 / 1882, places=3)

            # Clear page 1 resets aspect to None; Undo restores landscape aspect!
            b.clear_page()
            self.assertIsNone(b.pages[1].aspect)
            b.undo()
            self.assertAlmostEqual(b.pages[1].aspect or 0.0, 2648 / 1882, places=3)

            # Manual toggle via set_page_aspect switches page 0 from portrait to landscape
            b.set_page_aspect(0, orientation="landscape")
            self.assertGreater(b.pages[0].aspect or 0.0, 1.0)
        finally:
            dev_w.close()
            await dev_w.wait_closed()

    async def test_native_sync_page_hydration_and_pdf_endpoint(self) -> None:
        # Pre-populate a 2-page lecture (as if resuming last week's session)
        b = self.server.board
        b.title = "Analysis Week 4"
        b.update_view({"template": "ruled", "theme": "chalkboard"})
        b.set_tool("pen", 1, 2.8)
        b.handle_pen(ss.MSG_PEN_DOWN, 0.1, 0.2, 0.7, 0, 10)
        b.handle_pen(ss.MSG_PEN_MOVE, 0.5, 0.2, 0.8, 0, 20)
        b.handle_pen(ss.MSG_PEN_UP, 0.5, 0.2, 0.0, 0, 30)
        b.page_new()
        b.set_tool("highlighter", 2, 2.8)
        b.handle_pen(ss.MSG_PEN_DOWN, 0.2, 0.5, 0.6, 0, 40)
        b.handle_pen(ss.MSG_PEN_MOVE, 0.8, 0.5, 0.6, 0, 50)
        b.handle_pen(ss.MSG_PEN_UP, 0.8, 0.5, 0.0, 0, 60)

        async def read_sync_page(reader: asyncio.StreamReader) -> tuple[int, int, int, int, int, int, int]:
            head = await asyncio.wait_for(reader.readexactly(5), timeout=2.0)
            mtype, plen = struct.unpack("<BI", head)
            self.assertEqual(mtype, ss.MSG_SYNC_PAGE)
            payload = await asyncio.wait_for(reader.readexactly(plen), timeout=2.0)
            return struct.unpack("<HHBBBBH", payload[:10])

        # Connect native (shadow=False) Kindle -> must immediately receive SYNC_PAGE for page 2/2
        dev_r, dev_w = await asyncio.open_connection("127.0.0.1", self.server.tcp_port)
        try:
            dev_w.write(pack_hello(1986, 2544, 4095, "Kindle Scribe Native", shadow=False))
            await dev_w.drain()

            pidx, pcnt, tpl, tool, color, w10, scnt = await read_sync_page(dev_r)
            self.assertEqual((pidx, pcnt, tpl, tool, color, scnt), (1, 2, 1, 1, 2, 1))
            self.assertEqual(w10, 28)

            # Kindle taps PagePrev -> server replies with SYNC_PAGE for page 1/2 (1 stroke)
            dev_w.write(struct.pack("<B", ss.MSG_CTRL_PAGE_PREV))
            await dev_w.drain()
            pidx2, pcnt2, _, _, _, _, scnt2 = await read_sync_page(dev_r)
            self.assertEqual((pidx2, pcnt2, scnt2), (0, 2, 1))
        finally:
            dev_w.close()
            await dev_w.wait_closed()

        # Verify GET /api/export/pdf and ?theme=paper return valid downloadable PDFs
        for url, expected_name in [
            ("/api/export/pdf", "Analysis-Week-4.pdf"),
            ("/api/export/pdf?theme=paper", "Analysis-Week-4-paper.pdf"),
        ]:
            hr, hw = await asyncio.open_connection("127.0.0.1", self.server.http_port)
            try:
                hw.write(f"GET {url} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode("ascii"))
                await hw.drain()
                raw = await asyncio.wait_for(hr.read(), timeout=3.0)
                hdr, _, body = raw.partition(b"\r\n\r\n")
                self.assertIn(b"200 OK", hdr)
                self.assertIn(b"application/pdf", hdr)
                self.assertIn(expected_name.encode("ascii"), hdr)
                self.assertTrue(body.startswith(b"%PDF-1.4"))
                self.assertTrue(body.rstrip().endswith(b"%%EOF"))
            finally:
                hw.close()
                await hw.wait_closed()

    async def test_kindle_backdrop_snap_and_lasso_move(self) -> None:
        import shutil
        import tempfile
        import zlib
        from slate.pdf_import import render_pdf_to_pngs

        with tempfile.TemporaryDirectory() as tmp:
            srv = ss.SlateServer(
                tcp_host="127.0.0.1",
                tcp_port=0,
                http_host="127.0.0.1",
                http_port=0,
                data_dir=Path(tmp),
                persist=True,
                verbose=False,
            )
            await srv.start()
            try:
                # Create a real 1x1 PNG slide asset if mutool isn't used, or a simple RGB PNG via zlib
                def make_tiny_png(w: int = 8, h: int = 6) -> bytes:
                    raw = b"".join(b"\x00" + bytes([20, 120, 220]) * w for _ in range(h))

                    def chunk(ctype: bytes, data: bytes) -> bytes:
                        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
                        return struct.pack("!I4s", len(data), ctype) + data + struct.pack("!I", crc)

                    ihdr = struct.pack("!IIBBBBB", w, h, 8, 2, 0, 0, 0)
                    return (
                        b"\x89PNG\r\n\x1a\n"
                        + chunk(b"IHDR", ihdr)
                        + chunk(b"IDAT", zlib.compress(raw))
                        + chunk(b"IEND", b"")
                    )

                assert srv.store is not None
                asset = srv.store.save_asset(make_tiny_png(), "png")
                srv.board.set_page_backdrop(f"/api/assets/{asset}")

                dev_r, dev_w = await asyncio.open_connection("127.0.0.1", srv.tcp_port)
                try:
                    # Connect color native Kindle -> must receive SYNC_PAGE then SYNC_BACKDROP (RGB)
                    dev_w.write(pack_hello(1986, 2544, 4095, "Scribe Colorsoft", shadow=False, color=True))
                    await dev_w.drain()

                    h1 = await asyncio.wait_for(dev_r.readexactly(5), timeout=2.0)
                    t1, l1 = struct.unpack("<BI", h1)
                    self.assertEqual(t1, ss.MSG_SYNC_PAGE)
                    await asyncio.wait_for(dev_r.readexactly(l1), timeout=2.0)

                    h2 = await asyncio.wait_for(dev_r.readexactly(5), timeout=2.0)
                    t2, l2 = struct.unpack("<BI", h2)
                    self.assertEqual(t2, ss.MSG_SYNC_BACKDROP)
                    self.assertGreater(l2, 5)
                    bpayload = await asyncio.wait_for(dev_r.readexactly(l2), timeout=2.0)
                    bw, bh, ch = struct.unpack("<HHB", bpayload[:5])
                    self.assertEqual((bw, bh, ch), (8, 6, 3))
                    raw_px = zlib.decompress(bpayload[5:])
                    self.assertEqual(len(raw_px), 8 * 6 * 3)

                    # Draw 1 stroke, then send SNAP_STROKE (0x24) -> replaces last stroke!
                    dev_w.write(pack_pen(ss.MSG_PEN_DOWN, 0.1, 0.2, 0.7, 0, 10))
                    dev_w.write(pack_pen(ss.MSG_PEN_MOVE, 0.5, 0.22, 0.7, 0, 20))
                    dev_w.write(pack_pen(ss.MSG_PEN_UP, 0.5, 0.22, 0.0, 0, 30))
                    snap_pts = [(0.1, 0.2, 0.7), (0.5, 0.2, 0.7)]
                    snap_frame = bytearray(struct.pack("<BH", ss.MSG_SNAP_STROKE, len(snap_pts)))
                    for nx, ny, np in snap_pts:
                        snap_frame.extend(struct.pack("<HHH", int(nx * 65535), int(ny * 65535), int(np * 65535)))
                    dev_w.write(bytes(snap_frame))

                    # Send MOVE_STROKES (0x25): shift stroke #0 by (+0.2, +0.1)
                    move_frame = struct.pack(
                        "<BhhHH",
                        ss.MSG_MOVE_STROKES,
                        int(round(0.2 * 32767)),
                        int(round(0.1 * 32767)),
                        1,
                        0,
                    )
                    dev_w.write(move_frame)
                    # Follow with a page_new so we can synchronize & verify 0-length backdrop clear!
                    dev_w.write(struct.pack("<B", ss.MSG_CTRL_PAGE_NEW))
                    await dev_w.drain()

                    # Read SYNC_PAGE + empty SYNC_BACKDROP for the new blank page
                    h3 = await asyncio.wait_for(dev_r.readexactly(5), timeout=2.0)
                    t3, l3 = struct.unpack("<BI", h3)
                    self.assertEqual(t3, ss.MSG_SYNC_PAGE)
                    await asyncio.wait_for(dev_r.readexactly(l3), timeout=2.0)

                    h4 = await asyncio.wait_for(dev_r.readexactly(5), timeout=2.0)
                    t4, l4 = struct.unpack("<BI", h4)
                    self.assertEqual(t4, ss.MSG_SYNC_BACKDROP)
                    self.assertEqual(l4, 0)  # Cleared backdrop on blank page!

                    # Verify page 0 stroke was snapped AND moved by (+0.2, +0.1)!
                    st = srv.board.pages[0].strokes[0]
                    self.assertTrue(st.get("snapped"))
                    self.assertAlmostEqual(st["points"][0][0], 0.3, places=2)
                    self.assertAlmostEqual(st["points"][0][1], 0.3, places=2)
                    self.assertAlmostEqual(st["points"][1][0], 0.7, places=2)
                    self.assertAlmostEqual(st["points"][1][1], 0.3, places=2)

                    # Paste a LaTeX RGBA snippet layer onto the new blank page via WS -> Kindle receives SYNC_BACKDROP!
                    def make_rgba_tex_png(w: int = 8, h: int = 4) -> bytes:
                        raw = b"".join(b"\x00" + bytes([255, 255, 255, 255]) * w for _ in range(h))

                        def chunk(ctype: bytes, data: bytes) -> bytes:
                            crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
                            return struct.pack("!I4s", len(data), ctype) + data + struct.pack("!I", crc)

                        ihdr = struct.pack("!IIBBBBB", w, h, 8, 6, 0, 0, 0)
                        return (
                            b"\x89PNG\r\n\x1a\n"
                            + chunk(b"IHDR", ihdr)
                            + chunk(b"IDAT", zlib.compress(raw))
                            + chunk(b"IEND", b"")
                        )

                    tex_asset = srv.store.save_asset(make_rgba_tex_png(), "png")
                    ws_r, ws_w = await ws_connect("127.0.0.1", srv.http_port)
                    try:
                        await ws_recv_json(ws_r)  # snapshot
                        await ws_send_json(ws_w, {
                            "type": "add_layer",
                            "layer": {
                                "kind": "latex",
                                "tex": r"\pi",
                                "src": f"/api/assets/{tex_asset}",
                                "color": 0,
                                "x": 0.2, "y": 0.2, "w": 0.3, "h": 0.1,
                            },
                        })
                        await ws_recv_json(ws_r)  # page_state
                        # Adding first layer to a blank page syncs updated page aspect then backdrop
                        h5p = await asyncio.wait_for(dev_r.readexactly(5), timeout=2.0)
                        t5p, l5p = struct.unpack("<BI", h5p)
                        if t5p == ss.MSG_SYNC_PAGE:
                            await asyncio.wait_for(dev_r.readexactly(l5p), timeout=2.0)
                            h5 = await asyncio.wait_for(dev_r.readexactly(5), timeout=2.0)
                            t5, l5 = struct.unpack("<BI", h5)
                        else:
                            t5, l5 = t5p, l5p
                        self.assertEqual(t5, ss.MSG_SYNC_BACKDROP)
                        self.assertGreater(l5, 5)
                        lp = await asyncio.wait_for(dev_r.readexactly(l5), timeout=2.0)
                        lw, lh, lch = struct.unpack("<HHB", lp[:5])
                        self.assertEqual(lch, 3)
                        comp_px = zlib.decompress(lp[5:])
                        self.assertEqual(len(comp_px), lw * lh * 3)
                        # Tinted black ink pixels (0,0,0) must appear on the white canvas!
                        self.assertIn(b"\x00\x00\x00", comp_px)

                        # Deleting the layer unlocks aspect and clears the Kindle backdrop back to empty!
                        lid = srv.board.page.layers[0]["id"]
                        await ws_send_json(ws_w, {"type": "delete_layer", "id": lid})
                        await ws_recv_json(ws_r)
                        h6p = await asyncio.wait_for(dev_r.readexactly(5), timeout=2.0)
                        t6p, l6p = struct.unpack("<BI", h6p)
                        if t6p == ss.MSG_SYNC_PAGE:
                            await asyncio.wait_for(dev_r.readexactly(l6p), timeout=2.0)
                            h6 = await asyncio.wait_for(dev_r.readexactly(5), timeout=2.0)
                            t6, l6 = struct.unpack("<BI", h6)
                        else:
                            t6, l6 = t6p, l6p
                        self.assertEqual((t6, l6), (ss.MSG_SYNC_BACKDROP, 0))
                    finally:
                        ws_w.close()
                        await ws_w.wait_closed()
                finally:
                    dev_w.close()
                    await dev_w.wait_closed()
            finally:
                await srv.stop()

    async def test_cpp_simulator_end_to_end(self) -> None:
        sim_bin = ROOT / "kindle" / "slate-sim"
        if not sim_bin.exists():
            self.skipTest("kindle/slate-sim not built")

        ws_r, ws_w = await ws_connect("127.0.0.1", self.server.http_port)
        try:
            _ = await ws_recv_json(ws_r)  # initial snapshot
            proc = await asyncio.create_subprocess_exec(
                str(sim_bin),
                "--host",
                "127.0.0.1",
                "--port",
                str(self.server.tcp_port),
                "--fast",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=10.0)
            self.assertEqual(proc.returncode, 0, stderr.decode("utf-8", errors="replace"))

            # Drain events until device disconnects
            saw_laser = False
            saw_erase = False
            saw_device = False
            while True:
                msg = await ws_recv_json(ws_r, timeout=2.0)
                if msg["type"] == "device":
                    if msg["device"]["connected"]:
                        saw_device = True
                    else:
                        break
                elif msg["type"] == "hover" and msg.get("laser"):
                    saw_laser = True
                elif msg["type"] == "erase_strokes":
                    saw_erase = True

            self.assertTrue(saw_device)
            self.assertTrue(saw_laser)
            self.assertTrue(saw_erase)
            self.assertEqual(len(self.server.board.pages), 2)
            self.assertEqual(self.server.board.current_index, 0)
            self.assertGreater(len(self.server.board.pages[0].strokes), 10)
            self.assertGreater(len(self.server.board.pages[1].strokes), 5)
        finally:
            ws_w.close()
            await ws_w.wait_closed()

    async def test_kindle_page_overview_goto_and_delete(self) -> None:
        # Prepare 3 pages: Page 0 (bookmarked + 1 stroke), Page 1 (empty), Page 2 (1 stroke)
        self.server.board.handle_pen(ss.MSG_PEN_DOWN, 0.1, 0.1, 0.7, 0, 1)
        self.server.board.handle_pen(ss.MSG_PEN_UP, 0.4, 0.4, 0.0, 0, 2)
        self.server.board.set_page_bookmark(0, "Theorem 1")
        self.server.board.page_new()
        self.server.board.page_new()
        self.server.board.handle_pen(ss.MSG_PEN_DOWN, 0.5, 0.2, 0.8, 0, 3)
        self.server.board.handle_pen(ss.MSG_PEN_UP, 0.8, 0.8, 0.0, 0, 4)

        async def read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes]:
            head = await asyncio.wait_for(reader.readexactly(5), timeout=2.0)
            mtype, plen = struct.unpack("<BI", head)
            payload = await asyncio.wait_for(reader.readexactly(plen), timeout=2.0)
            return mtype, payload

        dev_r, dev_w = await asyncio.open_connection("127.0.0.1", self.server.tcp_port)
        try:
            dev_w.write(pack_hello(1986, 2544, 4095, "Kindle Scribe", shadow=False, color=True))
            await dev_w.drain()

            # Initial SYNC_PAGE for page 2/3
            t0, p0 = await read_frame(dev_r)
            self.assertEqual(t0, ss.MSG_SYNC_PAGE)
            pidx, pcnt, *_ = struct.unpack("<HHBBBBH", p0[:10])
            self.assertEqual((pidx, pcnt), (2, 3))

            # 1. Request Page Overview (offset=0, limit=9)
            dev_w.write(struct.pack("<BHH", ss.MSG_REQ_OVERVIEW, 0, 9))
            await dev_w.drain()
            t1, p1 = await read_frame(dev_r)
            self.assertEqual(t1, ss.MSG_SYNC_OVERVIEW)
            total, cur, off, card_cnt = struct.unpack("<HHHH", p1[:8])
            self.assertEqual((total, cur, off, card_cnt), (3, 2, 0, 3))
            # Verify first card has index=0, portrait flag (0x04), label="Theorem 1", 1 stroke
            c_idx, c_flags, lbl_len, s_cnt = struct.unpack("<HBBH", p1[8:14])
            self.assertEqual((c_idx, c_flags, s_cnt), (0, 0x04, 1))
            self.assertEqual(p1[14 : 14 + lbl_len].decode("ascii"), "Theorem 1")

            # 2. Jump directly to page 0 via MSG_PAGE_GOTO (0x26)
            dev_w.write(struct.pack("<BH", ss.MSG_PAGE_GOTO, 0))
            await dev_w.drain()
            t2, p2 = await read_frame(dev_r)
            self.assertEqual(t2, ss.MSG_SYNC_PAGE)
            pidx2, pcnt2, _, _, _, _, scnt2 = struct.unpack("<HHBBBBH", p2[:10])
            self.assertEqual((pidx2, pcnt2, scnt2), (0, 3, 1))
            self.assertEqual(self.server.board.current_index, 0)

            # 3. Delete page 1 by explicit index via MSG_PAGE_DELETE (0x27)
            dev_w.write(struct.pack("<BH", ss.MSG_PAGE_DELETE, 1))
            await dev_w.drain()
            t3, p3 = await read_frame(dev_r)
            self.assertEqual(t3, ss.MSG_SYNC_PAGE)
            pidx3, pcnt3, *_ = struct.unpack("<HHBBBBH", p3[:10])
            self.assertEqual((pidx3, pcnt3), (0, 2))
            self.assertEqual(len(self.server.board.pages), 2)

            # 4. Delete active page via 0xFFFF sentinel
            dev_w.write(struct.pack("<BH", ss.MSG_PAGE_DELETE, 0xFFFF))
            await dev_w.drain()
            t4, p4 = await read_frame(dev_r)
            self.assertEqual(t4, ss.MSG_SYNC_PAGE)
            pidx4, pcnt4, _, _, _, _, scnt4 = struct.unpack("<HHBBBBH", p4[:10])
            self.assertEqual((pidx4, pcnt4, scnt4), (0, 1, 1))
            self.assertEqual(len(self.server.board.pages), 1)

            # 5. Lasso action pill over TCP: MSG_EDIT_STROKES (recolor=2, duplicate=3, delete=1)
            dev_w.write(struct.pack("<BBBHH", ss.MSG_EDIT_STROKES, 2, 4, 1, 0))  # recolor stroke 0 -> mint (4)
            dev_w.write(struct.pack("<BBBHH", ss.MSG_EDIT_STROKES, 3, 0, 1, 0))  # duplicate stroke 0
            dev_w.write(struct.pack("<BBBHH", ss.MSG_EDIT_STROKES, 1, 0, 1, 0))  # delete original stroke 0
            # Synchronize with a ping + page_goto to ensure server processed all 3 edit frames
            dev_w.write(struct.pack("<BH", ss.MSG_PAGE_GOTO, 0))
            await dev_w.drain()
            t5, p5 = await read_frame(dev_r)
            self.assertEqual(t5, ss.MSG_SYNC_PAGE)
            self.assertEqual(len(self.server.board.page.strokes), 1)
            self.assertEqual(self.server.board.page.strokes[0]["color"], 4)
            self.assertAlmostEqual(self.server.board.page.strokes[0]["points"][0][0], 0.535, places=2)
        finally:
            dev_w.close()
            await dev_w.wait_closed()


if __name__ == "__main__":
    unittest.main()
