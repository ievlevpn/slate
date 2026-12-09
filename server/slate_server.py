#!/usr/bin/env python3
"""Slate laptop bridge server CLI entrypoint."""

from __future__ import annotations

import argparse
import asyncio
import http.client
import os
import signal
import socket
import sys
import time
import webbrowser
from pathlib import Path

from slate import (
    BoardState,
    FLAG_BUTTON,
    FLAG_CHARGING,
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
    MSG_SYNC_BACKDROP,
    MSG_SYNC_OVERVIEW,
    MSG_SYNC_PAGE,
    PROTO_VERSION,
    SessionStore,
    SlateServer,
)

__all__ = [
    "BoardState",
    "SessionStore",
    "SlateServer",
    "MAGIC",
    "PROTO_VERSION",
    "MSG_PEN_NEAR",
    "MSG_PEN_DOWN",
    "MSG_PEN_MOVE",
    "MSG_PEN_UP",
    "MSG_PEN_LEAVE",
    "MSG_CTRL_UNDO",
    "MSG_CTRL_REDO",
    "MSG_CTRL_CLEAR",
    "MSG_CTRL_PAGE_NEXT",
    "MSG_CTRL_PAGE_PREV",
    "MSG_CTRL_PAGE_NEW",
    "MSG_CTRL_PING",
    "MSG_SET_TOOL",
    "MSG_SET_CANVAS",
    "MSG_SET_TEMPLATE",
    "MSG_SNAP_STROKE",
    "MSG_MOVE_STROKES",
    "MSG_EDIT_STROKES",
    "MSG_PAGE_GOTO",
    "MSG_PAGE_DELETE",
    "MSG_REQ_OVERVIEW",
    "MSG_SYNC_PAGE",
    "MSG_SYNC_BACKDROP",
    "MSG_SYNC_OVERVIEW",
    "MSG_DEVICE_STATUS",
    "FLAG_ERASER",
    "FLAG_BUTTON",
    "FLAG_CHARGING",
    "FLAG_HELLO_SHADOW",
    "FLAG_HELLO_COLOR",
]


def _local_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def _connectable_host(host: str) -> str:
    return "127.0.0.1" if host in ("0.0.0.0", "::", "") else host


def _server_already_running(http_host: str, http_port: int) -> bool:
    conn: http.client.HTTPConnection | None = None
    try:
        conn = http.client.HTTPConnection(_connectable_host(http_host), http_port, timeout=0.75)
        conn.request("GET", "/health")
        resp = conn.getresponse()
        resp.read()
        return resp.status == 200
    except Exception:
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _write_pid_file(data_dir: Path) -> Path | None:
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        pid_path = data_dir / "server.pid"
        pid_path.write_text(f"{os.getpid()}\n", encoding="utf-8")
        return pid_path
    except OSError:
        return None


def _remove_pid_file(pid_path: Path | None) -> None:
    if pid_path is None:
        return
    try:
        if pid_path.is_file() and pid_path.read_text(encoding="utf-8").strip() == str(os.getpid()):
            pid_path.unlink(missing_ok=True)
    except OSError:
        pass


async def _idle_watchdog(server: SlateServer, idle_sec: int) -> None:
    """Shut down cleanly in --app mode once all browser tabs are closed (no runaway processes)."""
    start_ts = time.monotonic()
    while server.shutdown_event is not None and not server.shutdown_event.is_set():
        await asyncio.sleep(1.0)
        if server.ws_clients:
            server._last_active_ts = time.monotonic()
            continue
        now = time.monotonic()
        # Once at least one browser tab has connected and all tabs are closed:
        # - No Kindle active: exit swiftly after idle_sec (default 8s — survives Cmd+R reloads).
        # - Kindle still connected/busy: give a 30s grace window in case the user is moving tabs,
        #   then stop Kindle cleanly and exit so no background server leaks.
        if server._ws_ever_connected:
            kindle_active = server._active_device_writer is not None or server.kindle_ctl.is_busy()
            limit = max(30, idle_sec) if kindle_active else idle_sec
            if now - server._last_active_ts >= limit:
                server._log(f"All browser tabs closed for {limit}s; exiting cleanly.")
                server.shutdown_event.set()
                return
        elif now - start_ts >= max(30, idle_sec):
            server._log("No browser tab connected after startup; exiting cleanly.")
            server.shutdown_event.set()
            return


async def _amain(args: argparse.Namespace) -> None:
    auto_exit_sec = args.auto_exit_sec
    if args.app and auto_exit_sec is None:
        auto_exit_sec = 8

    server = SlateServer(
        tcp_host=args.tcp_host,
        tcp_port=args.tcp_port,
        http_host=args.http_host,
        http_port=args.http_port,
        data_dir=Path(args.data_dir) if args.data_dir else None,
        persist=not args.no_persist,
        verbose=not args.quiet,
        auto_exit=bool(auto_exit_sec and auto_exit_sec > 0),
    )
    await server.start()
    pid_path = _write_pid_file(server.data_dir) if not args.no_persist else None

    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, lambda: server.shutdown_event and server.shutdown_event.set())
            except (NotImplementedError, RuntimeError):
                pass

    if not args.quiet:
        lan_ip = _local_lan_ip()
        print(f"  Kindle (LAN):  sh /mnt/us/slate/launch-slate.sh {lan_ip}:{server.tcp_port}")
        print(f"  Kindle (USB):  sh /mnt/us/slate/launch-slate.sh 192.168.15.201:{server.tcp_port}")
        print(f"  Simulator:     ./kindle/slate-sim --demo --port {server.tcp_port}")
        print("  Press Ctrl+C to stop.", flush=True)

    url = f"http://{_connectable_host(server.http_host)}:{server.http_port}/"
    if (args.app or args.open_browser) and not args.no_open:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    if args.app or args.auto_connect:
        # Auto-connect saved Kindle (or run a fast non-blocking discovery for first-run UI)
        if server.kindle_ctl.host:
            await server.kindle_ctl.connect()
        else:
            asyncio.create_task(server.kindle_ctl.discover())

    watchdog_task: asyncio.Task[None] | None = None
    if auto_exit_sec and auto_exit_sec > 0:
        watchdog_task = asyncio.create_task(_idle_watchdog(server, auto_exit_sec))

    try:
        assert server.shutdown_event is not None
        await server.shutdown_event.wait()
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
    finally:
        if watchdog_task is not None:
            watchdog_task.cancel()
        await server.stop()
        _remove_pid_file(pid_path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Slate Kindle Scribe live blackboard server")
    parser.add_argument("--tcp-host", default="0.0.0.0", help="Bind address for Kindle TCP stream")
    parser.add_argument("--tcp-port", type=int, default=9876, help="Port for Kindle TCP stream")
    parser.add_argument("--http-host", default="127.0.0.1", help="Bind address for browser UI")
    parser.add_argument("--http-port", type=int, default=9877, help="Port for browser UI & WebSocket")
    parser.add_argument("--data-dir", default=None, help="Session/asset storage dir (default: ~/.slate)")
    parser.add_argument("--no-persist", action="store_true", help="Run in memory without saving sessions")
    parser.add_argument("--app", action="store_true", help="Desktop app mode (single-instance, open browser, auto-connect, auto-exit when closed)")
    parser.add_argument("--open-browser", action="store_true", help="Open Presenter Studio in default browser on startup")
    parser.add_argument("--no-open", action="store_true", help="Do not open browser automatically")
    parser.add_argument("--auto-connect", action="store_true", help="Automatically connect configured Kindle on startup")
    parser.add_argument("--auto-exit-sec", type=int, default=None, help="Auto-shutdown after N seconds with no browser tabs & no Kindle")
    parser.add_argument("--quiet", action="store_true", help="Suppress stdout banner (still logs to ~/.slate/slate.log)")
    args = parser.parse_args()

    # Single-instance check in --app mode: if Slate is already running, just open the browser tab and exit!
    if args.app and _server_already_running(args.http_host, args.http_port):
        if not args.no_open:
            try:
                webbrowser.open(f"http://{_connectable_host(args.http_host)}:{args.http_port}/")
            except Exception:
                pass
        sys.exit(0)

    try:
        asyncio.run(_amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
