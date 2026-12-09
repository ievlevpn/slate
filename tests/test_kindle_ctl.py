"""Tests for cross-platform KindleController, rotating logger, Control Center APIs, and app installer."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

import install_app  # noqa: E402
from slate.app import SlateServer  # noqa: E402
from slate.kindle_ctl import KindleController, SlateLogger  # noqa: E402


async def http_req(
    port: int, method: str, path: str, body: dict | None = None
) -> tuple[int, dict]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
        hdr = (
            f"{method} {path} HTTP/1.1\r\n"
            f"Host: 127.0.0.1\r\n"
            f"Content-Type: application/json\r\n"
            f"Content-Length: {len(raw_body)}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(hdr + raw_body)
        await writer.drain()
        raw = await asyncio.wait_for(reader.read(), timeout=3.0)
        head, _, payload = raw.partition(b"\r\n\r\n")
        status = int(head.splitlines()[0].split()[1])
        return status, json.loads(payload.decode("utf-8"))
    finally:
        writer.close()
        await writer.wait_closed()


class KindleCtlTests(unittest.TestCase):
    def test_logger_writes_and_rotates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "slate.log"
            logger = SlateLogger(log_path, echo_stdout=False, max_lines=5)
            for i in range(8):
                logger.log(f"line-{i}", source="test")
            recent = logger.recent(10)
            self.assertEqual(len(recent), 5)
            self.assertEqual(recent[0]["msg"], "line-3")
            self.assertEqual(recent[-1]["msg"], "line-7")
            self.assertIn("line-7", log_path.read_text(encoding="utf-8"))

    def test_config_roundtrip_and_auth_url_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            ctl = KindleController(data_dir=data_dir, logger=SlateLogger(None, echo_stdout=False))
            self.assertFalse(ctl.status()["configured"])
            ctl.save_config(host="kindle-scribe-1", mode="tailscale", name="My Scribe", shadow=True)
            self.assertEqual(ctl.host, "root@kindle-scribe-1")
            self.assertEqual(ctl.mode, "tailscale")
            self.assertTrue(ctl.shadow)

            # Reload from disk
            ctl2 = KindleController(data_dir=data_dir, logger=SlateLogger(None, echo_stdout=False))
            self.assertEqual(ctl2.host, "root@kindle-scribe-1")
            self.assertEqual(ctl2.mode, "tailscale")
            self.assertEqual(ctl2.name, "My Scribe")
            self.assertTrue(ctl2.shadow)

            # Detect Tailscale SSH auth URL from SSH stderr (even with ANSI color codes)
            ctl2._scan_for_auth_url(
                "\x1b[33mTo authenticate, visit: https://login.tailscale.com/a/1234567890abcdef\x1b[0m"
            )
            self.assertEqual(ctl2.state, "auth_required")
            self.assertEqual(ctl2.auth_url, "https://login.tailscale.com/a/1234567890abcdef")

            # Once connected, live output mentioning a URL must not flip state back to auth_required
            ctl2.mark_device_connected(True)
            self.assertEqual(ctl2.state, "connected")
            ctl2._scan_for_auth_url("visit https://login.tailscale.com/a/ignored")
            self.assertEqual(ctl2.state, "connected")

    def test_icon_png_and_ico_generation(self) -> None:
        png = install_app.render_slate_icon_png(128)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        ico = install_app._png_to_ico(png, 128)
        self.assertEqual(ico[:4], b"\x00\x00\x01\x00")
        self.assertTrue(ico[22:].startswith(b"\x89PNG\r\n\x1a\n"))


class ControlCenterApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_kindle_config_logs_and_shutdown_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            srv = SlateServer(
                tcp_host="127.0.0.1",
                tcp_port=0,
                http_host="127.0.0.1",
                http_port=0,
                data_dir=Path(tmp),
                persist=True,
                verbose=False,
                auto_exit=True,
            )
            await srv.start()
            try:
                st, data = await http_req(srv.http_port, "GET", "/api/kindle/status")
                self.assertEqual(st, 200)
                self.assertEqual(data["state"], "idle")
                self.assertTrue(data["autoExit"])

                st, res = await http_req(
                    srv.http_port,
                    "POST",
                    "/api/kindle/config",
                    {"host": "root@192.168.15.244", "mode": "usb", "shadow": False},
                )
                self.assertEqual(st, 200)
                self.assertTrue(res["ok"])
                self.assertEqual(res["status"]["host"], "root@192.168.15.244")
                self.assertEqual(res["status"]["mode"], "usb")

                st, logs = await http_req(srv.http_port, "GET", "/api/logs")
                self.assertEqual(st, 200)
                self.assertTrue(logs["path"].endswith("slate.log"))
                self.assertGreaterEqual(len(logs["lines"]), 1)

                assert srv.shutdown_event is not None
                self.assertFalse(srv.shutdown_event.is_set())
                st, sd = await http_req(srv.http_port, "POST", "/api/shutdown", {})
                self.assertEqual(st, 200)
                self.assertTrue(sd["ok"])
                self.assertTrue(srv.shutdown_event.is_set())
            finally:
                await srv.stop()

    def test_delete_page_and_import_slides_preserve_indices_and_aspect(self) -> None:
        from slate.model import BoardState

        b = BoardState()
        b.set_device_canvas(2648, 1882)  # landscape
        b.page_new()
        b.page_new()  # now 3 pages, current_index = 2
        b.pin_page(2)
        self.assertEqual(b.current_index, 2)
        # Deleting page 0 while on page 2 must keep us on the same page (now index 1)
        b.delete_page(0)
        self.assertEqual(b.current_index, 1)
        self.assertEqual(b.pinned_page_index, 1)

        # Go to page 0, paste a layer -> importing slides must NOT clobber page 0, and must shift pin!
        b.switch_page(0)
        b.add_layer({"kind": "latex", "tex": "x^2", "x": 0.1, "y": 0.1, "w": 0.3, "h": 0.2})
        self.assertIsNotNone(b.pages[0].aspect)
        b.import_slide_pages(["/api/assets/s1.png", "/api/assets/s2.png"])
        self.assertIsNone(b.pages[0].backdrop)  # layer page preserved!
        self.assertEqual(b.pinned_page_index, 3)  # shifted by 2 inserted slides!
        self.assertIsNotNone(b.pages[1].aspect)
        self.assertIsNotNone(b.pages[2].aspect)

        # Deleting the only layer on page 0 unlocks its aspect back to None
        b.switch_page(0)
        lid = b.pages[0].layers[0]["id"]
        b.delete_layer(lid)
        self.assertIsNone(b.pages[0].aspect)

    def test_stop_does_not_hang_with_open_keepalive_socket_and_idle_watchdog_exits(self) -> None:
        import asyncio
        import socket
        import time
        from slate.app import SlateServer
        import slate_server as cli_mod

        async def _run() -> None:
            srv = SlateServer(
                tcp_host="127.0.0.1",
                tcp_port=0,
                http_host="127.0.0.1",
                http_port=0,
                persist=False,
                verbose=False,
                auto_exit=True,
            )
            await srv.start()
            http_port = srv._http_server.sockets[0].getsockname()[1]

            # Hold an idle keep-alive TCP socket open against HTTP server (Python 3.13 wait_closed trap)
            sock = socket.create_connection(("127.0.0.1", http_port), timeout=2.0)
            try:
                # Simulate a browser tab having connected and then disconnected 5s ago
                srv._ws_ever_connected = True
                srv._last_active_ts = time.monotonic() - 5.0
                wd = asyncio.create_task(cli_mod._idle_watchdog(srv, idle_sec=1))
                await asyncio.wait_for(srv.shutdown_event.wait(), timeout=3.0)
                wd.cancel()

                t0 = time.monotonic()
                await asyncio.wait_for(srv.stop(), timeout=3.0)
                self.assertLess(time.monotonic() - t0, 2.5)
            finally:
                sock.close()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
