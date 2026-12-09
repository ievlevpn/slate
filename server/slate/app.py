"""Slate asyncio server: SLTE v1.1 TCP receiver + HTTP/REST/WebSocket bridge."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import re
import socket
import struct
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote

from .image_utils import encode_page_composite_for_kindle
from .kindle_ctl import KindleController, SlateLogger
from .model import BoardState
from .pdf_export import export_board_to_pdf
from .pdf_import import render_pdf_to_pngs
from .protocol import (
    FLAG_BUTTON,
    FLAG_ERASER,
    FLAG_HELLO_COLOR,
    FLAG_HELLO_SHADOW,
    MAGIC,
    MSG_CTRL_CLEAR,
    MSG_CTRL_PAGE_NEW,
    MSG_CTRL_PAGE_NEXT,
    MSG_CTRL_PAGE_PREV,
    MSG_CTRL_PING,
    MSG_CTRL_REDO,
    MSG_CTRL_UNDO,
    MSG_DEVICE_STATUS,
    MSG_EDIT_STROKES,
    MSG_MOVE_STROKES,
    MSG_PAGE_DELETE,
    MSG_PAGE_GOTO,
    MSG_PEN_DOWN,
    MSG_PEN_LEAVE,
    MSG_PEN_MOVE,
    MSG_PEN_NEAR,
    MSG_PEN_UP,
    MSG_REQ_OVERVIEW,
    MSG_SET_CANVAS,
    MSG_SET_TEMPLATE,
    MSG_SET_TOOL,
    MSG_SNAP_STROKE,
    PROTO_VERSION,
    TEMPLATE_NAMES,
    pack_sync_backdrop_frame,
    pack_sync_overview_frame,
    pack_sync_page_frame,
    pack_template_frame,
    pack_tool_frame,
    unpack_canvas_payload,
    unpack_hello_header,
    unpack_pen_payload,
    unpack_snap_points,
    unpack_status_payload,
    unpack_tool_payload,
)
from .storage import SessionStore
from .ws import WSClient, compute_ws_accept

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
MAX_UPLOAD_BYTES = 40 * 1024 * 1024  # 40 MB PDF / slide upload cap


class SlateServer:
    def __init__(
        self,
        tcp_host: str = "0.0.0.0",
        tcp_port: int = 9876,
        http_host: str = "127.0.0.1",
        http_port: int = 9877,
        data_dir: Path | None = None,
        persist: bool = True,
        verbose: bool = True,
        auto_exit: bool = False,
    ) -> None:
        self.tcp_host = tcp_host
        self.tcp_port = tcp_port
        self.http_host = http_host
        self.http_port = http_port
        self.persist = persist
        self.verbose = verbose
        self.auto_exit = auto_exit

        resolved_dir = (
            Path(data_dir).expanduser()
            if data_dir is not None
            else (Path.home() / ".slate")
        )
        self.data_dir = resolved_dir
        self._loop: asyncio.AbstractEventLoop | None = None
        self.shutdown_event: asyncio.Event | None = None
        self._ws_ever_connected: bool = False
        self._last_active_ts: float = time.monotonic()

        self.logger = SlateLogger(
            resolved_dir / "slate.log" if persist else None,
            echo_stdout=verbose,
            on_line=self._on_log_line,
        )
        self.kindle_ctl = KindleController(
            data_dir=resolved_dir,
            tcp_port=tcp_port,
            logger=self.logger,
            on_state=self._on_kindle_ctl_state,
            auto_exit=auto_exit,
        )

        self.store = SessionStore(data_dir) if persist else None
        self.board = BoardState()
        if self.store is not None:
            latest = self.store.latest_session_id()
            if latest:
                saved = self.store.load_session(latest)
                if saved:
                    self.board.load_from_storage(saved)
            else:
                self.board.session_id = self.store.make_session_id()
                self.store.save_session(self.board.to_storage())

        self.ws_clients: set[WSClient] = set()
        self._log_subscribers: set[WSClient] = set()
        self._tcp_server: asyncio.AbstractServer | None = None
        self._http_server: asyncio.AbstractServer | None = None
        self._active_device_writer: asyncio.StreamWriter | None = None
        self._last_device_pen_ms: int = 0
        self._last_device_name: str = ""
        self._last_synced_backdrop: Any = None
        self._backdrop_sync_gen: int = 0
        self._backdrop_cache: dict[Any, bytes] = {}
        self._thumb_cache: dict[Any, tuple[int, int, int, bytes]] = {}
        self._save_task: asyncio.Task[None] | None = None

    def _log(self, msg: str) -> None:
        self.logger.log(msg, source="server")

    def _schedule_ws_event(self, ev: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed() or not self.ws_clients:
            return
        try:
            loop.call_soon_threadsafe(lambda: asyncio.create_task(self.broadcast([ev])))
        except RuntimeError:
            pass

    def _on_log_line(self, entry: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed() or not self._log_subscribers:
            return
        raw = WSClient.encode_frame(
            0x1, json.dumps({"type": "log_line", "entry": entry}, separators=(",", ":")).encode("utf-8")
        )
        def _send() -> None:
            dead: list[WSClient] = []
            for client in list(self._log_subscribers):
                if not client.send_raw_nowait(raw):
                    dead.append(client)
            for c in dead:
                self._log_subscribers.discard(c)
        try:
            loop.call_soon_threadsafe(_send)
        except RuntimeError:
            pass

    def _on_kindle_ctl_state(self, ctl_status: dict[str, Any]) -> None:
        self._schedule_ws_event({"type": "kindle_ctl", "ctl": ctl_status})

    def _make_snapshot(self) -> dict[str, Any]:
        snap = self.board.snapshot()
        snap["kindleCtl"] = self.kindle_ctl.status()
        return snap

    @staticmethod
    def _detect_lan_ip() -> str:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except OSError:
            return "127.0.0.1"

    def _schedule_save(self) -> None:
        if self.store is None or not self.board.dirty:
            return
        if self._save_task is not None and not self._save_task.done():
            return
        self._save_task = asyncio.create_task(self._debounced_save())

    async def _debounced_save(self) -> None:
        try:
            while self.store is not None and self.board.dirty:
                await asyncio.sleep(1.2)
                if self.store is None or not self.board.dirty:
                    return
                payload = self.board.to_storage()
                self.board.dirty = False
                loop = asyncio.get_running_loop()
                await loop.run_in_executor(None, self.store.save_session, payload)
        except asyncio.CancelledError:
            pass

    def _save_now(self) -> None:
        if self.store is None:
            return
        self.store.save_session(self.board.to_storage())
        self.board.dirty = False

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self.shutdown_event = asyncio.Event()
        self._last_active_ts = time.monotonic()
        self._tcp_server = await asyncio.start_server(
            self._handle_device_tcp, self.tcp_host, self.tcp_port
        )
        self._http_server = await asyncio.start_server(
            self._handle_http, self.http_host, self.http_port
        )
        self.tcp_port = self._tcp_server.sockets[0].getsockname()[1]
        self.http_port = self._http_server.sockets[0].getsockname()[1]
        self.kindle_ctl.tcp_port = self.tcp_port
        self._log(f"Slate TCP receiver listening on {self.tcp_host}:{self.tcp_port}")
        self._log(f"Slate Presenter Studio:  http://{self.http_host}:{self.http_port}/")
        self._log(f"Slate Audience Stage:    http://{self.http_host}:{self.http_port}/stage")

    def _active_asset_urls(self) -> set[str]:
        urls: set[str] = set()
        for p in self.board.pages:
            if p.backdrop:
                urls.add(p.backdrop)
            for ly in p.layers:
                if ly.get("src"):
                    urls.add(str(ly["src"]))
        return urls

    async def _close_asyncio_server(self, srv: asyncio.AbstractServer | None) -> None:
        if srv is None:
            return
        srv.close()
        if hasattr(srv, "close_clients"):
            try:
                srv.close_clients()
            except Exception:
                pass
        try:
            await asyncio.wait_for(srv.wait_closed(), timeout=1.5)
        except asyncio.TimeoutError:
            if hasattr(srv, "abort_clients"):
                try:
                    srv.abort_clients()
                except Exception:
                    pass

    async def stop(self) -> None:
        if self.kindle_ctl.is_busy():
            try:
                await asyncio.wait_for(self.kindle_ctl.disconnect(stop_kindle=True), timeout=4.0)
            except (asyncio.TimeoutError, Exception):
                pass
        if self._save_task is not None:
            self._save_task.cancel()
        if self.board.dirty:
            self._save_now()
        if self.store is not None:
            self.store.prune_unused_assets(extra_urls=self._active_asset_urls(), min_age_sec=60.0)
        for client in list(self.ws_clients):
            await client.close()
        self.ws_clients.clear()
        self._log_subscribers.clear()
        if self._active_device_writer is not None:
            try:
                self._active_device_writer.close()
            except Exception:
                pass
        await self._close_asyncio_server(self._tcp_server)
        await self._close_asyncio_server(self._http_server)

    async def broadcast(self, events: list[dict[str, Any]]) -> None:
        if self.board.dirty:
            self._schedule_save()
        if not events or not self.ws_clients:
            return
        raw = b"".join(
            WSClient.encode_frame(0x1, json.dumps(ev, separators=(",", ":")).encode("utf-8"))
            for ev in events
        )
        dead: list[WSClient] = []
        for client in list(self.ws_clients):
            if not client.send_raw_nowait(raw):
                dead.append(client)
        for c in dead:
            self.ws_clients.discard(c)

    async def _handle_device_tcp(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername")
        sock = writer.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

        if self._active_device_writer is not None and not self._active_device_writer.is_closing():
            self._active_device_writer.close()
        self._active_device_writer = writer

        try:
            header = await reader.readexactly(14)
            magic, version, flags, width, height, max_p, name_len = unpack_hello_header(header)
            if magic != MAGIC or version != PROTO_VERSION or name_len > 128:
                self._log(f"Rejected invalid SLTE handshake from {peer}")
                return
            name_bytes = await reader.readexactly(name_len) if name_len else b""
            name = name_bytes.decode("utf-8", errors="replace")
            shadow = bool(flags & FLAG_HELLO_SHADOW)
            color_panel = bool(flags & FLAG_HELLO_COLOR)
            self._last_synced_backdrop = None
            if name and self._last_device_name and name != self._last_device_name:
                self._last_device_pen_ms = 0
            if name:
                self._last_device_name = name
            self._log(
                f"Device connected: {name!r} ({width}x{height}, p_max={max_p}, "
                f"{'shadow' if shadow else 'standalone'}, {'color' if color_panel else 'bw'}) from {peer}"
            )
            ev = self.board.set_device_connected(name, width, height, max_p, shadow, color=color_panel)
            self.kindle_ctl.mark_device_connected(True)
            out_events = [ev]
            # In native standalone mode the Kindle already rotates its own canvas and sends
            # coordinates in screen orientation; clear any stale manual browser rotation so
            # portrait/landscape in the viewer always matches the Kindle!
            if not shadow and self.board.view.get("rotation", 0) != 0:
                out_events.append(self.board.update_view({"rotation": 0}))
            await self.broadcast(out_events)
            if not shadow:
                await self._sync_page_to_device()

            while True:
                type_byte = await reader.readexactly(1)
                msg_type = type_byte[0]
                if MSG_PEN_NEAR <= msg_type <= MSG_PEN_LEAVE:
                    raw = await reader.readexactly(15)
                    x, y, p, pflags, t_ms = unpack_pen_payload(raw)
                    if msg_type in (MSG_PEN_UP, MSG_PEN_LEAVE) and t_ms > 0:
                        if t_ms > self._last_device_pen_ms or (self._last_device_pen_ms - t_ms > 60000):
                            self._last_device_pen_ms = t_ms
                    events = self.board.handle_pen(msg_type, x, y, p, pflags, t_ms)
                    await self.broadcast(events)
                elif msg_type == MSG_SET_TOOL:
                    raw = await reader.readexactly(3)
                    tool_name, color_idx, width_val = unpack_tool_payload(raw)
                    await self.broadcast([self.board.set_tool(tool_name, color_idx, width_val)])
                elif msg_type == MSG_SET_CANVAS:
                    raw = await reader.readexactly(4)
                    cw, ch = unpack_canvas_payload(raw)
                    was_landscape = self.board.device.get("width", 1) > self.board.device.get("height", 1)
                    now_landscape = cw > ch
                    out_events = [self.board.set_device_canvas(cw, ch)]
                    if (
                        not shadow
                        and was_landscape != now_landscape
                        and self.board.view.get("rotation", 0) != 0
                    ):
                        out_events.append(self.board.update_view({"rotation": 0}))
                    await self.broadcast(out_events)
                    if not shadow and self.board.page.layers:
                        await self._sync_backdrop_to_device()
                elif msg_type == MSG_DEVICE_STATUS:
                    raw = await reader.readexactly(3)
                    batt, rssi, charging = unpack_status_payload(raw)
                    await self.broadcast([self.board.set_device_status(batt, rssi, charging)])
                elif msg_type == MSG_SET_TEMPLATE:
                    raw = await reader.readexactly(1)
                    tpl = TEMPLATE_NAMES.get(raw[0], "blank")
                    await self.broadcast([self.board.update_view({"template": tpl})])
                elif msg_type == MSG_SNAP_STROKE:
                    cnt_raw = await reader.readexactly(2)
                    (pt_count,) = struct.unpack("<H", cnt_raw)
                    if pt_count > 4096:
                        break
                    pts_raw = await reader.readexactly(pt_count * 6)
                    pts = unpack_snap_points(pts_raw)
                    await self.broadcast(self.board.snap_last_stroke(pts))
                elif msg_type == MSG_MOVE_STROKES:
                    head = await reader.readexactly(6)
                    dx_q, dy_q, cnt = struct.unpack("<hhH", head)
                    if cnt > 4096:
                        break
                    idx_raw = await reader.readexactly(cnt * 2)
                    indices = list(struct.unpack(f"<{cnt}H", idx_raw)) if cnt else []
                    await self.broadcast(
                        self.board.move_strokes(indices, dx_q / 32767.0, dy_q / 32767.0)
                    )
                elif msg_type == MSG_CTRL_UNDO:
                    await self.broadcast(self.board.undo())
                    if not shadow:
                        await self._sync_page_to_device()
                elif msg_type == MSG_CTRL_REDO:
                    await self.broadcast(self.board.redo())
                    if not shadow:
                        await self._sync_page_to_device()
                elif msg_type == MSG_CTRL_CLEAR:
                    await self.broadcast(self.board.clear_page())
                    if not shadow:
                        await self._sync_page_to_device()
                elif msg_type == MSG_CTRL_PAGE_NEXT:
                    await self.broadcast(self.board.page_next())
                    if not shadow:
                        await self._sync_page_to_device()
                elif msg_type == MSG_CTRL_PAGE_PREV:
                    await self.broadcast(self.board.page_prev())
                    if not shadow:
                        await self._sync_page_to_device()
                elif msg_type == MSG_CTRL_PAGE_NEW:
                    await self.broadcast(self.board.page_new())
                    if not shadow:
                        await self._sync_page_to_device()
                elif msg_type == MSG_PAGE_GOTO:
                    raw = await reader.readexactly(2)
                    (target_idx,) = struct.unpack("<H", raw)
                    await self.broadcast(self.board.switch_page(int(target_idx)))
                    if not shadow:
                        await self._sync_page_to_device()
                elif msg_type == MSG_PAGE_DELETE:
                    raw = await reader.readexactly(2)
                    (target_idx,) = struct.unpack("<H", raw)
                    idx_arg = None if target_idx == 0xFFFF else int(target_idx)
                    await self.broadcast(self.board.delete_page(idx_arg))
                    if not shadow:
                        await self._sync_page_to_device()
                elif msg_type == MSG_REQ_OVERVIEW:
                    raw = await reader.readexactly(4)
                    offset, limit = struct.unpack("<HH", raw)
                    if not shadow:
                        await self._sync_overview_to_device(int(offset), int(limit))
                elif msg_type == MSG_EDIT_STROKES:
                    head = await reader.readexactly(4)
                    op, arg, cnt = struct.unpack("<BBH", head)
                    if cnt > 4096:
                        break
                    idx_raw = await reader.readexactly(cnt * 2)
                    indices = list(struct.unpack(f"<{cnt}H", idx_raw)) if cnt else []
                    prev_aspect = self.board.page.aspect
                    await self.broadcast(self.board.edit_strokes(int(op), int(arg), indices))
                    if not shadow and self.board.page.aspect != prev_aspect:
                        await self._sync_page_to_device()
                elif msg_type == MSG_CTRL_PING:
                    pass
                else:
                    self._log(f"Unknown SLTE frame 0x{msg_type:02x}; closing stream")
                    break
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            if self._active_device_writer is writer:
                self._active_device_writer = None
                self._last_active_ts = time.monotonic()
                self._log(f"Device disconnected ({peer})")
                self.kindle_ctl.mark_device_connected(False)
                await self.broadcast(self.board.set_device_disconnected())
            try:
                writer.close()
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    async def _handle_http(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        sock = writer.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        try:
            req_line = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not req_line:
                return
            parts = req_line.decode("latin1").strip().split(" ")
            if len(parts) < 2:
                return
            method, target = parts[0], parts[1]
            if "?" in target:
                raw_path, query_str = target.split("?", 1)
            else:
                raw_path, query_str = target, ""
            path = unquote(raw_path)
            query = parse_qs(query_str)

            headers: dict[str, str] = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=5.0)
                if not line or line in (b"\r\n", b"\n"):
                    break
                decoded = line.decode("latin1").strip()
                if ":" in decoded:
                    k, v = decoded.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            if path == "/ws" and headers.get("upgrade", "").lower() == "websocket":
                await self._handle_ws(reader, writer, headers)
                return

            body = b""
            try:
                content_len = int(headers.get("content-length", "0") or "0")
            except ValueError:
                await self._send_json(writer, 400, {"error": "Invalid Content-Length"})
                return
            if content_len < 0:
                await self._send_json(writer, 400, {"error": "Invalid Content-Length"})
                return
            if content_len > MAX_UPLOAD_BYTES:
                await self._send_json(writer, 413, {"error": "Payload too large"})
                return
            if content_len > 0:
                body = await asyncio.wait_for(reader.readexactly(content_len), timeout=30.0)

            try:
                await self._route_http(writer, method, path, query, headers, body)
            except (ValueError, TypeError, json.JSONDecodeError, UnicodeDecodeError):
                await self._send_json(writer, 400, {"error": "Invalid request payload"})
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            if not writer.is_closing():
                try:
                    writer.close()
                    await writer.wait_closed()
                except (ConnectionError, OSError):
                    pass

    async def _route_http(
        self,
        writer: asyncio.StreamWriter,
        method: str,
        path: str,
        query: dict[str, list[str]],
        headers: dict[str, str],
        body: bytes,
    ) -> None:
        head_only = method == "HEAD"

        if path == "/health" and method in ("GET", "HEAD"):
            lan_ip = self._detect_lan_ip()
            await self._send_json(
                writer,
                200,
                {
                    "ok": True,
                    "session": self.board.session_id,
                    "serverAddr": f"{lan_ip}:{self.tcp_port}",
                    "device": self.board.device,
                    "viewers": len(self.ws_clients),
                    "pages": len(self.board.pages),
                    "pid": self.kindle_ctl.status()["pid"],
                    "kindleCtl": self.kindle_ctl.status(),
                },
                head_only=head_only,
            )
            return

        # REST API: Cross-platform Kindle Control, Logs & Clean Shutdown
        if path == "/api/kindle/status" and method == "GET":
            await self._send_json(writer, 200, self.kindle_ctl.status())
            return

        if path == "/api/kindle/discover" and method == "POST":
            devices = await self.kindle_ctl.discover()
            await self._send_json(writer, 200, {"ok": True, "devices": devices, "status": self.kindle_ctl.status()})
            return

        if path == "/api/kindle/config" and method == "POST":
            payload = json.loads(body.decode("utf-8")) if body else {}
            st = self.kindle_ctl.save_config(
                host=payload.get("host"),
                mode=payload.get("mode"),
                name=payload.get("name"),
                shadow=payload.get("shadow"),
            )
            await self._send_json(writer, 200, {"ok": True, "status": st})
            return

        if path == "/api/kindle/connect" and method == "POST":
            if body:
                try:
                    payload = json.loads(body.decode("utf-8"))
                    if isinstance(payload, dict) and any(k in payload for k in ("host", "mode", "name", "shadow")):
                        self.kindle_ctl.save_config(
                            host=payload.get("host"),
                            mode=payload.get("mode"),
                            name=payload.get("name"),
                            shadow=payload.get("shadow"),
                        )
                except json.JSONDecodeError:
                    pass
            st = await self.kindle_ctl.connect()
            await self._send_json(writer, 200, {"ok": True, "status": st})
            return

        if path == "/api/kindle/disconnect" and method == "POST":
            st = await self.kindle_ctl.disconnect(stop_kindle=True)
            await self._send_json(writer, 200, {"ok": True, "status": st})
            return

        if path == "/api/kindle/update" and method == "POST":
            res = await self.kindle_ctl.update_slate()
            await self._send_json(writer, 200, res)
            return

        if path == "/api/logs" and method == "GET":
            await self._send_json(
                writer,
                200,
                {
                    "path": str(self.logger.log_path or ""),
                    "lines": self.logger.recent(300),
                },
            )
            return

        if path == "/api/shutdown" and method == "POST":
            self._log("Shutdown requested from Studio UI.")
            await self._send_json(writer, 200, {"ok": True})
            if self.shutdown_event is not None:
                self.shutdown_event.set()
            return

        # REST API: Sessions
        if path == "/api/sessions" and method == "GET":
            sessions = self.store.list_sessions() if self.store else []
            await self._send_json(
                writer, 200, {"current": self.board.session_id, "sessions": sessions}
            )
            return

        if path == "/api/sessions" and method == "POST":
            payload = json.loads(body.decode("utf-8")) if body else {}
            if self.store is not None:
                self._save_now()
                new_id = self.store.make_session_id()
            else:
                new_id = time.strftime("lec-%Y%m%d-%H%M%S")
            title = str(payload.get("title") or "").strip() or time.strftime("Lecture — %b %d, %H:%M")
            dev_copy = dict(self.board.device)
            view_copy = dict(self.board.view)
            self.board = BoardState(session_id=new_id, title=title)
            self.board.device = dev_copy
            self.board.view = view_copy
            self._save_now()
            await self.broadcast([self.board.snapshot()])
            await self._sync_page_to_device()
            await self._send_json(writer, 200, {"ok": True, "id": new_id, "title": title})
            return

        if path.startswith("/api/sessions/"):
            rest = path[len("/api/sessions/") :]
            if rest.endswith("/load") and method == "POST":
                sid = rest[: -len("/load")]
                if self.store is None:
                    await self._send_json(writer, 400, {"error": "Persistence disabled"})
                    return
                self._save_now()
                saved = self.store.load_session(sid)
                if not saved:
                    await self._send_json(writer, 404, {"error": "Session not found"})
                    return
                self.board.load_from_storage(saved)
                await self.broadcast([self.board.snapshot()])
                await self._sync_page_to_device()
                await self._send_json(writer, 200, {"ok": True, "id": sid})
                return

            sid = rest
            if method == "PATCH":
                payload = json.loads(body.decode("utf-8")) if body else {}
                title = str(payload.get("title") or "").strip()
                if not title:
                    await self._send_json(writer, 400, {"error": "Missing title"})
                    return
                if sid == self.board.session_id:
                    self.board.title = title
                    self._save_now()
                    await self.broadcast([self.board.snapshot()])
                elif self.store is not None:
                    saved = self.store.load_session(sid)
                    if not saved:
                        await self._send_json(writer, 404, {"error": "Session not found"})
                        return
                    saved["title"] = title
                    saved["updatedAt"] = int(time.time())
                    self.store.save_session(saved)
                await self._send_json(writer, 200, {"ok": True, "id": sid, "title": title})
                return

            if method == "DELETE":
                if self.store is None:
                    await self._send_json(writer, 400, {"error": "Persistence disabled"})
                    return
                self.store.delete_session(sid)
                if sid == self.board.session_id:
                    latest = self.store.latest_session_id()
                    dev_copy = dict(self.board.device)
                    if latest and (saved := self.store.load_session(latest)):
                        self.board.load_from_storage(saved)
                    else:
                        self.board = BoardState(session_id=self.store.make_session_id())
                        self.board.device = dev_copy
                        self._save_now()
                    await self.broadcast([self.board.snapshot()])
                    await self._sync_page_to_device()
                self.store.prune_unused_assets(extra_urls=self._active_asset_urls(), min_age_sec=0.0)
                await self._send_json(writer, 200, {"ok": True})
                return

        # REST API: Direct vector PDF export (active theme or ?theme=paper, optional ?from=1&to=10)
        if path == "/api/export/pdf" and method in ("GET", "HEAD"):
            theme_param = (query.get("theme") or [""])[0]
            theme_override = theme_param if theme_param in ("slate", "chalkboard", "midnight", "paper") else None
            def _opt_int(name: str) -> int | None:
                raw = (query.get(name) or [""])[0].strip()
                if not raw:
                    return None
                try:
                    return int(raw)
                except ValueError:
                    return None
            p_from = _opt_int("from")
            p_to = _opt_int("to")
            skip_blank_raw = (query.get("skip_blank") or [""])[0].strip().lower()
            skip_blank = skip_blank_raw in ("1", "true", "yes")
            pdf_bytes = export_board_to_pdf(
                self.board,
                store=self.store,
                theme_override=theme_override,
                page_start=p_from,
                page_end=p_to,
                skip_blank=skip_blank,
            )
            safe_name = re.sub(r"[^a-zA-Z0-9._-]+", "-", self.board.title).strip("-") or "slate-lecture"
            range_tag = ""
            if p_from is not None or p_to is not None:
                f_n = max(1, p_from or 1)
                t_n = min(len(self.board.pages), p_to or len(self.board.pages))
                range_tag = f"-pp{f_n}-{t_n}"
            suffix = "-paper" if theme_override == "paper" else ""
            disp = f'attachment; filename="{safe_name}{range_tag}{suffix}.pdf"'
            await self._send_http(
                writer, 200, "application/pdf", pdf_bytes, head_only=head_only, extra_headers={"Content-Disposition": disp}
            )
            return

        # REST API: Upload pasted image or rendered LaTeX snippet asset (does not replace slide backdrop)
        if path == "/api/upload-layer" and method == "POST":
            if not body:
                await self._send_json(writer, 400, {"error": "Empty upload"})
                return
            fname = headers.get("x-filename", "snippet.png")
            ext = Path(fname).suffix.lstrip(".") or "png"
            if self.store is None:
                await self._send_json(writer, 400, {"error": "Asset storage unavailable"})
                return
            asset_name = self.store.save_asset(body, ext)
            await self._send_json(writer, 200, {"ok": True, "url": f"/api/assets/{asset_name}"})
            return

        # REST API: Slide image upload & PDF deck import
        if path == "/api/upload-slide" and method == "POST":
            if not body:
                await self._send_json(writer, 400, {"error": "Empty upload"})
                return
            fname = headers.get("x-filename", "slide.png")
            ext = Path(fname).suffix.lstrip(".") or "png"
            if self.store is None:
                await self._send_json(writer, 400, {"error": "Asset storage unavailable"})
                return
            asset_name = self.store.save_asset(body, ext)
            url = f"/api/assets/{asset_name}"
            prev_aspect = self.board.page.aspect
            await self.broadcast(self.board.set_page_backdrop(url))
            if self.board.page.aspect != prev_aspect:
                await self._sync_page_to_device()
            else:
                await self._sync_backdrop_to_device()
            await self._send_json(writer, 200, {"ok": True, "url": url})
            return

        if path == "/api/upload-pdf" and method == "POST":
            if not body:
                await self._send_json(writer, 400, {"error": "Empty PDF"})
                return
            if self.store is None:
                await self._send_json(writer, 400, {"error": "Asset storage unavailable"})
                return
            try:
                loop = asyncio.get_running_loop()
                pngs = await loop.run_in_executor(None, render_pdf_to_pngs, body)
            except Exception as exc:
                await self._send_json(writer, 400, {"error": str(exc)})
                return
            urls = [f"/api/assets/{self.store.save_asset(p, 'png')}" for p in pngs]
            await self.broadcast(self.board.import_slide_pages(urls))
            await self._sync_page_to_device()
            await self._send_json(writer, 200, {"ok": True, "pages": len(urls), "urls": urls})
            return

        if path.startswith("/api/assets/") and method in ("GET", "HEAD"):
            if self.store is None:
                await self._send_http(writer, 404, "text/plain", b"Not Found")
                return
            asset_name = path[len("/api/assets/") :]
            res = self.store.read_asset(asset_name)
            if res is None:
                await self._send_http(writer, 404, "text/plain", b"Not Found")
                return
            data, mime = res
            await self._send_http(
                writer, 200, mime, data, head_only=head_only, cache="public, max-age=86400"
            )
            return

        # Static web UI
        if method not in ("GET", "HEAD"):
            await self._send_http(writer, 405, "text/plain", b"Method Not Allowed")
            return

        rel_map = {
            "/": "index.html",
            "/index.html": "index.html",
            "/stage": "stage.html",
            "/stage.html": "stage.html",
        }
        rel = rel_map.get(path)
        if rel is None and (
            path.startswith("/js/") or path.startswith("/styles/") or path.startswith("/vendor/")
        ):
            rel = path.lstrip("/")

        if rel:
            candidate = (WEB_DIR / rel).resolve()
            if str(candidate).startswith(str(WEB_DIR.resolve())) and candidate.is_file():
                mime, _ = mimetypes.guess_type(str(candidate))
                if candidate.suffix == ".js":
                    mime = "application/javascript; charset=utf-8"
                elif candidate.suffix == ".css":
                    mime = "text/css; charset=utf-8"
                elif candidate.suffix == ".html":
                    mime = "text/html; charset=utf-8"
                cache_hdr = "public, max-age=86400" if path.startswith("/vendor/") else "no-store"
                await self._send_http(
                    writer,
                    200,
                    mime or "application/octet-stream",
                    candidate.read_bytes(),
                    head_only=head_only,
                    cache=cache_hdr,
                )
                return

        await self._send_http(writer, 404, "text/plain", b"Not Found")

    async def _send_json(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        obj: dict[str, Any],
        head_only: bool = False,
    ) -> None:
        data = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        await self._send_http(writer, status, "application/json", data, head_only=head_only)

    async def _send_http(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        content_type: str,
        body: bytes,
        head_only: bool = False,
        cache: str = "no-store",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        reason = {
            200: "OK",
            400: "Bad Request",
            404: "Not Found",
            405: "Method Not Allowed",
            413: "Payload Too Large",
        }.get(status, "OK")
        extra = "".join(f"{k}: {v}\r\n" for k, v in (extra_headers or {}).items())
        resp = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"Cache-Control: {cache}\r\n"
            f"{extra}"
            f"Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(resp)
        if not head_only:
            writer.write(body)
        await writer.drain()

    async def _handle_ws(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        headers: dict[str, str],
    ) -> None:
        key = headers.get("sec-websocket-key")
        if not key:
            await self._send_http(writer, 400, "text/plain", b"Missing Sec-WebSocket-Key")
            return
        accept = compute_ws_accept(key)
        resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        ).encode("ascii")
        writer.write(resp)
        await writer.drain()

        client = WSClient(reader, writer)
        self.ws_clients.add(client)
        self._ws_ever_connected = True
        self._last_active_ts = time.monotonic()
        try:
            await client.send_text(json.dumps(self._make_snapshot(), separators=(",", ":")))
            # Periodically ping idle clients so dead/suspended browser tabs never wedge ws_clients
            ping_task: asyncio.Task[None] | None = None

            async def _ws_ping_loop() -> None:
                while not client.closed:
                    await asyncio.sleep(15.0)
                    if client.closed:
                        return
                    if time.monotonic() - client.last_rx_ts > 35.0:
                        await client.close()
                        return
                    ok = await client.send_ping()
                    if not ok:
                        await client.close()
                        return

            ping_task = asyncio.create_task(_ws_ping_loop())
            while not client.closed:
                msg = await client.recv_message()
                if msg is None:
                    break
                try:
                    await self._handle_ws_command(msg, client=client)
                except (ValueError, TypeError, KeyError):
                    pass
        finally:
            if "ping_task" in locals() and ping_task is not None:
                ping_task.cancel()
            self.ws_clients.discard(client)
            self._log_subscribers.discard(client)
            self._last_active_ts = time.monotonic()
            await client.close()

    async def _send_to_device(self, frame: bytes) -> None:
        w = self._active_device_writer
        if w is None or w.is_closing():
            return
        try:
            w.write(frame)
            await w.drain()
        except (ConnectionError, OSError):
            pass

    async def _sync_backdrop_to_device(self) -> None:
        self._backdrop_sync_gen += 1
        gen = self._backdrop_sync_gen
        if self._active_device_writer is None or self.board.device.get("shadow"):
            return
        url = self.board.page.backdrop
        layers = self.board.page.layers or []
        layer_specs = tuple(
            (
                str(ly.get("src") or ""),
                str(ly.get("kind") or "image"),
                int(ly.get("color", 0)),
                float(ly.get("x", 0.15)),
                float(ly.get("y", 0.15)),
                float(ly.get("w", 0.35)),
                float(ly.get("h", 0.20)),
            )
            for ly in layers
            if isinstance(ly.get("src"), str) and str(ly.get("src")).startswith("/api/assets/")
        )
        has_backdrop = isinstance(url, str) and url.startswith("/api/assets/")
        if (not has_backdrop and not layer_specs) or self.store is None:
            if self._last_synced_backdrop is not None:
                self._last_synced_backdrop = None
                await self._send_to_device(pack_sync_backdrop_frame())
            return

        want_color = bool(self.board.device.get("color", False))
        cw = max(1, int(self.board.device.get("width", 1860)))
        ch = max(1, int(self.board.device.get("height", 2480)))
        page_aspect = self.board.page.aspect
        if page_aspect is not None and 0.35 <= page_aspect <= 3.0:
            if cw / ch > page_aspect:
                cw = max(120, int(round(ch * page_aspect)))
            else:
                ch = max(120, int(round(cw / page_aspect)))
        sig = (url if has_backdrop else None, layer_specs, want_color, cw if layer_specs else 0, ch if layer_specs else 0)
        if sig == self._last_synced_backdrop:
            return

        frame = self._backdrop_cache.get(sig)
        if frame is None:
            prefix = "/api/assets/"
            backdrop_bytes: bytes | None = None
            if has_backdrop and url:
                res = self.store.read_asset(url[len(prefix) :])
                if res is not None:
                    backdrop_bytes = res[0]
            layer_payloads: list[tuple[bytes, str, int, float, float, float, float]] = []
            for lsrc, lkind, lcol, lx, ly, lw, lh in layer_specs:
                lres = self.store.read_asset(lsrc[len(prefix) :])
                if lres is not None:
                    layer_payloads.append((lres[0], lkind, lcol, lx, ly, lw, lh))
            if backdrop_bytes is None and not layer_payloads:
                if self._last_synced_backdrop is not None:
                    self._last_synced_backdrop = None
                    await self._send_to_device(pack_sync_backdrop_frame())
                return
            loop = asyncio.get_running_loop()
            encoded = await loop.run_in_executor(
                None,
                encode_page_composite_for_kindle,
                backdrop_bytes,
                layer_payloads,
                cw,
                ch,
                want_color,
            )
            if encoded is None:
                return
            bw, bh, ch_cnt, zdata = encoded
            frame = pack_sync_backdrop_frame(bw, bh, ch_cnt, zdata)
            if len(self._backdrop_cache) >= 24:
                self._backdrop_cache.pop(next(iter(self._backdrop_cache)))
            self._backdrop_cache[sig] = frame
        # Bail out if another page switch / backdrop sync superseded this executor task!
        if gen != self._backdrop_sync_gen or self._active_device_writer is None:
            return
        self._last_synced_backdrop = sig
        await self._send_to_device(frame)

    async def _sync_page_to_device(self) -> None:
        if self._active_device_writer is None or self.board.device.get("shadow"):
            return
        frame = pack_sync_page_frame(
            page_index=self.board.current_index,
            page_count=len(self.board.pages),
            template=self.board.view.get("template", "blank"),
            tool=self.board.tool,
            color=self.board.color,
            width=self.board.width,
            strokes=self.board.page.strokes,
            page_aspect=self.board.page.aspect,
            ack_pen_ms=self._last_device_pen_ms,
        )
        await self._send_to_device(frame)
        await self._sync_backdrop_to_device()

    async def _sync_overview_to_device(self, offset: int, limit: int) -> None:
        if self._active_device_writer is None or self.board.device.get("shadow"):
            return
        total = len(self.board.pages)
        cap = max(1, min(16, int(limit or 9)))
        start = max(0, int(offset))
        if start >= total:
            start = max(0, ((total - 1) // cap) * cap)
        end = min(total, start + cap)

        want_color = bool(self.board.device.get("color", False))
        cw = int(self.board.device.get("width", 1860))
        ch = int(self.board.device.get("height", 2480))
        prefix = "/api/assets/"
        loop = asyncio.get_running_loop()

        cards: list[dict[str, Any]] = []
        for idx in range(start, end):
            p = self.board.pages[idx]
            has_backdrop = isinstance(p.backdrop, str) and p.backdrop.startswith(prefix)
            layer_specs = tuple(
                (
                    str(ly.get("src") or ""),
                    str(ly.get("kind") or "image"),
                    int(ly.get("color", 0)),
                    round(float(ly.get("x", 0.0)), 4),
                    round(float(ly.get("y", 0.0)), 4),
                    round(float(ly.get("w", 0.0)), 4),
                    round(float(ly.get("h", 0.0)), 4),
                )
                for ly in (p.layers or [])
                if isinstance(ly.get("src"), str) and str(ly.get("src")).startswith(prefix)
            )
            flags = 0
            if has_backdrop or layer_specs:
                flags |= 0x01
            if self.board.pinned_page_index == idx:
                flags |= 0x02
            if p.aspect is not None:
                if p.aspect < 0.95:
                    flags |= 0x04  # portrait page
                elif p.aspect > 1.05:
                    flags |= 0x08  # landscape page

            thumb: tuple[int, int, int, bytes] | None = None
            if (has_backdrop or layer_specs) and self.store is not None:
                pw, ph = cw, ch
                if p.aspect is not None and 0.35 <= p.aspect <= 3.0:
                    if pw / ph > p.aspect:
                        pw = max(120, int(round(ph * p.aspect)))
                    else:
                        ph = max(120, int(round(pw / p.aspect)))
                sig = (
                    p.backdrop if has_backdrop else None,
                    layer_specs,
                    want_color,
                    pw if layer_specs else 0,
                    ph if layer_specs else 0,
                )
                thumb = self._thumb_cache.get(sig)
                if thumb is None:
                    b_bytes: bytes | None = None
                    if has_backdrop and p.backdrop:
                        res = self.store.read_asset(p.backdrop[len(prefix) :])
                        if res is not None:
                            b_bytes = res[0]
                    l_payloads: list[tuple[bytes, str, int, float, float, float, float]] = []
                    for lsrc, lkind, lcol, lx, ly, lw, lh in layer_specs:
                        lres = self.store.read_asset(lsrc[len(prefix) :])
                        if lres is not None:
                            l_payloads.append((lres[0], lkind, lcol, lx, ly, lw, lh))
                    if b_bytes is not None or l_payloads:
                        encoded = await loop.run_in_executor(
                            None,
                            encode_page_composite_for_kindle,
                            b_bytes,
                            l_payloads,
                            pw,
                            ph,
                            want_color,
                            240,
                            300,
                        )
                        if encoded is not None:
                            thumb = encoded
                            if len(self._thumb_cache) >= 48:
                                self._thumb_cache.pop(next(iter(self._thumb_cache)))
                            self._thumb_cache[sig] = thumb

            cards.append(
                {
                    "index": idx,
                    "flags": flags,
                    "label": p.bookmark or "",
                    "strokes": p.strokes,
                    "thumb": thumb,
                }
            )

        frame = pack_sync_overview_frame(
            total_pages=total,
            current_index=self.board.current_index,
            offset=start,
            cards=cards,
        )
        await self._send_to_device(frame)

    async def _handle_ws_command(self, raw: str, *, client: WSClient | None = None) -> None:
        try:
            cmd = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(cmd, dict):
            return
        kind = cmd.get("type")
        if kind == "subscribe_logs":
            if client is not None:
                if cmd.get("enabled"):
                    self._log_subscribers.add(client)
                else:
                    self._log_subscribers.discard(client)
            return
        if kind == "set_tool":
            ev = self.board.set_tool(
                tool=cmd.get("tool"),
                color=cmd.get("color"),
                width=cmd.get("width"),
            )
            await self.broadcast([ev])
            await self._send_to_device(pack_tool_frame(self.board.tool, self.board.color, self.board.width))
        elif kind == "set_view":
            patch = cmd.get("view") or {}
            ev = self.board.update_view(patch)
            await self.broadcast([ev])
            if "template" in patch:
                await self._send_to_device(pack_template_frame(self.board.view["template"]))
        elif kind == "undo":
            await self.broadcast(self.board.undo())
            await self._sync_page_to_device()
        elif kind == "redo":
            await self.broadcast(self.board.redo())
            await self._sync_page_to_device()
        elif kind == "clear":
            await self.broadcast(self.board.clear_page())
            await self._sync_page_to_device()
        elif kind == "page_next":
            await self.broadcast(self.board.page_next())
            await self._sync_page_to_device()
        elif kind == "page_prev":
            await self.broadcast(self.board.page_prev())
            await self._sync_page_to_device()
        elif kind == "page_new":
            await self.broadcast(self.board.page_new())
            await self._sync_page_to_device()
        elif kind == "page_goto":
            await self.broadcast(self.board.switch_page(int(cmd.get("index", 0))))
            await self._sync_page_to_device()
        elif kind == "page_duplicate":
            idx = cmd.get("index")
            await self.broadcast(self.board.duplicate_page(None if idx is None else int(idx)))
            await self._sync_page_to_device()
        elif kind == "page_delete":
            idx = cmd.get("index")
            await self.broadcast(self.board.delete_page(None if idx is None else int(idx)))
            await self._sync_page_to_device()
        elif kind == "page_undo_delete":
            events = self.board.undo_delete_page()
            if events:
                await self.broadcast(events)
                await self._sync_page_to_device()
        elif kind == "page_reorder":
            events = self.board.reorder_page(
                int(cmd.get("fromIndex", 0)), int(cmd.get("toIndex", 0))
            )
            if events:
                await self.broadcast(events)
                await self._sync_page_to_device()
        elif kind == "clear_backdrop":
            prev_aspect = self.board.page.aspect
            await self.broadcast(self.board.set_page_backdrop(None))
            if self.board.page.aspect != prev_aspect:
                await self._sync_page_to_device()
            else:
                await self._sync_backdrop_to_device()
        elif kind == "pin_page":
            idx = cmd.get("index")
            await self.broadcast(self.board.pin_page(None if idx is None else int(idx)))
        elif kind == "set_bookmark":
            idx = cmd.get("index")
            await self.broadcast(
                self.board.set_page_bookmark(None if idx is None else int(idx), cmd.get("label"))
            )
        elif kind == "set_page_aspect":
            idx = cmd.get("index")
            events = self.board.set_page_aspect(
                None if idx is None else int(idx),
                orientation=cmd.get("orientation"),
                aspect=cmd.get("aspect"),
            )
            if events:
                await self.broadcast(events)
                await self._sync_page_to_device()
        elif kind == "add_layer":
            prev_aspect = self.board.page.aspect
            await self.broadcast(self.board.add_layer(cmd.get("layer") or {}))
            if self.board.page.aspect != prev_aspect:
                await self._sync_page_to_device()
            else:
                await self._sync_backdrop_to_device()
        elif kind == "update_layer":
            lid = int(cmd.get("id", -1))
            await self.broadcast(self.board.update_layer(lid, cmd.get("patch") or {}))
            await self._sync_backdrop_to_device()
        elif kind == "delete_layer":
            lid = int(cmd.get("id", -1))
            prev_aspect = self.board.page.aspect
            await self.broadcast(self.board.delete_layer(lid))
            if self.board.page.aspect != prev_aspect:
                await self._sync_page_to_device()
            else:
                await self._sync_backdrop_to_device()
        elif kind == "snap_stroke":
            sid = int(cmd.get("id", 0))
            pts = cmd.get("points") or []
            await self.broadcast(self.board.snap_stroke(sid, pts))
            await self._sync_page_to_device()
        elif kind == "local_pen":
            phase_map = {
                "near": MSG_PEN_NEAR,
                "down": MSG_PEN_DOWN,
                "move": MSG_PEN_MOVE,
                "up": MSG_PEN_UP,
                "leave": MSG_PEN_LEAVE,
            }
            mtype = phase_map.get(cmd.get("phase", ""))
            if mtype is None:
                return
            flags = 0
            if cmd.get("eraser"):
                flags |= FLAG_ERASER
            events = self.board.handle_pen(
                mtype,
                float(cmd.get("x", 0.0)),
                float(cmd.get("y", 0.0)),
                float(cmd.get("p", 0.65)),
                flags,
                int(time.monotonic() * 1000),
                count_device_event=False,
                force_laser=bool(cmd.get("laser")),
            )
            await self.broadcast(events)
            if mtype == MSG_PEN_UP and not cmd.get("laser") and self.board.tool != "laser":
                await self._sync_page_to_device()
